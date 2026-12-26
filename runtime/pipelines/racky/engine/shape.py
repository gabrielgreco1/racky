"""O app mudou o que manda? Conta a presença de cada campo de `gives` e avisa quando um que sempre vinha some.

Quem diz se um campo veio é a leitura inteira, e não cada linha. Uma leitura é um aviso, ou tudo que uma busca trouxe, da primeira página à última: os
pedidos mais novos de uma loja nunca têm data de envio, e enquanto outro da mesma leitura tem, nada sumiu. Quando nenhuma linha traz o campo, ele sumiu se:

- vinha em 98% das vezes (de 20 ou mais), e já faltou 5 seguidas. Cada aviso é uma, e cada 5 linhas de uma busca também: um pedido pode ter 5 itens; ou
- a lista é a mesma da leitura anterior, e nela mais da metade das linhas tinha o campo.

Só conta registro diferente: um pedido editado cinco vezes, ou o último da noite, que a busca traz de novo a cada minuto, é um só. O que foi apagado só diz
a chave, e não conta. A primeira busca de um app que depois só manda o que mudou é a história dele, onde quase tudo já foi pago, enviado e entregue: ela
serve para saber que um campo falta às vezes, nunca que vem sempre. Um campo com 5 valores seguidos que não dá para ler, e nenhum que dê, também avisa.

"Shopify stopped sending total_price" vem com os campos novos que têm um valor parecido: quase sempre o app só trocou o nome. As linhas continuam passando.
Os avisos que vieram sem o campo ficam anotados em `held:` para passar de novo depois do conserto. O que uma busca trouxe não precisa disso: o app é
perguntado de novo (`Engine.again`). O incidente fecha quando a pessoa diz que o campo pode faltar (`fine`), ou quando ele volta. Se voltou sem ninguém
consertar nada (`back`), falta o que veio sem ele nesse meio-tempo: o app é perguntado de novo, e o que só ele manda continua anotado, para a pessoa saber.

`shape:<fonte>/<tabela>` = {"fields", "recent", "keys", "sum"}. `recent` são as últimas leituras, e cada coluna de `fields` tem: "of" e "has", em quantas
linhas e em quantas veio, até a última vez que veio; daí em diante, "lost" (linhas), "back" (leituras), "run" e "odd" (faltas seguidas) e "since" (desde
quando); "good", um arquivo onde ela veio; "most", a parte da lista que a tinha; e "incident", o que está aberto por causa dela.
"""

from __future__ import annotations

import difflib
import heapq
import json
import math
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from racky import clean, values
from racky.engine.kit import Kit, digest
from racky.ports import safe_key

ENOUGH, USUAL, GONE = 20, 0.98, 5  # vezes vistas, presença, faltas seguidas
LONG = 2000    # linhas que contam para saber o que é comum
MOST = 0.5     # numa lista que veio de novo, a parte das linhas que tinha o campo
KEYS = 20      # de quantos registros de uma leitura se guarda o nome
RECENT = 20    # leituras lembradas
_KINDS = (("time", re.compile(r"\d{4}-\d\d-\d\d")), ("number", re.compile(r"[-+]?[\d.,]*\d")), ("email", re.compile(r"\S+@\S+")), ("url", re.compile(r"https?://")))


# O que uma leitura trouxe ---------------------------------------------------------------------------------------------------------------
@dataclass(slots=True)
class _Seen:
    """Uma tabela numa leitura."""

    names: dict[str, str]                                      # coluna → onde ela vem escrita
    keys: list[str]                                            # onde vem o que diz uma linha da outra
    short: dict[str, str]                                      # as `needed` que ainda não vieram em linha nenhuma
    rows: int = 0
    records: set[str] = field(default_factory=set)
    has: dict[str, int] = field(default_factory=dict)          # coluna → em quantas linhas veio
    odd: dict[str, list[Any]] = field(default_factory=dict)    # coluna → [em quantas não deu para ler, por quê]
    good: dict[str, str] = field(default_factory=dict)         # coluna → o arquivo de uma linha que a tem
    file: str = ""
    name: Callable[[], str] = str


class Reading:
    """Uma leitura, somada enquanto as linhas passam. `gives`: {tabela: {"key", "fields"}}."""

    def __init__(self, gives: Mapping[str, Mapping[str, Any]]):
        self._gives = gives
        self._tables: dict[str, _Seen] = {}

    def add(self, table: str, raw: Mapping[str, Any], file: str = "", name: Callable[[], str] = str) -> None:
        """Uma linha, como o app a mandou. `file`: onde ela ficou guardada, se ficou. `name`: quem ela é, para a pessoa."""
        what = self._gives.get(table, {})
        fields = what.get("fields")
        if not fields or raw.get("_deleted"):
            return
        seen = self._tables.get(table)
        if seen is None:  # sem um campo `needed` a linha já fica segurada, com o motivo
            seen = self._tables[table] = _Seen({column: how.get("from") or column for column, how in fields.items() if not how.get("needed")},
                                               [fields.get(column, {}).get("from") or column for column in what.get("key") or ()],
                                               {column: how.get("from") or column for column, how in fields.items() if how.get("needed")})
        seen.rows, seen.file, seen.name = seen.rows + 1, file or seen.file, name
        if seen.short:
            seen.short = {column: path for column, path in seen.short.items() if clean.filled(raw, path) is None}
        if seen.keys:
            seen.records.add(digest(*(str(clean.filled(raw, path)) for path in seen.keys), size=12))
            if len(seen.records) > 50 * KEYS:
                seen.records = set(heapq.nsmallest(KEYS, seen.records))  # a mesma lista dá sempre os mesmos, em qualquer ordem
        for column, path in seen.names.items():
            found = clean.filled(raw, path)
            if found is None:
                continue
            if column not in seen.has and (why := clean.unread(found, fields[column])):  # basta um que dá para ler
                seen.odd[column] = [seen.odd.get(column, [0])[0] + 1, why[:300]]
                continue
            seen.has[column] = seen.has.get(column, 0) + 1
            if file:
                seen.good[column] = file

    def short(self) -> bool:
        """Faltou algum campo?"""
        return any(seen.names.keys() - seen.has.keys() for seen in self._tables.values())

    def usual(self, kit: Kit, source: str) -> bool:
        """Veio tudo que costuma vir? Só uma leitura assim serve de exemplo do que o app respondia quando estava tudo bem."""
        for table, seen in self._tables.items():
            doc = kit.state.get(f"shape:{source}", table)
            known = doc.data["fields"] if doc else {}
            if seen.short or any(one["has"] and one["has"] >= USUAL * one["of"] and column not in seen.has for column, one in known.items() if column in seen.names):
                return False
        return True

    def into(self, tally: dict[str, Any], source: str, app: str, at: float, *, event: bool = False, hold: bool = False, past: bool = False,
             whole: bool = False) -> None:
        """Deixa esta leitura no lote. `at`: quando ela começou. `event`: é um aviso só, com uma linha ou muitas. `hold`: sem o campo, ele fica anotado para
        passar de novo. `past`: é a história do app. `whole`: ela traz tudo que há, e a próxima vai trazer de novo."""
        for table, seen in self._tables.items():
            entry = tally["shape"].setdefault(f"{source}/{table}", {"app": app, "names": seen.names, "readings": []})
            files = sorted({*seen.good.values(), seen.file} - {""})
            entry["readings"].append({
                "at": at, "rows": seen.rows, "records": heapq.nsmallest(1 if event else KEYS, seen.records), "has": seen.has,
                "odd": {column: one for column, one in seen.odd.items() if column not in seen.has}, "files": files,
                "good": {column: files.index(file) for column, file in seen.good.items()}, "file": seen.file,
                "who": seen.name() if seen.rows == 1 else f"{seen.rows} {table}",
                **{name: True for name, on in (("event", event), ("hold", hold), ("past", past), ("whole", whole)) if on}})


# O que isso quer dizer -------------------------------------------------------------------------------------------------------------------
class Shapes:
    """A parte de uma volta de `books`: lê `shape:<fonte>`, descobre o que sumiu e o que voltou, e só no fim grava."""

    def __init__(self, kit: Kit, turn: int, tallies: list[dict[str, Any]]):
        self._kit, self._turn = kit, turn
        self._found: list[dict[str, Any]] = []
        self._noted: set[tuple[str, str]] = set()  # (incidente, arquivo) anotados nesta volta
        self.back: dict[str, dict[str, Any]] = {}  # incidente → {"source", "since"}: o app voltou a mandar a coluna, e ninguém consertou nada
        self._docs: dict[str, dict[str, Any]] = {}
        entries: dict[str, list[tuple[dict[str, Any], str]]] = {}
        for tally in tallies:
            for key, entry in tally.get("shape", {}).items():
                entries.setdefault(key, []).append((entry, tally["day"]))
        for key, some in entries.items():
            source, _, table = key.partition("/")
            doc = kit.state.get(f"shape:{source}", table)
            self._docs[key] = {"fields": {}, "recent": [], **(doc.data if doc else {})}
            if self._docs[key].get("turn", 0) < turn:
                for entry, day in some:
                    self._told(self._docs[key]["fields"], entry, day)
                # Na ordem em que chegaram, e não na dos lotes: um pedido bom contado depois do primeiro torto diria que a coluna vai e vem
                for reading, entry, day in sorted(((reading, *one) for one in some for reading in one[0]["readings"]), key=lambda one: one[0]["at"]):
                    self._read(source, table, self._docs[key], entry, reading, day)

    def found(self) -> list[dict[str, Any]]:
        return self._found

    def save(self) -> None:
        for key, doc in self._docs.items():
            if doc.get("turn", 0) < self._turn:
                source, _, table = key.partition("/")
                self._kit.state.put(f"shape:{source}", table, {**doc, "turn": self._turn})

    def _told(self, fields: dict[str, Any], entry: Mapping[str, Any], day: str) -> None:
        """O que se disse de uma coluna: que ela pode faltar, que o código foi consertado, ou que ninguém mais pede por ela."""
        for column in entry.get("mended", ()):
            if column in fields:
                fields[column] |= {"lost": 0, "since": None}  # faltou por culpa do código, e não do app
        for column in [one for one in fields if one in entry.get("fine", ()) or "names" in entry and one not in entry["names"]]:
            self._solved(fields.pop(column), day)

    def _solved(self, known: dict[str, Any], day: str, **more: Any) -> None:
        if known.get("incident"):
            self._found.append({"day": day, "incidents": {known.pop("incident"): {"solved": True, **more}}})

    def _read(self, source: str, table: str, doc: dict[str, Any], entry: Mapping[str, Any], new: Mapping[str, Any], day: str) -> None:
        records, whole = new["records"], new.get("whole", False)
        said = digest(values.dumps([records, new["rows"], sorted(new["has"].items()), sorted(new["odd"])]), size=12)
        if records and not new.get("event") and said == doc.get("sum"):  # a mesma busca de antes, com os mesmos registros
            for known in (one for one in doc["fields"].values() if one["since"]):
                known["since"] = min(known["since"], new["at"])  # duas corridas leram a mesma coisa, e a primeira só foi contada agora
            return
        before = doc.get("keys") or ()
        same = whole and 2 * len({*records} & {*before}) > max(len(records), len(before))
        doc |= {"recent": [*doc["recent"], {name: new.get(name) for name in ("records", "file", "who", "hold", "at")}][-RECENT:],
                "keys": records if whole else before, "sum": doc.get("sum") if new.get("event") else said}
        for column, path in entry["names"].items():
            known = doc["fields"].setdefault(column, {"of": 0, "has": 0, "lost": 0, "back": 0, "run": 0, "odd": 0, "since": None, "good": None})
            if whole and not same:
                known.pop("most", None)  # é outra lista: o que a de antes tinha não diz nada desta
            name = path.split("|")[0].strip()
            if column in new["has"]:
                if known.get("incident") and known["since"]:
                    self.back[known["incident"]] = {"source": source, "since": known["since"]}
                self._came(known, new, column)
                self._solved(known, day, back=f"{entry['app']} sends {name} again")
                continue
            fresh, odd = self._fresh(doc["recent"], known["back"], new), new["odd"].get(column, (0, ""))[0]
            why = f"{name} cannot be read" if 2 * odd > new["rows"] else f"{name} is missing"
            if new.get("event"):  # um aviso é uma falta só, tenha uma linha ou cem
                missed, unread = min(fresh, 1), min(fresh, odd, 1)
            else:
                missed, unread = 0 if new.get("past") else math.ceil(fresh / GONE), min(fresh, odd)
            known |= {"lost": known["lost"] + new["rows"], "back": known["back"] + 1, "run": known["run"] + missed, "odd": known["odd"] + unread,
                      "since": min(known["since"] or new["at"], new["at"])}
            usual = known["of"] >= ENOUGH and known["has"] >= USUAL * known["of"]
            if known.get("incident"):
                self._hold(source, known["incident"], [new], why, {}, day)
            elif known["odd"] >= GONE or known["run"] >= GONE and usual or same and known.get("most", 0) > MOST and new["rows"] >= GONE:
                known["incident"] = digest(source, "shape", table, column, size=12)
                self._hold(source, known["incident"], doc["recent"][-known["back"]:], why, {
                    "node": source, "kind": "shape", "column": column, "table": table, "field": name, "back": False,
                    **self._about(entry["app"], table, column, path, new, known)}, day)

    def _came(self, known: dict[str, Any], new: Mapping[str, Any], column: str) -> None:
        rows, has = new["rows"], new["has"][column]
        if not new.get("past") or has < USUAL * rows:
            known["of"], known["has"] = known["of"] + known["lost"] + rows, known["has"] + has
        while known["of"] > LONG:  # o que o app manda HOJE pesa mais que o do ano passado
            known["of"], known["has"] = known["of"] / 2, known["has"] / 2
        good = new["files"][new["good"][column]] if column in new["good"] else known["good"]
        known |= {"lost": 0, "back": 0, "run": 0, "odd": 0, "since": None, "good": good, **({"most": has / rows} if new.get("whole") else {})}

    def _fresh(self, recent: list[Mapping[str, Any]], back: int, new: Mapping[str, Any]) -> int:
        """Quantas linhas desta leitura são de registros que ainda não tinham vindo sem a coluna, pelos que se sabe o nome."""
        records = new["records"]
        if not records:
            return new["rows"]
        old = {record for one in recent[:-1][-back:] for record in one["records"]} if back else set()
        return math.ceil(new["rows"] * sum(record not in old for record in records) / len(records))

    def _hold(self, source: str, incident: str, readings: list[Mapping[str, Any]], why: str, about: dict[str, Any], day: str) -> None:
        now, files = self._kit.now(), [one for one in readings if one["file"]]
        held = []
        for one in (one for one in files if one.get("hold")):
            before = self._kit.state.get(f"held:{incident}", safe_key(one["file"]))
            if (incident, one["file"]) in self._noted or before and not before.data["id"].endswith(f".{self._turn}"):
                continue  # o destino não respondeu, e o mesmo aviso foi lido outra vez
            self._noted.add((incident, one["file"]))
            held.append(one)
            self._kit.state.put(f"held:{incident}", safe_key(one["file"]), {
                "source": source, "file": one["file"], "only": None, "rows": 1, "at": now, "counted": True, "feed": "", "title": one["who"],
                "why": why, "id": f"{one['file']}!{incident}.{self._turn}"})  # o mesmo pedido pode ter perdido mais de uma
        self._found.append({"day": day, "count": {"held": len(held)}, "incidents": {incident: {
            "waiting": len(held), "count": len(readings), "about": about, "first": min(one["at"] for one in readings), "last": now,
            "examples": [{"file": one["file"], "at": now} for one in files]}}})

    def _about(self, app: str, table: str, column: str, path: str, new: Mapping[str, Any], known: Mapping[str, Any]) -> dict[str, Any]:
        name, (odd, why) = path.split("|")[0].strip(), new["odd"].get(column, (0, ""))
        if known["odd"] >= GONE or 2 * odd > new["rows"]:
            return {"title": f"{name} from {app} cannot be read", "text": why}
        bad, good = dict(_paths(self._raw(new["file"], table, path, False))), dict(_paths(self._raw(known["good"], table, path, True)))
        before = next((value for place, value in good.items() if place == name or place.endswith("." + name)), None)
        empty = any(place == name or place.endswith("." + name) for place in bad)
        return {"title": f"{app} stopped sending {name}", "before": before,
                "text": f'It comes empty now, and empties the column "{column}" of {table}.' if empty else f'The column "{column}" of {table} is not being updated.',
                "similar": similar(name, before, {place: value for place, value in bad.items() if place not in good})}

    def _raw(self, file: str | None, table: str, path: str, has: bool) -> Any:
        """O que o app mandou: o corpo de um evento ou, numa página, a última linha que tem (ou que não tem) este campo."""
        data = self._kit.files.get(file) if file else None
        if data is None:
            return {}
        if file.endswith(".json"):
            return json.loads(data).get("body")
        rows = [row for name, row, *_ in values.from_lines(data)[1:] if name == table and not row.get("_deleted")]
        return next((row for row in reversed(rows) if (clean.filled(row, path) is not None) == has), {})


def lost(kit: Kit, source: str) -> list[str]:
    """Os incidentes das colunas que faltam nesta fonte agora."""
    return [known["incident"] for doc in kit.state.list(f"shape:{source}") for known in doc.data["fields"].values() if known.get("incident")]


def tell(tally: dict[str, Any], about: Mapping[str, Any], word: str) -> None:
    """O que se diz da coluna deste incidente, para a próxima volta de `books`. "fine": a pessoa disse que ela pode faltar, e ela só volta a ser estranha
    se voltar a vir sempre. "mended": o código foi consertado, e as vezes em que ela faltou não dizem nada do app."""
    entry = tally["shape"].setdefault(f"{about['node']}/{about['table']}", {"readings": []})
    entry.setdefault(word, []).append(about["column"])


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
