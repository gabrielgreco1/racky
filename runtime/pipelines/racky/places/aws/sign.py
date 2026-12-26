"""A assinatura dos pedidos à AWS (SigV4) e de onde vem a credencial: o papel da função, o da tarefa no Fargate ou o login deste Mac.

Conferido com os vetores públicos da AWS e com o botocore. A chave secreta nunca sai deste módulo: o `repr` de `Keys` não a mostra e nenhum
erro daqui a carrega.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import hmac
import math
import os
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from racky.http import Client, HTTPError, Request, Unreachable
from racky.places.base import Command, CommandFailed, SignInNeeded
from racky.ports import PlaceError, Unavailable

# Fica fora da assinatura: alguém no caminho pode mudar.
_FREE = frozenset({"accept-encoding", "authorization", "connection", "expect", "transfer-encoding", "user-agent"})
_TASK = "http://169.254.170.2"  # o endereço fixo em que o Fargate entrega a credencial da tarefa


@dataclass(frozen=True, slots=True)
class Keys:
    id: str
    secret: str = field(repr=False)
    token: str = field(default="", repr=False)
    until: float = math.inf  # quando vence, em segundos desde 1970


def sign(request: Request, keys: Keys, service: str, region: str, now: float) -> None:
    """Põe a assinatura nos cabeçalhos do pedido. O endereço já tem que estar codificado: o S3 confere letra por letra."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    scope = f"{stamp[:8]}/{region}/{service}/aws4_request"
    parts = urllib.parse.urlsplit(request.url)
    body = hashlib.sha256(request.body).hexdigest()
    request.headers["host"] = _host(parts)
    request.headers["x-amz-date"] = stamp
    if keys.token:
        request.headers["x-amz-security-token"] = keys.token
    if service == "s3":
        request.headers["x-amz-content-sha256"] = body
    signed = {name: " ".join(value.split()) for name, value in sorted(request.headers.items()) if name not in _FREE}
    names = ";".join(signed)
    path = parts.path or "/"
    canonical = "\n".join([
        request.method, path if service == "s3" else urllib.parse.quote(path), _query(parts.query),
        *(f"{name}:{value}" for name, value in signed.items()), "", names, body])
    text = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = f"AWS4{keys.secret}".encode()
    for part in (*scope.split("/"), text):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    request.headers["authorization"] = f"AWS4-HMAC-SHA256 Credential={keys.id}/{scope}, SignedHeaders={names}, Signature={key.hex()}"


def _host(parts: urllib.parse.SplitResult) -> str:
    usual = {"https": 443, "http": 80}.get(parts.scheme)
    return f"{parts.hostname}:{parts.port}" if parts.port and parts.port != usual else parts.hostname or ""


def _query(raw: str) -> str:
    pairs = (pair.partition("=") for pair in raw.split("&") if pair)
    clean = sorted((_again(name), _again(value)) for name, _, value in pairs)
    return "&".join(f"{name}={value}" for name, value in clean)


def _again(text: str) -> str:
    """Desfaz e refaz a codificação do jeito que a AWS confere: só letras, números e -_.~ ficam soltos."""
    return urllib.parse.quote(urllib.parse.unquote_to_bytes(text), safe="")


class Login:
    """A credencial em uso. Busca outra pouco antes de vencer, uma busca por vez mesmo com várias threads."""

    EARLY = 300.0

    def __init__(self, fetch: Callable[[], Keys]):
        self._fetch = fetch
        self._keys: Keys | None = None
        self._lock = threading.Lock()

    def keys(self) -> Keys:
        with self._lock:
            if self._keys is None or time.time() > self._keys.until - self.EARLY:
                self._keys = self._fetch()
            return self._keys

    def signer(self, service: str, region: str) -> Callable[[Request], None]:
        """O `auth` de um `racky.http.Client`: assina cada tentativa com a hora dela."""
        return lambda request: sign(request, self.keys(), service, region, time.time())


def inside() -> Login:
    """A credencial de quem roda na AWS: a tarefa no Fargate tem um endereço para pedir, a função a recebe no ambiente."""
    path = os.environ.get("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI")
    return Login(lambda: _of_task(path)) if path else Login(_of_function)


def role() -> Keys | None:
    """Para um conector: a credencial do papel que o pipeline recebeu. None fora da AWS: a conta aberta neste Mac nunca é usada sem a pessoa escolher."""
    return inside().keys() if os.environ.get("RACKY_PLACE") == "aws" else None


def on_this_mac(command: Command, profile: str) -> Login:
    """A credencial curta que a ferramenta oficial `aws` dá para o perfil. A resposta não fica em `command.ran`."""
    return Login(lambda: _of_profile(command, profile))


def sign_in(command: Command, profile: str) -> SignInNeeded:
    """O erro que leva a pessoa ao login oficial, com o comando do tipo de perfil dela."""
    def has(name: str) -> bool:
        return bool(command.run("configure", "get", name, "--profile", profile, ok=range(256)).strip())
    company = has("sso_session") or has("sso_start_url")
    how = ["aws", *(["sso"] if company else []), "login", "--profile", profile]
    return SignInNeeded(f"Sign in to AWS again to use the profile {profile}.", how)


def _of_function() -> Keys:
    try:
        return Keys(os.environ["AWS_ACCESS_KEY_ID"], os.environ["AWS_SECRET_ACCESS_KEY"], os.environ.get("AWS_SESSION_TOKEN", ""))
    except KeyError as error:
        raise PlaceError(f"{error.args[0]} is not set: this code expects to run inside AWS.") from None


def _of_task(path: str) -> Keys:
    with contextlib.closing(Client(timeout=5.0)) as client:
        try:
            return _keys(client.get(_TASK + path).json(), "Token")
        except (HTTPError, Unreachable) as error:
            raise Unavailable(f"The task did not get its AWS role: {error}") from None


def _of_profile(command: Command, profile: str) -> Keys:
    try:
        return _keys(command.json("configure", "export-credentials", "--profile", profile, "--format", "process"), "SessionToken")
    except CommandFailed:
        raise sign_in(command, profile) from None


def _keys(answer: Mapping[str, Any], token: str) -> Keys:
    until = answer.get("Expiration")
    return Keys(answer["AccessKeyId"], answer["SecretAccessKey"], answer.get(token) or "",
                dt.datetime.fromisoformat(until).timestamp() if until else math.inf)
