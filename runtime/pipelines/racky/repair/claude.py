"""Chama o Claude pelo endereço da própria nuvem da pessoa, sem SDK e sem chave de API: quem assina cada pedido é a identidade do pensador.

O corpo é o mesmo da Messages API nas três nuvens; muda onde vai o modelo e a versão (lido em platform.claude.com em 2026-12-28):
- `bedrock`: InvokeModel. O modelo está no endereço, e a versão vai no corpo.
- `vertex`: rawPredict. Igual, com a versão da API.
- `foundry`: /anthropic/v1/messages. O modelo vai no corpo, e a versão no cabeçalho.

O dinheiro é contado aqui, antes de gastar: um pedido só sai se o pior caso dele cabe no que falta. Um que saiu e não voltou conta o pior caso.
"""

from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from racky import http
from racky.repair import box

MODEL, VERSION, EFFORT = "claude-opus-5-6", "2026-10-21", "medium"
PRICES = Path(__file__).with_name("prices.json")
MOST_OUT, LEAST_OUT = 16_000, 4_000   # tokens de uma resposta. Com menos que o mínimo ela viria cortada, e paga
SPARE = 1_500        # tokens que o serviço põe por conta dele: as instruções das ferramentas e as marcas de cada mensagem
TRIES, LOST = 5, 2   # pedidos recusados, e pedidos sem resposta, até desistir
PATIENCE = 300.0     # segundos de uma resposta
SOONEST = 20.0       # com menos tempo que isto não vale começar outra
_NOT_SENT = ("the address was not found", "the connection was refused")   # nem saiu daqui: ninguém cobra

Doc = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Endpoint:
    """`url` já diz o modelo onde aquela nuvem o quer no caminho. `headers(method, url, body)`: os cabeçalhos assinados para aquele pedido."""

    url: str
    shape: Literal["bedrock", "vertex", "foundry"]
    headers: Callable[[str, str, bytes], dict[str, str]]


class Stopped(Exception):
    """O conserto acaba aqui. O texto é a frase que a pessoa lê."""


@dataclass(slots=True)
class Client:
    """Uma conversa. `usd`: tudo que ela pode gastar. `until`: a hora de `clock` em que ela tem de ter acabado."""

    endpoint: Endpoint
    usd: float
    until: float
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    limit: str = "Stopped at your limit for today."
    spent: float = 0.0
    tokens: dict[str, int] = field(default_factory=lambda: dict.fromkeys(("in", "out", "cache_write", "cache_read"), 0))
    _known: int = 0      # tokens da conversa até a última resposta, contados pelo serviço
    _heard: int = 0      # mensagens que já estavam nela

    def ask(self, system: str, tools: Sequence[Doc], messages: Sequence[Doc]) -> Doc:
        """A próxima mensagem do Claude, conferida. `messages` só cresce: ele recusa uma conversa em que algo de antes mudou."""
        refused = lost = 0
        while True:
            price = self._price()
            before = self._most_in(system, tools, messages) * max(price["input"], price["cache_write"])
            out = min(MOST_OUT, int((self.usd - self.spent - before) / price["output"]))
            if out < LEAST_OUT:
                raise Stopped(self.limit)
            left = self.until - self.clock()
            if left < SOONEST:
                raise Stopped("Claude did not finish in time.")
            try:
                answer = self._send(self._body(system, tools, messages, out), min(PATIENCE, left))
            except http.Unreachable as error:
                if error.reason not in _NOT_SENT:
                    self.spent += before + out * price["output"]
                lost += 1
                if lost > LOST:
                    raise Stopped("Claude could not be reached from your cloud.") from None
                self._wait(_backoff(lost))
                continue
            if answer.status == 200:
                if message := _message(answer.body):
                    self._count(message["usage"], price, len(messages))
                    return message
                self.spent += before + out * price["output"]   # respondeu pela metade: pode ter sido cobrada inteira
                lost += 1
                if lost > LOST:
                    raise Stopped("Claude answered with something that could not be read.")
                continue
            if answer.status in (408, 504):   # desistiu de esperar no meio: quem cobra pode ter cobrado
                self.spent += before + out * price["output"]
            refused += 1
            self._wait(_again(answer, refused))

    # O pedido ----------------------------------------------------------------------------------------------------------------------------
    def _body(self, system: str, tools: Sequence[Doc], messages: Sequence[Doc], out: int) -> bytes:
        whole: Doc = {"max_tokens": out, "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                      "tools": list(tools), "messages": _marked(messages), "output_config": {"effort": EFFORT}}
        whole |= {"bedrock": {"anthropic_version": "bedrock-2023-05-31"}, "vertex": {"anthropic_version": VERSION},
                  "foundry": {"model": MODEL}}[self.endpoint.shape]
        return json.dumps(whole, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")

    def _send(self, body: bytes, timeout: float) -> http.Response:
        headers = {"content-type": "application/json", **({"anthropic-version": VERSION} if self.endpoint.shape == "foundry" else {})}

        def sign(request: http.Request) -> None:
            request.headers.update({name.lower(): value for name, value in self.endpoint.headers(request.method, request.url, request.body).items()})
        client = http.Client(auth=sign, tries=1, max_body=20 * 1024 * 1024)
        try:
            return client.post(self.endpoint.url, data=body, headers=headers, ok=range(100, 600), timeout=timeout)
        finally:
            client.close()

    def _wait(self, seconds: float) -> None:
        if self.clock() + seconds > self.until - SOONEST:
            raise Stopped("Claude is too busy right now.")
        self.sleep(seconds)

    # O dinheiro --------------------------------------------------------------------------------------------------------------------------
    def _price(self) -> dict[str, float]:
        """Dólares por token neste endereço: um que não é o global cobra a mais."""
        kept = json.loads(PRICES.read_text("utf-8"))
        mine, url = kept[self.endpoint.shape], self.endpoint.url
        world = self.endpoint.shape == "foundry" or "/model/global." in url or "/locations/global/" in url
        return {name: mine[name] * (1.0 if world else mine["regional"]) / kept["per"] for name in ("input", "cache_write", "cache_read", "output")}

    def _most_in(self, system: str, tools: Sequence[Doc], messages: Sequence[Doc]) -> int:
        """Quantos tokens podem entrar, no máximo: um token nunca tem menos de um byte. Do que ele já leu se sabe a conta certa; o que ele escreveu
        por último está nela, com o que pensou e não mostrou."""
        new = messages[self._heard + 1:] if self._known else [system, list(tools), *messages]
        return self._known + len(json.dumps(new, ensure_ascii=False).encode("utf-8", "replace")) + SPARE

    def _count(self, usage: Mapping[str, int], price: Mapping[str, float], heard: int) -> None:
        for name, field_, cost in (("in", "input_tokens", "input"), ("out", "output_tokens", "output"),
                                   ("cache_write", "cache_creation_input_tokens", "cache_write"), ("cache_read", "cache_read_input_tokens", "cache_read")):
            self.tokens[name] += usage[field_]
            self.spent += usage[field_] * price[cost]
        self._known, self._heard = sum(usage.values()), heard


def _marked(messages: Sequence[Doc]) -> list[Doc]:
    """Com as marcas do que vale guardar para a próxima vez: até a última mensagem nossa, e até a de antes dela. Mudar uma marca de lugar não muda a
    conversa."""
    ours = [at for at, one in enumerate(messages) if one["role"] == "user"][-2:]
    return [{**one, "content": [*one["content"][:-1], {**one["content"][-1], "cache_control": {"type": "ephemeral"}}]} if at in ours else one
            for at, one in enumerate(messages)]


def _message(body: bytes) -> Doc | None:
    """A resposta, se ela é uma mensagem inteira. `usage` volta só com as quatro contas."""
    try:
        found = json.loads(body)
        content, usage = found["content"], found["usage"]
        sums = {name: usage.get(name) or 0 for name in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
        whole = (isinstance(found["stop_reason"], str) and isinstance(content, list) and all(isinstance(one, dict) and isinstance(one.get("type"), str)
                 for one in content) and all(type(one) is int and one >= 0 for one in sums.values()) and sums["output_tokens"] > 0)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None
    return {"content": content, "stop_reason": found["stop_reason"], "usage": sums} if whole else None


def _again(answer: http.Response, tries: int) -> float:
    """Quanto esperar para pedir de novo, ou por que não adianta."""
    try:
        said = json.loads(answer.body)
        error = said.get("error") if isinstance(said.get("error"), dict) else said     # a Bedrock diz só {"message"}
        text, details = str(error.get("message") or ""), error.get("details") or {}
    except (ValueError, AttributeError, RecursionError):
        text, details = "", {}
    told = answer.headers.get("x-should-retry")
    if isinstance(details, dict) and details.get("error_code") == "enforced_spend_limit_reached":
        raise Stopped("The spending limit of your cloud for Claude was reached.")
    if answer.status in (400, 403) and re.search("data[ -](retention|sharing)", text, re.IGNORECASE):
        raise Stopped("Your cloud account has to allow 30-day data retention before it can use this Claude model.")
    if not (answer.status in (408, 409, 429) or answer.status >= 500) or told == "false":
        raise Stopped(f"Your cloud did not let the repair use Claude ({answer.status}). {box.short(text, 200)}".strip())
    if tries >= TRIES:
        raise Stopped("Claude is too busy right now.")
    asked = http.retry_after(answer.headers)
    return _backoff(tries) if asked is None else asked


def _backoff(tries: int) -> float:
    return min(30.0, 2.0 ** tries) * (0.75 + random.random() * 0.5)
