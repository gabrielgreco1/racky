"""O freio de gasto. São três, e nenhum perde um evento que já entrou.

1. O dia: até `limits.events_per_day` mensagens trabalhadas. O resto espera na fila até a meia-noite (UTC) e segue sozinho.
2. O alarme `money`: um dia de trabalho passou de tantos dólares. Para o trabalho e as tarefas; o que chega continua guardado.
3. O alarme `flood`: dez vezes o teto do dia em pedidos. Fecha o endereço, e a AWS recusa quem chega sem rodar nada.
Os dois alarmes ficam fora do nosso código, para valer mesmo quando o defeito é nele. Depois deles só uma pessoa liga de novo, e quem ligou
sem consertar é parado outra vez: um alarme só avisa quando muda de estado, então uma vez por dia eles voltam ao começo (`Switches.arm`).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

from racky.model import Pipeline
from racky.places.aws.api import Access
from racky.places.aws.ports import FargateJobs
from racky.ports import PlaceError, State

PART = "brake"
FLOOD = 10  # vezes o teto do dia
_DAY = 86400


def limit(pipeline: Pipeline) -> int:
    most = pipeline.limits.get("events_per_day", 20_000)
    if type(most) is not int or most < 1:
        raise PlaceError('"events_per_day" in "limits" must be a whole number above zero.')
    return most


class Day:
    """A conta do dia, uma para todas as cópias da função."""

    def __init__(self, state: State, limit: int, now: Callable[[], float] = time.time):
        self._state, self._limit, self._now = state, limit, now

    def wait(self, more: int = 0) -> int:
        """Soma `more` e devolve quantos segundos esperar: 0 enquanto ainda cabe no dia."""
        now = self._now()
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        if more:
            total = self._state.add(PART, today, {"runs": more}, ttl=3 * _DAY)["runs"]
        else:
            doc = self._state.get(PART, today)
            total = doc.data["runs"] if doc else 0
        if total <= self._limit:
            return 0
        if total - more <= self._limit:  # só quem passou do teto avisa
            logging.error("This pipeline reached its limit of %s events for today. The rest waits until midnight UTC.", f"{self._limit:,}")
        return _DAY - int(now % _DAY)


class Switches:
    """As chaves que ligam e desligam um pipeline sem apagar nada."""

    def __init__(self, access: Access, names: Mapping[str, str], jobs: FargateJobs | None):
        self._access, self._names, self._jobs = access, names, jobs

    def door(self, open: bool) -> None:
        """O endereço público. Pipeline sem webhook não tem."""
        if "receive" in self._names:
            path = f"/2021-10-31/functions/{self._names['receive']}/url"
            self._change("UpdateFunctionUrlConfig", path, {"AuthType": "NONE" if open else "AWS_IAM"})

    def belt(self, on: bool) -> None:
        """A ligação da fila com a função que trabalha."""
        self._change("UpdateEventSourceMapping", f"/2015-03-31/event-source-mappings/{self._names['mapping']}", {"Enabled": on})

    def stop_jobs(self) -> None:
        for job in self._jobs.running() if self._jobs else ():
            self._jobs.stop(job)

    def arm(self) -> None:
        """Os alarmes voltam ao começo. Se o gasto continua, a AWS percebe em um minuto e avisa de novo."""
        for alarm in self._names["alarms"].split(","):
            form = {"Action": "SetAlarmState", "Version": "2010-08-01", "AlarmName": alarm, "StateValue": "OK", "StateReason": "A new day"}
            self._access.ask("SetAlarmState", "monitoring", "POST", self._access.address("monitoring") + "/", form=form)

    def _change(self, operation: str, path: str, fields: dict[str, Any]) -> None:
        self._access.ask(operation, "lambda", "PUT", self._access.address("lambda") + path, json=fields)
