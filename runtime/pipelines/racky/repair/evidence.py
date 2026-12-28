"""O que um conserto tem para comparar: as linhas da última vez boa e as que estão esperando, lidas do lugar onde o pipeline roda.

Serve ao serviço e à nuvem: só fala com `Place`. Tudo daqui veio de fora, e é dado.
"""

from __future__ import annotations

import collections
import gzip
import itertools
import json
import math
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from racky import values
from racky.model import Node, Pipeline
from racky.ports import FileInfo, Place

ROWS = 5000        # linhas de cada fonte
FILES, DAYS = 120, 21   # arquivos crus que se abre de uma fonte ao vivo, e até quantos dias atrás
HELD = 200         # eventos e linhas esperando
RUNS = 40          # corridas em que se procura uma boa

Rows = list[dict[str, Any]]


@dataclass(slots=True)
class Raw:
    """Uma coisa que chegou, como chegou: um aviso inteiro (`event`), ou linhas de uma página ainda com os nomes do app."""

    at: float
    event: dict[str, Any] | None = None
    rows: list[tuple[str, dict[str, Any]]] = field(default_factory=list)   # (tabela, linha)


@dataclass(slots=True)
class Past:
    """`good` e `earlier`: {fonte: linhas já limpas, com `_table`} de uma corrida que deu certo e da de antes dela. `stopped`: as da que falhou.
    `raw` e `held`, num pipeline ao vivo: {fonte: o que chegou}, para limpar com o código de cada lado. `lost`: exemplos do que veio sem a coluna que sumiu."""

    good: dict[str, Rows] = field(default_factory=dict)
    earlier: dict[str, Rows] = field(default_factory=dict)
    stopped: dict[str, Rows] = field(default_factory=dict)
    raw: dict[str, list[Raw]] = field(default_factory=dict)
    held: dict[str, list[Raw]] = field(default_factory=dict)
    lost: dict[str, list[Raw]] = field(default_factory=dict)
    kept: dict[str, Rows] = field(default_factory=dict)       # as linhas de agora de cada fonte com `keep`


def past(place: Place, pipeline: Pipeline, incident: str, now: float) -> Past:
    found = Past()
    sources = pipeline.of("source")
    doc = place.state.get("incident", incident)
    gone = doc.data if doc and doc.data.get("kind") == "shape" else {}
    files = [one["file"] for one in gone.get("examples") or () if one.get("file")]
    found.lost = {gone["node"]: [one for file in files if (one := _open(place, file, None))]} if files else {}
    if pipeline.mode == "runs":
        for source in sources:
            both = itertools.islice(_ran(place, source.id, good=True), 2)
            found.good[source.id], found.earlier[source.id] = (*both, [], [])[:2]
        number = doc.data.get("run") if doc else None
        for source in sources:
            found.stopped[source.id] = next(_ran(place, source.id, good=False, run=number), [])
        return found
    held, skip = _held(place, incident)
    for source in sources:
        found.held[source.id] = held.get(source.id, [])
        found.raw[source.id] = _came(place, source, skip, now, gone["first"] if gone.get("node") == source.id else math.inf)
        if source.keep:
            found.kept[source.id] = _kept(place, source)
    return found


def answers(place: Place, node: str) -> list[dict[str, Any]]:
    """As últimas respostas cruas de quando esta fonte deu certo, na forma de `samples/calls.json`: as da última corrida boa ou, ao vivo, as guardadas."""
    for doc in place.state.list("run", limit=RUNS):
        if (doc.data["nodes"].get(node) or {}).get("state") == "done":
            files = place.files.list(f"runs/{doc.data['id']}/{node}/answers/")
            if files:
                return _answers(place, files)
    return _answers(place, place.files.list(f"answers/{node}/"))


def _answers(place: Place, files: Iterable[FileInfo]) -> list[dict[str, Any]]:
    return [json.loads(data) for file in files if (data := place.files.get(file.key))]


# Corridas ------------------------------------------------------------------------------------------------------------------------------------
def _ran(place: Place, node: str, *, good: bool, run: int | None = None) -> Iterator[Rows]:
    """As linhas que saíram deste nó, da corrida mais nova para trás. `good`: só das que chegaram ao fim; senão, só das que falharam."""
    for doc in place.state.list("run", limit=RUNS):
        mine = doc.data["nodes"].get(node) or {}
        this = doc.data["state"] == "done" if good else doc.data["state"] == "failed" and (run is None or doc.data["id"] == run)
        if mine.get("state") == "done" and this:
            yield rows_in(place, mine.get("files") or [])


def rows_in(place: Place, files: list[str]) -> Rows:
    """As linhas destes arquivos de uma corrida, com os tipos de volta."""
    found: Rows = []
    for file in files:
        head, *lines = values.from_lines(place.files.get(file) or b"{}")
        found += values.decode({"types": head.get("types"), "rows": lines})
        if len(found) >= ROWS:
            break
    return found[:ROWS]


# Ao vivo -------------------------------------------------------------------------------------------------------------------------------------
def _held(place: Place, incident: str) -> tuple[dict[str, list[Raw]], set[str]]:
    """({fonte: o que está esperando neste incidente}, os arquivos de tudo isso)."""
    found, skip = collections.defaultdict[str, list[Raw]](list), set[str]()
    for doc in place.state.list(f"held:{incident}", limit=HELD):
        if file := doc.data.get("file"):
            skip.add(file)
            if one := _open(place, file, doc.data.get("only")):
                found[doc.data["source"]].append(one)
    about = place.state.get("incident", incident)
    skip |= {one["file"] for one in (about.data.get("examples") or () if about else ()) if one.get("file")}
    return found, skip


def _came(place: Place, source: Node, skip: set[str], now: float, until: float) -> list[Raw]:
    """O que chegou nos últimos dias e não está esperando nada, do mais antigo para o mais novo. `until`: daí em diante já veio sem uma coluna."""
    found: list[Raw] = []
    total = opened = 0
    for day in range(-1, DAYS):       # o dia de amanhã existe quando o relógio do lugar está na frente
        prefix = f"raw/{source.id}/{time.strftime('%Y-%m-%d', time.gmtime(now - day * 86400))}/"
        files = sorted(place.files.list(prefix), key=lambda one: -one.modified)
        for file in files:
            if file.key in skip or file.modified >= until or opened >= FILES or total >= ROWS:
                continue
            opened += 1
            if (one := _open(place, file.key, None)) and one.at < until:
                found.append(one)
                total += len(one.rows) or 1
        if total >= ROWS or opened >= FILES:
            break
    return sorted(found, key=lambda one: one.at)


def _open(place: Place, file: str, only: list[int] | None) -> Raw | None:
    data = place.files.get(file)
    if data is None:
        return None
    if not file.endswith(".jsonl"):
        event = json.loads(data)
        return Raw(event.get("at") or 0, event=event)
    head, *lines = values.from_lines(data)
    some = [lines[at] for at in only if at < len(lines)] if only is not None else lines
    return Raw(head["at"], rows=[(table, values.decode({"types": head["types"].get(table), "rows": [row]}, cells=True)[0]) for table, row, *_ in some])


def _kept(place: Place, source: Node) -> Rows:
    doc = place.state.get("keep", "all")
    one = doc.data["sources"].get(source.id) if doc else None
    data = place.files.get(one["file"]) if one else None
    if data is None:
        return []
    kept = json.loads(gzip.decompress(data))
    return values.decode({"types": kept["types"], "rows": kept["rows"][-ROWS:]})
