"""O que a AWS chama. Cada função da Lambda entra por um `def` daqui, e a tarefa do Fargate por `python -m racky.places.aws.entry job`.

receive  o endereço público: guarda na fila e responde. Nenhum passo do pipeline roda aqui.
work     a fila, o relógio (`{"racky": "tick"}`) e a conferência depois de criar (`{"racky": "check"}`).
brake    o alarme de gasto e o recomeço dele (`{"racky": "arm"}`).
job      o que não cabe na função: passo longo ou navegador.
think    o conserto com o Mac fechado: pede o código novo ao Claude. Não abre o motor nem roda nada do pipeline.
judge    o mesmo conserto: experimenta o código novo, sem internet.
"""

from __future__ import annotations

import base64
import functools
import json
import logging
import math
import os
import signal
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

from racky.engine import start
from racky.engine.core import Engine, WebRequest
from racky.places import repair
from racky.places.aws import claude, ports
from racky.places.aws import brake as switches
from racky.places.aws.api import Access
from racky.places.aws.sign import inside
from racky.ports import Message, Place, Unavailable

ROOT = Path(__file__).resolve().parents[3]  # onde o zip foi aberto: `racky/` e `pipeline/`
SPARE = 10    # segundos que sobram para gravar e responder antes de a AWS matar a função
AFTER = 30    # segundos depois do fim da função até o que ela segurava voltar para a fila; o motor já soltou as fichas 10 antes
PARALLEL = 8  # chamadas ao mesmo tempo ao DynamoDB e ao S3
FIRST_WAIT, LONGEST_WAIT = 30, 900
HURRY = os.environ.get("_HANDLER", "").endswith(".receive")  # quem responde a um app tem poucos segundos


def receive(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """O pedido de um app, no formato 2.0 do endereço da função."""
    query, body = dict(urllib.parse.parse_qsl(event["rawQueryString"], keep_blank_values=True)), event.get("body") or ""
    answer = _engine().receive(WebRequest(
        event["requestContext"]["http"]["method"], event["rawPath"], query, event["headers"],
        base64.b64decode(body) if event["isBase64Encoded"] else body.encode()))
    return {"statusCode": answer.status, "headers": dict(answer.headers), "isBase64Encoded": True,
            "body": base64.b64encode(answer.body).decode()}


def work(event: dict[str, Any], context: Any) -> dict[str, Any] | None:
    if event.get("racky") == "check":
        return _check()
    if event.get("racky") == "tick":
        _engine().tick()
        return None
    queue = _place().queue
    messages = queue.given(event["Records"])
    ready = [message for message in messages if message.handle.ready]
    try:
        if ready:
            left = context.get_remaining_time_in_millis() / 1000
            queue.hold(ready, math.ceil(left) + AFTER)
            _engine().work(ready, time.time() + left - SPARE)
    except Exception:  # o que já terminou não volta por causa do que falhou
        logging.exception("The engine stopped in the middle of a batch")
    return {"batchItemFailures": [{"itemIdentifier": message.id} for message in messages if _left(queue, message)]}


def brake(event: dict[str, Any], context: Any) -> None:
    """Não abre o motor, que pode ser justamente o que está com defeito."""
    if "alarmData" in event:
        logging.error("Racky slowed this pipeline down: it was costing too much. %s", event["alarmData"]["state"]["reason"])
        switches.slow(_access(), _names())
    else:
        switches.arm(_access(), _names())


def think(event: dict[str, Any], context: Any) -> None:
    access = _access()
    _fix(repair.THINK, event, context, claude.endpoint(access.login, access.region))


def judge(event: dict[str, Any], context: Any) -> None:
    _fix(repair.JUDGE, event, context)


def _fix(role: str, job: dict[str, Any], context: Any, endpoint: Any = None) -> None:
    left = context.get_remaining_time_in_millis() / 1000
    repair.run(role, ports.FixFiles(_access(), _names()["bucket"]), job, int(left - SPARE), endpoint)


def main(do: str) -> int:
    """No contêiner. `job` cuida e `node` trabalha, em outro processo: assim quem trava é parado na hora, e falta de memória vira um erro
    com nome."""
    logging.basicConfig(handlers=[_lines()])
    node = os.environ["RACKY_NODE"]
    if do == "node":
        try:
            _engine().job(_payload())
        except Exception:
            logging.exception("%s stopped on an error", node)
            return 1
        return 0
    engine = _engine()
    engine.swap.look(now=True)  # um conserto pode ter mudado o tempo deste nó
    seconds = engine.pipeline.node(node).timeout + SPARE
    try:
        code = subprocess.run([sys.executable, "-m", "racky.places.aws.entry", "node"], cwd=ROOT, timeout=seconds).returncode
    except subprocess.TimeoutExpired:
        logging.error("%s did not finish in %d seconds", node, seconds, extra={"errorType": "Timeout"})
        return 124
    if code == -signal.SIGKILL:
        logging.error("%s needed more memory than the container has", node, extra={"errorType": "OutOfMemory"})
    elif code < 0:
        logging.error("%s was stopped by signal %d", node, -code, extra={"errorType": "Crash"})
    return abs(code)


@functools.cache
def _names() -> dict[str, str]:
    """Os nomes que o molde pôs no ambiente: RACKY_BUCKET vira `bucket`, igual a `Deployment.names`."""
    return {name[6:].lower(): value for name, value in os.environ.items() if name.startswith("RACKY_")}


@functools.cache
def _access() -> Access:
    patience = {"timeout": 3.0, "tries": 2} if HURRY else {}
    return Access(inside(), os.environ["AWS_REGION"], endpoint=os.environ.get("AWS_ENDPOINT_URL", ""), **patience)


@functools.cache
def _place() -> Place:
    names = _names()
    info = {"version": names["version"], "parallel": PARALLEL, "worker": "AWS Fargate" if "node" in names else "AWS Lambda"}
    return ports.place(_access(), names["pipeline"], names, keep=60 if HURRY else 0, info=info)


@functools.cache
def _engine() -> Engine:
    return start.load(_place(), ROOT / "pipeline")


def _left(queue: ports.SqsQueue, message: Message) -> bool:
    """Falta trabalhar esta? A que não disse quando volta espera um pouco mais a cada vez, em vez do prazo inteiro da fila."""
    if not message.handle.done and not message.handle.waits:
        queue.retry(message, min(LONGEST_WAIT, FIRST_WAIT * 2 ** min(message.deliveries - 1, 10)))
    return not message.handle.done


def _check() -> dict[str, Any]:
    """Lê cada coisa que o motor usa, com o papel da função e não com o login da pessoa, e abre o código que vale agora."""
    engine, place = _engine(), _place()
    engine.swap.look(now=True)
    place.files.list("code/", limit=1)
    place.queue.depth()
    connections = sorted({node.connection for node in engine.pipeline.nodes if node.connection})
    return {"version": engine.swap.version, "missing": [name for name in connections if place.secrets.get(name) is None]}


def _payload() -> dict[str, Any]:
    payload = json.loads(os.environ["RACKY_JOB"])
    if "racky" not in payload:
        return payload
    data = _place().files.get(payload["racky"]["file"])
    if data is None:
        raise Unavailable("The input of this job is gone.")
    return json.loads(data)


def _lines() -> logging.Handler:
    """Uma linha JSON por erro, com os nomes que a Lambda usa: `crashes.py` lê as duas do mesmo jeito."""
    class Line(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            kind, error, _ = record.exc_info or (None, None, None)
            line = {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)), "level": record.levelname,
                    "message": record.getMessage(), "errorType": kind.__name__ if kind else getattr(record, "errorType", None)}
            if record.exc_info:
                line |= {"errorMessage": str(error), "stackTrace": self.formatException(record.exc_info).splitlines()}
            return json.dumps({name: value for name, value in line.items() if value is not None})
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(Line())
    return handler


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
