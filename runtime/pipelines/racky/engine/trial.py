"""O evento de teste: o caminho inteiro de um de verdade, num lugar de rascunho que some no fim.

Por baixo do rascunho está o lugar de verdade, só para ler: quem já é conhecido, a linha guardada, as colunas de cada destino e as fontes com `keep`.
O destino nunca é chamado: o que ele receberia fica anotado aqui. A resposta não depende do acaso nem do que o teste anterior fez, então dois cliques
dão a mesma.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from racky import checks, model, values
from racky.engine import hold, trace
from racky.engine.books import Tally
from racky.engine.desk import Task
from racky.engine.door import WebRequest
from racky.engine.hands import Hands
from racky.engine.intake import Intake, passes
from racky.engine.live import slow
from racky.engine.walk import Walk
from racky.engine.worker import fill
from racky.ports import ABSENT, ANY, Conflict, Depth, Doc, FileInfo, Files, Message, Place, State

if TYPE_CHECKING:
    from racky.engine.core import Engine

READ = ("row:", "match:", "columns:", "keep")  # o que se lê do lugar de verdade. Fila, contas, travas, pausa e corridas são só as do rascunho

Rows = list[dict[str, Any]]


class Trial:
    def __init__(self, engine: Engine):
        place, pipeline = engine.place, engine.pipeline
        # uma regra que é do conjunto ("ao menos 1.000 linhas") não diz nada de um exemplo
        nodes = tuple(replace(node, rules=tuple(rule for rule in node.rules if not checks.problems([rule], live=True))) for node in pipeline.nodes)
        self._queue = _Queue()
        here = Place(place.name, place.pipeline, _Files(place.files), _State(place.state), self._queue, place.secrets, None,
                     {**place.info, "version": engine.swap.version, "parallel": 1})
        self._engine = type(engine)(here, replace(pipeline, nodes=nodes), engine.code, engine.now)
        self._engine.hands = self._hands = _Hands(self._engine.kit, engine.code, lambda: self._engine.pipeline)
        people = itertools.count(1)
        self._engine.kit.person = lambda: f"c_test{next(people)}"
        self._stages: dict[str, dict[str, Rows]] = {}

    def send(self, source: model.Node, sample: Mapping[str, Any]) -> dict[str, Any]:
        """`sample`: {"headers", "body", "query"?} de um aviso, ou {tabela: [itens]} do que uma busca traz. Devolve
          stages   [{"node", "before", "after"}] na ordem do caminho: as linhas que chegaram a cada nó e as que saíram dele
          rows     {destino: linhas} que iriam para cada tabela;  texts  {destino: textos} que iriam para cada canal
          alerts   [{"alert", "to", "text", "since"}]: os avisos destas linhas. `since` 0 = já vale; None = só se a linha mudar
          changes  os últimos antes e depois da limpeza;  trouble  por que parou, ou None"""
        engine = self._engine
        try:
            asked = WebRequest("POST", f"/in/{source.id}", sample.get("query") or {}, sample.get("headers") or {}, values.dumps(sample.get("body")).encode())
            now = engine.now()
            event = {**engine.door.event(source, asked), "id": "test", "test": True, "at": now, "got": now, "file": f"raw/{source.id}/test.json",
                     **({} if "body" in sample else {"tables": dict(sample)})}
            came = sample.get("body") if "body" in sample else [row for rows in sample.values() for row in rows]
            self._stage(source.id, came if isinstance(came, list) else [came], ())
            trouble, changes = (self._run if engine.pipeline.mode == "runs" else self._live)(source, event, now + source.timeout)
            wrote = self._hands.wrote
            for id, rows in wrote.items():
                self._stage(id, (), rows)
            order = engine.pipeline.order()
            return {"stages": [{"node": node.id, **self._stages[node.id]} for node in order if node.id in self._stages],
                    "rows": {id: _plain(rows) for id, rows in wrote.items()},
                    "texts": {node.id: [fill(node.config["text"], row) for row in wrote[node.id]] for node in order
                              if node.id in wrote and node.how == "append" and isinstance(node.config.get("text"), str)},
                    "alerts": [self._alert(alert, row) for alert in engine.pipeline.alerts for row in wrote.get(alert.node, ())],
                    "changes": changes, "trouble": trouble}
        finally:
            engine.close()

    def _live(self, source: model.Node, event: dict[str, Any], deadline: float) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """O que `Live` faz com um aviso, e com cada linha que segue de um destino para os nós de depois dele."""
        engine, waiting, trouble, changes = self._engine, [event], None, []
        while waiting:
            body, tally = waiting.pop(0), Tally("")
            node = engine.pipeline.node(body["source"])
            intake = Intake(engine, node, tally, deadline)
            [(units, rows)] = intake.open([Task(Message("", body), "", "test", again=True)])  # `again`: a linha aparece mesmo que nada nela mude
            if node.keep:
                intake.keep(rows)
            walk = Walk(engine, node, [row for row in rows if not row.units[0].trouble and passes(node, row.data)], tally, deadline)
            walk.run()
            for one in engine.pipeline.nodes:
                if one is not node or one is source:  # o que saiu de um destino é o que foi gravado nele
                    self._stage(one.id, [row.data for before in one.after for row in walk.flow.get(before, ())],
                                [row.data for row in walk.flow.get(one.id, ())])
            for id in sorted(engine.landing.deliver(engine.desk.open(deadline), walk)):
                engine.flush.run(engine.pipeline.node(id), deadline)
            waiting += [body for body in self._queue.take() if body["t"] == "rows"]
            changes = changes or intake.changes
            for unit in units:
                wrong = unit.trouble or (slow(unit.later) if unit.later else None)
                if wrong and trouble is None:
                    trouble = hold.about(unit.node or unit.later or node, wrong)[1]
        return trouble, changes

    def _run(self, source: model.Node, event: dict[str, Any], deadline: float) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Uma corrida inteira que o exemplo abriu. As outras fontes não são perguntadas: elas não trouxeram nada."""
        engine = self._engine
        trace.event(engine.kit, event)
        number = engine.runs.start("test", inputs={node.id: [] for node in engine.pipeline.of("source")} | {source.id: [{"file": event["file"]}]})
        while bodies := self._queue.take():
            for body in bodies:
                if body["t"] == "node" and body["run"] == number:
                    engine.runs.work(Message("", body), deadline)
        run, trouble = engine.runs.read(number), None
        nodes = run["nodes"]
        made = {id: self._saved(node.get("files") or ()) for id, node in nodes.items()}
        for node in engine.pipeline.order():
            mine = nodes.get(node.id, {})
            self._stage(node.id, [row for before in node.after for row in made.get(before, ())], () if node.kind == "destination" else made.get(node.id, ()))
            found = mine.get("error") or (engine.runs.told(run, node.id)["incidents"][mine["incident"]]["about"] if mine.get("incident") else None)
            if found and trouble is None:
                trouble = {name: value for name, value in found.items() if name not in ("incident", "at", "run")}
        return trouble, engine.runs.told(run, source.id).get("nodes", {}).get(source.id, {}).get("changes", [])

    def _saved(self, files: Iterable[str]) -> Rows:
        found: Rows = []
        for file in files:
            head, *rows = values.from_lines(self._engine.kit.files.get(file) or b"{}")
            found += values.decode({**head, "rows": rows})
        return found

    def _stage(self, id: str, before: Iterable[Mapping[str, Any]], after: Iterable[Mapping[str, Any]]) -> None:
        before, after = _plain(before), _plain(after)
        if before or after:
            stage = self._stages.setdefault(id, {"before": [], "after": []})
            stage["before"] += before
            stage["after"] += after

    def _alert(self, alert: model.Alert, row: Mapping[str, Any]) -> dict[str, Any]:
        told = {"alert": alert.id, "to": list(alert.to), "text": fill(alert.text, row)}
        try:
            return {**told, "since": None if row.get("_deleted") else checks.due(alert.when, row, self._engine.pipeline.zone)}
        except ValueError as error:
            return {**told, "since": None, "wrong": str(error)}


def _plain(rows: Iterable[Any]) -> Rows:
    """Para mostrar: sem as marcas do motor. O que ia ser apagado continua dizendo que é isso."""
    return [values.plain({name: value for name, value in row.items() if name[0] != "_" or name == "_deleted"}) if isinstance(row, Mapping) else row
            for row in rows]


class _Hands(Hands):
    """O código dos passos roda de verdade; o de um destino, nunca."""

    def __init__(self, *more: Any):
        super().__init__(*more)
        self.wrote: dict[str, Rows] = {}

    def call(self, node: model.Node, do: str, deadline: float, **job: Any) -> Any:
        if node.kind != "destination":
            return super().call(node, do, deadline, **job)
        if do == "write":
            self.wrote.setdefault(node.id, []).extend(values.decode(job["batch"]))
        return 0  # quantas linhas ele tem


class _Queue:
    """Só guarda o que foi mandado, para `Trial` fazer na hora."""

    def __init__(self) -> None:
        self._sent: list[dict[str, Any]] = []

    def take(self) -> list[dict[str, Any]]:
        taken, self._sent = self._sent, []
        return taken

    def send(self, bodies: Sequence[Mapping[str, Any]], *, delay: int = 0) -> None:
        self._sent += [json.loads(values.dumps(body)) for body in bodies]

    def receive(self, limit: int, lease: int) -> list[Message]:
        return []

    def ack(self, message: Message) -> None:
        pass

    def retry(self, message: Message, delay: int) -> None:
        pass

    def depth(self) -> Depth:
        return Depth(0, 0, 0)

    def dead(self, limit: int) -> list[Message]:
        return []

    def redrive(self, limit: int) -> int:
        return 0


class _Files:
    def __init__(self, real: Files):
        self._real = real
        self._mine: dict[str, bytes | None] = {}  # None: apagado aqui, e só aqui

    def put(self, key: str, data: bytes, *, if_absent: bool = False, type: str = "application/octet-stream") -> bool:
        if if_absent and self._mine.get(key) is not None:
            return False
        self._mine[key] = data
        return True

    def get(self, key: str) -> bytes | None:
        return self._mine[key] if key in self._mine else self._real.get(key)

    def list(self, prefix: str, *, after: str = "", limit: int = 1000) -> list[FileInfo]:
        """Só os daqui: o que está em `stage/` de verdade não é deste teste."""
        keys = sorted(key for key, data in self._mine.items() if data is not None and key.startswith(prefix) and key > after)
        return [FileInfo(key, len(self._mine[key] or b""), 0.0) for key in keys[:limit]]

    def delete(self, keys: Iterable[str]) -> None:
        self._mine.update(dict.fromkeys(keys))


class _State:
    def __init__(self, real: State):
        self._real = real
        self._mine: dict[tuple[str, str], Doc | None] = {}
        self._made = 0

    def get(self, part: str, key: str) -> Doc | None:
        if (part, key) in self._mine:
            return self._mine[part, key]
        return self._real.get(part, key) if part.startswith(READ) or _signing(part, key) else None

    def put(self, part: str, key: str, data: Mapping[str, Any], *, expect: Any = ANY, ttl: int | None = None) -> str:
        if _signing(part, key):
            return self._real.put(part, key, data, expect=expect, ttl=ttl)
        self._check(part, key, expect)
        self._made += 1
        self._mine[part, key] = Doc(key, json.loads(values.dumps(data)), f"test-{self._made}")
        return f"test-{self._made}"

    def add(self, part: str, key: str, amounts: Mapping[str, int], *, ttl: int | None = None) -> dict[str, Any]:
        doc = self.get(part, key)
        data = dict(doc.data) if doc else {}
        data |= {name: data.get(name, 0) + amount for name, amount in amounts.items()}
        self.put(part, key, data)
        return data

    def delete(self, part: str, key: str, *, expect: Any = ANY) -> None:
        self._check(part, key, expect)
        self._mine[part, key] = None

    def list(self, part: str, *, after: str = "", until: str | None = None, limit: int = 100) -> list[Doc]:
        found = [doc for (where, key), doc in self._mine.items() if doc and where == part and key > after and (until is None or key <= until)]
        return sorted(found, key=lambda doc: doc.key)[:limit]

    def tidy(self, now: float) -> int:
        return 0

    def _check(self, part: str, key: str, expect: Any) -> None:
        if expect is not ANY:
            doc = self.get(part, key)
            if (doc.version if doc else ABSENT) != expect:
                raise Conflict(f"{part}/{key} changed")


def _signing(part: str, key: str) -> bool:
    """A vez de renovar um login é a de verdade: dois renovando ao mesmo tempo podem encerrar o login da pessoa."""
    return part == "lock" and key.startswith("sign-in/")
