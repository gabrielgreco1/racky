"""Pergunta a um app o que há de novo e guarda o que veio, página por página.

Cada página vira um arquivo em `raw/`, depois uma mensagem `rows`, e só então o cursor anda. Morrer no meio faz a mesma página vir de novo, e
`known:` descarta o que já passou: pode repetir, nunca falta. Uma página igualzinha à da vez passada (uma planilha que ninguém mexeu) nem vira mensagem.

`cursor/<fonte>` = {"cursor", "at", "pages", "past", "first"}. `past` são os cursores dos dias de antes, [hora, cursor]: com o código consertado, `again`
volta a um deles e lê de novo o que o código errado leu. `first`: a primeira leitura, ou a que recomeçou, ainda não chegou ao fim. `kept`: as linhas dela
vão para `keep` desde o começo; `fill`, enquanto a leitura que as busca não acaba. `good`: o dia e a versão das respostas guardadas em `answers/`.
`read`: a vez que trouxe linhas por último e os arquivos delas. Se ela morreu depois de o cursor andar, ninguém as traz de novo, e a próxima conta por ela.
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
        kept = _kept(kept, node.keep, bool(doc))
        begun = self._kit.now()
        before = max(begun, kept.get("at", 0) + 0.001)  # a data do Mac pode ter voltado, e o que vem agora é o mais novo
        started, marks, old, began = time.monotonic(), [], kept.get("pages") or [], kept.get("cursor")
        first, fill = kept.pop("first", began is None), kept.pop("fill", False)
        due = f"{self._kit.day()} {self._engine.swap.version}"
        answers: list[Any] | None = [] if kept.get("good") != due else None
        reading, slot = shape.Reading(gives(self._engine.pipeline, node)), task.message.body["slot"]
        read = self._uncounted(node, kept.pop("read", None), slot)
        for file in read:
            for table, row in values.from_lines(self._kit.files.get(file) or b"")[1:]:
                reading.add(table, row, file)
        try:
            if task.deaths >= DEATHS:
                raise crashed()
            for page in self._engine.hands.pages(node, deadline, answers, cursor=kept.get("cursor"), attempt=task.tries + 1):
                lines = trace.rows_of(page)
                marks.append(digest(values.dumps(lines)) if lines else "")
                files = self._keep(node, f"{batch.id}.{len(marks)}", before, page, fill) if lines and marks[-1:] != old[len(marks) - 1:len(marks)] else []
                for at, (table, row) in enumerate(lines):
                    reading.add(table, row, files[at // trace.LINES] if files else "")
                before = max(self._kit.now(), before + trace.APART * len(files))
                kept = {**kept, "cursor": page["cursor"], "at": before}
                past = first and page["cursor"] is not None  # quem não tem cursor lê sempre tudo: nenhuma leitura é a primeira
                read = [*read, *files][-PAGES:]
                if read and page["cursor"] is not None and not first:
                    kept["read"] = {"slot": slot, "files": read}
                version = self._kit.state.put("cursor", node.id, {**kept, **_going(first=past, fill=fill)}, expect=version)
            cut = hurried(begun, deadline, self._kit.now())
            past = first and kept.get("cursor") is not None
            good = bool(answers) and any(marks) and reading.usual(self._kit, node.id)
            if good:
                self._engine.hands.good(node, answers or [])
                kept["good"] = due
            if marks[:PAGES] != old or (past or fill) and not cut or good:
                self._kit.state.put("cursor", node.id, {**kept, "pages": marks[:PAGES], "at": max(self._kit.now(), before), **_going(first=past and cut, fill=fill and cut)},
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
            return {**{name: value for name, value in old.items() if name not in ("pages", "read")}, "cursor": past[-1][1] if past else None, "past": past, "first": True}
        self._kit.change("cursor", node.id, back)
        self._kit.queue.send([{"t": "poll", "source": node.id, "slot": f"again-{int(self._kit.now())}"}])

    def _uncounted(self, node: model.Node, read: dict[str, Any] | None, slot: str) -> list[str]:
        if not read or read["slot"] != slot and (doc := self._kit.state.get("slot", f"{node.id}@{read['slot']}")) and doc.data["state"] == "done":
            return []
        return read["files"]

    def _keep(self, node: model.Node, name: str, at: float, page: dict[str, Any], fill: bool) -> list[str]:
        now = self._kit.now()
        names = (f"raw/{node.id}/{day(now)}/{name}.{part}.jsonl" for part in range(10 ** 6))
        files = trace.page(self._kit, node, names, at, page)
        self._kit.queue.send([{"t": "rows", "source": node.id, "file": file, "got": now, **({"fill": True} if fill else {})} for file in files])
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


def _kept(kept: dict[str, Any], keep: bool, asked: bool) -> dict[str, Any]:
    """Uma fonte que já trabalhava e ganhou `keep` é lida mais uma vez desde o começo: sem isso, só o que mudasse daqui em diante estaria em `ctx.rows`."""
    if keep == kept.get("kept", False):
        return kept
    rest = {name: value for name, value in kept.items() if name not in ("kept", "fill")}
    if not keep or not asked:
        return {**rest, "kept": True} if keep else rest
    return {**{name: value for name, value in rest.items() if name != "pages"}, "cursor": None, "first": True, "kept": True, "fill": True}


def _going(**flags: bool) -> dict[str, bool]:
    return {name: True for name, on in flags.items() if on}


def _dated(kept: dict[str, Any], now: float) -> dict[str, Any]:
    """Com o cursor de antes desta leitura entre os antigos, um por dia. Quem não tem cursor lê sempre tudo, e não guarda nenhum."""
    past = kept.get("past") or []
    if kept.get("cursor") is None or past and now < past[-1][0] + DAY:
        return kept
    past = [*past, [now, kept["cursor"]]][-PAST:]
    while len(values.dumps(past)) > ROOM:
        past.pop(0)
    return {**kept, "past": past}
