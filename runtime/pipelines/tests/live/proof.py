"""A pessoa da prova: entra em cada app pelas páginas dele, diz sim, e depois lê a tabela com um cliente que não é o do pipeline.

O pipeline é o de `reference/`, como um agente o deixaria. Aqui não há nada que ele use: só o que uma pessoa faria no navegador, os documentos que o
Racky guarda no cofre com o que ela deu, e as perguntas que a prova faz no fim. O mundo é o de `world/`.
"""

from __future__ import annotations

import http.cookiejar
import shutil
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Mapping
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from unittest import mock

from racky import http as web
from racky import model
from racky.connect import auth, oauth, pg
from tests.live.world import World

REFERENCE = Path(__file__).parent / "reference"
PORTS = {"shop": "47100", "carrier": "47101"}  # as portas que `reference/` escreve; cada mundo tem as suas
# coluna do mundo → o nome dela na tabela deste pipeline. Atraso não é coluna: muda com o relógio, e quem o diz é o aviso
COLUMNS = {"customer_email": "email", "supplier_cost": "cost", "carrier_status": "delivery", "shipped_at": "posted_on", "delivered_at": "delivered_on",
           "is_late": None}


class Clock:
    """Anda junto com o relógio de verdade e pula quando a prova manda."""

    def __init__(self, at: float):
        self._ahead = at - time.monotonic()

    def __call__(self) -> float:
        return time.monotonic() + self._ahead

    def pass_time(self, seconds: float) -> None:
        self._ahead += seconds


def copy(world: World, to: Path) -> Path:
    """A pasta do pipeline com os endereços deste mundo."""
    folder = shutil.copytree(REFERENCE, to / "northwind-orders", ignore=shutil.ignore_patterns("__pycache__"))
    about = world.about()
    for part, port in PORTS.items():
        here = str(urllib.parse.urlsplit(about[part]["url"]).port)
        for file in (one for one in folder.rglob("*") if one.suffix in (".py", ".json")):
            file.write_text(file.read_text("utf-8").replace(f".localhost:{port}", f".localhost:{here}"), "utf-8")
    return folder


# A pessoa -------------------------------------------------------------------------------------------------------------------------
class Browser:
    """O navegador da pessoa: abre uma página, preenche o formulário que está nela e guarda os cookies."""

    def __init__(self) -> None:
        self._jar = http.cookiejar.CookieJar()
        self._open = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._jar)).open
        self.address, self.form = "", _Form()

    def go(self, address: str, data: bytes | None = None) -> None:
        with self._open(address, data, timeout=10) as page:
            self.address, self.form = page.geturl(), _Form()
            self.form.feed(page.read().decode("utf-8", "replace"))

    def fill(self, press: str = "", **typed: str) -> None:
        """Manda o formulário da página, com o que ela já trazia escondido. `press`: o que está escrito no botão."""
        given = {**self.form.fields, **typed, **self.form.buttons.get(press, {})}
        self.go(urllib.parse.urljoin(self.address, self.form.action), urllib.parse.urlencode(given).encode())

    def cookies(self) -> list[dict[str, Any]]:
        """No formato em que a janela do Racky os entrega (o `storage_state` do Playwright)."""
        return [{"name": one.name, "value": one.value, "domain": one.domain, "path": one.path, "expires": one.expires or -1,
                 "httpOnly": one.has_nonstandard_attr("HttpOnly"), "secure": one.secure, "sameSite": "Lax"} for one in self._jar]


class _Form(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.action, self.fields = "", dict[str, str]()
        self.buttons: dict[str, dict[str, str]] = {}  # o que está escrito no botão → o que ele manda
        self._button: dict[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        about = {name: value or "" for name, value in attrs}
        if tag == "form":
            self.action = about.get("action", "")
        elif tag == "input" and about.get("name"):
            self.fields[about["name"]] = about.get("value", "")
        elif tag == "button":
            self._button = {about["name"]: about.get("value", "")} if about.get("name") else {}

    def handle_data(self, data: str) -> None:
        if self._button is not None and data.strip():
            self.buttons[data.strip()], self._button = self._button, None


class Person:
    """Quem entra nos apps. Só sabe o que o mundo dá a uma pessoa."""

    def __init__(self, world: World):
        self._about = {name: what for name, what in world.about().items() if name != "admin"}

    def sign_in(self, pipeline: model.Pipeline, connection: str, now: float, old: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """O documento desta conexão, já com o sim da pessoa para cada parte do pipeline que a usa."""
        uses = [pipeline.connectors[node.connector or ""] for node in pipeline.nodes if node.connection == connection]
        doc = getattr(self, f"_{uses[0].app}")(uses[0], now, old)
        for connector in uses:
            doc = auth.allow(doc, pipeline.name, connector)
        return doc

    def _northwind(self, connector: model.Connector, now: float, old: Mapping[str, Any] | None) -> dict[str, Any]:
        """Pelo navegador: entra na loja, diz sim ao app dela, e a resposta volta para o Racky neste computador."""
        shop, browser = self._about["shop"], Browser()
        options = auth.filled(connector, {"client_id": shop["client_id"], "client_secret": shop["client_secret"]}, now, ("orders",), old=old)

        def visit(address: str) -> None:
            browser.go(address)
            browser.fill(email=shop["email"], password=shop["password"])
            browser.fill("Allow")
        with near(), oauth.Loopback() as back:
            return oauth.sign_in("northwind", options, back, lambda address: threading.Thread(target=visit, args=(address,)).start(), lambda: now)

    def _andorim(self, connector: model.Connector, now: float, old: Mapping[str, Any] | None) -> dict[str, Any]:
        """Na janela do Racky: a senha fica no site, e daqui só saem os cookies."""
        carrier, browser = self._about["carrier"], Browser()
        browser.go(connector.auth["session"]["start"])
        browser.fill(usuario=carrier["user"], senha=carrier["password"])
        return auth.filled(connector, {}, now, jar=browser.cookies(), old=old)

    def _imap(self, connector: model.Connector, now: float, old: Mapping[str, Any] | None) -> dict[str, Any]:
        mail = self._about["mail"]
        return auth.filled(connector, {"host": f"{mail['host']}:{mail['tls_port']}", "user": mail["user"], "password": mail["password"]}, now, old=old)

    def _postgres(self, connector: model.Connector, now: float, old: Mapping[str, Any] | None) -> dict[str, Any]:
        given = self._about["postgres"]
        return auth.filled(connector, {**{name: given[name] for name in ("host", "user", "password", "database")}, "port": str(given["port"])}, now, old=old)


def near() -> Any:
    """Os endereços `http://*.localhost` deste mundo valem no login, como o serviço faz em desenvolvimento (`RACKY_CONTROL_DEV=1`)."""
    real = oauth.safe
    return mock.patch.object(oauth, "safe", lambda address, by="": real(address, by) or urllib.parse.urlsplit(address).hostname.endswith(".localhost"))


# O que a prova pergunta -----------------------------------------------------------------------------------------------------------
def table(world: World) -> list[dict[str, Any]]:
    given = world.about()["postgres"]
    with pg.connect(web.dial, given["host"], given["port"], user=given["user"], password=given["password"], database=given["database"]) as db:
        found = db.query("select * from orders order by order_id")
    return [dict(zip([column.name for column in found.columns], row)) for row in found.rows]


def wrong(world: World) -> list[str]:
    """O que a tabela tem de diferente da resposta certa, e o que quebrou no próprio mundo."""
    return world.compare(table(world), COLUMNS) + world.failures


def late(world: World) -> set[str]:
    """Os pedidos de que a pessoa tem que ficar sabendo: a data passou, não chegaram, e ela não devolveu o dinheiro."""
    return {str(row["order_id"]) for row in world.expected() if row["is_late"] and row["delivered_at"] is None and row["status"] != "refunded"}
