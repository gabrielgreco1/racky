"""Quem somos para o Azure: um token curto por serviço, e nenhuma senha guardada.

Dentro da nuvem o token é da identidade do pipeline, pedido ao endereço local que o Functions e o Container Apps oferecem. No Mac é do
login que a pessoa fez no `az`. Quem usa (`ports.py`, `deploy.py`) não sabe de qual dos dois ele veio.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from racky.http import RETRY, Client, HTTPError, Request, Unreachable
from racky.places.base import Command, CommandFailed, SignInNeeded
from racky.ports import PlaceError, Unavailable

STORAGE = "https://storage.azure.com/"
VAULT = "https://vault.azure.net"
MANAGEMENT = "https://management.azure.com/"
LOGS = "https://api.loganalytics.azure.com"
CLAUDE = "https://ai.azure.com"
_EARLY = 300.0  # troca o token cinco minutos antes de ele vencer

# O `az` sem perguntar nada, sem instalar extensão sozinho e sem mandar estatística de uso.
AZ = {"AZURE_CORE_COLLECT_TELEMETRY": "no", "AZURE_CORE_ONLY_SHOW_ERRORS": "yes", "AZURE_CORE_NO_COLOR": "yes",
      "AZURE_CORE_SURVEY_MESSAGE": "no", "AZURE_EXTENSION_USE_DYNAMIC_INSTALL": "no"}


@dataclass(frozen=True, slots=True)
class Token:
    value: str = field(repr=False)
    expires: float  # segundos desde 1970


Ask = Callable[[str], Token]
Sign = Callable[[Request], None]


class Signer:
    """Guarda um token por serviço e assina os pedidos com ele. Seguro entre threads."""

    def __init__(self, ask: Ask, now: Callable[[], float] = time.time):
        self._ask = ask
        self._now = now
        self._held: dict[str, Token] = {}
        self._lock = threading.Lock()

    def token(self, resource: str) -> str:
        with self._lock:
            held = self._held.get(resource)
            if held is None or held.expires - self._now() < _EARLY:
                held = self._held[resource] = self._ask(resource)
            return held.value

    def bearer(self, resource: str) -> Sign:
        def sign(request: Request) -> None:
            request.headers["authorization"] = f"Bearer {self.token(resource)}"
        return sign


def managed(env: Mapping[str, str] = os.environ) -> Ask:
    """A identidade do pipeline: o Functions e o Container Apps oferecem o mesmo endereço local, com um cabeçalho que só o processo sabe."""
    client = Client(timeout=10)

    def ask(resource: str) -> Token:
        try:
            query = {"resource": resource, "api-version": "2019-08-01", "client_id": env["AZURE_CLIENT_ID"]}
            answer = client.get(env["IDENTITY_ENDPOINT"], params=query, headers={"x-identity-header": env["IDENTITY_HEADER"]}).json()
            return Token(answer["access_token"], float(answer["expires_on"]))
        except Unreachable as error:
            raise Unavailable(f"Azure did not give the pipeline a sign-in: {error.reason}.") from error
        except HTTPError as error:
            problem = Unavailable if error.status in RETRY else PlaceError
            raise problem(f"Azure did not give the pipeline a sign-in ({error.status}).") from error
        finally:
            client.close()  # o próximo pedido é só daqui a horas
    return ask


def signed_in(az: Command, subscription: str) -> Ask:
    """O login da pessoa no `az` deste Mac."""
    def ask(resource: str) -> Token:
        said = ask_az(az, "account", "get-access-token", "--resource", resource, "--subscription", subscription)
        return Token(said["accessToken"], float(said["expires_on"]))
    return ask


def ask_az(az: Command, *arguments: str, **options: Any) -> Any:
    """Roda o `az` e devolve o JSON dele. Login vencido vira `SignInNeeded`, que a tela sabe resolver."""
    try:
        return az.json(*arguments, "--output", "json", **options)
    except CommandFailed as error:
        if "az login" in error.said:
            raise SignInNeeded("Sign in to Azure again.", [az.program, "login"]) from error
        raise
