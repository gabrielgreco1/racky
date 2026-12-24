"""A porta de entrada no Azure: as funções do Function App e o que roda dentro do contêiner de um nó longo.

`function_app.py` chama `app()`. O pacote `azure-functions` só existe lá, por isso é importado na hora. No contêiner roda
`python -m racky.places.azure.entry job`.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from racky import model
from racky.engine.core import Engine, WebRequest
from racky.engine.worker import InProcess
from racky.places.azure import ports, sign
from racky.places.azure.brake import Brake, OverLimit, Site, limit
from racky.places.azure.names import CHECK
from racky.ports import Message, Place, PlaceError, Unavailable

ROOT = Path(__file__).parents[3]   # onde ficam `racky/`, `pipeline/` e `host.json`
MORE = 31                          # quantas mensagens a mais entram na mesma execução
LEASE = 720                        # segundos que elas ficam comigo: o `functionTimeout` do host.json
WORK = 660                         # segundos de trabalho por execução: sobra um minuto para gravar
AGAIN = 60                         # segundos até tentar de novo quando foi o Azure que não respondeu


@dataclass(frozen=True, slots=True)
class _Inside:
    place: Place
    engine: Engine
    brake: Brake


class Doors:
    """O que cada função faz. O Azure dá a cada função as próprias máquinas, então cada uma monta o seu na primeira chamada."""

    def __init__(self, pipeline: model.Pipeline, env: Mapping[str, str] = os.environ, now: Callable[[], float] = time.time):
        self._pipeline, self._env, self._now = pipeline, env, now
        self._lock = threading.Lock()
        self._inside: dict[str, _Inside] = {}

    def receive(self, request: Any) -> tuple[int, Mapping[str, str], bytes]:
        """Um webhook: (status, cabeçalhos, corpo). Só diz 200 depois que a mensagem está na fila."""
        try:
            inside = self._open("receive")
            inside.brake.count("receive")
            headers = {name.lower(): value for name, value in request.headers.items()}
            path = urllib.parse.urlsplit(request.url).path
            said = inside.engine.receive(WebRequest(request.method, path, dict(request.params), headers, request.get_body()))
        except (Unavailable, OverLimit) as error:
            logging.warning("%s", error)
            return 503, {"retry-after": str(AGAIN)}, b""  # quem mandou guarda e tenta de novo
        return said.status, said.headers, said.body

    def work(self, given: Any) -> None:
        """Uma mensagem da fila, e no modo live as que já esperam: o Azure cobra um segundo inteiro por execução, mesmo que dure 50 ms.

        A que já voltou uma vez vai sozinha e no fim. Se é ela que mata o processo, não leva as outras junto.
        """
        inside = self._open("work")
        queue = inside.place.queue
        first = queue.open(given.id, given.get_body(), given.dequeue_count)
        if first is None:
            return
        try:
            inside.brake.count("work")
        except OverLimit as error:
            logging.warning("%s", error)
            queue.retry(first, 60 * AGAIN)
            return
        deadline = self._now() + WORK
        fresh, again = [], []
        for message in (first, *(queue.receive(MORE, LEASE) if self._pipeline.mode == "live" else ())):
            if CHECK in message.body:
                self._check(inside.place, message)
            else:
                (fresh if message.deliveries == 1 else again).append(message)
        for some in ([fresh] if fresh else []) + [[message] for message in again]:
            self._work(inside, some, deadline)

    def clock(self) -> None:
        inside = self._open("clock")
        try:
            inside.brake.count("clock")
        except OverLimit as error:
            logging.warning("%s", error)
            return
        inside.engine.tick()

    @staticmethod
    def _work(inside: _Inside, messages: list[Message], deadline: float) -> None:
        try:
            inside.engine.work(messages, deadline)
        except Unavailable as error:  # não é culpa da mensagem: volta para a fila sem contar como uma morte dela
            logging.warning("%s", error)
            for message in messages:
                inside.place.queue.retry(message, AGAIN)

    def _check(self, place: Place, message: Message) -> None:
        """Lê cada coisa que o motor usa, com a identidade do pipeline e não com o login da pessoa, e diz que versão está rodando.
        Permissão nova demora a valer e o código antigo demora a sair: tenta de novo até a hora que o pedido diz."""
        asked = message.body[CHECK]
        try:
            if asked["version"] == self._env["RACKY_VERSION"]:
                place.state.put(CHECK, asked["id"], {"missing": self._missing(place)}, ttl=86_400)
                place.queue.ack(message)
                return
        except PlaceError as error:
            logging.warning("The check found a problem: %s", error)
        if self._now() < asked["until"]:
            place.queue.retry(message, 20)
        else:
            place.queue.ack(message)

    def _missing(self, place: Place) -> list[str]:
        place.files.list("code/", limit=1)
        if place.jobs:
            place.jobs.state("none")
        connections = sorted({node.connection for node in self._pipeline.nodes if node.connection})
        return [name for name in connections if place.secrets.get(name) is None]

    def _open(self, function: str) -> _Inside:
        with self._lock:
            if function not in self._inside:
                signer = sign.Signer(sign.managed(self._env), self._now)
                here = place(self._env, signer, "Azure Functions", self._now)
                site = Site(_addresses(self._env).management + self._env["RACKY_SITE"], signer.bearer(sign.MANAGEMENT))
                brake = Brake(here.state, limit(self._pipeline), site.stop, self._now)
                self._inside[function] = _Inside(here, Engine(here, self._pipeline, InProcess(), now=self._now), brake)
            return self._inside[function]


def place(env: Mapping[str, str], signer: sign.Signer, worker: str, now: Callable[[], float] = time.time) -> Place:
    """Os nomes vêm do molde, em `RACKY_*`. `worker` é quem aparece na tela como autor do trabalho."""
    info = {"worker": worker, "address": f"https://{env['WEBSITE_HOSTNAME']}" if "WEBSITE_HOSTNAME" in env else ""}
    return ports.place(env["RACKY_PIPELINE"], _addresses(env), signer, job=env.get("RACKY_JOB", ""), version=env["RACKY_VERSION"], now=now,
                       info=info)


def _addresses(env: Mapping[str, str]) -> ports.Addresses:
    return ports.Addresses.of(env["RACKY_STORAGE"], env["RACKY_VAULT"])


def app() -> Any:
    """O que o Azure procura em `function_app.py`. Nome de função sem hífen: com ele o Azure não deixa desligar uma só.

    As três não têm anotação de tipo: o Azure a resolve com os nomes do módulo, onde `func` não existe, e aí não acharia função nenhuma.
    """
    import azure.functions as func

    pipeline = model.load(ROOT / "pipeline")
    doors = Doors(pipeline)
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
    @made.timer_trigger(arg_name="timer", schedule=schedule(pipeline, time.time()), use_monitor=pipeline.mode == "runs")
    def clock(timer):
        doors.clock()

    return made


def schedule(pipeline: model.Pipeline, now: float) -> str:
    """Quando chamar o relógio, em UTC, com os seis campos do Azure: segundo, minuto, hora, dia, mês, dia da semana.

    O Azure não conhece fuso. No modo runs entram todos os horários até eles se repetirem: quem tem horário de verão ganha as duas horas em
    UTC, e na errada o motor confere e volta para dormir. Sem horário marcado, uma vez por dia, para apagar o que venceu.
    """
    if pipeline.mode == "live":
        return "0 * * * * *"
    timings = [timing for timing in (pipeline.schedule, *(node.timing for node in pipeline.nodes)) if timing]
    slots = {time.gmtime(slot)[3:5] for timing in timings for slot in timing.slots(now, now + _cycle(timing), limit=1440)} or {(3, 0)}
    hours, minutes = (",".join(map(str, sorted({slot[i] for slot in slots}))) for i in (0, 1))
    return f"0 {minutes} {hours} * * *"


def _cycle(timing: model.Timing) -> int:
    """Segundos até as horas em UTC se repetirem. A hora local precisa de um ano, por causa do horário de verão."""
    return math.lcm(timing.every, 86_400) if timing.every else 366 * 86_400


def job(env: Mapping[str, str] = os.environ, now: Callable[[], float] = time.time) -> None:
    """Um nó longo ou com navegador. O pedido está no arquivo que tem o nome desta execução; `infra/job.py` já esperou por ele."""
    here = place(env, sign.Signer(sign.managed(env), now), "Container Apps", now)
    order = here.files.get(ports.job_file(env["CONTAINER_APP_JOB_EXECUTION_NAME"]))
    if order is None:
        raise SystemExit("The order for this job is gone.")
    Engine(here, model.load(ROOT / "pipeline"), InProcess(), now=now).job(json.loads(order)["payload"])


if __name__ == "__main__":
    if sys.argv[1:] != ["job"]:
        raise SystemExit("usage: python -m racky.places.azure.entry job")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    job()
