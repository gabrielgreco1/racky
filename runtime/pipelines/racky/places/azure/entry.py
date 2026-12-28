"""A porta de entrada no Azure: as funções do Function App e o que roda dentro do contêiner de um nó longo.

`function_app.py` chama `app()`. O pacote `azure-functions` só existe lá, por isso é importado na hora. No contêiner roda
`python -m racky.places.azure.entry job`, e nos dois do conserto com o Mac fechado, que não abrem o motor, `think` ou `judge`.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from racky import model
from racky.engine import start
from racky.engine.core import Engine, WebRequest
from racky.engine.worker import InProcess
from racky.places import repair
from racky.places.azure import claude, ports, sign
from racky.places.azure.fix import FILE
from racky.places.azure.names import CHECK
from racky.ports import Message, Place, PlaceError, Unavailable

ROOT = Path(__file__).parents[3]   # onde ficam `racky/`, `pipeline/` e `host.json`
MORE = 31                          # quantas mensagens a mais entram na mesma execução
LEASE = 720                        # segundos que elas ficam comigo: o `functionTimeout` do host.json
WORK = 660                         # segundos de trabalho por execução: sobra um minuto para gravar


class Doors:
    """O que cada função faz. O Azure dá a cada função as próprias máquinas, então cada uma monta o seu na primeira chamada."""

    def __init__(self, pipeline: model.Pipeline, env: Mapping[str, str] = os.environ, now: Callable[[], float] = time.time):
        self._pipeline, self._env, self._now = pipeline, env, now
        self._lock = threading.Lock()
        self._engines: dict[str, Engine] = {}

    def receive(self, request: Any) -> tuple[int, Mapping[str, str], bytes]:
        """Um webhook: (status, cabeçalhos, corpo). Só diz 200 depois que a mensagem está na fila."""
        try:
            engine = self._open("receive")
            headers = {name.lower(): value for name, value in request.headers.items()}
            path = urllib.parse.urlsplit(request.url).path
            said = engine.receive(WebRequest(request.method, path, dict(request.params), headers, request.get_body()))
        except Unavailable as error:
            logging.warning("%s", error)
            return 503, {"retry-after": "60"}, b""  # quem mandou guarda e tenta de novo
        return said.status, said.headers, said.body

    def work(self, given: Any) -> None:
        """Uma mensagem da fila, e no modo live as que já esperam: o Azure cobra um segundo inteiro por execução, mesmo que dure 50 ms.

        A que já voltou uma vez vai sozinha e no fim. Se é ela que mata o processo, não leva as outras junto.
        """
        engine = self._open("work")
        queue = engine.place.queue
        first = queue.open(given.id, given.get_body(), given.dequeue_count)
        if first is None:
            return
        deadline = self._now() + WORK
        fresh, again = [], []
        for message in (first, *(queue.receive(MORE, LEASE) if self._pipeline.mode == "live" else ())):
            if CHECK in message.body:
                self._check(engine, message)
            else:
                (fresh if message.deliveries == 1 else again).append(message)
        for some in ([fresh] if fresh else []) + [[message] for message in again]:
            engine.work(some, deadline)

    def clock(self) -> None:
        self._open("clock").tick()

    def _check(self, engine: Engine, message: Message) -> None:
        """Lê cada coisa que o motor usa, com a identidade do pipeline e não com o login da pessoa, e diz que versão está rodando.
        Permissão nova demora a valer e o código antigo demora a sair: tenta de novo até a hora que o pedido diz."""
        place, asked = engine.place, message.body[CHECK]
        try:
            if asked["version"] == self._env["RACKY_VERSION"]:
                place.state.put(CHECK, asked["id"], {"missing": self._missing(engine)}, ttl=86_400)
                place.queue.ack(message)
                return
        except PlaceError as error:
            logging.warning("The check found a problem: %s", error)
        if self._now() < asked["until"]:
            place.queue.retry(message, 5 * message.deliveries)  # dez minutos cabem em quinze entregas, e a fila desiste depois de vinte
        else:
            place.queue.ack(message)

    @staticmethod
    def _missing(engine: Engine) -> list[str]:
        place = engine.place
        place.files.list("code/", limit=1)
        if place.jobs:
            place.jobs.state("none")
        if isinstance(place.jobs, ports.FixJobs):
            place.jobs.check()
        connections = sorted({node.connection for node in engine.pipeline.nodes if node.connection})
        return [name for name in connections if place.secrets.get(name) is None]

    def _open(self, function: str) -> Engine:
        with self._lock:
            if function not in self._engines:
                here = place(self._env, sign.Signer(sign.managed(self._env), self._now), "Azure Functions", self._now)
                self._engines[function] = Engine(here, self._pipeline, InProcess(), now=self._now)
            return self._engines[function]


def place(env: Mapping[str, str], signer: sign.Signer, worker: str, now: Callable[[], float] = time.time) -> Place:
    """Os nomes vêm do molde, em `RACKY_*`. `worker` é quem aparece na tela como autor do trabalho."""
    info = {"worker": worker, "address": f"https://{env['WEBSITE_HOSTNAME']}" if "WEBSITE_HOSTNAME" in env else ""}
    addresses, queues = ports.Addresses.of(env["RACKY_STORAGE"], env["RACKY_VAULT"]), env.get("RACKY_QUEUES")
    return ports.place(env["RACKY_PIPELINE"], addresses, signer, job=env.get("RACKY_JOB", ""),
                       fixes=ports.Addresses.of(queues, "").queue if queues else "", version=env["RACKY_VERSION"], now=now, info=info)


def fixes(root: Path) -> dict[str, str]:
    """A conta onde estão as filas do conserto, que `build.py` grava junto do código só quando existem."""
    file = root / FILE
    return {"RACKY_QUEUES": json.loads(file.read_text(encoding="utf-8"))["queues"]} if file.exists() else {}


def app() -> Any:
    """O que o Azure procura em `function_app.py`. Nome de função sem hífen: com ele o Azure não deixa desligar uma só.

    As três não têm anotação de tipo: o Azure a resolve com os nomes do módulo, onde `func` não existe, e aí não acharia função nenhuma.
    """
    import azure.functions as func

    start.sweep()
    pipeline = model.load(ROOT / "pipeline")
    doors = Doors(pipeline, {**os.environ, **fixes(ROOT)})
    made = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)  # quem prova de onde veio é a assinatura de cada app

    if any(node.webhook for node in pipeline.nodes):  # sem quem mande evento, não existe porta aberta para a internet
        @made.function_name("receive")
        @made.route(route="in/{source}/{key}", methods=["GET", "HEAD", "POST", "PUT"])
        def receive(req):
            status, headers, body = doors.receive(req)
            return func.HttpResponse(body, status_code=status, headers=dict(headers))

    @made.function_name("work")
    @made.queue_trigger(arg_name="message", queue_name="work", connection="AzureWebJobsStorage")
    def work(message):
        doors.work(message)

    @made.function_name("clock")
    @made.timer_trigger(arg_name="timer", schedule="0 * * * * *", use_monitor=False)  # a cada minuto: quem sabe a hora e o fuso é o motor
    def clock(timer):
        doors.clock()

    return made


def job(env: Mapping[str, str] = os.environ, now: Callable[[], float] = time.time) -> None:
    """Um nó longo ou com navegador. O pedido está no arquivo que tem o nome desta execução; `infra/job.py` já esperou por ele."""
    here = place(env, sign.Signer(sign.managed(env), now), "Container Apps", now)
    order = here.files.get(ports.job_file(env["CONTAINER_APP_JOB_EXECUTION_NAME"]))
    if order is None:
        raise SystemExit("The order for this job is gone.")
    Engine(here, model.load(ROOT / "pipeline"), InProcess(), now=now).job(json.loads(order)["payload"])


def fixer(role: str, env: Mapping[str, str] = os.environ, now: Callable[[], float] = time.time) -> None:
    """`infra/repair.py` já tirou a mensagem da fila. O tempo é o do papel inteiro: o molde dá uns minutos a mais, que são de abrir o
    contêiner. Um pedido só roda uma vez, mesmo que a mensagem dele chegue duas."""
    signer, name, began = sign.Signer(sign.managed(env), now), env["RACKY_ORDER"], now()
    files = ports.FixBlobs(ports.Addresses.of(env["RACKY_STORAGE"], "").blob, signer.bearer(sign.STORAGE))
    order = json.loads(files.get(ports.fix_file(name)) or "null")
    if order is None or began > order["at"] + repair.WAITS:
        raise SystemExit("The order for this fix is gone, or it is too old.")  # o motor já seguiu sem ele
    if not files.put(ports.mark(role, name, "began"), json.dumps({"at": began}).encode(), if_absent=True):
        return logging.warning("This order already began in another container.")
    done = False
    try:
        endpoint = claude.endpoint(signer, env["RACKY_CLAUDE"]) if role == repair.THINK else None
        repair.run(role, files, order["payload"], repair.SECONDS[role], endpoint)
        done = True
    finally:
        files.put(ports.mark(role, name, "ended"), json.dumps({"ok": done}).encode(), if_absent=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("job", "think", "judge"):
        raise SystemExit("usage: python -m racky.places.azure.entry job|think|judge")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    job() if sys.argv[1] == "job" else fixer(f"@{sys.argv[1]}")
