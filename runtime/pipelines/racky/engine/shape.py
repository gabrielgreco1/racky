"""O app mudou o que manda? Conta a presença de cada campo de `gives` e avisa quando um que sempre vinha some.

Um campo que vinha em 98% das vezes e faltou em 5 seguidas vira o incidente "Shopify stopped sending total_price", com os campos novos que
têm um valor parecido: quase sempre o app só trocou o nome. Um campo que veio 5 vezes seguidas de um jeito que não dá para ler também vira
um. Os eventos continuam passando (a coluna fica como estava), mas os que vieram sem o campo ficam anotados em `held:` para passar de novo
depois do conserto.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from racky import clean, values
from racky.engine.kit import Kit, digest
from racky.ports import safe_key

ENOUGH, USUAL, GONE = 20, 0.98, 5  # vezes vistas, presença, faltas seguidas
_KINDS = (("time", re.compile(r"\d{4}-\d\d-\d\d")), ("number", re.compile(r"[-+]?[\d.,]*\d")), ("email", re.compile(r"\S+@\S+")), ("url", re.compile(r"https?://")))


def note(tally: dict[str, Any], source: str, app: str, table: str, file: str, fields: Mapping[str, Any],
         rows: Iterable[tuple[Mapping[str, Any], Mapping[str, str]]], *, hold: bool) -> None:
    """Soma no lote a presença de cada campo de `gives`, na ordem em que chegaram. Cada linha limpa vem com as colunas que não deu para ler.
    `hold`: o que vier sem o campo fica anotado para passar de novo. Numa corrida não precisa: refaz-se a corrida."""
    entry = tally["shape"].setdefault(f"{source}/{table}", {"app": app, "hold": hold, "files": [], "fields": {}})
    entry["files"].append(file)
    here = len(entry["files"]) - 1
    for row, odd in rows:
        for column, how in fields.items():
            if how.get("needed"):
                continue  # sem ele o evento já fica segurado, com o motivo
            seen = entry["fields"].setdefault(column, {"name": how.get("from") or column, "of": 0, "has": 0, "run": 0, "odd": 0, "why": "",
                                                       "missed": [], "good": None})
            seen["of"] += 1
            if row.get(column) is None:
                seen["run"] += 1
                seen["odd"], seen["why"] = (seen["odd"] + 1, odd[column]) if column in odd else (0, "")
                if here not in seen["missed"]:
                    seen["missed"].append(here)
            else:
                seen["has"], seen["run"], seen["odd"], seen["missed"], seen["good"] = seen["has"] + 1, 0, 0, [], here


class Shapes:
    """A parte de uma volta de `books`: lê `shape:<fonte>`, descobre o que sumiu e o que voltou, e só no fim grava."""

    def __init__(self, kit: Kit, turn: int, tallies: list[dict[str, Any]]):
        self._kit, self._turn = kit, turn
        self._found: list[dict[str, Any]] = []
        self._docs: dict[str, dict[str, Any]] = {}
        for tally in tallies:
            for key, entry in tally.get("shape", {}).items():
                source, _, table = key.partition("/")
                if key not in self._docs:
                    doc = kit.state.get(f"shape:{source}", table)
                    self._docs[key] = dict(doc.data) if doc else {"fields": {}}
                if self._docs[key].get("turn", 0) < turn:
                    self._read(source, table, self._docs[key]["fields"], entry, tally["day"])

    def found(self) -> list[dict[str, Any]]:
        return self._found

    def save(self) -> None:
        for key, doc in self._docs.items():
            if doc.get("turn", 0) < self._turn:
                source, _, table = key.partition("/")
                self._kit.state.put(f"shape:{source}", table, {**doc, "turn": self._turn})

    def _read(self, source: str, table: str, fields: dict[str, Any], entry: Mapping[str, Any], day: str) -> None:
        for column, new in entry["fields"].items():
            known = fields.setdefault(column, {"of": 0, "has": 0, "run": 0, "odd": 0, "files": [], "good": None})
            missed = [entry["files"][at] for at in new["missed"]]
            known["odd"] = new["odd"] + (known["odd"] if new["odd"] == new["of"] else 0)
            if new["has"]:
                known["of"] += known["run"] + new["of"] - new["run"]
                known["has"] += new["has"]
                known["run"], known["files"], known["good"] = new["run"], missed, entry["files"][new["good"]]
                if known["of"] > 2000:  # o que o app manda HOJE pesa mais que o do ano passado
                    known["of"], known["has"] = known["of"] / 2, known["has"] / 2
                if known.get("incident"):
                    self._found.append({"day": day, "incidents": {known.pop("incident"): {"solved": True}}})
            else:
                known["run"] += new["run"]
                known["files"] = [*known["files"], *missed][-GONE:]
            if known.get("incident"):
                self._hold(source, known["incident"], missed, day, {}, entry["hold"])
            elif known["odd"] >= GONE or known["run"] >= GONE and known["of"] >= ENOUGH and known["has"] >= USUAL * known["of"]:
                known["incident"] = digest(source, "shape", table, column, size=12)
                about = self._about(source, entry["app"], table, column, new, known)
                self._hold(source, known["incident"], known["files"], day, about, entry["hold"])

    def _hold(self, source: str, incident: str, files: list[str], day: str, about: dict[str, Any], hold: bool) -> None:
        if not files:
            return
        now, waiting = self._kit.now(), len(files) if hold else 0
        for file in files[:waiting]:
            self._kit.state.put(f"held:{incident}", safe_key(file), {"source": source, "file": file, "only": None, "rows": 1, "at": now, "counted": True,
                                                                      "feed": "", "why": "The field was missing.", "id": f"{file}!{self._turn}"})
        what = {"waiting": waiting, "count": len(files), "about": about, "first": now, "last": now, "examples": [{"file": f, "at": now} for f in files]}
        self._found.append({"day": day, "count": {"held": waiting}, "incidents": {incident: what}})

    def _about(self, source: str, app: str, table: str, column: str, new: Mapping[str, Any], known: Mapping[str, Any]) -> dict[str, Any]:
        name = new["name"].split("|")[0].strip()
        if known["odd"] >= GONE:
            return {"node": source, "kind": "shape", "title": f"{name} from {app} cannot be read", "text": new["why"], "column": column, "field": name}
        bad = dict(_paths(self._raw(known["files"][-1], table, new["name"], False)))
        good = dict(_paths(self._raw(known["good"], table, new["name"], True)))
        before = next((value for place, value in good.items() if place == name or place.endswith("." + name)), None)
        return {"node": source, "kind": "shape", "title": f"{app} stopped sending {name}", "text": f'The column "{column}" of {table} is not being updated.',
                "column": column, "field": name, "before": before, "similar": similar(name, before, {k: v for k, v in bad.items() if k not in good})}

    def _raw(self, file: str, table: str, path: str, has: bool) -> Any:
        """O que o app mandou: o corpo de um evento ou, numa página, a última linha que tem (ou que não tem) este campo."""
        data = self._kit.files.get(file)
        if data is None:
            return {}
        if file.endswith(".json"):
            return json.loads(data).get("body")
        rows = [row for name, row, *_ in values.from_lines(data)[1:] if name == table]
        return next((row for row in reversed(rows) if (clean.pick(row, path) is not None) == has), {})


def similar(name: str, before: Any, new: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Campos novos que podem ser o que sumiu, o nome mais parecido primeiro: mesmo jeito de valor e, se for só texto, nome parecido ou o mesmo
    texto de antes."""
    last = name.rpartition(".")[2]
    found = []
    for path, value in new.items():
        close = difflib.SequenceMatcher(None, last, path.rpartition(".")[2]).ratio()
        kind = _kind(value)
        if value is not None and kind == _kind(before) and (close >= 0.5 or (value == before if kind == "text" else close >= 0.3)):
            found.append((close, path, value))
    return [{"field": path, "value": value} for _, path, value in sorted(found, key=lambda one: -one[0])[:3]]


def _kind(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return "flag"
    if isinstance(value, (int, float)):
        return "number"
    return next((kind for kind, looks in _KINDS if looks.match(str(value))), "text")


def _paths(value: Any, path: str = "", left: int = 6) -> Iterator[tuple[str, Any]]:
    """Cada valor com o caminho até ele, do jeito que `from` escreve: `customer.email`, `items[0].price`."""
    if isinstance(value, Mapping) and left:
        for name, inner in list(value.items())[:200]:
            yield from _paths(inner, f"{path}.{name}" if path else str(name), left - 1)
    elif isinstance(value, list) and left:
        if value:
            yield from _paths(value[0], f"{path}[0]", left - 1)
    elif path:
        yield path, value if not isinstance(value, str) else value[:200]
