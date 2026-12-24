"""O freio de gasto. O Azure não tem um: o orçamento dele só manda e-mail, e horas depois.

Cada função conta quantas vezes rodou no dia (UTC). Se uma delas passar de `limits.events_per_day`, o app inteiro é desligado, e só volta
quando uma pessoa mandar. O que está na fila fica guardado; o que chega com o app desligado é recusado, e quem mandou tenta de novo.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable

from racky.model import Pipeline
from racky.places.azure.ports import Service
from racky.places.azure.sign import Sign
from racky.ports import PlaceError, State

PART = "brake"
_KEEP = 3 * 86400


class OverLimit(PlaceError):
    """Passou do teto do dia: não trabalha mais, e o app está sendo desligado."""


class Site:
    """Liga e desliga o app inteiro."""

    def __init__(self, address: str, sign: Sign):
        self._service = Service("Azure Functions", address, sign)

    def start(self) -> None:
        self._service.ask("POST", "/start", params={"api-version": "2024-04-01"}, repeat=True)

    def stop(self) -> None:
        self._service.ask("POST", "/stop", params={"api-version": "2024-04-01"}, repeat=True)


class Brake:
    """Um por processo. Junta as contas e grava de vez em quando: receber um webhook não espera por isso toda hora."""

    EVERY = 30.0   # segundos entre duas gravações
    MANY = 100     # ou tantas execuções

    def __init__(self, state: State, limit: int, stop: Callable[[], None], now: Callable[[], float] = time.time):
        self._state, self._limit, self._stop, self._now = state, limit, stop, now
        self._lock = threading.Lock()
        self._runs: Counter[str] = Counter()
        self._saved = 0.0
        self._over = ""   # o dia em que passou

    def count(self, function: str) -> None:
        """Chame no começo de cada execução. Lança `OverLimit` quando não é para trabalhar."""
        today = day(self._now())
        with self._lock:
            self._runs[function] += 1
            due = self._now() - self._saved >= self.EVERY or self._runs.total() >= self.MANY
            runs, self._runs = (dict(self._runs), Counter()) if due else ({}, self._runs)
            self._saved = self._now() if due else self._saved
        if runs:
            over = max(self._state.add(PART, today, runs, ttl=_KEEP).values()) > self._limit
            self._over = today if over else ""
            if over:
                self._off()
        if self._over == today:
            raise OverLimit(f"This pipeline ran more than {self._limit:,} times today, so Racky turned it off.")

    def _off(self) -> None:
        try:
            self._stop()
        except PlaceError as error:  # tenta de novo na próxima gravação; até lá este processo não trabalha
            logging.error("Racky could not turn this pipeline off: %s", error)


def limit(pipeline: Pipeline) -> int:
    """Quantas vezes por dia cada função pode rodar."""
    most = pipeline.limits.get("events_per_day", 20_000)
    if type(most) is not int or most < 1:
        raise PlaceError('"events_per_day" in "limits" must be a whole number above zero.')
    return most


def release(state: State, now: float) -> None:
    """Zera o dia: sem isto o app ligado de novo se desligaria na primeira execução."""
    state.delete(PART, day(now))


def day(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(at))
