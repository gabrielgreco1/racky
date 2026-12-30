"""As primeiras linhas de cada parte, para a caixa dela no desenho (`Seen.peeks`). Quem chama é a vigia, com uma tela aberta, e um nó só é lido de novo
quando ele terminou outra corrida ou recebeu outro evento.

Num pipeline ao vivo só as fontes têm: o motor não guarda o que saiu de um passo do meio. O que chegou de fora é texto, e a tela o trata assim.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable, Mapping
from typing import Any

from racky.control.look import Seen
from racky.control.parts import Doc, Reader
from racky.engine import trace
from racky.engine.nodes import raw_files
from racky.ports import Place

ROWS = 3
LONG = 200              # letras por valor: a caixa mostra 28


def asks(place: Place, reader: Reader, seen: Seen) -> dict[str, Callable[[], Doc]]:
    """nó → como ler as linhas dele. Os que já estão certos em `seen.peeks` ficam de fora."""
    found: dict[str, tuple[str, Callable[[], Doc]]] = {}
    for run in seen.runs:
        for id, mine in run.get("nodes", {}).items():
            if id not in found and mine.get("state") == "done" and (mine.get("raw") or mine.get("files")):
                found[id] = f"run {run['id']}", (lambda id=id, run=run, mine=mine: _ran(place, reader, id, run["id"], mine))
    for one in seen.feed:
        if one["source"] not in found and one.get("state") == "ok" and not one.get("test"):
            found[one["source"]] = one["key"], (lambda one=one: _came(place, reader, one))
    return {id: (lambda of=of, ask=ask: {**ask(), "of": of}) for id, (of, ask) in found.items() if seen.peeks.get(id, {}).get("of") != of}


def _ran(place: Place, reader: Reader, id: str, run: int, mine: Mapping[str, Any]) -> Doc:
    first = next((file for entry in mine.get("raw") or () for file in raw_files(entry)), None)
    if first is None:
        page = reader.rows(id, run=run, limit=ROWS)
        return {"rows": [_short(row) for row in page.rows], "types": dict(page.types)}
    lines = (place.files.get(first) or b"").splitlines()
    if first.endswith(".json"):
        return {"rows": [_short(json.loads(line).get("body")) for line in lines[:1]], "types": {}, **_request(place, trace.key(first))}
    rows = [json.loads(line) for line in itertools.islice(lines, 1, 1 + ROWS)]
    types = json.loads(lines[0])["types"].get(rows[0][0]) if rows else {}
    return {"rows": [_short(row) for _, row, *_ in rows], "types": types or {}, **_request(place, trace.key(first))}


def _came(place: Place, reader: Reader, one: Mapping[str, Any]) -> Doc:
    sample = reader.sample(one["source"]) or {}
    return {"rows": [_short(sample["body"])] if sample.get("body") else [], "types": {}, **_request(place, one["trace"])}


def _request(place: Place, key: str) -> Doc:
    note = place.state.get("trace", key)
    return {"request": {name: note.data[name] for name in ("method", "address", "status")}} if note else {}


def _short(row: Any) -> Doc:
    """Só o que cabe numa caixa: valores simples, cortados. Um objeto dentro do outro fica para o painel."""
    return {name: value[:LONG] if isinstance(value, str) else value for name, value in (row.items() if isinstance(row, dict) else ())
            if name[:1] != "_" and not isinstance(value, dict | list)}
