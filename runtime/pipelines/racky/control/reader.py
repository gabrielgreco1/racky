"""O que um painel pede na hora, direto do lugar: linhas, de onde cada uma veio, log, o último aviso como chegou e o que está segurado.

Lê o que o motor escreveu (`03-motor.md`, "Mapa do estado") e não muda nada. Uma página por vez, e um arquivo aberto por vez: o cursor diz em que
arquivo e em que linha parou, e a próxima página não relê os de antes.
"""

from __future__ import annotations

import datetime as dt
import io
import json
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from racky import values
from racky.control import words
from racky.control.parts import Doc, Parts, Rows
from racky.control.server import Problem
from racky.engine import trace
from racky.engine.kit import day
from racky.ports import Place, PlaceError, safe_key

DAYS = 30              # por quanto tempo o motor guarda o log
FILES = 200            # arquivos de log abertos por página: um nó quieto num pipeline cheio não prende a tela. O resto vem na próxima
WHERE = "~"            # não existe em chave do `State`: "213~0~17" é a linha 17 do arquivo 0 da corrida 213, e não uma chave com esta cara
_SECRET = ("authorization", "cookie", "password", "secret", "token", "signature", "api_key", "apikey", "api-key", "hmac")
_LAST = 9_999_999_999_999


class Reader:
    def __init__(self, parts: Parts, name: str):
        self.parts, self.name = parts, name

    def rows(self, node: str, *, run: int | None = None, after: str = "", limit: int = 50) -> Rows:
        return self._ask(lambda place: self._ran(place, node, run, after, limit) if run is not None else self._kept(place, node, after, limit))

    def source(self, node: str, key: str) -> list[Doc]:
        return self._ask(lambda place: self._came(place, node, key))

    def logs(self, node: str = "", *, run: int | None = None, after: str = "", limit: int = 200) -> Rows:
        return self._ask(lambda place: self._said(place, node, run, after, limit))

    def alerts(self, id: str, *, after: str = "", limit: int = 100) -> Rows:
        return self._ask(lambda place: self._told(place, id, after, limit))

    def sample(self, source: str) -> Doc | None:
        return self._ask(lambda place: self._last(place, source))

    def held(self, incident: str, *, after: str = "", limit: int = 50) -> Rows:
        return self._ask(lambda place: self._waiting(place, incident, after, limit))

    def _ask(self, do: Callable[[Place], Any]) -> Any:
        place = self.parts.watch.place(self.name)
        try:
            return do(place)
        except PlaceError:       # o texto dela é de máquina, e pode ter um endereço
            raise Problem(f"{words.PLACES.get(place.name, place.name)} did not answer. Try again.", 503) from None

    # Linhas -------------------------------------------------------------------------------------------------------------------------------
    def _ran(self, place: Place, node: str, run: int, after: str, limit: int) -> Rows:
        """`after` = "<arquivo>.<linha>": onde a próxima começa."""
        mine = _run(place, run).get("nodes", {}).get(node, {})
        files, (file, line) = mine.get("files") or [], _spot(after)
        types: dict[str, str] = {}
        rows: list[Doc] = []
        while file < len(files):
            lines = _lines(place.files.get(files[file]))
            here = next(lines, (0, {}))[1].get("types") or {}
            types = {**types, **{name: values.join_types(types.get(name), kind) or kind for name, kind in here.items()}}
            for number, row in lines:
                if number < line or row.get("_deleted"):
                    continue
                if len(rows) == limit:
                    return Rows(tuple(rows), f"{file}.{number}", mine.get("rows"), types)
                rows.append({**_columns(row), "_key": WHERE.join(map(str, (run, file, number)))})
            file, line = file + 1, 0
        return Rows(tuple(rows), "", mine.get("rows"), types)

    def _kept(self, place: Place, node: str, after: str, limit: int) -> Rows:
        """As linhas que o destino tem agora. Quem foi apagado ou virou outra pessoa deixa a ficha, e não é uma linha."""
        rows: list[Doc] = []
        more = ""
        while not more:
            docs = place.state.list(f"row:{node}", after=after, limit=limit + 1)
            for doc in docs:
                if doc.data.get("deleted") or doc.data.get("same_as"):
                    after = doc.key
                elif len(rows) == limit:
                    more = after
                    break
                else:
                    rows.append({**doc.data["row"], "_key": doc.key})
                    after = doc.key
            if len(docs) <= limit:
                break
        count, columns = place.state.get("count", f"dest:{node}"), place.state.get(f"columns:{node}", "all")
        return Rows(tuple(rows), more, count.data.get("rows") if count else None, columns.data["types"] if columns else {})

    def _came(self, place: Place, node: str, key: str) -> list[Doc]:
        found: dict[str, list[str]] = {}       # rastro → as colunas que vieram dele
        if WHERE in key:
            row = self._row(place, node, key)
            traces = row.get("_trace") or ()
            found = {one: list(_columns(row)) if len(traces) == 1 else [] for one in traces}
        elif doc := place.state.get(f"row:{node}", key):
            source_of = {column: said[0] for column, said in (doc.data.get("from") or {}).items()}
            for source, one in (doc.data.get("trace") or {}).items():
                found[one] = [column for column, of in source_of.items() if of == source]
                last = place.state.get("trace", one)
                if last and last.data["source"] != source:     # um passo refez a linha deste app com o que outro trouxe: ela veio dos dois
                    found |= dict.fromkeys([one, *self._first(place, source, key, doc.data)], [])
        notes = [(one, note.data) for one in found if one and (note := place.state.get("trace", one))]
        return [{**{name: note[name] for name in ("source", "method", "address", "status", "seconds", "at", "by")}, "columns": found[one]}
                for one, note in sorted(notes, key=lambda pair: -pair[1]["at"])]

    def _first(self, place: Place, source: str, key: str, row: Mapping[str, Any]) -> Iterator[str]:
        """Os pedidos que trouxeram o que este app diz agora dos registros desta linha."""
        for who in {who for said in (row.get("said") or {}).values() for who in said if who.partition(".")[0] == source}:
            table, _, record = who.partition(".")[2].partition(":")
            if known := place.state.get(f"known:{source}", safe_key(f"{table}:{record or key}")):
                yield trace.key(known.data["by"])

    def _row(self, place: Place, node: str, key: str) -> Doc:
        run, file, line = (int(part) if part.isdecimal() else -1 for part in (key.split(WHERE) + ["", ""])[:3])
        files = _run(place, run).get("nodes", {}).get(node, {}).get("files") or []
        if not 0 <= file < len(files):
            return {}
        return next((row for number, row in _lines(place.files.get(files[file])) if number == line), {})

    # Log ----------------------------------------------------------------------------------------------------------------------------------
    def _said(self, place: Place, node: str, run: int | None, after: str, limit: int) -> Rows:
        """`after` = "<dia>/<arquivo>~<quantas linhas dele já saíram>"."""
        first, last = self.parts.now() - DAYS * 86400, self.parts.now()
        if run is not None:
            doc = _run(place, run)
            if not doc:
                return Rows(())
            first, last = doc.get("started") or doc["at"], doc.get("ended") or last
        spot, _, skip = after.partition(WHERE)
        rows: list[Doc] = []
        opened = 0
        for prefix in _days(first, last):
            if spot and prefix > f"logs/{spot[:10]}/":
                continue
            for file in _files(place, prefix, f"logs/{spot}" if spot else ""):
                name = file.removeprefix("logs/")
                if opened == FILES:
                    return Rows(tuple(rows), f"{name}{WHERE}0")
                opened += 1
                lines = [line for _, line in _lines(place.files.get(file))
                         if (run is None or line.get("run") == run) and (not node or line.get("node") == node)]
                for number, line in enumerate(reversed(lines)):
                    if name == spot and number < int(skip or 0):
                        continue
                    if len(rows) == limit:
                        return Rows(tuple(rows), f"{name}{WHERE}{number}")
                    rows.append({"at": line["at"], "level": line.get("level", "info"), "text": line["text"], "node": line.get("node", ""),
                                 "run": line.get("run")})
        return Rows(tuple(rows))

    def _told(self, place: Place, id: str, after: str, limit: int) -> Rows:
        rows: list[Doc] = []
        while docs := place.state.list("notice", after=after, limit=limit):
            for doc in docs:
                if len(rows) == limit:
                    return Rows(tuple(rows), after)
                after = doc.key
                if doc.data["alert"] == id:
                    rows.append({"at": doc.data["at"], "text": doc.data["text"]})
        return Rows(tuple(rows))

    # O que chegou -------------------------------------------------------------------------------------------------------------------------
    def _last(self, place: Place, source: str) -> Doc | None:
        after = ""
        while docs := place.state.list("feed", after=after, limit=100):
            for doc in docs:
                if doc.data["source"] == source and (data := place.files.get(doc.data["file"])) is not None:
                    return _sample(place, doc.data, data)
            after = docs[-1].key
        return None

    def _waiting(self, place: Place, incident: str, after: str, limit: int) -> Rows:
        docs = place.state.list(f"held:{incident}", after=after, limit=limit + 1)
        about = place.state.get("incident", incident)
        rows = tuple({"key": doc.key, "at": doc.data["at"], "text": doc.data.get("why") or "", **self._which(place, doc.data)} for doc in docs[:limit])
        return Rows(rows, docs[limit - 1].key if len(docs) > limit else "", about.data.get("waiting") if about else None)

    def _which(self, place: Place, held: Mapping[str, Any]) -> Doc:
        """De qual fonte e o quê: a frase que a faixa ao vivo deu ao evento, ou a chave da linha que o destino recusou."""
        if "to" in held:
            live, row = self.parts.changes.live(self.name), held["line"]["row"]
            key = next((node.key for node in live.nodes if node.id == held["to"]), ()) if live else ()
            return {"source": held["to"], "title": ", ".join(str(row.get(column)) for column in key) or "1 row"}
        message = held.get("message") or held
        said = place.state.get("feed", held["feed"]) if held.get("feed") else None
        title = held.get("title") or said and said.data["text"] or message.get("type")
        return {"source": message.get("source") or message.get("node") or "", "title": str(title or "")}


def _run(place: Place, number: int) -> Mapping[str, Any]:
    doc = place.state.get("run", f"{_LAST - number:013d}-{number}") if number > 0 else None
    return doc.data if doc else {}


def _lines(data: bytes | None) -> Iterator[tuple[int, Any]]:
    """Uma linha por vez, com o número dela. O arquivo já está na memória: aqui ele não vira uma lista inteira ao lado."""
    for number, line in enumerate(io.BytesIO(data or b"")):
        if line.strip():
            yield number, json.loads(line)


def _columns(row: Mapping[str, Any]) -> Doc:
    return {name: value for name, value in row.items() if name[0] != "_"}


def _spot(after: str) -> tuple[int, int]:
    file, _, line = after.partition(".")
    return (int(file), int(line)) if file.isdecimal() and line.isdecimal() else (0, 0)


def _days(first: float, last: float) -> Iterator[str]:
    """As pastas de log de `last` até `first`. O arquivo é gravado depois da linha: a do dia seguinte também pode ter."""
    then, end = dt.date.fromisoformat(day(last + 86400)), dt.date.fromisoformat(day(first))
    while then >= end:
        yield f"logs/{then}/"
        then -= dt.timedelta(days=1)


def _files(place: Place, prefix: str, start: str) -> Iterator[str]:
    """Os arquivos de um dia, o mais novo primeiro (é a ordem do nome), a partir de `start`."""
    after = ""
    if start.startswith(prefix):
        yield start
        after = start
    while found := place.files.list(prefix, after=after, limit=FILES):
        yield from (file.key for file in found)
        after = found[-1].key


def _sample(place: Place, feed: Mapping[str, Any], data: bytes) -> Doc:
    """Um aviso é o arquivo inteiro. De uma página que buscamos, a primeira linha: é o que mostra a cara do dado."""
    if feed["file"].endswith(".json"):
        event = json.loads(data)
        return {"method": event["method"], "address": event["address"], "headers": _open(event.get("headers") or {}), "body": _open(event.get("body")),
                "at": event["got"], "type": event.get("type") or "", "table": ""}
    note = place.state.get("trace", feed["trace"])
    lines = _lines(data)
    next(lines, None)
    table, row, *_ = next(lines, (0, ["", {}]))[1]
    return {"method": note.data["method"] if note else "", "address": note.data["address"] if note else "", "headers": {}, "body": _open(row),
            "at": feed["at"], "type": "",
            "table": table}


def _open(data: Any) -> Any:
    """Sem credencial: há app que manda a senha do aviso dentro do próprio corpo."""
    if isinstance(data, Mapping):
        return {name: "(hidden)" if isinstance(value, str) and value and any(word in str(name).lower() for word in _SECRET) else _open(value) for name,
                value in data.items()}
    return [_open(one) for one in data] if isinstance(data, list) else data
