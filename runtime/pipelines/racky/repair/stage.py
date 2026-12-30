"""Um pipeline inteiro com linhas já conhecidas, pelo motor de verdade, na memória. É o ensaio de `racky/control/story.py` sem nada que só existe no Mac.

Só as pontas são trocadas: uma fonte entrega as linhas da história, e um destino nunca é chamado, o que ele receberia fica anotado. Passos, junções e
conferências são os do pacote, no processo preso (`run`). Um destino a mais em cada nó mostra o que saiu dele. O relógio é de mentira e pula as esperas.
"""

from __future__ import annotations

import collections
import dataclasses
import itertools
import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from racky import values
from racky.engine.core import STOPPED, Engine
from racky.engine.kit import day
from racky.engine.walk import SEEN
from racky.model import Connector, Node, Pipeline
from racky.ports import ABSENT, ANY, Conflict, Depth, Doc, FileInfo, Message, Place, PlaceError

READ = ("from", "decimal", "day_first", "excel", "unit", "fraction")   # como se lê um valor cru; o da história já está limpo
ROUNDS, JUMP = 600, 30.0      # voltas da fila até desistir, e quantos segundos o relógio pula quando nada é para agora

Rows = list[dict[str, Any]]
Story = Mapping[str, Mapping[str, Sequence[Mapping[str, Any]]]]
Run = Callable[[Mapping[str, Any]], Iterator[dict[str, Any]]]


@dataclass(slots=True)
class Told:
    """O que uma passada deixou."""

    tables: dict[str, Rows] = field(default_factory=dict)          # destino → as linhas que ele teria no fim
    passed: dict[str, Rows] = field(default_factory=dict)          # nó → as linhas que saíram dele, na ordem
    troubles: list[dict[str, Any]] = field(default_factory=list)   # {"node", "kind", "title", "text", "file"?, "line"?, "waiting"}


def play(pipeline: Pipeline, story: Story, now: float, run: Run, room: Path, until: Callable[[], float]) -> Told:
    """`until`: a hora de verdade em que cada pedaço de código tem de ter acabado. `room`: onde ficam as linhas que o código preso pode ler."""
    clock, rehearsal = _Clock(now), _rehearsal(pipeline)
    place = Place("test", pipeline.name, _Files(clock), _State(), _Queue(clock), _Secrets(), None, {"parallel": 1, "keep": str(room / "keep")})
    given = {source.id: {table: [dict(row) for row in (story.get(source.id) or {}).get(table) or ()] for table in source.tables} for source in pipeline.of("source")}
    code = _Code(rehearsal, given, now, run, until)
    engine, people = Engine(place, rehearsal, code, clock), itertools.count(1)
    engine.kit.person = lambda: f"c_{next(people)}"
    try:
        told = Told(troubles=_through(engine, place, rehearsal, clock))
        for node in rehearsal.of("destination"):
            (told.passed if node.id.startswith(SEEN) else told.tables)[node.id.removeprefix(SEEN)] = list(code.wrote.get(node.id, {}).values())
        return told
    finally:
        engine.close()


def _rehearsal(pipeline: Pipeline) -> Pipeline:
    """O mesmo desenho sem o que fala com o mundo: sem login, sem horário e sem avisos."""
    nodes, connectors = [], dict(pipeline.connectors)
    for node in pipeline.nodes:
        if node.kind == "source":
            old = connectors[node.connector or ""]
            gives = {table: {**what, "fields": _named({**(what.get("fields") or {}), **node.add.get(table, {})}, node.key or what.get("key") or ())}
                     for table, what in old.gives.items()}
            connectors[node.id] = Connector(app=old.app, title=old.title, logo="", asks={"every": "1m"}, gives=gives, folder=pipeline.folder)
            node = dataclasses.replace(node, connector=node.id, config={}, add={}, webhook=False, timing=None, runs="function")
        nodes.append(dataclasses.replace(node, connection=None))
    connectors[SEEN] = Connector(app=SEEN, title="Seen", logo="", writes={"how": ["append"]}, folder=pipeline.folder)
    nodes += [Node(id=f"{SEEN}{node.id}", kind="destination", title=node.title, after=(node.id,), connector=SEEN, how="append")
              for node in pipeline.nodes if node.kind != "destination"]
    return dataclasses.replace(pipeline, nodes=tuple(nodes), connectors=connectors, alerts=(), schedule=None, limits={"events_per_day": 10_000_000})


def _named(fields: Mapping[str, Mapping[str, Any]], key: Sequence[str]) -> dict[str, dict[str, Any]]:
    """As colunas de uma tabela, já com os nomes delas. Só a chave é obrigatória."""
    return {column: {name: value for name, value in how.items() if name not in READ and (name != "needed" or column in key)} for column, how in fields.items()}


def _through(engine: Engine, place: Place, pipeline: Pipeline, clock: _Clock) -> list[dict[str, Any]]:
    """Faz tudo andar até não haver mais nada para fazer. Devolve o que deu errado."""
    if pipeline.mode == "runs":
        engine.start_run("test")
        _drain(engine, place, pipeline, clock)
    else:
        for source in pipeline.of("source"):
            place.queue.send([{"t": "poll", "source": source.id, "slot": str(int(clock.at))}])
            _drain(engine, place, pipeline, clock)
            clock.at += 1
    found = [{**doc.data, "id": doc.key} for doc in place.state.list("incident") if doc.data["state"] == "open"]
    for run in place.state.list("run", limit=5):
        known = {one["node"] for one in found}
        found += [{**node["error"], "node": id} for id, node in run.data["nodes"].items() if node.get("error") and id not in known]
    for file in place.files.list("logs/"):
        found += [{"node": "", "kind": "engine", "title": "Racky could not finish the test", "text": line["text"]}
                  for line in values.from_lines(place.files.get(file.key) or b"") if line["text"].startswith(STOPPED)]
    return found


def _drain(engine: Engine, place: Place, pipeline: Pipeline, clock: _Clock) -> None:
    for _ in range(ROUNDS):
        while messages := place.queue.receive(10, 90):
            engine.work(messages, clock.at + 60)
        engine.tick()
        if not place.queue.depth().waiting and all(engine.flush.due(node) is None for node in pipeline.of("destination")):
            return
        if messages := place.queue.receive(10, 90):
            engine.work(messages, clock.at + 60)
        else:
            clock.at += JUMP


class _Code:
    """O `Code` do motor numa passada."""

    def __init__(self, pipeline: Pipeline, story: Story, now: float, run: Run, until: Callable[[], float]):
        self._pipeline, self._story, self._now, self._run, self._until = pipeline, story, now, run, until
        self.wrote: dict[str, dict[str, dict[str, Any]]] = collections.defaultdict(dict)    # destino → id da linha → a linha
        self._newest: dict[tuple[str, str], int] = {}

    def run(self, job: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        node, do = job["node"]["id"], job["do"]
        if do in ("step", "check"):
            yield from self._run({**job, "now": self._now, "day": day(self._now, self._pipeline.zone), "deadline": self._until()})
            return
        if do == "fetch":
            tables = {table: values.encode(rows) for table, rows in self._story.get(node, {}).items() if rows}
            yield {"page": {"tables": tables, "cursor": None, "requests": []}}
        elif do == "write":
            self._write(node, job["table"], values.decode(job["batch"]))
        else:
            yield {"value": len(self.wrote[node]) if do == "count" else None}
        yield {"done": {"seconds": 0, "requests": []}}

    def _write(self, node: str, table: Mapping[str, Any], rows: Rows) -> None:
        """Como um banco faria: a versão mais nova de cada linha vale, e a coluna que não veio fica como estava."""
        kept = self.wrote[node]
        for id, row in zip(table["ids"], rows):
            version, gone = row.pop("_v", 0), row.pop("_deleted", False)
            if self._newest.get((node, id), version - 1) >= version:
                continue
            self._newest[node, id] = version
            if gone:
                kept.pop(id, None)
            else:
                kept[id] = {**kept.get(id, {}), **row}


# Um lugar que some no fim ------------------------------------------------------------------------------------------------------------------
class _Clock:
    def __init__(self, at: float):
        self.at = at

    def __call__(self) -> float:
        return self.at


class _Files:
    def __init__(self, clock: _Clock):
        self._all: dict[str, tuple[bytes, float]] = {}
        self._clock = clock

    def put(self, key: str, data: bytes, *, if_absent: bool = False, type: str = "application/octet-stream") -> bool:
        if if_absent and key in self._all:
            return False
        self._all[key] = bytes(data), self._clock.at
        return True

    def get(self, key: str) -> bytes | None:
        return self._all[key][0] if key in self._all else None

    def list(self, prefix: str, *, after: str = "", limit: int = 1000) -> list[FileInfo]:
        keys = sorted(key for key in self._all if key.startswith(prefix) and key > after)
        return [FileInfo(key, len(self._all[key][0]), self._all[key][1]) for key in keys[:limit]]

    def delete(self, keys: Iterable[str]) -> None:
        for key in keys:
            self._all.pop(key, None)


class _State:
    """Nada vence aqui: uma passada dura minutos."""

    def __init__(self) -> None:
        self._all: dict[str, dict[str, tuple[str, int]]] = collections.defaultdict(dict)
        self._made = 0

    def get(self, part: str, key: str) -> Doc | None:
        found = self._all[part].get(key)
        return Doc(key, json.loads(found[0]), str(found[1])) if found else None

    def put(self, part: str, key: str, data: Mapping[str, Any], *, expect: Any = ANY, ttl: int | None = None) -> str:
        self._check(part, key, expect)
        self._made += 1
        self._all[part][key] = values.dumps(data), self._made
        return str(self._made)

    def add(self, part: str, key: str, amounts: Mapping[str, int], *, ttl: int | None = None) -> dict[str, Any]:
        old = doc.data if (doc := self.get(part, key)) else {}
        new = {**old, **{name: old.get(name, 0) + amount for name, amount in amounts.items()}}
        self.put(part, key, new)
        return new

    def delete(self, part: str, key: str, *, expect: Any = ANY) -> None:
        if expect is not ANY:
            self._check(part, key, expect)
        self._all[part].pop(key, None)

    def list(self, part: str, *, after: str = "", until: str | None = None, limit: int = 100) -> list[Doc]:
        keys = sorted(key for key in self._all[part] if key > after and (until is None or key <= until))
        return [doc for key in keys[:limit] if (doc := self.get(part, key))]

    def tidy(self, now: float) -> int:
        return 0

    def _check(self, part: str, key: str, expect: Any) -> None:
        found = self._all[part].get(key)
        if expect is not ANY and (str(found[1]) if found else ABSENT) != expect:
            raise Conflict(f"{part}/{key} changed")


class _Queue:
    def __init__(self, clock: _Clock):
        self._clock, self._ids = clock, itertools.count(1)
        self._all: dict[str, list[Any]] = {}      # id → [corpo, a hora de entregar, entregas]

    def send(self, bodies: Sequence[Mapping[str, Any]], *, delay: int = 0) -> None:
        for body in bodies:
            self._all[str(next(self._ids))] = [values.dumps(body), self._clock.at + delay, 0]

    def receive(self, limit: int, lease: int) -> list[Message]:
        ready = [id for id, one in self._all.items() if one[1] <= self._clock.at][:limit]
        for id in ready:
            self._all[id][1:] = [self._clock.at + lease, self._all[id][2] + 1]
        return [Message(id, json.loads(self._all[id][0]), id, self._all[id][2]) for id in ready]

    def ack(self, message: Message) -> None:
        self._all.pop(message.id, None)

    def retry(self, message: Message, delay: int) -> None:
        if message.id in self._all:
            self._all[message.id][1] = self._clock.at + delay

    def depth(self) -> Depth:
        return Depth(len(self._all), 0, 0)

    def dead(self, limit: int) -> list[Message]:
        return []

    def redrive(self, limit: int) -> int:
        return 0


class _Secrets:
    """Um ensaio não entra em conta nenhuma."""

    def get(self, name: str) -> dict[str, Any] | None:
        return None

    def put(self, name: str, value: Mapping[str, Any]) -> None:
        raise PlaceError("a test keeps no sign-in")
