"""Leva `stage/<destino>/` para o destino. Um destino fora do ar nunca faz um evento falhar: as linhas esperam aqui.

Uma volta por vez (`lock/flush:<destino>`), sempre com a mesma lista de arquivos até terminar: lê, fica com a versão mais nova de cada chave,
`prepare` se surgiu coluna, `write`, conta, manda os nós de depois e só então apaga. Morreu no meio, ou o destino não aceitou: a volta é refeita
igual, e `_v` faz a segunda gravação não mudar nada.

Na trava ficam as anotações do destino: `last` e `done` (hora e número da última volta completa), `ready` (colunas já preparadas), `size`, `ask` e
`stale` (quantas linhas ele tem, quando perguntar de novo e se a conta ficou para trás), e `tries`, `error` e `incident` enquanto ele não aceita.
`lock/later:<destino>` é a marca de que há arquivos esperando (veja `books.later`); some quando uma volta leva todos eles.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from racky import model, values
from racky.engine import hold
from racky.engine.books import LATER, Tally
from racky.engine.desk import Task
from racky.engine.hands import Trouble, isolate
from racky.engine.kit import GRACE, KEEP, day, digest, pieces
from racky.engine.landing import merges
from racky.engine.rows import Rows
from racky.engine.target import ROWS, Target
from racky.engine.turns import Turn
from racky.ports import Conflict, Message, safe_key

if TYPE_CHECKING:
    from racky.engine.core import Engine

WAITS = (30, 60, 120, 240, 480, 900)
FILES = 500       # arquivos por volta
HOPELESS = 12     # erros seguidos sem nenhum acerto: o problema é o destino, não uma linha
SLOWER = 100_000  # a cada tantas linhas na tabela, o ritmo de `writes.every` fica uma vez mais longo


class Flush:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit
        self._rows = Rows(engine.kit)

    def run(self, node: model.Node, deadline: float) -> None:
        """Descarrega tudo que estiver pronto. Volta em silêncio quando outro já está nisso ou o destino está esperando."""
        while self._kit.now() < deadline - 5:
            turn = self._engine.turns.begin(_lock(node), lambda kept: self._due(node, kept), deadline + GRACE)
            if turn is None:
                return
            with self._engine.turns.care(turn):
                if not self._turn(node, turn, deadline):
                    return

    def due(self, node: model.Node) -> float | None:
        """Quando se pode tentar descarregar este destino, ou None quando nada espera por ele."""
        doc = self._kit.state.get("lock", _lock(node))
        kept = doc.data if doc else {}
        if kept.get("items"):  # quem estava nesta volta morreu, ou ela esperava o destino
            return max(kept["until"], kept.get("wait", 0))
        if self._kit.state.get("lock", LATER + node.id):
            return max(self._rhythm(node, kept), kept.get("wait", 0))
        return max(self._rhythm(node, kept), kept["ask"]) if kept.get("stale") else None

    def wake(self, node: model.Node) -> None:
        """O que impedia já passou (a pessoa entrou de novo, o código mudou): tenta sem esperar a hora marcada."""
        self._engine.turns.hurry(_lock(node))

    def back(self, message: Message, node: model.Node, deadline: float) -> bool:
        """Uma linha que o destino tinha recusado, solta depois do conserto."""
        body = message.body
        batch = self._engine.desk.open(deadline)
        task = self._engine.live.take(Task(message, f"seen:{node.id}", safe_key(body["id"])), batch)
        if task is None:
            return False
        with self._engine.desk.care(batch, [task]):
            self._engine.landing.restage(node, batch.id, body["line"])
            self._engine.newer.again(node, body["line"], body["held"])
            incident, key = body["held"]
            tally = Tally(self._kit.day())
            tally.staged(node.id)
            tally.freed(incident, body["rows"])
            tally.count("held", -body["rows"])
            task.drop.append({"part": f"held:{incident}", "key": key})
            return self._engine.desk.close(batch, [task], tally.data)

    def _rhythm(self, node: model.Node, kept: dict[str, Any]) -> float:
        """A partir de quando. Um destino que cobra por gravação tem um ritmo, e ele fica mais lento quanto maior a tabela."""
        every = (self._engine.pipeline.connectors[node.connector or ""].writes or {}).get("every")
        rhythm = model.timing({"every": every}, "writes", []) if every else None
        slow = 1 + (kept.get("size") or 0) // SLOWER
        return kept.get("last", 0) + min(rhythm.every * slow, 3600) if rhythm else 0

    def _stale(self, kept: dict[str, Any]) -> bool:
        return bool(kept.get("stale")) and not self._kit.ahead(kept["ask"])

    def _due(self, node: model.Node, kept: dict[str, Any]) -> list[str]:
        """Os arquivos da próxima volta; nenhum quando ainda não é hora."""
        if self._kit.ahead(self._rhythm(node, kept)):
            return []
        mark = self._kit.state.get("lock", LATER + node.id)  # antes de listar: o que chegar depois da lista deixa outra marca
        files = [file.key for file in self._kit.files.list(f"stage/{node.id}/", limit=FILES)]
        kept["mark"] = mark.version if mark and len(files) < FILES else None
        if not files:
            self._unmark(node, kept["mark"])
            return [f"stage/{node.id}/none"] if self._stale(kept) else []  # uma volta vazia, só para contar de novo as linhas do destino
        return files

    def _unmark(self, node: model.Node, mark: str | None) -> None:
        if mark:
            try:
                self._kit.state.delete("lock", LATER + node.id, expect=mark)
            except Conflict:
                pass  # chegou mais coisa: a marca nova fica

    def _turn(self, node: model.Node, turn: Turn, deadline: float) -> bool:
        """Uma volta inteira. False quando o destino não aceitou agora."""
        started, now, kept, target = time.monotonic(), self._kit.now(), turn.kept, Target(self._engine, node, deadline)
        once = f"flush:{node.id}:{turn.number:09d}"
        counted = turn.again and self._engine.desk.noted(once)  # quem começou esta volta morreu depois de somar
        lines = self._read(node, turn)
        try:
            if lines:
                target.prepare(kept)
            good, bad = self._write(target, turn, lines)
            nothing = bool(bad) and not good
            if nothing and (kept.get("done") is None or kept.get("doubt")):
                raise bad[0][1]  # nunca deu certo, ou nada deu certo por duas voltas seguidas: não são as linhas
        except Trouble as trouble:
            self._wait(target, turn, trouble, counted)
            return False
        tally = Tally(self._kit.day())
        self._hold(node, turn, bad, tally)
        notes = target.size(kept)
        if turn.again and "ask" in notes:  # quem começou esta volta pode já ter dito outro tamanho, e vale o que foi dito primeiro: conta de novo depois
            notes["stale"] = True
        if lines:
            notes |= {"last": now, "ready": target.columns, "doubt": nothing or None, "incident": None if good else kept.get("incident")}
        if any(line.get("deleted") for line in good):
            notes["gone"] = self._kit.now() + GRACE  # a folga é a diferença entre os relógios de duas máquinas
        tally.node(node.id, now, rows=len(good), seconds=time.monotonic() - started, calls=int(bool(lines)), state="ok", text="",
                   **({"real": now, "incident": None} if good else {}))
        tally.data["wrote"] = {"to": node.id, "rows": len(good), "total": notes["size"], "at": now if lines else kept.get("last", now)}
        self._engine.desk.note(tally.data, once=once)
        if good and kept.get("incident"):
            hold.release(self._kit, kept["incident"])  # linhas recusadas enquanto o destino estava quebrado voltam com ele
        good = [line for line in good if "alert" not in line]  # um aviso não é uma linha: ninguém vem depois dele
        self._engine.newer.wrote(node, good, counted)
        self._engine.alerts.wrote(node, good, target.columns)
        self._forward(node, turn, good, target.columns)
        self._kit.files.delete(turn.items)
        self._unmark(node, kept.get("mark"))
        self._engine.turns.end(turn, done=turn.number, tries=None, error=None, mark=None, **notes)
        return True

    def _read(self, node: model.Node, turn: Turn) -> list[dict[str, Any]]:
        """As linhas desta volta, a mais nova de cada chave. De quem só acrescenta, só as que nenhuma volta completa levou."""
        newest: dict[str, dict[str, Any]] = {}
        slow: set[str] = set()  # chaves cuja linha vem de um lote que começou antes de esta fila apagar alguma pela última vez
        for file, data in zip(turn.items, self._kit.each(self._kit.files.get, turn.items)):
            late = _begun(file) <= turn.kept.get("gone", -1)
            for line in values.from_lines(data or b""):
                if line["v"] >= newest.get(line["k"], line)["v"]:
                    newest[line["k"]] = line
                    (slow.add if late and not line.get("deleted") else slow.discard)(line["k"])
        if merges(node):
            doubts = sorted(slow)
            for k, doc in zip(doubts, self._kit.each(lambda k: self._kit.state.get(f"row:{node.id}", k), doubts)):
                if doc and doc.data.get("deleted") and doc.data["v"] > newest[k]["v"]:
                    del newest[k]  # apagada enquanto este lote demorava: o destino já a esqueceu, e a mudança velha a traria de volta
            return list(newest.values())
        lines = list(newest.values())
        sent = self._kit.each(lambda line: self._kit.state.get(f"row:{node.id}", line["k"]), lines)
        return [{**line, "sent": doc is not None} for line, doc in zip(lines, sent) if doc is None or doc.data["turn"] > turn.kept.get("done", 0)]

    def _write(self, target: Target, turn: Turn, lines: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], Trouble]]]:
        """Grava. A linha que o destino recusa é separada das outras; o destino que não responde, ou recusa tudo, levanta o erro."""
        def send(some: list[dict[str, Any]]) -> list[dict[str, Any]]:
            target.write(some)
            if not merges(target.node):  # anotado, um aviso que já saiu não sai de novo quando o evento dele repete
                self._kit.each(lambda line: self._sent(target.node, line, turn.number), some)
            return some

        good: list[dict[str, Any]] = [line for line in lines if line.get("sent")]
        bad: list[tuple[dict[str, Any], Trouble]] = []
        todo = [line for line in lines if not line.get("sent")]
        for at in range(0, len(todo), ROWS):
            fine, wrong = isolate(todo[at:at + ROWS], send, lambda trouble: trouble.kind in ("stop", "bug"), hopeless=HOPELESS)
            good, bad = good + fine, bad + wrong
            if wrong and (wrong[0][1].kind in ("retry", "sign_in") or len(bad) >= HOPELESS and not good):
                raise wrong[0][1]
        return good, bad

    def _sent(self, node: model.Node, line: dict[str, Any], turn: int) -> None:
        self._kit.state.put(f"row:{node.id}", line["k"], {"row": line["row"], "at": self._kit.now(), "turn": turn}, ttl=KEEP)

    def _wait(self, target: Target, turn: Turn, trouble: Trouble, counted: bool) -> None:
        """O destino não aceitou. As linhas ficam onde estão, e a espera cresce."""
        node, title = target.node, target.connector.title
        now, tries, tally, notes = self._kit.now(), turn.kept.get("tries", 0) + 1, Tally(self._kit.day()), {}
        said = {"retry": ("waiting", f"Waiting for {title}"), "sign_in": ("needs_sign_in", f"Sign in to {title}")}
        state, text = said.get(trouble.kind, ("problem", trouble.text[:200]))
        if trouble.kind != "retry" or tries >= len(WAITS):
            notes["incident"], about = hold.about(node, trouble)
            tally.incident(notes["incident"], now, about)
        tally.node(node.id, now, calls=0, state=state, text=text, **notes)
        if trouble.kind == "sign_in":
            hold.needs_sign_in(self._kit, node)
        self._engine.desk.note(tally.data)
        self._engine.hands.log(node.id, trouble.text, "error")
        until = now + max(trouble.after or 0, WAITS[min(tries, len(WAITS)) - 1])
        self._engine.turns.rest(turn, until, same=counted, tries=tries, error=trouble.text[:500], **notes)

    def _hold(self, node: model.Node, turn: Turn, bad: list[tuple[dict[str, Any], Trouble]], tally: Tally) -> None:
        now = self._kit.now()
        for line, trouble in bad:
            incident, about = hold.about(node, trouble)
            key, why = safe_key(f"{node.id}:{line['k']}@{line['v']}"), trouble.text[:500]
            self._kit.state.put(f"held:{incident}", key, {"to": node.id, "line": line, "rows": 1, "at": now, "why": why, "id": safe_key(f"{key}!{turn.number}")})
            tally.incident(incident, now, about, held=1, example={"to": node.id, "why": why, "at": now, "row": hold.example(line["row"])})
            tally.count("held")
            self._engine.newer.refused(node, line, incident, key, trouble.kind)

    def _forward(self, node: model.Node, turn: Turn, good: list[dict[str, Any]], types: dict[str, str]) -> None:
        """Manda para os nós de depois o que acabou de ser gravado, com as colunas que mudaram desde a última vez que cada linha seguiu."""
        if not self._engine.pipeline.next(node.id):
            return
        if merges(node):
            table, alive = self._engine.landing.table(node), [line for line in good if not line.get("deleted")]
            left = self._kit.each(lambda line: self._rows.leave(table, line["k"], line["v"], turn.number), alive)
            lines = [["", line["row"], {"name": f"{node.id}/{line['k']}@{line['v']}", "changed": out["changed"], "trace": out["trace"]}]
                     for line, out in zip(alive, left) if out]
        else:
            lines = [["", line["row"], {"name": f"{node.id}/{line['k']}"}] for line in good]
        if lines:  # o nome sai do que vai dentro: uma volta refeita igual não repete o aviso, e a de um processo atrasado não toma o lugar de outra
            now, name = self._kit.now(), f"flush-{turn.number:09d}-{digest(*(about['name'] for _, _, about in lines), size=8)}"
            file = f"raw/{node.id}/{day(now)}/{name}.jsonl"
            self._kit.files.put(file, b"".join(pieces([{"at": now, "types": {"": types}}, *lines])), type="application/x-ndjson")
            self._kit.queue.send([{"t": "rows", "source": node.id, "file": file, "id": name}])


def _begun(file: str) -> float:
    """Quando começou o lote que deixou este arquivo na porta. O nome diz; o de uma corrida não, e conta como antigo."""
    at = file.rpartition("/")[2].partition("-")[0]
    return int(at) / 1000 if at.isdecimal() else 0.0


def _lock(node: model.Node) -> str:
    return f"flush:{node.id}"
