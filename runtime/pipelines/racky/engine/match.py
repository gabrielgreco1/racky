"""Mesma pessoa, uma linha: dá o mesmo id para quem tem o mesmo e-mail ou o mesmo telefone.

`match:<nó>` tem duas fichas que nunca mudam de ideia depois de gravadas:
- `email:ana@example.com` = {"id", "since"}: de quem é este valor. A primeira gravação vale para sempre.
- `c_...`                 = {"same_as", "since", "folded"}: este id virou outro, sempre um mais ANTIGO.
Como um id só aponta para um mais antigo, e só uma vez, não existe volta, e quem chega ao mesmo tempo acaba sempre no mesmo id.

E uma que só ajuda quando nenhum valor é conhecido, sem nunca juntar duas pessoas:
- `@shopify.customers:706405` = {"id", "since"}: de quem era este registro do app. É por ela que um cliente que trocou de e-mail continua o
  mesmo, e que "cliente 706405 apagado", que vem sem e-mail nenhum, acha a linha certa. Se ninguém o conhecia quando foi apagado, ela é
  {"gone": hora}: um aviso de antes disso que chegar atrasado não cria a pessoa.

A ordem quando dois ids são a mesma pessoa: primeiro a ficha do apelido, depois as linhas se juntam, e `folded` só quando a junção já está em
`stage/`. Quem passar por um apelido sem `folded` termina a junção, então morrer no meio não deixa duas linhas para trás.
"""

from __future__ import annotations

import secrets
import string
from collections.abc import Mapping
from typing import Any

from racky import model
from racky.engine.kit import KEEP, Kit
from racky.engine.rows import Rows, Table
from racky.ports import ABSENT, Conflict, Doc, safe_key


def people(pipeline: model.Pipeline, node: model.Node) -> list[model.Node]:
    """Os destinos com uma linha por pessoa: a chave deles é o id que este nó dá. São as linhas deles que se juntam quando duas pessoas são uma."""
    assert node.match
    return [one for one in pipeline.of("destination") if one.key == (node.match["into"],) and node.id in pipeline.upstream(one.id)]


class Match:
    """Uma junção em andamento num lote. `lines` são as linhas a descarregar; `close` marca as junções como prontas."""

    def __init__(self, kit: Kit, node: str, by: list[str], tables: list[Table]):
        self._kit, self._by, self._tables = kit, by, tables
        self._part = f"match:{node}"
        self._rows = Rows(kit)
        self._open: dict[str, dict[str, Any]] = {}  # apelidos cuja junção ainda não terminou
        self.lines: dict[str, list[dict[str, Any]]] = {table.id: [] for table in tables}

    def person(self, row: Mapping[str, Any], record: str = "", at: float = 0.0) -> str | None:
        """O id desta linha. None: não há como saber de quem ela é. Vazio: é de alguém apagado que nunca esteve aqui, não há o que fazer.
        `at`: a hora do que a linha diz."""
        marks = [f"{column}:{safe_key(str(row[column]))}" for column in self._by if row.get(column) not in (None, "")]
        own = safe_key(f"@{record}") if record else ""
        while True:
            known: dict[str, float] = {}
            free = []
            for mark in marks:
                doc = self._kit.state.get(self._part, mark)
                if doc:
                    known.update([self._oldest(doc.data["id"], doc.data["since"])])
                else:
                    free.append(mark)
            before = self._kit.state.get(self._part, own) if own else None
            if before and at <= before.data.get("gone", float("-inf")):
                return ""
            if not known and before and "id" in before.data:
                known.update([self._oldest(before.data["id"], before.data["since"])])
            if not known and row.get("_deleted"):
                if own and not self._own(own, before, {"gone": at}):
                    continue
                return ""
            if not known:
                if not marks:
                    return None
                known["c_" + "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(16))] = self._kit.now()
            id = min(known, key=lambda one: (known[one], one))
            if (all(self._become(other, id, known[id]) for other in known if other != id) and all(self._take(mark, id, known[id]) for mark in free)
                    and (not own or before and before.data.get("id") == id or self._own(own, before, {"id": id, "since": known[id]}))):
                return id

    def close(self) -> None:
        """Chame depois que `lines` já está em `stage/`."""
        for id, doc in self._open.items():
            self._kit.state.put(self._part, id, {**doc, "folded": True})
        self._open.clear()

    def _oldest(self, id: str, since: float) -> tuple[str, float]:
        """Segue os apelidos até o id que vale. Junção que ficou no meio é terminada aqui."""
        while True:
            doc = self._kit.state.get(self._part, id)
            if doc is None:
                return id, since
            if not doc.data["folded"]:
                self._join(id, doc.data)
            id, since = doc.data["same_as"], doc.data["since"]

    def _become(self, id: str, other: str, since: float) -> bool:
        doc = {"same_as": other, "since": since, "folded": False}
        try:
            self._kit.state.put(self._part, id, doc, expect=ABSENT)
        except Conflict:
            return False  # alguém juntou esta pessoa antes: lê de novo
        self._join(id, doc)
        return True

    def _take(self, mark: str, id: str, since: float) -> bool:
        try:
            self._kit.state.put(self._part, mark, {"id": id, "since": since}, expect=ABSENT)
        except Conflict:
            return False
        return True

    def _own(self, mark: str, before: Doc | None, data: dict[str, Any]) -> bool:
        try:
            self._kit.state.put(self._part, mark, data, expect=before.version if before else ABSENT, ttl=KEEP if "gone" in data else None)
        except Conflict:
            return False  # este registro andou em outro processo: lê de novo
        return True

    def _join(self, id: str, doc: dict[str, Any]) -> None:
        if id not in self._open:
            for table in self._tables:
                self.lines[table.id] += self._rows.join(table, id, doc["same_as"])
            self._open[id] = doc
