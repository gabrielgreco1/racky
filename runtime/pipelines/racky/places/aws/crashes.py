"""O que o motor não conseguiu registrar: a função não abriu, passou do tempo, faltou memória, o contêiner morreu. Vem do log da AWS.

Os grupos só recebem de WARN para cima (`template._function`), e a tarefa escreve no mesmo formato JSON (`entry._lines`).
"""

from __future__ import annotations

import collections
import json
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from racky.places import repair
from racky.places.aws import template
from racky.places.aws.api import Access, Refused
from racky.places.base import Deployment

_MOST = 200    # linhas por função, as mais novas
_PAGES = 20    # de até 1 MB cada: um erro que se repete sem parar não segura a tela
_LONG = 3000   # letras do caminho no código, que termina no lugar do erro
_PLATFORM = {"timeout": ("Timeout", "It ran out of time, so AWS stopped it."),
             "Runtime.OutOfMemory": ("OutOfMemory", "It needed more memory than it has, so AWS stopped it.")}


def crashes(access: Access, deployment: Deployment, since: float) -> list[dict[str, Any]]:
    """`{"at", "where", "kind", "text"}`, o mais novo primeiro. `where`: receive, work, brake, job, ou quem conserta: @think e @judge."""
    places = ["receive", "work", "brake", "job", *([repair.THINK, repair.JUDGE] if "think" in deployment.names else [])]
    found = [crash for where in places for crash in _of(where, _lines(access, template.log(deployment.pipeline, where.lstrip("@")), since))]
    return sorted(found, key=lambda crash: crash["at"], reverse=True)


def _lines(access: Access, group: str, since: float) -> Iterable[tuple[float, str]]:
    ask = {"logGroupName": group, "startTime": int(since * 1000), "filterPattern": "?ERROR ?CRITICAL ?platform"}
    lines: collections.deque[tuple[float, str]] = collections.deque(maxlen=_MOST)
    for _ in range(_PAGES):
        try:
            page = access.call("logs", "FilterLogEvents", **ask)
        except Refused as error:
            if error.kind == "ResourceNotFoundException":  # só existe grupo do que este pipeline tem
                break
            raise
        lines += [(event["timestamp"] / 1000, event["message"]) for event in page["events"]]
        if not page.get("nextToken"):
            break
        ask["nextToken"] = page["nextToken"]
    return lines


def _of(where: str, lines: Iterable[tuple[float, str]]) -> Iterator[dict[str, Any]]:
    """Uma falha por execução: quando o nosso código chegou a dizer o que houve, o resumo da AWS sobre ela não acrescenta nada."""
    told, sums = set(), {}
    for at, text in lines:
        line = _json(text)
        if str(line.get("type")).startswith("platform."):
            record = line.get("record", {})
            sums.setdefault(record.get("requestId"), {"at": at, "where": where, **_platform(record)})
        elif line.get("level") in ("ERROR", "CRITICAL"):
            told.add(line.get("requestId"))
            yield {"at": at, "where": where, "kind": line.get("errorType") or "", "text": _text(line)}
    yield from (crash for id, crash in sums.items() if id not in told)


def _platform(record: Mapping[str, Any]) -> dict[str, str]:
    error, status = record.get("errorType") or "", record.get("status") or ""
    unknown = "Crash", f"It stopped before our code could say why. AWS says: {error or status}."
    kind, text = _PLATFORM.get(error) or _PLATFORM.get(status) or unknown
    return {"kind": kind, "text": text}


def _text(line: Mapping[str, Any]) -> str:
    said = ": ".join(dict.fromkeys(str(line[name]) for name in ("message", "errorMessage") if line.get(name)))
    trace = "\n".join(str(one).rstrip() for one in line.get("stackTrace") or ())
    return f"{said[:1000]}\n{trace[-_LONG:]}".strip()


def _json(text: str) -> dict[str, Any]:
    try:
        line = json.loads(text)
    except ValueError:  # um `print` do código da pessoa
        return {}
    return line if isinstance(line, dict) else {}
