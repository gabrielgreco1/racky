"""A entrada: do que foi guardado cru até linhas limpas, com os nomes e os tipos que `gives` promete.

O que dá errado fica num `Unit`, a menor coisa que se segura: um evento inteiro, ou uma linha de uma página.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple

from racky import checks, clean, model, values
from racky.engine import shape, trace
from racky.engine.books import Tally
from racky.engine.desk import Task
from racky.engine.hands import DEATHS, Trouble, crashed
from racky.engine.keep import ROWS, TooMany
from racky.engine.kit import digest, stamp
from racky.engine.rows import row_key
from racky.ports import ABSENT, Conflict, safe_key

if TYPE_CHECKING:
    from racky.engine.core import Engine


class Came(NamedTuple):
    """Uma linha como ficou depois da limpeza, para dizer o que chegou."""

    table: str
    row: dict[str, Any]
    odd: dict[str, str]  # coluna → por que o valor que veio não deu para ler


@dataclass(slots=True, eq=False)
class Unit:
    task: Task
    line: int | None                  # a linha da página; None = o evento inteiro
    at: float
    trace: str
    came: list[Came] = field(default_factory=list)
    changed: set[str] | None = None   # vindo de um destino: as colunas que acabaram de mudar
    later: model.Node | None = None   # não deu tempo nesta vez: parou antes deste nó
    trouble: Trouble | None = None
    node: model.Node | None = None    # onde deu errado
    data: dict[str, Any] | None = None  # o que estava passando

    def fail(self, node: model.Node, trouble: Trouble, data: dict[str, Any] | None = None) -> None:
        if self.trouble is None:
            self.node, self.trouble, self.data = node, trouble, data


@dataclass(slots=True, eq=False)
class Row:
    data: dict[str, Any]
    units: list[Unit]
    record: str = ""  # o registro no app: "shopify.customers:706405"
    name: str = ""    # sempre o mesmo para a mesma linha, mesmo que outras do mesmo evento falhem: é dele que sai o id do que só se acrescenta

    def fail(self, node: model.Node, trouble: Trouble) -> None:
        for unit in self.units:
            unit.fail(node, trouble, self.data)


Opened = tuple[list[Unit], list[Row]]


class Intake:
    """As linhas de algumas tarefas de uma fonte. Numa linha de `flush/` a "fonte" é o destino que a gravou, e ela já vem limpa."""

    def __init__(self, engine: Engine, source: model.Node, tally: Tally, deadline: float, *, hold: bool = True, day: str = ""):
        """`hold` falso: numa corrida nada fica segurado. `day`: o dela; sem ele, o de cada evento."""
        self._engine, self._kit, self._source, self._tally, self._deadline, self._hold = engine, engine.kit, source, tally, deadline, hold
        self._day = day
        self._connector = engine.pipeline.connectors[source.connector or ""]
        # {tabela: o que `gives` diz dela, com as colunas de `add` por cima}, só das tabelas que este pipeline quer
        self._gives = {name: {**what, "fields": {**(what.get("fields") or {}), **source.add.get(name, {})}}
                       for name, what in self._connector.gives.items() if name in source.tables}
        self.changes: list[dict[str, Any]] = []  # os últimos antes e depois da limpeza, para a tela

    def open(self, tasks: list[Task]) -> list[Opened]:
        """O que cada tarefa trouxe. Uma linha que não dá para limpar vira um `Unit` com o motivo, e as outras seguem."""
        opened = [self._open(task, saved) for task, saved in zip(tasks, self._kit.each(self._load, tasks))]
        self._watch(tasks, opened)
        return opened

    def unseen(self, opened: list[Opened]) -> list[Opened]:
        """Sem o que uma busca trouxe de novo igualzinho: ela repete o que já trouxe, por causa da sobreposição. Vale também para a linha que ficou
        segurada, senão uma célula errada numa planilha viraria mais um evento segurado a cada leitura."""
        rows = [row for _, some in opened for row in some]
        rows += [Row(unit.data, [unit]) for units, _ in opened for unit in units if unit.trouble and unit.data]
        old = {id(row.units[0]) for row, new in zip(rows, self._kit.each(self._new, rows)) if not new}
        return [([unit for unit in units if id(unit) not in old], [row for row in some if id(row.units[0]) not in old]) for units, some in opened]

    def keep(self, rows: list[Row]) -> None:
        """Atualiza as linhas guardadas de uma fonte com `keep`."""
        source, whole = self._source, []
        for row in rows:
            key = self._engine.keep.key(source, row.data["_table"])
            lost = [column for column in key if row.data.get(column) in (None, "")]
            row.fail(source, keyless(source, lost)) if lost else whole.append(row)
        try:
            self._engine.keep.take(source, [(row.data, row.units[0].at, passes(source, row.data)) for row in whole])
        except TooMany:
            for row in whole:
                row.fail(source, Trouble("stop", f'Racky keeps up to {ROWS:,} rows, or 100 MB, of one source. Join them in the database instead, and take '
                                                 '"keep" out of this source.', mark="keep", title=f"{source.title} has too many rows to keep"))

    def _load(self, task: Task) -> dict[str, Any] | bytes | None:
        """O aviso inteiro, ou a página. Um aviso novo vem na mensagem, e é guardado cru antes de qualquer conta."""
        body = task.message.body
        if "body" not in body:
            return self._kit.files.get(body["file"])
        if not body.get("test"):
            trace.event(self._kit, body)
        return body

    def _open(self, task: Task, saved: dict[str, Any] | bytes | None) -> Opened:
        body = task.message.body
        try:
            if task.deaths >= DEATHS:
                raise crashed(f"{self._source.title} sent something that stops the program")
            if saved is None:
                raise Trouble("stop", "The saved copy of this is gone.")
            if isinstance(saved, bytes) and body["file"].endswith(".jsonl"):
                return self._page(task, saved)
            return self._event(task, json.loads(saved) if isinstance(saved, bytes) else saved)
        except Trouble as trouble:
            unit = Unit(task, None, body.get("at") or self._engine.now(), trace.key(body["file"]))
            unit.fail(self._source, trouble)
            return [unit], []

    def _event(self, task: Task, event: dict[str, Any]) -> Opened:
        unit = Unit(task, None, event["at"], trace.key(task.message.body["file"]))
        given = [(table, raw) for table, batch in self._tables(event).items() if table in self._gives for raw in values.decode(batch)]
        rows = [self._row(table, raw, unit, f"{self._source.id}/{event['id']}/{place}") for place, (table, raw) in enumerate(given)]
        return ([unit], rows) if rows else ([], [])

    def _tables(self, event: dict[str, Any]) -> dict[str, Any]:
        if "tables" in event:  # um exemplo do que uma busca traz (`Live.rehearse`)
            return {table: {"rows": rows} for table, rows in event["tables"].items()}
        if self._engine.hands.has(self._connector, "rows"):
            return self._engine.hands.call(self._source, "rows", self._deadline, event=event, day=self._day or self._kit.day(event["at"])) or {}
        items = event["body"] if isinstance(event["body"], list) else [event["body"]]
        if not all(isinstance(item, Mapping) for item in items):
            raise Trouble("stop", "This event is not an object with fields.")
        gives = self._connector.gives
        named = [table for table, what in gives.items() if event["type"] in (what.get("events") or ())]
        alone = [table for table, what in gives.items() if len(gives) == 1 and not what.get("events")]
        return {table: {"rows": items} for table in named or alone}

    def _page(self, task: Task, data: bytes) -> Opened:
        body = task.message.body
        head, *lines = values.from_lines(data)
        only = task.left if task.left is not None else body.get("only")
        units, rows = [], []
        for number in range(len(lines)) if only is None else only:
            table, raw, *more = lines[number]
            told = more[0] if more else {}
            unit = Unit(task, number, head["at"], told.get("trace") or trace.key(body["file"]), changed=set(told["changed"]) if "changed" in told else None)
            units.append(unit)
            try:
                [real] = values.decode({"types": head["types"].get(table), "rows": [raw]})
                rows.append(self._row(table, real, unit, told.get("name") or f"{body['file']}:{number}"))
            except Trouble as trouble:
                unit.fail(self._source, trouble, {**raw, "_table": table})
        return units, rows

    def _row(self, table: str, raw: Mapping[str, Any], unit: Unit, name: str) -> Row:
        """Nome, tipo e limpeza. Sem um campo `needed` a linha não passa: nunca se grava pela metade. O valor que não dá para ler numa coluna
        que pode faltar fica de fora (um telefone torto não segura uma compra), e `shape` avisa quando isso vira regra."""
        what, app = self._gives.get(table, {}), self._connector.title
        row, record, gone = {name: value for name, value in raw.items() if name not in values.MARKS}, "", bool(raw.get("_deleted"))
        odd: dict[str, str] = {}
        if fields := what.get("fields"):
            found, missing, changes, unread = clean.item(raw, fields)
            row = found if self._connector.gives[table].get("fields") else {**row, **found}  # sem `fields` vem tudo, e `add` só acrescenta
            key, odd = what.get("key") or (), dict(unread)
            lost = [column for column in missing if not gone or column in key]
            if lost:
                raise Trouble("needed", f"{', '.join(lost)} is missing.", mark=f"{table}:{lost}", title=f"{app} sent {table} without {lost[0]}")
            for column, why in unread:
                if fields[column].get("needed") or column in key:
                    raise Trouble("needed", f"{column}: {why}", mark=f"{table}:{column}:odd", title=f"{column} from {app} cannot be read")
            if changes:
                self.changes = values.plain(changes)[:3]
            if key:
                record = f"{self._source.id}.{table}:{row_key(row.get(column) for column in key)}"
        unit.came.append(Came(table, row, odd))
        marks = {"_source": self._source.id, "_table": table, "_at": stamp(unit.at), **({"_deleted": True} if gone else {})}
        return Row({**row, **marks}, [unit], record, name)

    def _watch(self, tasks: list[Task], opened: list[Opened]) -> None:
        """Presença dos campos, para notar quando o app para de mandar um."""
        for task, (units, _) in zip(tasks, opened):
            if task.left is not None or "held" in task.message.body:
                continue
            tables: dict[str, list[Came]] = {}
            for unit in units:
                for one in unit.came:
                    tables.setdefault(one.table, []).append(one)
            for table, some in tables.items():
                fields = self._gives.get(table, {}).get("fields")
                if fields:
                    shape.note(self._tally.data, self._source.id, self._connector.title, table, task.message.body["file"], fields,
                               [(one.row, one.odd) for one in some], hold=self._hold)

    def _new(self, row: Row) -> bool:
        """`known:<fonte>` diz qual arquivo trouxe o conteúdo atual de cada registro. Gravar com `expect` faz só um deles ser o dono."""
        unit = row.units[0]
        file, polled = unit.task.message.body["file"], unit.line is not None
        if unit.task.message.body.get("only") is not None:
            return True
        plain = {name: value for name, value in values.plain(row.data).items() if name != "_at"}
        content = digest(json.dumps(plain, sort_keys=True), size=24)
        part, key = f"known:{self._source.id}", safe_key(row.record.partition(".")[2] or f"{row.data['_table']}:{content}")
        while True:
            doc = self._kit.state.get(part, key)
            if doc:
                if polled and doc.data["hash"] == content and doc.data["by"] != file:
                    return False
                if doc.data["at"] > unit.at or doc.data["hash"] == content and doc.data["by"] == file:
                    return True
            try:
                self._kit.state.put(part, key, {"hash": content, "by": file, "at": unit.at}, expect=doc.version if doc else ABSENT)
                return True
            except Conflict:
                continue


def passes(node: model.Node, row: dict[str, Any]) -> bool:
    """A linha cumpre o `when` deste nó? O que foi apagado passa sempre: só a chave vem, e quem vem depois precisa saber."""
    return not node.when or bool(row.get("_deleted")) or not checks.row(node.when, row)


def keyless(node: model.Node, lost: list[str]) -> Trouble:
    return Trouble("needed", f"{', '.join(lost)} is empty, and it is what tells one row from another.", mark=f"key:{lost}",
                   title=f"{node.title}: {lost[0]} is empty")
