"""O fluxo ao vivo: cada tela assina tópicos e recebe o documento inteiro quando ele muda.

Uma tela lenta nunca atrasa outra nem enche a memória: de cada tópico só o documento mais novo espera; pulso velho é descartado.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from typing import Any

PING_SECONDS = 15.0
LOOK_SECONDS = 1.0       # de quanto em quanto tempo uma ligação parada confere se ainda há alguém do outro lado
MIN_GAP = 0.25          # um tópico repinta no máximo 4 vezes por segundo
MAX_PULSES = 6          # por fluxo e por segundo; o resto só aparece na contagem


def line(message: dict[str, Any]) -> bytes:
    """Só ASCII: há leitor que parte a linha em U+2028 e U+0085, e um deles vem dentro de um texto de fora."""
    return json.dumps(message, separators=(",", ":")).encode() + b"\n"


class Listener:
    def __init__(self, topics: list[str], clock: Callable[[], float] = time.monotonic):
        self.topics = list(dict.fromkeys(topics))
        self._clock = clock
        self._ready = threading.Condition()
        self._docs: dict[str, dict[str, Any]] = {}
        self._sent: dict[str, float] = {}
        self._revs: dict[str, Any] = {}
        self._pulses: deque[dict[str, Any]] = deque(maxlen=MAX_PULSES)
        self._gone: list[str] = []
        self._closed = False

    def put(self, topic: str, doc: dict[str, Any]) -> None:
        with self._ready:
            if (doc.get("rev") or 0) >= (self._docs.get(topic, {}).get("rev") or 0):    # o da abertura fica pronto depois de um que mudou no meio
                self._docs[topic] = doc
            self._ready.notify()

    def gone(self, topic: str) -> None:
        """O que estava na tela não existe mais. Uma vez: só se algo dele já foi mandado."""
        with self._ready:
            if topic in self._revs or topic in self._docs:
                self._docs.pop(topic, None)
                self._revs.pop(topic, None)
                self._gone.append(topic)
                self._ready.notify()

    def pulse(self, topic: str, pulse: dict[str, Any]) -> None:
        with self._ready:
            self._pulses.append({"topic": topic, "pulse": pulse})
            self._ready.notify()

    def close(self) -> None:
        with self._ready:
            self._closed = True
            self._ready.notify()

    def ready(self) -> tuple[list[dict[str, Any]], float]:
        """O que já dá para mandar, e em quantos segundos olhar de novo."""
        with self._ready:
            now, wait = self._clock(), PING_SECONDS
            batch = [*self._pulses, *({"topic": topic, "gone": True} for topic in self._gone)]
            self._pulses.clear()
            self._gone.clear()
            for topic in list(self._docs):
                gap = self._sent.get(topic, -1e9) + MIN_GAP - now
                if gap > 0:
                    wait = min(wait, gap)
                    continue
                doc = self._docs.pop(topic)
                if doc.get("rev") is None or doc.get("rev") != self._revs.get(topic):
                    self._sent[topic], self._revs[topic] = now, doc.get("rev")
                    batch.append({"topic": topic, "doc": doc})
            return batch, wait

    def messages(self, alive: Callable[[], bool] = lambda: True) -> Iterator[dict[str, Any]]:
        """Para quem escreve na ligação. Acaba quando `close` é chamado ou `alive` nega."""
        last = self._clock()
        while True:
            with self._ready:
                batch, wait = self.ready()
                if not batch:
                    now = self._clock()
                    if self._closed:
                        return
                    if now - last >= PING_SECONDS:
                        batch.append({"ping": int(time.time())})
                    else:
                        self._ready.wait(min(wait, LOOK_SECONDS, last + PING_SECONDS - now))
            if not alive():
                return
            if batch:
                last = self._clock()
                yield from batch


class Hub:
    """Quem está olhando o quê. O serviço pergunta `watched()` e só trabalha para tela que existe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._listeners: list[Listener] = []

    def listen(self, topics: list[str]) -> Listener:
        listener = Listener(topics)
        with self._lock:
            self._listeners.append(listener)
        return listener

    def leave(self, listener: Listener) -> None:
        listener.close()
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def watched(self) -> set[str]:
        with self._lock:
            return {topic for listener in self._listeners for topic in listener.topics}

    def publish(self, topic: str, doc: dict[str, Any]) -> None:
        for listener in self._of(topic):
            listener.put(topic, doc)

    def pulse(self, topic: str, pulse: dict[str, Any]) -> None:
        for listener in self._of(topic):
            listener.pulse(topic, pulse)

    def gone(self, topic: str) -> None:
        for listener in self._of(topic):
            listener.gone(topic)

    def close(self) -> None:
        with self._lock:
            for listener in self._listeners:
                listener.close()

    def _of(self, topic: str) -> list[Listener]:
        with self._lock:
            return [listener for listener in self._listeners if topic in listener.topics]
