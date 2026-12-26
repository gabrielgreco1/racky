"""O token que acompanha cada pedido ao Google: o da conta de serviço, dentro da nuvem, ou o do login da pessoa, no Mac.

Nenhum dos dois é uma chave guardada em arquivo: já vêm prontos, valem no máximo uma hora e só ficam na memória.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from typing import Any

from racky import http
from racky.places.base import Command, CommandFailed, SignInNeeded
from racky.ports import Unavailable

METADATA = "http://metadata.google.internal"
_SIGNED_OUT = re.compile(r"active account selected|auth login|reauth|refreshing your current auth tokens|invalid_grant", re.IGNORECASE)


class Token:
    """Assina os pedidos de um `http.Client`. Busca outro token quando o guardado está perto de vencer. Seguro entre threads."""

    def __init__(self, fetch: Callable[[], tuple[str, float]], now: Callable[[], float] = time.time):
        self._fetch = fetch  # devolve o token e por quantos segundos dá para usar
        self._now = now
        self._lock = threading.Lock()
        self._text, self._until = "", 0.0

    def __call__(self, request: http.Request) -> None:
        with self._lock:
            if self._now() >= self._until:
                self._text, seconds = self._fetch()
                self._until = self._now() + seconds
            request.headers["authorization"] = f"Bearer {self._text}"

    def forget(self) -> None:
        """O Google não aceitou este: o próximo pedido busca outro."""
        with self._lock:
            self._until = 0.0


def of_service(address: str = METADATA, now: Callable[[], float] = time.time) -> Token:
    """Dentro da nuvem: a própria máquina entrega o token da conta de serviço dela, e só para quem está dentro."""
    client = http.Client(timeout=5)

    def fetch() -> tuple[str, float]:
        try:
            given = client.get(f"{address}/computeMetadata/v1/instance/service-accounts/default/token",
                               headers={"metadata-flavor": "Google"}).json()
        except (http.HTTPError, http.Unreachable) as error:
            raise Unavailable(f"Google Cloud did not give this pipeline its identity: {error}.") from None
        finally:
            client.close()
        return given["access_token"], given["expires_in"] - 240  # o servidor só troca o token nos últimos 5 minutos dele

    return Token(fetch, now)


def of_person(command: Command, person: str = "", now: Callable[[], float] = time.time) -> Token:
    """No Mac: o login que a pessoa fez com `gcloud auth login`. O gcloud nunca entrega um token com menos de 5 minutos de vida."""
    who = [person] if person else []
    return Token(lambda: (signed_in(command.run, "auth", "print-access-token", *who, "--quiet").strip(), 240), now)


def signed_in(run: Callable[..., Any], *arguments: str, **options: Any) -> Any:
    """Roda um comando e transforma "sem login" em `SignInNeeded`, que a tela sabe resolver com um botão."""
    try:
        return run(*arguments, **options)
    except CommandFailed as error:
        if _SIGNED_OUT.search(error.said):
            raise SignInNeeded("Sign in to Google Cloud again.", ["gcloud", "auth", "login"]) from None
        raise
