"""Os números da tela, somados por um só de cada vez.

Quem trabalha nunca mexe num contador: deixa no lote (`batch/`) o que há para somar. Aqui uma volta por vez pega os lotes prontos e grava
`count`, `node`, `incident` e `shape`. Cada documento leva o número da volta que o mudou, então refazer uma volta que morreu no meio não
soma nada duas vezes. De quebra, o contador do dia é gravado uma vez a cada poucos segundos, e não uma vez por evento: o Firestore aceita
cerca de uma gravação por segundo no mesmo documento.

O que fica gravado, para quem lê:
- `count/day:<dia no fuso do pipeline>` e `count/total`: events, repeated, ignored, refused, rows e held (o total tem quantos estão segurados AGORA).
- `count/dest:<id>`: rows (linhas na tabela, perguntado ao destino quando ele sabe contar), written (gravadas desde o começo), at.
- `node/<id>`: rows, calls, seconds (média de uma chamada), at, state (ok, waiting, needs_sign_in, problem), text, changes, real, e `incident`: o
  que o mantém parado agora. Quando o nó volta a funcionar, ou para por outro motivo, esse incidente fecha sozinho. Numa fonte com webhook também `hook` e
  `heard`: quando o endereço entrou no app e quando chegou o primeiro aviso de verdade. Entre um e outro ela espera, não está "ok".
- `incident/<id>`: node, kind, title, text, file, line, code, trace, first, last, count, waiting, state (open ou closed), examples.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from racky.engine import shape
from racky.engine.desk import Desk
from racky.engine.kit import KEEP, Kit
from racky.engine.turns import Turns

PAUSE = 2.0     # segundos entre uma soma e outra enquanto chega evento sem parar
ROUNDS = 10     # voltas seguidas de quem quer tudo somado
MOST = 200      # lotes por volta
EXAMPLES = 5
LATER = "later:"  # `lock/later:<destino>`
QUIET = "Waiting for the first event"


class Tally:
    """O que um lote tem para contar. É JSON puro: vai dentro de `batch/`."""

    def __init__(self, day: str):
        self.data: dict[str, Any] = {"day": day, "count": {}, "nodes": {}, "incidents": {}, "shape": {}, "staged": []}

    def count(self, name: str, amount: int = 1) -> None:
        self.data["count"][name] = self.data["count"].get(name, 0) + amount

    def staged(self, destination: str) -> None:
        """Este lote deixou linhas em `stage/<destino>/`."""
        self.data["staged"].append(destination)

    def node(self, id: str, at: float, *, rows: int = 0, seconds: float = 0.0, calls: int = 1, **more: Any) -> None:
        """`more`: state, text, changes, real, incident (None quando deu certo)."""
        _add_node(self.data["nodes"].setdefault(id, {}), {"rows": rows, "seconds": seconds, "calls": calls, "at": at, **more})

    def incident(self, id: str, at: float, about: Mapping[str, Any], *, held: int = 0, example: Mapping[str, Any] | None = None) -> None:
        """Aconteceu de novo. `held` diz quantos ficaram segurados por causa disto."""
        _add_incident(self.data["incidents"].setdefault(id, {}), {
            "count": max(held, 1), "waiting": held, "first": at, "last": at, "about": dict(about), "examples": [dict(example)] if example else []})

    def freed(self, id: str, amount: int) -> None:
        _add_incident(self.data["incidents"].setdefault(id, {}), {"waiting": -amount})

    def solved(self, id: str) -> None:
        """Fecha, se nada mais estiver segurado nele."""
        _add_incident(self.data["incidents"].setdefault(id, {}), {"solved": True})


class Books:
    def __init__(self, kit: Kit, desk: Desk, turns: Turns):
        self._kit, self._desk, self._turns = kit, desk, turns

    def settle(self) -> None:
        """Soma até não sobrar nada. Quem encontra outro somando vai embora, então o outro olha de novo antes de sair."""
        for _ in range(ROUNDS):
            if self.fold(now=True) is None:
                return

    def fold(self, *, now: bool = False) -> dict[str, Any] | None:
        """Soma o que estiver pronto. Devolve o contador do dia, ou None quando não era a hora ou outro já estava somando."""
        kit = self._kit
        started = kit.now()
        turn = self._turns.begin("count", lambda kept: [] if not now and started < kept.get("last", 0) + PAUSE else self._ready(), started + 60)
        if turn is None:
            return None
        docs = [doc for doc in kit.each(lambda key: kit.state.get("batch", key), turn.items) if doc]
        batches = [doc.data["tally"] for doc in docs]
        shapes = shape.Shapes(kit, turn.number, batches)
        total = _sum([*batches, *shapes.found()])
        self._mend(total)
        writes = [("count", "total", total["count"], _counted), *(("count", f"day:{day}", amounts, _counted) for day, amounts in total["days"].items()),
                  *(("count", f"dest:{id}", what, _written) for id, what in total["wrote"].items()),
                  *(("incident", id, what, _incided) for id, what in total["incidents"].items())]
        done = kit.each(lambda write: self._book(turn.number, *write), writes)
        days = dict(zip(total["days"], done[1:]))
        kit.each(lambda one: self._book(turn.number, "node", *one, _noded), total["nodes"].items())  # depois dos incidentes que `_mend` achou nele
        kit.each(lambda id: later(kit, id), sorted({id for tally in batches for id in tally.get("staged", ())}))
        if shapes.back:
            kit.queue.send([{"t": "again", "incident": id, **what} for id, what in shapes.back.items()])
        shapes.save()  # por último: é dele que saíram as somas acima, e uma repetição precisa achar o mesmo que esta achou
        kit.each(lambda doc: kit.state.put("counted", doc.key, {}, ttl=KEEP), [doc for doc in docs if doc.data.get("once")])
        kit.each(lambda key: kit.state.delete("batch", key), turn.items)
        self._turns.end(turn, last=started)
        return days[max(days)] if days else {}

    def waiting(self) -> bool:
        """Ainda há lote por somar? O de quem está trabalhando fica pronto daqui a pouco."""
        return any(not doc.data.get("void") for doc in self._kit.state.list("batch", limit=MOST))

    def _mend(self, total: dict[str, Any]) -> None:
        """Um nó para por um motivo de cada vez: vale o que foi dito dele por último, e o que o parava antes fecha."""
        told = {id: what for id, what in total["nodes"].items() if "incident" in what}
        for (id, what), doc in zip(told.items(), self._kit.each(lambda id: self._kit.state.get("node", id), told)):
            kept = doc.data if doc else {}
            last = kept if kept.get("at", 0) > what["at"] and "incident" in kept else what
            for incident in sorted({kept.get("incident"), *total["stops"].get(id, ())} - {None, last["incident"]}):
                _add_incident(total["incidents"].setdefault(incident, {}), {"solved": True})
            total["incidents"].get(last["incident"], {}).pop("solved", None)

    def _ready(self) -> list[str]:
        """Lotes prontos. O de quem morreu depois de valer é terminado aqui; o de quem ainda está trabalhando fica para a próxima."""
        ready, docs = [], self._kit.state.list("batch", limit=MOST)
        while docs and len(ready) < MOST:
            for doc in docs:
                if doc.data.get("void") or "tasks" in doc.data and doc.data["until"] > self._kit.now():
                    continue
                if "tasks" in doc.data:
                    self._desk.finish(doc.key, doc.data)
                if doc.data.get("once") and self._kit.state.get("counted", doc.key):
                    self._kit.state.delete("batch", doc.key)  # quem morreu antes de seguir em frente contou de novo a mesma coisa
                else:
                    ready.append(doc.key)
            docs = self._kit.state.list("batch", after=docs[-1].key, limit=MOST) if len(docs) == MOST else []
        return ready

    def _book(self, turn: int, part: str, key: str, what: Any, add: Callable[[dict[str, Any], Any], dict[str, Any]]) -> dict[str, Any]:
        return self._kit.change(part, key, lambda old: None if old.get("turn", 0) >= turn else {**add(old, what), "turn": turn},
                                ttl=400 * 86400 if key.startswith("day:") else gone if part == "incident" else None)


def gone(incident: Mapping[str, Any]) -> int | None:
    """Por quantos segundos um incidente ainda fica: o que segura alguma coisa não some da tela antes dela."""
    return None if incident.get("waiting") else KEEP * 6


def later(kit: Kit, destination: str) -> None:
    """Deixa a marca de que `stage/<destino>/` pode ter linhas esperando. O relógio olha a marca, e não a pasta: listar custa caro."""
    kit.state.put("lock", LATER + destination, {"at": kit.now()})


def _sum(tallies: list[dict[str, Any]]) -> dict[str, Any]:
    total: dict[str, Any] = {"count": {}, "days": {}, "nodes": {}, "stops": {}, "incidents": {}, "wrote": {}}
    for tally in tallies:
        for name, amount in tally.get("count", {}).items():
            for amounts in (total["count"], total["days"].setdefault(tally["day"], {})):
                amounts[name] = amounts.get(name, 0) + amount
        for id, what in tally.get("nodes", {}).items():
            _add_node(total["nodes"].setdefault(id, {}), what)
            if what.get("incident"):
                total["stops"].setdefault(id, []).append(what["incident"])
        for id, what in tally.get("incidents", {}).items():
            _add_incident(total["incidents"].setdefault(id, {}), what)
        if tally.get("wrote"):
            wrote = tally["wrote"]
            before = total["wrote"].get(wrote["to"], {"rows": 0})
            total["wrote"][wrote["to"]] = {**before, **wrote, "rows": before["rows"] + wrote["rows"]}
    return total


def _add_node(old: dict[str, Any], new: Mapping[str, Any]) -> None:
    for name in ("rows", "seconds", "calls"):
        old[name] = old.get(name, 0) + new.get(name, 0)
    latest = new["at"] >= old.get("at", 0)
    old.update({name: value for name, value in new.items() if name not in ("rows", "seconds", "calls") and (latest or name not in old)})


def _add_incident(old: dict[str, Any], new: Mapping[str, Any]) -> None:
    for name in ("count", "waiting"):
        old[name] = old.get(name, 0) + new.get(name, 0)
    if new.get("waiting", 0) < 0 or new.get("solved"):
        old["solved"] = True
    if "last" in new:
        old["first"] = min(old.get("first", new["first"]), new["first"])
        old["last"] = max(old.get("last", 0), new["last"])
        old["about"] = new["about"] or old.get("about")
        old["examples"] = [*old.get("examples", ()), *new["examples"]][-EXAMPLES:]
    old |= {"back": "" if "last" in new else new["back"]} if "last" in new or "back" in new else {}


def _counted(old: dict[str, Any], amounts: Mapping[str, int]) -> dict[str, Any]:
    return {**old, **{name: old.get(name, 0) + amount for name, amount in amounts.items()}}


def _written(old: dict[str, Any], wrote: Mapping[str, Any]) -> dict[str, Any]:
    written = old.get("written", 0) + wrote["rows"]
    return {"written": written, "rows": written if wrote.get("total") is None else wrote["total"], "at": wrote["at"]}


def _noded(old: dict[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    told = {name: value for name, value in new.items() if name not in ("rows", "seconds", "calls")}
    done = {**old, **told} if new["at"] >= old.get("at", 0) else {**told, **old}
    done["rows"], done["calls"] = old.get("rows", 0) + new["rows"], old.get("calls", 0) + new["calls"]
    if new["calls"]:
        took = new["seconds"] / new["calls"]
        done["seconds"] = round(took if "seconds" not in old else old["seconds"] * 0.8 + took * 0.2, 4)
    done |= {name: old[name] for name in ("real", "heard") if old.get(name)}  # a primeira vez que chegou dado de verdade
    if done.get("hook") and not done.get("heard") and done.get("state", "ok") == "ok":
        done |= {"state": "waiting", "text": QUIET}
    elif done.get("text") == QUIET:
        done |= {"state": "ok", "text": ""}
    return done


def _incided(old: dict[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    done = {**old, **(new.get("about") or {})}
    done["count"], done["waiting"] = old.get("count", 0) + new["count"], max(0, old.get("waiting", 0) + new["waiting"])
    if "last" in new:
        began = old["first"] if old.get("state") == "open" else new["first"]  # o que já tinha fechado começa de novo
        done |= {"first": began, "last": new["last"], "state": "open", "examples": [*old.get("examples", ()), *new["examples"]][-EXAMPLES:]}
    if done["waiting"] == 0 and new.get("solved"):
        done["state"] = "closed"
    elif new.get("back"):  # voltou, e o que veio sem ela continua sem
        done |= {"back": True, "title": new["back"], "text": ""}
    return done
