"""A tela Data (DataDoc), só da página: as tabelas que os pipelines enchem, por destino, e as linhas da escolhida."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from racky.control import words
from racky.control.look import Look
from racky.control.parts import Doc, Parts
from racky.control.server import Problem
from racky.control.views import facts, panel
from racky.model import Node


def document(parts: Parts, looks: Sequence[Look], query: Mapping[str, str]) -> Doc:
    """`query`: id ("<pipeline>/<nó>") e after. Só entra tabela que já recebeu alguma linha; a que mudou por último vem primeiro."""
    found = {f"{look.name}/{node.id}": (look, node, into) for look, node, into in sorted(_tables(looks), key=lambda one: -one[2]["at"])}
    if not found:
        return {"title": "Data", "text": "", "off": None, "items": [], "selected": None, "table": None,
                "empty": {"title": "No tables yet", "text": "The first one appears when a pipeline saves something.",
                          "action": facts.act("ui.new", "New pipeline", "primary", icon="plus")}}
    selected = query.get("id", "") if query.get("id") in found else next(iter(found))
    table, off = None, None
    try:
        table = _rows(parts, *found[selected], query.get("after", ""))
    except Problem as no:            # um lugar que não responde não esconde as tabelas dos outros
        off = no.text
    items = [{"id": id, "mark": facts.mark(look, node), "title": panel.table_of(node), "text": f"{look.name}, {words.many(into['rows'], 'row')}"}
             for id, (look, node, into) in found.items()]
    return {"title": "Data", "text": "Every table your pipelines fill.", "off": off, "items": items, "selected": selected, "table": table, "empty": None}


def _tables(looks: Sequence[Look]) -> Iterator[tuple[Look, Node, Mapping[str, Any]]]:
    for look in looks:
        for node in look.nodes if look.seen else ():
            into = look.seen.into.get(node.id)
            if into and into.get("at") and panel.is_table(look, node):
                yield look, node, {**into, "rows": into.get("rows", into.get("written", 0))}


def _rows(parts: Parts, look: Look, node: Node, into: Mapping[str, Any], after: str) -> Doc:
    """O total é o da tabela; as linhas são as da última corrida, ou as de agora quando o pipeline é ao vivo."""
    run = panel.last_run(look, node) if look.pipeline.mode == "runs" else None
    found = parts.watch.reader(look.name).rows(node.id, run=run["id"] if run else None, after=after, limit=panel.ROWS)
    columns, rows = panel.table(found.rows, found.types, look.pipeline.zone)
    return {"caption": panel.count(panel.table_of(node), len(rows), into["rows"]), "columns": columns, "rows": rows, "more": found.more or None}
