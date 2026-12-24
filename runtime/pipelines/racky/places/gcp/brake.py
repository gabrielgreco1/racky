"""O freio do dia: quantas vezes o trabalho pode rodar entre uma meia-noite e a outra (UTC)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable

from racky.model import Pipeline
from racky.ports import PlaceError, State

PART = "brake"
_DAY = 86400


def limit(pipeline: Pipeline) -> int:
    most = pipeline.limits.get("events_per_day", 20_000)
    if type(most) is not int or most < 1:
        raise PlaceError('"events_per_day" in "limits" must be a whole number above zero.')
    return most


class Brake:
    """O que passa do teto espera até a meia-noite: nada se perde, e um defeito não gasta sem fim.

    Um por processo. Só grava a conta de vez em quando: um teto não precisa ser exato, e uma gravação a cada mensagem dobraria o que ela custa.
    """

    EVERY = 20

    def __init__(self, state: State, limit: int, now: Callable[[], float]):
        self._state, self._limit, self._now = state, limit, now
        self._day = ""
        self._total = self._new = 0

    def wait(self) -> int:
        """Conta mais uma vez. Devolve quantos segundos esperar: 0 enquanto ainda cabe no dia."""
        now = self._now()
        today = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%d")
        fresh = today != self._day  # a primeira do dia já traz a conta dos outros processos
        if fresh:
            self._day, self._new = today, 0
        self._new += 1
        if fresh or self._new >= self.EVERY:
            self._total, self._new = self._state.add(PART, today, {"runs": self._new}, ttl=3 * _DAY)["runs"], 0
        return 0 if self._total + self._new <= self._limit else _DAY - int(now % _DAY)
