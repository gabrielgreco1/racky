"""O caminho das linhas pelos nós, da fonte até a porta dos destinos. Não grava em destino nenhum: quem grava é `landing.py`.

Um `Unit` com problema num galho continua nos outros: a linha chega ao banco mesmo que o aviso no Slack tenha quebrado, e soltar depois não
grava nada em dobro.
"""

from __future__ import annotations

import collections
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from racky import checks, model, values
from racky.engine.books import Tally
from racky.engine.hands import Trouble, isolate
from racky.engine.intake import Row
from racky.engine.kit import digest
from racky.engine.match import Match, people

if TYPE_CHECKING:
    from racky.engine.core import Engine

CHUNK = 100  # linhas por chamada de um passo


class Walk:
    def __init__(self, engine: Engine, source: model.Node, rows: list[Row], tally: Tally, deadline: float, *, dry: bool = False):
        """`dry`: só ensaia. Não junta pessoas, não confere regra que é do conjunto e leva as linhas também aos nós depois de um destino."""
        self._engine, self._kit, self.source, self._tally, self._dry = engine, engine.kit, source, tally, dry
        self.pipeline = engine.pipeline
        self._deadline = deadline
        self._late = deadline - max(5.0, (deadline - engine.now()) * 0.2)  # sobra para gravar e fechar o lote
        self.flow: dict[str, list[Row]] = {source.id: rows}
        self.out: dict[str, list[Row]] = {}
        self.matches: list[Match] = []

    def run(self) -> None:
        order = self.pipeline.order()
        for node in order[order.index(self.source) + 1:]:
            if any(self.flow.get(before) for before in node.after):
                self._visit(node)

    def _visit(self, node: model.Node) -> None:
        started = time.monotonic()
        rows = [row for before in node.after for row in self._from(node, before) if self._passes(node, row)]
        if node.kind == "destination":
            self.out[node.id] = rows
            if self._dry:
                self.flow[node.id] = rows
            return  # fora do ensaio, os nós de depois recebem o que for GRAVADO, quando for gravado
        if node.match:
            made = self._match(node, rows)
        else:  # o que foi apagado só tem a chave: não há o que limpar nem conferir
            made = [row for row in rows if row.data.get("_deleted")] + self._work(node, [row for row in rows if not row.data.get("_deleted")])
        self.flow[node.id] = made
        self._tally.node(node.id, self._engine.now(), rows=len(made), seconds=time.monotonic() - started)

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
        for some in _by(rows, lambda row: id(row.units[0].task)) if whole else _chunks(_by(rows, lambda row: row.data.get("_table"))):
            if self._engine.now() > self._late:
                for row in some:
                    for unit in row.units:
                        unit.later = node
            elif whole:
                done += self._together(node, some)
            else:
                good, bad = isolate(some, lambda part: self._each(node, part), _one_row)
                done += good
                for row, trouble in bad:
                    row.fail(node, trouble)
        return done

    def _each(self, node: model.Node, rows: list[Row]) -> list[Row]:
        made, many = [], collections.Counter[int]()
        for data, at in self._engine.hands.step(node, [row.data for row in rows], self._deadline):
            made.append(replace(rows[at], data=data, name=f"{rows[at].name}.{many[at]}" if many[at] else rows[at].name))
            many[at] += 1
        return made

    def _together(self, node: model.Node, rows: list[Row]) -> list[Row]:
        """Um passo que cruza linhas: o que sai é de todas as que entraram, então elas são seguradas juntas."""
        inputs = None
        if len(node.after) > 1:
            inputs = {before: values.encode(row.data for row in rows if row.name.startswith(f"{before}:")) for before in node.after}
        try:
            made = self._engine.hands.step(node, [row.data for row in rows], self._deadline, inputs=inputs)
        except Trouble as trouble:
            for row in rows:
                row.fail(node, trouble)
            return []
        units, same = list(dict.fromkeys(unit for row in rows for unit in row.units)), collections.Counter[str]()
        done = []
        for data, _ in made:  # o nome sai do conteúdo: se faltou uma linha na entrada, o lugar das outras na saída muda
            text = digest(units[0].task.message.body["file"], values.dumps(data))
            done.append(Row(data, units, name=f"{text}.{same[text]}"))
            same[text] += 1
        return done

    def _check(self, node: model.Node, rows: list[Row]) -> list[Row]:
        good, rules = [], [rule for rule in node.rules if not self._dry or not checks.problems([rule], live=True)]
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
        if self._dry:
            return [replace(row, data={**row.data, into: "c_test"}) for row in rows]
        match = Match(self._kit, node.id, by, [self._engine.landing.table(one) for one in people(self.pipeline, node)])
        self.matches.append(match)
        done = []
        for row, person in zip(rows, self._kit.each(lambda row: match.person(row.data, row.record, row.units[0].at), rows)):
            if person is None:
                row.fail(node, nobody(node))
            elif person:
                done.append(replace(row, data={**row.data, into: person}))
        return done


def passes(node: model.Node, row: dict[str, Any]) -> bool:
    """A linha cumpre o `when` deste nó? O que foi apagado passa sempre: só a chave vem, e quem vem depois precisa saber."""
    return not node.when or bool(row.get("_deleted")) or not checks.row(node.when, row)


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
