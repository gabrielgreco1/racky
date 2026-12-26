"""Quem entra na loja e o que cada app pode ler: OAuth 2.0 com PKCE, a página de permissão e os apps cadastrados.

O token de renovação troca a cada uso, e usar um velho derruba a família inteira: é como os serviços sérios fazem, e é o que mais quebra
pipeline que renova em dois lugares ao mesmo tempo.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field

from tests.live.world.site import Answer, Ask, Raw, Site, go, page, route

NAME = "Northwind Bikes"
SCOPES = {"read_orders": "See orders, with the items and the customer of each one", "read_customers": "See the list of customers",
          "manage_webhooks": "Create and remove webhooks"}
# O texto inteiro é conferido, sem confiar em quem o divide: em `http://evil.example\@127.0.0.1/` o Python lê 127.0.0.1, e o navegador, o
# outro. Ficam de fora usuário e senha, espaço, quebra de linha, letra com acento, `\` e `#`.
_REST = r"(?::(\d{1,5}))?(?:[/?][!\"$-\[\]-~]*)?"
_HERE = re.compile(r"http://(127\.0\.0\.1|localhost|\[::1\]|[\w.-]+\.localhost)" + _REST, re.ASCII)
_AWAY = re.compile(r"https://([\w.-]+)" + _REST, re.ASCII)


@dataclass(slots=True)
class App:
    id: str
    secret: str
    name: str
    returns: tuple[str, ...]


@dataclass(slots=True)
class Grant:
    """Um "Allow", com todos os tokens que nasceram dele. `refresh` é o único de renovação que ainda serve."""

    app: App
    scopes: tuple[str, ...]
    refresh: str = ""
    dead: bool = False


@dataclass(slots=True)
class Code:
    grant: Grant
    address: str
    challenge: str
    until: float
    used: bool = False


@dataclass(slots=True)
class Session:
    form: str = field(default_factory=lambda: secrets.token_urlsafe(18))  # vai escondido nos formulários: outro site não envia por ela
    signed_in: bool = False


class SignIn(Site):
    access_seconds, code_seconds = 600, 60

    def __init__(self, port: int = 0):
        super().__init__(port)
        self.email, self.password = "marina@northwindbikes.example", secrets.token_urlsafe(9)
        self.apps: dict[str, App] = {}
        self.app = self.create_app("Racky", ("http://127.0.0.1", "http://localhost", "http://[::1]"))
        self._sessions: dict[str, Session] = {}
        self._codes: dict[str, Code] = {}
        self._access: dict[str, tuple[Grant, float]] = {}
        self._refresh: dict[str, Grant] = {}

    def create_app(self, name: str, returns: tuple[str, ...]) -> App:
        app = App(f"nwc_{secrets.token_hex(10)}", f"nws_{secrets.token_urlsafe(24)}", name, returns)
        self.apps[app.id] = app
        return app

    def expire_tokens(self, everything: bool = False) -> None:
        """Vence todos os tokens de acesso agora. `everything`: também os de renovação, e a pessoa tem que entrar de novo."""
        with self.lock:
            self._access = {token: (grant, 0.0) for token, (grant, _) in self._access.items()}
            for grant in self._refresh.values():
                grant.dead = grant.dead or everything

    def holder(self, token: str) -> tuple[Grant | None, float]:
        """De quem é um token de acesso, e até quando vale."""
        with self.lock:
            return self._access.get(token, (None, 0.0))

    # Permissão ---------------------------------------------------------------------------------------------------------------------
    @route("GET", "/.well-known/oauth-authorization-server")
    def discovery(self, ask: Ask) -> Answer:
        return Answer(200, {
            "issuer": self.url, "authorization_endpoint": f"{self.url}/oauth/authorize", "token_endpoint": f"{self.url}/oauth/token",
            "revocation_endpoint": f"{self.url}/oauth/revoke", "service_documentation": f"{self.url}/docs/authentication",
            "scopes_supported": list(SCOPES), "response_types_supported": ["code"], "code_challenge_methods_supported": ["S256"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_basic", "client_secret_post"]})

    @route("GET", "/oauth/authorize")
    def ask_person(self, ask: Ask) -> Answer:
        app, scopes, _ = self._wanted(ask)
        session, cookie = self._session(ask)
        if not session.signed_in:
            return go("/login?" + urllib.parse.urlencode({"next": f"/oauth/authorize?{urllib.parse.urlencode(ask.query)}"}), **cookie)
        items = Raw("".join(page("shop/consent-item.html", text=SCOPES[scope]) for scope in scopes))
        body = page("shop/consent.html", brand=NAME, app=app.name, letter=app.name[0].upper(), email=self.email, form=session.form,
                    items=items)
        return Answer(200, body, cache_control="no-store")

    @route("POST", "/oauth/authorize")
    def person_said(self, ask: Ask) -> Answer:
        app, scopes, back = self._wanted(ask)
        said = ask.form()
        if not self._ours(ask, said):
            return message(403, "This page has expired", "Go back to the app and connect again.")
        if said.get("choice") != "allow":
            return back(error="access_denied", error_description="The person did not allow it.")
        code, grant = f"nwk_{secrets.token_urlsafe(24)}", Grant(app, scopes)
        self._codes[code] = Code(grant, ask.query["redirect_uri"], ask.query["code_challenge"], time.time() + self.code_seconds)
        return back(code=code)

    def _wanted(self, ask: Ask) -> tuple[App, tuple[str, ...], Callable[..., Answer]]:
        """Confere o pedido de um app. App ou endereço de volta errados param aqui: mandar a pessoa de volta a entregaria a um estranho."""
        asked = ask.query
        app, address = self.apps.get(asked.get("client_id", "")), asked.get("redirect_uri", "")
        if app is None:
            raise message(400, "This app cannot connect", "This app is not registered. Nothing was shared.")
        if not _returns(app, address):
            raise message(400, "This app cannot connect", "The return address is not one of the addresses of this app. Nothing was shared.")

        def back(**values: str) -> Answer:
            values |= {"state": asked["state"]} if "state" in asked else {}
            return go(address + ("&" if "?" in address else "?") + urllib.parse.urlencode(values))
        scopes = tuple(dict.fromkeys(asked.get("scope", "").split()))
        if asked.get("response_type") != "code":
            raise back(error="unsupported_response_type", error_description="response_type must be code.")
        if asked.get("code_challenge_method") != "S256" or not re.fullmatch(r"[\w-]{43}", asked.get("code_challenge", ""), re.ASCII):
            raise back(error="invalid_request", error_description="PKCE is required: send code_challenge with code_challenge_method=S256.")
        if not scopes or not set(scopes) <= set(SCOPES):
            raise back(error="invalid_scope", error_description=f"scope must be one or more of: {' '.join(SCOPES)}.")
        return app, scopes, back

    # Tokens ------------------------------------------------------------------------------------------------------------------------
    @route("POST", "/oauth/token")
    def token(self, ask: Ask) -> Answer:
        asked = ask.form()
        name, secret = ask.basic() or (asked.get("client_id", ""), asked.get("client_secret", ""))
        app = self.apps.get(name)
        if app is None or (secret and not same(secret, app.secret)):
            raise _refused("invalid_client", "The client ID or the client secret is wrong.", 401, www_authenticate=f'Basic realm="{NAME}"')
        with self.lock:
            if asked.get("grant_type") == "authorization_code":
                grant = self._redeem(app, asked)
            elif asked.get("grant_type") == "refresh_token":
                grant = self._renew(app, asked.get("refresh_token", ""))
            else:
                raise _refused("unsupported_grant_type", "grant_type must be authorization_code or refresh_token.")
            access, grant.refresh = f"nwa_{secrets.token_urlsafe(24)}", f"nwr_{secrets.token_urlsafe(32)}"
            self._access[access] = grant, time.time() + self.access_seconds
            self._refresh[grant.refresh] = grant
            return Answer(200, {"access_token": access, "token_type": "Bearer", "expires_in": self.access_seconds,
                                "refresh_token": grant.refresh, "scope": " ".join(grant.scopes)}, cache_control="no-store")

    def _redeem(self, app: App, asked: dict[str, str]) -> Grant:
        code = self._codes.get(asked.get("code", ""))
        if code and code.used:
            code.grant.dead = True  # o mesmo código duas vezes: alguém o copiou no caminho
        if code is None or code.used or code.until < time.time() or code.grant.app is not app or code.address != asked.get("redirect_uri"):
            raise _refused("invalid_grant", "This code is not valid. It lasts one minute and works once, with the same redirect_uri.")
        verifier = asked.get("code_verifier", "")
        if not re.fullmatch(r"[\w.~-]{43,128}", verifier, re.ASCII):  # um curto dá para adivinhar, e aí o PKCE não protege nada
            raise _refused("invalid_request", "code_verifier must have 43 to 128 letters, digits, hyphens, dots, underscores or tildes.")
        proof = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        if not same(proof, code.challenge):
            raise _refused("invalid_grant", "code_verifier does not match the code_challenge of this sign-in.")
        code.used = True
        return code.grant

    def _renew(self, app: App, token: str) -> Grant:
        grant = self._refresh.get(token)
        if grant is None or grant.dead or grant.app is not app:
            raise _refused("invalid_grant", "This refresh token is not valid. Ask the person to sign in again.")
        if token != grant.refresh:
            grant.dead = True
            raise _refused("invalid_grant", "This refresh token was used before, so this sign-in ended. Ask the person to sign in again.")
        return grant

    @route("POST", "/oauth/revoke")
    def revoke(self, ask: Ask) -> Answer:
        token = ask.form().get("token", "")
        grant = self._refresh.get(token) or self.holder(token)[0]
        if grant:
            grant.dead = True
        return Answer(200, {})

    # Páginas de quem cuida da loja ---------------------------------------------------------------------------------------------------
    def _session(self, ask: Ask) -> tuple[Session, dict[str, str]]:
        """A sessão do navegador, e o cookie quando ela acabou de nascer."""
        name = ask.cookies.get("nwb_session", "")
        if name in self._sessions:
            return self._sessions[name], {}
        name = secrets.token_urlsafe(24)
        self._sessions[name] = Session()
        return self._sessions[name], {"set_cookie": f"nwb_session={name}; Path=/; HttpOnly; SameSite=Lax"}

    def _ours(self, ask: Ask, said: dict[str, str]) -> bool:
        """O formulário saiu de uma página nossa, aberta por quem já entrou."""
        session = self._session(ask)[0]
        return session.signed_in and same(said.get("form", ""), session.form)

    @route("GET", "/login")
    def login(self, ask: Ask, wrong: str = "") -> Answer:
        session, cookie = self._session(ask)
        body = page("shop/login.html", brand=NAME, form=session.form, wrong=wrong, email=ask.form().get("email", ""))
        return Answer(401 if wrong else 200, body, **cookie)

    @route("POST", "/login")
    def sign_in(self, ask: Ask) -> Answer:
        session, said, after = self._session(ask)[0], ask.form(), ask.query.get("next", "")
        if not same(said.get("form", ""), session.form):
            return self.login(ask, "This page has expired. Try again.")
        if said.get("email", "").strip().lower() != self.email or not same(said.get("password", ""), self.password):
            return self.login(ask, "Wrong e-mail or password.")
        session.signed_in = True
        return go(after if re.match(r"/(?![/\\])", after) else "/admin/apps")  # `//x` e `/\x` são outro site para o navegador

    @route("GET", "/admin/apps")
    def show_apps(self, ask: Ask, note: Raw = Raw(""), wrong: str = "") -> Answer:
        session, cookie = self._session(ask)
        if not session.signed_in:
            return go("/login?next=/admin/apps", **cookie)
        rows = [page("shop/app-row.html", name=one.name, id=one.id, returns=", ".join(one.returns)) for one in self.apps.values()]
        body = page("shop/apps.html", brand=NAME, email=self.email, form=session.form, rows=Raw("".join(rows)), note=note, wrong=wrong)
        return Answer(400 if wrong else 200, body, cache_control="no-store")

    @route("POST", "/admin/apps")
    def new_app(self, ask: Ask) -> Answer:
        said = ask.form()
        if not self._ours(ask, said):
            return go("/login?next=/admin/apps")
        name, returns = said.get("name", "").strip()[:60], tuple(said.get("returns", "").split())
        if not name or not returns or not all(map(reachable, returns)):
            return self.show_apps(ask, wrong="Write a name and the return addresses. They start with https:// or http://127.0.0.1.")
        app = self.create_app(name, returns)
        return self.show_apps(ask, page("shop/app-new.html", name=app.name, id=app.id, secret=app.secret))


def message(status: int, title: str, text: str) -> Answer:
    return Answer(status, page("shop/message.html", brand=NAME, title=title, text=text))


def same(one: str, other: str) -> bool:
    return hmac.compare_digest(one.encode(), other.encode())


def reachable(address: str) -> bool:
    """`https` para qualquer lugar; `http` só para o computador da própria pessoa."""
    return bool(_host(_HERE, address) or _host(_AWAY, address))


def _host(kind: re.Pattern[str], address: str) -> str:
    """O computador do endereço, ou vazio quando ele não é deste tipo."""
    found = kind.fullmatch(address)
    return found[1] if found and 0 < int(found[2] or 80) < 65536 else ""


def _returns(app: App, address: str) -> bool:
    """O endereço cadastrado, letra por letra. Num computador vale qualquer porta e caminho: a porta é sorteada na hora (RFC 8252)."""
    host = _host(_HERE, address)
    return host in [_host(_HERE, one) for one in app.returns] if host else address in app.returns


def _refused(code: str, text: str, status: int = 400, **headers: str) -> Answer:
    """Erro no formato do OAuth (RFC 6749, 5.2), diferente do da API."""
    return Answer(status, {"error": code, "error_description": text}, cache_control="no-store", **headers)
