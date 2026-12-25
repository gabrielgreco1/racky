"""O que esperava conserto e não precisa mais: o app já mandou uma versão mais nova do mesmo registro.

A pessoa vê "Order 5931 is waiting", corrige o pedido na loja, e ele sai da espera sozinho. Sai quando uma versão mais nova, que diz tudo que a outra dizia,
chega a todas as tabelas desta fonte: a que esperava já não mudaria nada. Sai também quando a mais nova para pelo mesmo motivo, e aí é ela que espera.
Na dúvida a linha continua onde está, e duas da mesma hora são dúvida. O que espera conserto do CÓDIGO nunca sai assim: é com essas linhas que o conserto é
provado, e elas voltam com ele.

`waits:<fonte>/<registro>` diz onde cada registro está esperando: {"held": [`Mark`, ...]}. Quem tira uma linha é a mensagem `newer`, dentro da mesma tarefa que
`release` e `discard` fariam com a ficha dela: nunca dois mexem nela ao mesmo tempo, e a conta fica certa. A mensagem pode chegar antes de a ficha existir:
se quem ia gravá-la morreu, ela termina o trabalho dele; se não, espera.

Com a linha que um destino recusou é igual, por `waits:<destino>/<chave>`: ela sai quando ele aceita aquela linha mais nova.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

from racky import model
from racky.engine import hold
from racky.engine.books import Tally
from racky.engine.desk import FINISHED, MINE, Task
from racky.engine.intake import Row, Unit, Version, joined
from racky.engine.kit import KEEP, digest
from racky.engine.landing import merges
from racky.ports import Conflict, Doc, Message, safe_key

if TYPE_CHECKING:
    from racky.engine.core import Engine

CODE = ("bug", "crash", "sign_in")  # voltam com o conserto do código, ou com o login
MOST = 20      # versões de um registro esperando ao mesmo tempo; das mais velhas que isso, só a pessoa cuida
WHO = 100      # linhas por mensagem: há fila que só leva 48 KB
FEW = 500      # até aqui, tudo que espera numa fonte vem numa ida só ao lugar
SOON = 30      # segundos até olhar de novo se a ficha já existe
LOST = 900     # e até desistir dela


class Mark(NamedTuple):
    """Onde uma versão de um registro está esperando."""

    incident: str
    key: str                  # a ficha, em `held:<incidente>`
    line: int | None          # a linha da página; None = o evento inteiro
    at: float                 # a hora da versão; de uma linha que o destino recusou, a versão dela (`v`)
    code: bool                # espera conserto do código
    came: str                 # de que arquivo ela veio (`trace.key`)
    absent: list[str]         # as colunas que ela não diz: `Version`
    odd: list[str]
    known: str                # a ficha de `known:` que faz a mesma linha errada, lida de novo, passar em silêncio. Sai junto
    batch: str                # o lote que grava a ficha (`desk`)

    @property
    def place(self) -> tuple[str, str, int | None]:
        return self.incident, self.key, self.line

    @property
    def origin(self) -> tuple[str, int | None]:
        """Duas anotações com a mesma origem são da mesma linha."""
        return self.came, self.line


Look = Callable[[str], list[Mark]]


class Newer:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit

    def marks(self, id: str) -> Look | None:
        """O que espera, por registro desta fonte (ou por chave deste destino). Quase sempre nada, e isso se sabe numa ida só."""
        part = f"waits:{id}"
        docs = self._kit.state.list(part, limit=FEW)
        if not docs:
            return None
        if len(docs) == FEW:
            return lambda record: self._read(part, record)
        known = {doc.key: _marks(doc) for doc in docs}
        return lambda record: known.get(safe_key(record), [])

    # Numa fonte ------------------------------------------------------------------------------------------------------------------------
    def held(self, source: model.Node, units: list[tuple[Unit, str]], key: str, batch: str) -> list[Unit]:
        """Estas linhas, cada uma com o incidente dela, vão esperar na ficha `key`, que este lote grava. Devolve as que não precisam: uma mais nova já
        espera pelo mesmo motivo."""
        if not self.ends(source):
            return []
        some = [one for one in units if one[0].records]
        return [unit for (unit, _), waits in zip(some, self._kit.each(lambda one: self._held(source, *one, key, batch), some)) if not waits]

    def passed(self, source: model.Node, units: Iterable[Unit], out: Mapping[str, list[Row]]) -> None:
        """Estas versões passaram. O que elas deixam para trás sai da espera, se chegaram a todas as tabelas: `out`, de `Walk`."""
        ends, some = self.ends(source), [unit for unit in units if unit.records]
        look = self.marks(source.id) if ends and some else None
        if look is None:
            return
        reached = set.intersection(*({record for row in out.get(end, ()) for record in _records(row)} for end in ends))
        self._say(source.id, ((record, mark) for unit in some for record, version in unit.records.items() if record in reached
                              for mark in look(record) if not mark.code and mark.at < unit.at and version.covers(_version(mark))))

    def back(self, source: model.Node, units: Iterable[Unit]) -> None:
        """Estas linhas estão andando de novo, então não esperam mais. Quem falhar é anotado outra vez."""
        look = self.marks(source.id) if self.ends(source) else None
        if look:
            self._kit.each(lambda one: self._forget(source.id, *one), [
                (record, mark.place) for unit in units for record in unit.records or () for mark in look(record) if mark.origin == (unit.trace, unit.line)])

    def ends(self, source: model.Node) -> list[str]:
        """As tabelas aonde esta fonte chega sem passar por outra: depois de uma tabela só anda o que foi gravado nela, que já é a versão mais nova. Nenhuma
        quando alguma só acrescenta: aí cada versão é uma linha, e todas fazem falta."""
        if source.kind != "source" or self._engine.pipeline.mode != "live":
            return []
        found = [node for node in self._way(source) if node.kind == "destination"]
        return [node.id for node in found] if all(map(merges, found)) else []

    def _way(self, source: model.Node) -> list[model.Node]:
        """Os nós por onde passa o que sai desta fonte, até as primeiras tabelas."""
        reached, way = {source.id}, []
        for node in self._engine.pipeline.order():
            if reached.intersection(node.after):
                way.append(node)
                if node.kind != "destination":
                    reached.add(node.id)
        return way

    def _held(self, source: model.Node, unit: Unit, incident: str, key: str, batch: str) -> bool:
        assert unit.trouble
        part, code = f"waits:{source.id}", unit.trouble.kind in CODE
        same = not code and not any(node.when for node in (source, *self._way(source)))  # com `when`, cada versão pode ir para uma tabela
        if same and all(any(mark.incident == incident and mark.at > unit.at and _version(mark).covers(version) for mark in self._read(part, record))
                        for record, version in unit.records.items()):
            return False
        for record, version in unit.records.items():
            mine = Mark(incident, key, unit.line, unit.at, code, unit.trace, sorted(version.absent), sorted(version.odd), unit.known, batch)
            marks = self._note(part, record, mine)
            if same:
                self._say(source.id, ((record, mark) for mark in marks if mark.incident == incident and mark.at < unit.at and version.covers(_version(mark))))
            if not code:
                self._probe(source, record, version, mine, marks)
        return True

    def _probe(self, source: model.Node, record: str, version: Version, mine: Mark, marks: list[Mark]) -> None:
        """Uma versão mais nova pode ter passado antes de esta chegar. Ela anda de novo, sem contar nada: se chegar a todas as tabelas, esta sai."""
        doc = self._kit.state.get(f"known:{source.id}", safe_key(record))
        if doc is None or doc.data["at"] <= mine.at or any(mark.at == doc.data["at"] for mark in marks):
            return  # não há mais nova, ou ela também está esperando
        if Version.of(doc.data).covers(version):
            file, line = doc.data["by"], doc.data.get("line")
            self._kit.queue.send([{"t": "rows", "source": source.id, "file": file, "only": None if line is None else [line], "probe": True,
                                   "id": digest("probe", file, str(line), *map(str, mine.place))}])

    # Num destino -----------------------------------------------------------------------------------------------------------------------
    def refused(self, node: model.Node, line: Mapping[str, Any], incident: str, key: str, kind: str) -> None:
        """O destino recusou esta linha, e ela espera na ficha `key`. Mandada de novo, ela vai como estiver NA HORA: só a mais nova precisa esperar."""
        if merges(node):
            mine = Mark(incident, key, None, line["v"], kind in CODE, key, [], [], "", "")
            marks = self._note(f"waits:{node.id}", line["k"], mine)
            self._say(node.id, ((line["k"], mark) for mark in marks if not mark.code and mark.at < mine.at))

    def again(self, node: model.Node, line: Mapping[str, Any], held: list[str]) -> None:
        self._forget(node.id, line["k"], (held[0], held[1], None))

    def wrote(self, node: model.Node, lines: Iterable[Mapping[str, Any]], counted: bool) -> None:
        """O destino aceitou estas linhas. A mesma versão só está anotada quando quem começou esta volta a viu recusada e morreu: se ele não chegou a somar
        (`counted`), a ficha dela some sem conta nenhuma."""
        look = self.marks(node.id) if merges(node) else None
        found = [(line, mark) for line in lines for mark in look(line["k"]) if mark.at <= line["v"]] if look else []
        ghosts = [(line["k"], mark.place) for line, mark in found if mark.at == line["v"] and not counted]
        self._kit.each(lambda one: self._kit.state.delete(f"held:{one[1][0]}", one[1][1]), ghosts)
        self._kit.each(lambda one: self._forget(node.id, *one), ghosts)
        self._say(node.id, ((line["k"], mark) for line, mark in found if (line["k"], mark.place) not in ghosts and not mark.code))

    # A mensagem ------------------------------------------------------------------------------------------------------------------------
    def work(self, message: Message, deadline: float) -> None:
        """Tira estas linhas de uma ficha. Repetida, não acha mais nada para tirar."""
        kit, desk, body = self._kit, self._engine.desk, message.body
        (incident, key), who, waits = body["held"], body["who"], kit.now() < body["since"] + LOST
        read = lambda: kit.state.get(f"held:{incident}", key)
        doc = read()
        if doc is None:
            batches = {mark.batch for record, _ in who for mark in self._read(f"waits:{body['source']}", record) if mark.place[:2] == (incident, key)}
            kit.each(desk.ended, sorted(filter(None, batches)))
            doc = read()
            if doc is None and batches and waits:
                return kit.later(message, SOON)  # quem a segura ainda não terminou de guardar
        if doc and _still(doc.data, who):
            if "batch" in doc.data:
                desk.ended(doc.data["batch"])
            batch, task = desk.open(deadline), hold.thrown(doc)
            said = desk.claim(task, batch)
            if said == MINE:
                tally = Tally(kit.day())
                with desk.care(batch, [task]):
                    self._trim(incident, read(), task, who, tally)  # lida de novo: agora só nós mexemos nela
                    if not desk.close(batch, [task], tally.data):
                        return kit.queue.retry(message, 1)
            elif waits and (said != FINISHED or read()):  # a pessoa acabou de mandar esta ficha de novo, ou outra mensagem destas está nela
                return kit.later(message, max(1.0, task.until - kit.now() + 1))
        kit.each(lambda one: self._forget(body["source"], one[0], (incident, key, one[1])), who)
        kit.queue.ack(message)

    def _trim(self, incident: str, doc: Doc | None, task: Task, who: list[list[Any]], tally: Tally) -> None:
        """Um evento espera enquanto um registro dele esperar. De uma página sai cada linha."""
        left: list[Any] | None = task.left
        if doc:
            place, old = {"part": f"held:{incident}", "key": doc.key}, doc.data
            left = _left(old, who)
            freed = (len(old["only"]) - len(left)) if old.get("only") is not None else int(not left)
            if freed:
                tally.freed(incident, freed)
                tally.count("held", -freed)
                if "to" not in old and not old["counted"]:  # estas já tinham contado como linhas
                    tally.count("ignored", freed)
            if not left:
                task.drop.append(place)
                line = self._kit.state.get("feed", old["feed"]) if old.get("feed") else None
                task.feed = {"key": line.key, "doc": {**line.data, "state": "ignored" if old["only"] is None else "ok"}} if line else None
                return
            if old.get("only") is None:
                task.put.append({**place, "doc": {**old, "records": left}})
                left = None
            else:
                names = [one for one in old["names"] if one[0] in left]
                task.put.append({**place, "doc": {**old, "only": left, "rows": len(left), "names": names, "title": joined([name for _, name in names], len(left))}})
        # A ficha continua lá, ou quem a mandou de novo parou no meio e volta para terminar: a tarefa fica como estava, só com o que falta
        task.then = {"state": "open", "first": task.first, "tries": task.tries, "left": left, "again": True, "next": self._kit.now()}

    # As anotações ----------------------------------------------------------------------------------------------------------------------
    def forget(self, incident: str) -> None:
        """A pessoa jogou fora o que este incidente segurava."""
        for node in self._engine.pipeline.nodes:
            after = ""
            while docs := self._kit.state.list(f"waits:{node.id}", after=after, limit=FEW):
                after = docs[-1].key
                self._kit.each(lambda one: self._forget(node.id, *one), [(doc.key, mark.place) for doc in docs for mark in _marks(doc) if mark.incident == incident])

    def _read(self, part: str, record: str) -> list[Mark]:
        doc = self._kit.state.get(part, safe_key(record))
        return _marks(doc) if doc else []

    def _note(self, part: str, record: str, mine: Mark) -> list[Mark]:
        """Anota, e devolve o que espera agora: de duas versões anotadas ao mesmo tempo, pelo menos uma vê a outra. Quem morreu no meio deixou uma
        anotação desta mesma linha para uma ficha que nunca existiu."""
        def edit(old: dict[str, Any]) -> dict[str, Any]:
            return {"held": [*(one for one in old.get("held", ()) if Mark(*one).origin != mine.origin), [*mine]][-MOST:]}
        return [Mark(*one) for one in self._kit.change(part, safe_key(record), edit, ttl=3 * KEEP)["held"]]

    def _forget(self, id: str, record: str, place: tuple[str, str, int | None]) -> None:
        part, state = f"waits:{id}", self._kit.state
        while doc := state.get(part, safe_key(record)):
            gone, left = [mark for mark in _marks(doc) if mark.place == place], [one for one in doc.data["held"] if Mark(*one).place != place]
            if not gone:
                return
            for known in filter(None, (mark.known for mark in gone)):
                state.delete(f"known:{id}", known)
            with contextlib.suppress(Conflict):
                if left:
                    state.put(part, doc.key, {"held": left}, expect=doc.version, ttl=3 * KEEP)
                else:
                    state.delete(part, doc.key, expect=doc.version)
                return

    def _say(self, id: str, found: Iterable[tuple[str, Mark]]) -> None:
        groups: dict[tuple[str, str], list[list[Any]]] = {}
        for record, mark in found:
            groups.setdefault((mark.incident, mark.key), []).append([record, mark.line])
        now = self._kit.now()
        if groups:
            self._kit.queue.send([{"t": "newer", "source": id, "held": [*held], "who": who[at:at + WHO], "since": now, "id": digest(*held, *map(str, who[at]))}
                                  for held, who in groups.items() for at in range(0, len(who), WHO)])


def _marks(doc: Doc) -> list[Mark]:
    return [Mark(*one) for one in doc.data["held"]]


def _version(mark: Mark) -> Version:
    return Version(frozenset(mark.absent), frozenset(mark.odd))


def _records(row: Row) -> Iterable[str]:
    """De que registros da fonte é esta linha. A que um passo montou com várias é de todas elas."""
    return [row.record.partition(".")[2]] if row.record else [record for unit in row.units for record in unit.records or ()]


def _still(held: Mapping[str, Any], who: list[list[Any]]) -> bool:
    """Alguma destas linhas ainda está nesta ficha?"""
    return "to" in held or len(_left(held, who)) < len(held["records"] if held["only"] is None else held["only"])


def _left(held: Mapping[str, Any], who: list[list[Any]]) -> list[Any]:
    if "to" in held:
        return []
    if held["only"] is None:
        gone = {record for record, _ in who}
        return [record for record in held["records"] if record not in gone]
    lines = {line for _, line in who}
    return [line for line in held["only"] if line not in lines]
