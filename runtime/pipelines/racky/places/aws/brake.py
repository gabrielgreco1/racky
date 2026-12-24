"""O freio de gasto da AWS, que só diminui quantos lotes trabalham ao mesmo tempo. O endereço nunca fecha e nada que chegou se perde.

Quem conta os eventos do dia e pausa é o motor. Isto vale para quando o defeito é nele: um laço que não para de gastar. Um alarme só avisa
quando muda de estado, então uma vez por dia ele volta ao começo: se o gasto continua, a AWS percebe em um minuto e avisa de novo.
"""

from __future__ import annotations

from collections.abc import Mapping

from racky.places.aws.api import Access

_SLOW = 2  # o mínimo que a AWS aceita


def slow(access: Access, names: Mapping[str, str]) -> None:
    _workers(access, names, _SLOW)


def arm(access: Access, names: Mapping[str, str]) -> None:
    _workers(access, names, int(names["workers"]))
    form = {"Action": "SetAlarmState", "Version": "2010-08-01", "AlarmName": names["alarm"], "StateValue": "OK", "StateReason": "A new day"}
    access.ask("SetAlarmState", "monitoring", "POST", access.address("monitoring") + "/", form=form)


def _workers(access: Access, names: Mapping[str, str], most: int) -> None:
    url = f"{access.address('lambda')}/2015-03-31/event-source-mappings/{names['mapping']}"
    access.ask("UpdateEventSourceMapping", "lambda", "PUT", url, json={"ScalingConfig": {"MaximumConcurrency": most}})
