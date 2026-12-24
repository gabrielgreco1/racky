"""Trabalha o que chegou: um lote de eventos (ou páginas) de uma fonte passa pelos nós e chega à porta dos destinos.

Um lote é: `claim` de cada tarefa, `Intake` lê e limpa, `Walk` leva pelos nós, `Landing` deixa na porta dos destinos, e `close`. Tudo antes do
`close` pode ser refeito sem mudar o resultado, e é o `close` que decide como cada tarefa terminou: pronta, para tentar de novo, ou segurada num
incidente. Num pipeline de corridas não há caminho a fazer aqui: o que chegou espera pela próxima (`Runs.expect`).
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from racky import clean, model, values
from racky.engine import desk, hold, trace
from racky.engine.books import Tally
from racky.engine.desk import Batch, Task
from racky.engine.door import WebRequest
from racky.engine.hands import Trouble
from racky.engine.intake import Came, Intake, Unit, passes
from racky.engine.kit import DAY, digest
from racky.engine.walk import Walk
from racky.ports import Message, newest_first_key, safe_key

if TYPE_CHECKING:
    from racky.engine.core import Engine

WAITS = (30, 60, 120, 240, 480, 900, 900)  # segundos entre uma tentativa e outra; a oitava que falha segura
_HOLE = re.compile(r"\{([a-z_][a-z0-9_]*)(?::([a-z]+))?\}")


class Live:
    def __init__(self, engine: Engine):
        self._engine = engine

    def task(self, message: Message) -> Task:
        body = message.body
        part = f"seen:{body['source']}"
        if body["t"] == "event":
            return Task(message, part, safe_key(body["id"]), body["n"])
        return Task(message, part, safe_key(body.get("id") or body["file"]), again="held" in body)  # o que ficou segurado já andou uma parte

    def work(self, source: model.Node, tasks: list[Task], deadline: float) -> set[str]:
        """Faz as tarefas de uma fonte juntas. Devolve os destinos que ficaram com linhas para descarregar."""
        batch = self._engine.desk.open(deadline)
        mine = [task for task in self._engine.kit.each(lambda task: self.take(task, batch), tasks) if task]
        if not mine:
            return set()
        with self._engine.desk.care(batch, mine):
            return self._work(source, mine, batch, deadline)

    def _work(self, source: model.Node, mine: list[Task], batch: Batch, deadline: float) -> set[str]:
        engine, started = self._engine, time.monotonic()
        tally = Tally(engine.kit.day())
        there = [task for task in mine if not task.repeat]
        intake = Intake(engine, source, tally, deadline)
        opened = intake.open(there)
        if source.kind == "source":
            opened = intake.unseen(opened)
        units = {id(task): some for task, (some, _) in zip(there, opened)}
        rows = [row for _, some in opened for row in some]
        waits = source.kind == "source" and engine.pipeline.mode == "runs"
        if source.keep and not waits:
            intake.keep(rows)
        rows = [row for row in rows if not row.units[0].trouble and passes(source, row.data)]
        if waits:
            engine.runs.expect(source, rows)
        else:
            walk = Walk(engine, source, rows, tally, deadline)
            walk.run()
            tally.data["staged"] = sorted(engine.landing.deliver(batch, walk))
        for task in mine:
            if task.repeat:
                tally.count("repeated")
            else:
                self._end(task, batch, source, units[id(task)], tally, time.monotonic() - started)
        fine = [unit for some in units.values() for unit in some if not unit.trouble]
        more: dict[str, Any] = {"changes": intake.changes} if intake.changes else {}
        if source.kind == "source" and fine:
            more["real"] = engine.now()
        if any(task.message.body["t"] == "event" for task in there):
            more |= {"door": "", "heard": engine.now()}  # aviso aceito e trabalhado: o app conhece o endereço, e a prova de onde ele veio funciona
        tally.node(source.id, engine.now(), rows=sum(len(unit.came) for unit in fine), seconds=time.monotonic() - started, calls=len(there), **more)
        return set(tally.data["staged"]) if engine.desk.close(batch, mine, tally.data) else set()

    def take(self, task: Task, batch: Batch) -> Task | None:
        """A tarefa, se for nossa. O resto é respondido aqui mesmo."""
        said = self._engine.desk.claim(task, batch)
        if said == desk.REPEATED:
            task = desk.repeated(task)
            said = self._engine.desk.claim(task, batch)
        if said == desk.MINE:
            return task
        task.wait = max(1.0, task.until - self._engine.now() + 1) if said == desk.BUSY else None
        self._engine.desk.answer(task)
        return None

    def _end(self, task: Task, batch: Batch, source: model.Node, units: list[Unit], tally: Tally, took: float) -> None:
        """Como a tarefa terminou. Uma linha que falhou não muda o fim das outras."""
        body = task.message.body
        whole = body["file"].endswith(".json")  # um aviso; uma página é `.jsonl`
        if units and all(unit.later for unit in units):  # com o tempo todo, nem uma linha coube: repetir igual seria para sempre
            for unit in units:
                unit.fail(unit.later, _slow(unit.later))
                unit.later = None
        again = [unit for unit in units if unit.later or unit.trouble and unit.trouble.kind == "retry" and task.tries < len(WAITS)]
        held = [unit for unit in units if unit.trouble and unit not in again]
        if source.kind == "source" and not body.get("counted"):
            fine = [unit for unit in units if not unit.trouble and not unit.later]
            tally.count("rows", sum(len(unit.came) for unit in fine))
            tally.count("ignored", whole and not units)
            if task.first and "held" not in body:
                tally.count("events", 1 if whole else len(units))
        if "held" in body:
            incident, key = body["held"]
            task.drop.append({"part": f"held:{incident}", "key": key})
            if task.first:
                tally.freed(incident, body["rows"])
                tally.count("held", -body["rows"])
        if held:
            self._hold(task, batch, source, held, tally)
        if again:
            asked = [unit.trouble.after or 0 for unit in again if unit.trouble]
            lines = [unit.line for unit in again if unit.line is not None]
            task.again_in(max(WAITS[task.tries], *asked) if asked else 0, tries=task.tries + bool(asked), left=lines or None)
        if source.kind == "source" and (units or whole):
            state = "held" if held else "waiting" if again else "ok" if units else "ignored"
            task.feed = self._feed(task, source, units, state, took) if "held" not in body else self._repaired(body, state)

    def _hold(self, task: Task, batch: Batch, source: model.Node, held: list[Unit], tally: Tally) -> None:
        now, body = self._engine.now(), task.message.body
        groups: dict[str, list[Unit]] = {}
        for unit in held:
            assert unit.node and unit.trouble
            incident, about = hold.about(unit.node, unit.trouble)
            if unit.trouble.kind == "sign_in":
                hold.needs_sign_in(self._engine.kit, unit.node)
            sample = {"source": source.id, "file": body["file"], "line": unit.line, "why": unit.trouble.text[:500], "at": now, "row": hold.example(unit.data)}
            tally.incident(incident, now, about, held=1, example=sample)
            groups.setdefault(incident, []).append(unit)
        tally.count("held", len(held))
        name = body["held"][1] if "held" in body else task.id
        key = safe_key(f"{name}.{task.tries}" if task.tries else name)  # o que falhar numa outra tentativa é outra ficha
        for incident, units in groups.items():
            lines = [unit.line for unit in units if unit.line is not None]
            task.put.append({"part": f"held:{incident}", "key": key, "doc": {
                "source": source.id, "file": body["file"], "only": lines or None, "rows": len(units), "at": now, "why": units[0].trouble.text[:500],
                "id": safe_key(f"{key}!{batch.id}"), "counted": body.get("counted", False),
                "feed": body.get("feed") or _place(source, task, now)}})

    def _feed(self, task: Task, source: model.Node, units: list[Unit], state: str, took: float) -> dict[str, Any]:
        body = task.message.body
        rows = [one for unit in units for one in unit.came]
        kind, now = body.get("type") or (rows[0].table if rows else ""), self._engine.now()
        return {"key": _place(source, task, now), "doc": {
            "source": source.id, "type": kind, "text": self.say(source, kind, rows), "at": body.get("got") or now, "took": round(took, 3), "state": state,
            "rows": len(rows), "file": body["file"], "trace": trace.key(body["file"])}}

    def _repaired(self, body: Mapping[str, Any], state: str) -> dict[str, Any] | None:
        """O que estava segurado passou de novo: é o mesmo evento da faixa, que muda de estado."""
        doc = self._engine.kit.state.get("feed", body["feed"]) if body.get("feed") else None
        return {"key": doc.key, "doc": {**doc.data, "state": state}} if doc else None

    def rehearse(self, source: model.Node, sample: Mapping[str, Any]) -> dict[str, Any]:
        """Um exemplo pelo caminho inteiro. `sample`: {"headers", "body"} de um aviso, ou {tabela: [itens]} do que uma busca traz."""
        engine, started = self._engine, time.monotonic()
        asked = WebRequest("POST", f"/in/{source.id}", sample.get("query") or {}, sample.get("headers") or {}, values.dumps(sample.get("body")).encode())
        event = {**engine.door.event(source, asked), "test": True, **({} if "body" in sample else {"tables": dict(sample)})}
        task, tally, deadline = Task(Message("", event), f"seen:{source.id}", safe_key(event["id"])), Tally(engine.kit.day()), engine.now() + source.timeout
        intake = Intake(engine, source, tally, deadline)
        units, rows = intake.open([task])[0]
        walk = Walk(engine, source, [row for row in rows if passes(source, row.data)], tally, deadline, dry=True)
        walk.run()
        wrong = next((unit for unit in units if unit.trouble), None)
        feed = self._feed(task, source, units, "held" if wrong else "ok" if units else "ignored", time.monotonic() - started)
        engine.kit.state.put("feed", feed["key"], {**feed["doc"], "test": True}, ttl=DAY)
        return {"rows": {id: values.plain([row.data for row in rows]) for id, rows in walk.out.items()}, "changes": intake.changes,
                "trouble": hold.about(wrong.node, wrong.trouble)[1] if wrong and wrong.node and wrong.trouble else None}

    def say(self, source: model.Node, kind: str, rows: list[Came]) -> str:
        """A frase da faixa ao vivo: `says` do conector para um evento, a quantidade para uma página."""
        if len(rows) != 1:
            return f"{len(rows)} rows" if rows else kind
        table, row, _ = rows[0]
        says = self._engine.pipeline.connectors[source.connector or ""].says
        template = says.get(kind) or says.get(table)
        if not template:
            return kind if kind != table else "1 row"
        return _HOLE.sub(lambda hole: clean.show(row.get(hole[1]), hole[2]), template)[:200]


def _place(source: model.Node, task: Task, now: float) -> str:
    """O lugar de um evento na faixa: refazer a tarefa cai no mesmo."""
    return newest_first_key(task.message.body.get("got") or now, digest(source.id, task.id))


def _slow(node: model.Node) -> Trouble:
    return Trouble("retry", "There was not enough time for this. Make the step faster, or let it do less.", title=f"{node.title} takes too long")
