"""O motor: uma classe que recebe, trabalha, acerta o relógio e roda corridas, igual na AWS, no Google Cloud, no Azure e no Mac.

Tudo aqui é "pelo menos uma vez": qualquer ponto pode morrer e repetir, e o resultado final é o mesmo. Quem explica como é cada módulo:
`desk` (uma tarefa, uma vez), `rows` (a linha guardada), `match` (a mesma pessoa), `flush` (o destino), `runs` (corridas), `books` (os números).
"""

from __future__ import annotations

import contextlib
import math
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from typing import Any

from racky import model
from racky.engine import clock, hold, shape, trace
from racky.engine.alerts import Alerts
from racky.engine.away import Away
from racky.engine.books import Books, Tally
from racky.engine.dates import Dates, woke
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
from racky.engine.newer import Newer
from racky.engine.poll import Poll
from racky.engine.runs import Runs
from racky.engine.swap import Swap
from racky.engine.trial import Trial
from racky.engine.turns import Turns
from racky.ports import Message, Place, PlaceError

__all__ = ["Engine", "WebRequest", "WebResponse"]

STRAY = 10  # entregas até desistir de uma mensagem que não é de nenhuma parte do pipeline
STOPPED = "The engine stopped in the middle of something"


class Engine:
    def __init__(self, place: Place, pipeline: model.Pipeline, code: Code, now: Callable[[], float] = time.time):
        self.place, self.code, self.now = place, code, now
        self.kit = Kit(place, now, version=lambda: self.swap.version, zone=lambda: self.pipeline.zone)
        self.swap = Swap(self, pipeline, place.info.get("version") or "")
        self.turns, self.desk = Turns(self.kit), Desk(self.kit)
        self.books = Books(self.kit, self.desk, self.turns)
        self.keep = Keep(self.kit, lambda: self.pipeline)
        self.hands = Hands(self.kit, code, lambda: self.pipeline)
        self.landing, self.live, self.flush = Landing(self), Live(self), Flush(self)
        self.poll, self.runs, self.clock, self.alerts = Poll(self), Runs(self), clock.Clock(self), Alerts(self)
        self.door, self.hooks, self.away, self.limit, self.newer = Door(self), Hooks(self), Away(self), Limit(self), Newer(self)
        self.dates = Dates(self)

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
        other = any(message.body["t"] == "poll" or message.body.get("code") not in (None, self.swap.version) for message in messages)  # o cursor não volta sozinho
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
        """Um exemplo pelo caminho inteiro, sem deixar nada nem chamar destino nenhum. O que entra e o que sai: `Trial.send`."""
        self.swap.look(now=True)
        with self.swap.under():
            return Trial(self).send(self.pipeline.node(source), sample)

    def release(self, incident: str) -> int:
        """Depois do conserto: devolve à fila tudo que este incidente segurou, e diz quantos eventos e linhas são. Um destino que esperava com as
        linhas na porta tenta de novo já, e as corridas que pararam por ele continuam."""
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

    def again(self, incident: str, apps: Collection[str]) -> None:
        """Depois de código novo em quem lê estes apps: o que veio deles desde que este erro começou foi lido errado, e é lido de novo já. O mesmo desde que
        sumiu a primeira das colunas que faltam neles: o mesmo conserto costuma trazer todas. Um aviso está guardado como chegou, e só passa outra vez."""
        self.swap.look(now=True)
        with self.doing():
            doc = self.kit.state.get("incident", incident) if incident else None
            since: dict[str, float] = {}
            for node in self.pipeline.of("source"):
                if node.connector not in apps and not (doc and doc.data["node"] == node.id):
                    continue
                lost = {id: one.data for id in shape.lost(self.kit, node.id) if (one := self.kit.state.get("incident", id))}
                for id, about in lost.items():
                    self._say(about, "mended")
                    if id != incident:
                        hold.release(self.kit, id)
                began = [about["first"] for about in lost.values()]
                if doc and (node.timing or doc.data["kind"] == "shape"):  # nos outros erros a corrida parou, e continua de onde estava
                    began.append(doc.data["first"])
                if began:
                    since[node.id] = min(began)
            self._ask(since)

    def _ask(self, since: Mapping[str, float]) -> None:
        """Pergunta de novo a estas fontes tudo que veio desde então."""
        nodes = [self.pipeline.node(id) for id in since]
        for node in nodes:
            if node.timing:
                self.poll.again(node, since[node.id])
        if self.pipeline.mode == "runs":
            self.runs.again({node.id: since[node.id] for node in nodes if not node.triggers})

    def _back_again(self, node: model.Node, incident: str, since: float) -> None:
        """O app voltou sozinho a mandar uma coluna. O que veio sem ela nesse meio-tempo ele diz de novo; se só ele manda, fica como chegou, e anotado."""
        about = self.kit.state.get("incident", incident)
        self.hands.log(node.id, f"{node.title} sends {about.data['field'] if about else 'a field'} again", "info")
        if node.timing or self.pipeline.mode == "runs" and not node.triggers:
            doc = self.kit.state.get("cursor", node.id)
            if doc and doc.data.get("cursor") is not None:  # quem lê sempre tudo já trouxe tudo
                self._ask({node.id: since})
            hold.discard(self.kit, self.desk, incident, self.now() + 60)

    def _say(self, about: Mapping[str, Any], word: str) -> None:
        tally = Tally(self.kit.day())
        shape.tell(tally.data, about, word)
        self.desk.note(tally.data)

    def discard(self, incident: str, by: str = "") -> int:
        """Joga fora o que este incidente segurou, sem volta, e diz quantos eventos e linhas eram. O de uma coluna que sumiu fecha, e ela pode faltar daí em
        diante: as linhas já passaram sem ela, e nada se perde. Se ela já voltou, as que vieram sem ficam como estão. `by`: quem mandou, para o registro."""
        if incident == clock.DEAD_LETTERS:
            raise ValueError("These can only be sent again.")
        self.swap.look(now=True)
        with self.doing():
            many, about = hold.discard(self.kit, self.desk, incident, self.now() + 60), self.kit.state.get("incident", incident)
            if about and about.data["kind"] == "shape" and about.data["state"] == "open":
                if not about.data.get("back"):
                    self._say(about.data, "fine")
                self.hands.log(about.data["node"], f"{by or 'Someone'} said it is fine: {about.data['title']}", "warn")
            elif many:
                self.newer.forget(incident)
                self.hands.log(about.data["node"] if about else "", f"{by or 'Someone'} discarded {many} row{'' if many == 1 else 's'}: "
                               f"{about.data['title'] if about else incident}", "warn")
            return many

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
        left = 0 if paused else self.limit.room(sum(not _free(message.body) for message in messages))
        go, stay = [], []
        for message in messages:
            free = message.body["t"] == "hook" if paused else _free(message.body)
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
        """Num pipeline de corridas o relógio pode só passar amanhã: quem trabalha por último não deixa nada por somar. Nem quem soltou o que esperava."""
        self.books.settle() if self.desk.freed() or self.pipeline.mode == "runs" else self.books.fold()

    def _some(self, messages: list[Message], deadline: float) -> set[str]:
        """Faz um grupo de mensagens do mesmo tipo. Devolve os destinos que ficaram com linhas para descarregar."""
        body, first = messages[0].body, messages[0]
        if body["t"] == "node":  # o código é o da corrida, que pode não ser o de agora
            self.runs.work(first, deadline)
            return set()
        if body["t"] == "resume":
            self.runs.let_go(body["run"], body["incident"], body["rows"])
            self.kit.queue.ack(first)
            return set()
        if body["t"] == "hook":  # a fonte pode já ter saído do pipeline
            self.hooks.work(first, deadline)
            return set()
        if body["t"] == "newer":
            self.newer.work(first, deadline)
            return set()
        node = next((node for node in self.pipeline.nodes if node.id == (body.get("source") or body.get("to") or body.get("node"))), None)
        if node is None or woke(body) and not node.code:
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
            case "again":
                self._back_again(node, body["incident"], body["since"])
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


def _free(body: dict[str, Any]) -> bool:
    """Não conta para o teto do dia: nada de novo chegou."""
    return body["t"] in ("hook", "flush", "newer", "again", "resume") or "probe" in body


def _apart(messages: list[Message]) -> list[list[Message]]:
    """Grupos que andam juntos: avisos e páginas da mesma fonte. O que já voltou uma vez vai sozinho, para não levar outro junto se derrubar o
    processo de novo."""
    groups: dict[Any, list[Message]] = {}
    for message in messages:
        together = message.body.get("t") in ("event", "rows") and message.deliveries == 1 and not woke(message.body)
        groups.setdefault(message.body["source"] if together else message.id, []).append(message)
    return list(groups.values())
