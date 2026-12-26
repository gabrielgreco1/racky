"""O servidor HTTP do serviço local. Só traduz: confere na `Gate`, acha quem responde no `Service`, escreve JSON.

Quem sabe das coisas é o `Service` (`control/service.py`; nos exemplos, `fixtures/serve.py`). Nada aqui conhece pipeline. Quem pode pedir o quê está em
`READ` e `SEND`, e vale para todo `Service`: o que não está ali não existe.
"""

from __future__ import annotations

import http.server
import json
import re
import secrets
import select
import socket
import socketserver
import threading
import urllib.parse
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, Protocol

from racky.control.gate import Gate, Refused, Who, is_page
from racky.control.stream import Hub, line

MAX_BODY = 2 * 1024 * 1024
MAX_STREAMS = 32
MAX_TOPICS = 12
ANYONE, PERSON, APP = ("app", "web", "agent"), ("app", "web"), ("app",)
# Nome do pedido e quantas partes ele tem → quem pode. `06-servico.md`, "Pedidos"
READ = {("home", 1): ANYONE, ("pipeline", 3): ANYONE, ("agent", 2): ANYONE, ("panel", 5): ANYONE, ("pulse", 2): ANYONE, ("pipelines", 3): ANYONE, ("library", 1): ANYONE,
        ("new", 1): PERSON, ("connections", 1): PERSON, ("sign-in", 2): PERSON, ("sessions", 1): PERSON, ("chat", 2): PERSON, ("computers", 1): PERSON, ("data", 1): PERSON}
SEND = {("pipelines", 1): PERSON, ("pipelines", 3): ANYONE, ("connections", 2): PERSON, ("sign-ins", 2): PERSON, ("chat", 2): PERSON, ("chat", 3): PERSON, ("cli", 1): ("app", "agent")}
_PART = re.compile(r"@?[A-Za-z0-9][A-Za-z0-9._:-]{0,119}")
_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
          ".png": "image/png", ".woff2": "font/woff2", ".json": "application/json", ".txt": "text/plain; charset=utf-8"}
_PAGE_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; font-src 'self'; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
_LOGO_POLICY = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


class Problem(Exception):
    """Um não que a pessoa entende: `text` diz o que houve e o que fazer. `action` vira um botão."""

    def __init__(self, text: str, status: int = 400, action: Mapping[str, Any] | None = None):
        super().__init__(text)
        self.text, self.status, self.action = text, status, action


class Bridge(Protocol):
    """O lado do servidor na ponte com o app (`control/bridge.py`)."""

    def attach(self) -> Iterator[dict[str, Any]]: ...                       # o que o app tem que fazer, um por linha; a ponte antiga cai
    def answer(self, id: str, body: dict[str, Any]) -> None: ...
    def push(self, topic: str, doc: dict[str, Any]) -> None: ...


class Service(Protocol):
    hub: Hub
    version: str
    bridge: Bridge

    def document(self, topic: str, query: Mapping[str, str], who: Who) -> dict[str, Any] | None: ...  # None = não existe
    def post(self, path: list[str], body: dict[str, Any], who: Who) -> dict[str, Any]: ...            # caminho depois de /api/
    def logo(self, name: str, dark: bool) -> bytes | None: ...
    def picture(self, computer: str) -> tuple[str, bytes] | None: ...                                # foto de computador: (tipo, bytes)
    def offered(self, who: Who, what: str) -> None: ...                                              # a pessoa recebeu esta tela, `<id>/<hash>`: só agora o sim dela vale


class Server:
    """Ouve em 127.0.0.1 e ::1 na mesma porta. `start` devolve na hora; `stop` fecha tudo, inclusive os fluxos abertos."""

    poll = 0.5            # de quanto em quanto tempo olha se é para parar; os testes usam menos

    def __init__(self, service: Service, web: Path, *, port: int = 0, app_key: str = "", agent_token: str = "", log: Callable[[str], None] = lambda _: None):
        self.service, self.log = service, log
        self.files = {"/" if f.name == "index.html" else "/assets/" + f.relative_to(web).as_posix(): f for f in sorted(web.rglob("*")) if f.is_file()} if web.is_dir() else {}
        self.streams = threading.BoundedSemaphore(MAX_STREAMS)
        handler = type("Handler", (_Handler,), {"server_": self})
        self._servers = _both(port, handler)
        self.port = self._servers[0].server_address[1]
        self.gate = Gate(self.port, app_key or secrets.token_urlsafe(32), agent_token or secrets.token_urlsafe(32))

    def start(self) -> Server:
        for server in self._servers:
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": self.poll}, daemon=True, name="racky-http").start()
        return self

    def stop(self) -> None:
        self.service.hub.close()
        for server in self._servers:
            server.shutdown()
            server.server_close()


class _Listen(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def server_bind(self) -> None:
        """Sem perguntar à rede o nome deste computador, como o `HTTPServer` faz: com um DNS ruim cada pergunta leva segundos, e ninguém usa a resposta."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Navegador que fecha a aba no meio não é erro nosso."""


class _Listen6(_Listen):
    address_family = socket.AF_INET6


def _both(port: int, handler: type[http.server.BaseHTTPRequestHandler]) -> list[_Listen]:
    """O MESMO número em 127.0.0.1 e ::1, ou outro número. Meio número livre quer dizer que outro programa está na outra metade, e o navegador pode
    cair nele. `port` é a de ontem: ocupada, sorteia. Mac sem IPv6 fica só com 127.0.0.1."""
    try:
        _Listen6(("::1", 0), handler).server_close()
        six = True
    except OSError:
        six = False
    for wanted in [port] * bool(port) + [0] * 30:
        try:
            four = _Listen(("127.0.0.1", wanted), handler)
        except OSError:
            continue
        if not six:
            return [four]
        try:
            return [four, _Listen6(("::1", four.server_address[1]), handler)]
        except OSError:
            four.server_close()
    raise OSError("there is no free port on this Mac")


class _Handler(http.server.BaseHTTPRequestHandler):
    server_: Server
    protocol_version = "HTTP/1.1"
    server_version = "Racky"
    sys_version = ""
    timeout = 60

    def log_message(self, format: str, *args: Any) -> None:
        """O registro é nosso e nunca leva endereço com pergunta nem corpo."""

    def do_GET(self) -> None:
        self._serve("GET")

    def do_POST(self) -> None:
        self._serve("POST")

    def do_HEAD(self) -> None:
        self._serve("HEAD")

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_HEAD

    def _serve(self, method: str) -> None:
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query, keep_blank_values=True, max_num_fields=40))
        try:
            who = self.server_.gate.admit(method, url.path, {name.lower(): value for name, value in self.headers.items()})
            if method == "POST":
                self._json(200, self._post(url.path, self._body(), who))
            elif url.path == "/api/stream":
                self._stream([v for k, v in urllib.parse.parse_qsl(url.query) if k == "topic"], who)
            elif url.path == "/api/bridge":
                who.must_be_app()
                self._bridge()
            else:
                self._get(url.path, query, who)
        except Refused as no:
            self.server_.log(f"refused {method} {url.path[:120]}: {no.why}")
            self._refuse(no.status, {"error": {"text": no.text}})
        except Problem as no:
            self._refuse(no.status, _said(no))
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as error:  # noqa: BLE001 - nada daqui pode derrubar o serviço nem contar segredo na resposta
            self._refuse(500, self._broke(method, url.path, error))

    def _broke(self, method: str, path: str, error: Exception) -> dict[str, Any]:
        code = secrets.token_hex(3)
        self.server_.log(f"error {code} in {method} {path[:120]}: {type(error).__name__}: {str(error)[:300]}")
        return {"error": {"text": f"Something went wrong in Racky. The log has the details, code {code}."}}

    # Ler ---------------------------------------------------------------------------------------------------------------------------
    def _body(self) -> dict[str, Any]:
        if self.headers.get("transfer-encoding"):
            self.close_connection = True
            raise Refused(411, "Send the size of the body.")
        try:
            size = int(self.headers.get("content-length") or "0")
        except ValueError:
            size = -1
        if not 0 <= size <= MAX_BODY:
            self.close_connection = True                          # o resto do corpo ficaria na ligação e viraria outro pedido
            raise Refused(413, "That is too big to send.")
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
        except (ValueError, RecursionError):
            raise Refused(400, "That is not JSON.") from None
        if not isinstance(body, dict):
            raise Refused(400, "Send a JSON object.")
        return body

    def _get(self, path: str, query: Mapping[str, str], who: Who) -> None:
        service = self.server_.service
        file = self.server_.files.get("/" if is_page(path) else path)
        if file:
            return self._bytes(200, _TYPES.get(file.suffix, "application/octet-stream"), file.read_bytes(), {"content-security-policy": _PAGE_POLICY, "cross-origin-opener-policy": "same-origin"})
        if path == "/api/health":
            return self._json(200, {"ok": True, "version": service.version})
        if path.startswith("/api/logos/") and path.endswith(".svg"):
            logo = service.logo("/".join(_parts(path[len("/api/logos/"):-4], 2)), query.get("dark") == "1")
            if logo is None and "@" not in path:
                logo = service.logo("app", query.get("dark") == "1")  # marca que o Racky não tem: o desenho neutro, igual no app
            if logo is None:
                raise Problem("There is no logo with this name.", 404)
            return self._bytes(200, "image/svg+xml", logo, {"content-security-policy": _LOGO_POLICY, "cache-control": "max-age=3600"})
        if path.startswith("/api/"):
            parts = _parts(path[5:], 6)
            if parts[0] == "computers" and len(parts) == 3 and parts[2] == "picture":
                who.must_be_person()
                found = service.picture(parts[1])
                if found:
                    return self._bytes(200, found[0] if found[0] in ("image/png", "image/jpeg") else "application/octet-stream", found[1])
            elif (doc := service.document(_allowed(READ, parts, who), query, who)) is not None and parts[0] != "pulse":
                self._json(200, doc)
                return self._offered(doc, who)
        raise Problem("There is nothing here.", 404)

    def _post(self, path: str, body: dict[str, Any], who: Who) -> dict[str, Any]:
        gate = self.server_.gate
        if path == "/api/session":
            return {"key": gate.open(str(body.get("code", "")))}
        if path == "/api/session/code":
            who.must_be_app()
            return {"code": gate.code()}
        if path == "/api/session/close":
            who.must_be_person()
            gate.close(who.session if who.level == "web" else str(body.get("id", "")))
            return {"ok": True}
        if not path.startswith("/api/"):
            raise Problem("There is nothing here.", 404)
        parts = _parts(path[5:], 6)
        if parts[0] == "bridge" and len(parts) == 2:
            who.must_be_app()
            bridge = self.server_.service.bridge
            bridge.push(str(body.get("topic", "")), body.get("doc") or {}) if parts[1] == "push" else bridge.answer(parts[1], body)
            return {"ok": True}
        _allowed(SEND, parts, who)
        return self.server_.service.post(parts, body, who)

    # Escrever ----------------------------------------------------------------------------------------------------------------------
    def _stream(self, topics: list[str], who: Who) -> None:
        if not 0 < len(topics) <= MAX_TOPICS:
            raise Problem(f"Ask for 1 to {MAX_TOPICS} topics.")
        for topic in topics:
            _allowed(READ, _parts(topic, 6), who)
        service = self.server_.service
        if not self.server_.streams.acquire(blocking=False):
            raise Problem("Too many Racky pages are open. Close one and reload.", 503)
        listener = service.hub.listen(topics)
        try:
            self._head(200, "application/x-ndjson", {"transfer-encoding": "chunked"})
            for topic in listener.topics:
                if topic.startswith("pulse/") or self._left():
                    continue
                try:
                    doc = service.document(topic, {}, who)
                except Problem as no:                             # um tópico que não abre não leva os outros junto: a resposta já começou
                    self._chunk(line({"topic": topic, **_said(no)}))
                except Exception as error:  # noqa: BLE001
                    self._chunk(line({"topic": topic, **self._broke("GET", f"/api/stream {topic}", error)}))
                else:
                    listener.put(topic, doc) if doc is not None else self._chunk(line({"topic": topic, "gone": True}))
                    self._tell(listener.ready()[0], who)          # a caixa clicada vem primeiro, e não espera as contas das outras
            self._tell(listener.messages(lambda: self.server_.gate.alive(who) and not self._left()), who)
            self._chunk(b"")
        finally:
            service.hub.leave(listener)
            self.server_.streams.release()
            self.close_connection = True

    def _tell(self, messages: Iterable[dict[str, Any]], who: Who) -> None:
        for message in messages:
            self._chunk(line(message))
            self._offered(message.get("doc") or {}, who)

    def _left(self) -> bool:
        """O outro lado fechou. Quem clica depressa abre um fluxo por caixa: sem isto cada um guarda o lugar até o próximo sinal, 15 s depois."""
        try:
            return bool(select.select([self.connection], [], [], 0)[0]) and not self.connection.recv(1, socket.MSG_PEEK)
        except (OSError, ValueError):
            return True

    def _bridge(self) -> None:
        """A ponte: o app fica ligado aqui e recebe o que tem que fazer. Quando ele some, `close` avisa quem estava esperando."""
        asked = self.server_.service.bridge.attach()
        try:
            self._head(200, "application/x-ndjson", {"transfer-encoding": "chunked"})
            for message in asked:
                self._chunk(line(message))
            self._chunk(b"")
        finally:
            asked.close()  # type: ignore[attr-defined]
            self.close_connection = True

    def _offered(self, doc: Mapping[str, Any], who: Who) -> None:
        """O que a pessoa pode aprovar nesta tela. O `id` conta: dois planos podem criar o mesmo e só um deles desfazer um conserto."""
        for one in doc.get("actions") or () if who.person else ():
            args = one.get("args") or {}
            if "hash" in args:
                self.server_.service.offered(who, f"{args.get('plan') or args.get('fix')}/{args['hash']}")

    def _chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def _refuse(self, status: int, body: dict[str, Any]) -> None:
        self.close_connection = True
        try:
            self._json(status, body)
        except (ConnectionError, TimeoutError, ValueError):
            pass

    def _json(self, status: int, body: Any) -> None:
        self._bytes(status, "application/json; charset=utf-8", json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode())

    def _bytes(self, status: int, kind: str, data: bytes, headers: Mapping[str, str] | None = None) -> None:
        self._head(status, kind, {"content-length": str(len(data)), **(headers or {})})
        if self.command != "HEAD":
            self.wfile.write(data)

    def _head(self, status: int, kind: str, headers: Mapping[str, str]) -> None:
        self.send_response(status)
        for name, value in {"content-type": kind, "cache-control": "no-store", "x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
                            "cross-origin-resource-policy": "same-origin", **headers, **({"connection": "close"} if self.close_connection else {})}.items():
            self.send_header(name, value)
        self.end_headers()


def _said(no: Problem) -> dict[str, Any]:
    return {"error": {"text": no.text, **({"action": dict(no.action)} if no.action else {})}}


def _allowed(table: Mapping[tuple[str, int], tuple[str, ...]], parts: list[str], who: Who) -> str:
    """O pedido inteiro, se existe e se esta chave pode. Página pede o mesmo que o app; agente, só o que não é da pessoa."""
    levels = table.get((parts[0], len(parts)))
    if levels is None:
        raise Problem("There is nothing here.", 404)
    if who.level not in levels:
        raise Refused(403, "Only you can do this, in Racky.", f"{who.level} asked for {parts[0]}")
    return "/".join(parts)


def _parts(path: str, most: int) -> list[str]:
    """Nomes conferidos um a um: sem `..`, sem barra escondida, sem espaço, sem vazio."""
    parts = [urllib.parse.unquote(part) for part in path.split("/")]
    if not 0 < len(parts) <= most or not all(_PART.fullmatch(part) and ".." not in part for part in parts):
        raise Problem("There is nothing here.", 404)
    return parts
