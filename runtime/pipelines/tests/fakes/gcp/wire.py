"""A conexão do Google de mentira: recebe pedidos em 127.0.0.1, confere o token e responde como o de verdade, erro inclusive."""

from __future__ import annotations

import collections
import http.server
import json
import threading
import traceback
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


class Wrong(Exception):
    """O que o Google recusaria."""

    def __init__(self, status: int, kind: str, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status, self.kind, self.message, self.headers = status, kind, message, headers or {}


@dataclass
class Asked:
    method: str
    path: str                 # como veio, com os %3A
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes = b""
    pairs: tuple[tuple[str, str], ...] = ()  # a query inteira, com os nomes repetidos

    def json(self) -> Any:
        return json.loads(self.body) if self.body else {}


@dataclass
class Raw:
    """Uma resposta que não é JSON."""

    body: bytes
    type: str = "application/octet-stream"
    status: int = 200


class Wire:
    """`answer(asked)` devolve `(nome da operação, resposta)`. `lost[operação]`: quantas respostas perder depois de fazer o pedido.
    `refuse[operação]`: os próximos erros."""

    def __init__(self, answer: Callable[[Asked], tuple[str, Any]]):
        self.seen: list[tuple[str, Asked]] = []
        self.lost: collections.Counter[str] = collections.Counter()
        self.refuse: dict[str, list[Wrong]] = {}
        self.broken: list[str] = []
        self._answer = answer
        self._lock = threading.RLock()

    def __enter__(self) -> "Wire":
        wire = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True  # no Linux, sem isto cada resposta espera 40 ms por uma confirmação da rede

            def _run(self) -> None:
                parts = urllib.parse.urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                pairs = tuple(urllib.parse.parse_qsl(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query)))
                headers = {name.lower(): value for name, value in self.headers.items()}
                asked = Asked(self.command, parts.path, dict(pairs), headers, body, pairs)
                name, raw, more = wire.reply(asked)
                if wire.lost[name] > 0:
                    wire.lost[name] -= 1
                    self.close_connection = True
                    return
                self.send_response(raw.status)
                for header, value in {"content-type": raw.type, "content-length": str(len(raw.body)), **more}.items():
                    self.send_header(header, value)
                self.end_headers()
                self.wfile.write(raw.body)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _run

            def log_message(self, *_: Any) -> None: pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self.broken:
            raise AssertionError(f"the fake does not know what to do:\n{self.broken[0]}")

    def reply(self, asked: Asked) -> tuple[str, Raw, dict[str, str]]:
        with self._lock:
            name = ""
            try:
                name, said = self._answer(asked)
                self.seen.append((name, asked))
                return name, said if isinstance(said, Raw) else Raw(json.dumps(said).encode(), "application/json; charset=UTF-8"), {}
            except Wrong as error:
                body = {"error": {"code": error.status, "message": error.message, "status": error.kind}}
                return name, Raw(json.dumps(body).encode(), "application/json; charset=UTF-8", error.status), error.headers
            except Exception:  # um defeito daqui, ou um pedido que ninguém previu: o teste falha no fim, com o motivo
                self.broken.append(f"{asked.method} {asked.path} {asked.body[:300]!r}\n{traceback.format_exc()}")
                return name, Raw(b'{"error": {"code": 418, "message": "the fake broke", "status": "FAKE"}}', "application/json", 418), {}
