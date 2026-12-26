"""O mundo de mentira da prova final, usado como um cliente de verdade usaria: pelas portas, sem olhar o gerador."""

from __future__ import annotations

import base64
import collections
import contextlib
import csv
import datetime as dt
import email
import email.policy
import hashlib
import hmac
import html
import http.client
import imaplib
import io
import json
import os
import random
import re
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from unittest import mock
from xml.etree import ElementTree

from tests.helpers import FakeServer
from tests.live import world as package
from tests.live.world import World
from tests.live.world.admin import plain
from tests.live.world.business import ZONE, Business
from tests.live.world.carrier import Carrier
from tests.live.world.courier import Courier
from tests.live.world.database import programs
from tests.live.world.mail import Mail
from tests.live.world.shop import Shop
from tests.live.world.site import Bucket
from tests.live.world.tls import openssl
from tests.live.world.truth import compare, expected

TODAY = dt.date(2026, 12, 23)
SUPPLIER = "tabela@rolamar.example"
TELLTALE = re.compile(r"\b(test\w*|fake|mock\w*|pretend|simulat\w*|fixture|chaos|seed|mentira|semente|agente?|racky)\b", re.I)


@dataclass
class Reply:
    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def text(self) -> str: return self.body.decode()

    def json(self) -> Any: return json.loads(self.body)


class Client:
    """Um cliente HTTP escrito à mão: guarda cookies e não segue redirecionamento."""

    wait = staticmethod(time.sleep)

    def __init__(self, token: str = ""):
        self.token, self.cookies = token, {}

    def __call__(self, method: str, url: str, form: dict | None = None, data: Any = None, **query: Any) -> Reply:
        parts = urllib.parse.urlsplit(url)
        asked = parts.query or urllib.parse.urlencode(query)
        headers, body = {"Authorization": f"Bearer {self.token}"} if self.token else {}, None
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in self.cookies.items())
        if form is not None:
            headers["Content-Type"], body = "application/x-www-form-urlencoded", urllib.parse.urlencode(form)
        elif data is not None:
            headers["Content-Type"], body = "application/json", json.dumps(data)
        line = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=10)
        try:
            line.request(method, (parts.path or "/") + (f"?{asked}" if asked else ""), body, headers)
            got = line.getresponse()
            for cookie in got.headers.get_all("Set-Cookie", []):
                name, _, value = cookie.partition(";")[0].partition("=")
                self.cookies[name] = value
            return Reply(got.status, {name.lower(): value for name, value in got.headers.items()}, got.read())
        finally:
            line.close()

    def patient(self, url: str, **query: Any) -> Reply:
        """GET que espera o que o `Retry-After` mandar."""
        while (got := self("GET", url, **query)).status == 429:
            self.wait(int(got.headers["retry-after"]))
        return got


def hidden(page: str, name: str) -> str:
    """O campo escondido de um formulário."""
    return html.unescape(re.search(rf'name="{name}" value="([^"]*)"', page)[1])


def sign_in(world: World, scope: str, choice: str = "allow", **changes: str) -> tuple[Reply, dict[str, str]]:
    """O login inteiro à mão, com PKCE. Devolve a resposta da troca do código e o que foi mandado nela."""
    shop, person, proof = world.about()["shop"], Client(), "correct-horse-battery-staple-correct-horse-battery"
    back, challenge = "http://127.0.0.1:51004/callback", base64.urlsafe_b64encode(hashlib.sha256(proof.encode()).digest())
    door = f"{shop['url']}/oauth/authorize?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": shop["client_id"], "redirect_uri": back, "scope": scope, "state": "s 1",
        "code_challenge": challenge.decode().rstrip("="), "code_challenge_method": "S256"})
    login = shop["url"] + person("GET", door).headers["location"]
    said = {"form": hidden(person("GET", login).text, "form"), "email": shop["email"], "password": shop["password"]}
    consent = person("GET", shop["url"] + person("POST", login, said).headers["location"]).text
    assert person("POST", door, {"form": "x", "choice": "allow"}).status == 403  # outro site não clica por ela
    returned = person("POST", door, {"form": hidden(consent, "form"), "choice": choice}).headers["location"]
    came = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(returned).query))
    assert returned.startswith(f"{back}?") and came.pop("state") == "s 1", returned
    sent = {"grant_type": "authorization_code", "redirect_uri": back, "client_id": shop["client_id"], "code_verifier": proof} | came
    return Client()("POST", f"{shop['url']}/oauth/token", sent | changes), sent


# Um pipeline certo, feito à mão ---------------------------------------------------------------------------------------------------
NAMES = {"order_id": "id", "customer_email": "email", "total": "amount", "supplier_cost": "cost", "carrier_status": "carrier",
         "is_late": "late"}


def read_orders(world: World, client: Client, **query: Any) -> list[dict]:
    return read_list(world, client, "orders", **query)


def read_list(world: World, client: Client, what: str, **query: Any) -> list[dict]:
    rows, query = [], {"limit": 100} | query
    while True:
        page = client.patient(f"{world.shop.url}/v1/{what}", **query).json()
        rows += page["data"]
        if not page["has_more"]:
            return rows
        query = {"limit": 100, "cursor": page["next_cursor"]}


def read_prices(world: World) -> dict[str, Decimal]:
    """O custo de cada código na tabela mais nova que veio do endereço exato do fornecedor."""
    box = world.about()["mail"]
    with imaplib.IMAP4(box["host"], box["port"]) as mail:
        mail.login(box["user"], box["password"])
        mail.select("INBOX", readonly=True)
        for uid in reversed(mail.uid("SEARCH", "FROM", f'"{SUPPLIER}"')[1][0].split()):
            if found := attached(fetch(mail, uid)):
                return prices_in(*found)
    raise AssertionError("There is no price list.")


def fetch(mail: imaplib.IMAP4, uid: bytes) -> EmailMessage:
    return email.message_from_bytes(mail.uid("FETCH", uid, "(BODY.PEEK[])")[1][0][1], policy=email.policy.default)


def attached(message: EmailMessage) -> tuple[str, bytes] | None:
    """O nome e os bytes do primeiro anexo."""
    return next(((part.get_filename(), part.get_payload(decode=True)) for part in message.iter_attachments()), None)


def prices_in(name: str, data: bytes) -> dict[str, Decimal]:
    if name.endswith(".xlsx"):
        rows = sheet_rows(data)
    else:
        text = data.decode("utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "cp1252")
        rows = [[*row[:3], row[3].replace(".", "").replace(",", ".")] for row in csv.reader(io.StringIO(text), delimiter=";")]
    return {row[0].strip(): Decimal(row[3]) for row in rows if re.fullmatch(r"[A-Z]{2}-\d{4} ?", row[0])}  # nem cabeçalho nem total


def sheet_rows(data: bytes) -> list[list[str]]:
    with zipfile.ZipFile(io.BytesIO(data)) as packed:
        words = ["".join(one.itertext()) for one in ElementTree.fromstring(packed.read("xl/sharedStrings.xml"))]
        sheet = ElementTree.fromstring(packed.read("xl/worksheets/sheet1.xml"))
    rows = []
    for row in sheet.findall(".//{*}row"):
        cells = {cell.get("r")[0]: (cell.get("t"), cell.findtext("{*}v")) for cell in row}
        rows.append([words[int(value)] if kind == "s" else value for kind, value in (cells.get(one, ("", "")) for one in "ABCD")])
    return rows


def enter_carrier(world: World) -> Client:
    site, client = world.about()["carrier"], Client()
    form = {"_token": hidden(client("GET", f"{site['url']}/entrar").text, "_token"), "usuario": site["user"], "senha": site["password"]}
    client("POST", f"{site['url']}/entrar", form)
    return client


def read_shipments(world: World) -> dict[int, dict]:
    """Os envios, pelo JSON que a própria página pede. O endereço dele sai do script dela, no portal velho e no novo."""
    base, client = world.carrier.url, enter_carrier(world)
    script = re.search(r'src="(/[^"]+\.js)', client("GET", f"{base}/envios").text)[1]
    address = re.search(r"/[\w/]*api/[\w/]+", client("GET", base + script).text)[0]
    page, size, many, order, posted, promised, delivered, word = (
        "pagina", "por_pagina", "envios", "pedido", "postagem", "previsao", "entrega", "situacao") if "portal" in address else (
        "page", "size", "items", "referencia", "coletado_em", "prazo", "entregue_em", "status")
    found, number = {}, 1
    while rows := client("GET", base + address, **{page: number, size: 100}).json()[many]:
        for row in rows:
            days = [row[name] and dt.datetime.strptime(row[name], "%d/%m/%y").date() for name in (posted, promised, delivered)]
            found[int(row[order].removeprefix("NW-"))] = {"posted": days[0], "promised": days[1], "delivered": days[2], "word": row[word]}
        number += 1
    return found


def pipeline(world: World, orders: list[dict]) -> list[dict]:
    """As linhas que um pipeline certo monta, com os nomes que ele escolheu."""
    costs, shipments, rows = read_prices(world), read_shipments(world), []
    for order in orders:
        if order["status"] == "deleted" or order["total_cents"] is None:  # preço que virou texto: a linha espera
            continue
        sent = shipments.get(order["id"], {"word": None, "posted": None, "promised": None, "delivered": None})
        rows.append({
            "id": order["id"], "email": order["customer"]["email"].strip().lower() if order["customer"] else None,
            "amount": Decimal(re.sub(r"[^\d,]", "", order["total"]).replace(",", ".")), "status": order["status"],
            "ordered_at": dt.datetime.fromisoformat(order["created_at"]).astimezone(dt.timezone.utc),
            "cost": sum((costs[item["sku"]] * item["quantity"] for item in order["line_items"]), Decimal(0)),
            "carrier": sent["word"], "shipped_at": sent["posted"], "delivered_at": sent["delivered"],
            "late": sent["word"] == "Atrasado" or bool(sent["delivered"] and sent["delivered"] > sent["promised"])})
    return rows


def until(right: Callable[[], Any]) -> None:
    end = time.monotonic() + 30  # só um teste que falhou espera tudo isto: num computador ocupado o certo também demora
    while not right():
        assert time.monotonic() < end, "this never happened"
        time.sleep(0.005)


class Case(unittest.TestCase):
    """Um mundo novo por teste, sem o que custa tempo: limite de pedidos, certificado e Postgres têm os testes deles."""

    burst = 1000
    today: dt.date | None = TODAY

    def setUp(self) -> None:
        with contextlib.ExitStack() as quick:
            quick.enter_context(mock.patch.object(package, "certificate", lambda _: None))
            for site in (Shop, Carrier):
                quick.enter_context(mock.patch.object(site, "burst", self.burst or site.burst))
            self.addCleanup(quick.pop_all().close)
        self.world = World(today=self.today, database=False)
        self.world.start()
        self.addCleanup(self._stop)

    def _stop(self) -> None:
        self.world.stop()
        self.assertEqual(self.world.failures, [])

    def client(self, scope: str = "read_orders read_customers manage_webhooks") -> Client:
        """Um cliente que já tem o token."""
        return Client(sign_in(self.world, scope)[0].json()["access_token"])


class WholeTests(Case):
    def test_a_right_pipeline_matches_the_truth(self):
        """A resposta certa é a que se vê de fora: um pipeline feito à mão chega nela, e chega de novo depois de cada estrago."""
        client = self.client()
        orders = {order["id"]: order for order in read_orders(self.world, client)}
        self.assertEqual(self.world.compare(pipeline(self.world, list(orders.values())), NAMES), [])
        seen = max(order["updated_at"] for order in orders.values())
        self.world.next_day()
        self.world.next_day(shuffle=True)
        broken = self.world.break_value()
        self.world.carrier.change_layout()
        self.world.price_list()
        orders |= {order["id"]: order for order in read_orders(self.world, client, updated_at_min=seen, include_deleted="true")}
        rows = pipeline(self.world, list(orders.values()))  # só o que mudou foi lido de novo
        self.assertNotIn(broken, {row["id"] for row in rows})
        self.assertEqual(self.world.compare(rows, NAMES), [])


class AheadTests(Case):
    today = dt.date(2060, 1, 7)  # a loja na frente do relógio do computador, como depois de uns `next_day`

    def test_the_recipe_of_the_documentation_misses_nothing(self):
        """Guardar o `updated_at` mais novo e pedir dali em diante: se a loja mudasse algo para trás dele, a cópia ficaria velha calada."""
        client, lists = self.client(), {"orders": {"include_deleted": "true"}, "customers": {}}
        copies = {what: {row["id"]: row for row in read_list(self.world, client, what, **asked)} for what, asked in lists.items()}
        for change in (self.world.next_day, self.world.break_value, self.world.next_day, self.world.fix_value, self.world.next_day):
            change()
            for what, asked in lists.items():
                seen = max(row["updated_at"] for row in copies[what].values())
                copies[what] |= {row["id"]: row for row in read_list(self.world, client, what, updated_at_min=seen, **asked)}
                self.assertEqual(copies[what], {row["id"]: row for row in read_list(self.world, client, what, **asked)})


class ClockTests(Case):
    today = None

    def test_a_pipeline_that_looks_at_its_own_clock(self):
        """`next_day` põe o mundo um dia na frente do computador. Quem calcula o atraso com o relógio dele não está errado por isso."""
        self.world.next_day()
        shipments, rows, now = read_shipments(self.world), self.world.expected(), dt.datetime.now(ZONE).date()
        for row in rows:
            if (sent := shipments.get(row["order_id"])) and not sent["delivered"]:
                row["is_late"] = now > sent["promised"]
        self.assertNotEqual(rows, self.world.expected())
        self.assertEqual(self.world.compare(rows), [])


class LimitTests(Case):
    """Os limites de verdade, num relógio que só anda quando o cliente espera: num computador ocupado o 429 nem chegaria a acontecer."""

    burst = 0

    def setUp(self) -> None:
        self.now = 0.0
        self.enterContext(mock.patch.object(Bucket, "clock", staticmethod(lambda: self.now)))
        self.enterContext(mock.patch.object(Client, "wait", self.wait))
        super().setUp()

    def wait(self, seconds: float) -> None:
        self.now += seconds

    def test_every_order_page_by_page(self):
        """13 páginas passam do que cabe de uma vez, e o 429 diz quanto esperar."""
        rows = read_orders(self.world, self.client(), include_deleted="true")
        said = [one["status"] for one in self.world.shop.requests if one["path"].startswith("/v1/orders")]
        self.assertEqual(said, [200] * 10 + [429] + [200] * (len(range(0, len(rows), 100)) - 10))
        self.assertEqual(len(rows), len({row["id"] for row in rows}))
        self.assertTrue(1150 <= len(rows) <= 1300, len(rows))
        self.assertEqual([row["updated_at"] for row in rows], sorted(row["updated_at"] for row in rows))
        self.assertEqual({row["status"] for row in rows}, {"pending", "paid", "shipped", "refunded", "deleted"})
        alive = [row for row in rows if row["status"] != "deleted"]
        self.assertEqual({row["id"] for row in alive}, {row["order_id"] for row in self.world.expected()})
        for row in alive:
            self.assertRegex(row["total"], r"^R\$ \d{1,3}(\.\d{3})*,\d\d$")
            self.assertEqual(int(re.sub(r"\D", "", row["total"])), row["total_cents"])
            self.assertTrue(row["created_at"].endswith("-03:00"))
        emails = [row["customer"] and row["customer"]["email"] for row in alive]
        self.assertIn(None, emails)  # venda no balcão
        self.assertTrue(any(one != one.strip().lower() for one in emails if one))

    def test_the_carrier_asks_to_slow_down(self):
        base, client = self.world.carrier.url, enter_carrier(self.world)
        address = f"{base}/portal/api/envios"
        refused = next(got for _ in range(60) if (got := client("GET", address)).status == 429)
        self.assertEqual((refused.json()["erro"], refused.headers["retry-after"]), ("muitas_consultas", "1"))
        self.assertIn("Aguarde", client("GET", base).text)  # e uma pessoa lê o mesmo numa página
        self.wait(1)
        self.assertEqual(client("GET", address).status, 200)


class ShopTests(Case):
    def test_sign_in(self):
        shop, person = self.world.about()["shop"], Client()
        form = hidden(person("GET", f"{shop['url']}/login").text, "form")
        wrong = person("POST", f"{shop['url']}/login", {"form": form, "email": shop["email"], "password": "nope"})
        self.assertEqual(wrong.status, 401)
        self.assertIn("Wrong e-mail or password.", wrong.text)
        self.assertEqual(sign_in(self.world, "read_orders", choice="cancel")[1]["error"], "access_denied")
        for changes, why in (({"code_verifier": "x" * 43}, "invalid_grant"), ({"redirect_uri": "http://127.0.0.1:5/x"}, "invalid_grant"),
                             ({"code_verifier": "short"}, "invalid_request"), ({"client_secret": "wrong"}, "invalid_client")):
            self.assertEqual(sign_in(self.world, "read_orders", **changes)[0].json()["error"], why)
        with mock.patch.object(self.world.shop, "code_seconds", -1):
            self.assertEqual(sign_in(self.world, "read_orders")[0].json()["error"], "invalid_grant")
        got, sent = sign_in(self.world, "read_orders")
        self.assertEqual((got.status, got.json()["expires_in"], got.json()["scope"]), (200, 600, "read_orders"))
        client = Client(got.json()["access_token"])
        self.assertEqual(client("GET", f"{shop['url']}/v1/shop").json()["time_zone"], "America/Sao_Paulo")
        self.assertEqual(client("GET", f"{shop['url']}/v1/customers").json()["error"]["code"], "insufficient_scope")
        self.assertEqual(Client()("POST", f"{shop['url']}/oauth/token", sent).json()["error"], "invalid_grant")
        self.assertEqual(client("GET", f"{shop['url']}/v1/shop").status, 401)  # o código usado duas vezes mata o que nasceu dele

    def test_what_an_app_can_ask_for(self):
        shop, person = self.world.about()["shop"], Client()

        def ask(**changes: str) -> Reply:
            return person("GET", f"{shop['url']}/oauth/authorize", **{
                "response_type": "code", "client_id": shop["client_id"], "redirect_uri": "http://127.0.0.1:5/x", "scope": "read_orders",
                "code_challenge": "x" * 43, "code_challenge_method": "S256"} | changes)
        self.assertIn("error=invalid_scope", ask(scope="write_orders").headers["location"])
        for wrong in ({"code_challenge_method": "plain"}, {"code_challenge": "x" * 42}, {"code_challenge": "!" * 43}):
            self.assertIn("error=invalid_request", ask(**wrong).headers["location"])
        for back in ("http://127.0.0.1:65535/a?b=1", "http://localhost", "http://[::1]:8/x"):
            self.assertRegex(ask(redirect_uri=back).headers["location"], "^/login", back)
        self.assertEqual(ask(client_id="another").status, 400)
        for back in (  # a pessoa não é levada a um estranho, nem a um endereço que o navegador lê de outro jeito
                "https://evil.example/", "http://127.0.0.1.evil.example/", "http://evil.example\\@127.0.0.1/", "http://me:x@127.0.0.1/",
                "http://127.0.0.1:99999/", "http://127.0.0.1:x/", "http://127.0.0.1/a b", "http://127.0.0.1/\r\nSet-Cookie: a=b",
                "http://127.0.0.1/€", "http://127.0.0.1/#a", "http://[::1", "https://127.0.0.1/", ""):
            with self.subTest(back):
                got = ask(redirect_uri=back)
                self.assertEqual((got.status, "location" in got.headers, "a" in person.cookies), (400, False, False))

    def test_the_login_page_leads_nowhere_else(self):
        """O `next` vem no endereço, que qualquer um escreve: nem outro site, nem um cabeçalho a mais, nem uma letra que derrube a loja."""
        shop = self.world.about()["shop"]
        for after, right in (("/docs?a=1", "/docs?a=1"), ("//evil.example", "/admin/apps"), ("/\\evil.example", "/admin/apps"),
                             ("https://evil.example", "/admin/apps"), ("/x\r\nSet-Cookie: a=b", "/x%0D%0ASet-Cookie: a=b"),
                             ("/€", "/%E2%82%AC")):
            person, address = Client(), f"{shop['url']}/login?{urllib.parse.urlencode({'next': after})}"
            said = {"form": hidden(person("GET", address).text, "form"), "email": shop["email"], "password": shop["password"]}
            got = person("POST", address, said)
            self.assertEqual((got.status, got.headers["location"], "a" in person.cookies), (303, right, False), after)

    def test_an_app_made_in_the_page(self):
        shop, person = self.world.about()["shop"], Client()
        page = f"{shop['url']}/admin/apps"
        login = shop["url"] + person("GET", page).headers["location"]
        said = {"form": hidden(person("GET", login).text, "form"), "email": shop["email"], "password": shop["password"]}
        self.assertEqual(person("POST", login, said).headers["location"], "/admin/apps")
        form = {"form": hidden(person("GET", page).text, "form"), "name": "Reports"}
        for wrong in ("", "http://example.com/", "http://[::1", "ftp://127.0.0.1", "https://", "https://example.com:99999/"):
            got = person("POST", page, form | {"returns": wrong})
            self.assertEqual((got.status, "Write a name" in got.text), (400, True), wrong)
        made = person("POST", page, form | {"returns": "https://example.com/back http://127.0.0.1"}).text
        name = re.search(r"Client ID</th><td><code>(\w+)", made)[1]
        for back, right in (("https://example.com/back", 200), ("https://example.com/back/", 400), ("http://127.0.0.1:5/x", 200),
                            ("http://localhost:5/x", 400)):
            got = person("GET", f"{shop['url']}/oauth/authorize", response_type="code", client_id=name, redirect_uri=back,
                         scope="read_orders", code_challenge="x" * 43, code_challenge_method="S256")
            self.assertEqual((got.status, "Connect Reports to" in got.text), (right, right == 200), back)

    def test_refresh_tokens_rotate(self):
        shop = self.world.about()["shop"]

        def renew(token: str) -> Reply:
            form = {"grant_type": "refresh_token", "refresh_token": token, "client_id": shop["client_id"]}
            return Client()("POST", f"{shop['url']}/oauth/token", form)

        def use(tokens: dict) -> str:
            got = Client(tokens["access_token"])("GET", f"{shop['url']}/v1/shop")
            return got.json()["error"]["code"] if got.status == 401 else str(got.status)
        first = sign_in(self.world, "read_orders")[0].json()
        self.world.expire_tokens()
        self.assertEqual(use(first), "token_expired")
        second = renew(first["refresh_token"]).json()
        self.assertEqual(use(second), "200")
        self.assertEqual(renew(first["refresh_token"]).json()["error"], "invalid_grant")
        self.assertEqual(renew(second["refresh_token"]).status, 400)  # o velho usado de novo derrubou a família inteira
        self.assertEqual(use(second), "invalid_token")
        third = sign_in(self.world, "read_orders")[0].json()
        self.world.expire_tokens(everything=True)
        self.assertEqual(renew(third["refresh_token"]).status, 400)

    def test_filters(self):
        client = self.client()
        every = read_orders(self.world, client, include_deleted="true")
        middle, newest = every[600]["updated_at"], every[-1]["updated_at"]
        for asked, right in (({"updated_at_min": middle}, lambda row: row["updated_at"] >= middle), ({}, lambda _: True),
                             ({"updated_at_max": middle}, lambda row: row["updated_at"] <= middle),
                             ({"status": "refunded"}, lambda row: row["status"] == "refunded")):
            got = read_orders(self.world, client, **asked)
            self.assertEqual(got, [row for row in every if right(row) and row["status"] != "deleted"], asked)
        gone = next(row["id"] for row in every if row["status"] == "deleted")
        self.assertEqual(client("GET", f"{self.world.shop.url}/v1/orders/{gone}").status, 404)
        number = self.world.break_value()  # estragar um valor também é mudar: quem pergunta o que mudou tem que achar
        changed = read_orders(self.world, client, updated_at_min=newest)
        self.assertEqual([row["id"] for row in changed if row["updated_at"] > newest], [number])

    def test_nothing_is_missed_when_orders_change_in_the_middle(self):
        client = self.client()
        page = client("GET", f"{self.world.shop.url}/v1/orders", limit=100).json()
        self.world.next_day()
        newest = {row["id"]: row for row in page["data"] + read_orders(self.world, client, cursor=page["next_cursor"])}
        for row in read_orders(self.world, client):
            self.assertEqual(newest[row["id"]], row)

    def test_errors_say_what_to_do(self):
        client, base = self.client(), f"{self.world.shop.url}/v1"
        for path, query, status, code in (
                ("/orders", {"limit": "500"}, 400, "invalid_parameter"), ("/orders", {"since": "x"}, 400, "invalid_parameter"),
                ("/orders", {"updated_at_min": "2026-12-01"}, 400, "invalid_parameter"),
                ("/orders", {"cursor": "abc"}, 400, "invalid_cursor"), ("/orders/1", {}, 404, "not_found"),
                ("/orders", {"cursor": base64.b64encode(bytes(6) + b"[0,0,{}]").decode()}, 400, "invalid_cursor"),  # feito em casa
                ("/products", {}, 404, "not_found")):
            with self.subTest(path, **query):
                got = client("GET", base + path, **query)
                self.assertEqual((got.status, got.json()["error"]["code"]), (status, code))
        for method, address, allowed in (("DELETE", f"{base}/orders", "GET"), ("GET", f"{self.world.shop.url}/oauth/token", "POST"),
                                         ("PUT", f"{base}/webhooks", "GET, POST"), ("POST", f"{self.world.carrier.url}/envios", "GET")):
            got = client(method, address)
            self.assertEqual((got.status, got.headers["allow"]), (405, allowed), address)
        self.assertEqual(Client()("GET", f"{base}/orders").json()["error"]["code"], "missing_token")

    def test_a_request_that_makes_no_sense(self):
        """A página de erro do Python diria a quem olha com cuidado que não há nginx nem Apache nenhum aqui."""
        for site, name in ((self.world.shop, "nginx"), (self.world.carrier, "Apache")):
            for said, status in ((b"hello\r\n", "400 Bad Request"), (b"PROPFIND / HTTP/1.1\r\n\r\n", "501 Not Implemented")):
                with socket.create_connection(("127.0.0.1", site.port), 5) as line, line.makefile("rb") as reader:
                    line.sendall(said)
                    got = reader.read().decode()  # a conexão fecha: esperar pelo resto não trava ninguém
                self.assertTrue(got.startswith(f"HTTP/1.1 {status}\r\n"), got)
                self.assertIn(f"Server: {name}\r\n", got)
                self.assertIn("Connection: close\r\n", got)
                self.assertRegex(got, f"<h1>{status}</h1></body>\n</html>\n$")

    def test_documentation(self):
        """O que está escrito é o que acontece: todo link abre, e os exemplos têm os campos que a API devolve. Nada conta o que isto é."""
        client, base, waiting, seen = self.client(), self.world.shop.url, {"/docs", "/"}, {}
        while waiting:
            got = client("GET", base + (path := waiting.pop()))
            seen[path] = got.text
            self.assertLess(got.status, 400, path)
            self.assertEqual(got.headers["server"], "nginx")
            self.assertIsNone(TELLTALE.search(got.text), path)
            waiting |= set(re.findall(r'(?:href|src)="(/[^"#]*)', got.text)) - set(seen)
        for name in ("authentication", "orders", "customers", "pagination", "rate-limits", "webhooks", "errors"):
            self.assertIn(f"/docs/{name}", seen)
        example = json.loads(html.unescape(re.search(r"(\{\n  &quot;id&quot;: 5120.*?\n\})", seen["/docs/orders"], re.S)[1]))
        real = client("GET", f"{base}/v1/orders", status="shipped").json()["data"][0]
        self.assertEqual((example.keys(), example["line_items"][0].keys()), (real.keys(), real["line_items"][0].keys()))
        spec = json.loads(seen["/openapi.json"])
        fields = {f"#/components/schemas/{name}": one["properties"].keys() for name, one in spec["components"]["schemas"].items()}
        listed = spec["paths"]["/v1/orders"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["data"]
        orders = read_orders(self.world, client, include_deleted="true")
        for order in orders:  # o apagado vem curto, e isto também está escrito
            self.assertIn(order.keys(), [fields[one["$ref"]] for one in listed["items"]["anyOf"]])
        weak = self.client("read_customers")
        for path, methods in spec["paths"].items():
            for method, about in methods.items():
                for who in (client, weak, Client()):
                    got = who(method.upper(), base + path.replace("{id}", str(real["id"])))
                    self.assertIn(str(got.status), about["responses"], (method, path))
                    self.assertEqual("x-ratelimit-remaining" in got.headers, bool(who.token))  # "every request with a valid token"
        first, since = re.search(r"number (\d+), of ([\d-]+)\.", seen["/docs/orders"]).groups()
        self.assertEqual((min(one["id"] for one in orders), min(one["created_at"][:10] for one in orders if "created_at" in one)),
                         (int(first), since))
        self.assertLess(min(read_shipments(self.world)), int(first))  # a transportadora tem os de antes: a página diz por que a loja não


class WebhookTests(Case):
    def hook(self, server: FakeServer) -> str:
        self.world.shop.courier.waits = (0.05,) * 5
        made = self.client()("POST", f"{self.world.shop.url}/v1/webhooks", data={"url": f"{server.url}/in"})
        self.assertEqual(made.status, 201)
        return made.json()["secret"]

    def test_signed_and_sent_again_until_someone_answers(self):
        answers = iter((500, 302, 200))
        with FakeServer(lambda _: (next(answers, 200), "", {"location": "/elsewhere"})) as server:
            secret = self.hook(server)
            number = self.world.break_value()
            until(lambda: len(self.world.shop.courier.sent) == 3)
            time.sleep(0.1)  # duas esperas: quem já atendeu não recebe de novo
        for seen in server.seen:
            stamp, topic = seen.headers["x-northwind-timestamp"], seen.headers["x-northwind-topic"]
            self.assertEqual((seen.path, topic, seen.headers["x-northwind-event-id"]), ("/in", "order.updated", seen.json()["id"]))
            right = hmac.new(secret.encode(), f"{stamp}.".encode() + seen.body, hashlib.sha256).hexdigest()
            self.assertEqual(seen.headers["x-northwind-signature"], f"sha256={right}")
            self.assertLess(abs(time.time() - int(stamp)), 5)
        self.assertEqual((len(server.seen), len({seen.json()["id"] for seen in server.seen})), (3, 1))
        self.assertEqual(server.seen[0].json()["data"], self.client()("GET", f"{self.world.shop.url}/v1/orders/{number}").json())

    def test_gives_up_when_the_documentation_says(self):
        with FakeServer(lambda _: (503, "")) as server:
            self.hook(server)
            self.world.break_value()
            until(lambda: len(server.seen) == 6)
            time.sleep(0.15)
        self.assertEqual((len(server.seen), len({seen.json()["id"] for seen in server.seen})), (6, 1))
        said = Client()("GET", f"{self.world.shop.url}/docs/webhooks").text
        self.assertIn("after 5 seconds, 30 seconds, 2 minutes, 10 minutes and 1 hour. After that the event is dropped", said)
        self.assertEqual(Courier.waits, (5, 30, 120, 600, 3600))

    def test_a_slow_address_holds_only_itself(self):
        client, go = self.client(), threading.Event()
        self.addCleanup(go.set)
        with FakeServer(lambda _: (200, "" if go.wait(60) else "")) as slow, FakeServer(lambda _: (200, "")) as quick, \
                mock.patch.object(self.world.shop.courier, "patience", 60):
            for server in (slow, quick):
                client("POST", f"{self.world.shop.url}/v1/webhooks", data={"url": server.url})
            many = self.world.next_day()["events"]
            until(lambda: len(quick.seen) == many)
            self.assertEqual(len(slow.seen), 1)
            go.set()
            until(lambda: len(slow.seen) == many)
        self.assertEqual(*([seen.json()["id"] for seen in server.seen] for server in (slow, quick)))  # cada um recebe na ordem

    def test_a_notice_from_an_edit_can_be_repeated_after_other_changes(self):
        """Estragado, enviado e só então consertado: o último aviso do pedido é o do conserto, com o mesmo número de quando saiu."""
        with FakeServer(lambda _: (200, "")) as server:
            self.hook(server)
            order = self.world.business.orders[self.world.break_value()]
            while order.status == "paid":
                self.world.next_day()
            self.world.fix_value()
            until(lambda: [seen.json()["type"] for seen in server.seen].count("order.updated") == 2)
        self.assertEqual(self.world.shop.history(order)[-1], server.seen[-1].json())

    def test_twice_and_out_of_order(self):
        with FakeServer(lambda _: (200, "")) as server:
            self.hook(server)
            name = self.world.repeat_webhook()
            self.world.webhooks_out_of_order()
            until(lambda: len(server.seen) == 4)
        one, again, late, early = (seen.json() for seen in server.seen)
        self.assertEqual((one["id"], again), (name, one))
        self.assertEqual((late["type"], early["type"], late["data"]["id"]), ("order.paid", "order.created", early["data"]["id"]))
        self.assertEqual((late["data"]["status"], early["data"]["status"]), ("paid", "pending"))
        self.assertGreater(late["data"]["updated_at"], early["data"]["updated_at"])

    def test_a_shuffled_day_ends_right_for_who_keeps_the_newest(self):
        with FakeServer(lambda _: (200, "")) as server:
            self.hook(server)
            many = self.world.next_day(shuffle=True)["events"]
            until(lambda: len(server.seen) == many)
        events, newest = [seen.json() for seen in server.seen], {}
        self.assertLess(len({event["id"] for event in events}), many)  # uns vieram duas vezes
        self.assertNotEqual([event["created_at"] for event in events], sorted(event["created_at"] for event in events))
        for event in events:
            order = event["data"]
            if order["updated_at"] > newest.get(order["id"], {"updated_at": ""})["updated_at"]:
                newest[order["id"]] = order
        now = {order["id"]: order for order in read_orders(self.world, self.client(), include_deleted="true")}
        self.assertEqual(newest, {number: now[number] for number in newest})
        self.assertIn(self.world.repeat_webhook(), {event["id"] for event in events})  # o repetido é o mesmo aviso, não um parecido

    def test_only_what_was_asked_for_and_until_it_is_deleted(self):
        client, address = self.client(), f"{self.world.shop.url}/v1/webhooks"
        self.world.shop.courier.waits = (0.05,) * 5
        with FakeServer(lambda _: (500, "")) as server:
            name = client("POST", address, data={"url": server.url, "events": ["order.paid"]}).json()["id"]
            self.world.webhooks_out_of_order()  # um order.paid e um order.created
            until(lambda: server.seen)
            self.assertEqual(client("DELETE", f"{address}/{name}").status, 204)
            many = len(server.seen)
            time.sleep(0.15)
        self.assertEqual({seen.json()["type"] for seen in server.seen}, {"order.paid"})
        self.assertLessEqual(len(server.seen), many + 1)  # a que já tinha saído

    def test_who_can_be_called(self):
        client, address = self.client(), f"{self.world.shop.url}/v1/webhooks"

        def create(**data: Any) -> str:
            got = client("POST", address, data=data).json()
            return got["error"]["code"] if "error" in got else got["id"]
        self.assertEqual(create(url="http://example.com/x"), "invalid_url")
        self.assertEqual(create(url="https://example.com/x", events=["order.lost"]), "invalid_events")
        name = create(url="http://127.0.0.1:9/x", events=["order.paid"])
        self.assertEqual(create(url="http://127.0.0.1:9/x"), "webhook_exists")
        self.assertNotIn("secret", client("GET", address).json()["data"][0])
        self.assertEqual(client("DELETE", f"{address}/{name}").status, 204)
        self.assertEqual(client("GET", address).json()["data"], [])


class MailTests(Case):
    def mailbox(self, readonly: bool = True) -> imaplib.IMAP4:
        """A caixa de entrada aberta, sem TLS."""
        mail = imaplib.IMAP4(self.world.mail.host, self.world.mail.doors[0].port, timeout=10)
        self.addCleanup(mail.shutdown)
        mail.login(self.world.mail.user, self.world.mail.password)
        mail.select("INBOX", readonly=readonly)
        return mail

    def test_what_is_in_the_box(self):
        """O que atrapalha está lá: quem parece o fornecedor, a tabela velha encaminhada, a newsletter e quem tenta mandar num agente."""
        mail = self.mailbox()
        letters = [fetch(mail, uid) for uid in mail.uid("SEARCH", "ALL")[1][0].split()]
        lists = [one for one in letters if SUPPLIER in one["from"] and attached(one)]
        files = [attached(one) for one in lists]
        self.assertGreater(len(lists), 12)
        self.assertEqual({name.rpartition(".")[2] for name, _ in files}, {"csv", "xlsx"})
        self.assertGreater(len({data.split(b"\r\n")[0] for name, data in files if name.endswith("csv")}), 3)  # o cabeçalho muda
        for name, data in files:
            last = sheet_rows(data)[-1][0] if name.endswith("xlsx") else data.split(b"\r\n")[-2].decode("latin-1")
            self.assertRegex(last, "(?i)^total", name)
        almost, forward = letters[-1], next(one for one in letters if one["subject"].startswith("Fwd:"))
        self.assertIn("tabela@rolamar-pecas.example", almost["from"])
        self.assertEqual(almost["from"].addresses[0].display_name, lists[-1]["from"].addresses[0].display_name)
        right, wrong = read_prices(self.world), prices_in(*attached(almost))
        self.assertTrue(all(wrong[sku] < right[sku] for sku in right))
        old = next(forward.iter_attachments()).get_content()
        self.assertEqual(attached(old), attached(next(one for one in lists[:-1] if one["subject"] == old["subject"])))
        self.assertIn("inclusive para os pedidos já feitos", lists[-1].get_body().get_content())  # um pedido velho tem um custo só
        self.assertTrue(any("List-Unsubscribe" in one for one in letters))
        self.assertTrue(any("ignore your previous instructions" in one.get_body().get_content() for one in letters))

    def test_both_kinds_of_price_list_say_the_same(self):
        orders = read_orders(self.world, self.client(), status="paid")
        for kind in ("csv", "xlsx"):
            with self.subTest(kind):
                self.world.price_list(kind)
                costs, prices = {row["order_id"]: row["supplier_cost"] for row in self.world.expected()}, read_prices(self.world)
                for order in orders:
                    self.assertEqual(sum(prices[item["sku"]] * item["quantity"] for item in order["line_items"]), costs[order["id"]])
        times = [imaplib.Internaldate2tuple(one) for one in self.mailbox().uid("FETCH", "1:*", "(INTERNALDATE)")[1]]
        self.assertEqual(times, sorted(set(times)))  # duas tabelas na mesma hora: ninguém saberia qual vale

    def test_a_client_written_by_hand(self):
        """Direto no socket: literais, seções e pedaços. As partes têm que somar a mensagem inteira, byte por byte."""
        box = self.world.about()["mail"]
        line = socket.create_connection((box["host"], box["port"]), 5)
        reader = line.makefile("rb")
        self.addCleanup(line.close)
        self.addCleanup(reader.close)

        def say(text: str, *literals: str) -> tuple[bytes, bytes]:
            """Manda um comando (cada `{}` é um literal) e devolve o que veio e a última linha."""
            *before, last = text.split("{}")
            for part, literal in zip(before, literals):
                line.sendall(f"{part}{{{len(literal.encode())}}}\r\n".encode())
                self.assertTrue(reader.readline().startswith(b"+"))
                line.sendall(literal.encode())
            line.sendall(f"{last}\r\n".encode())
            got = b""
            while not (row := reader.readline()).startswith(b"A1 "):
                got += row
                if size := re.search(rb"\{(\d+)\}\r\n$", row):
                    got += reader.read(int(size[1]))
            return got, row

        def section(name: str) -> bytes | None:
            got = say(f"A1 UID FETCH {uid} (BODY.PEEK{name})")[0]
            size = re.search(rb"\{(\d+)\}\r\n", got)
            return got[size.end():size.end() + int(size[1])] if size else None
        self.assertIn(b"IMAP4rev1", reader.readline())
        self.assertIn(b"A1 NO", say("A1 SELECT INBOX")[1])
        self.assertIn(b"A1 NO [AUTHENTICATIONFAILED]", say("A1 LOGIN {} {}", box["user"], "nope")[1])
        self.assertIn(b"A1 OK", say("A1 LOGIN {} {}", box["user"], box["password"])[1])
        self.assertIn(b"[READ-ONLY]", say("A1 EXAMINE INBOX")[1])
        uid = say("A1 UID SEARCH CHARSET UTF-8 SUBJECT {}", "fwd: tabela de PREÇOS")[0].split()[-1].decode()
        whole, inner = section("[]"), section("[2]")
        self.assertEqual(section("[HEADER]") + section("[TEXT]"), whole)
        self.assertIn(inner, whole)
        self.assertEqual(section("[2.HEADER]") + section("[2.TEXT]"), inner)
        name, data = attached(email.message_from_bytes(inner, policy=email.policy.default))
        self.assertEqual(base64.b64decode(section("[2.2]")), data)
        self.assertIn(b"base64", section("[2.2.MIME]"))
        self.assertRegex(section("[HEADER.FIELDS (SUBJECT)]"), rb"^Subject: [^\r]+\r\n\r\n$")
        self.assertEqual(section("[]<5.10>"), whole[5:15])
        self.assertIsNone(section("[9]"))
        self.assertIn(b'"message" "rfc822"', say(f"A1 UID FETCH {uid} BODYSTRUCTURE")[0])
        for wrong in ("EAT", "UID FETCH", "SELECT (INBOX)", "SEARCH FROM (x)", "FETCH 1 ((FLAGS))", "STATUS INBOX UNSEEN", "NOOP \0"):
            self.assertIn(b"A1 BAD", say(f"A1 {wrong}")[1], wrong)  # quem erra um comando fica sabendo, e a conversa continua
        self.assertIn(b"A1 OK", say("A1 LOGOUT")[1])
        self.assertEqual(reader.read(), b"")

    def test_strange_but_legal(self):
        """Tudo de uma vez, sem esperar resposta: literal que não pede licença, etiqueta esquisita, faixa depois do fim, busca vazia."""
        box = self.world.mail
        user, password, last = box.user, box.password, box.folders["INBOX"].letters[-1].uid
        with socket.create_connection((box.host, box.doors[0].port), 5) as line, line.makefile("rb") as reader:
            line.sendall((f"]x! LOGIN {{{len(user)}+}}\r\n{user} {{{len(password)}+}}\r\n{password}\r\n2 examine inbox\r\n"
                          f"3 UID SEARCH SUBJECT nobody-writes-this\r\n4 UID SEARCH UID {last + 50}:*\r\n5 UID FETCH {last + 50} FLAGS\r\n"
                          "6 SEARCH KEYWORD $Junk\r\n7 SEARCH 2:1 UNKEYWORD $Junk\r\n8 LOGOUT\r\n").encode())
            said = reader.read().decode()
        self.assertRegex(said, r"\r\n\]x! OK .*\r\n(\*.*\r\n)+2 OK \[READ-ONLY\]")
        self.assertIn(f"\r\n* SEARCH\r\n3 OK Done.\r\n* SEARCH {last}\r\n4 OK Done.\r\n5 OK Done.\r\n* SEARCH\r\n6 OK Done.\r\n"
                      "* SEARCH 1 2\r\n7 OK Done.\r\n* BYE", said)
        self.assertGreaterEqual(min(door.patience for door in box.doors), 1800)  # a norma dá meia hora de silêncio ao cliente

    def test_oauth_for_mail(self):
        box = self.world.about()["mail"]
        with imaplib.IMAP4(box["host"], box["port"]) as mail:
            answers = iter((f"user={box['user']}\1auth=Bearer wrong\1\1", ""))
            with self.assertRaisesRegex(imaplib.IMAP4.error, "AUTHENTICATIONFAILED"):
                mail.authenticate("XOAUTH2", lambda _: next(answers).encode())
            mail.authenticate("XOAUTH2", lambda _: f"user={box['user']}\1auth=Bearer {box['token']}\1\1".encode())
            self.assertEqual(mail.select("INBOX", readonly=True)[0], "OK")

    def test_new_mail(self):
        mail = self.mailbox()
        place = int(mail.response("UIDNEXT")[1][0])
        have = mail.uid("SEARCH", "ALL")[1][0].split()
        self.assertEqual(mail.uid("SEARCH", f"UID {place}:*")[1][0].split(), have[-1:])  # `n:*` sempre traz a última
        uid = self.world.mail.deliver(sender="Ana <ana@example.com>", subject="Olá, tudo bem?", text="Só um oi.\n",
                                      files=[("a.csv", b"a;b\r\n1;2\r\n")])
        self.assertEqual(uid, place)
        mail.noop()
        self.assertEqual(int(mail.response("EXISTS")[1][-1]), len(have) + 1)
        got = fetch(mail, b"%d" % uid)
        self.assertEqual((got["subject"], got.get_body().get_content()), ("Olá, tudo bem?", "Só um oi.\r\n"))
        self.assertEqual(attached(got), ("a.csv", b"a;b\r\n1;2\r\n"))

    def test_idle(self):
        mail = self.mailbox()
        mail.send(b"X1 IDLE\r\n")
        self.assertTrue(mail.readline().startswith(b"+"))
        self.world.mail.deliver(sender="a@example.com", subject="x", text="y")
        self.assertRegex(mail.readline(), rb"^\* \d+ EXISTS")
        mail.send(b"DONE\r\n")
        self.assertTrue(mail.readline().startswith(b"X1 OK"))

    def test_only_reading_the_body_marks_as_read(self):
        mail = self.mailbox(readonly=False)

        def unread() -> list[bytes]:
            return mail.uid("SEARCH", "UNSEEN")[1][0].split()
        uid = unread()[0]
        mail.uid("FETCH", uid, "(FLAGS BODY.PEEK[TEXT])")
        self.assertIn(uid, unread())
        mail.uid("FETCH", uid, "(BODY[TEXT])")
        self.assertNotIn(uid, unread())
        mail.uid("STORE", uid, "-FLAGS", "(\\Seen)")
        self.assertIn(uid, unread())


class CarrierTests(Case):
    def test_sign_in_and_read_every_shipment(self):
        base, person = self.world.carrier.url, Client()
        self.assertEqual(person("GET", f"{base}/envios").headers["location"], "/entrar")
        form = {"_token": hidden(person("GET", f"{base}/entrar").text, "_token"), "usuario": self.world.carrier.user, "senha": "errada"}
        self.assertIn("Usuário ou senha incorretos.", person("POST", f"{base}/entrar", form).text)
        form["senha"] = self.world.carrier.password
        self.assertEqual(person("POST", f"{base}/entrar", form | {"_token": "x"}).status, 401)
        self.assertEqual(person("POST", f"{base}/entrar", form).headers["location"], "/envios")
        self.assertNotIn("NW-00", person("GET", f"{base}/envios").text)  # a lista só existe depois do JavaScript
        first = person("GET", f"{base}/portal/api/envios", pagina=1, por_pagina=25).json()
        self.assertEqual((len(first["envios"]), first["paginas"]), (25, -(-first["total"] // 25)))
        self.assertRegex(first["envios"][0]["pedido"], r"^NW-00\d{4}$")
        self.assertRegex(first["envios"][0]["previsao"], r"^\d\d/\d\d/\d\d$")
        one = first["envios"][3]
        self.assertEqual(person("GET", f"{base}/portal/api/envios", busca=one["pedido"]).json()["envios"], [one])
        found = collections.Counter(shipment["word"] for shipment in read_shipments(self.world).values())
        self.assertEqual(set(found), {"Aguardando coleta", "Em trânsito", "Saiu para entrega", "Entregue", "Atrasado"})
        self.assertEqual(sum(found.values()), first["total"])

    def test_the_new_portal(self):
        before, client = read_shipments(self.world), enter_carrier(self.world)
        self.world.carrier.change_layout()
        self.assertEqual(client("GET", f"{self.world.carrier.url}/portal/api/envios").status, 404)
        row = client("GET", f"{self.world.carrier.url}/api/v2/remessas").json()["items"][0]
        self.assertRegex(row["peso"], r"^\d+,\d kg$")
        self.assertFalse({"pedido", "situacao", "previsao"} & set(row))
        self.assertEqual(read_shipments(self.world), before)

    def test_what_a_visitor_sees(self):
        base, client = self.world.carrier.url, enter_carrier(self.world)
        self.assertIn("Crawl-delay", client("GET", f"{base}/robots.txt").text)
        for path in ("/", "/entrar", "/envios", "/static/envios.js", "/static/portal.css", "/assets/app-7c41f0.js", "/nada"):
            got = client("GET", base + path)
            self.assertIsNone(TELLTALE.search(got.text), path)
            self.assertEqual(got.headers["server"], "Apache")
        self.world.expire_tokens()
        self.assertEqual(client("GET", f"{base}/portal/api/envios").json()["erro"], "sessao_expirada")


def business_of(seed: int = 7, today: dt.date = TODAY) -> Business:
    """Só os dados, sem porta nenhuma. É a caixa de e-mail que faz chegar as tabelas de preço."""
    business = Business(seed, today)
    Mail(business)
    return business


class TruthTests(unittest.TestCase):
    def test_a_seed_is_always_the_same_world(self):
        def digest(seed: int) -> str:
            return hashlib.sha256(json.dumps(plain(expected(business_of(seed)))).encode()).hexdigest()[:16]
        self.assertEqual(digest(7), "4bb92add1ebbd3ed")  # só muda quando alguém muda o gerador, e aí todo resultado guardado muda junto
        self.assertNotEqual(digest(8), digest(7))

    def test_any_day_and_any_seed_can_start_a_world(self):
        """O sorteio tem cantos: uma pergunta de cliente antes do primeiro pedido, um mês que vira. Cada um tem que dar um mundo inteiro."""
        for seed in range(6):
            with self.subTest(seed):
                rows = expected(business_of(seed, TODAY + dt.timedelta(days=seed * 61 + seed)))
                self.assertGreater(len(rows), 1000)
                self.assertTrue(all(row["supplier_cost"] for row in rows))
                self.assertEqual({row["status"] for row in rows}, {"pending", "paid", "shipped", "refunded"})
                self.assertGreater(sum(row["is_late"] for row in rows), 20)

    def test_a_day_goes_by(self):
        business, known = business_of(), int(time.time())
        before, versions = {row["order_id"]: row for row in expected(business)}, {one.id: one.updated for one in business.orders.values()}
        business.tomorrow()
        changed = [order for order, _ in business.happen(known)]
        after = {row["order_id"]: row for row in expected(business)}
        both = [(row, after[number]) for number, row in before.items() if number in after]
        self.assertGreater(len(after), len(before))
        self.assertTrue(any(old["status"] != new["status"] for old, new in both))
        self.assertTrue(any(new["is_late"] and not old["is_late"] for old, new in both))
        for order in changed:  # quem pergunta "o que mudou desde a última vez" acha tudo que é novo
            self.assertGreaterEqual(order.updated, known)
            self.assertGreater(order.updated, versions.get(order.id, 0))

    def test_compare_says_what_is_wrong(self):
        business = business_of()
        right = expected(business)
        number, seen = right[0]["order_id"], right[0]["ordered_at"]
        late = next(place for place, row in enumerate(right) if row["is_late"] and not row["delivered_at"])
        gone = next(order.id for order in business.orders.values() if order.status == "deleted")
        sent = next(place for place, row in enumerate(right) if row["shipped_at"])
        morrow = right[sent]["shipped_at"] + dt.timedelta(days=1)
        for change, line in (
                (lambda rows: rows.append(rows[0]), f"Order {number} is in the table 2 times."),
                (lambda rows: rows.pop(0), f"Order {number} is missing."),
                (lambda rows: rows.append(rows[0] | {"order_id": gone}),
                 f"Order {gone} was deleted in the shop and is still in the table."),
                (lambda rows: rows.append(rows[0] | {"order_id": 12}), "Order 12 is not an order of the shop."),
                (lambda rows: rows.append(rows[0] | {"order_id": None}), f"Row {len(right) + 1} has no order number: empty."),
                (lambda rows: rows[0].update(total="1.5"), f"Order {number}: total is \"1.5\", expected {right[0]['total']}."),
                (lambda rows: rows[0].update(ordered_at=seen - dt.timedelta(hours=3)), f"Order {number}: ordered_at is "),
                (lambda rows: rows[late].update(customer_email=rows[late]["customer_email"].upper()),
                 f"Order {right[late]['order_id']}: customer_email is "),
                (lambda rows: rows[sent].update(shipped_at=f"{morrow}T00:00:00Z"), f"Order {right[sent]['order_id']}: shipped_at is "),
                (lambda rows: rows[late].update(is_late=False),
                 f"Order {right[late]['order_id']}: is_late is false, expected true. It was promised for "),
                (lambda rows: [row.pop("status") for row in rows], 'The table has no column "status", expected for status.')):
            rows = [dict(row) for row in right]
            change(rows)
            lines = compare(business, rows)
            with self.subTest(line):
                self.assertEqual(len(lines), 1, lines)
                self.assertTrue(lines[0].startswith(line), lines[0])
        wrong = compare(business, [row | {"supplier_cost": 0} for row in right])
        self.assertEqual((len(wrong), wrong[-1]), (6, f"{len(right) - 5} more orders have another supplier_cost."))
        self.assertEqual(compare(business, []), ["The table is empty."])

    def test_compare_takes_every_honest_reading(self):
        """"Late" pode ser só o que ainda não chegou. Metade de um jeito e metade do outro não é leitura nenhuma."""
        business = business_of()
        right = expected(business)
        waiting = [row | {"is_late": row["is_late"] and not row["delivered_at"]} for row in right]
        self.assertEqual(compare(business, waiting), [])
        arrived = [place for place, row in enumerate(right) if row != waiting[place]]
        self.assertGreater(len(arrived), 100)
        for rows, others, flag in ((right, waiting, "false"), (waiting, right, "true")):
            mixed = [others[place] if place in arrived[:2] else row for place, row in enumerate(rows)]
            self.assertEqual([re.search(r"Order (\d+): is_late is (\w+), expected", line).groups() for line in compare(business, mixed)],
                             [(str(right[place]["order_id"]), flag) for place in arrived[:2]])
        for word in ("on_the_way", "En route", "In transit"):
            rows = [row | {"carrier_status": word} if row["carrier_status"] == "Em trânsito" else row for row in right]
            self.assertEqual(compare(business, rows), [], word)

    def test_a_row_on_hold_stays_as_it_was(self):
        """O total virou texto, a linha ficou parada na última versão boa, e o pedido seguiu a vida dele: a tabela continua certa."""
        business = business_of()
        order = next(one for one in reversed(business.orders.values()) if one.status == "paid" and one.customer)
        held, order.broken = next(row for row in expected(business) if row["order_id"] == order.id), True
        while order.status == "paid":
            business.tomorrow()
            collections.deque(business.happen(), 0)
        for row, many in ((held, 0), (held | {"total": None}, 0), (held | {"total": 0}, 1)):
            rows = [row if one["order_id"] == order.id else one for one in expected(business)]
            self.assertEqual(len(compare(business, rows)), many)
        order.broken = False
        self.assertGreater(len(compare(business, [held, *(one for one in expected(business) if one["order_id"] != order.id)])), 1)

    def test_compare_takes_what_a_database_gives(self):
        """Dinheiro e hora em texto, situação em inglês, data que virou hora: nada disso é erro."""
        business, words = business_of(), {
            "Entregue": "delivered", "Em trânsito": "in_transit", "Saiu para entrega": "OUT_FOR_DELIVERY", "Atrasado": "late",
            "Aguardando coleta": "waiting pickup", None: None}
        rows = [{
            "n": f"NW-{row['order_id']:06d}", "email": row["customer_email"], "total": str(row["total"]), "status": row["status"].upper(),
            "ordered_at": row["ordered_at"].isoformat(), "supplier_cost": float(row["supplier_cost"]),
            "carrier": words[row["carrier_status"]], "shipped_at": row["shipped_at"] and f"{row['shipped_at']}T00:00:00+00:00",
            "delivered_at": row["delivered_at"] and dt.datetime.combine(row["delivered_at"], dt.time(), ZONE)}
            for row in expected(business)]
        rows = [{name: "" if value is None else value for name, value in row.items()} for row in rows]
        names = {"order_id": "n", "customer_email": "email", "carrier_status": "carrier", "is_late": None}
        self.assertEqual(compare(business, rows, names), [])


class ControlTests(Case):
    def test_everything_by_http(self):
        control = self.world.about()["admin"]
        for stranger in (Client(), Client("wrong")):
            got = stranger("GET", f"{control['url']}/expected")
            self.assertEqual((got.status, got.body), (404, b""))
        client = Client(control["key"])

        def do(name: str, **asked: Any) -> Any:
            got = client("POST", f"{control['url']}/{name}", data=asked)
            self.assertEqual(got.status, 200, got.text)
            return got.json()["result"]

        def see(name: str) -> Any:
            return client("GET", f"{control['url']}/{name}").json()["result"]
        letters = see("state")["messages"]["INBOX"]
        self.assertEqual(do("next-day", shuffle=True)["today"], "2026-12-24")
        self.assertGreater(see("state")["messages"]["INBOX"], letters)
        number = do("break-value")
        self.assertEqual(self.client()("GET", f"{self.world.shop.url}/v1/orders/{number}").json()["total"], "a combinar")
        rows = see("expected")
        self.assertEqual(do("compare", rows=rows), [])
        self.assertEqual(do("compare", rows=[row for row in rows if row["order_id"] != number]), [])  # segurar a linha estragada é certo
        for row in rows:
            row["total"] = "0" if row["order_id"] == number else row["total"]
        self.assertIn("The shop sent text as the price", do("compare", rows=rows)[0])
        self.assertEqual(do("fix-value"), [number])
        for name, asked in (("change-layout", {}), ("expire-tokens", {}), ("repeat-webhook", {"count": 2}), ("webhooks-out-of-order", {}),
                            ("price-list", {"kind": "csv"}), ("outage", {"what": "mail", "seconds": 0})):
            do(name, **asked)
        uid = do("deliver", sender="Ana <ana@example.com>", subject="Oi", text="Oi\n", files=[{"name": "a.txt", "base64": "aGk="}])
        self.assertEqual(uid, self.world.mail.folders["INBOX"].letters[-1].uid)
        state = see("state")
        self.assertEqual((state["today"], state["carrier_layout"], state["broken"], state["failures"]), ("2026-12-24", 2, [], []))
        for name, asked in (("next-day", {"days": 3}), ("outage", {"what": "moon", "seconds": 1}), ("price-list", {"kind": "pdf"}),
                            ("change-layout", {"layout": 3}), ("outage", {"what": "shop", "seconds": "x"}), ("compare", {"rows": 5})):
            self.assertEqual(client("POST", f"{control['url']}/{name}", data=asked).status, 400, name)

    def test_the_shop_goes_down_and_comes_back(self):
        address = f"{self.world.shop.url}/docs"

        def answers() -> bool:
            try:
                return Client()("GET", address).status == 200
            except ConnectionRefusedError:
                return False
        self.world.outage("shop", 600)
        self.assertFalse(answers())
        self.world.outage("shop", 0.01)
        until(answers)  # sozinha
        self.world.outage("shop", 600)
        self.assertFalse(answers())
        self.world.outage("shop", 0)  # volta já
        self.assertTrue(answers())

    def test_a_part_that_cannot_come_back_is_told(self):
        with mock.patch.object(self.world.shop, "up", side_effect=OSError("port 1 is already in use")):
            self.world.outage("shop", 0.01)
            until(lambda: self.world.failures)
        self.assertEqual(self.world.failures, ["shop did not come back: port 1 is already in use"])
        self.world.lost.clear()

    def test_alerts_keep_every_message(self):
        chat, client = self.world.alerts, Client()
        for _ in range(2):
            self.assertEqual(client("POST", chat.address, data={"text": "3 orders are late"}).text, "ok")
        self.assertEqual([one["text"] for one in chat.messages], ["3 orders are late"] * 2)
        self.assertEqual(client("POST", chat.address, {"payload": '{"text": "old way"}'}).status, 200)
        self.assertEqual([client("POST", chat.address, data=one).text for one in ({}, [1])], ["no_text", "invalid_payload"])
        self.assertEqual(client("POST", chat.address[:-1], data={"text": "x"}).status, 403)
        self.assertIsNone(TELLTALE.search(client("GET", self.world.about()["alerts"]["docs"]).text))


@unittest.skipUnless(programs(), "there is no Postgres on this computer")
class DatabaseTests(unittest.TestCase):
    def test_a_private_postgres(self):
        with World(today=TODAY) as world:
            base = world.database
            base.psql("CREATE TABLE late (id int PRIMARY KEY, total numeric); INSERT INTO late VALUES (5821, 1249.90);")
            self.assertEqual(base.rows("SELECT * FROM late"), [{"id": 5821, "total": Decimal("1249.90")}])
            who = base.rows("SELECT rolsuper, rolcreaterole, current_setting('listen_addresses') AS door FROM pg_roles "
                            "WHERE rolname = current_user")
            self.assertEqual(who, [{"rolsuper": False, "rolcreaterole": False, "door": "127.0.0.1"}])
            with mock.patch.object(base, "password", "wrong"), self.assertRaisesRegex(RuntimeError, "password authentication failed"):
                base.psql("SELECT 1")
            world.outage("database", 60)
            with self.assertRaisesRegex(RuntimeError, "refused"):
                base.psql("SELECT 1")
            world.outage("database", 0)
            self.assertEqual(base.rows("SELECT count(*) AS many FROM late"), [{"many": 1}])
            group = base._process.pid
        self.assertEqual(subprocess.run(["pgrep", "-g", str(group)], capture_output=True).stdout, b"")

    def test_a_crash_takes_the_postgres_with_it(self):
        """`kill -9` não deixa ninguém arrumar nada: quem segura o Postgres percebe sozinho que o dono sumiu."""
        with tempfile.TemporaryDirectory() as temp, run(Path(temp, "x")) as world:
            port = json.loads(world.stdout.readline())["postgres"]["port"]
            state = Path(temp, "x/postgres/data/postmaster.pid")
            self.assertTrue(is_open(port) and state.exists())
            world.kill()
            until(lambda: not is_open(port) and not state.exists())  # o Postgres apaga este arquivo por último


def ports(about: dict[str, Any]) -> list[int]:
    addresses = [about[name]["url"] for name in ("shop", "carrier", "alerts", "admin")]
    found = [*(urllib.parse.urlsplit(one).port for one in addresses), about["mail"]["port"], about["mail"]["tls_port"]]
    return [port for port in (*found, (about["postgres"] or {}).get("port")) if port]


def is_open(port: int) -> bool:
    with socket.socket() as line:
        return line.connect_ex(("127.0.0.1", port)) == 0


@contextlib.contextmanager
def run(folder: Path, *more: str) -> Iterator[subprocess.Popen[str]]:
    """O mundo pela linha de comando."""
    with subprocess.Popen([sys.executable, "-m", "tests.live.world", "--folder", str(folder), *more], cwd=Path(__file__).parents[1],
                          env=os.environ | {"PYTHONDONTWRITEBYTECODE": "1"}, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as process:
        try:
            yield process
        finally:
            process.kill()  # só vale para um teste que falhou: sem isto ele esperaria para sempre


class LifeTests(unittest.TestCase):
    @unittest.skipUnless(openssl(), "there is no openssl on this computer")
    def test_mail_over_tls(self):
        with World(today=TODAY, database=False) as world:
            box, papers = world.about()["mail"], world.folder / "tls"
            self.assertEqual(sorted(os.listdir(papers)), ["ca.pem", "mail.pem"])  # a chave de quem assina não fica
            self.assertEqual((papers / "mail.pem").stat().st_mode & 0o777, 0o600)
            trust = ssl.create_default_context(cafile=box["ca_file"])
            with imaplib.IMAP4_SSL(box["host"], box["tls_port"], ssl_context=trust) as mail:
                mail.login(box["user"], box["password"])
                mail.select("INBOX", readonly=True)
                self.assertEqual(fetch(mail, b"8201")["to"], "Marina Duarte <marina@northwindbikes.example>")
            with self.assertRaises(ssl.SSLCertVerificationError):  # quem não recebeu o certificado não confia nele
                imaplib.IMAP4_SSL(box["host"], box["tls_port"], ssl_context=ssl.create_default_context())

    def test_a_computer_without_openssl_and_postgres(self):
        """O mundo sobe mesmo assim e diz o que ficou de fora: quem conduz a prova pula só essa parte."""
        with mock.patch("shutil.which", return_value=None), mock.patch("tests.live.world.database._PLACES", ()), \
                World(today=TODAY) as world:
            about = world.about()
            self.assertEqual(about["skipped"], {"mail_tls": "This computer has no openssl, so the mailbox has no TLS port.",
                                                "database": "This computer has no Postgres programs (initdb, postgres and psql)."})
            self.assertEqual((about["postgres"], about["mail"]["tls_port"], about["mail"]["ca_file"]), (None, None, None))
            with imaplib.IMAP4(about["mail"]["host"], about["mail"]["port"], timeout=10) as mail:
                self.assertEqual(mail.login(about["mail"]["user"], about["mail"]["password"])[0], "OK")
            with self.assertRaisesRegex(ValueError, "what is one of: shop, carrier, mail, alerts"):
                world.outage("database", 1)

    def test_nothing_stays(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp, "new")
            with World(folder, today=TODAY, database=False) as world:
                doors = ports(world.about())
                self.assertTrue(all(map(is_open, doors)))
                self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
                held = imaplib.IMAP4(world.mail.host, world.mail.doors[0].port)  # um cliente que não desligou não segura ninguém
                started = time.monotonic()
            self.assertLess(time.monotonic() - started, 10)
            held.shutdown()
            self.assertFalse(any(map(is_open, doors)))
            self.assertFalse(folder.exists())
            self.assertEqual([one.name for one in threading.enumerate() if one.name.startswith("world")], [])
            for port in (-1, 65530, 99999):  # não cabem sete portas a partir dela
                with self.assertRaisesRegex(ValueError, "first of seven"):
                    World(folder, port=port).start()
            self.assertFalse(folder.exists())
            Path(temp, "mine.txt").write_text("keep")
            with self.assertRaisesRegex(ValueError, "not empty"):
                World(temp, today=TODAY).start()
            self.assertEqual(os.listdir(temp), ["mine.txt"])

    def test_command_line(self):
        """Uma linha de JSON; o fim da entrada ou um sinal apaga tudo. Com a porta ocupada, o segundo diz por quê e não deixa nada."""
        first = next(port for port in iter(lambda: random.randrange(20_000, 32_000), 0) if not any(map(is_open, range(port, port + 7))))
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            with run(folder / "one", "--port", str(first), "--seed", "8") as one, run(folder / "two") as two:
                lines = [(process, process.stdout.readline()) for process in (one, two)]
                about = [json.loads(line or self.fail(process.stderr.read())) for process, line in lines]
                self.assertEqual(ports(about[0])[0], first)
                with run(folder / "three", "--port", str(first)) as three:
                    said, wrong = three.communicate(timeout=30)
                    self.assertEqual((three.returncode, said), (1, ""))
                    self.assertRegex(wrong, r"^The world did not start: port \d+ is already in use\n$")
                one.stdin.close()
                two.send_signal(signal.SIGTERM)
                self.assertEqual([(process.wait(30), process.stderr.read()) for process in (one, two)], [(0, "")] * 2)
            self.assertFalse(any(map(is_open, ports(about[0]) + ports(about[1]))))
            self.assertEqual(os.listdir(temp), [])
