"""A conexão com um app: o documento que mora no cofre, o que dele chega ao código e a renovação.

O documento é {"provider", "kind": "oauth" | "app" | "key" | "session" | "cloud", "account", "access_token", "refresh_token", "expires_at",
"scopes", "client_id", "client_secret", "webhook_secret", "fields": {...}, "signed_in_at", "for": [...]}, mais o que só alguns têm:
  "renewed_at"  quando o token foi trocado pela última vez
  "server"      o servidor de login de quem não está em `providers.json` (MCP, ou o `oauth` do conector), como a pessoa o aprovou
  "cookies"     de um site em que a pessoa entrou (`cookies.py`)
  "dial"        "10.0.0.5:5432", o banco ou a caixa de e-mail que a PESSOA digitou: o único endereço da rede dela que o sandbox do Mac abre

`filled` monta o documento nas quatro formas de `auth` do conector. Uma chave ou uma sessão já está pronta; `oauth` segue para `oauth.sign_in`
com ele em `options`, e `app` para `oauth.renew`. Depois do sim da pessoa, `allow`, e só então o cofre.

`for` diz onde esta credencial pode ser usada: `[{"pipeline", "app", "hosts"}]`, gravado por `allow` quando a PESSOA entra ou aprova um plano.
Quem escreve o conector é um agente: sem isso, bastava ele citar o nome de outra conexão para a chave ir a um endereço dele.

Muitos apps matam o token de renovação a cada uso. Dois trabalhos renovando juntos, ou um token novo que se perdeu, encerram o login da
pessoa. Por isso `fresh` renova um de cada vez, com uma trava, e só devolve o token novo depois que o cofre o guardou.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import math
import re
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from racky import http, ports
from racky.connect import cookies, oauth
from racky.connect.oauth import Loopback, SignInAgain, SignInFailed, begin, finish
from racky.model import Connector

__all__ = ["Loopback", "NotForThis", "SignInAgain", "SignInFailed", "access", "addresses", "allow", "begin", "client_file", "copies", "filled", "finish",
           "fresh", "remember", "scopes", "test", "typed"]

DAY = 86400
MARGIN = 300  # segundos antes do fim em que o token já se troca
SPARE = 30    # com menos que isto, o token pode acabar no meio do trabalho
HOLD = 300    # duração da trava: mais que o pior pedido de renovação, com as novas tentativas dele
OVER = "The site ended this sign-in. Sign in again."
_PORTS = {"database": "", "mail": "993"}  # os `kind` que podem falar com a rede da pessoa, e a porta de quem não digitou uma
_BEARER = {"headers": {"Authorization": "Bearer {access_token}"}}
_PROOF = frozenset({"webhook_secret", "signing_secret", "verify_token"})  # os campos que só a porta usa, para saber de onde veio um aviso
_HOLE = re.compile(r"\{(\w+)\}")
_HEADER = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")


class NotForThis(SignInAgain):
    """A credencial existe, mas a pessoa não a deu para este app deste pipeline, ou não para este endereço."""


# Entrar ---------------------------------------------------------------------------------------------------------------------------
def filled(
    connector: Connector, values: Mapping[str, str], now: float, tables: Sequence[str] = (),
    *, kind: str = "", jar: Sequence[Mapping[str, Any]] = (), old: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """O documento do que a pessoa deu para este conector, em qualquer das quatro formas de `auth`.

    `kind` escolhe entre os caminhos de um provedor (oauth, app, key); sem ele, o melhor da tabela. `jar`: os cookies da janela em que ela
    entrou. `old`: a conexão de antes, ao entrar de novo: os usos que ela já tinha permitido continuam.
    """
    auth = connector.auth
    kind = kind or next((way for way in ("oauth", "session") if way in auth), "") or (oauth.entry(auth["provider"])["kind"] if "provider" in auth else "key")
    connection = {**typed(kind, auth.get("provider", ""), values, now, scopes(connector, tables)), "provider": auth.get("provider") or connector.app}
    goes = addresses(connector, connection)
    if "oauth" in auth:
        connection["server"] = asdict(_server(connector, connection["fields"], goes))
    if kind == "session":
        connection["cookies"] = cookies.live(cookies.reaching(cookies.Jar(jar, goes).cookies, goes), now)
        if not connection["cookies"]:
            raise SignInFailed(f"{connector.title} did not keep you signed in. Sign in again.")
    if dial := _dial(connector, connection["fields"]):
        connection["dial"] = dial
    return {**connection, "for": list(old["for"])} if old and old.get("for") else connection


def _server(connector: Connector, fields: Mapping[str, str], goes: Sequence[str]) -> oauth.Server:
    """O servidor de login que o conector descreve. O segredo do app da pessoa vai para ele: só pode ser um dos endereços que ela vê."""
    way = connector.auth["oauth"]
    links = {name: oauth.fill(way[name], fields, connector.title) for name in ("authorize", "token")}
    if not all(cookies.within(link, goes) for link in links.values()):
        raise SignInFailed(f"The sign-in of {connector.title} goes to an address that is not in its list.")
    # Sem `rotates` ninguém olhou: entrar mais uma vez custa um minuto, e uma cópia errada derruba o login dos dois lados.
    return oauth.Server(connector.title, **links, client_auth="either", rotates=way.get("rotates", True))


def _dial(connector: Connector, fields: Mapping[str, str]) -> str:
    whole = next((host for host in connector.hosts if _HOLE.fullmatch(host)), None)
    if whole is None or connector.kind not in _PORTS:
        return ""
    host, _, port = http.fill_host(whole, fields).partition(":")
    port = port or fields.get("port") or _PORTS[connector.kind]
    # O número, e não o texto: "05432" abre a mesma porta, e o sandbox compara letra por letra.
    return f"{host}:{int(port)}" if port.isdecimal() and len(port) < 10 and 0 < int(port) < 65536 else ""


def scopes(connector: Connector, tables: Sequence[str] = ()) -> list[str]:
    """O que pedir no login para estas tabelas, sem o que as outras precisariam. `*` vai sempre."""
    asks = connector.auth.get("scopes") or (connector.auth.get("oauth") or {}).get("scopes") or ()
    groups = [asks.get(name, ()) for name in ("*", *tables)] if isinstance(asks, Mapping) else [asks]
    return list(dict.fromkeys(scope for group in groups for scope in group))


def copies(connection: Mapping[str, Any]) -> bool:
    """Dá para copiar para a nuvem? Falso = a pessoa entra outra vez, para aquele lugar: o token de renovação e os cookies de um site mudam com o
    uso, e o lado que mudar primeiro derruba o outro."""
    if connection["kind"] == "oauth":
        return not (connection.get("server") or oauth.entry(connection["provider"])).get("rotates", True)
    return connection["kind"] in ("key", "app")


def typed(kind: str, provider: str, values: Mapping[str, str], now: float, scopes: Sequence[str] = ()) -> dict[str, Any]:
    """O que a pessoa digitou, no formato do cofre; com um conector à mão, use `filled`. `key` já está pronta para `test`; `app` ainda pede o
    primeiro token (`oauth.renew`); e `oauth` é o que `oauth.sign_in` e `oauth.begin_device` recebem em `options`."""
    way = oauth.providers().get(provider, {}).get("key" if kind == "key" else "client") or {}
    given = {one["name"]: one["default"] for one in way.get("fields", ()) if "default" in one}
    given |= {name: value.strip() for name, value in values.items() if value.strip()}
    names = ("access_token", "webhook_secret") if kind == "key" else ("client_id", "client_secret", "webhook_secret")
    top = {name: given.pop(name, "") for name in names}  # numa chave, `client_secret` é só mais um campo, que o `send` do conector usa
    return {"provider": provider, "kind": kind, "account": "", "access_token": "", "client_id": "", "client_secret": "", **top,
            "refresh_token": "", "expires_at": now + way["days"] * DAY if "days" in way else None, "scopes": list(scopes), "fields": given,
            "signed_in_at": now}


def client_file(text: str) -> tuple[str, dict[str, str]]:
    """O arquivo que o Google deixa baixar uma vez só, de um app de computador ou de uma conta de serviço: (`kind`, `values`) para `typed`.

    Os endereços escritos no arquivo não valem, só os da tabela: um arquivo trocado mandaria o segredo para outro site.
    """
    file = oauth.read(text)
    try:
        if file.get("type") == "service_account":
            kind, found = "app", {"client_id": file["client_email"], "client_secret": file["private_key"], "key_id": file["private_key_id"],
                                  "project": file["project_id"]}
        elif "web" in file:
            raise SignInFailed("This file is of a Web application. Create a client of the type Desktop app and give its file.")
        else:
            app = file["installed"]
            kind, found = "oauth", {"client_id": app["client_id"], "client_secret": app.get("client_secret", "")}
    except (KeyError, TypeError, AttributeError):
        found = {}
    if not found or not all(isinstance(value, str) for value in found.values()):
        raise SignInFailed("This is not the file Google gives for a desktop app or a service account.")
    return kind, found


def test(connection: Mapping[str, Any], *, client: http.Client | None = None) -> str:
    """Prova o login com a chamada mais barata do provedor. Devolve o nome da conta: é por ele que a pessoa vê se entrou na certa.

    Só para provedor com `test` na tabela. Sem ele (banco, nuvem, servidor MCP, site, app que não está na tabela), quem prova é a função `test`
    do conector.
    """
    table = _table(connection)
    if connection["kind"] == "app" and "service_account" in table and connection["access_token"]:
        return connection["client_id"]  # já se provou: só quem tem a chave troca a assinatura por um token
    if "test" not in table:
        raise SignInFailed("Only the connector of this app can test the sign-in.")
    ask, title, allowed = table["test"], table["title"], _access({}, connection)
    try:
        said = oauth.read((client or oauth.WEB).request(
            ask.get("method", "GET"), oauth.fill(ask["url"], connection["fields"], title), json=ask.get("json"),
            headers={**ask.get("headers", {}), **allowed["headers"]}, repeat=True).body)
    except http.Unreachable as error:
        raise ports.Unavailable(f"{title} did not answer the test ({error.reason}).") from None
    except http.HTTPError as error:
        if error.status == 403:
            raise SignInFailed(f"{title} knows this sign-in but does not let it read. Check its permissions.", "permission") from None
        if error.status < 500 and error.status not in http.RETRY:
            raise SignInFailed(f"{title} did not accept this sign-in.", f"status {error.status}") from None
        raise ports.Unavailable(f"{title} answered the test with status {error.status}.", error.retry_after) from None
    if "needs" in ask and not _dig(said, ask["needs"]):
        code = oauth.line(_dig(said, "error"), 60, private=[connection["access_token"]])
        if code in oauth.LATER:
            raise ports.Unavailable(f"{title} could not answer the test.")
        raise SignInFailed(f"{title} did not accept this sign-in.", code)
    return oauth.shown(_dig(said, ask.get("account", "")))


# Para quem -----------------------------------------------------------------------------------------------------------------------
def addresses(connector: Connector, connection: Mapping[str, Any]) -> list[str]:
    """Para onde esta credencial vai com este conector, já com o nome da loja ou do servidor dela no lugar. É a lista que a pessoa lê antes de
    entrar. Lança `SignInAgain` se falta um campo na conexão: o que o pipeline escreve nunca completa um endereço."""
    try:
        return sorted({http.fill_host(host, connection.get("fields") or {}) for host in connector.hosts})
    except ValueError as error:
        raise SignInAgain(f"{error} Sign in again.") from None


def allow(connection: Mapping[str, Any], pipeline: str, connector: Connector) -> dict[str, Any]:
    """O documento com mais este uso. Só `control` chama, e só depois do sim da pessoa."""
    use = {"pipeline": pipeline, "app": connector.app, "hosts": addresses(connector, connection)}
    others = [one for one in connection.get("for") or () if (one["pipeline"], one["app"]) != (pipeline, connector.app)]
    return {**connection, "for": [*others, use]}


def _table(connection: Mapping[str, Any]) -> Mapping[str, Any]:
    """O que `providers.json` diz do provedor. Um app que o conector descreve pode ter o mesmo nome de um da tabela, e não é ele."""
    return {} if connection.get("server") else oauth.providers().get(connection.get("provider", ""), {})


def _title(connection: Mapping[str, Any]) -> str:
    return (connection.get("server") or _table(connection)).get("title", "")


def _checked(connector: Connector, connection: Mapping[str, Any], pipeline: str) -> None:
    goes = addresses(connector, connection)
    used = next((one for one in connection.get("for") or () if (one["pipeline"], one["app"]) == (pipeline, connector.app)), None)
    if used is None or not set(goes) <= set(used["hosts"]):
        title, account = _title(connection), connection.get("account")
        name = f"{title} ({account})" if title and account else title or account or "this account"
        raise NotForThis(f"{connector.title} wants to use {name}. It sends data to {', '.join(goes) or 'no address'}.", "not for this")


# Usar -----------------------------------------------------------------------------------------------------------------------------
def access(connector: Connector, connection: Mapping[str, Any], pipeline: str | None) -> dict[str, Any]:
    """O que o código do conector recebe: o que vai em cada pedido (`headers`, `params`, `cookies`) e os campos da conexão (`values`, o
    `ctx.values`). De um site em que a pessoa entrou só vão os cookies que os `hosts` deste conector podem receber.

    `pipeline` é o nome de quem vai usar: sem um `for` para ele e este app, `NotForThis`. None só para provar o login na hora em que a pessoa entra.
    `hide` são os valores que não podem aparecer em log, erro nem linha: `worker` os troca por pontos.

    `auth.send` do conector diz como a credencial viaja, com qualquer um destes. Sem ele vale o do provedor, e sem nenhum, `Bearer`:
      "headers": {"X-Api-Key": "{key}"}      "params": {"token": "{key}"}      "basic": ["{username}", "{secret}"]
      "values": {"access_token": "{access_token}"}     entrega ao código, para o que não é HTTP (IMAP)
    Cada `{nome}` é um campo da conexão, `access_token` ou `client_id`. O segredo que já vai no pedido não chega ao código, e os da
    renovação e do webhook não saem daqui de jeito nenhum.
    """
    if pipeline is not None:
        _checked(connector, connection, pipeline)
    found = _access(connector.auth, connection)
    jar = cookies.reaching(connection.get("cookies") or (), addresses(connector, connection)) if connection["kind"] == "session" else []
    if connection["kind"] == "session" and not jar:
        raise SignInAgain(OVER)
    way = _table(connection).get("key") or {}
    names = [one["name"] for one in (*connector.auth.get("fields", ()), *connector.settings, *way.get("fields", ())) if one.get("secret")]
    hidden = {connection.get(name) for name in ("access_token", "client_secret", "webhook_secret")} | {connection["fields"].get(name) for name in names}
    hidden = {value for value in (*hidden, *(one["value"] for one in jar if _secret(one))) if value}
    # Sem o "Bearer" ou o "Basic" da frente: um app que repete a chave num erro não repete a palavra.
    hidden |= {value.split()[-1] for value in found["headers"].values() if value.startswith("Basic ") or any(one in value for one in hidden)}
    for value in tuple(hidden):  # como ela volta dentro de um endereço, ou de um JSON que escapa a barra
        hidden |= {urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value), value.replace("/", "\\/")}
    return {**found, "cookies": jar, "hide": sorted(hidden)}


def _secret(cookie: Mapping[str, Any]) -> bool:
    """O valor parece uma credencial. O que se esconde some também das linhas, e um "accepted" do aviso de cookies apagaria a situação de um pedido."""
    value = cookie["value"]
    return bool(cookie.get("httpOnly") or len(value) >= 16 and "://" not in value and re.search(r"\d", value) and re.search(r"[A-Za-z]", value))


def remember(name: str, secrets: ports.Secrets, before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]]) -> None:
    """Guarda o que um site mudou nos cookies durante um trabalho: `before` é o que `access` deu, `after` o que `Jar.cookies` tem no fim."""
    held = secrets.get(name)
    if held and held["kind"] == "session":  # senão a pessoa saiu, ou trocou o jeito de entrar, enquanto isto rodava
        new = cookies.merge(held["cookies"], before, after)
        if new != held["cookies"]:
            secrets.put(name, {**held, "cookies": new})


def _access(auth: Mapping[str, Any], connection: Mapping[str, Any]) -> dict[str, Any]:
    table = _table(connection)
    way = table.get("key", {}) if connection["kind"] == "key" else {}
    send = next((one["send"] for one in (auth, way, table) if "send" in one), _BEARER if connection.get("access_token") else {})
    known = {**{name: connection.get(name) for name in ("access_token", "client_id")}, **connection["fields"]}
    used: set[str] = set()

    def fill(text: str) -> str:
        def put(hole: re.Match[str]) -> str:
            used.add(hole[1])
            if not known.get(hole[1]):
                raise SignInAgain(f'"{hole[1]}" is missing from this sign-in. Sign in again.')
            return str(known[hole[1]])
        return _HOLE.sub(put, text)

    headers = {fill(name): fill(value) for name, value in send.get("headers", {}).items()}
    params = {name: fill(value) for name, value in send.get("params", {}).items()}
    if "basic" in send:
        headers["Authorization"] = "Basic " + base64.b64encode(":".join(map(fill, send["basic"])).encode()).decode()
    if not all(_HEADER.fullmatch(name) and value.isascii() and value.isprintable() for name, value in headers.items()):
        raise SignInAgain("This sign-in has a character that cannot be sent. Copy it again, without spaces or line breaks.")
    secret = {one["name"] for one in (*auth.get("fields", ()), *way.get("fields", ())) if one.get("secret")}
    values = {name: value for name, value in connection["fields"].items() if name not in _PROOF | (used & secret)}
    values |= {name: fill(value) for name, value in send.get("values", {}).items()}
    return {"headers": headers, "params": params, "values": values, "expires_at": connection.get("expires_at")}


def fresh(
    name: str, secrets: ports.Secrets, state: ports.State, now: float,
    *, refused: str = "", client: http.Client | None = None, sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """A conexão com um token que ainda vale por alguns minutos. `refused` é o token que o app acabou de recusar, mesmo dentro do prazo.

    Lança `SignInAgain` quando só a pessoa resolve e `ports.Unavailable` quando vale tentar daqui a pouco.
    """
    vault = _Vault(name, secrets, sleep)
    for wait in (0, 0.5, 1, 2, 4, 8):
        sleep(wait)
        now += wait
        held = vault.read()
        if held["kind"] == "session":  # um site não troca nada: ou os cookies ainda valem, ou só a pessoa resolve
            kept = cookies.live(held["cookies"], now)
            if not kept:
                raise SignInAgain(OVER)
            return {**held, "cookies": kept}
        if _lasts(held, now, refused):
            return held
        works = _left(held, now, refused) > SPARE
        try:
            with _turn(name, secrets, state, now) as note:
                found = _renew(vault, note, now, refused, client) if note else None
        except ports.Unavailable:
            if not works:
                raise
            return held  # o provedor ou o cofre não responde agora, e este token ainda dá conta
        if found or works:
            return found or held
    raise ports.Unavailable("Another job is renewing this sign-in.", SPARE)


@dataclass(frozen=True, slots=True)
class _Vault:
    """O documento desta conexão no cofre."""

    name: str
    secrets: ports.Secrets
    sleep: Callable[[float], None]

    def read(self) -> dict[str, Any]:
        held = self.secrets.get(self.name)
        if held is None:
            raise SignInAgain("This account is not connected yet. Sign in.")
        return held

    def keep(self, held: Mapping[str, Any], new: dict[str, Any]) -> dict[str, Any]:
        """Guarda ANTES de qualquer uso. Insiste porque o token antigo pode já ter morrido: perder o novo é perder o login."""
        wait = 1.0
        while True:
            try:
                latest = self.read()
                if _replaced(held, latest, new["renewed_at"]):
                    return latest  # a pessoa entrou de novo enquanto isto rodava, ou o que falhou foi só a resposta da gravação
                self.secrets.put(self.name, new)
                return new
            except ports.Unavailable:
                if wait > 8:
                    raise
            self.sleep(wait)
            wait *= 2


_here: dict[str, threading.Lock] = {}
_unsaved: dict[str, dict[str, Any]] = {}  # marca do token já gasto → o documento novo que o cofre ainda não aceitou


@contextlib.contextmanager
def _turn(name: str, secrets: ports.Secrets, state: ports.State, now: float) -> Iterator[dict[str, Any] | None]:
    """A vez de renovar, ou None se é de outro trabalho.

    A trava do State vale entre máquinas, mas é de um pipeline só, e uma na memória poupa a ida ao banco. No Mac vários pipelines usam a mesma
    conexão, cada um com o seu State, e o comando `racky` roda em outro processo: lá quem dá a vez é o próprio cofre.
    """
    if turn := getattr(secrets, "turn", None):
        with turn(name) as mine:
            yield {"used": ""} if mine else None  # `used` é para um cofre que se atrasa, e o deste Mac não se atrasa
        return
    here = _here.setdefault(name, threading.Lock())
    if not here.acquire(blocking=False):
        yield None
        return
    try:
        with _lock(state, f"sign-in/{name}", now) as note:
            yield note
    finally:
        here.release()


@contextlib.contextmanager
def _lock(state: ports.State, key: str, now: float) -> Iterator[dict[str, Any] | None]:
    """`used` é a marca do último token gasto e passa de uma vez para a próxima."""
    lock = state.get("lock", key)
    note = {"until": now + HOLD, "used": lock.data["used"] if lock else ""}
    if lock and now < lock.data["until"] < now + 2 * HOLD:  # além disso não é de ninguém vivo: o relógio voltou depois de ela ser posta
        yield None
        return
    try:
        version = state.put("lock", key, note, expect=lock.version if lock else ports.ABSENT, ttl=DAY)
    except ports.Conflict:
        yield None
        return
    try:
        yield note
    finally:
        with contextlib.suppress(ports.PlaceError):  # se não der, a trava vence sozinha
            state.put("lock", key, {**note, "until": 0}, expect=version, ttl=DAY)


def _renew(vault: _Vault, note: dict[str, Any], now: float, refused: str, client: http.Client | None) -> dict[str, Any] | None:
    """Troca o token e guarda. None quando o cofre ainda mostra o documento de antes da última troca: aquele token já morreu, e usá-lo de
    novo faz alguns provedores encerrarem o login."""
    held = vault.read()  # de novo, agora com a trava: outro trabalho pode ter acabado de renovar
    if _lasts(held, now, refused):
        return held
    if note["used"] and note["used"] == _mark(held):
        return None
    spent = _mark(held)
    waited = _unsaved.get(spent)
    try:
        new = waited or oauth.renew(held, now, client=client)
    except SignInAgain:
        latest = vault.read()
        if _replaced(held, latest, now):  # a pessoa entrou de novo, ou a trava venceu e outro trabalho renovou
            return latest
        raise
    if spent:  # se o cofre ficar fora do ar mais do que `keep` espera, o token novo só existe aqui
        _unsaved[spent] = new
    kept = vault.keep(held, new)
    _unsaved.pop(spent, None)
    if _mark(kept) != spent:
        note["used"] = spent
    return _renew(vault, note, now, refused, client) if waited and not _lasts(kept, now, refused) else kept


def _left(held: Mapping[str, Any], now: float, refused: str) -> float:
    """Por quantos segundos o token de agora serve. Uma chave colada sem prazo serve até o app a recusar."""
    token = held.get("access_token")
    if (token and token == refused) or (not token and held["kind"] in ("oauth", "app")):
        return 0.0
    return held["expires_at"] - now if held.get("expires_at") else math.inf


def _lasts(held: Mapping[str, Any], now: float, refused: str) -> bool:
    """Um token que vive pouco se troca na metade da vida: com a margem inteira, seria a cada uso."""
    life = (held.get("expires_at") or math.inf) - (held.get("renewed_at") or held["signed_in_at"])
    return _left(held, now, refused) > min(MARGIN, life / 2)


def _replaced(held: Mapping[str, Any], latest: Mapping[str, Any], now: float) -> bool:
    """O cofre já tem um documento mais novo que `held`. Um mais velho é só o cofre atrasado, a não ser que seja um login de agora: o relógio
    pode ter voltado desde o anterior."""
    def age(one: Mapping[str, Any]) -> tuple[float, float]:
        return one["signed_in_at"], one.get("renewed_at") or 0.0
    return age(latest) > age(held) or (latest["signed_in_at"] != held["signed_in_at"] and latest["signed_in_at"] >= now)


def _mark(held: Mapping[str, Any]) -> str:
    """O token de renovação sem o token: serve para reconhecer, não para usar."""
    token = held.get("refresh_token")
    return hashlib.sha256(token.encode()).hexdigest()[:16] if token else ""


def _dig(value: Any, paths: str) -> Any:
    """`"mail | userPrincipalName"`: o primeiro caminho que tiver valor."""
    for path in filter(None, map(str.strip, paths.split("|"))):
        found = value
        for name in path.split("."):
            found = found.get(name) if isinstance(found, dict) else None
        if found:
            return found
    return None
