"""Quem roda os contêineres da conta de mentira: aqui mesmo, sem processo, para os testes rápidos, ou como no Google, um processo para cada."""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import types
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest import mock

from racky import http, model
from racky.engine import worker
from racky.engine.core import Engine
from racky.engine.worker import InProcess
from racky.places import package, repair
from racky.places.gcp import entry
from racky.places.gcp.names import webhook
from racky.places.gcp.serve import Answer, Request
from racky.ports import Message, Place, Unavailable
from tests.fakes.gcp.server import stamp

START = 180  # segundos que o `boot.py` insiste em baixar o código
LOST = ("The request failed because either the HTTP response was malformed or connection to the instance had an error. Additional "
        "troubleshooting documentation can be found at: https://cloud.google.com/run/docs/troubleshooting#malformed-response-or-connection-error")


class Died(BaseException):
    """O programa acabou no meio, num `os._exit`. Nada do motor segura isto."""


@dataclass
class Inside:
    """Um contêiner ligado."""

    engine: Any
    place: Place
    answer: Callable[[Request], Any]

    def close(self) -> None:
        if isinstance(self.engine, Engine):
            close(self.engine)
        self.place.files._google.close()


def close(engine: Engine) -> None:
    """Desliga um motor. As conexões são de cada thread: a barreira faz todas passarem por aqui e fecharem a sua."""
    pool, google = engine.kit._pool, engine.place.files._google
    all_here = threading.Barrier(pool._max_workers)

    def leave(_: int) -> None:
        all_here.wait()
        google.close()
    list(pool.map(leave, range(pool._max_workers)))
    engine.close()
    google.close()


class Pretend:
    """Confere o que o `boot.py` confere, na hora e sem processo. Quem atende é o `entry.py` de verdade, com o código que está no bucket. O motor
    é o `_Engine` daqui, ou o de verdade quando `real`."""

    def __init__(self, cloud: Any):
        self.breaks = ""  # o que o código escreve ao quebrar no começo
        self.real = False
        self.refuses = ""  # por que o motor não abre um código novo com o contêiner no ar
        self.stuck = False  # o app não deixa tirar o endereço
        self.account = ""  # a conta de serviço de quem está rodando agora
        self.heard: list[tuple[str, str, int]] = []  # quem foi chamado, em que porta e o que respondeu
        self._cloud = cloud
        self._on: dict[str, Inside] = {}
        self._folder = tempfile.TemporaryDirectory()

    def close(self) -> None:
        for inside in self._on.values():
            inside.close()
        self._folder.cleanup()

    def start(self, key: str, revision: dict[str, Any]) -> None:
        container = revision["spec"]["containers"][0]
        if container["command"] != ["python3"] or container["args"][0] != "-c":
            raise AssertionError("not the start of a Racky container")
        revision["trouble"] = self._boot(revision["spec"]["serviceAccountName"], _env(container))
        if revision["trouble"]:
            self._cloud.log(key, f"Traceback (most recent call last):\n  File \"<string>\", line 1\n{revision['trouble']}")
        elif key in self._on:
            self._on.pop(key).close()

    def call(self, key: str, path: str, body: bytes, headers: dict[str, str]) -> int:
        return self.ask(key, Request("POST", path, {}, headers, body)).status

    def ask(self, key: str, request: Request) -> Answer:
        """O que `serve.py` faria com este pedido."""
        self.account = self._cloud.things[key]["ready"]["spec"]["serviceAccountName"]
        try:
            with _mortal():
                answer = self.inside(key).answer(request)
        except Unavailable:
            answer = Answer(503)
        except Died:  # o próximo pedido encontra outro contêiner
            self._on.pop(key).close()
            self._cloud.log(key, LOST, request=True)
            answer = Answer(503)
        except Exception:
            self._cloud.broken.append(traceback.format_exc())
            answer = Answer(500)
        self.heard.append((key, request.path, answer.status))
        return answer

    def inside(self, key: str) -> Inside:
        if key not in self._on:
            self._on[key] = self._open(key, self._cloud.things[key]["ready"]["spec"])
        return self._on[key]

    def work_jobs(self) -> int:
        """Roda os jobs que alguém pediu. Devolve quantos."""
        asked = [(name, run) for name, runs in self._cloud.jobs.items() for run in runs.values() if "completionTime" not in run]
        for name, run in asked:
            order, spec = _asked(run), self._cloud.things[f"jobs/{name}"]["ready"]["spec"]
            self.account = spec["serviceAccountName"]
            if (role := f"@{spec['containers'][0]['args'][-1]}") in repair.READS:
                self._fix(role, spec, order)
                run.update(succeededCount=1, completionTime=stamp(self._cloud.now()))
                continue
            inside = self._open(f"jobs/{name}", spec)
            try:
                entry.job(inside.engine, inside.place, order["RACKY_JOB"])
                run.update(succeededCount=1, completionTime=stamp(self._cloud.now()))
            finally:
                inside.close()
        return len(asked)

    def _fix(self, role: str, spec: dict[str, Any], order: dict[str, str]) -> None:
        """Um papel do conserto: começa como todos, pelo pacote no bucket, e não abre o motor."""
        env, account = _env(spec["containers"][0]), spec["serviceAccountName"]
        if trouble := self._boot(account, env):
            raise AssertionError(trouble)
        with nothing_leaves(self._cloud):
            entry.fix(role, {**env, **order, "RACKY_ADDRESSES": json.dumps(self._cloud.addresses(account))}, self._cloud.now)

    def _boot(self, account: str, env: dict[str, str]) -> str:
        """O que o contêiner escreve ao morrer, ou vazio."""
        bucket, waited = json.loads(env["RACKY_NAMES"])["bucket"], 0
        file = f"boot/{env['RACKY_VERSION']}.zip"
        while not self._cloud.may(account, "storage.objects.get", f"b/{bucket}", f"projects/_/buckets/{bucket}/objects/{file}"):
            if waited >= START:
                return "RuntimeError: storage.googleapis.com did not give this container what it needs to start: HTTP Error 403"
            self._cloud.pass_time(10)
            waited += 10
        if file not in self._cloud.objects[bucket]:
            return "RuntimeError: storage.googleapis.com did not give this container what it needs to start: HTTP Error 404"
        with zipfile.ZipFile(io.BytesIO(self._cloud.objects[bucket][file][0])) as archive:
            sha256 = package.digest({name: archive.read(name) for name in archive.namelist()})
        if sha256 != env["RACKY_CODE_SHA256"]:
            return "RuntimeError: The code in the bucket is not the code that was approved."
        return self.breaks

    def _open(self, key: str, spec: dict[str, Any]) -> Inside:
        container, account, now = spec["containers"][0], spec["serviceAccountName"], self._cloud.now
        env, role = _env(container), container["args"][-1]
        place = entry.place(role, {**env, "RACKY_ADDRESSES": json.dumps(self._cloud.addresses(account))}, now)
        folder = Path(self._folder.name, f"{key.replace('/', '-')}-{env['RACKY_VERSION']}")
        zipfile.ZipFile(io.BytesIO(self._cloud.objects[json.loads(env["RACKY_NAMES"])["bucket"]][f"boot/{env['RACKY_VERSION']}.zip"][0])
                        ).extractall(folder)
        pipeline = model.load(folder / "pipeline")
        engine: Any = Engine(place, pipeline, InProcess(), now) if self.real else _Engine(self, place, pipeline, env["RACKY_VERSION"], now)
        return Inside(engine, place, engine.receive if role == "receive" else entry.Doors(engine, place, now).answer)


class Processes:
    """Como no Google: um processo para cada contêiner, que começa com o comando da definição, baixa o código do bucket e abre a porta."""

    # Lá o contêiner atende todas as redes dele. Aqui, só este computador.
    NEAR = """import socketserver
bind = socketserver.TCPServer.server_bind
def near(self):
    self.server_address = ("127.0.0.1", self.server_address[1])
    bind(self)
socketserver.TCPServer.server_bind = near
"""

    def __init__(self, cloud: Any):
        self._cloud = cloud
        self._on: dict[str, tuple[subprocess.Popen[bytes], int]] = {}
        self._folder = tempfile.TemporaryDirectory()
        Path(self._folder.name, "sitecustomize.py").write_text(self.NEAR)

    def close(self) -> None:
        for run, _ in self._on.values():
            run.terminate()
            run.wait()
        self._folder.cleanup()

    def start(self, key: str, revision: dict[str, Any]) -> None:
        """Em outra thread: quem pede está segurando a conta, e o contêiner precisa dela para começar."""
        threading.Thread(target=self._up, args=(key, revision)).start()

    def call(self, key: str, path: str, body: bytes, headers: dict[str, str]) -> int:
        if self._on[key][0].poll() is not None:  # morreu no pedido anterior: o Google liga outro
            self._up(key, self._cloud.things[key]["ready"])
        asked = urllib.request.Request(f"http://127.0.0.1:{self._on[key][1]}{path}", data=body, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(asked, timeout=60) as answer:
                return answer.status
        except urllib.error.HTTPError as error:
            error.close()
            return error.code
        except OSError:
            self._cloud.log(key, LOST, request=True)
            return 503

    def work_jobs(self) -> int:
        asked = [(name, run) for name, runs in self._cloud.jobs.items() for run in runs.values() if "completionTime" not in run]
        for name, run in asked:
            process, log = self._run(self._cloud.things[f"jobs/{name}"]["ready"]["spec"], _asked(run))
            if process.wait(timeout=60):
                self._cloud.broken.append(log.read_text())
            run.update(succeededCount=1, completionTime=stamp(self._cloud.now()))
        return len(asked)

    def _up(self, key: str, revision: dict[str, Any]) -> None:
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        run, log = self._run(revision["spec"], {"PORT": str(port)})
        while run.poll() is None:
            with contextlib.suppress(OSError):
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            time.sleep(0.05)
        if run.poll() is not None:
            wrote = log.read_text()
            self._cloud.log(key, json.loads(wrote.splitlines()[-1])["message"])
            revision["trouble"] = wrote
            return
        old, self._on[key], revision["trouble"] = self._on.get(key), (run, port), ""
        if old:
            old[0].terminate()
            old[0].wait()

    def _run(self, spec: dict[str, Any], more: dict[str, str]) -> tuple[subprocess.Popen[bytes], Path]:
        container = spec["containers"][0]
        env = {**_env(container), **more, "RACKY_ADDRESSES": json.dumps(self._cloud.addresses(spec["serviceAccountName"])),
               "PATH": "/usr/bin:/bin", "TMPDIR": self._folder.name, "PYTHONPATH": self._folder.name, "PYTHONDONTWRITEBYTECODE": "1"}
        log = Path(self._folder.name, f"{len(os.listdir(self._folder.name))}.log")
        with log.open("wb") as out:
            return subprocess.Popen([sys.executable, *container["args"]], env=env, stdout=out, stderr=out), log


def _asked(run: dict[str, Any]) -> dict[str, str]:
    """O ambiente que o Cloud Run dá a esta execução: o nome dela, e o que quem a pediu trocou."""
    changed = run["asked"].get("overrides", {}).get("containerOverrides", [{"env": []}])[0]["env"]
    return {"CLOUD_RUN_EXECUTION": run["name"].rpartition("/")[2], **{one["name"]: one["value"] for one in changed}}


class _Engine:
    """Do motor, só o que criar e apagar esperam: abrir o código que vale agora, pôr e tirar o endereço do app e deixar a marca do relógio."""

    def __init__(self, home: Pretend, place: Place, pipeline: model.Pipeline, version: str, now: Any):
        self._home, self._place, self._now = home, place, now
        self.pipeline, self.swap, self.version = pipeline, self, version

    def look(self, *, now: bool) -> None:
        code = self._place.state.get("meta", "code")
        if code and code.data["version"] != self.version and self._home.refuses:
            self._place.state.put("incident", "new-code", {"text": self._home.refuses})
        elif code:
            self.version = code.data["version"]

    def work(self, messages: list[Message], deadline: float) -> None:
        (message,) = messages
        if message.body["t"] == "hook":
            name = webhook(message.body["source"])
            paper = {"key": "k", "address": "x", **(self._place.secrets.get(name) or {})}
            if message.body["on"]:
                paper["registered"] = {"id": "1"}
            elif self._home.stuck:
                return self._place.queue.retry(message, 10)
            else:
                paper.pop("registered", None)
            self._place.secrets.put(name, paper)
        self._place.queue.ack(message)

    def tick(self) -> None:
        if self._place.state.get("meta", "paused") is None:
            self._place.state.put("meta", "health", {"at": self._now(), "version": self.version, "looked": 0})

    def receive(self, request: Request) -> Answer:
        return Answer(404)


@contextlib.contextmanager
def nothing_leaves(cloud: Any, elsewhere: Mapping[str, str] = types.MappingProxyType({})) -> Iterator[None]:
    """O que um conector ou a pessoa pede a um endereço de verdade chega aqui: os metadados são os da conta que está rodando, e o endereço
    público é o contêiner. `elsewhere` diz quem responde por outros endereços de fora, e um que falte ali é erro do teste."""
    real = http.Client._send

    def send(client: http.Client, request: http.Request, timeout: float) -> http.Response:
        parts = urllib.parse.urlsplit(request.url)
        host, rest = parts.hostname or "", request.url.partition(parts.netloc)[2]
        if host.endswith(".run.app"):  # racky-first-run-in-123456789012.us-central1.run.app
            asked = Request(request.method, parts.path, dict(urllib.parse.parse_qsl(parts.query)), request.headers, request.body)
            answer = cloud.containers.ask(f"services/{host.partition('.')[0].rpartition('-')[0]}", asked)
            return http.Response(answer.status, dict(answer.headers), answer.body, request.url)
        there = {"metadata.google.internal": f"{cloud.url}/metadata/{cloud.containers.account}", "storage.googleapis.com": f"{cloud.url}/storage",
                 "aiplatform.googleapis.com": f"{cloud.url}/aiplatform",
                 "127.0.0.1": f"http://{parts.netloc}", **elsewhere}
        if host not in there:
            raise AssertionError(f"unexpected call to {host}")
        return real(client, dataclasses.replace(request, url=there[host] + rest), timeout)
    with mock.patch.object(http.Client, "_send", send):
        yield


@contextlib.contextmanager
def _mortal() -> Iterator[None]:
    """Um passo pode matar o contêiner sem matar o teste."""
    def die(code: int) -> None:
        raise Died(code)

    def explain(real: Callable[..., Any], error: BaseException, *rest: Any) -> Any:  # quem morreu não anota nada
        if isinstance(error, Died):
            raise error
        return real(error, *rest)
    with mock.patch.object(os, "_exit", die), mock.patch.object(worker, "explain", functools.partial(explain, worker.explain)):
        yield


def _env(container: dict[str, Any]) -> dict[str, str]:
    return {one["name"]: one["value"] for one in container["env"]}
