"""O protocolo do login: OAuth 2 com PKCE, código de aparelho, credencial do próprio app e conta de serviço do Google.

Aqui não há cofre nem trava: isso é `auth.py`. Os endereços e o jeito de cada provedor vêm de `providers.json`; os de um servidor MCP, da
descoberta (`mcp.py`). Um login de navegador, inteiro:

    with oauth.Loopback(oauth.entry("google")["redirect"]) as back:
        connection = oauth.sign_in("google", options, back, webbrowser.open, time.time)

`options` é {"client_id", "client_secret", "scopes", "fields"}. Uma conexão serve: a antiga, para entrar de novo, ou a de `auth.filled`.
Nenhum texto daqui leva token, código ou segredo, nem quando o provedor o repete na mensagem de erro.
"""

from __future__ import annotations

import base64
import dataclasses
import errno
import functools
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import socket
import socketserver
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from racky import http, ports

WAIT = 900.0  # segundos que a pessoa tem para terminar no navegador: a senha, e às vezes um código que chega por e-mail
BACK = "http://localhost:47231/callback"  # a volta de um app que não está na tabela: porta fixa, porque a pessoa a escreve no cadastro dele
WEB = http.Client(timeout=15, tries=3, max_body=1024 * 1024)
_TOKEN = re.compile(r"[\x21-\x7e]{1,16384}")
_IN_ADDRESS = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,200}[A-Za-z0-9])?")
_ADDRESS = re.compile(r"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]{1,2000}")
_NUMBER = re.compile(r"(?:.*\.)?(?:\d+|0x[0-9a-f]*)|.*:.*")  # o que o sistema entende como número de IP, não como nome
_INSIDE = re.compile(r"[^.]*|.*\.(?:corp|home|home\.arpa|internal|intranet|lan|local|localdomain|private)")  # nomes que só existem na rede da pessoa
_HERE = ("127.0.0.1", "::1", "localhost")
LATER = frozenset({"temporarily_unavailable", "server_error", "internal_error", "fatal_error", "service_unavailable", "request_timeout",
                   "ratelimited"})
_JWT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
_PRIVATE = ("code", "code_verifier", "device_code", "refresh_token", "assertion")  # do pedido, o que nunca volta num texto
_ENDED = "{title} ended this sign-in. Sign in again."
_STRANGER = "{title} does not know this app, or its secret changed. Check the client ID."
_SAID = {
    "no_code": "{title} did not say if you allowed this. Start again.",
    "access_denied": "The sign-in was refused at {title}. Nothing was connected.",
    "expired_token": "The code expired before the sign-in was finished. Start again.",
    "invalid_scope": "{title} does not let this app ask for that access. Add it to the app, then sign in again.",
    "unauthorized_client": "{title} does not let this app sign in this way. Check the settings of the app.",
    "invalid_client": _STRANGER, "invalid_client_id": _STRANGER, "bad_client_secret": _STRANGER, "incorrect_client_credentials": _STRANGER,
    "invalid_grant": _ENDED, "invalid_refresh_token": _ENDED, "bad_refresh_token": _ENDED, "token_expired": _ENDED, "token_revoked": _ENDED,
}


class SignInFailed(Exception):
    """Este login não se completou. `reason` pode ir para a tela; `code` é o que o provedor disse, como `access_denied`."""

    def __init__(self, reason: str, code: str = ""):
        super().__init__(reason)
        self.reason, self.code = reason, code


class SignInAgain(SignInFailed):
    """A conexão morreu e só uma pessoa resolve. `scopes`, quando falta um acesso, é o que pedir desta vez."""

    def __init__(self, reason: str, code: str = "", scopes: Sequence[str] = ()):
        super().__init__(reason, code)
        self.scopes = tuple(scopes)


class _No(Exception):
    """O servidor de login entendeu e disse não. `code` é como veio; `words`, o que pode sair daqui num `SignInFailed`."""

    def __init__(self, code: str, words: tuple[str, str]):
        super().__init__(*words)
        self.code, self.words = code, words


@dataclass(frozen=True, slots=True)
class Server:
    """Um servidor de login e o jeito dele."""

    title: str
    authorize: str = ""
    token: str = ""
    device: str = ""
    issuer: str = ""
    sends_issuer: bool = False    # promete dizer quem é na volta (RFC 9207): volta sem isso é recusada
    secret: str = "optional"      # segredo do app: never (app público: a Microsoft recusa se ele vier) ou optional
    client_auth: str = "body"     # onde o app se identifica no pedido de token: body, basic ou either (tenta um, depois o outro)
    separator: str = " "          # entre os escopos
    extra: Mapping[str, str] = field(default_factory=dict)
    says: Mapping[str, str] = field(default_factory=dict)  # erro do provedor → o que a pessoa faz
    resource: str = ""            # para quem é o token (RFC 8707)
    partial: bool = False         # a pessoa pode desmarcar um acesso na tela do provedor
    keep: Sequence[str] = ()      # o que guardar da resposta além do token: o endereço da conta na Salesforce
    rotates: bool = True          # só para quem não está na tabela: o token de renovação morre ao ser usado (`auth.copies`)


# A tabela -------------------------------------------------------------------------------------------------------------------------
@functools.cache
def providers() -> dict[str, dict[str, Any]]:
    """Um item por provedor. Além do que a classe `Server` usa:

    `kind`: o melhor jeito de entrar: oauth, app (só o próprio app, sem pessoa), key (chave colada) ou cloud (o programa da nuvem).
    `scopes`: uso → escopos; `always`: os que vão sempre. `redirect`: a volta; sem `{port}` é porta fixa, porque o app registra o endereço.
    `client`, `key`, `service_account`: os caminhos, cada um com `fields` (o que digitar) e `steps` (o que fazer antes, com links).
    `client.file`: o arquivo que o provedor dá vale pelos campos (`auth.client_file`). `key.days` e `mcp.days`: depois de quantos dias a
    pessoa entra de novo, mesmo usando sempre.
    `send`: como a credencial vai no pedido, quando não é `Bearer` (`auth.access`). `test`: a chamada barata de `auth.test`.
    `mcp`: o servidor oficial em que se entra com um clique, sem criar app (`mcp.sign_in`); `regions`, o de quem tem os dados em outra
    região. O login dele não abre a API do mesmo app. `terminal`: os comandos da nuvem.
    `rotates`: o token de renovação morre ao ser usado, então não se copia uma conexão de um lugar para outro: entra-se de novo.
    `sure: false`, no item ou num passo, é o que não se provou em página oficial; `unsure` diz o quê.
    """
    return json.loads((Path(__file__).parent / "providers.json").read_text("utf-8"))


def entry(name: str) -> dict[str, Any]:
    found = providers().get(name)
    if found is None:
        raise SignInFailed(f'Racky does not know how to sign in to "{name}".')
    return found


def server(provider: str, options: Mapping[str, Any]) -> Server:
    """O servidor de login, já com a loja, o domínio ou o tenant de `options["fields"]` no endereço."""
    if options.get("server"):  # não está na tabela: o que a pessoa aprovou ao entrar fica guardado com a conexão, e só isso vale depois
        return Server(**options["server"])
    table = entry(provider)
    client, known = table.get("client", {}), options.get("fields") or {}
    addresses = {name: fill(address, known, table["title"]) for name, address in table.get("addresses", {}).items()}
    same = {name: table[name] for name in ("issuer", "separator", "extra", "says", "partial", "keep") if name in table}
    return Server(table["title"], **addresses, **same, secret=client.get("secret", "optional"), client_auth=client.get("auth", "body"))


def fill(address: str, values: Mapping[str, Any], title: str) -> str:
    """O valor entra no meio do endereço do provedor: um `/` ou `@` nele mandaria o segredo do app para outro site."""
    def put(hole: re.Match[str]) -> str:
        value = str(values.get(hole[1]) or "")
        if not _IN_ADDRESS.fullmatch(value):
            raise SignInFailed(f'"{hole[1]}" is missing or is not valid for {title}.')
        return value

    return re.sub(r"\{(\w+)\}", put, address)


# Navegador ------------------------------------------------------------------------------------------------------------------------
def sign_in(
    provider: str, options: Mapping[str, Any], back: Loopback, open: Callable[[str], Any], now: Callable[[], float],
    *, seconds: float = WAIT, client: http.Client | None = None,
) -> dict[str, Any]:
    """O login inteiro. `open` leva a pessoa à página do provedor, no navegador do sistema e nunca num embutido. `back.close()`, de outra
    thread, cancela."""
    begun = begin(provider, options, back.redirect)
    open(begun["url"])
    answer = back.wait(begun["state"], seconds)
    return finish(provider, options, back.redirect, begun, answer, now(), client=client)


def challenge(verifier: str) -> str:
    return _b64(hashlib.sha256(verifier.encode()).digest())


def begin(provider: str, options: Mapping[str, Any], redirect: str) -> dict[str, str]:
    """`url` é o que a pessoa abre. `state` e `verifier` ficam só na memória de quem chamou, até `finish`."""
    at = server(provider, options)
    if not options.get("client_id"):
        raise SignInFailed(f"{at.title} needs the client ID of an app. Create the app first.")
    if not safe(at.authorize, by=redirect) or not safe(at.token, by=redirect):
        raise SignInFailed(f"The sign-in of {at.title} uses an address that is not safe.")
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    query = {"response_type": "code", "client_id": options["client_id"], "redirect_uri": redirect, "state": state,
             "scope": at.separator.join(_asked(provider, options)), "code_challenge": challenge(verifier), "code_challenge_method": "S256",
             "resource": at.resource, **at.extra}
    text = urllib.parse.urlencode({name: value for name, value in query.items() if value}, quote_via=urllib.parse.quote)
    return {"url": at.authorize + ("&" if "?" in at.authorize else "?") + text, "state": state, "verifier": verifier}


def finish(
    provider: str, options: Mapping[str, Any], redirect: str, begun: dict[str, str], answer: Mapping[str, str], now: float,
    *, client: http.Client | None = None,
) -> dict[str, Any]:
    """Troca o código da volta pelos tokens e devolve o documento da conexão. `begun` serve uma vez: sai daqui sem `state` e `verifier`."""
    at = server(provider, options)
    state, verifier = begun.pop("state", ""), begun.pop("verifier", "")
    if not state:
        raise SignInFailed("This sign-in was already used. Start again.")
    if not _same(state, answer.get("state", "")):
        raise SignInFailed("The answer was not for this sign-in. Start again.")
    _from_the_right_place(at, answer)  # antes de ler o erro: até ele pode ser de outro servidor
    if answer.get("error") or not answer.get("code"):
        raise SignInFailed(*_words(at, answer.get("error") or "no_code", answer.get("error_description")))
    form = {"grant_type": "authorization_code", "code": answer["code"], "redirect_uri": redirect, "code_verifier": verifier,
            "resource": at.resource}
    try:
        connection = _connection(provider, options, _ask(at, form, client, app=options), now)
    except _No as no:
        raise SignInFailed(*no.words) from None
    except ports.Unavailable as error:  # o código pode já ter sido gasto: pedir de novo não é seguro, entrar de novo é
        raise SignInFailed(f"{error} Sign in again.") from None
    missing = [one.rstrip("/").rsplit("/", 1)[-1] for one in _asked(provider, options, always=False) if one not in connection["scopes"]]
    if at.partial and missing:
        raise SignInFailed(f"{at.title} did not get your permission for {', '.join(missing)}. Sign in again and tick every box.", "partial")
    return connection


def _from_the_right_place(at: Server, answer: Mapping[str, str]) -> None:
    said = answer.get("iss")
    # Sem saber o nome exato, ao menos o mesmo site: um código de outro provedor não pode ir parar neste.
    strange = said != at.issuer if at.issuer else _site(said) not in (_site(at.authorize), _site(at.token))
    if (said and strange) or (not said and at.sends_issuer):
        raise SignInFailed(f"The answer did not come from {at.title}. Start again.")


# A volta --------------------------------------------------------------------------------------------------------------------------
_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Racky</title>
<style>:root{{color-scheme:light dark}} h1{{font-size:20px;margin:0}} p{{margin:6px 0 0;opacity:.7}}
body{{font:15px/1.5 -apple-system,system-ui,sans-serif;display:grid;place-content:center;min-height:90vh;text-align:center}}</style></head>
<body><main><h1>{title}</h1><p>{text}</p></main></body></html>
"""


class Loopback:
    """Onde o navegador entrega a resposta: um servidor que só este Mac alcança, aberto só enquanto alguém está entrando.

    `address` é o `redirect` do provedor. Com `{port}` a porta é qualquer uma livre; sem ele, é a que o app registrou. O navegador pode
    entender `localhost` como 127.0.0.1 ou como ::1, então ouve nos dois: senão outro programa poderia ficar com a resposta.
    """

    def __init__(self, address: str = "http://127.0.0.1:{port}/callback"):
        parts = urllib.parse.urlsplit(address.replace("{port}", "0"))
        host = parts.hostname or ""
        self._listeners = _listen(("127.0.0.1", "::1") if host == "localhost" else (host,), parts.port or 0, self)
        self.redirect = address.replace("{port}", str(self._listeners[0].server_address[1]))
        self._host, self._path = urllib.parse.urlsplit(self.redirect).netloc, parts.path or "/"
        self._state = ""
        self._answer: dict[str, str] | None = None
        self._waiting, self._over, self._one = threading.Event(), threading.Event(), threading.Lock()
        for listener in self._listeners:
            threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def __enter__(self) -> "Loopback":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def wait(self, state: str, seconds: float = WAIT) -> dict[str, str]:
        """A resposta DESTE login. Qualquer outra recebe uma página de erro e a espera continua. Fecha tudo ao sair."""
        self._state = state
        self._waiting.set()
        try:
            if not self._over.wait(seconds):
                raise SignInFailed("The sign-in took too long. Start again.", "timeout")
            if self._answer is None:
                raise SignInFailed("The sign-in was cancelled.", "cancelled")
            return self._answer
        finally:
            self.close()

    def close(self) -> None:
        """Também cancela: quem está em `wait`, em outra thread, sai com `cancelled`."""
        with self._one:
            listeners, self._listeners = self._listeners, []
        for listener in listeners:
            listener.shutdown()
            listener.server_close()
        self._waiting.set()
        self._over.set()

    def read(self, target: str, host: str) -> dict[str, str] | None:
        """O que o navegador trouxe, ou None se não é a volta deste login. O `Host` segura um site que aponte o nome dele para cá."""
        parts = urllib.parse.urlsplit(target)
        if host.lower() != self._host or parts.path != self._path or not self._waiting.wait(10):
            return None
        pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        found = dict(pairs)
        whole = len(found) == len(pairs) and ("code" in found or "error" in found)
        return found if whole and _same(self._state, found.get("state", "")) else None

    def keep(self, answer: dict[str, str]) -> None:
        with self._one:
            if self._answer is None:
                self._answer = answer
        self._over.set()


class _Listener(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, host: str, port: int, back: Loopback):
        self.address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
        self.back = back
        super().__init__((host, port), _Visit)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """O navegador largou a conexão no meio. Não é problema nosso, e o padrão escreveria no terminal."""


class _Visit(BaseHTTPRequestHandler):
    timeout = 10  # o navegador abre conexões que nunca usa
    server: _Listener

    def do_GET(self) -> None:
        answer = self.server.back.read(self.path, self.headers.get("host", ""))
        title, text = ("You can close this tab", "Go back to Racky to continue.") if answer else (
            "This page is not part of a sign-in", "Go back to Racky and start again.")
        page = _PAGE.format(title=title, text=text).encode()
        headers = {"Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(page)), "Cache-Control": "no-store",
                   "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'", "Referrer-Policy": "no-referrer",
                   "X-Content-Type-Options": "nosniff"}
        try:
            self.send_response(200 if answer else 404)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(page)
        finally:  # depois da página, porque quem espera fecha tudo; e mesmo sem ela, se a pessoa já fechou a aba
            if answer:
                self.server.back.keep(answer)

    def version_string(self) -> str:
        return "Racky"

    def log_message(self, *_: Any) -> None:
        """O endereço da volta tem o código dentro: nunca vai para registro nenhum."""


def _listen(hosts: Sequence[str], port: int, back: Loopback) -> list[_Listener]:
    for _ in range(20):  # a porta livre em 127.0.0.1 pode estar ocupada em ::1: tenta outra
        opened: list[_Listener] = []
        try:
            for host in hosts:
                try:
                    opened.append(_Listener(host, opened[0].server_address[1] if opened else port, back))
                except OSError as error:
                    if not opened or error.errno not in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
                        raise  # os dois de cima querem dizer "sem IPv6 aqui": o navegador também não tem
            return opened
        except OSError as error:
            for listener in opened:
                listener.server_close()
            if error.errno != errno.EADDRINUSE:
                raise SignInFailed("This Mac did not let Racky wait for the answer of the browser.") from error
            if port:
                raise SignInFailed(f"Another program is using port {port} of this Mac. Close it and sign in again.", "port") from None
    raise SignInFailed("This Mac has no free port for the sign-in.", "port")


# Código de aparelho ---------------------------------------------------------------------------------------------------------------
def begin_device(provider: str, options: Mapping[str, Any], now: float, *, client: http.Client | None = None) -> dict[str, Any]:
    """A pessoa digita `code` na página `url`. O resto é para `finish_device`."""
    at = server(provider, options)
    try:
        given = _ask(at, {"scope": at.separator.join(_asked(provider, options))}, client, app=options, url=at.device)
    except _No as no:
        raise SignInFailed(*no.words) from None
    except ports.Unavailable as error:
        raise SignInFailed(str(error)) from None
    code, page, device = shown(given.get("user_code")), given.get("verification_uri"), given.get("device_code")
    life, every = _seconds(given.get("expires_in")), _seconds(given.get("interval"))
    if not code or not device or not isinstance(device, str) or not life:
        raise SignInFailed(f"{at.title} sent an answer Racky does not understand.")
    if not safe(page):
        raise SignInFailed(f"{at.title} sent a page that is not safe to open.")
    return {"code": code, "url": page, "device_code": device, "every": max(1.0, every or 5.0), "until": now + life}


def finish_device(
    provider: str, options: Mapping[str, Any], begun: Mapping[str, Any], now: float,
    *, client: http.Client | None = None, sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Espera a pessoa digitar o código, no ritmo que o provedor pediu. Para cancelar, `sleep` lança o que quiser."""
    at, every = server(provider, options), begun["every"]
    form = {"grant_type": "urn:ietf:params:oauth:grant-type:device_code", "device_code": begun["device_code"]}
    while now < begun["until"]:
        sleep(every)
        now, asked = now + every, time.monotonic()
        try:
            return _connection(provider, options, _ask(at, form, client, app=options), now)
        except ports.Unavailable:
            pass  # a rede caiu no meio da espera: o código ainda vale
        except _No as no:
            if no.code == "slow_down":
                every += 5
            elif no.code != "authorization_pending":
                raise SignInFailed(*no.words) from None
        now += time.monotonic() - asked  # um provedor que demora a responder também gasta o prazo
    raise SignInFailed(*_words(at, "expired_token"))


# Renovar --------------------------------------------------------------------------------------------------------------------------
def renew(connection: Mapping[str, Any], now: float, *, client: http.Client | None = None) -> dict[str, Any]:
    """A conexão com um token de acesso novo, ou o primeiro token de uma conexão `app`.

    Muitos provedores matam o token de renovação antigo aqui: o documento devolvido se grava ANTES de usar (`auth.fresh` faz isso). O
    pedido é repetido quando a resposta se perde: ou o provedor devolve o par novo de novo, ou diz que o antigo morreu, e a pessoa entra
    outra vez. `ports.Unavailable` quando não deu para saber; `SignInAgain` em tudo o que não passa sozinho.
    """
    if connection["kind"] == "key":
        raise SignInAgain("This key does not work anymore. Create another one and connect again.")
    try:
        at, app = server(connection["provider"], connection), connection
        if connection["kind"] == "app" and "service_account" in entry(connection["provider"]):
            form, app = {"grant_type": _JWT, "assertion": _assertion(connection, at.token, now)}, None
        elif connection["kind"] == "app":
            form = {"grant_type": "client_credentials"}
        elif connection.get("refresh_token"):
            form = {"grant_type": "refresh_token", "refresh_token": connection["refresh_token"], "resource": at.resource}
        else:
            raise SignInAgain(_ENDED.format(title=at.title))
        return _signed(at, connection, _ask(at, form, client, app=app, repeat=True), now)
    except _No as no:
        raise SignInAgain(*no.words) from None
    except SignInFailed as error:  # falta a loja, ou a chave do arquivo não presta
        raise SignInAgain(error.reason, error.code) from None


def register(url: str, redirect: str, *, method: str = "none", client: http.Client | None = None) -> dict[str, str]:
    """O provedor cria na hora um app só para este Mac (RFC 7591): é o que dispensa a pessoa de criar o dela.

    Deixa um registro no provedor, então só se chama depois que a pessoa clicou. Devolve `client_id`, `client_secret` e `client_auth`.
    """
    asked = {"client_name": "Racky", "application_type": "native", "redirect_uris": [redirect], "response_types": ["code"],
             "grant_types": ["authorization_code", "refresh_token"], "token_endpoint_auth_method": method}
    try:
        given = read((client or WEB).post(url, json=asked, headers={"accept": "application/json"}).body)
    except http.HTTPError as error:
        raise SignInFailed(f"The app did not accept Racky (status {error.status}).", "register") from None
    except http.Unreachable as error:
        raise SignInFailed(f"The app did not answer the request to connect Racky ({error.reason}).", "register") from None
    made = {name: given.get(name) or "" for name in ("client_id", "client_secret")} if isinstance(given, dict) else {}
    if not made or not all(isinstance(value, str) for value in made.values()) or not made["client_id"]:
        raise SignInFailed("The app sent an answer Racky does not understand.", "register")
    # Quem dá um segredo a quem não pediu, e não diz onde ele vai, espera o padrão da RFC 7591.
    way = given.get("token_endpoint_auth_method") or ("client_secret_basic" if method == "none" else method)
    return {**made, "client_auth": "basic" if way == "client_secret_basic" and made["client_secret"] else "body"}


# Pedidos e respostas --------------------------------------------------------------------------------------------------------------
def _ask(
    at: Server, form: Mapping[str, str], client: http.Client | None, *, app: Mapping[str, Any] | None, url: str = "", repeat: bool = False,
) -> dict[str, Any]:
    """Um pedido ao servidor de login. Lança `_No` quando ele recusa e `ports.Unavailable` quando não dá para saber o que houve.

    `app` diz quem pede (`client_id` e `client_secret`); None quando o próprio pedido já vai assinado.
    """
    if at.client_auth == "either":
        try:
            return _ask(dataclasses.replace(at, client_auth="body"), form, client, app=app, url=url, repeat=repeat)
        except _No as no:  # quem só aceita no cabeçalho recusa antes de olhar o código ou o token, que continuam valendo
            if not (app and app.get("client_secret")) or no.code not in ("invalid_client", "invalid_request", "status 400", "status 401"):
                raise
        at = dataclasses.replace(at, client_auth="basic")
    sent = {name: value for name, value in form.items() if value}
    headers = {"accept": "application/json"}  # sem isto o GitHub responde em formulário
    secret = app.get("client_secret") or "" if app and at.secret != "never" else ""
    if app and secret and at.client_auth == "basic":
        pair = ":".join(urllib.parse.quote(one, safe="") for one in (app["client_id"], secret))
        headers["authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    elif app:
        sent |= {"client_id": app["client_id"], **({"client_secret": secret} if secret else {})}
    try:
        answer = (client or WEB).post(url or at.token, form=sent, headers=headers, ok=(200, 201, 400, 401, 403), repeat=repeat)
    except http.HTTPError as error:
        raise ports.Unavailable(f"{at.title} answered with status {error.status} instead of the sign-in.", error.retry_after) from None
    except http.Unreachable as error:
        raise ports.Unavailable(f"{at.title} did not answer the sign-in ({error.reason}).") from None
    return _given(at, answer, [secret, headers.get("authorization", "").removeprefix("Basic "), *(sent[name] for name in _PRIVATE if name in sent)])


def _given(at: Server, answer: http.Response, private: Sequence[str]) -> dict[str, Any]:
    """A resposta que deu certo. Um não de verdade traz `error` ou é um 400 ou 401; o resto é um tropeço do servidor, que passa."""
    said = read(answer.body)
    if not isinstance(said, dict):
        page = re.search(r"Oauth error (\w{1,60})", answer.text)  # a Shopify responde com uma página
        said = {"error": page[1]} if page else {}
    code = said.get("error")
    if said and not code and answer.status < 300:
        return said
    if not code or not isinstance(code, str):
        code = f"status {answer.status}" if answer.status in (400, 401) else "server_error"
    if code in LATER:
        raise ports.Unavailable(f"{at.title} answered with status {answer.status} instead of the sign-in.")
    raise _No(code, _words(at, code, said.get("error_description"), private))


def _connection(provider: str, options: Mapping[str, Any], given: Mapping[str, Any], now: float) -> dict[str, Any]:
    at = server(provider, options)
    kept = {name: given[name] for name in at.keep if isinstance(given.get(name), str)}
    connection = {"provider": provider, "kind": "oauth", "account": _account(given), "refresh_token": "", "client_id": options["client_id"],
                  "client_secret": options.get("client_secret") or "", "scopes": _asked(provider, options),
                  "fields": {**(options.get("fields") or {}), **kept}, "signed_in_at": now}
    connection |= {name: options[name] for name in ("webhook_secret", "server", "for", "dial") if options.get(name)}  # entrar de novo não apaga estes
    return _signed(at, connection, given, now)


def _signed(at: Server, connection: Mapping[str, Any], given: Mapping[str, Any], now: float) -> dict[str, Any]:
    """A conexão com os tokens que chegaram. Sem token de renovação novo, o antigo continua valendo."""
    token, again = given.get("access_token"), given.get("refresh_token") or connection.get("refresh_token") or ""
    if not isinstance(token, str) or not isinstance(again, str) or not _TOKEN.fullmatch(token) or (again and not _TOKEN.fullmatch(again)):
        raise ports.Unavailable(f"{at.title} sent an answer Racky does not understand.")
    said, life = given.get("scope"), _seconds(given.get("expires_in"))
    scopes = re.findall(r"[^\s,]+", said) if isinstance(said, str) else []
    return {**connection, "access_token": token, "refresh_token": again, "renewed_at": now,
            "expires_at": now + life if life else None,  # sem um prazo que se entenda, o token vale até o app recusar
            "scopes": scopes or list(connection.get("scopes") or ())}


def _seconds(said: Any) -> float | None:
    """Um prazo que o provedor disse, ou None quando não dá para entender. Mais de 30 anos é o mesmo que nunca, e nem data vira."""
    try:
        life = float(said)
    except (TypeError, ValueError, OverflowError):
        return None
    return life if 0 < life < 1e9 else None


def _asked(provider: str, options: Mapping[str, Any], *, always: bool = True) -> list[str]:
    """Os escopos do pedido. O conector pode dizer o uso (`gmail`), que a tabela traduz, ou o escopo inteiro."""
    table = {} if options.get("server") else entry(provider)
    uses, found = table.get("scopes") or {}, list(table.get("always") or ()) if always else []
    for one in options.get("scopes") or ():
        found += uses.get(one, [one])
    return list(dict.fromkeys(found))


def _words(at: Server, code: str, text: Any = None, private: Sequence[str] = ()) -> tuple[str, str]:
    """(o que a pessoa lê, o código). O texto do provedor só aparece quando não temos um nosso."""
    ours = next((said for sign, said in at.says.items() if sign == code or sign in str(text or "")), _SAID.get(code))
    if code not in _SAID and code not in at.says:
        code = line(code, 60, private=private)
    if ours:
        return ours.replace("{title}", at.title), code
    why = line(text, private=private) or code
    return f"{at.title} refused the sign-in{f': {why}' if why else ''}.", code


def _account(given: Mapping[str, Any]) -> str:
    """Quem entrou. A assinatura do `id_token` não é conferida: ele acabou de vir do servidor de login, por TLS (OpenID Core 3.1.3.7)."""
    parts = str(given.get("id_token") or "").split(".")
    try:
        said = read(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))) if len(parts) == 3 else None
    except ValueError:
        said = None
    return shown(said.get("email") or said.get("preferred_username")) if isinstance(said, dict) else ""


# O que vem de fora ----------------------------------------------------------------------------------------------------------------
def read(text: str | bytes) -> Any:
    """Um JSON que alguém mandou, ou None quando não é um. Fundo demais também não é."""
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def line(text: Any, most: int = 200, *, private: Sequence[str] = ()) -> str:
    """Um texto de fora numa linha para a tela. `private` é o que foi no pedido, e não volta nem escrito como num endereço."""
    said = text if isinstance(text, str) else ""
    for written in (str, urllib.parse.unquote):
        said = written(said)
        for value in filter(None, private):
            said = said.replace(value, "...")
    return re.sub(r"[^\w .,:;'()/@-]", "", said.strip().partition("\n")[0])[:most].strip(" .")


def shown(name: Any) -> str:
    """O nome de uma conta como veio, só sem o que não se vê e sem passar de uma linha."""
    return "".join(filter(str.isprintable, name)).strip()[:200] if isinstance(name, str) else ""


def safe(address: Any, by: str = "") -> bool:
    """https e só os caracteres de um endereço: um destes vai para o navegador da pessoa. E ninguém na web manda o Racky para dentro da rede
    dela. `by` é o endereço de quem mandou: a própria máquina dele sempre pode, entre programas deste computador nem precisa de https, e quem já
    está na rede da pessoa pode citar outro nome de lá."""
    host, other = _host(address), _host(by)
    if host in _HERE and other in _HERE or http.near(host):
        return True
    near = bool(other and _INSIDE.fullmatch(host.rstrip(".")) and not _public(other))
    return bool(host) and address.startswith("https:") and (host == other or _public(host) or near and not _here(host))


def _host(address: Any) -> str:
    """A máquina de um endereço, ou vazio quando ele não serve."""
    if not isinstance(address, str) or not _ADDRESS.fullmatch(address):
        return ""
    try:
        parts = urllib.parse.urlsplit(address)
        return "" if parts.port == 0 or "@" in parts.netloc or "%" in parts.netloc else parts.hostname or ""
    except ValueError:
        return ""


def _here(host: str) -> bool:
    return host.rstrip(".") == "localhost" or host.rstrip(".").endswith(".localhost")


def _site(address: Any) -> str:
    """As duas últimas partes do nome: `login.acme.com` e `api.acme.com` são do mesmo site."""
    return ".".join(_host(address).rstrip(".").split(".")[-2:])


def _public(host: str) -> bool:
    """Fica na internet aberta, até onde o endereço diz: para onde um nome aponta só se sabe ao conectar."""
    host = host.rstrip(".")
    if not _NUMBER.fullmatch(host):
        return not _here(host) and not _INSIDE.fullmatch(host)
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:  # 2130706433 e 0x7f.1 também são 127.0.0.1
        return False


def _same(ours: str, theirs: str) -> bool:
    return bool(ours) and hmac.compare_digest(ours.encode(), theirs.encode("utf-8", "surrogatepass"))


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


# Conta de serviço do Google -------------------------------------------------------------------------------------------------------
_RSA = bytes.fromhex("2a864886f70d010101")  # rsaEncryption
_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")  # o começo de uma assinatura PKCS#1 v1.5 com SHA-256


def _assertion(connection: Mapping[str, Any], audience: str, now: float) -> str:
    """O pedido assinado que vale por um login: quem é, o que quer e até quando. `audience` vem da tabela, nunca do arquivo da pessoa."""
    head = {"alg": "RS256", "typ": "JWT", "kid": connection["fields"].get("key_id") or None}
    claims = {"iss": connection["client_id"], "scope": " ".join(_asked(connection["provider"], connection, always=False)), "aud": audience,
              "iat": int(now), "exp": int(now) + 3600}
    text = ".".join(_b64(json.dumps({k: v for k, v in part.items() if v}, separators=(",", ":")).encode()) for part in (head, claims))
    return f"{text}.{_b64(rs256(text.encode(), connection['client_secret']))}"


def rs256(text: bytes, pem: str) -> bytes:
    """Assina com RSA e SHA-256. A biblioteca padrão não tem RSA, e aqui basta uma conta por hora: 5 ms com os 2048 bits do Google.

    `pow` não leva sempre o mesmo tempo, então isto não serve para quem assina a pedido de um estranho que possa medir.
    """
    n, e, p, q, dp, dq, inverse = _private_key(pem)
    size = (n.bit_length() + 7) // 8
    digest = _SHA256 + hashlib.sha256(text).digest()
    block = int.from_bytes(b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest, "big")
    first, second = pow(block, dp, p), pow(block, dq, q)  # teorema chinês do resto: 3 a 4 vezes mais rápido que com o expoente inteiro
    signed = second + (first - second) * inverse % p * q
    if pow(signed, e, n) != block:  # uma conta errada aqui entregaria a chave a quem visse a assinatura
        raise SignInFailed("The private key in this file is damaged.")
    return signed.to_bytes(size, "big")


def _private_key(pem: str) -> tuple[int, int, int, int, int, int, int]:
    """n, e, p, q, dp, dq e o inverso de q, de uma chave PKCS#8 (RFC 5958 e RFC 8017)."""
    body = re.fullmatch(r"\s*-----BEGIN PRIVATE KEY-----([A-Za-z0-9+/=\s]+)-----END PRIVATE KEY-----\s*", pem)
    try:
        ((_, whole),) = _der(base64.b64decode("".join(body[1].split()), validate=True))
        _, (_, kind), (_, inside) = _der(whole)[:3]
        ((_, numbers),) = _der(inside)
        _, n, e, _, p, q, dp, dq, inverse = (int.from_bytes(value, "big") for _, value in _der(numbers)[:9])
        # Sem os limites, um arquivo com números enormes prenderia o Racky por minutos em `pow`.
        if _der(kind)[0][1] != _RSA or not 2048 <= n.bit_length() <= 4096 or max(e, p, q, dp, dq, inverse) >= n or p * q != n:
            raise ValueError
    except (TypeError, ValueError, IndexError):
        raise SignInFailed("The private key in this file is not an RSA key Racky can use.") from None
    return n, e, p, q, dp, dq, inverse


def _der(data: bytes) -> list[tuple[int, bytes]]:
    """Os itens de um trecho DER: (tipo, conteúdo)."""
    items, at = [], 0
    while at < len(data):
        kind, size = data[at], data[at + 1]
        at += 2
        if size & 0x80:
            at, size = at + (size & 0x7F), int.from_bytes(data[at:at + (size & 0x7F)], "big")
        items.append((kind, data[at:at + size]))
        at += size
    return items
