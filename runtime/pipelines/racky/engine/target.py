"""Um destino visto pelo motor: a tabela que ele recebe, a preparação dela, as linhas no formato dele e o tamanho.

É a parte que `flush` (live) e `nodes` (corridas) fazem igual.

`_v` protege uma tabela, não protege uma pessoa. Num destino que fala com gente (`writes.once`), `sent:<destino>/<k>` é posta ANTES de cada mensagem:
{"at", "by"}, e "done" quando o app aceitou. `k` já diz tudo que faz a mensagem ser outra: a linha e a versão dela em `live`; a linha e a corrida ORIGINAL
em `runs`, então um `replay` não fala de novo. O app recusou: a ficha sai, e tenta-se de novo. Uma ficha sem "done" é de quem morreu com a mensagem na
mão: ninguém sabe se ela saiu, então ela não se repete, e a faixa ao vivo diz isso.
"""

from __future__ import annotations

import contextlib
import secrets
import time
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from racky import model, values
from racky.engine.hands import Trouble
from racky.engine.kit import DAY, KEEP, digest
from racky.engine.worker import fill
from racky.ports import ABSENT, Conflict, PlaceError, newest_first_key

if TYPE_CHECKING:
    from racky.engine.core import Engine

ROWS = 5000       # linhas por gravação
SHAPES = 12       # gravações separadas por conjunto de colunas; daí em diante as linhas raras vão juntas
SENT = 90 * DAY   # por quanto tempo se lembra do que já foi dito a alguém
_REST = DAY       # um destino que não sabe contar não é perguntado de novo tão cedo


class Target:
    def __init__(self, engine: Engine, node: model.Node, deadline: float, job: Mapping[str, Any] | None = None):
        """`job`: numa corrida, o que vai em todo pedido dela."""
        self._engine, self._kit, self.node, self._deadline, self._job = engine, engine.kit, node, deadline, job or {}
        self.connector = engine.pipeline.connectors[node.connector or ""]
        self.columns = engine.landing.columns(node.id)
        self.table = {"name": node.config.get("table") or (self.connector.writes or {}).get("table") or node.id, "key": list(node.key), "how": node.how,
                      "columns": self.columns}
        self._me = secrets.token_hex(8)
        self.ready: dict[str, str] | None = None  # as colunas que `prepare` deixou prontas
        self.known, self.doubts = 0, 0  # mensagens que já tinham saído, e as que ninguém sabe se saíram

    def prepare(self, kept: Mapping[str, Any]) -> None:
        """Cria o que falta, só quando surgiu coluna. `kept`: as anotações da trava deste destino, onde `ready` diz o que já foi preparado."""
        if kept.get("ready") != self.columns and self._engine.hands.has(self.connector, "prepare"):
            self._engine.hands.call(self.node, "prepare", self._deadline, table=self.table, **self._job)
        self.ready = self.columns

    def write(self, lines: list[dict[str, Any]]) -> None:
        """Grava estas linhas ({"k", "v", "row", "deleted"?, "day"?, "alert"?}) ou lança `Trouble`."""
        if not (self.connector.writes or {}).get("once"):
            return self._write(lines)
        lines = self._claim(lines)
        if lines:
            try:
                self._write(lines)
            except (Trouble, PlaceError):
                self._free(lines)
                raise
            done = {"at": self._engine.now(), "by": self._me, "done": True}
            self._kit.each(lambda line: self._kit.state.put(self._sent, line["k"], done, ttl=SENT), lines)

    def _write(self, lines: list[dict[str, Any]]) -> None:
        for some, columns in self._alike(lines):
            node = self.node
            if some and some[0].get("alert"):  # o texto já vem pronto, e as outras frases do nó são sobre linhas que esta não é
                fixed = {name: value for name, value in node.config.items() if not isinstance(value, str) or fill(value, {}) == value}
                node, columns = replace(node, config={**fixed, "text": "{text}"}), {"text": "text"}
            table = {**self.table, "columns": columns, "ids": [line["k"] for line in some]}
            job = {"day": some[0].get("day") if some else None, **self._job}
            self._engine.hands.call(node, "write", self._deadline, table=table, batch=_batch(some, columns), **job)

    # Uma vez só ----------------------------------------------------------------------------------------------------------------------
    @property
    def _sent(self) -> str:
        return f"sent:{self.node.id}"

    def _claim(self, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """As que ainda não foram ditas, agora com a nossa ficha."""
        try:
            found = self._kit.each(self._mine, lines)
        except PlaceError:
            self._free(lines)  # nada saiu ainda: uma ficha deixada para trás calaria esta mensagem para sempre
            raise
        self.known, self.doubts = self.known + found.count("known"), self.doubts + found.count("doubt")
        return [line for line, what in zip(lines, found) if what == "mine"]

    def _mine(self, line: Mapping[str, Any]) -> str:
        state, now = self._kit.state, self._engine.now()
        while True:
            try:
                state.put(self._sent, line["k"], {"at": now, "by": self._me}, expect=ABSENT, ttl=SENT)
                return "mine"
            except Conflict:
                doc = state.get(self._sent, line["k"])
            if doc is None:
                continue
            if doc.data["by"] == self._me:
                return "mine"  # a ficha é nossa: o que se perdeu foi só a resposta da gravação
            if doc.data.get("done"):
                return "known"
            said = line["row"].get("text") if line.get("alert") else fill(str(self.node.config.get("text") or ""), line["row"])
            state.put("feed", newest_first_key(doc.data["at"], digest(self.node.id, line["k"])), {
                "source": self.node.id, "type": "", "text": f"May not have been sent: {said}"[:200], "at": doc.data["at"], "took": 0, "state": "held",
                "rows": 1, "file": "", "trace": ""}, ttl=KEEP)
            state.put(self._sent, line["k"], {**doc.data, "done": True}, ttl=SENT)
            return "doubt"

    def _free(self, lines: list[dict[str, Any]]) -> None:
        def one(line: dict[str, Any]) -> None:
            with contextlib.suppress(PlaceError):  # o erro que importa é o que está subindo
                doc = self._kit.state.get(self._sent, line["k"])
                if doc and doc.data["by"] == self._me and not doc.data.get("done"):
                    self._kit.state.delete(self._sent, line["k"], expect=doc.version)
        self._kit.each(one, lines)

    def _alike(self, lines: list[dict[str, Any]]) -> list[tuple[list[dict[str, Any]], dict[str, str]]]:
        """Numa tabela com chave, vão juntas só as linhas com as mesmas colunas. O conector trata como vazia a coluna que falta, e apagaria o
        telefone que já estava no banco da pessoa quando chega uma linha de um app que não tem telefone."""
        if self.node.how != "merge":  # e as de um dia só: um arquivo com {date} no nome é o do dia do evento
            days: dict[tuple[str, bool], list[dict[str, Any]]] = {}
            for line in lines:
                days.setdefault((line.get("day", ""), "alert" in line), []).append(line)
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
