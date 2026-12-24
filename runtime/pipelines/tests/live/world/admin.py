"""O endereço de controle do mundo, para quem conduz a prova: estraga, conserta, anda o tempo e confere. Tem porta e chave próprias.

Quem constrói o pipeline não recebe esta chave. Sem ela tudo aqui responde 404 vazio, como se não houvesse nada.
"""

from __future__ import annotations

import base64
import datetime as dt
import hmac
import inspect
import secrets
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from tests.live.world.site import Answer, Ask, Site


class Admin(Site):
    name = "admin"
    largest = 64 * 1024 * 1024  # uma tabela inteira para comparar

    def __init__(self, reads: dict[str, Callable[[], Any]], acts: dict[str, Callable[..., Any]], port: int = 0):
        """`GET /nome` responde com `reads[nome]()`; `POST /nome` chama `acts[nome]` com o JSON do corpo como argumentos."""
        super().__init__(port)
        self.key, self.reads, self.acts = secrets.token_urlsafe(24), reads, acts

    def answer(self, ask: Ask) -> Answer:
        said = ask.headers.get("authorization", "").partition(" ")[2]
        if not hmac.compare_digest(said.encode(), self.key.encode()):
            return Answer(404)
        name = ask.path.strip("/")
        if ask.method == "GET" and name in self.reads:
            return Answer(200, {"result": plain(self.reads[name]())})
        if ask.method != "POST" or name not in self.acts:
            return Answer(404, {"error": f"GET {', '.join(self.reads)} or POST {', '.join(self.acts)}."})
        asked = ask.json() if ask.body else {}
        try:
            inspect.signature(self.acts[name]).bind(**asked)
        except TypeError as error:
            return Answer(400, {"error": f"{name}{inspect.signature(self.acts[name])}: {error}"})
        try:
            return Answer(200, {"result": plain(self.acts[name](**asked))})
        except (ValueError, TypeError, LookupError) as error:  # quem conduz a prova mandou outra coisa: não é defeito do mundo
            return Answer(400, {"error": f"{type(error).__name__}: {error}"})


def plain(value: Any) -> Any:
    """O que cabe em JSON: dinheiro e data viram texto."""
    if isinstance(value, dict):
        return {str(name): plain(one) for name, one in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(one) for one in value]
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return str(value) if isinstance(value, Decimal) else value


def files(asked: list[dict[str, str]]) -> list[tuple[str, bytes]]:
    """Anexos num pedido de controle: `[{"name": "a.csv", "base64": "..."}]`."""
    return [(one["name"], base64.b64decode(one["base64"])) for one in asked]
