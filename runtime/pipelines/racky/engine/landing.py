"""A porta dos destinos: junta cada linha com a que já estava guardada e deixa em `stage/<destino>/` o que há para gravar.

`stage/<destino>/<lote>.<n>.jsonl`, uma linha por arquivo-linha: {"k": chave, "v": versão, "row": {...}, "deleted"?}. Quem só acrescenta tem em
`k` um id que é sempre o mesmo para a mesma linha do mesmo evento, então refazer o lote não manda o aviso de novo, e em `day` o dia do evento.
"""

from __future__ import annotations

import collections
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from racky import model, values
from racky.engine.desk import Batch
from racky.engine.hands import Trouble
from racky.engine.intake import Row, keyless
from racky.engine.kit import digest, pieces
from racky.engine.rows import Rows, Table, TooBig, Word, line, row_key, tell
from racky.engine.walk import Walk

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
            lines[id] += self.merge(node, rows, walk.source.id, seen=walk.seen) if merges(node) else self._append(node, rows)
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
              seen: Callable[[Row], int] = lambda row: 0) -> list[dict[str, Any]]:
        """O que gravar, uma linha por chave. Com `v` (a versão de uma corrida) só se juntam estas linhas, sem ler nem guardar nenhuma.

        A hora do que se diz é a da linha (`_at`): a que saiu de uma fonte guardada continua com a dela, mesmo quando foi outra que acordou o passo. O
        telefone que a loja deu no mês passado não passa por cima do de ontem só porque chegou uma tabela de preços."""
        table = self.table(node)
        groups: dict[str, list[tuple[Word, Row]]] = {}
        for row in rows:
            lost = [column for column in node.key if row.data.get(column) in (None, "")]
            if lost:
                row.fail(node, keyless(node, lost))
                continue
            said, record = _plain(row), row.record.partition(":")[2]
            key = row_key(said[column] for column in node.key)
            word = Word(row.data.get("_source") or source, row.data.get("_table") or "", moment(row.data, max(unit.at for unit in row.units)), said,
                        bool(row.data.get("_deleted")), row.units[0].trace, record if record != key else "", seen(row))
            groups.setdefault(key, []).append((word, row))
        if v is not None:
            return [line(key, {**tell({}, [word for word, _ in told], node.key), "v": v}) for key, told in groups.items()]

        def one(key: str) -> dict[str, Any] | None:
            told = groups[key]
            try:
                return self._rows.merge(table, key, [word for word, _ in told], again=any(unit.task.again for _, row in told for unit in row.units))
            except TooBig:
                for _, row in told:
                    row.fail(node, Trouble("stop", "This row is over 256 KB.", mark="size", title=f"{node.title}: a row is too big"))
                return None
        return [made for made in self._kit.each(one, groups) if made]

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
