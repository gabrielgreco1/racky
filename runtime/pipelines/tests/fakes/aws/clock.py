"""O EventBridge Scheduler: diz se uma expressão toca num minuto, no fuso dela."""

from __future__ import annotations

import datetime as dt
import re
import zoneinfo

_UNITS = {"minute": 1, "hour": 60, "day": 1440}


def fires(expression: str, zone: str, at: float) -> bool:
    """Só o que o Racky escreve: `rate(1 minute)` e `cron(minuto hora dia mês semana ano)`."""
    if rate := re.fullmatch(r"rate\((\d+) (\w+?)s?\)", expression):
        return int(at // 60) % (int(rate[1]) * _UNITS[rate[2]]) == 0
    minute, hour, _, _, week, _ = re.fullmatch(r"cron\((.+)\)", expression)[1].split()
    local = dt.datetime.fromtimestamp(at, zoneinfo.ZoneInfo(zone))
    return _fits(minute, local.minute) and _fits(hour, local.hour) and (week in "*?" or local.strftime("%a").upper() in week.split(","))


def _fits(field: str, value: int) -> bool:
    first, _, step = field.partition("/")
    return field in "*?" or value in ([int(first)] if not step else range(int(first), 60, int(step)))
