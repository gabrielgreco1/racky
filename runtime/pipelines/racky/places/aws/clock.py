"""Os horários de um pipeline como o EventBridge Scheduler entende.

O relógio só acorda o motor: quem decide se era hora é `Timing.slots`. Acordar a mais não faz mal; acordar a menos perde a corrida.
"""

from __future__ import annotations

import datetime as dt
import math
import zoneinfo

from racky.model import DAYS, Timing

_YEARS = (2026, 2036)  # fixos, para o mesmo pipeline dar sempre o mesmo molde


def crons(timing: Timing) -> list[tuple[str, str]]:
    """As expressões e o fuso de cada uma."""
    if timing.every:
        return [(_every(timing.every), "UTC")]
    hour, minute = map(int, (timing.at or "00:00").split(":"))
    times = [(0, hour, minute), *sorted(_skipped(hour, minute, timing.zone))]
    return [(_daily(late, hour, minute, timing.days), timing.zone) for late, hour, minute in times]


def _every(seconds: int) -> str:
    """O motor conta os horários a partir de 1970, em UTC. Um cron que passe por todos eles precisa de um passo que caiba no dia e na
    hora."""
    step = math.gcd(seconds, 86400)
    if step % 3600:
        return f"cron(0/{math.gcd(step, 3600) // 60} * * * ? *)"
    return f"cron(0 0/{step // 3600} * * ? *)" if step < 86400 else "cron(0 0 * * ? *)"


def _daily(late: int, hour: int, minute: int, days: tuple[int, ...] | None) -> str:
    if days is None:
        return f"cron({minute} {hour} * * ? *)"
    names = ",".join(DAYS[day].upper() for day in sorted((day + late) % 7 for day in days))
    return f"cron({minute} {hour} ? * {names} *)"


def _skipped(hour: int, minute: int, zone: str) -> set[tuple[int, int, int]]:
    """Quando começa o horário de verão, a hora pulada não existe: o Scheduler não roda nesse dia e o motor espera pela hora seguinte.
    Devolve essa hora seguinte: (dias depois, hora, minuto)."""
    place, found = zoneinfo.ZoneInfo(zone), set()
    day, end = dt.date(_YEARS[0], 1, 1), dt.date(_YEARS[1], 12, 31)
    while day <= end:
        meant = dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=place)
        real = meant.astimezone(dt.timezone.utc).astimezone(place)
        if real.time() != meant.time():
            found.add(((real.date() - day).days, real.hour, real.minute))
        day += dt.timedelta(days=1)
    return found
