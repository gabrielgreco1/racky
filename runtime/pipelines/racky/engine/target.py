"""Um destino visto pelo motor: a tabela que ele recebe, a preparação dela, as linhas no formato dele e o tamanho.

É a parte que `flush` (live) e `nodes` (corridas) fazem igual.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from racky import model, values
from racky.engine.hands import Trouble
from racky.engine.kit import DAY

if TYPE_CHECKING:
    from racky.engine.core import Engine

ROWS = 5000       # linhas por gravação
SHAPES = 12       # gravações separadas por conjunto de colunas; daí em diante as linhas raras vão juntas
_REST = 7 * DAY   # um destino que não sabe contar não é perguntado de novo tão cedo


class Target:
    def __init__(self, engine: Engine, node: model.Node, deadline: float, job: Mapping[str, Any] | None = None):
        """`job`: numa corrida, o que vai em todo pedido dela."""
        self._engine, self.node, self._deadline, self._job = engine, node, deadline, job or {}
        self.connector = engine.pipeline.connectors[node.connector or ""]
        self.columns = engine.landing.columns(node.id)
        self.table = {"name": node.config.get("table") or (self.connector.writes or {}).get("table") or node.id, "key": list(node.key), "how": node.how,
                      "columns": self.columns}

    def prepare(self, kept: Mapping[str, Any]) -> None:
        """Cria o que falta, só quando surgiu coluna. `kept`: as anotações da trava deste destino, onde `ready` diz o que já foi preparado."""
        if kept.get("ready") != self.columns and self._engine.hands.has(self.connector, "prepare"):
            self._engine.hands.call(self.node, "prepare", self._deadline, table=self.table, **self._job)

    def write(self, lines: list[dict[str, Any]]) -> None:
        """Grava estas linhas ({"k", "v", "row", "deleted"?, "day"?}) ou lança `Trouble`."""
        for some, columns in self._alike(lines):
            table = {**self.table, "columns": columns, "ids": [line["k"] for line in some]}
            job = {"day": some[0].get("day") if some else None, **self._job}
            self._engine.hands.call(self.node, "write", self._deadline, table=table, batch=_batch(some, columns), **job)

    def _alike(self, lines: list[dict[str, Any]]) -> list[tuple[list[dict[str, Any]], dict[str, str]]]:
        """Numa tabela com chave, vão juntas só as linhas com as mesmas colunas. O conector trata como vazia a coluna que falta, e apagaria o
        telefone que já estava no banco da pessoa quando chega uma linha de um app que não tem telefone."""
        if self.node.how != "merge":  # e as de um dia só: um arquivo com {date} no nome é o do dia do evento
            days: dict[str, list[dict[str, Any]]] = {}
            for line in lines:
                days.setdefault(line.get("day", ""), []).append(line)
            return [(some, self.columns) for some in days.values()] or [(lines, self.columns)]
        groups: dict[frozenset[str] | None, list[dict[str, Any]]] = {}
        for line in lines:
            groups.setdefault(None if line.get("deleted") else frozenset(self.columns.keys() & line["row"]), []).append(line)
        gone = groups.pop(None, [])
        most = sorted(groups.values(), key=len, reverse=True)
        rare = [line for some in most[SHAPES:] for line in some]
        return [(some, {name: kind for name, kind in self.columns.items() if any(name in line["row"] for line in some)})
                for some in (*most[:SHAPES], rare) if some] + ([(gone, self.columns)] if gone else [])

    def size(self, kept: Mapping[str, Any]) -> dict[str, Any]:
        """Quantas linhas a tabela tem, quando o destino sabe dizer, e quando perguntar de novo: menos vezes quanto mais ele demora a responder.
        `stale`: gravou-se depois da última contagem, e o número de agora ainda é o de antes."""
        hands, now, size = self._engine.hands, self._engine.now(), kept.get("size")
        if not hands.has(self.connector, "count"):
            return {"size": None}
        if now < (kept.get("ask") or 0):
            return {"size": size, "ask": kept["ask"], "stale": True}
        started = time.monotonic()
        try:
            size = int(hands.call(self.node, "count", self._deadline, table=self.table, **self._job))
        except Trouble as trouble:
            hands.log(self.node.id, f"Could not count the rows: {trouble.text}", "warn")
            return {"size": size, "ask": now + (_REST if trouble.kind == "stop" else 600), "stale": True}
        return {"size": size, "ask": round(now + 20 * (time.monotonic() - started), 3), "stale": None}


def _batch(lines: Iterable[Mapping[str, Any]], types: Mapping[str, str]) -> dict[str, Any]:
    """As linhas como o conector recebe: `_v` em todas, e só a chave (com `_deleted`) no que é para apagar. Uma coluna que até hoje só veio vazia
    ainda não tem tipo, e o destino nem fica sabendo dela."""
    rows = []
    for line in lines:
        row = {name: value if types[name] != "text" or value is None or isinstance(value, str) else values.dumps(value)
               for name, value in line["row"].items() if name in types}
        rows.append({**row, "_v": line["v"], **({"_deleted": True} if line.get("deleted") else {})})
    return {"types": types, "rows": rows}
