"""Quanto um pipeline custa por mês, com os preços públicos da AWS para us-east-1 (tabelas de dezembro de 2026, na nota `aws.md`).

A faixa tem dois lados. De baixo: a conta ainda tem inteiras as quantias que a AWS nunca cobra, que são uma só para a conta toda. De cima:
outros sistemas da pessoa já gastaram essas quantias. O que um evento gasta foi medido com o motor de verdade: `tests/test_aws_cost.py`
reclama se a medida e os números daqui se afastarem. Quantos eventos e quanto dura um passo são supostos, e o plano diz quais.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from racky.model import Node, Pipeline, Timing

GB_SECOND = 0.0000133334                # da Lambda, em arm64
WRITE, READ = 0.625 / 1e6, 0.125 / 1e6  # do DynamoDB: um KB gravado, 4 KB lidos
CPU, MEMORY = 1, 4                      # vCPU e GB de um contêiner
PRICES = {
    "calls": 0.20 / 1e6,                # execuções da Lambda
    "gigabyte_seconds": GB_SECOND,
    "asks": 0.40 / 1e6,                 # pedidos à SQS
    "wakes": 1.00 / 1e6,                # do EventBridge Scheduler
    "writes": WRITE, "reads": READ,
    "puts": 0.005 / 1e3, "gets": 0.0004 / 1e3, "gigabytes": 0.023,  # do S3; a lista custa como um PUT
    "alarms": 0.10,                     # por métrica olhada
    "hours": CPU * 0.03238 + MEMORY * 0.00356 + 0.005,  # de um contêiner ligado, com o endereço IPv4
}
FREE = {"calls": 1e6, "gigabyte_seconds": 400_000, "asks": 1e6, "wakes": 14e6, "alarms": 10}  # por mês, somando a conta inteira

DAYS = 30.4
EVENTS = 40_000               # por mês, num pipeline ao vivo: a loja de exemplo da nota
_ARRIVALS = 900               # corridas por mês abertas por um app
_SHORT, _LONG = 30, 5 * 60    # segundos de um passo no modo `runs`
_IMAGE = 90                   # segundos para baixar a imagem do contêiner, que a AWS cobra
_IDLE = 648_000               # pedidos por mês que a própria Lambda faz à fila, mesmo vazia


@dataclass(frozen=True, slots=True)
class Use:
    """O que se gasta, por mês ou por vez. Soma e multiplica."""

    calls: float = 0
    gigabyte_seconds: float = 0
    asks: float = 0
    wakes: float = 0
    writes: float = 0
    reads: float = 0
    puts: float = 0
    gets: float = 0
    gigabytes: float = 0
    alarms: float = 0
    hours: float = 0

    def __add__(self, other: Use) -> Use:
        return Use(*(getattr(self, name) + getattr(other, name) for name in self.__slots__))

    def __mul__(self, times: float) -> Use:
        return Use(*(getattr(self, name) * times for name in self.__slots__))

    def dollars(self, free: Mapping[str, float]) -> float:
        return sum(max(0.0, getattr(self, name) - free.get(name, 0)) * price for name, price in PRICES.items())


@dataclass(frozen=True, slots=True)
class Price:
    words: str   # "US$ 2 to 3 a month"
    counts: str  # o uso suposto


def price(pipeline: Pipeline, memory: float, events: int) -> Price:
    """`memory` é a da função que trabalha, em GB, e `events` o teto por dia."""
    hooks = any(node.webhook for node in pipeline.nodes)
    still = Use(asks=_IDLE, alarms=4 if hooks else 3)
    if pipeline.mode == "live":
        fetches = [(node, _times(node.timing)) for node in pipeline.nodes if node.timing]
        month = sum((_once(node, 3, memory) * times for node, times in fetches), still + _tick(memory) * (DAYS * 1440))
        if hooks:
            full = month + event(memory) * events * DAYS
            month += event(memory) * EVENTS
            counts = (f"The price counts {EVENTS:,} events a month. With {events:,} a day, the most this pipeline works on, "
                      f"it is about US$ {math.ceil(full.dollars({})):,} a month.")
        else:
            counts = f"The price counts {sum(times for _, times in fetches):,.0f} fetches a month."
    else:
        timings = [timing for timing in (pipeline.schedule, *(node.timing for node in pipeline.nodes)) if timing]
        runs = sum(map(_times, timings)) + (_ARRIVALS if hooks else 0)
        month = sum((_once(node, _SHORT, memory) for node in pipeline.nodes), _tick(memory)) * runs + still
        counts = f"The price counts {runs:,.0f} runs a month, {_SHORT} seconds for a short step and {_LONG // 60} minutes for a long one."
    return Price(_words(month.dollars(FREE), month.dollars({})), counts)


def event(memory: float) -> Use:
    """Um aviso que chega sozinho, da porta até o destino. O cru fica 90 dias no S3."""
    return Use(calls=2, gigabyte_seconds=0.05 + memory, asks=4, writes=27, reads=24, puts=4, gets=1, gigabytes=8e-6 * 3)


def most(events: int) -> int:
    """O teto em dólares de um dia de trabalho, para `events` eventos por dia: umas seis vezes o que eles custam quando tudo vai bem."""
    return max(1, math.ceil(events * 0.00015))


def _tick(memory: float) -> Use:
    return Use(calls=1, gigabyte_seconds=0.3 * memory, asks=0.2, wakes=1, writes=1, reads=13)


def _once(node: Node, seconds: float, memory: float) -> Use:
    """Uma busca, ou um passo de uma corrida. O que não cabe na função liga um contêiner só para isso."""
    each = Use(calls=3, asks=9, writes=45, reads=35, puts=5, gets=2)
    if node.runs == "function":
        return each + Use(gigabyte_seconds=seconds * memory)
    return each + Use(gigabyte_seconds=memory, hours=(_LONG + _IMAGE) / 3600)


def _times(timing: Timing) -> float:
    """Vezes por mês."""
    return DAYS * 86400 / timing.every if timing.every else DAYS * len(timing.days or range(7)) / 7


def _words(low: float, high: float) -> str:
    if high < 1:
        return "Under US$ 1 a month"
    least, top = max(1, round(low)), math.ceil(high)
    return f"About US$ {top:,} a month" if least >= top else f"US$ {least:,} to {top:,} a month"
