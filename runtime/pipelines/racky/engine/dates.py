"""O que um passo marcou para olhar de novo (`ctx.again`): "este pedido está atrasado" muda com o relógio, e não com um aviso do app.

Um passo só anda quando chega uma linha. Aqui fica, por passo e linha, a hora em que ele quer a mesma linha outra vez:
- `again:<passo>/<linha>` = {"who", "at", "seen", "by", "source", "before", "names", "record", "trace", "said", "had", "due"?, "rows"?}: o último encontro
  desta linha com o passo, e o que ele marcou nele. Sem `due` nada está marcado: a ficha só fica (30 dias) para um aviso atrasado não marcar por cima.
- `when:<passo>/<hora>-<linha>` = {"source", "before", "line": [a ficha de cima, "at", "seen", "due"]}: a mesma coisa na ordem do tempo. O relógio só lê
  o que venceu.

Quando vence, o relógio manda uma página cuja "fonte" é o próprio passo (`raw/<passo>/<dia>/wake-<nome>.jsonl`), e dali em diante ela é uma página como as
outras: tenta de novo, fica segurada, conta para o teto, espera a pausa. Ela diz QUE linha, e não o que há nela: vale a linha como está agora. Da fonte com
`keep`, e da tabela, ela é lida de lá, e a que saiu não volta. De uma fonte sem `keep`, ou com outro passo no meio, ninguém mais tem a linha, então a ficha
leva a última cópia que o passo recebeu; é a mais nova, porque cada versão nova troca a ficha, e o apagado também passa pelo passo.

A linha volta com a hora que tinha: nada nela é palavra nova do app. O que o passo conta agora ganha do que ele contou antes pela foto (`Walk.seen`): a de
uma volta é a hora marcada, que é sempre depois da conta que a marcou. A volta calada (`Wake.quiet`) só refaz a tabela, e perde de qualquer outra conta.

Quem só acrescenta (um canal) recebe a mesma versão da linha uma vez só: é o que `said` lembra. `had` é o `said` de antes desta tarefa: se ela morrer antes
de valer, o que ela ia mandar ainda não saiu.
"""

from __future__ import annotations

import collections
import contextlib
import math
from collections.abc import Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

from racky import model, values
from racky.engine import trace
from racky.engine.books import Tally
from racky.engine.desk import Task
from racky.engine.hands import DEATHS, Trouble, crashed
from racky.engine.intake import Opened, Row, Unit, Wake
from racky.engine.kit import KEEP, day, digest, pieces
from racky.engine.landing import merges, moment
from racky.engine.rows import MAX_DOC, row_key
from racky.engine.walk import Walk, record_of
from racky.ports import ABSENT, Conflict, Doc, safe_key

if TYPE_CHECKING:
    from racky.engine.core import Engine

NEAR = 60      # segundos, no mínimo, até uma linha voltar: um passo que sempre marca para já não vira um laço
PAGE = 500     # fichas lidas de cada vez
PAGES = 4      # páginas por batida do relógio: dez mil pedidos que vencem à meia-noite levam cinco minutos, e os avisos do dia passam no meio
CALM = 50      # mensagens esperando: com mais que isto só vai uma página por batida
EACH = 100     # linhas por mensagem
_LAST = 9_999_999_999_999
WAKE = "wake-"


class Ask(NamedTuple):
    before: str            # por que lado do passo a linha entra
    who: str
    due: float
    row: Row | None        # None: uma linha guardada, que não era a que chegou
    by: list[Row]          # com que linhas na mão o passo marcou


class Dates:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit

    def uses(self, node: model.Node) -> bool:
        """Este nó marca datas? Só dele se paga uma leitura por linha para desmarcar."""
        return self._engine.pipeline.mode == "live" and self._engine.hands.dates(node)

    # De que linha se fala ------------------------------------------------------------------------------------------------------------
    def who(self, data: Mapping[str, Any], record: str = "") -> str:
        """Quem é esta linha, para reconhecer a próxima versão dela: a chave com que a fonte a guarda, ou o registro no app. "" quando não dá para saber."""
        source = self._source(data.get("_source"))
        if source and source.keep and data.get("_table") in source.tables:
            parts = [data.get(column) for column in self._engine.keep.key(source, data["_table"])]
            if parts and all(part not in (None, "") for part in parts):
                return f"{source.id}.{data['_table']}:{row_key(values.plain(part) for part in parts)}"
        return record or record_of(self._engine.pipeline, data)

    def place(self, step: model.Node, row: Row) -> tuple[str, str]:
        """Por que lado do passo esta linha entrou, e quem ela é. Sem nada que diga quem, cada uma que chega é outra."""
        before, name = _side(step, row)
        if self._engine.pipeline.node(before).kind == "destination":
            return before, name.rpartition("@")[0] or name      # "people/c_81@1766..." (`Flush._forward`)
        return before, self.who(row.data, row.record) or name

    def asked(self, step: model.Node, rows: list[Row], found: Iterable[list[Any]]) -> Iterator[Ask]:
        """O que o passo marcou com estas linhas na mão: [o lugar da que chegou, ou None; a que ele disse, ou None; a hora]."""
        for at, given, due in found:
            if given is None:
                yield Ask(*self.place(step, rows[at]), due, rows[at], [rows[at]])
                continue
            source, who = self._source(given["_source"]), self.who(given)
            if source is None or not source.keep or source.id not in step.after or not who:
                raise Trouble("stop", "ctx.again(when, row) needs a row as it came: one this step received, or one from ctx.rows() of a source that is in its "
                                      '"after". Use it before you change the row.', mark="again", title=f"{step.title}: ctx.again got a row it does not know")
            yield Ask(source.id, who, due, None, rows if at is None else [rows[at]])

    def _source(self, id: Any) -> model.Node | None:
        return next((node for node in self._engine.pipeline.of("source") if node.id == id), None)

    # Marcar --------------------------------------------------------------------------------------------------------------------------
    def note(self, walk: Walk) -> None:
        """Depois que as linhas chegaram à porta dos destinos, e antes de o lote valer: refeito, dá no mesmo. A linha que parou no caminho não marca nem
        desmarca, porque ela ainda vai passar."""
        for id in {**walk.arrived, **walk.asks}:
            self._kit.each(lambda one: self._set(id, *one), list(self._news(walk, self._engine.pipeline.node(id))))

    def _news(self, walk: Walk, step: model.Node) -> Iterator[tuple[str, dict[str, Any]]]:
        """(nome da ficha, a ficha nova) de cada linha que passou pelo passo, e de cada uma que ele marcou."""
        rows, asks = collections.defaultdict[tuple[str, str], list[Row]](list), collections.defaultdict[tuple[str, str], list[Ask]](list)
        for row in walk.arrived.get(step.id, ()):
            rows[self.place(step, row)].append(row)
        for ask in walk.asks.get(step.id, ()):
            if not (ask.row and ask.row.late):  # a versão mais nova já disse o que queria
                asks[ask.before, ask.who].append(ask)
        soon, heard = self._kit.now() + NEAR, self._heard(walk, step)
        for before, who in {**rows, **asks}:
            mine, here = asks.get((before, who), []), rows.get((before, who), [])
            newest = max(map(_at, [*here, *(ask.row for ask in mine if ask.row)]), default=0.0)   # duas versões no mesmo lote: fala a mais nova
            mine, here = [ask for ask in mine if ask.row is None or _at(ask.row) == newest], [row for row in here if _at(row) == newest]
            by = here or [row for ask in mine for row in ask.by]
            units = {id(unit): unit for row in by for unit in row.units}
            what = None if any(unit.trouble or unit.later or unit.wake and unit.wake.quiet for unit in units.values()) else self._what(walk, step, before, who, here, mine)
            if what is None:
                continue
            first = next(iter(units.values()))
            said = {to for to, some in heard.items() if any((one, unit) in some for one in (who, "") for unit in units)}
            new = {"who": who, "before": before, "seen": max(walk.seen(row) for row in by), "by": first.task.id, "trace": first.trace, "said": sorted(said), **what}
            if mine:
                new["due"] = math.ceil(max(min(ask.due for ask in mine), soon) * 1000) / 1000
            if len(values.dumps(new).encode()) > MAX_DOC:
                for row in by:
                    row.fail(step, Trouble("stop", "This row is over 290 KB, too big for ctx.again.", mark="again", title=f"{step.title}: a row is too big"))
                continue
            yield safe_key(f"{before}/{who}"), new

    def _what(self, walk: Walk, step: model.Node, before: str, who: str, rows: list[Row], asks: list[Ask]) -> dict[str, Any] | None:
        """De onde a linha vai ser lida quando a hora chegar, e a hora que ela tem hoje."""
        node = self._engine.pipeline.node(before)
        if not rows:                                  # uma linha guardada, que não é a que chegou
            now = self._engine.keep.current(node, who.partition(".")[2])
            at = moment(now[1], now[0]) if now else 0.0
            return {"at": at, "source": before, "names": [f"again/{who}@{at}"], "record": who} if now else None
        some = [ask.row for ask in asks if ask.row] or rows
        some = list({id(row): row for row in some}.values())
        what = {"at": _at(some[0]), "names": [_side(step, row)[1] for row in some], "record": some[0].record}
        if node.kind == "source" and node.keep or node.kind == "destination" and merges(node):
            return {**what, "source": before, "names": what["names"][:1]}
        return {**what, "source": walk.source.id, "rows": values.encode(row.data for row in some)}

    def _heard(self, walk: Walk, step: model.Node) -> dict[str, set[tuple[str, int]]]:
        """O que saiu daqui para cada canal: {canal: (de quem é a linha, ou "" quando ela não diz, e uma das tarefas dela)}. Duas versões da mesma linha
        podem vir no mesmo lote, e cada uma é da sua tarefa."""
        return {to: {("" if row.data.get("_source") == step.id else self.who(row.data, row.record), id(unit)) for row in rows
                     if not row.data.get("_deleted") for unit in row.units}   # o apagado não vai a canal nenhum
                for to, rows in walk.out.items() if self._engine.pipeline.node(to).how == "append" and step.id in self._engine.pipeline.upstream(to)}

    def _set(self, step: str, key: str, new: dict[str, Any]) -> None:
        """Troca a ficha desta linha, e a do tempo junto. Uma versão mais velha não muda nada."""
        state, part = self._kit.state, f"again:{step}"
        while True:
            doc = state.get(part, key)
            old = doc.data if doc else {}
            if not old and "due" not in new and "rows" not in new:
                return                 # a linha guardada nunca volta a uma versão velha; a cópia voltaria
            if old and _stamp(old) > _stamp(new):
                return
            had = old["had"] if old and old["by"] == new["by"] else old.get("said", []) if old.get("at") == new["at"] else []
            new = {**new, "had": had, "said": sorted({*had, *new["said"]})}
            try:
                state.put(part, key, new, expect=doc.version if doc else ABSENT, ttl=None if "due" in new else KEEP)
                break
            except Conflict:
                continue
        before, after = _ticket(key, old), _ticket(key, new)
        if before and before != after:
            state.delete(f"when:{step}", before)
        if after:
            state.put(f"when:{step}", after, {"source": new["source"], "before": new["before"], "line": [key, new["at"], new["seen"], new["due"]]})

    # O relógio -----------------------------------------------------------------------------------------------------------------------
    def mind(self, health: dict[str, Any]) -> float | None:
        """Manda de novo ao passo o que venceu. Devolve quando vence o próximo. `health` lembra dos passos que marcavam: de um que saiu nada fica."""
        nodes = {node.id: node for node in self._engine.pipeline.nodes if node.code} if self._engine.pipeline.mode == "live" else {}
        known, soon = {*health.get("again", ())}, list[float | None]()
        for gone in sorted(known - nodes.keys()):
            for part in (f"when:{gone}", f"again:{gone}"):
                while docs := self._kit.state.list(part, limit=PAGE):
                    self._kit.each(lambda doc: self._kit.state.delete(part, doc.key), docs)
        mine = [id for id, node in nodes.items() if id in known or self.uses(node)]
        still = []
        for id in mine:
            wrong = self._engine.guard(lambda: soon.append(self._mind(id)))
            if wrong:
                soon.append(0.0)
            if wrong or soon[-1] is not None or self.uses(nodes[id]):  # senão o código deixou de marcar, e já não há nada marcado
                still.append(id)
        if still or known:
            health["again"] = still
        return min((at for at in soon if at is not None), default=None)

    def _mind(self, step: str) -> float | None:
        state, part, now = self._kit.state, f"when:{step}", self._kit.now()
        for page in range(PAGES):
            tickets = state.list(part, until=f"{int(now * 1000) + 1:013d}", limit=PAGE)
            if not tickets:
                break
            if page and self._kit.queue.depth().waiting > CALM:
                return 0.0
            self._send(step, tickets, now)
            self._kit.each(lambda ticket: state.delete(part, ticket.key), tickets)  # depois de mandar: morrer no meio manda duas vezes, e a segunda não acha nada
        first = state.list(part, limit=1)
        return int(first[0].key[:13]) / 1000 if first else None

    def _send(self, step: str, tickets: list[Doc], now: float) -> None:
        groups = collections.defaultdict[tuple[str, str], list[list[Any]]](list)
        for ticket in tickets:
            data = ticket.data
            groups[data["source"], data["before"]].append(data["line"])
        sent = []
        for (source, before), lines in groups.items():
            for at in range(0, len(lines), EACH):
                some = lines[at:at + EACH]
                name = digest(step, source, before, values.dumps(some), size=32)
                file = f"raw/{step}/{day(now)}/{WAKE}{name}.jsonl"
                self._kit.files.put(file, b"".join(pieces([{"at": now, "source": source, "before": before}, *some])), type="application/x-ndjson")
                sent.append({"t": "rows", "source": step, "file": file, "id": name})
        self._kit.queue.send(sent)


class Woken:
    """Faz as vezes de `Intake` para uma página de linhas que voltam."""

    def __init__(self, engine: Engine, step: model.Node):
        self._engine, self._kit, self._step = engine, engine.kit, step
        self.short, self.changes = False, list[dict[str, Any]]()
        self._from = "", ""

    def open(self, tasks: list[Task]) -> list[Opened]:
        return [self._open(task) for task in tasks]

    def walk(self, rows: list[Row], tally: Tally, deadline: float) -> Walk:
        source, before = self._from
        node = next((node for node in self._engine.pipeline.nodes if node.id == source), self._step)
        return Walk(self._engine, node, rows, tally, deadline, enter=(self._step, before))

    def _open(self, task: Task) -> Opened:
        body, now = task.message.body, self._engine.now()
        data = self._kit.files.get(body["file"])
        if data is None or task.deaths >= DEATHS:
            unit = Unit(task, None, now, trace.key(body["file"]))
            unit.fail(self._step, Trouble("stop", "The saved copy of this is gone.") if data is None else crashed(f"{self._step.title} stops the program"))
            return [unit], []
        head, *lines = values.from_lines(data)
        self._from = head["source"], head["before"]
        if head["before"] not in self._step.after or all(node.id != head["source"] for node in self._engine.pipeline.nodes):
            self._kit.each(lambda line: self._kit.state.delete(f"again:{self._step.id}", line[0]), lines)
            self._engine.hands.log(self._step.id, f"{len(lines)} rows were not looked at again: {head['before']} does not come before {self._step.id} any more", "warn")
            return [], []
        only = task.left if task.left is not None else body.get("only")
        some = [(number, *lines[number]) for number in (range(len(lines)) if only is None else only)]
        opened = [one for one in self._kit.each(lambda one: self._row(task, *one), some) if one]
        return [unit for unit, _ in opened], [row for _, rows in opened for row in rows]

    def _row(self, task: Task, number: int, key: str, at: float, seen: int, due: float) -> tuple[Unit, list[Row]] | None:
        """A linha como está agora. None quando esta volta não vale mais: chegou uma versão nova dela, que já marcou o que queria, ou ela saiu. Se uma tentativa
        desta tarefa parou no meio ela anda mesmo assim, calada: a linha pode ter mudado no motor sem ter ido para a porta da tabela."""
        doc = self._kit.state.get(f"again:{self._step.id}", key)
        half = doc is not None and doc.data["by"] == task.id  # esta mesma tarefa já marcou por cima, e morreu antes de valer
        mine = doc is not None and (half or (*_stamp(doc.data), doc.data.get("due")) == (at, seen, due))
        if doc is None or not mine and not task.again:
            return None
        kept = doc.data
        now, found = self._now(kept)
        if not found and not mine:
            return None
        if not found:
            new = {name: value for name, value in kept.items() if name not in ("due", "rows")}
            with contextlib.suppress(Conflict):
                self._kit.state.put(f"again:{self._step.id}", key, {**new, "by": ""}, expect=doc.version, ttl=KEEP)
            return None
        wake = Wake(kept["who"], max(int(due * 1000), seen + 1), frozenset(kept["had"] if half else kept["said"]), quiet=not mine or now > kept["at"])
        unit = Unit(task, number, at, kept["trace"], wake=wake)
        return unit, [Row(data, [unit], kept["record"], name) for data, name in zip(found, kept["names"])]

    def _now(self, kept: Mapping[str, Any]) -> tuple[float, list[dict[str, Any]]]:
        """(a hora da linha de agora, ela). Nenhuma: ela saiu."""
        if "rows" in kept:
            return kept["at"], values.decode(kept["rows"])
        node = self._engine.pipeline.node(kept["before"])
        if node.kind == "source":
            now = self._engine.keep.current(node, kept["who"].removeprefix(f"{node.id}.")) if node.keep else None
            return (moment(now[1], now[0]), [now[1]]) if now else (0.0, [])
        doc = self._kit.state.get(f"row:{node.id}", kept["who"].removeprefix(f"{node.id}/"))
        if doc is None or doc.data.get("deleted") or "same_as" in doc.data:
            return 0.0, []
        return kept["at"], values.decode({"types": self._engine.landing.columns(node.id), "rows": [doc.data["row"]]})


def woke(body: Mapping[str, Any]) -> bool:
    """Esta mensagem é de linhas que voltam a um passo?"""
    return body.get("t") == "rows" and body["file"].rpartition("/")[2].startswith(WAKE)


def _side(step: model.Node, row: Row) -> tuple[str, str]:
    before, _, name = row.name.partition(":") if len(step.after) > 1 else (step.after[0], "", row.name)      # veja `Walk._from`
    return before, name


def _at(row: Row) -> float:
    return moment(row.data, max(unit.at for unit in row.units))


def _stamp(doc: Mapping[str, Any]) -> tuple[float, int]:
    return doc["at"], doc["seen"]


def _ticket(key: str, doc: Mapping[str, Any]) -> str:
    return safe_key(f"{min(int(doc['due'] * 1000), _LAST):013d}-{key}") if "due" in doc else ""
