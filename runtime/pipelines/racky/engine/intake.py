"""A entrada: do que foi guardado cru até linhas limpas, com os nomes e os tipos que `gives` promete.

O que dá errado fica num `Unit`, a menor coisa que se segura: um evento inteiro, ou uma linha de uma página.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple

from racky import checks, clean, model, values
from racky.engine import shape, trace
from racky.engine.books import Tally
from racky.engine.desk import Task
from racky.engine.hands import DEATHS, Trouble, crashed
from racky.engine.keep import ROWS, TooMany, gives
from racky.engine.kit import digest, stamp
from racky.engine.rows import row_key
from racky.ports import ABSENT, Conflict, safe_key

if TYPE_CHECKING:
    from racky.engine.core import Engine
    from racky.engine.newer import Look

TURN = 0.000002  # segundos entre o criado e o apagado do mesmo registro numa página: em milionésimos, que é como `_at` se escreve, um nunca vira o outro
RECORDS = 50  # registros num evento só: de um com mais que isso não se anota de quem ele fala


class Came(NamedTuple):
    """Uma linha como ficou depois da limpeza, para dizer o que chegou, e como o app a mandou."""

    table: str
    row: dict[str, Any]
    raw: Mapping[str, Any]


class Version(NamedTuple):
    """O que uma linha deixa de dizer sobre um registro do app. O destino não mexe no que não veio, então só toma o lugar de uma versão mais velha a que diz
    tudo que a outra dizia."""

    absent: frozenset[str]  # colunas que não vieram
    odd: frozenset[str]     # as que vieram e não deu para ler

    @classmethod
    def of(cls, known: Mapping[str, Any]) -> Version:
        return cls(frozenset(known.get("absent", ())), frozenset(known.get("odd", ())))

    def covers(self, old: Version) -> bool:
        return self.absent <= old.absent and self.odd <= old.absent | old.odd


class Wake(NamedTuple):
    """Uma linha que voltou porque um passo pediu (`dates.py`)."""

    who: str
    seen: int             # veja `Walk.seen`: mais nova que tudo que o passo já contou dela
    said: frozenset[str]  # os canais que já receberam esta versão dela
    quiet: bool           # só refaz as tabelas: canais e datas ficam para uma versão mais nova que já foi guardada e vem aí, ou para outra volta igual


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
    read: Came | None = None          # da linha que não passou, o que deu para ler
    records: dict[str, Version] | None = field(default_factory=dict)  # os registros do app que ela traz, "orders:5931"; None quando falta saber de algum
    known: str = ""                   # da linha que não passou: a ficha de `known:` dela
    wake: Wake | None = None

    def fail(self, node: model.Node, trouble: Trouble, data: dict[str, Any] | None = None) -> None:
        if self.trouble is None:
            self.node, self.trouble, self.data = node, trouble, data


@dataclass(slots=True, eq=False)
class Row:
    data: dict[str, Any]
    units: list[Unit]
    record: str = ""  # o registro no app: "shopify.customers:706405"
    name: str = ""    # sempre o mesmo para a mesma linha, mesmo que outras do mesmo evento falhem: é dele que sai o id do que só se acrescenta
    late: bool = False  # já se sabe de uma mais nova: a que a fonte guarda (`keep`), ou a que apagou ou trouxe de volta esta, na mesma página
    at: float = 0       # a hora dela, na fonte: a do evento, e a posição entre as do mesmo registro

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
        self._gives = gives(engine.pipeline, source)
        self.reading = shape.Reading(self._gives)  # o que as páginas de uma corrida trouxeram, somadas
        self.short = False  # algum aviso veio sem um campo que podia trazer
        self.changes: list[dict[str, Any]] = []  # os últimos antes e depois da limpeza, para a tela
        self._look: Look | None = None  # o que está esperando conserto, por registro

    def open(self, tasks: list[Task]) -> list[Opened]:
        """O que cada tarefa trouxe. Uma linha que não dá para limpar vira um `Unit` com o motivo, e as outras seguem."""
        opened = [self._open(task, saved) for task, saved in zip(tasks, self._kit.each(self._load, tasks))]
        self._watch(tasks, opened)
        return opened

    def unseen(self, opened: list[Opened]) -> list[Opened]:
        """Sem o que uma busca trouxe de novo igualzinho: ela repete o que já trouxe, por causa da sobreposição. Vale também para a linha que ficou
        segurada, senão uma célula errada numa planilha viraria mais um evento segurado a cada leitura."""
        rows, last = [row for _, some in opened for row in some], dict[tuple[int, str], Row]()
        for row in rows:
            if row.record:
                last[id(row.units[0].task), row.record] = row
        after = {id(row): newest for row in rows if row.record and (newest := last[id(row.units[0].task), row.record]) is not row}
        rows = [row for row in rows if id(row) not in after]  # o mesmo registro duas vezes na página: quem diz se ela já passou é a última
        rows += [Row(unit.data, [unit], at=unit.at) for units, _ in opened for unit in units if unit.trouble and unit.data]
        self._look = self._engine.newer.marks(self._source.id) if any(row.units[0].line is not None for row in rows) else None
        old = {id(row.units[0]) for row, new in zip(rows, self._kit.each(self._new, rows)) if not new}
        old |= {id(row.units[0]) for some in opened for row in some[1] if (newest := after.get(id(row))) and id(newest.units[0]) in old}
        return [([unit for unit in units if id(unit) not in old], [row for row in some if id(row.units[0]) not in old]) for units, some in opened]

    def keep(self, rows: list[Row]) -> None:
        """Atualiza as linhas guardadas de uma fonte com `keep`."""
        source, whole = self._source, []
        for row in rows:
            key = self._engine.keep.key(source, row.data["_table"])
            lost = [column for column in key if row.data.get(column) in (None, "")]
            row.fail(source, keyless(source, lost)) if lost else whole.append(row)
        try:
            for place in self._engine.keep.take(source, [(row.data, row.at, passes(source, row.data)) for row in whole]):
                whole[place].late = True
        except TooMany:
            for row in whole:
                row.fail(source, Trouble("stop", f'Racky keeps up to {ROWS:,} rows, or 100 MB, of one source. Join them in the database instead, and take '
                                                 '"keep" out of this source.', mark="keep", title=f"{source.title} has too many rows to keep"))

    def _load(self, task: Task) -> dict[str, Any] | bytes | None:
        """O aviso inteiro, ou a página. Um aviso novo vem na mensagem, e é guardado cru antes de qualquer conta."""
        body = task.message.body
        if "body" not in body:
            return self._kit.files.get(body["file"])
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
        given = [(table, raw) for table, batch in self._tables(event).items() if table in self._gives for raw in values.decode(batch, cells=True)]
        rows, wrong, turns = [], None, self._turns(given)
        for place, (table, raw) in enumerate(given):  # até o fim, mesmo com uma ruim: quem segura o evento precisa saber de quem ele fala
            try:
                rows.append(self._row(table, raw, unit, f"{self._source.id}/{event['id']}/{place}", *turns[place]))
            except Trouble as trouble:
                wrong = wrong or (trouble, unit.read)
        if len(unit.records or ()) > RECORDS:
            unit.records = None
        if wrong:
            unit.fail(self._source, wrong[0])
            unit.read, rows = wrong[1], []
        return ([unit], rows) if given else ([], [])

    def brings(self, event: dict[str, Any]) -> list[Any]:
        """O que este aviso diz às tabelas do pipeline, já limpo. O número da tentativa e a hora do envio, que mudam quando o app repete, não estão aí."""
        found = []
        for table, batch in self._tables(event).items():
            fields = self._connector.gives[table].get("fields") and self._gives[table].get("fields") if table in self._gives else None
            found += [[table, clean.item(raw, fields)[0] if fields else raw, bool(raw.get("_deleted"))]
                      for raw in (values.decode(batch, cells=True) if table in self._gives else ())]
        return found

    def _tables(self, event: dict[str, Any]) -> dict[str, Any]:
        if "tables" in event:  # um exemplo do que uma busca traz (`Trial.send`)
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
        units, rows, turns = [], [], self._turns([(table, raw) for table, raw, *_ in lines], head["types"])
        for number in range(len(lines)) if only is None else only:
            table, raw, *more = lines[number]
            told = more[0] if more else {}
            turn, late = turns[number]
            unit = Unit(task, number, head["at"] + turn, told.get("trace") or trace.key(body["file"]), changed=set(told["changed"]) if "changed" in told else None)
            units.append(unit)
            try:
                [real] = values.decode({"types": head["types"].get(table), "rows": [raw]}, cells=True)
                rows.append(self._row(table, real, unit, told.get("name") or f"{body['file']}:{number}", late=late))
            except Trouble as trouble:
                unit.fail(self._source, trouble, {**raw, "_table": table})
        return units, rows

    def _turns(self, given: list[tuple[str, Mapping[str, Any]]], types: Mapping[str, Any] | None = None) -> list[tuple[float, bool]]:
        """(quanto somar à hora, se outra veio depois) de cada linha. Tudo numa página tem a mesma hora, e um feed de mudanças traz juntos o criado e o
        apagado do mesmo registro: a cada vez que ele sai ou volta, a linha é um pouco mais nova. Assim todos que comparam horas concordam com a página."""
        if not any(raw.get("_deleted") for _, raw in given):
            return [(0.0, False)] * len(given)
        now, turns = dict[str, tuple[bool, int]](), list[tuple[str, int]]()
        for table, raw in given:
            name, gone = self._name(table, raw, types), bool(raw.get("_deleted"))
            before, turn = now.get(name, (gone, 0))
            now[name] = gone, turn + (before != gone)
            turns.append((name, now[name][1]))
        return [(turn * TURN, turn < now[name][1]) if name else (0.0, False) for name, turn in turns]

    def _name(self, table: str, raw: Mapping[str, Any], types: Mapping[str, Any] | None) -> str:
        """O registro de que uma linha crua fala; "" quando não dá para saber."""
        what = self._gives.get(table, {})
        fields = {column: how for column, how in (what.get("fields") or {}).items() if column in (what.get("key") or ())}
        with contextlib.suppress(Trouble):
            real = values.decode({"types": types.get(table), "rows": [raw]}, cells=True)[0] if types is not None else raw
            found = clean.item(real, fields)[0]
            if fields and all(found.get(column) not in (None, "") for column in what["key"]):
                return f"{table}:{row_key(found[column] for column in what['key'])}"
        return ""

    def _row(self, table: str, raw: Mapping[str, Any], unit: Unit, name: str, turn: float = 0.0, late: bool = False) -> Row:
        """Nome, tipo e limpeza. Sem um campo `needed` a linha não passa: nunca se grava pela metade. O valor que não dá para ler numa coluna
        que pode faltar fica de fora (um telefone torto não segura uma compra), e `shape` avisa quando isso vira regra."""
        what, app = self._gives.get(table, {}), self._connector.title
        row, record, gone = {name: value for name, value in raw.items() if name not in values.MARKS}, "", bool(raw.get("_deleted"))
        if fields := what.get("fields"):
            found, missing, changes, unread = clean.item(raw, fields)
            row = found if self._connector.gives[table].get("fields") else {**row, **found}  # sem `fields` vem tudo, e `add` só acrescenta
            key, odd = what.get("key") or (), dict(unread)
            self._about(unit, table, row, key, Version(frozenset(fields) - row.keys() - odd.keys(), frozenset(odd)) if not gone else Version.of({}))
            unit.read = Came(table, row, raw)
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
        else:
            unit.records = None
        row = {name: values.plain(value) if isinstance(value, (dict, list)) else value for name, value in row.items()}  # daqui em diante, texto exato
        unit.read = None
        unit.came.append(Came(table, row, raw))
        marks = {"_source": self._source.id, "_table": table, "_at": stamp(unit.at + turn), **({"_deleted": True} if gone else {})}
        return Row({**row, **marks}, [unit], record, name, late, unit.at + turn)

    def _about(self, unit: Unit, table: str, row: Mapping[str, Any], key: tuple[str, ...], version: Version) -> None:
        """Anota de que registro esta linha fala. Vale também para a que não vai passar: é assim que ela sai da espera quando o app mandar a certa."""
        sure = self._connector.gives[table].get("fields") and key and all(row.get(column) not in (None, "") for column in key)
        if not sure or unit.records is None:
            unit.records = None
            return
        name = f"{table}:{row_key(row[column] for column in key)}"
        twice = unit.records.get(name, version)
        unit.records[name] = Version(version.absent & twice.absent, version.odd | twice.odd)

    def _watch(self, tasks: list[Task], opened: list[Opened]) -> None:
        """Presença dos campos, para notar quando o app para de mandar um. Um aviso é uma leitura, e conta quando chega. As páginas de uma corrida são uma só
        (`reading`), e as de uma fonte que é perguntada de tempos em tempos quem conta é a busca (`Poll`), que vê todas."""
        for task, (units, _) in zip(tasks, opened):
            body = task.message.body
            page = body["file"].endswith(".jsonl")
            if task.left is not None or "held" in body or body.get("probe") or page == self._hold:
                continue
            reading = self.reading if page else shape.Reading(self._gives)
            for one in (one for unit in units for one in unit.came):
                reading.add(one.table, one.raw, body["file"], lambda one=one: named(self._connector, one))
            if not page:
                self.short = self.short or reading.short()
                reading.into(self._tally.data, self._source.id, self._connector.title, body.get("got") or self._engine.now(), event=True, hold=self._hold)

    def _new(self, row: Row) -> bool:
        """`known:<fonte>` diz qual arquivo trouxe o conteúdo atual de cada registro, e o que ele deixou de dizer. Gravar com `expect` faz só um deles
        ser o dono."""
        unit = row.units[0]
        file, polled = unit.task.message.body["file"], unit.line is not None
        if unit.task.message.body.get("only") is not None:
            return True
        plain = {name: value for name, value in values.plain(row.data).items() if name != "_at"}
        content = digest(json.dumps(plain, sort_keys=True), size=24)
        record = row.record.partition(".")[2]
        part, key = f"known:{self._source.id}", safe_key(record or f"{row.data['_table']}:{content}")
        now: dict[str, Any] = {"hash": content, "by": file, "at": row.at, **({"line": unit.line} if polled else {})}
        now |= {name: sorted(some) for name, some in ((unit.records or {}).get(record) or Version.of({}))._asdict().items() if some}
        unit.known = "" if record else key
        while True:
            doc = self._kit.state.get(part, key)
            if doc:
                if polled and doc.data["hash"] == content and doc.data["by"] != file and not self._undone(record, doc.data["at"], row.at):
                    return False
                if doc.data["at"] > row.at or doc.data["hash"] == content and doc.data["by"] == file:
                    return True
            try:
                self._kit.state.put(part, key, now, expect=doc.version if doc else ABSENT)
                return True
            except Conflict:
                continue

    def _undone(self, record: str, before: float, now: float) -> bool:
        """O registro voltou a ser como era depois de uma versão que ficou esperando? Então ele anda de novo: é ele que diz como o registro está hoje."""
        return bool(record and self._look) and any(before < mark.at < now for mark in self._look(record))


def passes(node: model.Node, row: dict[str, Any]) -> bool:
    """A linha cumpre o `when` deste nó? O que foi apagado passa sempre: só a chave vem, e quem vem depois precisa saber."""
    return not node.when or bool(row.get("_deleted")) or not checks.row(node.when, row)


def named(connector: model.Connector, came: Came) -> str:
    """"Order 5931": a tabela e o que diz uma linha da outra. "" quando isso não se lê num relance."""
    one, key = values.one_of(came.table), connector.gives.get(came.table, {}).get("key") or ()
    said = " ".join(clean.show(came.row.get(column)) for column in key)
    return f"{one[0].upper()}{one[1:]} {said}" if one and said.strip() and len(said) <= 40 else ""


def joined(names: list[str], many: int) -> str:
    """"Order 5931, Order 5932 and 4 more", dos primeiros nomes de `many` linhas; "" quando algum destes não se sabe."""
    first = names[:min(3, many)]
    return f"{', '.join(first)}{f' and {many - 3} more' if many > 3 else ''}" if len(first) == min(3, many) and all(first) else ""


def keyless(node: model.Node, lost: list[str]) -> Trouble:
    return Trouble("needed", f"{', '.join(lost)} is empty, and it is what tells one row from another.", mark=f"key:{lost}",
                   title=f"{node.title}: {lost[0]} is empty")
