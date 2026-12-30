"""O que cada contêiner faz no Google Cloud, depois que `boot.py` trouxe o código.

receive  serviço público: guarda na fila e responde, sempre, também pausado. Nenhum passo do pipeline roda aqui.
work     serviço fechado. O Pub/Sub entrega uma mensagem por pedido em `/work`, e em `/dead` as que ele desistiu de entregar; o Cloud
         Scheduler bate em `/tick` a cada minuto. O próprio Cloud Run confere a identidade dos dois antes de o pedido chegar.
job      um nó longo ou com navegador, uma vez só.
think    o conserto com o Mac fechado: pede o código novo ao Claude. Não abre o motor nem roda nada do pipeline.
judge    o mesmo conserto: experimenta o código novo.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from racky.engine import start
from racky.engine.core import Engine
from racky.places import repair
from racky.places.gcp import claude, ports
from racky.places.gcp.api import Google
from racky.places.gcp.serve import Answer, Request, Server
from racky.places.gcp.token import METADATA, of_service
from racky.ports import Message, Place

ROOT = Path(__file__).resolve().parents[3]  # onde `boot.py` abriu o código: `racky/` e `pipeline/`
THREADS = 20  # pedidos ao mesmo tempo em quem recebe. Quem trabalha faz um: o código de fora troca a saída do processo inteiro
SECONDS = 600  # quanto um pedido pode durar em quem trabalha, no Cloud Run, no Pub/Sub e no Scheduler
_SPARE = 60  # segundos que sobram para gravar e responder antes de ser cortado
_KEEP = 60  # segundos que quem recebe guarda um segredo na memória


class Doors:
    """O serviço fechado. Responder 2xx confirma a mensagem; qualquer outra resposta faz o Pub/Sub entregar de novo, com espera crescente."""

    def __init__(self, engine: Engine, place: Place, now: Callable[[], float] = time.time):
        self._engine, self._place, self._now = engine, place, now

    def answer(self, request: Request) -> Answer:
        doors = {"/work": self._work, "/dead": self._bury, "/tick": self._tick}
        if request.method != "POST" or request.path not in doors:
            return Answer(404)
        try:
            doors[request.path](request.body)
        except ports.Foreign as error:
            logging.error("%s It was dropped.", error)
        return Answer(204)

    def _work(self, body: bytes) -> None:
        message = self._place.queue.given(json.loads(body))
        if message is None:  # uma cópia do que já terminou
            return
        if "racky" in message.body:
            self._check(message)
        else:
            self._engine.work([message], self._now() + SECONDS - _SPARE)
        if not message.handle.done:
            raise RuntimeError("The engine left a message without an answer.")

    def _bury(self, body: bytes) -> None:
        self._place.queue.bury(json.loads(body))

    def _tick(self, body: bytes) -> None:
        self._place.queue.due()
        self._engine.tick()

    def _check(self, message: Message) -> None:
        """Quem criou o pipeline mandou esta mensagem para saber se tudo funciona com a conta de serviço, e não só com o login da pessoa, e se o
        código que vale agora abriu mesmo."""
        self._engine.swap.look(now=True)
        wanted = sorted({node.connection for node in self._engine.pipeline.nodes if node.connection})
        missing = [name for name in wanted if self._place.secrets.get(name) is None]
        self._place.state.put("check", message.body["racky"], {"version": self._engine.swap.version, "missing": missing}, ttl=86400)
        self._place.queue.ack(message)


def main(role: str, env: Mapping[str, str] = os.environ) -> None:
    logging.basicConfig(level=logging.INFO, handlers=[_lines()])
    if f"@{role}" in repair.READS:
        fix(f"@{role}", env)
        return
    here = place(role, env)
    engine = start.load(here, ROOT / "pipeline")  # antes de a porta abrir: código quebrado nunca toma o lugar do que está funcionando
    if role == "job":
        job(engine, here, env["RACKY_JOB"])
        return
    answer, threads = (engine.receive, THREADS) if role == "receive" else (Doors(engine, here).answer, 1)
    with Server(int(env.get("PORT", "8080")), answer, threads) as server:
        server.serve_forever()


def place(role: str, env: Mapping[str, str], now: Callable[[], float] = time.time) -> Place:
    addresses = json.loads(env.get("RACKY_ADDRESSES", "{}"))
    names = json.loads(env["RACKY_NAMES"])
    # Quem recebe tem poucos segundos para responder ao app, e nunca troca um segredo.
    patience, keep = ({"timeout": 4.0, "tries": 3}, _KEEP) if role == "receive" else ({}, 0)
    google = Google(of_service(addresses.get("metadata", METADATA), now), addresses, **patience)
    # Ver as medidas é uma permissão no projeto inteiro. Aqui dentro o motor só usa o que o State conta: as mensagens que morreram.
    return ports.place(google, env["RACKY_PIPELINE"], names, env["RACKY_VERSION"], now=now, keep=keep, measures=False)


def fix(role: str, env: Mapping[str, str], now: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep) -> None:
    """O tempo é o do papel inteiro: a definição do job dá uns minutos a mais, que são de abrir o contêiner e de o pedido chegar."""
    addresses, names = json.loads(env.get("RACKY_ADDRESSES", "{}")), json.loads(env["RACKY_NAMES"])
    token = of_service(addresses.get("metadata", METADATA), now)
    google = Google(token, addresses)
    try:
        files = ports.FixFiles(google, names["bucket"])
        endpoint = claude.endpoint(token, names["project"]) if role == repair.THINK else None
        repair.run(role, files, _order(files, f"{repair.ORDERS}{env['CLOUD_RUN_EXECUTION']}.json", sleep), repair.SECONDS[role], endpoint)
    finally:
        google.close()


def _order(files: ports.FixFiles, key: str, sleep: Callable[[float], None]) -> dict[str, Any]:
    """Quem começou este contêiner grava o pedido logo depois de saber o nome dele."""
    for _ in range(60):
        if order := files.get(key):
            return json.loads(order)
        sleep(2)
    raise RuntimeError("No order came for this fix.")


def job(engine: Engine, place: Place, file: str) -> None:
    order = place.files.get(file)
    if order is None:
        raise RuntimeError("The order for this job is gone.")
    engine.job(json.loads(order))
    place.files.delete([file])


def _lines() -> logging.Handler:
    """Uma linha de JSON por registro: é como o Cloud Logging sabe o que é erro e não parte um traceback em vinte."""

    class Line(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            return json.dumps({"severity": record.levelname, "message": super().format(record)})

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(Line())
    return handler
