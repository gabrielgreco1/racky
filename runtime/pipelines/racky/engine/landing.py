"""A porta dos destinos: junta cada linha com a que já estava guardada e deixa em `stage/<destino>/` o que há para gravar.

`stage/<destino>/<lote>.<n>.jsonl`, uma linha por arquivo-linha: {"k": chave, "v": versão, "row": {...}, "deleted"?}. Quem só acrescenta tem em
`k` um id que é sempre o mesmo para a mesma linha do mesmo evento, então refazer o lote não manda o aviso de novo, e em `day` o dia do evento.
"""

from __future__ import annotations

import collections
import itertools
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from racky import model, values
from racky.engine.desk import Batch
from racky.engine.hands import Trouble
from racky.engine.intake import Row, gives, keyless
from racky.engine.kit import digest, pieces
from racky.engine.rows import Rows, Table, TooBig, Word, line, row_key, tell
from racky.engine.walk import Walk, record_of

if TYPE_CHECKING:
    from racky.engine.core import Engine


class Landing:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit
        self._rows = Rows(engine.kit)
        self._types: dict[str, dict[str, str]] = {}  # as colunas de cada destino, como foram gravadas por último

    def deliver(self, batch: Batch, walk: Walk) -> set[str]:
        """Devolve os destinos que ficaram com algo a descarregar."""
        lines: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for match in walk.matches:
            for id, some in match.lines.items():
                lines[id] += some
        for id, rows in walk.out.items():
            node = walk.pipeline.node(id)
            self.learn(id, _types(row.data for row in rows))
            lines[id] += self.merge(node, rows, walk.source.id, seen=walk.seen, makers=lambda _: walk.makers(node)) if merges(node) else self._append(node, rows)
        for id, some in lines.items():
            self.stage(id, batch.id, some)
        for match in walk.matches:
            match.close()  # só agora: o que juntou as pessoas já está em `stage/`
        return {id for id, some in lines.items() if some}

    def table(self, node: model.Node) -> Table:
        return Table(node.id, node.key, self._types.get(node.id, {}), bool(self._engine.pipeline.next(node.id)))

    def stage(self, to: str, name: str, lines: Iterable[Mapping[str, Any]]) -> None:
        for number, piece in enumerate(pieces(lines)):
            self._kit.files.put(f"stage/{to}/{name}.{number}.jsonl", piece, type="application/x-ndjson")

    def restage(self, node: model.Node, name: str, refused: dict[str, Any]) -> None:
        """Uma linha que o destino tinha recusado, de novo. Numa tabela vale a linha como está AGORA, não como estava quando foi recusada."""
        now = self._rows.merge(self.table(node), refused["k"], [], again=True) if merges(node) else refused
        self.stage(node.id, name, [now] if now else [])

    def columns(self, to: str) -> dict[str, str]:
        doc = self._kit.state.get(f"columns:{to}", "all")
        return doc.data["types"] if doc else {}

    def learn(self, to: str, types: Mapping[str, str]) -> dict[str, str]:
        """Junta estas colunas às que o destino já tem e devolve todas. Sempre ANTES das linhas: a descarga precisa achar o tipo de tudo que está em
        `stage/`."""
        known = self._types.get(to, {})
        if not known or joined(known, types) != known:
            known = self._types[to] = self._kit.change(f"columns:{to}", "all", lambda old: {"types": joined(old.get("types") or {}, types)})["types"]
        return known

    def merge(self, node: model.Node, rows: list[Row], source: str, *, v: int | None = None,
              seen: Callable[[Row], int] = lambda row: 0, makers: Callable[[Row], Mapping[str, float | None]] = lambda row: {}) -> list[dict[str, Any]]:
        """O que gravar, uma linha por chave. Com `v` (a versão de uma corrida) só se juntam estas linhas, sem ler nem guardar nenhuma.

        A hora do que se diz é a da linha (`_at`): a que saiu de uma fonte guardada continua com a dela, mesmo quando foi outra que acordou o passo. O
        telefone que a loja deu no mês passado não passa por cima do de ontem só porque chegou uma tabela de preços. `makers`: `Walk.makers`."""
        table, gone = self.table(node), list[tuple[str, Word, Row]]()
        groups: dict[str, list[tuple[Word, Row]]] = {}
        for row in rows:
            lost = [column for column in node.key if row.data.get(column) in (None, "")]
            if lost:
                if not (row.data.get("_deleted") and self._of_another(node, row.data, lost)):
                    row.fail(node, keyless(node, lost))
                continue
            # O registro é o da linha que saiu: um preço que refaz os pedidos traz a marca da loja, e o registro de quem o acordou é o do preço
            mine = row.record.startswith(f"{row.data.get('_source') or source}.{row.data.get('_table') or ''}:")
            said, record = _plain(row), (record_of(self._engine.pipeline, row.data) or (row.record if mine else "")).partition(":")[2]
            key = row_key(said[column] for column in node.key)
            word = Word(row.data.get("_source") or source, row.data.get("_table") or "", moment(row.data, max(unit.at for unit in row.units)), said,
                        bool(row.data.get("_deleted")), row.units[0].trace, record if record != key else "", seen(row))
            told = groups.setdefault(key, [])
            if not told or (told[-1][0].who, told[-1][0].time, told[-1][0].values) != (word.who, word.time, said) or word.deleted:   # cem preços refazem o mesmo pedido
                told.append((word, row))
            if word.deleted and not row.late:
                gone.append((key, word, row))
        alike = self._engine.keep.alike(node, node.key, {key for key, _, _ in gone}) if any(makers(row) for _, _, row in gone) else {}
        for key, word, row in gone:
            made, left = makers(row), None if alike is None else alike.get(key, [])
            if left is None and not self._alone(node, word, set(made)) or left and not self._unmade(node, left, groups[key]):
                continue
            groups[key] += [(replace(word, source=who, table="", record="", at=word.at if at is None else at, seen=0), row) for who, at in made.items()]
            for one in left or ():  # um passo que trata uma linha por vez leva as marcas dela: o que ele disse está no nome dela
                who = record_of(self._engine.pipeline, one).partition(":")[2]
                groups[key].append((replace(word, source=one["_source"], table=one["_table"], record=who if who != key else "", at=moment(one, word.at)), row))
        if v is not None:
            return [line(key, {**tell({}, [word for word, _ in told], node.key, table.types), "v": v}) for key, told in groups.items()]

        def one(key: str) -> dict[str, Any] | None:
            told = groups[key]
            tries = itertools.count()  # da segunda em diante a linha pode já estar guardada, e só faltar descarregá-la
            again = any(unit.task.again for _, row in told for unit in row.units)
            try:
                return self._kit.state.steady(lambda: self._rows.merge(table, key, [word for word, _ in told], again=next(tries) > 0 or again))
            except TooBig:
                for _, row in told:
                    row.fail(node, Trouble("stop", "This row is over 290 KB.", mark="size", title=f"{node.title}: a row is too big"))
                return None
        return [made for made in self._kit.each(one, groups) if made]

    def _of_another(self, node: model.Node, gone: Mapping[str, Any], lost: list[str]) -> bool:
        """Uma pessoa apagada, num destino de pedidos: a tabela dela não tem esta chave e a de outra fonte tem. Aqui não há nada dela para apagar."""
        given = self._given(node)
        mine = given.get((gone.get("_source", ""), gone.get("_table", "")))
        return bool(mine) and not {*lost} & {*mine} and any({*lost} <= {*fields} for fields in given.values())

    def _unmade(self, node: model.Node, left: list[dict[str, Any]], told: list[tuple[Word, Row]]) -> bool:
        """O que sobrou desta chave passou de novo pelos passos (`Walk._left`), e nenhum fez a linha? Não vale o que quebrou no caminho, nem o que também
        chega aqui sem passar por passo nenhum: esse continua dizendo o dele."""
        pipeline = self._engine.pipeline
        steps = [pipeline.node(id) for id in pipeline.upstream(node.id) if pipeline.node(id).code]

        def straight(to: model.Node, source: str) -> bool:
            return any(id == source or not pipeline.node(id).code and straight(pipeline.node(id), source) for id in to.after)
        return all(any(one["_source"] in step.after for step in steps) and not straight(node, one["_source"]) for one in left) and all(
            word.deleted and not any(unit.trouble for unit in row.units) for word, row in told)

    def _alone(self, node: model.Node, gone: Word, makers: set[str]) -> bool:
        """A linha que um passo montou é deste registro que foi apagado? Só se nenhuma outra tabela de onde ele pode tê-la tirado tem a mesma chave."""
        homes = [home for home, fields in self._given(node).items() if {*node.key} <= {*fields} and ({*makers} != {gone.source} or home[0] == gone.source)]
        return homes == [(gone.source, gone.table)]

    def _given(self, node: model.Node) -> dict[tuple[str, str], Mapping[str, Any]]:
        """{(fonte, tabela): as colunas dela}, de tudo que chega a este destino."""
        pipeline = self._engine.pipeline
        return {(id, table): what["fields"] for id in pipeline.upstream(node.id) if pipeline.node(id).kind == "source"
                for table, what in gives(pipeline, pipeline.node(id)).items()}

    def _append(self, node: model.Node, rows: list[Row]) -> list[dict[str, Any]]:
        return [{"k": digest(node.id, row.name, size=32), "v": int(max(unit.at for unit in row.units) * 1000) + (row.units[0].line or 0), "row": _plain(row),
                 "day": self._kit.day(row.units[0].at)} for row in rows if not row.data.get("_deleted")]


def moment(row: Mapping[str, Any], otherwise: float) -> float:
    """A hora de uma linha. Um passo que faz linhas novas pode não ter levado a marca."""
    return values.rich(row["_at"], "time").timestamp() if row.get("_at") else otherwise


def merges(node: model.Node) -> bool:
    return node.how != "append"


def _types(rows: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    types: dict[str, str] = {}
    for row in rows:
        types = joined(types, {name: kind for name, value in row.items() if name[0] != "_" and (kind := values.type_of(value))})
    return types


def joined(one: Mapping[str, str], other: Mapping[str, str]) -> dict[str, str]:
    return {**one, **{name: values.join_types(one.get(name), kind) or kind for name, kind in other.items()}}


def _plain(row: Row) -> dict[str, Any]:
    return {name: values.plain(value) for name, value in row.data.items() if name[0] != "_"}
