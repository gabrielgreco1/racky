"""O que o motor não conseguiu registrar: o contêiner não subiu, faltou memória, o tempo acabou. Vem do Cloud Logging, com alguns segundos
de atraso."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable, Mapping
from typing import Any

from racky.places.gcp.api import Google

_MOST = 100
_REQUESTS = 'log_id("run.googleapis.com/requests")'  # o que o próprio Cloud Run anota de cada pedido
_ERROR = re.compile(r"^(?:[\w.]+\.)?([A-Z]\w+)(?::|$)", re.MULTILINE)


def crashes(google: Google, names: Mapping[str, str], since: float) -> list[dict[str, Any]]:
    """`{"at", "where", "kind", "text"}`, o mais novo primeiro. `where` é `receive`, `work` ou o id do nó que tem um contêiner só dele."""
    services = {names[key]: role for key, role in (("worker", "work"), ("receiver", "receive")) if key in names}
    jobs = {name: key.removeprefix("job:") for key, name in names.items() if key.startswith("job:")}
    where = [f'(resource.type="cloud_run_revision" AND resource.labels.service_name=({_any(services)}))']
    if jobs:
        where.append(f'(resource.type="cloud_run_job" AND resource.labels.job_name=({_any(jobs)}))')
    # Um pedido que deu errado já aparece pelo motivo; o que só está na anotação do pedido (o tempo acabou, faltou contêiner) vem com texto.
    start = dt.datetime.fromtimestamp(since, dt.timezone.utc).isoformat().replace("+00:00", "Z")
    wanted = f'timestamp>="{start}" AND severity>=ERROR AND ({" OR ".join(where)}) AND (NOT {_REQUESTS} OR textPayload:*)'
    ask = {"resourceNames": [f"projects/{names['project']}"], "filter": wanted, "orderBy": "timestamp desc", "pageSize": _MOST}
    found = google.call("logs", "POST", "entries:list", json=ask).json().get("entries", ())
    return [_row(one, services | jobs) for one in found]


def _row(entry: Mapping[str, Any], known: Mapping[str, str]) -> dict[str, Any]:
    labels, inside = entry["resource"]["labels"], entry.get("jsonPayload") or {}
    text = str(entry.get("textPayload") or inside.get("message") or "")
    kinds = _ERROR.findall(text) if "Traceback" in text else []
    return {"at": dt.datetime.fromisoformat(entry["timestamp"]).timestamp(), "where": known[labels.get("service_name") or labels["job_name"]],
            "kind": kinds[-1] if kinds else "", "text": text}


def _any(names: Iterable[str]) -> str:
    return " OR ".join(f'"{name}"' for name in names)
