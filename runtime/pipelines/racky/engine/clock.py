"""O relógio: a cada minuto (live) ou na hora marcada (runs), vê o que já é hora de fazer e o que ficou parado.

Nada daqui precisa acontecer uma vez só: cada horário vira um nome (`shopify@1766570400`, `run@1766570400`), e quem faz confere o nome. Dois relógios, ou
um que repete, não perguntam duas vezes nem abrem duas corridas. Horários perdidos (o Mac fechado, o pipeline pausado) viram um só.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from racky import model
from racky.engine import hold
from racky.engine.kit import DAY
from racky.ports import ABSENT, Conflict

if TYPE_CHECKING:
    from racky.engine.core import Engine

SLOW = 3600         # segundos até desistir de esperar a pergunta anterior e fazer outra
LATE = 600          # um horário com menos que isto não é "perdido", é o de agora
DEAD = 600          # segundos entre uma olhada e outra na fila morta: perguntar o tamanho dela custa uma chamada
DEAD_LETTERS = "dead-letters"  # o incidente delas
OLD = {"raw/": 90 * DAY, "runs/": 90 * DAY, "logs/": 30 * DAY}  # igual às regras de validade das nuvens


class Clock:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit

    def tick(self) -> dict[str, Any]:
        """Uma parte que falha não para as outras. A primeira falha sobe no fim, para o lugar saber."""
        now, paused = self._kit.now(), self._kit.state.get("meta", "paused")
        if paused and not (paused.data.get("until") and paused.data["until"] <= now):
            self._engine.books.settle()
            return {"paused": True}
        if paused:
            hold.unpause(self._kit)
        parts = (self._leftovers, self.signed_in, self._ask, self.runs_due, self._engine.books.settle, self._flush, self._dead, self._tidy)
        wrong = [error for part in parts if (error := self._engine.guard(part))]
        if wrong:
            raise wrong[0]
        return {"paused": False}

    def signed_in(self) -> None:
        """Tudo que esperava por um login que voltou anda de novo, e as corridas paradas no meio também."""
        back = hold.signed_in(self._kit, self._engine.hands)
        for node in self._engine.pipeline.of("destination"):
            if node.connection in back:
                self._engine.flush.wake(node)
        self._engine.runs.mind(back)

    def runs_due(self) -> None:
        """A corrida do horário. Uma que ainda não terminou segura a próxima, que sai logo depois dela."""
        schedule, state, now = self._engine.pipeline.schedule, self._kit.state, self._kit.now()
        if schedule is None:
            return
        doc = state.get("meta", "schedule")
        last = doc.data["slot"] if doc else now - LATE  # a primeira vez de um relógio de nuvem já é na hora marcada
        slots = schedule.slots(last, now)
        if slots and not (doc and self._running(doc.data["run"])):
            missed = len(slots) - (slots[-1] > now - LATE)
            note = f"Missed {missed} time{'' if missed == 1 else 's'}" if missed else ""
            self._keep("meta", "schedule", doc, {"slot": slots[-1], "run": self._engine.runs.start("schedule", note=note, once=f"run@{slots[-1]}")})
        elif doc is None:
            self._keep("meta", "schedule", doc, {"slot": int(now), "run": 0})

    def _running(self, run: int) -> bool:
        return bool(run) and self._engine.runs.read(run)["state"] in ("running", "waiting")

    def _leftovers(self) -> None:
        """Uma mensagem guardada por quem ainda achava que estava pausado."""
        hold.release(self._kit, hold.PAUSED)

    def _ask(self) -> None:
        for node in self._engine.pipeline.of("source"):
            if node.timing:
                self._poll(node, node.timing)

    def _poll(self, node: model.Node, timing: model.Timing) -> None:
        """Manda perguntar a esta fonte, se é hora. A ficha só anda depois da mensagem: morrer no meio pergunta de novo, não deixa de perguntar."""
        state, now = self._kit.state, self._kit.now()
        doc = state.get("source", node.id)
        if doc:
            last = doc.data["slot"]
            slots = timing.slots(last, now)
        else:  # quem pergunta de tempos em tempos já pergunta agora; quem tem hora marcada espera a hora
            last, slots = None, timing.slots(now - timing.every, now) if timing.every else []
        if doc is None and not slots:
            self._keep("source", node.id, doc, {"slot": int(now)})
        if not slots or hold.waiting_sign_in(self._kit, node):
            return
        if last is not None and now < last + max(SLOW, node.timeout):
            before = state.get("slot", f"{node.id}@{last}")
            if doc.data.get("asked") and (before is None or before.data["state"] != "done"):
                return  # a anterior ainda não acabou: perguntar de novo só faria fila
        if len(slots) > 1 and now - last > SLOW:
            self._engine.hands.log(node.id, f"Missed {len(slots) - 1} times, asking once")
        self._kit.queue.send([{"t": "poll", "source": node.id, "slot": str(slots[-1])}])
        self._keep("source", node.id, doc, {"slot": slots[-1], "asked": True})

    def _keep(self, part: str, key: str, doc: Any, data: dict[str, Any]) -> None:
        try:
            self._kit.state.put(part, key, data, expect=doc.version if doc else ABSENT)
        except Conflict:
            pass  # outro relógio fez o mesmo

    def _flush(self) -> None:
        waiting = [node.id for node in self._engine.pipeline.of("destination") if self._engine.flush.waiting(node)]
        if waiting:
            self._kit.queue.send([{"t": "flush", "to": id} for id in waiting])

    def _dead(self) -> None:
        """Mensagens que o lugar desistiu de entregar: o processo morreu com elas na mão vezes demais."""
        now = self._kit.now()
        health = self._kit.state.get("meta", "health")
        looked = health.data.get("looked", 0) if health else 0
        if now >= looked + DEAD:
            looked, waiting = now, self._kit.queue.depth().dead
            known = self._kit.state.get("incident", DEAD_LETTERS)
            if waiting or known and known.data["state"] == "open":
                examples = [{"message": message.body.get("t"), "source": message.body.get("source"), "file": message.body.get("file")}
                            for message in self._kit.queue.dead(5)] if waiting else []
                self._kit.change("incident", DEAD_LETTERS, lambda old: _letters(old, waiting, examples, now))
        self._kit.state.put("meta", "health", {"at": now, "version": self._engine.swap.version, "looked": looked})

    def redrive(self) -> int:
        """Põe as mensagens mortas de volta na fila. Devolve quantas."""
        back = self._kit.queue.redrive(1000)
        self._kit.change("incident", DEAD_LETTERS, lambda old: _letters(old, 0, [], self._kit.now()) if old else None)
        return back

    def _tidy(self) -> None:
        now, state = self._kit.now(), self._kit.state
        state.tidy(now)
        if self._kit.place.name == "mac" and state.get("slot", f"tidy@{int(now // DAY)}") is None:  # nas nuvens a validade é do depósito
            for folder, age in OLD.items():
                self._sweep(folder, now - age)
            state.put("slot", f"tidy@{int(now // DAY)}", {"state": "done"}, ttl=2 * DAY)

    def _sweep(self, folder: str, before: float) -> None:
        after = ""
        while files := self._kit.files.list(folder, after=after):
            self._kit.files.delete([file.key for file in files if file.modified < before])
            after = files[-1].key


def _letters(old: dict[str, Any], waiting: int, examples: list[dict[str, Any]], now: float) -> dict[str, Any]:
    """Este incidente é só do relógio: quantas estão na fila morta agora."""
    about = {"node": "", "kind": "dead", "title": "Some messages were given up", "text": "The program stopped every time it worked on them."}
    if not waiting:
        return {**old, "waiting": 0, "state": "closed"}
    return {**old, **about, "count": max(waiting, old.get("count", 0)), "waiting": waiting, "first": old.get("first", now) if old.get("state") == "open" else now,
            "last": now, "state": "open", "examples": examples}

