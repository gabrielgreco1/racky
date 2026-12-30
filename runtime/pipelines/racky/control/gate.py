"""A porta do serviço local: quem é, de onde veio e o que pode. Tudo é recusado até prova em contrário (`06-servico.md`).

Três chaves. `app`: o Racky, em nome da pessoa. `web`: a página que o Racky abriu, também a pessoa. `agent`: qualquer programa dela, que lê, testa e
propõe, mas nunca aprova. Sem cookie: um site aberto no navegador não tem como mandar a chave junto.
"""

from __future__ import annotations

import hmac
import re
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

CODE_SECONDS = 60
SESSION_SECONDS = 12 * 3600
MAX_SESSIONS = 20
PUBLIC = ("GET /api/health", "POST /api/session")  # e a página, `/assets/` e os logos de marca: nada ali é da pessoa
_PAGE = re.compile(r"/(?:|(?!api$|assets$)[a-z][a-z0-9-]{1,38}[a-z0-9]|(?!api/|assets/)[a-z][a-z0-9-]{1,38}[a-z0-9]/where|sessions/[A-Za-z0-9][A-Za-z0-9._:-]{0,119})")
_BRAND = re.compile(r"/api/logos/[a-z0-9][a-z0-9_-]*\.svg")  # o logo salvo num pipeline (`@nome/app`) diz quais apps o cliente usa: pede chave


def is_page(path: str) -> bool:
    """Um endereço da página: `/`, `/<pipeline>`, `/<pipeline>/where`, `/connections`, `/sessions/<id>`... Todos devolvem o mesmo arquivo."""
    return _PAGE.fullmatch(path) is not None


class Refused(Exception):
    """O pedido não passa. `text` vai para a tela; o motivo exato vai só para o registro."""

    def __init__(self, status: int, text: str, why: str = ""):
        super().__init__(text)
        self.status, self.text, self.why = status, text, why or text


@dataclass(frozen=True)
class Who:
    level: str            # app, web, agent ou nobody
    session: str = ""     # apelido da sessão da página, para dizer quem aprovou sem guardar a chave

    @property
    def person(self) -> bool:
        return self.level in ("app", "web")

    def must_be_person(self) -> None:
        if not self.person:
            raise Refused(403, "Only you can do this, in Racky.", "an agent tried something only the person can do")

    def must_be_app(self) -> None:
        if self.level != "app":
            raise Refused(403, "Open the page from Racky.", f"{self.level} tried something only the app does")


NOBODY = Who("nobody")


@dataclass
class _Session:
    key: str
    name: str
    ends: float
    opened: float


@dataclass
class Gate:
    port: int
    app_key: str
    agent_token: str
    now: Callable[[], float] = time.time
    _codes: dict[str, float] = field(default_factory=dict)
    _sessions: list[_Session] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        if min(len(self.app_key), len(self.agent_token)) < 32 or self.app_key == self.agent_token:
            raise ValueError("The two keys must be long and different.")

    def admit(self, method: str, path: str, headers: Mapping[str, str]) -> Who:
        """`headers` com nomes em minúsculas. Devolve quem é ou lança `Refused`."""
        self._from_here(method, headers)
        public = f"{method} {path}" in PUBLIC or (method == "GET" and (path.startswith("/assets/") or is_page(path) or _BRAND.fullmatch(path) is not None))
        who = self._who(headers.get("authorization", ""))
        if who is NOBODY and not public:
            raise Refused(401, "Open this page from Racky.", "no valid key")
        return who

    def _from_here(self, method: str, headers: Mapping[str, str]) -> None:
        homes = [f"{name}:{self.port}" for name in ("localhost", "127.0.0.1", "[::1]")]
        if headers.get("host", "").lower() not in homes:      # site que aponta o próprio nome para 127.0.0.1
            raise Refused(421, "This address is not Racky.", f"host {headers.get('host', '')[:80]!r}")
        origin = headers.get("origin")
        if origin is not None and origin.lower() not in [f"http://{home}" for home in homes]:
            raise Refused(403, "This page can only be used from Racky.", f"origin {origin[:80]!r}")
        if headers.get("sec-fetch-site", "none") not in ("same-origin", "none"):
            raise Refused(403, "This page can only be used from Racky.", f"sec-fetch-site {headers['sec-fetch-site'][:20]!r}")
        if method not in ("GET", "POST"):
            raise Refused(405, "Not something this address does.")
        if method == "POST" and headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise Refused(415, "Send JSON.")                   # formulário de outro site não consegue mandar este tipo

    def _who(self, header: str) -> Who:
        kind, _, key = header.partition(" ")
        if kind.lower() != "bearer" or not key:
            return NOBODY
        given = key.strip().encode()
        if hmac.compare_digest(given, self.app_key.encode()):
            return Who("app")
        if hmac.compare_digest(given, self.agent_token.encode()):
            return Who("agent")
        with self._lock:
            self._sweep()
            for session in self._sessions:
                if hmac.compare_digest(given, session.key.encode()):
                    return Who("web", session.name)
        return NOBODY

    # Abrir a página ---------------------------------------------------------------------------------------------------------------
    def code(self) -> str:
        """Um código que serve uma vez, por 60 s. O app o põe depois do `#`, que o navegador nunca manda para servidor nenhum."""
        with self._lock:
            self._sweep()
            code = secrets.token_urlsafe(32)
            self._codes[code] = self.now() + CODE_SECONDS
            return code

    def open(self, code: str) -> str:
        with self._lock:
            self._sweep()
            found = next((known for known in self._codes if hmac.compare_digest(known.encode(), str(code).encode("utf-8", "replace"))), None)
            if found is None:
                raise Refused(401, "This link was already used or is too old. Open the page from Racky again.", "bad code")
            del self._codes[found]
            now, key = self.now(), secrets.token_urlsafe(32)
            self._sessions.append(_Session(key, "web-" + secrets.token_hex(3), now + SESSION_SECONDS, now))
            del self._sessions[:-MAX_SESSIONS]
            return key

    def sessions(self) -> list[dict[str, float | str]]:
        with self._lock:
            self._sweep()
            return [{"id": s.name, "opened": s.opened, "ends": s.ends} for s in self._sessions]

    def close(self, name: str) -> None:
        with self._lock:
            self._sessions[:] = [s for s in self._sessions if s.name != name]

    def alive(self, who: Who) -> bool:
        """Uma ligação aberta (o fluxo ao vivo) cai quando a sessão dela acaba."""
        with self._lock:
            self._sweep()
            return who.level != "web" or any(s.name == who.session for s in self._sessions)

    def _sweep(self) -> None:
        now = self.now()
        self._codes = {code: ends for code, ends in self._codes.items() if ends > now}
        self._sessions[:] = [s for s in self._sessions if s.ends > now]
