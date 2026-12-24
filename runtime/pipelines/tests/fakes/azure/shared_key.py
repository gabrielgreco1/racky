"""Assinatura Shared Key, só para o Azurite. No Azure de verdade o pipeline entra com token e a conta recusa esta chave.

Fica nos testes de propósito: o código que vai para a nuvem não tem como usar a chave da conta.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import urllib.parse
from collections.abc import Callable

from racky.http import Request

ACCOUNT = "devstoreaccount1"  # conta e chave públicas, na documentação do Azurite
KEY = "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=="
_ORDER = ("content-encoding", "content-language", "content-length", "content-md5", "content-type", "date", "if-modified-since", "if-match",
          "if-none-match", "if-unmodified-since", "range")


def sign(service: str) -> Callable[[Request], None]:
    """`service`: blob, queue ou table."""
    def add(request: Request) -> None:
        parts = urllib.parse.urlsplit(request.url)
        if service == "table":
            text = f"{request.headers['x-ms-date']}\n/{ACCOUNT}{parts.path}"
            scheme = "SharedKeyLite"
        else:
            text, scheme = _whole(request, parts), "SharedKey"
        proof = base64.b64encode(hmac.new(base64.b64decode(KEY), text.encode(), hashlib.sha256).digest()).decode()
        request.headers["authorization"] = f"{scheme} {ACCOUNT}:{proof}"
    return add


def _whole(request: Request, parts: urllib.parse.SplitResult) -> str:
    headers = {**request.headers, "content-length": str(len(request.body)) if request.body else ""}
    ours = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers) if name.startswith("x-ms-"))
    query = "".join(f"\n{name.lower()}:{value}" for name, value in sorted(urllib.parse.parse_qsl(parts.query, keep_blank_values=True)))
    return "\n".join([request.method, *(headers.get(name, "") for name in _ORDER)]) + f"\n{ours}/{ACCOUNT}{parts.path}{query}"
