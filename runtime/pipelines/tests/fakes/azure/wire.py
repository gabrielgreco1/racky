"""Pedido e resposta do Azure de mentira."""

from __future__ import annotations

import json
import urllib.parse
from dataclasses import dataclass, field
from typing import Any
from xml.sax.saxutils import escape


@dataclass(frozen=True)
class Asked:
    service: str
    method: str
    raw: str      # o caminho dentro do serviço, como chegou
    path: str     # decodificado UMA vez, como o Azure faz
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes

    @classmethod
    def of(cls, method: str, address: str, headers: dict[str, str], body: bytes) -> Asked:
        parts = urllib.parse.urlsplit(address)
        service, _, raw = parts.path.lstrip("/").partition("/")
        pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query))
        return cls(service, method, raw, urllib.parse.unquote(raw, errors="strict"), dict(pairs), headers, body)

    def json(self) -> Any:
        if self.headers.get("content-type") != "application/json":
            raise Refused(415, "UnsupportedMediaType")
        return json.loads(self.body.decode("utf-8"))


@dataclass(frozen=True)
class Answer:
    status: int
    body: Any = b""
    headers: dict[str, str] = field(default_factory=dict)

    def content(self) -> tuple[bytes, dict[str, str]]:
        if isinstance(self.body, (dict, list)):
            return json.dumps(self.body).encode(), {"content-type": "application/json; charset=utf-8", **self.headers}
        return (self.body.encode() if isinstance(self.body, str) else self.body), self.headers


class Refused(Exception):
    """A recusa, no formato de cada serviço: XML e cabeçalho nos arquivos e na fila, `odata.error` na tabela, `error` nos outros."""

    def __init__(self, status: int, code: str, message: str = "", headers: dict[str, str] | None = None):
        super().__init__(f"{status} {code} {message}")
        self.status, self.code, self.message, self.headers = status, code, message or code, headers or {}

    def answer(self, asked: Asked) -> Answer:
        if asked.service in ("blob", "queue", "orders"):
            text = f'<?xml version="1.0" encoding="utf-8"?><Error><Code>{self.code}</Code><Message>{escape(self.message)}</Message></Error>'
            return Answer(self.status, text, {"x-ms-error-code": self.code, "content-type": "application/xml", **self.headers})
        if asked.service == "table":
            said = {"code": self.code, "message": {"lang": "en-US", "value": self.message}}
            return Answer(self.status, {"odata.error": said}, self.headers)
        return Answer(self.status, {"error": {"code": self.code, "message": self.message}}, self.headers)
