"""O servidor HTTP de dentro do contêiner. O Cloud Run já cuidou de TLS, de quem pode entrar e de quantos pedidos chegam ao mesmo tempo."""

from __future__ import annotations

import http.server
import logging
import socketserver
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from racky.ports import Unavailable

MAX_BODY = 10_000_000  # bytes. O limite de cada app é bem menor, e quem confere é o motor


@dataclass(frozen=True, slots=True)
class Request:
    method: str
    path: str
    query: Mapping[str, str]
    headers: Mapping[str, str]  # nomes em minúsculas
    body: bytes


@dataclass(frozen=True, slots=True)
class Answer:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""


class Server(socketserver.TCPServer):
    """As threads são sempre as mesmas: as conexões com o Google são de cada uma, e abrir outra por pedido custaria mais que o pedido."""

    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, port: int, answer: Callable[[Request], Any], threads: int, host: str = ""):
        super().__init__((host, port), _Handler)
        self.answer = answer
        self._pool = ThreadPoolExecutor(threads, "request")

    def process_request(self, request: Any, client_address: Any) -> None:
        self._pool.submit(self._serve, request, client_address)

    def server_close(self) -> None:
        super().server_close()
        self._pool.shutdown()

    def _serve(self, request: Any, client_address: Any) -> None:
        try:
            self.finish_request(request, client_address)
        except OSError as error:
            logging.warning("A connection was lost: %s", error)
        finally:
            self.shutdown_request(request)


class _Handler(http.server.BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"
    timeout = 60  # quem manda o corpo aos poucos não prende uma thread para sempre

    def _run(self) -> None:
        body = self._body()
        answer = Answer(413) if body is None else self._ask(body)
        self.send_response(answer.status)
        for name, value in {**answer.headers, "content-length": str(len(answer.body)), "connection": "close"}.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(answer.body)

    do_GET = do_HEAD = do_POST = do_PUT = _run

    def _ask(self, body: bytes) -> Any:
        path, _, query = self.path.partition("?")
        headers = {name.lower(): value for name, value in self.headers.items()}
        try:
            return self.server.answer(Request(self.command, path, dict(urllib.parse.parse_qsl(query, keep_blank_values=True)), headers, body))
        except Unavailable as error:  # o Google tropeçou: quem mandou guarda e manda de novo
            logging.warning("%s", error)
            return Answer(503, {"retry-after": "60"})
        except Exception:
            logging.exception("A request failed")
            return Answer(500)

    def _body(self) -> bytes | None:
        """None quando é grande demais. Mesmo assim lê até o fim: fechar antes faria quem mandou ver um erro de rede no lugar do 413."""
        kept, size = [], 0
        for piece in self._pieces():
            size += len(piece)
            if size <= MAX_BODY:
                kept.append(piece)
            else:
                kept.clear()
        return b"".join(kept) if size <= MAX_BODY else None

    def _pieces(self) -> Iterator[bytes]:
        if self.headers.get("transfer-encoding", "").lower() != "chunked":
            yield from self._read(int(self.headers.get("content-length") or 0))
            return
        while size := int(self.rfile.readline(100).partition(b";")[0], 16):
            yield from self._read(size)
            self.rfile.readline(100)
        while self.rfile.readline(65536).strip():
            pass

    def _read(self, size: int) -> Iterator[bytes]:
        while size:
            piece = self.rfile.read(min(size, 65536))
            if not piece:
                raise ConnectionError("the sender left in the middle")
            size -= len(piece)
            yield piece

    def log_message(self, *_: Any) -> None:
        """O endereço de um webhook tem a chave dele: não vai para o log."""
