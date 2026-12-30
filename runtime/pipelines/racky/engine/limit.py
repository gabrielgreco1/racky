"""O teto do dia (`limits.events_per_day`): o que segura a conta da nuvem quando um app dispara sem parar.

`count/used:<dia>` = {"used", "more"}: o que já andou neste dia, no fuso do pipeline, e o que a pessoa deixou passar a mais. Passou do teto, o pipeline
pausa sozinho até a meia-noite: o que chega continua entrando e fica guardado, como em qualquer pausa.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from racky import model
from racky.engine import hold
from racky.engine.kit import DAY, USED

if TYPE_CHECKING:
    from racky.engine.core import Engine

STEP = 1000  # o teto dividido por isto: de quantas em quantas mensagens cada processo soma as dele


class Limit:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit
        self._day, self._mine = "", 0  # o que este processo já fez hoje e ainda não somou
        self._one = threading.Lock()

    def room(self, many: int) -> int:
        """Quantas destas mensagens cabem hoje. Somar uma por uma custaria uma gravação por evento, e o Firestore aceita uma por segundo no mesmo
        documento: o teto pode passar em um milésimo por processo, e nada mais."""
        pipeline, today = self._engine.pipeline, self._kit.day()
        limit = int(pipeline.limits.get("events_per_day", model.EVENTS_PER_DAY))
        with self._one:
            self._day, self._mine = today, (self._mine if self._day == today else 0) + many
            if self._mine < max(1, limit // STEP):
                return many
            mine, self._mine = self._mine, 0
        told = self._kit.state.add("count", USED + today, {"used": mine}, ttl=3 * DAY)
        out = min(many, told["used"] - limit - told.get("more", 0))
        if out <= 0:
            return many
        hold.reached(self._kit, limit, pipeline.zone)
        self._kit.state.add("count", USED + today, {"used": -out}, ttl=3 * DAY)  # estas ainda não andaram: contam quando andarem
        return many - out
