"""Quem faz o quê, uma vez só, mesmo que o processo morra em qualquer ponto.

Cada mensagem vira uma `Task` com um nome que nunca muda (`seen:shopify` / `evt_1`). As tarefas de um lote andam juntas:

1. `claim`   a ficha de cada tarefa diz "working, lote B, até tal hora".
2. trabalho  tudo que se grava aqui dá o mesmo resultado se for gravado de novo.
3. `close`   UMA gravação, `batch/B`, faz o lote inteiro valer: como cada tarefa terminou e o que há para contar.
             Depois passa as fichas para "done", grava o `feed`, guarda o que ficou segurado e só então confirma as mensagens.
4. `books`   soma os lotes prontos nos contadores.

Morreu antes de `batch/B`: nada valeu, e quem assumir a tarefa proíbe aquele lote de valer depois (`void`). Morreu depois: quem assumir só
termina de passar as fichas. É isto que deixa os contadores certos sem depender de a fila entregar uma vez só.
"""

from __future__ import annotations

import contextlib
import contextvars
import secrets
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from racky.engine.kit import DAY, GRACE, KEEP, Kit
from racky.ports import ABSENT, Conflict, Message, PlaceError, Unavailable, safe_key

MINE, BUSY, FINISHED, REPEATED = "mine", "busy", "finished", "repeated"


@dataclass(slots=True, eq=False)
class Task:
    message: Message
    part: str                       # seen:<fonte> ou slot
    id: str
    nonce: str = ""                 # muda quando o APP manda de novo; fica igual quando é só a fila repetindo
    repeat: bool = False            # um evento que já veio antes: só conta
    again: bool = False             # alguma tentativa parou no meio, e pode ter gravado uma parte: não basta olhar o que mudou
    # Preenchido por `claim`
    until: float = 0.0              # quando a ficha de quem está com ela vence
    first: bool = True              # nenhuma tentativa desta tarefa valeu ainda
    tries: int = 0
    deaths: int = 0
    before: dict[str, Any] = field(default_factory=dict)  # REPEATED: a ficha da primeira vez que este id veio
    left: list[int] | None = None   # numa página, as linhas que faltam
    # Preenchido pelo trabalho
    then: dict[str, Any] = field(default_factory=lambda: {"state": "done"})
    wait: float | None = None       # volta para a fila daqui a tantos segundos
    failed: bool = False            # e volta porque deu errado, não porque ainda não era a hora
    feed: dict[str, Any] | None = None
    # Quando o lote valer, e só então:
    put: list[dict[str, Any]] = field(default_factory=list)    # {"part", "key", "doc"}: fichas que passam a existir
    drop: list[dict[str, str]] = field(default_factory=list)   # {"part", "key"}: fichas que deixam de existir
    send: list[dict[str, Any]] = field(default_factory=list)   # mensagens que saem

    @property
    def file(self) -> dict[str, str]:
        """Onde está o que este aviso disse, para comparar com outro que venha com o mesmo id."""
        return {"file": self.message.body["file"]} if self.message.body.get("t") == "event" else {}

    def again_in(self, seconds: float, *, tries: int, left: list[int] | None = None) -> None:
        """Ainda não acabou: volta depois, só com o que falta."""
        self.then = {"state": "open", "tries": tries, "left": left, "again": self.again}
        self.wait, self.failed = seconds, tries > self.tries


class Batch:
    def __init__(self, id: str, until: float):
        self.id, self.until = id, until


_freed: contextvars.ContextVar[bool] = contextvars.ContextVar("racky-freed", default=False)


class Desk:
    def __init__(self, kit: Kit):
        self._kit = kit

    def freed(self) -> bool:
        """Desde a última pergunta, este trabalho terminou algo que um incidente segurava? A pessoa que mandou de novo está olhando esse número."""
        freed = _freed.get()
        _freed.set(False)
        return freed

    def open(self, deadline: float) -> Batch:
        """O nome começa pela hora: a lista de lotes sai na ordem em que as coisas aconteceram."""
        return Batch(f"{int(self._kit.now() * 1000):013d}-{secrets.token_hex(6)}", deadline + GRACE)

    def claim(self, task: Task, batch: Batch) -> str:
        """MINE: é sua até o prazo. BUSY: outro está nela. FINISHED: já terminou, só confirme. REPEATED: o app mandou de novo."""
        state = self._kit.state
        while True:
            doc = state.get(task.part, task.id)
            old = doc.data if doc else {"state": "new", "first": True, "nonce": task.nonce}
            if old["nonce"] != task.nonce:  # mesmo que quem estava com o primeiro tenha morrido: a mensagem dele ainda está na fila
                task.before = old
                return REPEATED
            if old["state"] == "done":
                return FINISHED
            again = old["state"] == "working"
            if again:
                task.until = old["until"]
                if task.until > self._kit.now():
                    return BUSY
                if self._finish_for(old["batch"]):
                    continue
            mine = {"state": "working", "batch": batch.id, "until": batch.until, "nonce": task.nonce, "first": old.get("first", False),
                    "tries": old.get("tries", 0), "deaths": old.get("deaths", 0) + again, "left": old.get("left"),
                    "again": again or old.get("again", task.again), **task.file}
            try:
                state.put(task.part, task.id, mine, expect=doc.version if doc else ABSENT, ttl=KEEP)
            except Conflict:
                continue
            task.again, task.first, task.deaths, task.left = mine["again"], mine["first"], mine["deaths"], mine["left"]
            task.tries = max(mine["tries"], task.message.deliveries - 1)  # quem desiste é o motor, bem antes de a fila desistir por ele
            return MINE

    def close(self, batch: Batch, tasks: Iterable[Task], tally: dict[str, Any]) -> bool:
        """Faz o lote valer e confirma as mensagens. False: demoramos demais, outro assumiu e nada daqui vale."""
        tasks, now = list(tasks), self._kit.now()
        ends = [{"part": task.part, "id": task.id, "then": {**task.then, "nonce": task.nonce, **task.file, **({} if task.wait is None else {"next": now + task.wait})},
                 "feed": task.feed, "put": task.put, "drop": task.drop, "send": task.send}
                for task in tasks]
        version = self._commit(batch.id, {"until": batch.until, "tasks": ends, "tally": tally})
        if version is None:
            return False
        if any(what.get("waiting", 0) < 0 for what in tally["incidents"].values()):
            _freed.set(True)
        self._settle(batch.id, ends)
        with contextlib.suppress(Conflict):  # os contadores já levaram este lote
            self._kit.state.put("batch", batch.id, {"tally": tally}, expect=version)
        self._kit.each(self.answer, tasks)
        return True

    def answer(self, task: Task) -> None:
        """Confirma a mensagem, ou devolve para daqui a pouco. Num contêiner não veio mensagem nenhuma (`id` vazio): quem toma conta dele é `away`."""
        if not task.message.id:
            return
        if task.wait is None:
            self._kit.queue.ack(task.message)
        elif task.failed:
            self._kit.queue.retry(task.message, max(0, round(task.wait)))
        else:
            self._kit.later(task.message, task.wait)

    @contextlib.contextmanager
    def care(self, batch: Batch, tasks: Iterable[Task]) -> Iterator[None]:
        """O trabalho destas tarefas. Se parar no meio com um erro, outro pode pegá-las já, sem esperar o prazo. Erro do lugar (rede, limite) não
        é culpa delas; qualquer outro conta como morte, e é o que acaba separando um evento que derruba o motor."""
        try:
            with self._kit.within(batch.until - GRACE):
                yield
        except Exception as error:
            blame = not isinstance(error, PlaceError)
            if not self._finish_for(batch.id):
                for task in tasks:
                    self._reopen(batch.id, task.part, task.id, blame)
            raise

    def due(self, task: Task, dead: bool) -> float | None:
        """Quando esta tarefa pode começar, ou None quando acabou. `dead`: o contêiner que estava com ela morreu, então outro pode pegá-la já."""
        while True:
            doc = self._kit.state.get(task.part, task.id)
            if doc is None:
                return 0
            match doc.data["state"]:
                case "done":
                    return None
                case "open":
                    return doc.data["next"]
            if not dead:
                return doc.data["until"]
            if not self._finish_for(doc.data["batch"]):
                self._reopen(doc.data["batch"], task.part, task.id, True)

    def _reopen(self, batch: str, part: str, id: str, blame: bool) -> None:
        doc = self._kit.state.get(part, id)
        if doc and doc.data.get("batch") == batch and doc.data["state"] == "working":
            open = {**doc.data, "state": "open", "again": True, "deaths": doc.data["deaths"] + blame, "next": self._kit.now()}
            with contextlib.suppress(Conflict):
                self._kit.state.put(part, id, open, expect=doc.version, ttl=KEEP)

    def note(self, tally: dict[str, Any], *, once: str = "") -> None:
        """Só há o que contar, sem tarefa nenhuma: um aviso recusado, uma descarga. `once` é o nome do que aconteceu: dizer de novo não conta
        de novo, e vale o que foi dito primeiro."""
        with contextlib.suppress(Conflict):
            self._kit.state.put("batch", once or self.open(0).id, {"tally": tally, "once": bool(once)}, expect=ABSENT)

    def noted(self, once: str) -> bool:
        """`note` já foi dito com este nome? Nesta ordem: quem soma deixa `counted` antes de apagar o lote."""
        return any(self._kit.state.get(part, once) for part in ("batch", "counted"))

    def finish(self, batch: str, data: dict[str, Any]) -> None:
        """Um lote que valeu mas ficou no meio porque quem o fez morreu."""
        self._settle(batch, data["tasks"])

    def ended(self, batch: str) -> None:
        """Antes de mexer numa ficha que este lote deixou. Se quem o fez morreu sem terminar, termina por ele: senão ele traria a ficha de volta, e
        contaria que ela existe depois de alguém contar que ela saiu."""
        doc = self._kit.state.get("batch", batch)
        if doc and "tasks" in doc.data:
            self.finish(batch, doc.data)
            with contextlib.suppress(Conflict):
                self._kit.state.put("batch", batch, {"tally": doc.data["tally"]}, expect=doc.version)

    def _commit(self, batch: str, data: dict[str, Any]) -> str | None:
        """A versão gravada, ou None quando o lote foi proibido. Resposta perdida não é dúvida: lê e confere."""
        for last in (False, False, True):
            try:
                return self._kit.state.put("batch", batch, data, expect=ABSENT)
            except Conflict:
                pass
            except Unavailable:
                if last:
                    raise
            doc = self._kit.state.get("batch", batch)
            if doc:
                return None if doc.data.get("void") else doc.version
        return None

    def _finish_for(self, batch: str) -> bool:
        """O lote de quem morreu valeu? Se valeu, termina por ele. Se não, fica proibido de valer daqui para a frente."""
        state = self._kit.state
        doc = state.get("batch", batch)
        if doc is None:
            try:
                state.put("batch", batch, {"void": True}, expect=ABSENT, ttl=DAY)
                return False
            except Conflict:
                doc = state.get("batch", batch)
        if doc is None:
            return True  # valeu, já foi somado e apagado
        if doc.data.get("void"):
            return False
        if "tasks" in doc.data:
            self.finish(batch, doc.data)
        return True

    def _settle(self, batch: str, ends: list[dict[str, Any]]) -> None:
        self._kit.each(lambda end: self._end(batch, end), ends)

    def _end(self, batch: str, end: dict[str, Any]) -> None:
        state = self._kit.state
        doc = state.get(end["part"], end["id"])
        if doc is None or doc.data.get("batch") != batch:
            return  # outro já terminou por nós, e a tarefa pode até já ter andado
        if end["feed"]:
            state.put("feed", end["feed"]["key"], end["feed"]["doc"], ttl=KEEP)
        for old in end["drop"]:
            state.delete(old["part"], old["key"])
        for new in end["put"]:
            state.put(new["part"], new["key"], new["doc"])
        if end["send"]:
            self._kit.queue.send(end["send"])
        with contextlib.suppress(Conflict):
            state.put(end["part"], end["id"], end["then"], expect=doc.version, ttl=KEEP)


def repeated(task: Task) -> Task:
    """O mesmo evento, mandado de novo pelo app: vira uma tarefa própria, para ser contado uma vez só."""
    return Task(task.message, task.part, safe_key(f"{task.id}~{task.nonce}"), task.nonce, repeat=True)
