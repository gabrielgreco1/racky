"""Muda um pipeline de lugar sem ele esquecer nada: quem é cada pessoa, o que já foi visto e dito, onde cada fonte parou e o que está segurado.

Os dois lugares ficam parados. A cópia é um espelho, feito de novo quantas vezes for preciso: só grava o que está diferente e tira o que o lugar de
origem já não tem. A segunda leitura inteira é a conferência: ela não pode achar nada para mudar. O que não vai é o que fica velho sozinho (`run`, `feed`,
`trace`, `raw/`, `logs/`), a não ser os arquivos de que alguma ficha segurada precisa.

`meta/moved` diz que o lugar novo ainda é só uma cópia. Ela sai na hora em que a pessoa o liga: dali em diante copiar por cima apagaria dado novo.
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from racky.engine.books import Books, gone
from racky.engine.desk import Desk
from racky.engine.hold import PAUSED
from racky.engine.kit import DAY, KEEP, USED, Kit
from racky.engine.nodes import raw_files
from racky.engine.runs import OPEN
from racky.engine.target import SENT
from racky.engine.turns import Turns
from racky.ports import Doc, Place, PlaceError, Unavailable

PAGE = 500
# O que tem uma parte por nó. `row` e `match` são o que impede um cliente de ganhar um id novo e aparecer duas vezes
_NODE = {"columns": "", "row": "Copying the rows of {}", "match": "Copying who is who in {}", "seen": "Copying what already came from {}",
         "known": "Copying what each row of {} looked like", "sent": "Copying what {} already said", "shape": "", "inbox": "", "waits": "",
         "again": "Copying the dates that {} waits for", "when": ""}
_OURS = ("hook:", "poll:", "sign-in/", "answers:")  # travas e cadastros que são de cada lugar
_MOVING = ("count", "node", "incident", "lock", f"held:{PAUSED}")  # o que um lugar parado ainda muda: os apps continuam mandando avisos para ele


def copy(from_place: Place, to_place: Place, say: Callable[[str], None], *, now: Callable[[], float] = time.time) -> dict[str, int]:
    """Leva o estado de um lugar para o outro e confere. Devolve quantas fichas há de cada parte. Lança `PlaceError`, numa frase para a pessoa, quando não dá
    para copiar, e `Unavailable` quando é só tentar daqui a pouco; repetir continua de onde parou."""
    old, new = Kit(from_place, now), Kit(to_place, now)
    try:
        return _Move(old, new).run(say)
    finally:
        old.close()
        new.close()


def late(from_place: Place, to_place: Place) -> int:
    """Leva os avisos que ainda chegaram ao endereço antigo depois da cópia: há app em que só a pessoa troca o endereço. Pode ser chamada quantas vezes for,
    com o lugar novo já ligado; `seen:` não deixa nenhum contar duas vezes. Devolve quantos foram."""
    part, total = f"held:{PAUSED}", 0
    while docs := from_place.state.list(part, limit=100):
        for file in {file for doc in docs for file in _needs(part, doc.data)}:  # parado, o motor guarda o aviso em `raw/` e a mensagem só diz onde
            _carry(from_place, to_place, file)
        to_place.queue.send([doc.data["message"] for doc in docs])
        for doc in docs:
            from_place.state.delete(part, doc.key)
        total += len(docs)
    return total


class _Move:
    def __init__(self, old: Kit, new: Kit):
        self._old, self._new = old, new

    def run(self, say: Callable[[str], None]) -> dict[str, int]:
        self._ready()
        nodes, alerts = self._names()
        self._pass(nodes, alerts, say)
        say("Checking the copy")
        counts, changed = self._pass(nodes, alerts, lambda _: None)
        if wrong := sorted(changed - {*_MOVING}):
            raise Unavailable(f"Something changed while it was being copied ({', '.join(wrong)[:200]}). Try again.")
        return counts

    def _ready(self) -> None:
        old, new = self._old, self._new
        for kit in (old, new):
            doc = kit.state.get("meta", "paused")
            if doc is None or doc.data.get("until"):  # a pausa do teto do dia acaba sozinha
                raise PlaceError("Pause it in both places first.")
        for doc in _all(old, "active"):
            run = old.state.get("run", doc.key)
            if run and run.data["state"] in OPEN:
                raise PlaceError(f"Run {run.data['id']} is not finished. Let it finish or stop it first.")
        for doc in _all(old, "incident"):
            if stopped := next((held.data["run"] for held in _all(old, f"held:{doc.key}") if "run" in held.data), None):  # as corridas ficam: o que esta segura ficaria com ela
                raise PlaceError(f"Run {stopped} stopped with rows that did not arrive. Repair it, or discard them, before moving.")
        Books(old, Desk(old), Turns(old)).settle()  # quem trabalhou por último deixa a soma para o relógio, que pode só passar daqui a um minuto
        depth = old.queue.depth()
        if depth.dead:
            raise PlaceError("Some messages were given up in the old place. Send them again first.")
        left = any(not doc.data.get("void") for doc in _all(old, "batch"))  # a proibição de um lote que morreu fica um dia, e não é trabalho
        if depth.waiting or depth.working or left or any(doc.data.get("until", 0) > old.now() for doc in _all(old, "lock")):
            raise Unavailable("Some work is still finishing in the old place. Try again in a minute.")
        if new.state.get("meta", "moved") is None:
            if new.state.list("cursor", limit=1) or any(new.state.list(f"{kind}:{id}", limit=1) for kind in ("row", "seen") for id in self._names()[0]):
                raise PlaceError("The new place already has data of its own.")
            new.state.put("meta", "moved", {"from": old.place.name, "at": new.now()})

    def _names(self) -> tuple[list[str], list[str]]:
        """Os nós e os avisos do código que roda no lugar de origem: `State` não diz que partes existem."""
        code = self._old.state.get("meta", "code")
        data = self._old.files.get(f"code/{code.data['version']}.zip") if code else None
        if data is None:
            raise PlaceError("The code of the old place is not there any more.")
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            pipeline = json.loads(package.read("pipeline/pipeline.json"))
        return [node["id"] for node in pipeline["nodes"]], list(pipeline.get("alerts") or ())

    def _pass(self, nodes: list[str], alerts: list[str], say: Callable[[str], None]) -> tuple[dict[str, int], set[str]]:
        """Uma leitura inteira. Devolve quantas fichas de cada parte e em quais havia diferença."""
        incidents = sorted({doc.key for kit in (self._old, self._new) for doc in _all(kit, "incident")})
        parts = [(f"{kind}:{id}", text.format(id)) for kind, text in _NODE.items() for id in nodes]
        parts += [(part, "") for part in ("keep", "cursor", "source", "alert", *(f"due:{alert}" for alert in alerts), "sign-in", "notice")]
        parts += [(f"held:{id}", "") for id in (*incidents, PAUSED)] + [(part, "") for part in ("incident", "node", "count", "meta", "lock")]
        counts, changed = {}, {f"{folder}/" for folder in ("keep", "stage") if any([self._files(f"{folder}/{id}/") for id in nodes])}
        for part, text in parts:
            total, differs = self._part(part, lambda: say(text) if text else None)
            if total:
                counts[part] = total
            if differs:
                changed.add(part)
        return counts, changed

    def _part(self, part: str, begin: Callable[[], None]) -> tuple[int, bool]:
        mirror = part.partition(":")[0] in {*_NODE, "due", "held", "alert", "cursor", "keep", "sign-in"} and part != f"held:{PAUSED}"
        after, total, differs = "", 0, False
        while True:
            docs = self._old.state.list(part, after=after, limit=PAGE)
            if docs and not after:
                begin()
            until = docs[-1].key if len(docs) == PAGE else None
            there = {doc.key: doc for doc in _all(self._new, part, after, until)}
            ours = {doc.key: data for doc in docs if (data := _data(part, doc, there.get(doc.key))) is not None}
            news = {key: data for key, data in ours.items() if key not in there or there[key].data != data}
            gone = [key for key in there if mirror and key not in ours]
            self._new.each(lambda file: _carry(self._old.place, self._new.place, file), {file for data in news.values() for file in _needs(part, data)})
            self._new.each(lambda one: self._put(part, one[0], one[1], there.get(one[0])), news.items())
            self._new.each(lambda key: self._new.state.delete(part, key), gone)
            total, differs = total + len(ours), differs or bool(news or gone)
            if until is None:
                return total, differs
            after = until

    def _put(self, part: str, key: str, data: dict[str, Any], there: Doc | None) -> None:
        if part == "count" and key.startswith(USED):  # este é somado por `add`, e em alguns lugares uma soma não continua um documento gravado
            have = there.data if there else {}
            self._new.state.add(part, key, {name: value - have.get(name, 0) for name, value in data.items()}, ttl=3 * DAY)
        else:
            self._new.state.put(part, key, data, ttl=_ttl(part, key, data))

    def _files(self, folder: str) -> bool:
        ours, theirs = ({file.key: file.size for file in _listed(kit, folder)} for kit in (self._old, self._new))
        news = [key for key, size in ours.items() if theirs.get(key) != size]
        self._new.each(lambda key: _carry(self._old.place, self._new.place, key), news)
        gone = [key for key in theirs if key not in ours]
        self._new.files.delete(gone)
        return bool(news or gone)


def _carry(old: Place, new: Place, file: str) -> None:
    data = old.files.get(file)
    if data is not None:
        new.files.put(file, data)


def _data(part: str, doc: Doc, there: Doc | None) -> dict[str, Any] | None:
    """Como esta ficha fica no lugar novo; None = ela é só daquele lugar."""
    data, has = dict(doc.data), there.data if there else {}
    match part:
        case "cursor":
            return None if "@" in doc.key else data  # o de uma corrida, que não vai
        case "source":
            return None if doc.key.startswith(_OURS) else {"slot": data["slot"]}
        case "node":
            ours = {name: has.get(name) for name in ("hook", "door")}  # se o endereço DAQUI já entrou no app
            return {name: value for name, value in {**data, **ours}.items() if name not in ours or value is not None}
        case "lock":  # o número da volta vai junto: um contador só aceita voltas mais novas que a dele
            return None if doc.key.startswith(_OURS) else {**data, **({"turn": max(data["turn"], has.get("turn", 0))} if "turn" in data else {})}
        case "meta":
            if doc.key == "runs":  # o número de uma corrida faz parte do nome do que ela já disse
                return {name: max(value, has.get(name, 0)) for name, value in data.items()}
            return {"slot": data["slot"], "run": 0} if doc.key == "schedule" else None
    return data


def _needs(part: str, data: Mapping[str, Any]) -> list[str]:
    """Os arquivos crus que esta ficha vai querer ler."""
    if part.startswith("inbox:"):
        return raw_files(data)
    file = (data.get("message") or data).get("file") if part.startswith("held:") else None
    return [file] if file else []


def _ttl(part: str, key: str, data: Mapping[str, Any]) -> int | None:
    kind = part.partition(":")[0]
    if kind == "row":
        return None if "v" in data else KEEP  # a linha de uma tabela fica; a anotação de um aviso que saiu, não
    if kind == "again":
        return None if "due" in data else KEEP
    if kind == "match":
        return KEEP if "gone" in data else None  # de quem é um valor vale para sempre; que alguém foi apagado, enquanto um aviso atrasado pode chegar
    if kind == "incident":
        return gone(data)
    if kind == "count":
        return 400 * DAY if key.startswith("day:") else None
    return {"seen": KEEP, "notice": KEEP, "sent": SENT, "waits": KEEP * 3}.get(kind)


def _all(kit: Kit, part: str, after: str = "", until: str | None = None) -> Iterator[Doc]:
    while docs := kit.state.list(part, after=after, until=until, limit=PAGE):
        yield from docs
        if len(docs) < PAGE:
            return
        after = docs[-1].key


def _listed(kit: Kit, folder: str) -> Iterator[Any]:
    after = ""
    while files := kit.files.list(folder, after=after):
        yield from files
        after = files[-1].key
