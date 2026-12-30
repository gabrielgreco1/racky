"""Cliente HTTP do motor: só biblioteca padrão, com conexão reaproveitada, novas tentativas e erro que diz o que houve.

Todo mundo usa este: conectores, login, AWS, Google Cloud e Azure. Um erro nunca carrega a query nem os cabeçalhos do pedido (é onde
moram tokens). Seguro entre threads: cada thread tem as próprias conexões.
"""

from __future__ import annotations

import email.utils
import http.client
import json as jsonlib
import os
import random
import re
import socket
import ssl
import threading
import time
import urllib.parse
import zlib
from collections.abc import Callable, Container, Mapping
from dataclasses import dataclass, field
from typing import Any

RETRY = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 530})  # de 520 em diante quem responde é a Cloudflare
_IDEMPOTENT = frozenset({"GET", "HEAD", "PUT", "DELETE", "OPTIONS"})
MAX_WAIT = 60.0


class HTTPError(Exception):
    """O servidor respondeu com um status que não era o esperado."""

    def __init__(self, method: str, url: str, status: int, headers: Mapping[str, str], body: bytes):
        self.method = method
        self.url = without_query(url)
        self.status = status
        self.headers = headers
        self.body = body
        super().__init__(f"{method} {self.url} answered {status}")

    def json(self) -> Any:
        try:
            return jsonlib.loads(self.body)
        except ValueError:
            return None

    @property
    def retry_after(self) -> float | None:
        return retry_after(self.headers)


class Unreachable(Exception):
    """Nem chegou a responder: DNS, conexão, TLS ou tempo esgotado."""

    def __init__(self, method: str, url: str, reason: str):
        self.url = without_query(url)
        self.reason = reason
        super().__init__(f"{method} {self.url} got no answer: {reason}")


@dataclass(slots=True)
class Request:
    """O pedido pronto para sair. Quem assina (`auth`) recebe isto e mexe em `headers` ou `url`."""

    method: str
    url: str
    headers: dict[str, str]
    body: bytes


@dataclass(slots=True)
class Response:
    status: int
    headers: dict[str, str]  # nomes em minúsculas
    body: bytes
    url: str = ""
    seconds: float = 0.0
    cookies: list[str] = field(default_factory=list)  # cada `Set-Cookie` como veio: juntos numa linha só não dá para separar

    def json(self) -> Any:
        return jsonlib.loads(self.body) if self.body else None

    @property
    def text(self) -> str:
        charset = "utf-8"
        for part in self.headers.get("content-type", "").split(";")[1:]:
            name, _, value = part.strip().partition("=")
            if name.lower() == "charset" and value:
                charset = value.strip("\"' ")
        try:
            return self.body.decode(charset, "replace")
        except LookupError:
            return self.body.decode("utf-8", "replace")


def near(host: str) -> bool:
    """Em desenvolvimento (`RACKY_CONTROL_DEV=1`), `*.localhost` vale como o endereço de um app, até sem https. Na nuvem e no Mac de uma pessoa, nunca."""
    return os.environ.get("RACKY_CONTROL_DEV") == "1" and host.partition(":")[0].lower().endswith(".localhost")


def place(host: str) -> str:
    """Onde procurar este nome: até o macOS 15, `*.localhost` não leva a lugar nenhum."""
    return "127.0.0.1" if near(host) else host


def without_query(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urllib.parse.urlunsplit((parts.scheme, host, parts.path, "", ""))


def retry_after(headers: Mapping[str, str], now: float | None = None) -> float | None:
    """`Retry-After` em segundos: aceita número e data."""
    raw = headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        at = email.utils.parsedate_to_datetime(raw).timestamp()
    except (TypeError, ValueError):
        return None
    return max(0.0, at - (time.time() if now is None else now))


_context: ssl.SSLContext | None = None
_context_lock = threading.Lock()


def tls() -> ssl.SSLContext:
    """O TLS do sistema. O Python do python.org e o do uv no Mac podem vir sem certificados: usa os do macOS."""
    global _context
    with _context_lock:
        if _context is None:
            context = ssl.create_default_context()
            if not context.cert_store_stats().get("x509_ca") and os.path.exists("/etc/ssl/cert.pem"):
                context.load_verify_locations("/etc/ssl/cert.pem")
            _context = context
        return _context


def proxy() -> tuple[str, int] | None:
    """O intermediário de `https_proxy`. No Mac, o passo só alcança a rede por ele: é quem confere a lista de endereços aprovados."""
    raw = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    parts = urllib.parse.urlsplit(raw) if raw else None
    return (parts.hostname, parts.port or 80) if parts and parts.hostname else None


class _Exact(http.client.HTTPResponse):
    """A resposta do intermediário, sem ler adiantado: num servidor que fala primeiro, o cumprimento dele vem logo atrás e se perderia."""

    def __init__(self, sock: socket.socket, *more: Any, **options: Any):
        super().__init__(sock, *more, **options)
        self.fp.close()
        self.fp = sock.makefile("rb", 0)


def dial(host: str, port: int, timeout: float = 20.0) -> socket.socket:
    """Uma conexão crua (banco, e-mail), passando pelo intermediário quando existe um."""
    through = proxy()
    if not through:
        return socket.create_connection((place(host), port), timeout)
    connection = http.client.HTTPConnection(*through, timeout=timeout)
    connection.response_class = _Exact
    connection.set_tunnel(host, port)
    try:
        connection.connect()
    except OSError as error:
        connection.close()
        raise ConnectionError(f"{host}:{port} is not reachable: {_reason(error)}") from error
    return connection.sock


def fill_host(host: str, known: Mapping[str, Any]) -> str:
    """`{shop}.myshopify.com` com o valor de quem sabe. O valor só pode ser um nome: não entra barra, porta nem outro domínio."""
    def one(found: re.Match[str]) -> str:
        value = str(known.get(found[1]) or "").strip().lower()
        whole = found[0] == host
        if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:\d+)?" if whole else r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", value):
            raise ValueError(f'"{found[1]}" is missing or is not a valid name.')
        return value
    return re.sub(r"\{([a-z_][a-z0-9_]*)\}", one, host).lower()


@dataclass
class Client:
    """`base` é opcional: `client.get("/orders")` usa a base, `client.get("https://...")` não.

    `auth` assina cada tentativa (a hora entra na assinatura da AWS). `tries` conta a primeira. POST e PATCH só repetem quando o
    servidor disse que não processou (429, 503) ou quando a conexão nem abriu; passe `repeat=True` quando repetir é seguro.
    """

    base: str = ""
    headers: Mapping[str, str] = field(default_factory=dict)
    auth: Callable[[Request], None] | None = None
    timeout: float = 30.0
    tries: int = 4
    max_body: int = 200 * 1024 * 1024
    sleep: Callable[[float], None] = time.sleep
    on_answer: Callable[[Request, Response], None] | None = None  # medição e "O que chegou"

    def __post_init__(self) -> None:
        self._local = threading.local()

    # Atalhos ---------------------------------------------------------------------------------------------------------------------
    def get(self, url: str, **options: Any) -> Response: return self.request("GET", url, **options)
    def post(self, url: str, **options: Any) -> Response: return self.request("POST", url, **options)
    def put(self, url: str, **options: Any) -> Response: return self.request("PUT", url, **options)
    def patch(self, url: str, **options: Any) -> Response: return self.request("PATCH", url, **options)
    def delete(self, url: str, **options: Any) -> Response: return self.request("DELETE", url, **options)

    def request(
        self, method: str, url: str, *, params: Any = None, headers: Mapping[str, str] | None = None, json: Any = None,
        form: Any = None, data: bytes | str | None = None, ok: Container[int] = range(200, 300), timeout: float | None = None,
        tries: int | None = None, repeat: bool | None = None, redirects: int = 5,
    ) -> Response:
        method = method.upper()
        address = self._address(url, params)
        sent = {name.lower(): value for name, value in {**self.headers, **(headers or {})}.items() if value is not None}
        body = b""
        if json is not None:
            body = jsonlib.dumps(json, separators=(",", ":"), ensure_ascii=False).encode()
            sent.setdefault("content-type", "application/json")
        elif form is not None:
            body = urllib.parse.urlencode(form, doseq=True).encode()
            sent.setdefault("content-type", "application/x-www-form-urlencoded")
        elif data is not None:
            body = data.encode() if isinstance(data, str) else data
        sent.setdefault("accept-encoding", "gzip")
        sent.setdefault("user-agent", "Racky")
        safe = method in _IDEMPOTENT if repeat is None else repeat
        limit = max(1, self.tries if tries is None else tries)
        attempt = 0
        while True:
            attempt += 1
            request = Request(method, address, dict(sent), body)
            if self.auth:
                self.auth(request)
            try:
                response = self._send(request, self.timeout if timeout is None else timeout)
            except _NotSent as error:
                if attempt < limit:
                    self.sleep(_backoff(attempt))
                    continue
                raise Unreachable(method, address, str(error)) from error.__cause__
            except _Lost as error:
                if attempt < limit and safe:
                    self.sleep(_backoff(attempt))
                    continue
                raise Unreachable(method, address, str(error)) from error.__cause__
            if self.on_answer:
                self.on_answer(request, response)
            if response.status in (301, 302, 303, 307, 308) and redirects > 0 and method in ("GET", "HEAD") and "location" in response.headers:
                target = urllib.parse.urljoin(address, response.headers["location"])
                if _origin(target) != _origin(address):  # nunca leva a credencial para outro site
                    sent = {k: v for k, v in sent.items() if k not in ("authorization", "cookie") and not k.startswith("x-")}
                    if urllib.parse.urlsplit(target).scheme not in ("http", "https") or self.auth:
                        raise HTTPError(method, address, response.status, response.headers, response.body)
                address, redirects = target, redirects - 1
                attempt -= 1
                continue
            if response.status in ok:
                return response
            asked = retry_after(response.headers)
            refused = response.status in (429, 503)  # o servidor diz que não processou: repetir é seguro
            if attempt < limit and response.status in RETRY and (safe or refused) and (asked is None or asked <= MAX_WAIT):
                self.sleep(_backoff(attempt) if asked is None else asked)
                continue
            raise HTTPError(method, address, response.status, response.headers, response.body)

    def close(self) -> None:
        for connection in getattr(self._local, "pool", {}).values():
            connection.close()
        self._local.pool = {}

    # Por dentro ------------------------------------------------------------------------------------------------------------------
    def _address(self, url: str, params: Any) -> str:
        address = url if "://" in url else self.base.rstrip("/") + "/" + url.lstrip("/") if self.base else url
        if params:
            pairs = params.items() if isinstance(params, Mapping) else params
            query = urllib.parse.urlencode([(k, v) for k, v in pairs if v is not None], doseq=True, quote_via=urllib.parse.quote)
            address += ("&" if "?" in address else "?") + query if query else ""
        return address

    def _connection(self, parts: urllib.parse.SplitResult, timeout: float) -> tuple[http.client.HTTPConnection, bool]:
        pool = getattr(self._local, "pool", None)
        if pool is None:
            pool = self._local.pool = {}
        key = (parts.scheme, parts.netloc)
        connection = pool.get(key)
        reused = connection is not None and connection.sock is not None
        if connection is None:
            host, port = parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80)
            through = proxy()
            first = through or (host, port)
            if parts.scheme == "https":
                connection = http.client.HTTPSConnection(*first, timeout=timeout, context=tls())
            elif parts.scheme == "http":
                connection = http.client.HTTPConnection(*first, timeout=timeout)
            else:
                raise ValueError(f"unsupported address: {parts.scheme or 'no scheme'}")
            if through:
                connection.set_tunnel(host, port)
            pool[key] = connection
        connection.timeout = timeout
        if connection.sock is not None:
            connection.sock.settimeout(timeout)
        return connection, reused

    def _send(self, request: Request, timeout: float) -> Response:
        parts = urllib.parse.urlsplit(request.url)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        while True:
            connection, reused = self._connection(parts, timeout)
            started = time.monotonic()
            try:
                if connection.sock is None:
                    try:
                        connection.connect()
                    except (OSError, http.client.HTTPException) as error:
                        connection.close()
                        raise _NotSent(_reason(error)) from error
                connection.putrequest(request.method, target, skip_host="host" in request.headers, skip_accept_encoding=True)
                for name, value in request.headers.items():
                    connection.putheader(name, value)
                if "content-length" not in request.headers and (request.body or request.method in ("POST", "PUT", "PATCH")):
                    connection.putheader("content-length", str(len(request.body)))
                connection.endheaders(request.body or None)
                answer = connection.getresponse()
                body = answer.read(self.max_body + 1)
                if len(body) > self.max_body:
                    connection.close()
                    raise _Lost(f"the answer is larger than {self.max_body // 1_048_576} MB")
                headers = {}
                for name, value in answer.getheaders():
                    name = name.lower()
                    headers[name] = f"{headers[name]}, {value}" if name in headers and name != "set-cookie" else value
                if answer.will_close:
                    connection.close()
                if headers.get("content-encoding", "").lower() == "gzip" and body:
                    body = _opened(body, self.max_body)
                    headers.pop("content-encoding")
                cookies = [value for name, value in answer.getheaders() if name.lower() == "set-cookie"]
                return Response(answer.status, headers, body, request.url, time.monotonic() - started, cookies)
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError) as error:
                connection.close()
                if reused:  # o servidor fechou a conexão guardada enquanto ela estava parada: abre outra
                    continue
                raise _Lost("the connection was closed") from error
            except (http.client.HTTPException, OSError) as error:
                connection.close()
                raise _Lost(_reason(error)) from error


class _NotSent(Exception):
    """O pedido não chegou a sair: repetir é seguro."""


class _Lost(Exception):
    """O pedido saiu e a resposta se perdeu."""


def _opened(packed: bytes, most: int) -> bytes:
    """O que veio em gzip. O limite vale também para o que sai: 1 MB fechado vira 1 GB aberto, e quem responde pode ser um estranho."""
    opened = b""
    while packed:
        part = zlib.decompressobj(31)  # 31: com o cabeçalho e a conferência do gzip
        try:
            opened += part.decompress(packed, most + 1 - len(opened))
        except zlib.error as error:
            raise _Lost("the answer is damaged") from error
        if len(opened) > most:
            raise _Lost(f"the answer is larger than {most // 1_048_576} MB")
        if not part.eof:
            raise _Lost("the answer is damaged")
        packed = part.unused_data.lstrip(b"\0")  # pode haver outro pedaço colado, ou zeros para completar o bloco
    return opened


def _origin(url: str) -> tuple[str, str]:
    parts = urllib.parse.urlsplit(url)
    return parts.scheme, parts.netloc.lower()


def _backoff(attempt: int) -> float:
    return min(20.0, 0.4 * 2 ** (attempt - 1)) * (0.7 + random.random() * 0.6)


def _reason(error: BaseException) -> str:
    if isinstance(error, (TimeoutError, socket.timeout)):
        return "timed out"
    if isinstance(error, socket.gaierror):
        return "the address was not found"
    if isinstance(error, ssl.SSLCertVerificationError):
        return f"the certificate is not valid ({error.verify_message})"
    if isinstance(error, ConnectionRefusedError):
        return "the connection was refused"
    return error.strerror if isinstance(error, OSError) and error.strerror else type(error).__name__
