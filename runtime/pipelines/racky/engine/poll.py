"""Pergunta a um app o que há de novo e guarda o que veio, página por página.

Cada página vira um arquivo em `raw/`, depois uma mensagem `rows`, e só então o cursor anda. Morrer no meio faz a mesma página vir de novo, e
`known:` descarta o que já passou: pode repetir, nunca falta. Uma página igualzinha à da vez passada (uma planilha que ninguém mexeu) nem vira mensagem.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from racky import model, values
from racky.engine import hold, trace
from racky.engine.books import Tally
from racky.engine.desk import Batch, Task
from racky.engine.hands import DEATHS, Trouble, crashed, hurried
from racky.engine.kit import GRACE, day, digest
from racky.engine.live import WAITS
from racky.ports import ABSENT, Message

if TYPE_CHECKING:
    from racky.engine.core import Engine

PAGES = 200  # páginas de que se guarda o resumo
BUSY = 60    # segundos até tentar de novo quando a mesma fonte ainda está sendo lida


class Poll:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit

    def task(self, message: Message) -> Task:
        return Task(message, "slot", f"{message.body['source']}@{message.body['slot']}")

    def work(self, node: model.Node, message: Message, deadline: float) -> None:
        engine, task = self._engine, self.task(message)
        if engine.away.sent(node, message, task.id, lambda dead: engine.desk.due(task, dead)):
            return
        batch = engine.desk.open(deadline)
        task = engine.live.take(task, batch)
        if task is None:
            return
        with engine.desk.care(batch, [task]):
            tally = Tally(day(self._kit.now()))
            if not hold.waiting_sign_in(self._kit, node):  # sem login não adianta: quando a pessoa entrar, o relógio pergunta de novo
                turn = engine.turns.begin(f"poll:{node.id}", lambda _: [message.body["slot"]], deadline + GRACE)
                if turn is None:
                    task.again_in(BUSY, tries=task.tries)
                else:
                    with engine.turns.care(turn):
                        self._read(node, task, batch, tally, min(deadline, self._kit.now() + node.timeout))
                    engine.turns.end(turn)
            engine.desk.close(batch, [task], tally.data)

    def _read(self, node: model.Node, task: Task, batch: Batch, tally: Tally, deadline: float) -> None:
        """Lê até o fim, ou até o tempo acabar. `Conflict` sobe: outro processo assumiu esta fonte, e o que já foi guardado vale para ele."""
        doc = self._kit.state.get("cursor", node.id)
        kept, version = (doc.data, doc.version) if doc else ({}, ABSENT)
        begun = before = self._kit.now()
        started, marks, old, first = time.monotonic(), [], kept.get("pages") or [], kept.get("cursor")
        try:
            if task.deaths >= DEATHS:
                raise crashed()
            for page in self._engine.hands.pages(node, deadline, cursor=kept.get("cursor"), attempt=task.tries + 1):
                lines = trace.rows_of(page)
                marks.append(digest(values.dumps(lines)) if lines else "")
                if lines and marks[-1:] != old[len(marks) - 1:len(marks)]:
                    self._keep(node, f"{batch.id}.{len(marks)}", before, page)
                kept = {**kept, "cursor": page["cursor"], "at": self._kit.now()}
                version = self._kit.state.put("cursor", node.id, kept, expect=version)
                before = self._kit.now()
            if marks[:PAGES] != old:
                self._kit.state.put("cursor", node.id, {**kept, "pages": marks[:PAGES], "at": self._kit.now()}, expect=version)
        except Trouble as trouble:
            return self._failed(node, task, trouble, tally)
        now = self._kit.now()
        if hurried(begun, deadline, now) and kept.get("cursor") != first:  # sem cursor, perguntar de novo só traria o mesmo começo
            base, _, part = task.message.body["slot"].partition(".")
            task.send.append({"t": "poll", "source": node.id, "slot": f"{base}.{int(part or 0) + 1}"})
        tally.node(node.id, now, seconds=time.monotonic() - started, state="ok", text="", incident=None)

    def _keep(self, node: model.Node, name: str, at: float, page: dict[str, Any]) -> None:
        now = self._kit.now()
        names = (f"raw/{node.id}/{day(now)}/{name}.{part}.jsonl" for part in range(10 ** 6))
        self._kit.queue.send([{"t": "rows", "source": node.id, "file": file, "got": now} for file in trace.page(self._kit, node, names, at, page)])

    def _failed(self, node: model.Node, task: Task, trouble: Trouble, tally: Tally) -> None:
        now = self._kit.now()
        self._engine.hands.log(node.id, trouble.text, "error")
        if trouble.kind == "retry" and task.tries < len(WAITS):
            task.again_in(max(trouble.after or 0, WAITS[task.tries]), tries=task.tries + 1)
            tally.node(node.id, now, calls=0, state="waiting", text=f"{node.title} is not answering")
            return
        incident, about = hold.about(node, trouble)
        tally.incident(incident, now, about)
        if trouble.kind == "sign_in":
            hold.needs_sign_in(self._kit, node)
        tally.node(node.id, now, calls=0, state="needs_sign_in" if trouble.kind == "sign_in" else "problem", text=about["title"], incident=incident)
