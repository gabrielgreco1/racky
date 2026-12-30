"""Trabalha o que chegou: um lote de eventos (ou páginas) de uma fonte passa pelos nós e chega à porta dos destinos.

Um lote é: `claim` de cada tarefa, `Intake` lê e limpa, `Walk` leva pelos nós, `Landing` deixa na porta dos destinos, e `close`. Tudo antes do
`close` pode ser refeito sem mudar o resultado, e é o `close` que decide como cada tarefa terminou: pronta, para tentar de novo, ou segurada num
incidente. Num pipeline de corridas não há caminho a fazer aqui: o que chegou espera pela próxima (`Runs.expect`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from racky import model, values
from racky.engine import desk, hold, trace
from racky.engine.books import Tally
from racky.engine.dates import Woken
from racky.engine.desk import Batch, Task
from racky.engine.hands import Trouble
from racky.engine.intake import Came, Intake, Unit, joined, named, passes
from racky.engine.kit import digest
from racky.engine.walk import Walk
from racky.engine.worker import fill
from racky.ports import Message, newest_first_key, safe_key

if TYPE_CHECKING:
    from racky.engine.core import Engine

WAITS = (30, 60, 120, 240, 480, 900, 900)  # segundos entre uma tentativa e outra; a oitava que falha segura
NAMES = 10  # linhas de uma página que a ficha do que espera sabe chamar pelo nome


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
        near = {task.nonce: task.message.body for task in tasks if "body" in task.message.body}
        mine = [task for task in self._engine.kit.each(lambda task: self.take(task, batch, near), tasks) if task]
        if not mine:
            return set()
        with self._engine.desk.care(batch, mine):
            return self._work(source, mine, batch, deadline)

    def _work(self, source: model.Node, mine: list[Task], batch: Batch, deadline: float) -> set[str]:
        engine, started = self._engine, time.monotonic()
        tally = Tally(engine.kit.day())
        there = [task for task in mine if not task.repeat]
        woken = Woken(engine, source) if source.code else None      # não é uma fonte: é um passo que pediu linhas de volta
        intake = woken or Intake(engine, source, tally, deadline)
        opened = intake.open(there)
        if intake.short and engine.swap.old():
            return self._anew(mine, batch)
        came = opened
        if isinstance(intake, Intake) and source.kind == "source":
            opened = intake.unseen(opened)
        units = {id(task): some for task, (some, _) in zip(there, opened)}
        rows = [row for _, some in opened for row in some]
        new = {id(row) for row in rows}
        fill = [row for task, (_, some) in zip(there, came) for row in some if source.keep and task.message.body.get("fill") and id(row) not in new]
        waits = source.kind == "source" and engine.pipeline.mode == "runs"
        if isinstance(intake, Intake) and source.keep and not waits:
            intake.keep([*fill, *rows])  # `fill`: o que já passou antes de a fonte ter `keep` só entra na tabela guardada
        rows, out = [row for row in rows if not row.units[0].trouble and (woken or passes(source, row.data))], {}
        if waits:
            engine.runs.expect(source, rows)
        else:
            walk = woken.walk(rows, tally, deadline) if woken else Walk(engine, source, rows, tally, deadline)
            walk.run()
            tally.data["staged"], out = sorted(engine.landing.deliver(batch, walk)), walk.out
            engine.dates.note(walk)
        if any(unit.trouble for some in units.values() for unit in some) and engine.swap.old():
            return self._anew(mine, batch)
        for task in mine:
            if task.repeat:
                tally.count("repeated")
            else:
                self._end(task, batch, source, units[id(task)], tally, time.monotonic() - started)
        fine = [unit for some in units.values() for unit in some if not unit.trouble]
        engine.newer.passed(source, [unit for unit in fine if not unit.later], out)
        more: dict[str, Any] = {"changes": intake.changes} if intake.changes else {}
        if source.kind == "source" and fine:
            more["real"] = engine.now()
        if any(task.message.body["t"] == "event" for task in there):
            more |= {"door": "", "heard": engine.now()}  # aviso aceito e trabalhado: o app conhece o endereço, e a prova de onde ele veio funciona
        rows = sum(len(unit.came) for unit in fine if not unit.task.message.body.get("probe"))
        if not woken:   # o passo já se contou no caminho
            tally.node(source.id, engine.now(), rows=rows, seconds=time.monotonic() - started, calls=len(there), **more)
        return set(tally.data["staged"]) if engine.desk.close(batch, mine, tally.data) else set()

    def _anew(self, mine: list[Task], batch: Batch) -> set[str]:
        """Um conserto entrou enquanto este lote andava com o código velho, que não leu tudo ou errou. Quem solta o que esperava pelo conserto já passou, e isto
        ficaria para trás: nada conta, e tudo anda de novo já, com o código de agora."""
        tally = Tally(self._engine.kit.day())
        for task in mine:
            task.put, task.send = [], []
            if task.repeat:
                tally.count("repeated")
            else:
                task.again_in(0, tries=task.tries, left=task.left)
                task.then["first"] = task.first
        self._engine.desk.close(batch, mine, tally.data)
        return set()

    def take(self, task: Task, batch: Batch, near: Mapping[str, dict[str, Any]] = {}) -> Task | None:
        """A tarefa, se for nossa. O resto é respondido aqui mesmo. `near`: os avisos que vieram junto com ela."""
        said = self._engine.desk.claim(task, batch)
        if said == desk.REPEATED:
            other = self._other(task, near.get(task.before["nonce"]), batch.until)
            if other is None:
                task.until, said = self._engine.now() + 5, desk.BUSY
            elif other is not task:
                task, said = other, self._engine.desk.claim(other, batch)
        if said == desk.REPEATED:
            task = desk.repeated(task)
            said = self._engine.desk.claim(task, batch)
        if said == desk.MINE:
            return task
        task.wait = max(1.0, task.until - self._engine.now() + 1) if said == desk.BUSY else None
        self._engine.desk.answer(task)
        return None

    def _other(self, task: Task, first: dict[str, Any] | None, until: float) -> Task | None:
        """Este id já veio. Disse a mesma coisa? Então é a mesma tarefa: o app mandou de novo. Se as linhas são outras (o id escolhido é o do pedido, e não o do
        aviso), é outro aviso, com um nome que sai do que ele diz. None: o primeiro ainda nem foi guardado, e só depois dá para saber."""
        body = task.message.body
        first, this = (one if one and "body" in one else self._saved(file) for one, file in ((first, task.before.get("file")), (body, body["file"])))
        if first is None and "file" in task.before and task.before["state"] != "done":
            return None
        if not first or not this or _said(first) == _said(this):
            return task
        intake = Intake(self._engine, self._engine.pipeline.node(body["source"]), Tally(""), until)
        with contextlib.suppress(Trouble):  # quem não dá para ler fica segurado com o motivo, como qualquer aviso
            if intake.brings(first) == intake.brings(this):
                return task
        mark, (path, _, kind) = digest(_said(this)), body["file"].rpartition(".")
        name = f"{body['id']}~{mark}"
        message = dataclasses.replace(task.message, body={**body, "body": this["body"], "id": name, "file": f"{path}.{mark}.{kind}"})
        return Task(message, task.part, safe_key(name), task.nonce)

    def _saved(self, file: str | None) -> dict[str, Any] | None:
        kept = self._engine.kit.files.get(file) if file else None
        return json.loads(kept) if kept else None

    def _end(self, task: Task, batch: Batch, source: model.Node, units: list[Unit], tally: Tally, took: float) -> None:
        """Como a tarefa terminou. Uma linha que falhou não muda o fim das outras."""
        body = task.message.body
        whole = body["file"].endswith(".json")  # um aviso; uma página é `.jsonl`
        if units and all(unit.later for unit in units):  # com o tempo todo, nem uma linha coube: repetir igual seria para sempre
            for unit in units:
                unit.fail(unit.later, slow(unit.later))
                unit.later = None
        again = [unit for unit in units if unit.later or unit.trouble and unit.trouble.kind == "retry" and task.tries < len(WAITS)]
        if again:
            asked = [unit.trouble.after or 0 for unit in again if unit.trouble]
            lines = [unit.line for unit in again if unit.line is not None]
            task.again_in(max(WAITS[task.tries], *asked) if asked else 0, tries=task.tries + bool(asked), left=lines or None)
        if body.get("probe"):  # só para saber se ela chega às tabelas (`newer.py`): quem conta, segura e mostra é a tarefa que a trouxe
            return
        if task.again:
            self._engine.newer.back(source, units)
        fine = [unit for unit in units if not unit.trouble and not unit.later]
        held = self._hold(task, batch, source, [unit for unit in units if unit.trouble and unit not in again], tally)
        if source.kind == "source" and not body.get("counted"):
            tally.count("rows", sum(len(unit.came) for unit in fine))
            tally.count("ignored", whole and not units)
            if task.first and "held" not in body:
                tally.count("events", 1 if whole else len(units))
        if "held" in body:
            incident, key = body["held"]
            task.drop.append({"part": f"held:{incident}", "key": key})
            if task.first:
                many = hold.many(task)
                tally.freed(incident, many)
                tally.count("held", -many)
        if source.kind == "source" and (units or whole):
            state = "held" if held else "waiting" if again else "ok" if fine else "ignored"
            task.feed = self._feed(task, source, units, state, took) if "held" not in body else self._repaired(body, state)

    def _hold(self, task: Task, batch: Batch, source: model.Node, held: list[Unit], tally: Tally) -> list[Unit]:
        """Guarda o que não passou, e devolve o que ficou esperando: uma versão velha de um registro que já espera mais novo não precisa."""
        now, body = self._engine.now(), task.message.body
        name = body["held"][1] if "held" in body else task.id
        key = safe_key(f"{name}.{task.tries}" if task.tries else name)  # o que falhar numa outra tentativa é outra ficha
        abouts = {id(unit): hold.about(unit.node, unit.trouble) for unit in held}
        late = self._engine.newer.held(source, [(unit, abouts[id(unit)][0]) for unit in held], key, batch.id)
        tally.count("ignored", 0 if body.get("counted") else len(late))
        held = [unit for unit in held if unit not in late]
        groups: dict[str, list[Unit]] = {}
        for unit in held:
            incident, about = abouts[id(unit)]
            if unit.trouble.kind == "sign_in":
                hold.needs_sign_in(self._engine.kit, unit.node)
            sample = {"source": source.id, "file": body["file"], "line": unit.line, "why": unit.trouble.text[:500], "at": now, "row": hold.example(unit.data)}
            tally.incident(incident, now, about, held=1, example=sample)
            groups.setdefault(incident, []).append(unit)
        tally.count("held", len(held))
        for incident, units in groups.items():
            lines, names = [unit.line for unit in units if unit.line is not None], [(unit.line, self._name(source, unit)) for unit in units[:NAMES]]
            who = {"only": lines, "names": names} if lines else {"only": None, "records": list(units[0].records or ())}
            task.put.append({"part": f"held:{incident}", "key": key, "doc": {
                "source": source.id, "file": body["file"], **who, "rows": len(units), "at": now, "why": units[0].trouble.text[:500],
                "id": safe_key(f"{key}!{incident}.{batch.id}"), "batch": batch.id, "counted": body.get("counted", False), "title": joined([name for _, name in names], len(units)),
                "feed": body.get("feed") or _place(source, task, now)}})
        return held

    def _feed(self, task: Task, source: model.Node, units: list[Unit], state: str, took: float) -> dict[str, Any]:
        body = task.message.body
        rows = [one for unit in units if not unit.read for one in unit.came] or [unit.read for unit in units if unit.read]
        kind, now = body.get("type") or (rows[0].table if rows else ""), self._engine.now()
        return {"key": _place(source, task, now), "doc": {
            "source": source.id, "type": kind, "text": self.say(source, kind, rows), "at": body.get("got") or now, "took": round(took, 3), "state": state,
            "rows": len(rows), "file": body["file"], "trace": trace.key(body["file"])}}

    def _repaired(self, body: Mapping[str, Any], state: str) -> dict[str, Any] | None:
        """O que estava segurado passou de novo: é o mesmo evento da faixa, que muda de estado."""
        doc = self._engine.kit.state.get("feed", body["feed"]) if body.get("feed") else None
        return {"key": doc.key, "doc": {**doc.data, "state": state}} if doc else None

    def say(self, source: model.Node, kind: str, rows: list[Came]) -> str:
        """A frase da faixa ao vivo: `says` do conector para um evento, a quantidade para uma página."""
        if len(rows) != 1:
            return f"{len(rows)} rows" if rows else kind
        table, row, _ = rows[0]
        connector = self._engine.pipeline.connectors[source.connector or ""]
        template = connector.says.get(kind) or connector.says.get(table)
        if template:
            return fill(template, row).rstrip(" ,;:")[:200]     # o que falta no fim da frase não deixa a vírgula dele
        return kind if kind != table else named(connector, rows[0]) or "1 row"

    def _name(self, source: model.Node, unit: Unit) -> str:
        """Quem ficou esperando: "Order 5931"."""
        one = unit.read or next(iter(unit.came), None)
        return named(self._engine.pipeline.connectors[source.connector or ""], one) if one and source.connector else ""


def _place(source: model.Node, task: Task, now: float) -> str:
    """O lugar de um evento na faixa: refazer a tarefa cai no mesmo."""
    return newest_first_key(task.message.body.get("got") or now, digest(source.id, task.id))


def slow(node: model.Node) -> Trouble:
    return Trouble("retry", "There was not enough time for this. Make the step faster, or let it do less.", title=f"{node.title} takes too long")


def _said(event: Mapping[str, Any]) -> str:
    return values.dumps([event["type"], event["query"], event["body"]])
