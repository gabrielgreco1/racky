"""Ajuda dos testes: um servidor HTTP de mentira em 127.0.0.1 e uma pasta temporária."""

from __future__ import annotations

import http.server
import json
import socketserver
import threading
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


class Local(http.server.ThreadingHTTPServer):
    """Um servidor de teste que abre sem perguntar à rede o nome deste computador: no Mac do GitHub cada pergunta leva segundos."""

    daemon_threads = True

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


@dataclass
class Seen:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any: return json.loads(self.body)
    def form(self) -> dict[str, str]: return dict(urllib.parse.parse_qsl(self.body.decode(), keep_blank_values=True))


@dataclass
class FakeServer:
    """`answer(seen)` devolve (status, corpo) ou (status, corpo, cabeçalhos). Corpo dict/list vira JSON. Guarda tudo em `seen`."""

    answer: Callable[[Seen], tuple]
    seen: list[Seen] = field(default_factory=list)

    def __enter__(self) -> "FakeServer":
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True  # no Linux, sem isto cada resposta espera 40 ms por uma confirmação da rede

            def _run(self) -> None:
                parts = urllib.parse.urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                seen = Seen(self.command, urllib.parse.unquote(parts.path), dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True)),
                            {k.lower(): v for k, v in self.headers.items()}, body)
                outer.seen.append(seen)
                status, content, *rest = outer.answer(seen)
                headers = dict(rest[0]) if rest else {}
                if isinstance(content, (dict, list)):
                    content = json.dumps(content).encode()
                    headers.setdefault("content-type", "application/json")
                elif isinstance(content, str):
                    content = content.encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("content-length", str(len(content)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(content)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _run

            def log_message(self, *_: Any) -> None: pass

        self._server = Local(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
