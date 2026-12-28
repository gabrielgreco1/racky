"""Quanto um pipeline custa por mês no Azure, em faixa. São os preços públicos de dezembro de 2026, em dólar e sem imposto.

A ponta de baixo desconta o que o Azure dá de graça todo mês; a de cima não, porque isso vale para a assinatura inteira e outro app pode já
ter gastado. As contas são sobre um uso suposto, que o plano diz com todas as letras.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from racky.model import Pipeline, Timing
from racky.places.azure.fix import JOBS, POLL

_GB_SECOND = {"eastus2": 0.000026, "brazilsouth": 0.000037}  # memória de função; região sem preço conferido usa o mais caro
_RUN = 0.40 / 1_000_000
_JOB_SECOND = 0.000024 + 2 * 0.000003                        # contêiner de 1 vCPU e 2 GiB
_FREE_GB_SECONDS, _FREE_RUNS, _FREE_JOB_SECONDS = 100_000, 250_000, 180_000
_LOOK = 0.004 / 10_000                                       # uma olhada do Azure numa fila do conserto
_REST = {"live": (0.5, 1.0), "runs": (0.1, 0.3)}             # armazenamento, fila, cofre e logs

_MONTH = 30 * 86_400
EVENTS = 40_000                                              # por mês, num pipeline ao vivo
_RECEIVE, _WORK, _CLOCK, _POLL = 1.0, 1.5, 1.5, 3.0          # segundos; o Azure cobra no mínimo um
_IDLE = 1.0                                                  # o minuto em que o relógio só olha e volta, que no modo runs são quase todos
_STEP, _JOB = 30.0, 300.0                                    # segundos de um nó curto, no modo runs, e de um longo
_ARRIVALS = 900                                              # corridas por mês abertas por eventos


@dataclass(frozen=True, slots=True)
class Price:
    words: str    # "US$ 1 to 4 a month"
    counts: str   # o uso suposto
    alarm: int    # quanto num mês já é estranho


def price(pipeline: Pipeline, region: str, memory: int, fixing: bool = False) -> Price:
    """`memory` é a de cada função, em MB. O relógio toca a cada minuto nos dois modos. `fixing`: com o conserto de Mac fechado. Parado, ele
    não tem nenhum contêiner aberto, mas o Azure olha as filas dele o mês inteiro, e cobra cada olhada."""
    ticks = _MONTH / 60
    if pipeline.mode == "live":
        polls = sum(_times(node.timing) for node in pipeline.nodes if node.timing and node.runs == "function")
        away = sum(_times(node.timing) for node in pipeline.nodes if node.timing and node.runs != "function")
        doors = EVENTS if any(node.webhook for node in pipeline.nodes) else 0
        looks = away * (1 + _JOB / 60)  # quem toma conta do contêiner olha uma vez por minuto
        runs = doors + EVENTS + ticks + polls + looks
        seconds = doors * _RECEIVE + EVENTS * _WORK + ticks * _CLOCK + polls * _POLL + looks
        jobs = away * _JOB
        counts = f"The price counts {EVENTS:,} events a month{', and 5 minutes each time the container job runs' if away else ''}."
    else:
        starts = _starts(pipeline)
        short = sum(node.runs == "function" for node in pipeline.nodes)
        runs = ticks + starts * (short + 1)
        seconds = ticks * _IDLE + starts * (short * _STEP + 1)
        jobs = starts * (len(pipeline.nodes) - short) * _JOB
        counts = f"The price counts {starts:,.0f} runs a month, 30 seconds for a short step and 5 minutes for a long one."
    space = seconds * memory / 1024
    each = _GB_SECOND.get(region, max(_GB_SECOND.values()))
    low, high = _REST[pipeline.mode]
    low += max(0.0, space - _FREE_GB_SECONDS) * each + max(0.0, runs - _FREE_RUNS) * _RUN + max(0.0, jobs - _FREE_JOB_SECONDS) * _JOB_SECOND
    high += space * each + runs * _RUN + jobs * _JOB_SECOND
    if fixing:
        looks = len(JOBS) * _MONTH / POLL * _LOOK
        low, high = low + looks, high + looks
        counts += (f" The fix with the Mac closed has nothing running until something breaks. Azure looks at its two queues every {POLL} "
                   f"seconds, which costs about US$ {looks:.2f} a month.")
    return Price(_words(low, high), counts, max(10, 2 * math.ceil(high)))


def _starts(pipeline: Pipeline) -> float:
    timings = [timing for timing in (pipeline.schedule, *(node.timing for node in pipeline.nodes)) if timing]
    return sum(map(_times, timings)) + (_ARRIVALS if any(node.webhook for node in pipeline.nodes) else 0)


def _times(timing: Timing) -> float:
    """Vezes por mês."""
    return _MONTH / timing.every if timing.every else _MONTH / 86_400 * len(timing.days or range(7)) / 7


def _words(low: float, high: float) -> str:
    least, most = round(low), math.ceil(high)
    if least < 1:
        return f"Under US$ {most:,} a month"
    return f"About US$ {most:,} a month" if least >= most else f"US$ {least:,} to {most:,} a month"
