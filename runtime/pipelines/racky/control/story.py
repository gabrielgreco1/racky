"""Um pipeline inteiro com linhas inventadas, pelo motor de verdade, num lugar deste Mac que some no fim.

Só as pontas são trocadas: uma fonte entrega as linhas da história com os nomes e as chaves dela, e um destino nunca é chamado, o que ele receberia
fica anotado. Passos, junções e conferências são os da pasta, no processo preso. Um destino a mais em cada nó mostra o que saiu dele. O relógio é
de mentira e pula as esperas do motor, e cada passo recebe sempre a mesma hora: a mesma história tem de dar o mesmo resultado.
"""

from __future__ import annotations

import collections
import dataclasses
import itertools
import json
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from racky import checks, clean, values
from racky.engine import worker
from racky.engine.core import STOPPED, Engine
from racky.engine.kit import day, digest
from racky.engine.walk import SEEN
from racky.model import Connector, Node, Pipeline
from racky.places import mac
from racky.places.mac.sandbox import Sandboxed
from racky.ports import Place

READ = ("from", "decimal", "day_first", "excel", "unit", "fraction")   # como se lê um valor cru; o da história já está limpo
DATES = 12                    # datas marcadas que uma passada visita
ROUNDS, JUMP = 600, 30.0      # voltas da fila até desistir, e quantos segundos o relógio pula quando nada é para agora
STEP = 60.0                   # segundos de verdade para cada pedaço de código

Rows = list[dict[str, Any]]
Story = Mapping[str, Mapping[str, Sequence[Mapping[str, Any]]]]


@dataclass(slots=True)
class Told:
    """O que uma passada deixou."""

    tables: dict[str, Rows] = field(default_factory=dict)       # destino → as linhas que ele teria no fim
    passed: dict[str, Rows] = field(default_factory=dict)       # nó → as linhas que saíram dele, na ordem
    columns: dict[str, set[str]] = field(default_factory=dict)  # nó com código → as colunas que ele escreveu, também as que nunca tiveram valor
    logs: list[tuple[str, str, str]] = field(default_factory=list)      # (nó, nível, texto) do `ctx.log`
    troubles: list[dict[str, Any]] = field(default_factory=list)        # {"node", "kind", "title", "text", "file"?, "line"?, "waiting"}
    asks: list[str] = field(default_factory=list)               # os passos que marcam datas com `ctx.again`
    later: list[Later] = field(default_factory=list)            # o que aconteceu em cada data marcada, sem nada chegar


@dataclass(frozen=True, slots=True)
class Later:
    """Uma data que um passo marcou, e o que ela mudou."""

    at: float
    changes: list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]]    # (destino, a linha antes, a linha depois)
    troubles: list[dict[str, Any]]                                             # os que apareceram só aqui
    steps: set[str]                                                            # quem a marcou


class Stage:
    """O palco: a mesma proteção e a mesma hora para todas as passadas de um teste. Termine com `close`."""

    def __init__(self, pipeline: Pipeline, story: Story, now: float, packages: Path | None = None):
        self.now, self.packages = now, packages
        self.pipeline = _rehearsal(pipeline)
        self.story = {source.id: {table: _added((story.get(source.id) or {}).get(table) or (), source.add.get(table, {})) for table in source.tables}
                      for source in pipeline.of("source")}
        self._folder = tempfile.TemporaryDirectory(prefix="racky-story-")
        self._homes = itertools.count(1)
        self.sandbox = Sandboxed(Path(self._folder.name).resolve() / "scratch", most=2)

    def close(self) -> None:
        self.sandbox.close()
        self._folder.cleanup()

    def play(self, *, without: str = "", backwards: bool = False, later: bool = False) -> Told:
        """Uma passada, do zero. `without`: como se esta fonte não tivesse trazido nada. `backwards`: a última fonte chega primeiro. `later`: e depois o
        relógio vai a cada data que os passos marcaram; as tabelas são as de antes disso."""
        root, clock = Path(self._folder.name).resolve(), _Clock(self.now)
        pipeline = dataclasses.replace(self.pipeline, nodes=tuple(reversed(self.pipeline.nodes))) if backwards else self.pipeline
        place = mac.place(pipeline.name, root / str(next(self._homes)), _NoVault(), clock)
        place.state.database.read("PRAGMA synchronous=OFF")  # some no fim: não precisa aguentar uma queda de luz, e fica dez vezes mais rápido
        # A pasta das linhas guardadas é uma só: com outra, cada passada abriria outro processo, e o que um passo guarda na memória não apareceria.
        place = dataclasses.replace(place, info={**place.info, "keep": str(root / "keep"), "parallel": 1}, files=_Dated(place.files, clock))
        code = _Code(self, {id: tables for id, tables in self.story.items() if id != without})
        engine = Engine(place, pipeline, code, clock)
        people = itertools.count(1)
        engine.kit.person = lambda: f"c_{next(people)}"
        try:
            told = Told(columns=code.columns, logs=code.logs)
            _through(engine, place, pipeline, clock)
            told.troubles += _wrong(place)
            told.asks += [node.id for node in pipeline.nodes if engine.dates.uses(node)]
            for node in pipeline.of("destination"):
                rows = list(code.wrote.get(node.id, {}).values())
                (told.passed if node.id.startswith(SEEN) else told.tables)[node.id.removeprefix(SEEN)] = rows
            if later:
                told.passed, code.logs, code.columns = {id: [*rows] for id, rows in told.passed.items()}, [], collections.defaultdict(set)
                told.later += _dates(engine, place, pipeline, clock, code, told)
            return told
        finally:
            engine.close()
            mac.close(place)


def _added(rows: Sequence[Mapping[str, Any]], add: Mapping[str, Mapping[str, Any]]) -> Rows:
    """As linhas da história. Uma coluna de `add` que ela não diz pelo nome sai de onde sairia de verdade: de dentro da linha da planilha."""
    return [{**clean.item(row, {column: how for column, how in add.items() if column not in row})[0], **row} for row in rows]


def _rehearsal(pipeline: Pipeline) -> Pipeline:
    """O mesmo desenho sem o que fala com o mundo: sem login, sem horário e sem avisos, que `harness` confere olhando as linhas."""
    nodes, connectors = [], dict(pipeline.connectors)
    for node in pipeline.nodes:
        if node.kind == "source":
            old = connectors[node.connector or ""]
            gives = {table: {**what, "fields": _named({**(what.get("fields") or {}), **node.add.get(table, {})}, node.key or what.get("key") or ())}
                     for table, what in old.gives.items()}
            connectors[node.id] = Connector(app=old.app, title=old.title, logo="", asks={"every": "1m"}, gives=gives, folder=pipeline.folder)
            node = dataclasses.replace(node, connector=node.id, connection=None, config={}, add={}, webhook=False, timing=None, runs="function")
        nodes.append(dataclasses.replace(node, connection=None))
    connectors[SEEN] = Connector(app=SEEN, title="Seen", logo="", writes={"how": ["append"]}, folder=pipeline.folder)
    nodes += [Node(id=f"{SEEN}{node.id}", kind="destination", title=node.title, after=(node.id,), connector=SEEN, how="append")
              for node in pipeline.nodes if node.kind != "destination"]
    return dataclasses.replace(pipeline, nodes=tuple(nodes), connectors=connectors, alerts=(), schedule=None, limits={"events_per_day": 10_000_000})


def _named(fields: Mapping[str, Mapping[str, Any]], key: Sequence[str]) -> dict[str, dict[str, Any]]:
    """As colunas de uma tabela, já com os nomes delas. Só a chave é obrigatória: o app manda muita coisa que esta história não precisa inventar."""
    return {column: {name: value for name, value in how.items() if name not in READ and (name != "needed" or column in key)} for column, how in fields.items()}


def _through(engine: Engine, place: Place, pipeline: Pipeline, clock: _Clock) -> None:
    """Faz tudo andar até não haver mais nada para fazer."""
    sources = pipeline.of("source")
    if pipeline.mode == "runs":
        engine.start_run("test")
        _drain(engine, place, pipeline, clock)
    else:
        for source in sources:           # uma de cada vez: é a ordem que a terceira passada inverte
            place.queue.send([{"t": "poll", "source": source.id, "slot": str(int(clock.at))}])
            _drain(engine, place, pipeline, clock)
            clock.at += 1


def _dates(engine: Engine, place: Place, pipeline: Pipeline, clock: _Clock, code: _Code, told: Told) -> Iterator[Later]:
    """Leva o relógio a cada data marcada, da mais perto à mais longe."""
    known = {(one["node"], one["title"]) for one in told.troubles}
    for _ in range(DATES):
        dates = {id: int(doc.key[:13]) / 1000 for id in told.asks for doc in place.state.list(f"when:{id}", limit=1)}
        if not dates:
            return
        next = min(dates.values())
        clock.at = code.now = max(clock.at, next)
        steps = {id for id, at in dates.items() if at <= clock.at}
        before = {node.id: dict(code.wrote[node.id]) for node in pipeline.of("destination") if not node.id.startswith(SEEN)}
        _drain(engine, place, pipeline, clock)
        changes = [(id, rows.get(key), code.wrote[id].get(key)) for id, rows in before.items() for key in {**rows, **code.wrote[id]}
                   if rows.get(key) != code.wrote[id].get(key)]
        new = [one for one in _wrong(place) if (one["node"], one["title"]) not in known]
        known |= {(one["node"], one["title"]) for one in new}
        yield Later(next, changes, new, steps)


def _wrong(place: Place) -> list[dict[str, Any]]:
    """O que deu errado até aqui."""
    found = [{**doc.data, "id": doc.key} for doc in place.state.list("incident", limit=100) if doc.data["state"] == "open"]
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
        depth = place.queue.depth()
        waiting = depth.waiting or any(engine.flush.due(node) is not None for node in pipeline.of("destination"))
        if not waiting:
            return
        if not (messages := place.queue.receive(10, 90)):
            clock.at += JUMP
        else:
            engine.work(messages, clock.at + 60)


class _Clock:
    def __init__(self, at: float):
        self.at = at

    def __call__(self) -> float:
        return self.at


class _Dated:
    """Os arquivos com a data do relógio da história. Com a do disco, a página gravada numa data de 2099 parecia ter 70 anos, e a faxina a levava antes de
    alguém ler."""

    def __init__(self, files: Any, clock: _Clock):
        self._files, self._clock, self._dates = files, clock, {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self._files, name)

    def put(self, key: str, data: bytes, **how: Any) -> bool:
        if new := self._files.put(key, data, **how):
            self._dates[key] = self._clock()
        return new

    def list(self, prefix: str, **how: Any) -> list[Any]:
        return [dataclasses.replace(file, modified=self._dates.get(file.key, file.modified)) for file in self._files.list(prefix, **how)]


class _NoVault:
    """Uma história não entra em conta nenhuma."""

    def read(self, name: str) -> str | None:
        return None

    def write(self, name: str, text: str) -> None:
        raise PermissionError("a test keeps no sign-in")

    def delete(self, name: str) -> None:
        raise PermissionError("a test keeps no sign-in")


class _Code:
    """O `Code` do motor numa passada."""

    def __init__(self, stage: Stage, story: Story):
        self._stage, self._story = stage, story
        self.wrote: dict[str, dict[str, dict[str, Any]]] = collections.defaultdict(dict)    # destino → id da linha → a linha
        self._newest: dict[tuple[str, str], int] = {}
        self.columns: dict[str, set[str]] = collections.defaultdict(set)
        self.logs: list[tuple[str, str, str]] = []
        self.now = stage.now    # só anda quando a passada vai às datas marcadas

    def run(self, job: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        node, do = job["node"]["id"], job["do"]
        if do == "fetch":
            tables = {table: values.encode(rows) for table, rows in self._story.get(node, {}).items() if rows}
            yield {"page": {"tables": tables, "cursor": None, "requests": []}}
        elif do in ("prepare", "count", "read"):
            yield {"value": len(self.wrote[node]) if do == "count" else None}
        elif do == "write":
            self._write(node, job["table"], values.decode(job["batch"]))
        else:
            yield from self._step(node, job)
            return
        yield {"done": {"seconds": 0, "requests": []}}

    def _step(self, node: str, job: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        now = self.now
        packages = {"packages": str(self._stage.packages)} if self._stage.packages else {}
        for message in self._stage.sandbox.run({**job, **packages, "now": now, "day": day(now, self._stage.pipeline.zone), "deadline": time.time() + STEP}):
            if "log" in message:
                self.logs.append((node, message.get("level", "info"), message["log"]))
            else:
                self.columns[node].update(name for row in (message.get("value") or {}).get("rows") or () for name in row if name[0] != "_")
                yield message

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


# O que se tira das passadas --------------------------------------------------------------------------------------------------------------------
def signature(pipeline: Pipeline, told: Told) -> dict[str, collections.Counter[str]]:
    """Cada tabela como um conjunto de linhas. O id de uma pessoa é um sorteio do motor: vale quem ela é, e não o número que recebeu."""
    into = {node.match["into"] for node in pipeline.nodes if node.match}
    about: dict[str, list[str]] = collections.defaultdict(list)
    for id, rows in told.tables.items():
        for row in rows:
            for column in into & row.keys():
                about[str(row[column])].append(id + _text({name: value for name, value in row.items() if name not in into}))
    who = {person: digest(*sorted(lines)) for person, lines in about.items()}
    return {id: collections.Counter(_text({**row, **{column: who[str(row[column])] for column in into & row.keys()}}) for row in rows)
            for id, rows in told.tables.items()}


def pairs(pipeline: Pipeline, play: Callable[..., Told], tables: Mapping[str, Rows], sources: Sequence[str]) -> dict[str, list[set[str]]]:
    """De que fontes cada linha depende: tirando uma fonte da história, a linha que muda ou some precisava dela."""
    into = {node.match["into"] for node in pipeline.nodes if node.match}

    def bare(row: Mapping[str, Any]) -> str:
        return _text({name: value for name, value in row.items() if name not in into})
    needs: dict[str, list[set[str]]] = {id: [set() for _ in rows] for id, rows in tables.items()}
    for source in sources:
        less = play(without=source)
        for id, rows in tables.items():
            left = collections.Counter(map(bare, less.tables.get(id, ())))
            for row, need in zip(rows, needs[id]):
                if left[bare(row)]:
                    left[bare(row)] -= 1
                else:
                    need.add(source)
    return needs


def says(pipeline: Pipeline, tables: Mapping[str, Rows], now: float) -> tuple[dict[str, list[str]], dict[str, int]]:
    """O que as pessoas leriam: por destino, e quantas linhas disparam cada aviso agora."""
    told: dict[str, list[str]] = collections.defaultdict(list)
    for node in pipeline.of("destination"):
        if node.how == "append" and isinstance(node.config.get("text"), str):
            told[node.id] += [worker.fill(node.config["text"], row) for row in tables.get(node.id, ())]
    fired = {}
    for alert in pipeline.alerts:
        due = [row for row in tables.get(alert.node, ()) if (at := checks.due(alert.when, row, pipeline.zone)) is not None and at <= now]
        fired[alert.id] = len(due)
        for to in alert.to:
            told[to] += [worker.fill(alert.text, row) for row in due]
    return {id: texts for id, texts in told.items() if texts}, fired


def _text(row: Mapping[str, Any]) -> str:
    """Sem as colunas vazias: a que o banco ainda não tem e a que está vazia são a mesma coisa para quem lê."""
    return json.dumps({name: value for name, value in values.plain(dict(row)).items() if value is not None}, sort_keys=True, ensure_ascii=False, default=str)
