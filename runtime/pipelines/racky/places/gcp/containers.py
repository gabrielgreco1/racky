"""A definição de cada contêiner, exata: o JSON que o `gcloud run ... replace` manda e que a pessoa pode ler no plano.

A imagem é pública e não leva nada nosso. O começo dela é `boot.py`, inteiro na própria definição, que baixa o pacote aprovado e confere. Todos
começam pelo pacote de quando a definição mudou, em `boot/`, e dali o motor passa sozinho para o código que vale agora: um conserto não mexe aqui.
"""

from __future__ import annotations

import functools
import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from racky.model import Node, Pipeline
from racky.places import repair
from racky.places.gcp.entry import SECONDS, THREADS
from racky.places.gcp.names import account

PYTHON, BROWSER_PYTHON = "3.14", "3.12"  # o segundo é o que vem na imagem do Playwright
PLAYWRIGHT = "1.66.0"  # a mesma versão na imagem, que traz os navegadores, e no pacote
RECEIVERS, WORKERS = 3, 5  # contêineres ao mesmo tempo, no máximo. Quem trabalha faz uma mensagem por vez
NONCE = "changes-every-time"  # `build.py` troca por letras sorteadas: sem isso o Cloud Run ignora um pedido igual ao anterior
_START = 300  # segundos a mais para um job abrir o contêiner e instalar o pacote do navegador


@dataclass(frozen=True, slots=True)
class Code:
    """O que um plano publica."""

    version: str
    sha256: str
    engine: str     # o resumo do que não troca com o pipeline no ar
    packages: bool  # se leva os de `requirements.txt`


def receiver(pipeline: Pipeline, names: Mapping[str, str], code: Code) -> dict[str, Any]:
    """Aberto para a internet: quem confere cada aviso é o motor, com a chave do endereço e a assinatura do app."""
    settings = {"run.googleapis.com/invoker-iam-disabled": "true"}
    spec = {"containerConcurrency": THREADS, "timeoutSeconds": 30, "serviceAccountName": account(names, "receive_account")}
    return _service(pipeline, names["receiver"], code, RECEIVERS, settings, spec, lambda code: _container(pipeline, names, code, "receive", 1, 0.5))


def worker(pipeline: Pipeline, names: Mapping[str, str], code: Code) -> dict[str, Any]:
    """Fechado: o Cloud Run só deixa entrar quem prova ser a conta de serviço do relógio e da fila."""
    settings = {"run.googleapis.com/custom-audiences": json.dumps([names["inside"]])}
    spec = {"containerConcurrency": 1, "timeoutSeconds": SECONDS, "serviceAccountName": account(names, "work_account")}
    memory = 2 if pipeline.mode == "runs" else 1
    return _service(pipeline, names["worker"], code, WORKERS, settings, spec, lambda code: _container(pipeline, names, code, "work", 1, memory))


def job(pipeline: Pipeline, names: Mapping[str, str], code: Code, node: Node) -> dict[str, Any]:
    """Nunca repete sozinho: quem sabe se um passo pode rodar de novo é o motor."""
    def make(code: Code, marks: dict[str, str]) -> dict[str, Any]:
        container = _container(pipeline, names, code, "job", *((2, 4) if node.runs == "browser" else (1, 2)))
        if node.runs == "browser":
            container["image"] = f"{names['region']}-docker.pkg.dev/{names['project']}/{names['repository']}/playwright/python:v{PLAYWRIGHT}-noble"
            container["env"].append({"name": "RACKY_PIP", "value": f"playwright=={PLAYWRIGHT} tzdata"})
        return _once(names[f"job:{node.id}"], marks, account(names, "work_account"), int(node.timeout), container)
    return _marked(pipeline, code, make)


def fixer(pipeline: Pipeline, names: Mapping[str, str], code: Code, role: str) -> dict[str, Any]:
    """O pensador ou o juiz (`@think`, `@judge`). Sabem só onde ficam os arquivos: nem o nome dos logins, do banco e da fila eles têm."""
    who, few = role.removeprefix("@"), {key: names[key] for key in ("project", "region", "bucket")}

    def make(code: Code, marks: dict[str, str]) -> dict[str, Any]:
        container = _container(pipeline, few, code, who, 1, 1 if role == repair.THINK else 2)
        return _once(names[f"job:{role}"], marks, account(names, f"{who}_account"), repair.SECONDS[role], container)
    return _marked(pipeline, code, make)


def text(definition: Mapping[str, Any]) -> str:
    return json.dumps(definition, indent=2, ensure_ascii=False) + "\n"


def digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:12]


def _once(name: str, marks: Mapping[str, str], who: str, seconds: int, container: Mapping[str, Any]) -> dict[str, Any]:
    task = {"maxRetries": 0, "timeoutSeconds": seconds + _START, "serviceAccountName": who, "containers": [container]}
    return {"apiVersion": "run.googleapis.com/v1", "kind": "Job", "metadata": {"name": name, "labels": marks},
            "spec": {"template": {"metadata": {"labels": marks}, "spec": {"parallelism": 1, "taskCount": 1, "template": {"spec": task}}}}}


def _service(pipeline: Pipeline, name: str, code: Code, most: int, settings: Mapping[str, str], spec: Mapping[str, Any],
             container: Callable[[Code], dict[str, Any]]) -> dict[str, Any]:
    scale = {"autoscaling.knative.dev/minScale": "0", "autoscaling.knative.dev/maxScale": str(most), "run.googleapis.com/startup-cpu-boost": "true"}

    def make(code: Code, marks: dict[str, str]) -> dict[str, Any]:
        revision = {"labels": {**marks, "client.knative.dev/nonce": NONCE}, "annotations": scale}
        return {"apiVersion": "serving.knative.dev/v1", "kind": "Service", "metadata": {"name": name, "labels": marks, "annotations": settings},
                "spec": {"template": {"metadata": revision, "spec": {**spec, "containers": [{**container(code), "ports": [{"containerPort": 8080}]}]}}}}
    return _marked(pipeline, code, make)


def _container(pipeline: Pipeline, names: Mapping[str, str], code: Code, role: str, cpu: int, memory: float) -> dict[str, Any]:
    env = {"RACKY_PLACE": "gcp", "RACKY_PIPELINE": pipeline.name, "RACKY_VERSION": code.version, "RACKY_CODE_SHA256": code.sha256,
           "RACKY_NAMES": json.dumps(dict(names), separators=(",", ":"))}
    memory += 1 if code.packages else 0  # no Cloud Run o disco é a memória, e os pacotes são abertos nele
    return {"image": f"docker.io/library/python:{PYTHON}-slim", "command": ["python3"], "args": ["-c", _boot(), role],
            "env": [{"name": name, "value": value} for name, value in env.items()],
            "resources": {"limits": {"cpu": str(cpu), "memory": f"{int(memory * 1024)}Mi"}}}


def _marked(pipeline: Pipeline, code: Code, make: Callable[[Code, dict[str, str]], dict[str, Any]]) -> dict[str, Any]:
    """`racky-shape` muda quando muda a definição ou o motor. O código do pipeline troca sem publicar nada."""
    shape = digest(code.engine, json.dumps(make(replace(code, version="", sha256=""), {}), sort_keys=True))
    return make(code, {"racky-managed": "true", "racky-pipeline": pipeline.name, "racky-shape": shape})


@functools.cache
def _boot() -> str:
    return Path(__file__).with_name("boot.py").read_text(encoding="utf-8")
