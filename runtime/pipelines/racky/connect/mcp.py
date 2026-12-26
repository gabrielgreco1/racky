"""Cliente de servidor MCP remoto (HTTP com fluxo), com login de um clique.

É o caminho sem app próprio: o servidor diz quem cuida do login dele, esse provedor registra o Racky na hora, e a pessoa só permite.

    with oauth.Loopback() as back:
        connection = mcp.sign_in("https://mcp.notion.com/mcp", back, webbrowser.open, time.time, title="Notion")

A conexão que sai daqui é como as outras: `auth.fresh` renova, `auth.access` entrega. Ela só abre o servidor MCP, não a API do mesmo app.
No conector, com `"hosts": ["{host}"]`:

    try:
        with mcp.Client(ctx.values["url"], ctx.http) as server:
            rows = mcp.data(server.call("search", {"query": "orders"}))
    except mcp.Failed as error:
        ctx.stop(str(error))
    except mcp.SignInAgain as error:
        ctx.sign_in(error.reason)

Vale a versão 2026-07-28, sem sessão. As anteriores, com `initialize` e `Mcp-Session-Id`, também funcionam: o primeiro pedido descobre.
O transporte de 2024 (HTTP+SSE) está aposentado e não é atendido. O que o servidor escreve é dado: nunca vira instrução nem comando.
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import itertools
import json
import re
import urllib.parse
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any

from racky import __version__, http
from racky.connect import oauth
from racky.connect.oauth import SignInAgain, SignInFailed

MODERN = "2026-07-28"
OLDER = ("2025-11-25", "2025-06-18", "2025-03-26")
_ME = {"name": "Racky", "version": __version__}
_META = "io.modelcontextprotocol/"
_MARK = "x-mcp-header"
_HEADER_MISMATCH, _INTERNAL = -32020, -32603
_UNRELATED = frozenset({401, 403}) | http.RETRY  # falta login ou o servidor está ocupado: não diz nada sobre a versão que ele fala
_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")
_CHALLENGE = re.compile(r'(?<!\w)(\w++)\s*+=\s*+(?:"((?:[^"\\]|\\.)*+)"|([^\s",]++))')  # sem voltar atrás: o texto é de um estranho
_STRANGE = "This address does not answer like an MCP server."
_NEWER = "This server speaks a version of MCP that Racky does not know."
_FORGOT = {"invalid_client": "{title} does not remember Racky anymore. Sign in again."}  # um registro na hora não dura para sempre


class Failed(Exception):
    """O servidor entendeu o pedido e não fez. `code` é o número do erro do protocolo, ou 0 quando foi a própria ferramenta que falhou."""

    def __init__(self, text: str, code: int = 0, data: Any = None):
        super().__init__(text[:1000])
        self.code, self.data = code, data


# Usar -----------------------------------------------------------------------------------------------------------------------------
class Client:
    """Fala com um servidor MCP. `web` já leva a credencial: num conector é o `ctx.http`, que também só deixa falar com os `hosts`.

    Um 401 sai como `http.HTTPError`, que o motor entende como login vencido. Fora do motor, `renew` devolve os cabeçalhos com um token
    novo, e o pedido é refeito uma vez. Falta de permissão sai como `SignInAgain`, com os escopos que faltam.

    `timeout` conta os segundos sem chegar nada: um servidor que não fecha o fluxo e segue mandando sinal de vida não é cortado por ele.
    """

    def __init__(self, url: str, web: http.Client, *, renew: Callable[[], Mapping[str, str]] | None = None, timeout: float = 120.0):
        self.url = url
        self.skipped: dict[str, str] = {}  # as ferramentas que o servidor descreveu errado, com o motivo
        self._web, self._renew, self._timeout = web, renew, timeout
        self._renewed: dict[str, str] = {}
        self._version = self._session = ""
        self._tools: dict[str, dict[str, Any]] | None = None
        self._ids = itertools.count(1)

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def tools(self) -> list[dict[str, Any]]:
        """As ferramentas, como o servidor as descreve: `name`, `description`, `inputSchema`..."""
        found, cursor = {}, None
        for _ in range(100):  # um servidor com defeito poderia nunca dizer que acabou
            page = self._ask("tools/list", {"cursor": cursor} if cursor else {}, {}, True)
            for tool in _each(page.get("tools"), dict):
                name, wrong = str(tool.get("name")), _wrong(tool)
                if wrong:
                    self.skipped[name] = wrong
                else:
                    found[name] = tool
            cursor = page.get("nextCursor")
            if not cursor:
                break
        self._tools = found
        return list(found.values())

    def call(self, name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """O resultado de uma ferramenta; `data` tira o conteúdo. Não insiste sozinho: só quem chama sabe se repetir faz mal."""
        params = {"name": name, "arguments": dict(arguments or {})}

        def once() -> dict[str, Any]:
            return self._ask("tools/call", params, self._mirrored(params), False)

        try:
            result = once()
        except Failed as error:
            if error.code != _HEADER_MISMATCH:
                raise
            self._tools = None  # o servidor mudou a ferramenta depois que a lista foi lida, e por isso nem fez o pedido
            result = once()
        if result.get("isError"):
            raise Failed(_text(result) or f'"{name}" failed.')
        return result

    def close(self) -> None:
        if self._session:
            with contextlib.suppress(http.HTTPError, http.Unreachable):  # o servidor pode não aceitar, e aí ela vence sozinha
                self._web.delete(self.url, headers={**self._shaken(), **self._renewed}, tries=1)
        self._version = self._session = ""

    # Por dentro ------------------------------------------------------------------------------------------------------------------
    def _mirrored(self, params: Mapping[str, Any]) -> dict[str, str]:
        """Os argumentos que vão também em cabeçalho, para quem encaminha o pedido não abrir o corpo. A lista de ferramentas diz quais."""
        self._meet()
        if self._version != MODERN:
            return {}
        if self._tools is None:
            self.tools()
        tool = (self._tools or {}).get(params["name"])
        if tool is None:
            raise Failed(f'Racky cannot use "{params["name"]}": {self.skipped.get(params["name"], "this server does not have it")}.')
        sent = {}
        for path, one in _marks(tool["inputSchema"]):
            value: Any = params["arguments"]
            for name in path:
                value = value.get(name) if isinstance(value, Mapping) else None
            if value is not None:
                sent[f"mcp-param-{one[_MARK]}"] = _header(value)
        return sent

    def _ask(self, method: str, params: dict[str, Any], headers: Mapping[str, str], repeat: bool) -> dict[str, Any]:
        self._meet()
        for _ in range(5):
            if self._version == MODERN:
                result = self._modern(method, params, headers, repeat)
            else:
                result = self._older(method, params, repeat)
            if result.get("resultType", "complete") == "complete":
                return result
            if result.get("inputRequests") or "requestState" not in result:
                break
            params = {**params, "requestState": result["requestState"]}  # só pediu para chamar de novo, devolvendo isto como veio
        raise Failed("This server asked for something Racky cannot answer by itself.")

    def _meet(self) -> None:
        """De que época é o servidor? Todo servidor novo responde a `server/discover`. Um antigo recusa, e aí vale o aperto de mão dele."""
        if self._version:
            return
        speaks = None
        try:
            speaks = self._modern("server/discover", {}, {}, True).get("supportedVersions")
        except Failed as error:
            if isinstance(error.data, dict):  # quem recusa pela versão diz as que fala
                speaks = error.data.get("supported")
        except http.HTTPError as error:
            if error.status in _UNRELATED:
                raise
        versions = _each(speaks, str)
        if MODERN in versions:
            self._version = MODERN
        elif versions and not set(versions) & set(OLDER):
            raise Failed(_NEWER)
        else:
            self._shake()

    def _modern(self, method: str, params: dict[str, Any], headers: Mapping[str, str], repeat: bool) -> dict[str, Any]:
        """Cada pedido se explica sozinho: a versão, quem pede e o quê vão no corpo e de novo nos cabeçalhos."""
        meta = {f"{_META}protocolVersion": MODERN, f"{_META}clientInfo": _ME, f"{_META}clientCapabilities": {}}
        name = {"mcp-name": _header(params["name"])} if "name" in params else {}
        sent = {"mcp-protocol-version": MODERN, "mcp-method": method, **name, **headers}
        id = next(self._ids)
        try:
            return _result(self._post(id, method, {**params, "_meta": meta}, sent, repeat), id)
        except http.HTTPError as error:
            said = oauth.read(error.body)
            if error.status in (400, 404) and isinstance(said, dict) and isinstance(said.get("error"), dict):
                raise _failed(said["error"]) from None
            raise

    def _older(self, method: str, params: dict[str, Any], repeat: bool) -> dict[str, Any]:
        id = next(self._ids)
        try:
            return _result(self._post(id, method, params, self._shaken(), repeat), id)
        except http.HTTPError as error:
            if error.status != 404 or not self._session:
                raise
        self._shake()  # a sessão acabou do lado de lá, sem fazer o pedido: começa outra
        return _result(self._post(id, method, params, self._shaken(), repeat), id)

    def _shake(self) -> None:
        """O aperto de mão das versões antigas, que pode abrir uma sessão."""
        self._version = self._session = ""
        id = next(self._ids)
        try:
            answer = self._post(id, "initialize", {"protocolVersion": OLDER[0], "capabilities": {}, "clientInfo": _ME}, {}, True)
        except http.HTTPError as error:
            if error.status in _UNRELATED:
                raise
            raise Failed(_STRANGE) from None
        version = _result(answer, id).get("protocolVersion")
        if version not in OLDER:
            raise Failed(_NEWER)
        self._version, self._session = version, answer.headers.get("mcp-session-id", "")
        self._post(None, "notifications/initialized", {}, self._shaken(), True)

    def _shaken(self) -> dict[str, str]:
        return {"mcp-protocol-version": self._version, **({"mcp-session-id": self._session} if self._session else {})}

    def _post(self, id: int | None, method: str, params: Mapping[str, Any], headers: Mapping[str, str], repeat: bool) -> http.Response:
        message = {"jsonrpc": "2.0", **({} if id is None else {"id": id}), "method": method, "params": params}
        try:
            return self._send(message, headers, repeat)
        except http.HTTPError as error:
            asks = _challenge(error)
            if error.status == 403 and asks.get("error") == "insufficient_scope":
                scopes = asks.get("scope", "").split()
                needs = f": {oauth.line(', '.join(scopes))}" if scopes else ""
                raise SignInAgain(f"This sign-in needs more access{needs}. Sign in again.", "insufficient_scope", scopes) from None
            if error.status != 401 or not self._renew:
                raise
        self._renewed = dict(self._renew())
        return self._send(message, headers, repeat)

    def _send(self, message: Mapping[str, Any], headers: Mapping[str, str], repeat: bool, hops: int = 3) -> http.Response:
        try:
            return self._web.post(self.url, json=message, repeat=repeat, timeout=self._timeout, headers={
                "accept": "application/json, text/event-stream", **headers, **self._renewed})
        except http.HTTPError as error:
            there = _moved(self.url, error)
            if not there or not hops:
                raise
        self.url = there
        return self._send(message, headers, repeat, hops - 1)


def data(result: Mapping[str, Any]) -> Any:
    """O que a ferramenta entregou: o conteúdo estruturado, senão o texto lido como JSON, senão o próprio texto."""
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    text = _text(result)
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return text


# Entrar ---------------------------------------------------------------------------------------------------------------------------
@dataclasses.dataclass(frozen=True, slots=True)
class Found:
    """O que a descoberta achou sobre o login de um servidor."""

    server: oauth.Server
    scopes: tuple[str, ...]   # os que o servidor pediu agora
    usual: tuple[str, ...]    # os que ele diz que usa, para quando não pediu nenhum
    offline: bool             # o provedor quer ouvir `offline_access` para dar token de renovação
    methods: tuple[str, ...]  # como um app pode se identificar, na ordem em que preferimos
    register: str             # onde registrar o Racky na hora; vazio se não dá
    documents: bool           # aceita, no lugar do registro, o endereço público que descreve o app


def sign_in(
    url: str, back: oauth.Loopback, open: Callable[[str], Any], now: Callable[[], float],
    *, title: str = "", scopes: Sequence[str] = (), app: Mapping[str, str] | None = None, document: str = "",
    old: Mapping[str, Any] | None = None, seconds: float = oauth.WAIT, client: http.Client | None = None,
) -> dict[str, Any]:
    """Entra com um clique e devolve a conexão, com o endereço em `fields`.

    `scopes`: só o que o conector usa; ou, quando faltou acesso, os que a conexão já tinha e os de `SignInAgain.scopes`. `document`: o
    endereço público que descreve o Racky (Client ID Metadata Document); a Airtable avisa que às vezes o recusa, e para ela é melhor deixar
    vazio. `app`: o `client_id` e o `client_secret` de quem já tem um app lá. `old`: a conexão de antes, ao entrar de novo: os usos que a
    pessoa já tinha permitido continuam.

    `SignInFailed` com o código `open`: o servidor não pede login, e `auth.typed("key", "mcp", {"url", "host"}, now)` já é a conexão. Com o
    código `register`: não aceita app novo, e é a pessoa que tem de trazer um `app`.
    """
    found = discover(url, title=title, client=client)
    known = _app(found, app or {}, document, back.redirect, client)
    wants = list(dict.fromkeys([*scopes, *found.scopes])) or list(found.usual)
    if wants and found.offline:
        wants.append("offline_access")
    server = dataclasses.replace(found.server, client_auth=known.pop("client_auth"), says={} if app else _FORGOT)
    options = {**known, "scopes": wants, "server": dataclasses.asdict(server),
               "fields": {"url": url, "host": urllib.parse.urlsplit(url).netloc.lower()}, "for": (old or {}).get("for")}
    return oauth.sign_in("mcp", options, back, open, now, seconds=seconds, client=client)


def _app(found: Found, app: Mapping[str, str], document: str, redirect: str, client: http.Client | None) -> dict[str, str]:
    """Com que app entrar, na ordem da especificação. O registro é novo a cada login: a porta da volta muda, e ele só vale neste
    provedor."""
    if app.get("client_id"):
        basic = app.get("client_secret") and "client_secret_basic" in found.methods
        return {**app, "client_auth": "basic" if basic else "body"}
    if document and found.documents:
        return {"client_id": document, "client_auth": "body"}
    if found.register:
        return oauth.register(found.register, redirect, method=found.methods[0], client=client)
    raise SignInFailed(f"{found.server.title} only lets in apps it already knows. Create one there and use its client ID.", "register")


def discover(url: str, *, title: str = "", client: http.Client | None = None) -> Found:
    """Quem cuida do login deste servidor e o que ele aceita. Não registra nada nem precisa de conta."""
    if not oauth.safe(url, by=url):
        raise SignInFailed("The address of an MCP server starts with https.")
    title = title or urllib.parse.urlsplit(url).hostname or ""
    try:
        return _discover(url, title, client or oauth.WEB)
    except http.Unreachable as error:
        raise SignInFailed(f"{title} did not answer ({error.reason}).") from None


def _discover(url: str, title: str, web: http.Client) -> Found:
    home = urllib.parse.urlsplit(url)
    origin = f"{home.scheme}://{home.netloc}"
    asks, otherwise = _knock(url, title, web)
    known = f"{origin}/.well-known/oauth-protected-resource"
    about = _document([asks.get("resource_metadata"), known + home.path.rstrip("/"), known], web, url)
    if about is None and otherwise:
        raise otherwise
    about = about or {}  # até meados de 2025 não havia este documento nem `resource`: o próprio servidor cuidava do login
    resource = about.get("resource") or ""
    if resource and not _covers(resource, url):
        raise SignInFailed(f"{title} describes the sign-in of another server.")
    issuer = next(iter(_each(about.get("authorization_servers"), str)), origin)
    said = _document(_descriptions(issuer), web, url, issuer=issuer) if oauth.safe(issuer, by=url) else None
    if said is None:
        raise SignInFailed(f"{title} does not say how to sign in.")
    if "S256" not in _each(said.get("code_challenge_methods_supported"), str):
        raise SignInFailed(f"The sign-in of {title} does not protect the answer with PKCE, so Racky does not use it.")
    authorize, token, register = (said.get(f"{name}_endpoint") for name in ("authorization", "token", "registration"))
    if not oauth.safe(authorize, by=url) or not oauth.safe(token, by=url):
        raise SignInFailed(f"The sign-in of {title} uses an address that is not safe.")
    accepts = _each(said.get("token_endpoint_auth_methods_supported"), str) or ["client_secret_basic"]  # o padrão da RFC 8414
    methods = tuple(one for one in ("none", "client_secret_basic", "client_secret_post") if one in accepts)
    return Found(
        oauth.Server(title, authorize, token, issuer=issuer, resource=resource,
                     sends_issuer=said.get("authorization_response_iss_parameter_supported") is True),
        scopes=tuple(asks.get("scope", "").split()), usual=tuple(_each(about.get("scopes_supported"), str)),
        offline="offline_access" in _each(said.get("scopes_supported"), str), methods=methods,
        register=register if methods and oauth.safe(register, by=url) else "",
        documents=said.get("client_id_metadata_document_supported") is True)


def _knock(url: str, title: str, web: http.Client) -> tuple[dict[str, str], SignInFailed | None]:
    """Bate sem credencial: o que ele disse sobre como entrar e, se não foi um login que faltou, o que dizer à pessoa quando nem o documento
    público fala de um."""
    try:
        with Client(url, web, timeout=15) as server:
            server.tools()
    except http.HTTPError as error:
        if error.status == 401:
            return _challenge(error), None
        return {}, SignInFailed(f"{title} answered with status {error.status}.")
    except Failed as error:
        return {}, SignInFailed(f"{title}: {oauth.line(str(error))}.")
    return {}, SignInFailed(f"{title} does not ask for a sign-in.", "open")


def _document(places: Iterable[Any], web: http.Client, url: str, *, issuer: str = "") -> dict[str, Any] | None:
    """O primeiro documento público que existe. O do provedor de login só vale se diz ser de `issuer`: senão é de outro."""
    for address in dict.fromkeys(place for place in places if oauth.safe(place, by=url)):
        with contextlib.suppress(http.HTTPError):
            found = oauth.read(web.get(address, headers={"accept": "application/json"}, redirects=0).body)
            if isinstance(found, dict) and (not issuer or found.get("issuer") == issuer):
                return found
    return None


def _descriptions(issuer: str) -> list[str]:
    """Onde o provedor de login se descreve, na ordem da especificação (RFC 8414 e OpenID Connect)."""
    parts = urllib.parse.urlsplit(issuer)
    origin, path = f"{parts.scheme}://{parts.netloc}", parts.path.rstrip("/")
    return [f"{origin}/.well-known/oauth-authorization-server{path}", f"{origin}/.well-known/openid-configuration{path}",
            f"{origin}{path}/.well-known/openid-configuration"]


def _covers(resource: Any, url: str) -> bool:
    """O documento fala deste servidor? Vários apps dizem só o site, sem o caminho; de outro site não vale nunca."""
    if not oauth.safe(resource, by=url):
        return False
    ours, theirs = urllib.parse.urlsplit(url), urllib.parse.urlsplit(resource)
    same = (ours.scheme, ours.netloc.lower()) == (theirs.scheme, theirs.netloc.lower())
    return same and f"{ours.path.rstrip('/')}/".startswith(f"{theirs.path.rstrip('/')}/")


# Mensagens ------------------------------------------------------------------------------------------------------------------------
def _challenge(error: http.HTTPError) -> dict[str, str]:
    """O que o servidor escreveu em `WWW-Authenticate`: onde está o documento do login, os escopos e o motivo."""
    found = _CHALLENGE.findall(error.headers.get("www-authenticate", ""))
    return {name.lower(): re.sub(r"\\(.)", r"\1", quoted) or plain for name, quoted, plain in found}


def _moved(url: str, error: http.HTTPError) -> str:
    """Para onde um 307 ou 308 manda, ou vazio. Vários servidores moram em `/mcp/` e mandam para lá quem bate em `/mcp`. Só vale no mesmo site,
    e o https continua: atrás de um proxy, muitos respondem com o próprio endereço em http."""
    if error.status not in (307, 308):
        return ""
    with contextlib.suppress(ValueError):  # um endereço quebrado não leva a lugar nenhum
        ours, there = urllib.parse.urlsplit(url), urllib.parse.urlsplit(urllib.parse.urljoin(url, error.headers.get("location", "")))
        address = there._replace(scheme=ours.scheme, fragment="").geturl()
        if there.netloc.lower() == ours.netloc.lower() and oauth.safe(address, by=url):
            return address
    return ""


def _result(answer: http.Response, id: int) -> dict[str, Any]:
    """O resultado do pedido `id`: vem sozinho em JSON ou no fim de um fluxo de eventos, depois dos avisos de progresso."""
    kind = answer.headers.get("content-type", "").partition(";")[0].strip().lower()
    if kind not in ("application/json", "text/event-stream"):
        raise Failed(_STRANGE)
    for text in _events(answer.text) if kind == "text/event-stream" else [answer.text]:
        message = oauth.read(text)
        if isinstance(message, dict) and isinstance(message.get("error"), dict) and message.get("id") in (id, None):
            raise _failed(message["error"])
        if isinstance(message, dict) and isinstance(message.get("result"), dict) and message.get("id") == id:
            return message["result"]
    raise http.Unreachable("POST", answer.url, "the answer ended before the result")


def _events(text: str) -> Iterator[str]:
    """Os dados de cada evento. Uma linha que começa com dois-pontos só mantém a conexão viva."""
    for block in re.split(r"\n{2,}", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = [line[5:].removeprefix(" ") for line in block.split("\n") if line.startswith("data:")]
        if lines:
            yield "\n".join(lines)


def _failed(error: Mapping[str, Any]) -> Failed:
    code = error.get("code")
    text = str(error.get("message") or "The server refused the request.")
    return Failed(text, code if isinstance(code, int) else _INTERNAL, error.get("data"))


def _text(result: Mapping[str, Any]) -> str:
    return "\n".join(str(one.get("text") or "") for one in _each(result.get("content"), dict) if one.get("type") == "text")


def _each(value: Any, kind: type) -> list[Any]:
    """Os itens do tipo esperado: o que vem de fora pode não ser nem lista."""
    return [one for one in value if isinstance(one, kind)] if isinstance(value, list) else []


# Parâmetros em cabeçalho ----------------------------------------------------------------------------------------------------------
def _marks(schema: Mapping[str, Any], path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Mapping[str, Any]]]:
    """Os parâmetros marcados para ir também em cabeçalho, com o caminho até cada um."""
    properties = schema.get("properties")
    for name, one in properties.items() if isinstance(properties, dict) else ():
        if isinstance(one, dict):
            if _MARK in one:
                yield (*path, name), one
            yield from _marks(one, (*path, name))


def _wrong(tool: Mapping[str, Any]) -> str:
    """Por que esta ferramenta não pode ser usada, ou vazio. A especificação manda recusar a ferramenta inteira por uma marca errada: quem
    encaminha o pedido o mandaria para o lugar errado."""
    name, schema = tool.get("name"), tool.get("inputSchema")
    if not name or not isinstance(name, str):
        return "it has no name"
    if not isinstance(schema, dict):
        return "its input is not described"
    try:
        marks, text = [one for _, one in _marks(schema)], json.dumps(schema)
    except RecursionError:
        return "its input has too many levels"
    names = [one[_MARK].lower() if isinstance(one[_MARK], str) else "" for one in marks]
    if text.count(f'"{_MARK}":') != len(marks):
        return "a header is marked where its value cannot be read"
    if not all(map(_NAME.fullmatch, names)):
        return "a header has a name that is not valid"
    if len(set(names)) != len(names):
        return "two parameters use the same header"
    if not all(map(_simple, marks)):
        return "a header is marked on something that is not text, an integer or a boolean"
    return ""


def _simple(parameter: Mapping[str, Any]) -> bool:
    kinds = parameter.get("type")
    kinds = [kind for kind in kinds if kind != "null"] if isinstance(kinds, list) else [kinds]
    return bool(kinds) and all(kind in ("string", "integer", "boolean") for kind in kinds)


def _header(value: Any) -> str:
    """O valor num cabeçalho. O que não é ASCII simples vai em Base64, no formato da especificação."""
    text = str(value).lower() if isinstance(value, bool) else str(value)
    plain = text.isascii() and text.isprintable() and text == text.strip()
    if plain and not (text.startswith("=?base64?") and text.endswith("?=")):
        return text
    return f"=?base64?{base64.b64encode(text.encode()).decode()}?="
