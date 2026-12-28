"""O relógio: a cada minuto, nos dois modos, vê o que já é hora de fazer e o que ficou parado.

Nada daqui precisa acontecer uma vez só: cada horário vira um nome (`shopify@1766570400`, `run@1766570400`), e quem faz confere o nome. Dois relógios, ou
um que repete, não perguntam duas vezes nem abrem duas corridas. Horários perdidos (o Mac fechado, o pipeline pausado) viram um só.

Quase todo minuto não tem nada para fazer. Cada olhada inteira deixa em `meta/health` quando precisa ser a próxima (`next`) e que número `meta/now` tinha
(`seen`): enquanto a hora não chega e nada mudou, o relógio lê três fichas e volta, sem abrir o código do pipeline.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from racky import model
from racky.engine import hold
from racky.engine.heal import Heal
from racky.engine.kit import DAY
from racky.ports import ABSENT, Conflict

if TYPE_CHECKING:
    from racky.engine.core import Engine

SLOW = 3600         # segundos até desistir de esperar a pergunta anterior e fazer outra
LATE = 600          # um horário com menos que isto não é "perdido", é o de agora
DEAD = 600          # segundos entre uma olhada e outra na fila morta, e o máximo entre duas olhadas inteiras
DEAD_LETTERS = "dead-letters"  # o incidente delas
OLD = {"raw/": 90 * DAY, "runs/": 90 * DAY, "logs/": 30 * DAY}  # igual às regras de validade das nuvens


class Clock:
    def __init__(self, engine: Engine):
        self._engine, self._kit, self._heal = engine, engine.kit, Heal(engine)

    def tick(self) -> dict[str, Any]:
        """Uma parte que falha não para as outras. A primeira falha sobe no fim, para o lugar saber."""
        seen, health = self._idle()
        if seen is None:
            return {"idle": True}
        self._engine.swap.look(now=True)
        with self._engine.doing() as told:
            paused, soon, wrong = self._look(health)
        if told.now == seen + 1:  # mudou só o que nós mudamos. Se alguém mudou outra coisa no meio, a próxima olhada também é inteira
            seen = told.now
        now = self._kit.now()
        self._kit.state.put("meta", "health", {**health, "at": now, "version": self._engine.swap.version, "seen": seen,
                                               "next": 0 if wrong else min(soon, now + DEAD)})
        if wrong:
            raise wrong[0]
        return {"paused": paused}

    def _idle(self) -> tuple[int | None, dict[str, Any]]:
        """O número de `meta/now`, ou None quando não há nada para fazer; e o que a última olhada anotou."""
        code, health, moved = (self._kit.state.get("meta", name) for name in ("code", "health", "now"))
        known, seen = health.data if health else {}, moved.data["n"] if moved else 0
        version = code.data["version"] if code else self._engine.swap.version
        if (known.get("version"), known.get("seen")) == (version, seen) and self._kit.ahead(known["next"]):
            return None, known
        return seen, {name: value for name, value in known.items() if name != "looked" or value <= self._kit.now()}

    def _look(self, health: dict[str, Any]) -> tuple[bool, float, list[Exception]]:
        """Tudo que o relógio faz. Devolve se está pausado, quando olhar de novo e o que deu errado."""
        doc, now = self._kit.state.get("meta", "paused"), self._kit.now()
        if doc and not hold.over(doc.data, now):
            self._engine.books.settle()
            fixing: list[float | None] = []                     # um conserto que já começou termina, e fica esperando a pessoa
            error = self._engine.guard(lambda: fixing.append(self._heal.mind(health, paused=True)))
            return True, min((at for at in fixing if at is not None), default=doc.data.get("until") or math.inf), [error] if error else []
        if doc:
            hold.unpause(self._kit)
        # Cada parte devolve quando precisa ser olhada de novo; None quando só uma mudança traz algo para ela
        parts = (self._leftovers, self.signed_in, self._ask, self.runs_due, lambda: self._engine.alerts.mind(health), self._settle, self._flush,
                 lambda: self._engine.dates.mind(health),
                 lambda: self._engine.hooks.mind(health), lambda: self._dead(health), self._tidy, lambda: self._heal.mind(health))
        soon: list[float | None] = []
        wrong = [error for part in parts if (error := self._engine.guard(lambda: soon.append(part())))]
        return False, min((at for at in soon if at is not None), default=math.inf), wrong

    def signed_in(self) -> float | None:
        """Tudo que esperava por um login que voltou anda de novo, e as corridas paradas no meio também."""
        back, waiting = hold.signed_in(self._kit, self._engine.hands)
        for node in self._engine.pipeline.of("destination"):
            if node.connection in back:
                self._engine.flush.wake(node)
        soon = self._engine.runs.mind(back)
        return 0 if waiting else soon

    def runs_due(self) -> float | None:
        """A corrida do horário. Uma que ainda não terminou segura a próxima, que sai logo depois dela."""
        schedule, state, now = self._engine.pipeline.schedule, self._kit.state, self._kit.now()
        if schedule is None:
            return None
        doc = state.get("meta", "schedule")
        last = doc.data["slot"] if doc else now - LATE  # a primeira vez de um relógio de nuvem já é na hora marcada
        back = last > now + LATE  # a data do Mac estava adiantada e voltou: conta daqui em diante
        slots = schedule.slots(last, now)
        if slots and not (doc and self._running(doc.data["run"])):
            missed = len(slots) - (slots[-1] > now - LATE)
            note = f"Missed {missed} time{'' if missed == 1 else 's'}" if missed else ""
            run = self._engine.runs.start("schedule", note=note, once=f"run@{slots[-1]}", day=self._kit.day(slots[-1]))
            self._keep("meta", "schedule", doc, {"slot": slots[-1], "run": run})
        elif slots:
            return 0
        elif doc is None or back:
            self._keep("meta", "schedule", doc, {"slot": int(now), "run": doc.data["run"] if doc else 0})
        return schedule.next(now)

    def _running(self, run: int) -> bool:
        return bool(run) and self._engine.runs.going(run)

    def _leftovers(self) -> None:
        """Uma mensagem guardada por quem ainda achava que estava pausado."""
        hold.release(self._kit, hold.PAUSED)

    def _ask(self) -> float | None:
        return min((self._poll(node, node.timing) for node in self._engine.pipeline.of("source") if node.timing), default=None)

    def _poll(self, node: model.Node, timing: model.Timing) -> float:
        """Manda perguntar a esta fonte, se é hora. A ficha só anda depois da mensagem: morrer no meio pergunta de novo, não deixa de perguntar."""
        state, now = self._kit.state, self._kit.now()
        doc = state.get("source", node.id)
        if doc and doc.data["slot"] <= now + LATE:  # mais que isto é a data do Mac, que estava adiantada e voltou
            last = doc.data["slot"]
            slots = timing.slots(last, now)
        else:  # quem pergunta de tempos em tempos já pergunta agora; quem tem hora marcada espera a hora
            last, slots = None, timing.slots(now - timing.every, now) if timing.every else []
        if last is None and not slots:
            self._keep("source", node.id, doc, {"slot": int(now)})
        if not slots:
            return timing.next(now)
        if hold.waiting_sign_in(self._kit, node):
            return 0
        if last is not None and now < last + max(SLOW, node.timeout):
            before = state.get("slot", f"{node.id}@{last}")
            if doc.data.get("asked") and (before is None or before.data["state"] != "done"):
                return 0  # a anterior ainda não acabou: perguntar de novo só faria fila
        if len(slots) > 1 and now - last > SLOW:
            self._engine.hands.log(node.id, f"Missed {len(slots) - 1} times, asking once")
        self._kit.queue.send([{"t": "poll", "source": node.id, "slot": str(slots[-1])}])
        self._keep("source", node.id, doc, {"slot": slots[-1], "asked": True})
        return timing.next(now)

    def _keep(self, part: str, key: str, doc: Any, data: dict[str, Any]) -> None:
        try:
            self._kit.state.put(part, key, data, expect=doc.version if doc else ABSENT)
        except Conflict:
            pass  # outro relógio fez o mesmo

    def _settle(self) -> float | None:
        self._engine.books.settle()
        return 0 if self._engine.books.waiting() else None

    def _flush(self) -> float | None:
        waits = {node.id: self._engine.flush.due(node) for node in self._engine.pipeline.of("destination")}
        ready = [id for id, at in waits.items() if at is not None and not self._kit.ahead(at)]
        if ready:
            self._kit.queue.send([{"t": "flush", "to": id} for id in ready])
        return min((at for at in waits.values() if at is not None), default=None)

    def _dead(self, health: dict[str, Any]) -> float:
        """Mensagens que o lugar desistiu de entregar: o processo morreu com elas na mão vezes demais."""
        now = self._kit.now()
        if now >= health.get("looked", 0) + DEAD:
            waiting = self._kit.queue.depth().dead
            known = self._kit.state.get("incident", DEAD_LETTERS)
            if waiting or known and known.data["state"] == "open":
                examples = [{"message": message.body.get("t"), "source": message.body.get("source"), "file": message.body.get("file")}
                            for message in self._kit.queue.dead(5)] if waiting else []
                self._kit.change("incident", DEAD_LETTERS, lambda old: _letters(old, waiting, examples, now))
            health["looked"] = now
        return health["looked"] + DEAD

    def redrive(self) -> int:
        """Põe as mensagens mortas de volta na fila. Devolve quantas."""
        back = self._kit.queue.redrive(1000)
        self._kit.change("incident", DEAD_LETTERS, lambda old: _letters(old, 0, [], self._kit.now()) if old else None)
        return back

    def _tidy(self) -> None:
        now, state = self._kit.now(), self._kit.state
        state.tidy(now)
        if state.get("slot", f"tidy@{int(now // DAY)}") is None:
            self._engine.keep.tidy()
            for folder, age in OLD.items() if self._kit.place.name == "mac" else ():  # nas nuvens a validade destes é do depósito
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
