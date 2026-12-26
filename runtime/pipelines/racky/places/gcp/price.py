"""Quanto um pipeline custa por mês no Google Cloud, em faixa: preços públicos de dezembro de 2026 para us-central1, em dólar e sem imposto.

A ponta de baixo desconta o que o Google dá de graça todo mês; a de cima não, porque isso vale para a conta de cobrança inteira (no Firestore,
para o projeto inteiro) e outro sistema, ou outro pipeline, pode já ter gastado. Os preços das outras regiões não foram conferidos: a ponta de cima
conta com a faixa mais cara. Quantos pedidos um evento, uma pergunta, um passo e uma batida do relógio fazem ao Google foi contado com o motor de
verdade; quantos eventos chegam, quantas vezes um passo longo roda e quanto ele dura são supostos, e o plano diz quais.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from racky.model import Node, Pipeline, Timing
from racky.places.gcp import listing

EVENTS = 40_000  # por mês, num pipeline ao vivo
_REGION, _ELSEWHERE = "us-central1", 1.5
_PRICES = {  # um de cada
    "cpu": 0.000024, "memory": 0.0000025, "requests": 0.40 / 1e6,        # serviços do Cloud Run: vCPU por segundo, GiB por segundo
    "job_cpu": 0.000018, "job_memory": 0.000002,                         # jobs do Cloud Run
    "reads": 0.03 / 1e5, "writes": 0.09 / 1e5, "deletes": 0.01 / 1e5,    # Firestore
    "puts": 0.05 / 1e4, "gets": 0.004 / 1e4, "gigabytes": 0.020,         # Cloud Storage
    "opens": 0.03 / 1e4, "secrets": 0.06, "clocks": 0.10, "images": 0.10,  # Secret Manager, Cloud Scheduler e GB no Artifact Registry
}
_DAYS = 30.4
_FREE = {"reads": 50_000 * _DAYS, "writes": 20_000 * _DAYS, "deletes": 20_000 * _DAYS,  # do banco `(default)`, dia por dia
         "cpu": 180_000, "memory": 360_000, "requests": 2e6, "job_cpu": 240_000, "job_memory": 450_000, "opens": 10_000, "secrets": 6,
         "clocks": 3, "images": 0.5}
_TICKS = _DAYS * 1440
_ARRIVALS = 900                    # por mês: corridas abertas por um app, e vezes que os eventos ligam um contêiner só de um passo
_RECEIVE, _WORK, _TICK, _POLL = 0.2, 1.5, 1.0, 3.0  # segundos
_SHORT, _LONG = 30, 300            # segundos de um passo no modo `runs`
_START = 60                        # segundos para um job abrir a imagem do navegador


@dataclass(frozen=True, slots=True)
class Price:
    words: str   # "US$ 2 to 6 a month"
    counts: str  # o uso suposto


def price(pipeline: Pipeline, region: str, secrets: int) -> Price:
    fixed = {"secrets": secrets, "clocks": 1, "images": 1.1 if any(node.runs == "browser" for node in pipeline.nodes) else 0}
    dearer = 1 if region == _REGION else _ELSEWHERE
    if pipeline.mode == "live":
        events = min(EVENTS, listing.limit(pipeline) * 30)
        away = sum(_times(node.timing) if node.timing else _ARRIVALS for node in pipeline.nodes if node.runs != "function")
        long = f", and {away:,.0f} times of {_LONG // 60} minutes in a container of its own" if away else ""
        use, counts = _events(pipeline, events), f"The price counts {events:,} events a month{long}."
    else:
        runs = _runs(pipeline)
        use = _steps(pipeline, runs)
        counts = f"The price counts {runs:,.0f} runs a month, {_SHORT} seconds for a short step and {_LONG // 60} minutes for a long one."
    use |= fixed
    return Price(_words(_dollars(use, _FREE), _dollars(use) * dearer), counts)


def _events(pipeline: Pipeline, events: float) -> dict[str, float]:
    """Um mês ao vivo."""
    use = _clock()
    _add(use, events, cpu=_WORK, memory=_WORK, requests=2, reads=30, writes=22, deletes=3, puts=5, gets=1, gigabytes=8e-6 * 3, opens=1)
    if any(node.webhook for node in pipeline.nodes):
        _add(use, events, cpu=_RECEIVE, memory=_RECEIVE / 2, requests=1)
    polls = sum(_times(node.timing) for node in pipeline.nodes if node.timing)
    _add(use, polls, cpu=_POLL, memory=_POLL, requests=3, reads=43, writes=35, deletes=4, puts=5, gets=2, opens=2)
    for node in pipeline.nodes:
        if node.runs != "function":
            _away(use, node, _times(node.timing) if node.timing else _ARRIVALS)
    return use


def _steps(pipeline: Pipeline, runs: float) -> dict[str, float]:
    """Um mês de corridas. O passo longo e o do navegador ligam um contêiner só para eles."""
    use = _clock()
    for node in pipeline.nodes:
        _add(use, runs, requests=1, reads=17, writes=13, deletes=2, puts=3, gets=1, opens=1)
        if node.runs == "function":
            _add(use, runs, cpu=_SHORT, memory=2 * _SHORT)
        else:
            _away(use, node, runs)
    return use


def _away(use: dict[str, float], node: Node, times: float) -> None:
    """Um contêiner só dele. O serviço de sempre gasta um segundo para ligá-lo."""
    cpu, memory = (2, 4) if node.runs == "browser" else (1, 2)
    _add(use, times, cpu=1, memory=2, job_cpu=cpu * (_LONG + _START), job_memory=memory * (_LONG + _START))


def _runs(pipeline: Pipeline) -> float:
    timings = [timing for timing in (pipeline.schedule, *(node.timing for node in pipeline.nodes)) if timing]
    return sum(map(_times, timings)) + (_ARRIVALS if any(node.webhook for node in pipeline.nodes) else 0)


def _clock() -> dict[str, float]:
    use: dict[str, float] = {}
    _add(use, _TICKS, cpu=_TICK, memory=_TICK, requests=1, reads=12, writes=1)
    return use


def _add(use: dict[str, float], times: float, **each: float) -> None:
    for name, amount in each.items():
        use[name] = use.get(name, 0) + times * amount


def _dollars(use: Mapping[str, float], free: Mapping[str, float] | None = None) -> float:
    return sum(max(0.0, amount - (free or {}).get(name, 0)) * _PRICES[name] for name, amount in use.items())


def _times(timing: Timing) -> float:
    """Vezes por mês."""
    return _DAYS * 86_400 / timing.every if timing.every else _DAYS * len(timing.days or range(7)) / 7


def _words(low: float, high: float) -> str:
    if high < 1:
        return "Under US$ 1 a month"
    least, most = max(1, round(low)), math.ceil(high)
    return f"About US$ {most:,} a month" if least >= most else f"US$ {least:,} to {most:,} a month"
