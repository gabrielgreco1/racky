"""Pergunta a um app o que há de novo e guarda o que veio, página por página.

Cada página vira um arquivo em `raw/`, depois uma mensagem `rows`, e só então o cursor anda. Morrer no meio faz a mesma página vir de novo, e
`known:` descarta o que já passou: pode repetir, nunca falta. Uma página igualzinha à da vez passada (uma planilha que ninguém mexeu) nem vira mensagem.

`cursor/<fonte>` = {"cursor", "at", "pages", "past", "first"}. `past` são os cursores dos dias de antes, [hora, cursor]: com o código consertado, `again`
volta a um deles e lê de novo o que o código errado leu. `first`: a primeira leitura, ou a que recomeçou, ainda não chegou ao fim.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from racky import model, values
from racky.engine import hold, shape, trace
from racky.engine.books import Tally
from racky.engine.desk import Batch, Task
from racky.engine.hands import DEATHS, Trouble, crashed, hurried
from racky.engine.intake import gives
from racky.engine.kit import DAY, GRACE, day, digest
from racky.engine.live import WAITS
from racky.ports import ABSENT, Message

if TYPE_CHECKING:
    from racky.engine.core import Engine

PAGES = 200  # páginas de que se guarda o resumo
PAST, ROOM = 30, 100 * 1024  # dias de cursor guardados, se couberem em tantas letras: um documento do lugar tem limite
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
            tally = Tally(self._kit.day())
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
        kept, version = (_dated(doc.data, self._kit.now()), doc.version) if doc else ({}, ABSENT)
        begun = before = self._kit.now()
        started, marks, old, began = time.monotonic(), [], kept.get("pages") or [], kept.get("cursor")
        first = kept.pop("first", began is None)
        reading = shape.Reading(gives(self._engine.pipeline, node))
        try:
            if task.deaths >= DEATHS:
                raise crashed()
            for page in self._engine.hands.pages(node, deadline, cursor=kept.get("cursor"), attempt=task.tries + 1):
                lines = trace.rows_of(page)
                marks.append(digest(values.dumps(lines)) if lines else "")
                files = self._keep(node, f"{batch.id}.{len(marks)}", before, page) if lines and marks[-1:] != old[len(marks) - 1:len(marks)] else []
                for at, (table, row) in enumerate(lines):
                    reading.add(table, row, files[at // trace.LINES] if files else "")
                kept = {**kept, "cursor": page["cursor"], "at": self._kit.now()}
                past = first and page["cursor"] is not None  # quem não tem cursor lê sempre tudo: nenhuma leitura é a primeira
                version = self._kit.state.put("cursor", node.id, {**kept, "first": True} if past else kept, expect=version)
                before = self._kit.now()
            cut = hurried(begun, deadline, self._kit.now())
            past = first and kept.get("cursor") is not None
            if marks[:PAGES] != old or past and not cut:
                self._kit.state.put("cursor", node.id, {**kept, "pages": marks[:PAGES], "at": self._kit.now(), **({"first": True} if past and cut else {})},
                                    expect=version)
        except Trouble as trouble:
            return self._failed(node, task, trouble, tally)
        now = self._kit.now()
        if cut and kept.get("cursor") != began:  # sem cursor, perguntar de novo só traria o mesmo começo
            base, _, part = task.message.body["slot"].partition(".")
            task.send.append({"t": "poll", "source": node.id, "slot": f"{base}.{int(part or 0) + 1}"})
        if not cut:  # a que o tempo cortou não diz o que falta
            title = self._engine.pipeline.connectors[node.connector or ""].title
            reading.into(tally.data, node.id, title, begun, past=past, whole=kept.get("cursor") is None)
        tally.node(node.id, now, seconds=time.monotonic() - started, state="ok", text="", incident=None)

    def again(self, node: model.Node, since: float) -> None:
        """Pergunta já, e de novo tudo que veio desde `since`. O que for igual ao que já se tem passa em silêncio."""
        def back(old: dict[str, Any]) -> dict[str, Any]:
            past = [one for one in old.get("past") or () if one[0] <= since]
            return {**{name: value for name, value in old.items() if name != "pages"}, "cursor": past[-1][1] if past else None, "past": past, "first": True}
        self._kit.change("cursor", node.id, back)
        self._kit.queue.send([{"t": "poll", "source": node.id, "slot": f"again-{int(self._kit.now())}"}])

    def _keep(self, node: model.Node, name: str, at: float, page: dict[str, Any]) -> list[str]:
        now = self._kit.now()
        names = (f"raw/{node.id}/{day(now)}/{name}.{part}.jsonl" for part in range(10 ** 6))
        files = trace.page(self._kit, node, names, at, page)
        self._kit.queue.send([{"t": "rows", "source": node.id, "file": file, "got": now} for file in files])
        return files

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


def _dated(kept: dict[str, Any], now: float) -> dict[str, Any]:
    """Com o cursor de antes desta leitura entre os antigos, um por dia. Quem não tem cursor lê sempre tudo, e não guarda nenhum."""
    past = kept.get("past") or []
    if kept.get("cursor") is None or past and now < past[-1][0] + DAY:
        return kept
    past = [*past, [now, kept["cursor"]]][-PAST:]
    while len(values.dumps(past)) > ROOM:
        past.pop(0)
    return {**kept, "past": past}
