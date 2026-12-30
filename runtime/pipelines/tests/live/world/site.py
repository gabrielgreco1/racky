"""O que os sites do mundo de mentira têm em comum: uma porta que sobe, cai e volta no mesmo número, rotas e páginas de `pages/`."""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import errno
import gzip
import html
import http.server
import json
import os
import re
import socket
import threading
import time
import traceback
import urllib.parse
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PAGES = Path(__file__).parent / "pages"
KINDS = {".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml", ".txt": "text/plain", ".html": "text/html"}


def resolved(name: str) -> str:
    """O próprio nome quando `*.localhost` chega neste computador (macOS 26, navegadores); senão o número.

    O nome é melhor: conector do Racky não aceita IP como endereço, e cada site guarda os seus cookies.
    """
    with contextlib.suppress(OSError):
        if {found[4][0] for found in socket.getaddrinfo(name, 80, type=socket.SOCK_STREAM)} <= {"127.0.0.1", "::1"}:
            return name
    return "127.0.0.1"


def listen(port: int) -> socket.socket:
    """Uma porta aberta só para este computador; 0 é qualquer uma livre."""
    try:
        return socket.create_server(("127.0.0.1", port), backlog=128)
    except OSError as error:
        why = "is already in use" if error.errno == errno.EADDRINUSE else f"cannot be used: {os.strerror(error.errno or 0)}"
        raise OSError(f"port {port} {why}") from None


class Service:
    """Uma porta em 127.0.0.1. `down` corta também as conexões abertas: servidor que cai de verdade não termina a frase."""

    name = "service"
    patience = 120.0  # segundos de silêncio até desligar

    def __init__(self, port: int = 0):
        self.port = port
        self.failures: list[str] = []  # erro nosso, não do cliente: o teste confere que está vazia
        self._door: socket.socket | None = None
        self._open: set[socket.socket] = set()
        self._threads: set[threading.Thread] = set()

    def up(self) -> None:
        if self._door:
            return
        self._door = listen(self.port)
        self.port = self._door.getsockname()[1]
        self._spawn(self._listen, self._door)

    def down(self) -> None:
        door, self._door = self._door, None
        if not door:
            return
        with contextlib.suppress(OSError):  # fechar a porta não acorda quem espera nela; uma visita acorda, nos dois sistemas
            socket.create_connection(("127.0.0.1", self.port), 1).close()
        for one in list(self._open):
            with contextlib.suppress(OSError):
                one.shutdown(socket.SHUT_RDWR)
        for thread in list(self._threads):
            if thread is not threading.current_thread():
                thread.join(3)

    def wrap(self, client: socket.socket) -> socket.socket:
        return client

    def serve(self, client: socket.socket) -> None:
        raise NotImplementedError

    def _spawn(self, work: Callable[..., None], *arguments: Any) -> None:
        def run() -> None:
            try:
                work(*arguments)
            finally:
                self._threads.discard(threading.current_thread())
        thread = threading.Thread(target=run, name=f"world-{self.name}", daemon=True)
        self._threads.add(thread)
        thread.start()

    def _listen(self, door: socket.socket) -> None:
        with door:
            while True:
                try:
                    client, _ = door.accept()
                except OSError:  # o cliente desistiu na fila, ou faltou descritor: a porta continua valendo
                    time.sleep(0.05)
                    continue
                if self._door is not door:
                    client.close()
                    return
                self._open.add(client)
                self._spawn(self._one, client)

    def _one(self, client: socket.socket) -> None:
        line = client
        try:
            client.settimeout(self.patience)
            line = self.wrap(client)  # o aperto de mão do TLS é aqui, na thread de quem chegou, e não na porta
            self._open.add(line)
            if self._door:  # caiu durante o aperto de mão: `down` não viu esta conexão
                self.serve(line)
        except OSError:
            pass  # o outro lado desligou
        except Exception:
            self.failures.append(traceback.format_exc())
            traceback.print_exc()
        finally:
            self._open -= {client, line}
            line.close()


# HTTP ----------------------------------------------------------------------------------------------------------------------------
class Raw(str):
    """Texto que já é HTML: não é escapado de novo."""


def page(name: str, /, **values: Any) -> Raw:
    """`{{nome}}` vira o valor, escapado se não for `Raw`. Nome sem valor lança: página pela metade não passa calada."""
    def one(found: re.Match[str]) -> str:
        value = values[found[1]]
        return value if isinstance(value, Raw) else html.escape(str(value))
    return Raw(re.sub(r"\{\{(\w+)\}\}", one, (PAGES / name).read_text("utf-8")))


@dataclass(slots=True)
class Ask:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes
    who: Any = None  # quem entrou, quando o site pede login

    @property
    def cookies(self) -> dict[str, str]:
        pairs = (part.strip().partition("=") for part in self.headers.get("cookie", "").split(";"))
        return {name: value for name, _, value in pairs}

    def form(self) -> dict[str, str]:
        return dict(urllib.parse.parse_qsl(self.body.decode("utf-8", "replace"), keep_blank_values=True))

    def json(self) -> Any:
        """O corpo, ou None quando não é JSON."""
        try:
            return json.loads(self.body)
        except ValueError:
            return None

    def basic(self) -> tuple[str, str] | None:
        """Usuário e senha de `Authorization: Basic`."""
        kind, _, value = self.headers.get("authorization", "").partition(" ")
        with contextlib.suppress(ValueError):  # não é base64, ou não é texto
            if kind.lower() == "basic":
                user, _, password = base64.b64decode(value, validate=True).decode().partition(":")
                return urllib.parse.unquote(user), urllib.parse.unquote(password)
        return None


class Answer(Exception):
    """Uma resposta pronta. É exceção para uma conferência no meio do caminho poder terminar o pedido com `raise`."""

    def __init__(self, status: int = 200, body: Any = b"", **headers: str):
        super().__init__(status)
        kind = ""
        if isinstance(body, (dict, list)):
            kind, body = "application/json; charset=utf-8", json.dumps(body, ensure_ascii=False, indent=2).encode()
        elif isinstance(body, str):
            kind, body = f"text/{'html' if isinstance(body, Raw) else 'plain'}; charset=utf-8", body.encode()
        self.status, self.body = status, body
        self.headers = ({"content-type": kind} if kind else {}) | {name.replace("_", "-"): value for name, value in headers.items()}


def go(address: str, **headers: str) -> Answer:
    return Answer(303, b"", location=address, **headers)


def asset(name: str) -> Answer:
    """Um arquivo de `pages/`: folha de estilo, script ou logo. O nome já vem conferido pela rota."""
    file = PAGES / name
    if not file.is_file() or file.suffix not in (".css", ".js", ".svg"):
        raise Answer(404, "Not found\n")
    return Answer(200, file.read_bytes(), content_type=f"{KINDS[file.suffix]}; charset=utf-8", cache_control="max-age=300")


def route(method: str, pattern: str) -> Callable[[Any], Any]:
    """Marca o método que responde a um caminho. Grupos da expressão viram argumentos."""
    def mark(function: Any) -> Any:
        function.routes = [*getattr(function, "routes", ()), (method, re.compile(pattern))]
        return function
    return mark


class Bucket:
    """Limite de pedidos: `size` de uma vez, e `rate` novos por segundo."""

    clock = staticmethod(time.monotonic)

    def __init__(self, size: int, rate: float):
        self.size, self.rate, self.left, self.at = size, rate, float(size), self.clock()
        self._lock = threading.Lock()

    def take(self) -> float:
        """0 quando pode; senão, quantos segundos faltam."""
        with self._lock:
            now = self.clock()
            self.left, self.at = min(self.size, self.left + (now - self.at) * self.rate), now
            if self.left < 1:
                return (1 - self.left) / self.rate
            self.left -= 1
            return 0.0


class Site(Service):
    """Um site: métodos marcados com `route`. `requests` guarda quem pediu o quê, para o roteiro ver como o pipeline se comportou."""

    host = "localhost"
    software = "nginx"  # o que o cabeçalho Server diz: "Python" entregaria que é um teste
    largest = 1024 * 1024

    def __init__(self, port: int = 0):
        super().__init__(port)
        self.lock = threading.RLock()
        self.requests: deque[dict[str, Any]] = deque(maxlen=20_000)
        self.host = resolved(type(self).host)
        self._routes = [(*rule, getattr(self, name)) for name in dir(type(self))
                        for rule in getattr(getattr(type(self), name), "routes", ())]

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def serve(self, client: socket.socket) -> None:
        _Handler(client, ("127.0.0.1", 0), self)

    def answer(self, ask: Ask) -> Answer:
        found = [(method, function, match) for method, pattern, function in self._routes if (match := pattern.fullmatch(ask.path))]
        method = "GET" if ask.method == "HEAD" else ask.method
        try:
            for allowed, function, match in found:
                if allowed == method:
                    return function(ask, *match.groups())
        except Answer as early:
            return early
        others = sorted({allowed for allowed, _, _ in found})
        answer = self.missing(ask, others)
        if answer.status == 405:
            answer.headers["allow"] = ", ".join(others)
        return answer

    def missing(self, ask: Ask, allowed: list[str]) -> Answer:
        """Caminho que não existe, ou que existe com outro método (`allowed`)."""
        return Answer(405, "Method not allowed\n") if allowed else Answer(404, "Not found\n")


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    command = ""
    server: Any

    def _run(self) -> None:
        site, started = self.server, time.monotonic()  # quem criou o handler passou o site no lugar do servidor
        parts = urllib.parse.urlsplit(self.path)
        size = self.headers.get("content-length") or ("0" if "transfer-encoding" not in self.headers else "")
        if not size.isdecimal() or int(size) > site.largest:
            self.close_connection = True
            return self._send(Answer(413, "The body is too large.\n") if size.isdecimal() else Answer(411, "Send Content-Length.\n"))
        ask = Ask(self.command, urllib.parse.unquote(parts.path), dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True)),
                  {name.lower(): value for name, value in self.headers.items()}, self.rfile.read(int(size)))
        try:
            answer = site.answer(ask)
        except Exception:
            site.failures.append(traceback.format_exc())
            traceback.print_exc()
            answer = Answer(500, {"error": {"code": "server_error", "message": "Something went wrong on our side. Try again in a minute."}})
        site.requests.append({"at": time.time(), "method": ask.method, "path": ask.path, "status": answer.status,
                              "agent": ask.headers.get("user-agent", ""), "ms": round((time.monotonic() - started) * 1000)})
        self._send(answer)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _run

    def _send(self, answer: Answer) -> None:
        body, headers = answer.body, dict(answer.headers)
        if len(body) > 1000 and "gzip" in self.headers.get("accept-encoding", ""):
            body, headers["content-encoding"], headers["vary"] = gzip.compress(body, 5), "gzip", "Accept-Encoding"
        if self.close_connection:
            headers["connection"] = "close"
        self.send_response(answer.status)
        for name, value in headers.items():  # parte do valor pode ter vindo no pedido: uma quebra de linha nele viraria outro cabeçalho
            self.send_header(name.title(), re.sub(r"[^ -~]", lambda found: urllib.parse.quote(found[0]), value))
        if answer.status != 204:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Pedido malfeito, que nem chega ao site. A página de erro do Python entregaria que isto não é um servidor de verdade."""
        self.close_connection, self.request_version = True, self.protocol_version
        title = f"{int(code)} {http.HTTPStatus(code).phrase}"
        self._send(Answer(code, Raw(f"<html>\n<head><title>{title}</title></head>\n<body><h1>{title}</h1></body>\n</html>\n")))

    def version_string(self) -> str:
        return self.server.software

    def log_message(self, *_: Any) -> None:
        pass


def instant(text: str) -> int | None:
    """Uma hora ISO 8601 com fuso, em segundos. None quando não é, ou quando falta o fuso: adivinhar o fuso é errar por horas."""
    try:
        found = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return int(found.timestamp()) if found.tzinfo else None
