"""O motor: uma classe que recebe, trabalha, acerta o relógio e roda corridas, igual na AWS, no Google Cloud, no Azure e no Mac.

Tudo aqui é "pelo menos uma vez": qualquer ponto pode morrer e repetir, e o resultado final é o mesmo. Quem explica como é cada módulo:
`desk` (uma tarefa, uma vez), `rows` (a linha guardada), `match` (a mesma pessoa), `flush` (o destino), `runs` (corridas), `books` (os números).
"""

from __future__ import annotations

import contextlib
import math
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from racky import model
from racky.engine import clock, hold, trace
from racky.engine.away import Away
from racky.engine.books import Books
from racky.engine.desk import Desk
from racky.engine.door import Asked, Door, WebRequest, WebResponse
from racky.engine.flush import Flush
from racky.engine.hands import Code, Hands
from racky.engine.hooks import Hooks
from racky.engine.keep import Keep
from racky.engine.kit import Kit, Told
from racky.engine.landing import Landing
from racky.engine.limit import Limit
from racky.engine.live import WAITS, Live
from racky.engine.poll import Poll
from racky.engine.runs import Runs
from racky.engine.swap import Swap
from racky.engine.turns import Turns
from racky.ports import Message, Place, PlaceError

__all__ = ["Engine", "WebRequest", "WebResponse"]

STRAY = 10  # entregas até desistir de uma mensagem que não é de nenhuma parte do pipeline
FREE = ("hook", "flush")  # o que não conta para o teto do dia
STOPPED = "The engine stopped in the middle of something"


class Engine:
    def __init__(self, place: Place, pipeline: model.Pipeline, code: Code, now: Callable[[], float] = time.time):
        self.place, self.now = place, now
        self.kit = Kit(place, now, version=lambda: self.swap.version, zone=lambda: self.pipeline.zone)
        self.swap = Swap(self, pipeline, place.info.get("version") or "")
        self.turns, self.desk = Turns(self.kit), Desk(self.kit)
        self.books = Books(self.kit, self.desk, self.turns)
        self.keep = Keep(self.kit, lambda: self.pipeline)
        self.hands = Hands(self.kit, code, lambda: self.pipeline, self.keep)
        self.landing, self.live, self.flush = Landing(self), Live(self), Flush(self)
        self.poll, self.runs, self.clock = Poll(self), Runs(self), clock.Clock(self)
        self.door, self.hooks, self.away, self.limit = Door(self), Hooks(self), Away(self), Limit(self)

    @property
    def pipeline(self) -> model.Pipeline:
        """O da versão com que este trabalho anda: numa corrida, a dela."""
        return self.swap.pipeline

    # O que o lugar chama -------------------------------------------------------------------------------------------------------------
    def receive(self, request: Asked) -> WebResponse:
        """Um aviso de um app. Só responde 200 depois que a fila guardou, e nunca olha se está pausado: o app que recebe erro desliga o aviso."""
        return self.door.receive(request)

    def work(self, messages: list[Message], deadline: float) -> None:
        """Mensagens da fila. Cada uma termina em `ack` ou `retry`; se nem isso der, a fila entrega de novo e nada é feito duas vezes."""
        other = any(message.body.get("code") not in (None, self.swap.version) for message in messages)
        go: list[Message] = []
        error = self.guard(lambda: self.swap.look(now=other))
        with self.doing():
            error = error or self.guard(lambda: go.extend(self._let(messages)))
            if error:
                return self._back(messages, error)
            touched: set[str] = set()
            for some in _apart(go):
                error = self.guard(lambda: touched.update(self._some(some, deadline)))
                if error:
                    self._back(some, error)
            for id in sorted(touched):
                self.guard(lambda: self.flush.run(self.pipeline.node(id), deadline))
            self.guard(self._count)

    def tick(self) -> dict[str, Any]:
        """O relógio, a cada minuto, nos dois modos. Repetir não faz mal, nem dois ao mesmo tempo."""
        return self.clock.tick()

    def job(self, payload: Mapping[str, Any]) -> None:
        """Dentro do contêiner: um nó longo ou com navegador, com o tempo todo dele."""
        self.swap.look(now=True)
        with self.doing():
            deadline = math.inf if payload["t"] == "node" else self.now() + self.pipeline.node(payload["source"]).timeout
            self._some([Message("", dict(payload))], deadline)  # o prazo do nó de uma corrida é o do código dela
            self._count()

    # O que a pessoa pede ---------------------------------------------------------------------------------------------------------------
    def start_run(self, why: str, by: str | None = None, inputs: Mapping[str, Any] | None = None, code: str | None = None) -> int:
        with self.doing():
            return self.runs.start(why, by=by, inputs=inputs, code=code)

    def resume(self, run: int) -> None:
        with self.doing():
            self.runs.resume(run)

    def replay(self, run: int) -> int:
        with self.doing():
            return self.runs.replay(run)

    def stop(self, run: int) -> None:
        with self.doing():
            self.runs.stop(run)

    def pause(self, on: bool) -> None:
        """Pausado, tudo que chega continua entrando e fica guardado. Desligar a pausa do teto do dia libera mais um teto inteiro para hoje."""
        hold.pause(self.kit, "person") if on else hold.unpause(self.kit)

    def test_event(self, source: str, sample: Mapping[str, Any]) -> dict[str, Any]:
        """Um exemplo pelo caminho inteiro, sem gravar em destino nenhum."""
        with self.doing():
            return self.live.rehearse(self.pipeline.node(source), sample)

    def release(self, incident: str) -> int:
        """Depois do conserto: devolve à fila tudo que este incidente segurou, e diz quantos eventos e linhas são. Um destino que esperava com as
        linhas na porta tenta de novo já."""
        self.swap.look(now=True)
        with self.doing():
            if incident == clock.DEAD_LETTERS:
                return self.clock.redrive()
            doc = self.kit.state.get("incident", incident)
            for node in self.pipeline.of("destination"):
                if doc and doc.data["node"] == node.id:
                    self.flush.wake(node)
                    self.kit.queue.send([{"t": "flush", "to": node.id}])
            return hold.release(self.kit, incident)

    def register(self, source: str, base: str) -> str:
        """Dá ao app o endereço de uma fonte com webhook, e devolve o endereço para mostrar a quem precisa colar à mão. `base`: o endereço público."""
        with self.doing():
            return self.door.register(self.pipeline.node(source), base, self.now() + 60)

    def unregister(self, source: str) -> None:
        with self.doing():
            self.door.unregister(self.pipeline.node(source), self.now() + 60)

    def close(self) -> None:
        self.swap.close()
        self.keep.close()
        self.kit.close()

    # Por dentro ------------------------------------------------------------------------------------------------------------------------
    @contextlib.contextmanager
    def doing(self) -> Iterator[Told]:
        """Um trabalho do começo ao fim: com uma versão só do código, o log guardado e `meta/now` andando se alguma coisa mudou."""
        with self.kit.telling() as told, self.swap.under():
            yield told
            self.hands.save_log()

    def guard(self, do: Callable[[], object]) -> Exception | None:
        """O que para uma parte não para as outras. O que ela deixou no meio volta sozinho: pela fila, ou pelo relógio."""
        try:
            do()
        except Exception as error:
            self.hands.log("", f"{STOPPED}: {type(error).__name__}: {error}", "error")
            return error
        return None

    def _let(self, messages: list[Message]) -> list[Message]:
        """As que andam agora. Pausado, ou no teto do dia, as outras ficam guardadas. Um cadastro de webhook anda sempre: é ele que tira o endereço
        do app quando a pessoa apaga um pipeline que estava pausado."""
        paused = hold.paused(self.kit)
        left = 0 if paused else self.limit.room(sum(message.body["t"] not in FREE for message in messages))
        go, stay = [], []
        for message in messages:
            free = message.body["t"] in (FREE[:1] if paused else FREE)
            (go if free or left > 0 else stay).append(message)
            left -= not free
        self.kit.each(lambda message: hold.park(self.kit, message), stay)
        if stay and not hold.paused(self.kit):  # a pessoa ligou de novo bem agora, e pode não ter visto estas
            hold.release(self.kit, hold.PAUSED)
        return go

    def _back(self, messages: list[Message], error: Exception) -> None:
        """O que parou por um erro nosso volta já: na terceira vez ele é separado. Lugar fora do ar não é culpa da mensagem: ela espera cada vez mais,
        e nunca acaba na fila morta por isso."""
        def back(message: Message) -> None:
            wait = WAITS[min(message.deliveries, len(WAITS)) - 1] if isinstance(error, PlaceError) else 1
            fresh = message.deliveries > len(WAITS) and isinstance(error, PlaceError)
            self.kit.later(message, wait) if fresh else self.kit.queue.retry(message, wait)
        self.kit.each(back, messages)

    def _count(self) -> None:
        """Num pipeline de corridas o relógio pode só passar amanhã: quem trabalha por último não deixa nada por somar."""
        self.books.settle() if self.pipeline.mode == "runs" else self.books.fold()

    def _some(self, messages: list[Message], deadline: float) -> set[str]:
        """Faz um grupo de mensagens do mesmo tipo. Devolve os destinos que ficaram com linhas para descarregar."""
        body, first = messages[0].body, messages[0]
        if body["t"] == "node":  # o código é o da corrida, que pode não ser o de agora
            self.runs.work(first, deadline)
            return set()
        if body["t"] == "hook":  # a fonte pode já ter saído do pipeline
            self.hooks.work(first, deadline)
            return set()
        node = next((node for node in self.pipeline.nodes if node.id == (body.get("source") or body.get("to") or body.get("node"))), None)
        if node is None:
            self.swap.look(now=True)
            self.kit.each(self.stray, messages)
            return set()
        match body["t"]:
            case "event" | "rows":
                return self.live.work(node, [self.live.task(message) for message in messages], deadline)
            case "poll":
                self.poll.work(node, first, deadline)
            case "arrive":
                self.runs.arrive(node, first)
            case "stage":
                return {node.id} if self.flush.back(first, node, deadline) else set()
            case "flush":
                self.flush.run(node, deadline)
                self.kit.queue.ack(first)
        return set()

    def stray(self, message: Message) -> None:
        """Uma mensagem de uma parte que não está neste pipeline: o código novo ainda não chegou aqui, ou ela foi tirada. Depois de algumas voltas é
        porque foi tirada, e do que chegou para ela fica o arquivo cru."""
        if message.deliveries < STRAY:
            return self.kit.queue.retry(message, 60)
        if "body" in message.body:
            trace.event(self.kit, message.body)
        name = message.body.get("source") or message.body.get("to") or message.body.get("node")
        self.hands.log("", f"Left out a message for {name}, which is not in this pipeline any more", "warn")
        self.kit.queue.ack(message)


def _apart(messages: list[Message]) -> list[list[Message]]:
    """Grupos que andam juntos: avisos e páginas da mesma fonte. O que já voltou uma vez vai sozinho, para não levar outro junto se derrubar o
    processo de novo."""
    groups: dict[Any, list[Message]] = {}
    for message in messages:
        together = message.body.get("t") in ("event", "rows") and message.deliveries == 1
        groups.setdefault(message.body["source"] if together else message.id, []).append(message)
    return list(groups.values())
