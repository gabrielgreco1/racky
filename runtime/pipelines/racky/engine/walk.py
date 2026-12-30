"""O caminho das linhas pelos nós, da fonte até a porta dos destinos. Não grava em destino nenhum: quem grava é `landing.py`.

Um `Unit` com problema num galho continua nos outros: a linha chega ao banco mesmo que o aviso no Slack tenha quebrado, e soltar depois não
grava nada em dobro.
"""

from __future__ import annotations

import collections
import contextlib
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any, TypeVar

from racky import checks, model, values
from racky.engine.books import Tally
from racky.engine.hands import Trouble, isolate
from racky.engine.intake import Row, passes
from racky.engine.kit import digest, stamp
from racky.engine.match import Match, people
from racky.engine.rows import row_key

if TYPE_CHECKING:
    from racky.engine.core import Engine
    from racky.engine.dates import Ask

_One = TypeVar("_One")
SEEN = "racky-seen-"  # o destino com que um teste olha o que saiu de um nó (`racky/control/story.py`)
CHUNK = 100  # linhas por chamada de um passo


class Walk:
    def __init__(self, engine: Engine, source: model.Node, rows: list[Row], tally: Tally, deadline: float, enter: tuple[model.Node, str] | None = None):
        """`enter`: as linhas não vêm da fonte, voltam a este passo pelo lado deste nó, porque ele pediu (`dates.py`)."""
        self._engine, self._kit, self.source, self._tally = engine, engine.kit, source, tally
        self.pipeline = engine.pipeline
        self._deadline = deadline
        self._late = deadline - max(5.0, (deadline - engine.now()) * 0.2)  # sobra para gravar e fechar o lote
        self._enter, side = enter or (None, source.id)
        self.flow: dict[str, list[Row]] = {side: rows}
        self.arrived: dict[str, list[Row]] = {}  # passo que marca datas → o que chegou a ele
        self.asks: dict[str, list[Ask]] = {}     # e o que ele marcou
        self.out: dict[str, list[Row]] = {}
        self.matches: list[Match] = []
        self._using = contextlib.ExitStack()
        self._shot: tuple[int, dict[str, str]] | None = None
        self._later = 0          # o número de um caminho refeito, num pipeline em que uma conta depende da hora
        self._same = set[str]()  # o que um passo já fez neste caminho, com a mesma foto

    def run(self) -> None:
        order = self.pipeline.order()
        if any(unit.task.again for rows in self.flow.values() for row in rows for unit in row.units) and any(map(self._engine.dates.uses, order)):
            self._later = self._engine.keep.bump() or int(self._engine.now() * 1000)  # a tentativa de antes parou no meio, e contou com outra hora
        with self._using:
            if self._enter:
                self._visit(self._enter)
                self.flow = {self._enter.id: self.flow[self._enter.id]}  # quem mais ouve aquele lado já teve estas linhas
            for node in order[order.index(self._enter or self.source) + 1:]:
                if any(self.flow.get(before) for before in node.after):
                    self._visit(node)

    def _kept(self) -> tuple[int, dict[str, str]]:
        """A foto das fontes guardadas (`Keep.shot`), tirada quando o primeiro passo precisa: uma só para o caminho todo."""
        self._shot = self._shot or self._using.enter_context(self._engine.keep.shot())
        return self._shot

    def seen(self, row: Row) -> int:
        """O desempate entre duas contas da mesma linha: a foto que cada uma viu. Os avisos de uma fonte que não é guardada não entram na foto, então
        entre dois deles a ordem é a hora de cada um."""
        number = max(self._shot[0] if self._shot else 0, self._later)
        if self._enter:  # nada chegou, então a foto pode ser a mesma da conta de antes: o que desempata é a hora marcada. A calada perde de todas
            wakes = [unit.wake for unit in row.units if unit.wake]
            return 0 if any(wake.quiet for wake in wakes) else max(number, *(wake.seen for wake in wakes))
        return number if not number or self.source.keep else max(number, int(max(unit.at for unit in row.units) * 1000))

    def makers(self, node: model.Node) -> dict[str, float | None]:
        """Com que nome fica no destino a linha que um passo montou do zero, sem dizer de que registro ela é, e a hora da foto de onde ele a tirou; None
        quando a hora dela é a do evento. É por aqui que o apagado de uma fonte alcança também a linha que não diz ser dela."""
        if not self.source.keep:
            return {self.source.id: None}
        photo = self._shot[0] / 1000 if self._shot else 0
        return {id: photo for id in self.pipeline.upstream(node.id) if self.pipeline.node(id).code}

    def _visit(self, node: model.Node) -> None:
        started = time.monotonic()
        came = [row for before in node.after for row in self._from(node, before)]
        rows = [row for row in came if self._passes(node, row)]
        if node.kind == "destination":
            if node.how == "append":
                rows = [row for row in rows if not any(unit.wake and (unit.wake.quiet or node.id in unit.wake.said) for unit in row.units)]
            if self.source.keep and any(row.data.get("_deleted") for row in rows):
                self._kept()  # para `makers`
            self.out[node.id] = rows
            return  # os nós de depois recebem o que for GRAVADO, quando for gravado
        if node.match:
            made = self._match(node, rows)
        else:  # o que foi apagado só tem a chave: não há o que limpar nem conferir
            gone = [row for row in rows if row.data.get("_deleted")]
            left = self._left(node, gone) if self.source.keep else []
            if node is self._enter or self._engine.dates.uses(node):
                self.arrived[node.id] = [row for row in (*came, *left) if not row.late]
            made = gone + self._work(node, [*(row for row in rows if not row.data.get("_deleted")), *left])
        self.flow[node.id] = made
        self._tally.node(node.id, self._engine.now(), rows=len(made), seconds=time.monotonic() - started)

    def _left(self, node: model.Node, gone: list[Row]) -> list[Row]:
        """O que sobrou das linhas apagadas nas outras fontes guardadas passa de novo por este passo: a entrega de um pedido que a loja apagou ainda faz uma
        linha? Só ele sabe, e `Landing.merge` tira a que ele não fizer mais."""
        found = []
        for row, left in orphans(self._engine, node, [row for row in gone if not row.late], lambda row: row.data) if node.code else ():
            before = f"{left['_source']}:" if len(node.after) > 1 else ""
            found.append(replace(row, data=left, record=record_of(self.pipeline, left), name=f"{before}{row.name}~{record_of(self.pipeline, left)}"))
        return found

    def _from(self, node: model.Node, before: str) -> list[Row]:
        """Onde dois caminhos se encontram a mesma linha pode chegar duas vezes, e o nome diz por onde ela veio."""
        rows = self.flow.get(before, [])
        return [replace(row, name=f"{before}:{row.name}") for row in rows] if len(node.after) > 1 else rows

    def _passes(self, node: model.Node, row: Row) -> bool:
        if not passes(node, row.data):
            return False
        changed = row.units[0].changed
        if not node.when or changed is None or not self._only_adds(node):
            return True
        # Depois de um destino a linha passa a cada mudança. Um aviso de "compra acima de 1000" sai quando a compra muda, não quando o telefone muda.
        return any(changed & {rule.get("field"), *rule.get("fields", ())} for rule in node.when)

    def _only_adds(self, node: model.Node) -> bool:
        return all(one.how == "append" for one in self.pipeline.of("destination") if one.id == node.id or node.id in self.pipeline.upstream(one.id))

    def _work(self, node: model.Node, rows: list[Row]) -> list[Row]:
        made = self._code(node, rows) if node.code and rows else rows
        return self._check(node, made) if node.rules else made

    def _code(self, node: model.Node, rows: list[Row]) -> list[Row]:
        whole = self._engine.hands.takes(node) != "row"
        done: list[Row] = []
        alone = self._enter and not tables_only(self.pipeline, node)  # um canal precisa saber de quem é cada linha que sai
        groups = _by(rows, lambda row: (id(row.units[0] if alone else row.units[0].task), row.units[0].wake and row.units[0].wake.quiet)) if whole else \
            _chunks(_by(rows, lambda row: (row.data.get("_table"), self._day(row))))
        for some in groups:
            if self._engine.now() > self._late:
                for row in some:
                    for unit in row.units:
                        unit.later = node
            elif whole and self._enter:  # voltam cem pedidos que nunca vieram juntos: o que quebra não segura os outros
                good, bad = isolate(some, lambda part: self._together(node, part), lambda trouble: trouble.kind in ("stop", "bug"))
                done += good
                for row, trouble in bad:
                    row.fail(node, trouble)
            elif whole:
                try:
                    done += self._together(node, some)
                except Trouble as trouble:
                    for row in some:
                        row.fail(node, trouble)
            else:
                good, bad = isolate(some, lambda part: self._each(node, part), _one_row)
                done += good
                for row, trouble in bad:
                    row.fail(node, trouble)
        return done

    def _day(self, row: Row) -> str:
        return self._kit.day(None if self._enter else row.units[0].at)

    def _asked(self, node: model.Node, rows: list[Row], asked: list[Any]) -> None:
        if asked:
            self.asks.setdefault(node.id, []).extend(list(self._engine.dates.asked(node, rows, asked)))

    def _each(self, node: model.Node, rows: list[Row]) -> list[Row]:
        made, many, once, asked = [], collections.Counter[int](), tables_only(self.pipeline, node), list[Any]()
        found = self._engine.hands.step(node, [row.data for row in rows], self._deadline, asked, day=self._day(rows[0]), keep=self._kept()[1], once=once)
        self._asked(node, rows, asked)
        for data, at in found:
            if data.get("_source") == node.id and "_at" not in data:  # como em `_together`; a atrasada fica com a hora dela, e não passa por cima
                if once and not rows[at].late:
                    if (text := digest(node.id, values.dumps(data), size=32)) in self._same:
                        continue
                    self._same.add(text)
                data = {**data, "_at": rows[at].data["_at"] if rows[at].late and "_at" in rows[at].data else stamp(self._kept()[0] / 1000)}
            made.append(replace(rows[at], data=data, name=f"{rows[at].name}.{many[at]}" if many[at] else rows[at].name))
            many[at] += 1
        return made

    def _together(self, node: model.Node, rows: list[Row]) -> list[Row]:
        """Um passo que cruza linhas: o que sai é de todas as que entraram, então elas são seguradas juntas. A linha atrasada de uma fonte guardada não
        entra: ele conta o que vale agora, e quem trouxe a mais nova já passou por aqui, ou vai passar."""
        rows, inputs, asked = [row for row in rows if not row.late], None, list[Any]()
        if not rows:
            return []
        if len(node.after) > 1:
            inputs = {before: values.encode({**row.data, "_trace": [str(at)]} for at, row in enumerate(rows) if row.name.startswith(f"{before}:"))
                      for before in node.after}
        made = self._engine.hands.step(node, [row.data for row in rows], self._deadline, asked, inputs=inputs, day=self._day(rows[0]), keep=self._kept()[1])
        self._asked(node, rows, asked)
        units, same = list(dict.fromkeys(unit for row in rows for unit in row.units)), collections.Counter[str]()
        whose = rows[0].name if self._enter else units[0].task.message.body["file"]
        came, went = collections.defaultdict[str, list[str]](list), collections.Counter(record_of(self.pipeline, data) for data, _ in made)
        for row in rows:
            came[row.record].append(row.name)
        done = []
        for data, _ in made:
            # Uma linha de um registro que entrou uma vez e saiu uma vez tem o nome da que entrou: feita de novo mais tarde, com outra conta da hora, ela é a
            # mesma. Nas outras o nome sai do conteúdo: se faltou uma linha na entrada, o lugar das outras na saída muda.
            record = record_of(self.pipeline, data)
            text = came[record][0] if record and went[record] == 1 and len(came.get(record, ())) == 1 else \
                digest(whose, values.dumps({name: value for name, value in data.items() if name not in values.MARKS}))
            if self.source.keep and "_source" not in data:  # uma linha montada do zero é a palavra do passo, da hora da foto, seja quem for que o acordou
                data = {**data, "_source": node.id, "_at": stamp(self._kept()[0] / 1000)}
            done.append(Row(data, units, name=f"{text}.{same[text]}"))
            same[text] += 1
        return done

    def _check(self, node: model.Node, rows: list[Row]) -> list[Row]:
        good, rules = [], node.rules
        for row in rows:
            reasons = checks.row(rules, row.data)
            if not reasons:
                good.append(row)
                continue
            broken = next(rule for rule in rules if checks.row([rule], row.data))
            row.fail(node, Trouble("check", "; ".join(reasons), mark=values.dumps(broken), title=f"{node.title}: not {checks.title(broken)}"))
        return good

    def _match(self, node: model.Node, rows: list[Row]) -> list[Row]:
        assert node.match
        by, into = list(node.match["by"]), node.match["into"]
        match = Match(self._kit, node.id, by, [self._engine.landing.table(one) for one in people(self.pipeline, node)])
        self.matches.append(match)
        done = []
        for row, person in zip(rows, self._kit.each(lambda row: match.person(row.data, row.record, row.units[0].at), rows)):
            if person is None:
                row.fail(node, nobody(node))
            elif person:
                done.append(replace(row, data={**row.data, into: person}))
        return done


def tables_only(pipeline: model.Pipeline, node: model.Node) -> bool:
    """O que sai daqui só chega a tabelas, onde a mesma linha duas vezes é uma? Duas mensagens iguais são duas."""
    return not any(to.how == "append" and not to.id.startswith(SEEN) and node.id in pipeline.upstream(to.id) for to in pipeline.of("destination"))


def orphans(engine: Engine, node: model.Node, gone: list[_One], data: Callable[[_One], Mapping[str, Any]]) -> Iterator[tuple[_One, dict[str, Any]]]:
    """(o que foi apagado, uma linha viva com a mesma chave numa fonte que chega direto a este passo), para cada tabela do fim."""
    pipeline, told = engine.pipeline, set[str]()
    for key in {to.key for to in pipeline.of("destination") if to.how != "append" and node.id in pipeline.upstream(to.id)}:
        named = {row_key(values.plain(data(one)[column]) for column in key): one for one in gone if key and all(data(one).get(column) not in (None, "") for column in key)}
        for name, rows in ((engine.keep.alike(node, key, named) or {}) if named else {}).items():
            for row in rows:
                if row["_source"] in node.after and (who := record_of(pipeline, row)) not in told:
                    told.add(who)
                    yield named[name], row


def record_of(pipeline: model.Pipeline, row: Mapping[str, Any]) -> str:
    """O registro no app de onde esta linha veio, enquanto os passos não tiraram a chave dela."""
    source = next((node for node in pipeline.of("source") if node.id == row.get("_source")), None)
    what = pipeline.connectors[source.connector or ""].gives.get(row.get("_table") or "", {}) if source else {}
    parts = [row.get(column) for column in what.get("key") or ()]
    return f"{row['_source']}.{row['_table']}:{row_key(parts)}" if parts and None not in parts else ""


def nobody(node: model.Node) -> Trouble:
    """Não há como saber de quem é esta linha."""
    assert node.match
    names = " or ".join(node.match["by"])
    return Trouble("needed", f"There is no {names} to tell who this is.", mark="nobody", title=f"{node.title}: no {names}")


def _one_row(trouble: Trouble) -> bool:
    """O erro pode ser de uma linha só? Arquivo que nem abre e app fora do ar são de todas."""
    return trouble.kind == "stop" or trouble.kind == "bug" and "row" in trouble.more


def _by(rows: Iterable[Row], what: Callable[[Row], Any]) -> list[list[Row]]:
    groups: dict[Any, list[Row]] = {}
    for row in rows:
        groups.setdefault(what(row), []).append(row)
    return list(groups.values())


def _chunks(groups: list[list[Row]]) -> list[list[Row]]:
    return [group[at: at + CHUNK] for group in groups for at in range(0, len(group), CHUNK)]
