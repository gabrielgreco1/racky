"""O que o lugar manda para a fila logo depois de criar o pipeline, e logo antes de apagar.

O endereço de um webhook só entra no app de lá de dentro, onde a credencial está. E a primeira pergunta de cada fonte não espera o horário: é ela
que traz o que já existia antes de hoje.
"""

from __future__ import annotations

from typing import Any

from racky.model import Pipeline

GOODBYE = 60  # segundos que `closing` tem para ser feito antes de a função sair


def opening(pipeline: Pipeline, address: str, code: str) -> list[dict[str, Any]]:
    """`address`: o endereço público do lugar, sem barra no fim. `code`: a versão que acabou de subir."""
    hooks = [{"t": "hook", "source": node.id, "on": True, "base": address, "code": code} for node in pipeline.of("source") if node.webhook]
    first = [{"t": "poll", "source": node.id, "slot": f"first-{code}", "code": code} for node in pipeline.of("source")
             if node.timing and node.timing.every and pipeline.mode == "live"]
    return [*hooks, *first]


def closing(pipeline: Pipeline, code: str) -> list[dict[str, Any]]:
    """Tira cada endereço do app, senão ele fica chamando um lugar que não existe mais."""
    return [{"t": "hook", "source": node.id, "on": False, "code": code} for node in pipeline.of("source") if node.webhook]
