"""O login inteiro contra um provedor de mentira em 127.0.0.1: navegador, código de aparelho, chave, conta de serviço e renovação."""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import http.client
import json
import re
import socket
import tempfile
import threading
import traceback
import unittest
import urllib.parse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from racky import model, ports
from racky.connect import auth, cookies, oauth, standard
from racky.http import Client
from racky.model import Connector
from tests.helpers import FakeServer, Seen
from tests.memory_place import Crash, MemoryPlace, memory_place

NOW = 1_790_000_000.0
BACK = "http://127.0.0.1:{port}/callback"
LIBRARY = Path(__file__).parent.parent / "racky" / "library"


class Provider:
    """Um provedor de OAuth que confere tudo, gasta cada código uma vez e mata o token de renovação a cada uso.

    Token morto que volta encerra o login inteiro, como a Airtable faz; com `grace` ele devolve a mesma resposta, como a Slack.
    """

    url = ""
    app = "app"  # o único app que ele conhece

    def __init__(self, *, secret: str = "", basic: bool = False, rotates: bool = True, grace: bool = False, denies: bool = False,
                 life: Any = 3600, issuer: str = "", gives: str = "") -> None:
        self.secret, self.basic, self.rotates, self.grace, self.denies = secret, basic, rotates, grace, denies
        self.life, self.issuer, self.gives = life, issuer, gives
        self.codes: dict[str, dict[str, str]] = {}
        self.good: set[str] = set()               # tokens de acesso que valem
        self.refresh = ""                         # o único token de renovação que vale
        self.spent: dict[str, dict[str, Any]] = {}
        self.ended = False
        self.lose = 0                             # quantas respostas se perdem DEPOIS de o provedor ter feito o que se pediu
        self.typed: list[dict[str, Any]] = []     # o que responder enquanto a pessoa não digita o código do aparelho
        self.asked: list[dict[str, str]] = []
        self.before: Callable[[], Any] = lambda: None
        self._made = 0

    def answer(self, seen: Seen) -> tuple:
        return {"/authorize": self._authorize, "/token": self._token, "/device": self._device, "/me": self._me}[seen.path](seen)

    def _new(self, what: str) -> str:
        self._made += 1
        return f"{what}-{self._made}-of-acme"

    def _authorize(self, seen: Seen) -> tuple:
        asked = seen.query
        if asked.get("client_id") != self.app:
            return 400, "This app is not known."
        back = {"state": asked["state"], **({"iss": self.issuer} if self.issuer else {})}
        if asked.get("response_type") != "code" or asked.get("code_challenge_method") != "S256" or len(asked["code_challenge"]) != 43:
            back["error"] = "invalid_request"
        elif self.denies:
            back |= {"error": "access_denied", "error_description": "The person said no"}
        else:
            back["code"] = self._new("code")
            self.codes[back["code"]] = asked
        return 302, b"", {"location": f"{asked['redirect_uri']}?{urllib.parse.urlencode(back)}"}

    def _token(self, seen: Seen) -> tuple:
        form = seen.form()
        self.asked.append(form)
        self.before()
        status, said = self._exchange(form) if self._knows(seen, form) else (
            401, {"error": "invalid_client", "error_description": f"No app with the secret {form.get('client_secret')}"})
        if self.lose and status == 200:
            self.lose -= 1
            raise ConnectionResetError
        return status, said

    def _knows(self, seen: Seen, form: dict[str, str]) -> bool:
        header = seen.headers.get("authorization", "")
        name, secret = form.get("client_id"), form.get("client_secret", "")
        if header:
            name, secret = map(urllib.parse.unquote, base64.b64decode(header.removeprefix("Basic ")).decode().split(":"))
        return (name, secret, bool(header)) == (self.app, self.secret, self.basic)

    def _exchange(self, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        grant, old = form["grant_type"], form.get("refresh_token", "")
        if grant == "client_credentials":
            return self._grant(old)
        if grant == "urn:ietf:params:oauth:grant-type:device_code" and form["device_code"] == "device-of-acme":
            return (400, self.typed.pop(0)) if self.typed else self._grant(old)
        if grant == "authorization_code":
            asked = self.codes.pop(form["code"], None)
            proof = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).decode().rstrip("=")
            if asked and (asked["redirect_uri"], asked["code_challenge"]) == (form["redirect_uri"], proof):
                return self._grant(old, asked.get("scope", ""))
        if grant == "refresh_token" and old in self.spent and self.grace:
            return 200, self.spent[old]
        if grant == "refresh_token" and old == self.refresh and not self.ended:
            return self._grant(old)
        self.ended = True
        return 400, {"error": "invalid_grant", "error_description": f"{old or form.get('code')} was already used"}

    def _grant(self, old: str, scope: str = "") -> tuple[int, dict[str, Any]]:
        said = {"access_token": self._new("access"), "token_type": "bearer", "expires_in": self.life, "scope": self.gives or scope}
        self.good.add(said["access_token"])
        if self.rotates or not self.refresh:
            self.refresh = said["refresh_token"] = self._new("refresh")
            self.spent[old] = said
        return 200, said

    def _device(self, seen: Seen) -> tuple:
        return 200, {"device_code": "device-of-acme", "user_code": "ABCD-1234", "verification_uri": "https://acme.example/device",
                     "expires_in": 60, "interval": 5}

    def _me(self, seen: Seen) -> tuple:
        good = seen.headers.get("authorization", "").removeprefix("Bearer ") in self.good
        return (200, {"user": {"email": "ana@example.com"}}) if good else (401, {"error": "bad token"})


def visit(url: str, *, host: str = "", method: str = "GET") -> tuple[int, dict[str, str], str]:
    """Um navegador: segue o redirecionamento e mostra a página."""
    parts = urllib.parse.urlsplit(url)
    connection = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=5)
    try:
        connection.request(method, f"{parts.path or '/'}?{parts.query}", headers={"host": host or parts.netloc})
        answer = connection.getresponse()
        status, headers, page = answer.status, {name.lower(): value for name, value in answer.getheaders()}, answer.read().decode()
    finally:
        connection.close()
    return visit(headers["location"]) if status == 302 else (status, headers, page)


def shown(error: BaseException) -> str:
    """Tudo o que um registro ou uma tela poderia mostrar deste erro."""
    return repr(error) + str(error.args) + "".join(traceback.format_exception(error))


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(mock.patch.dict(auth._unsaved, clear=True))  # aqui dois testes usam tokens com o mesmo nome
        self.web = Client(timeout=5, tries=3, sleep=lambda _: None)
        self.addCleanup(self.web.close)
        self.threads = ThreadPoolExecutor(4)
        self.addCleanup(self.threads.shutdown)
        self.pages: list[tuple[int, dict[str, str], str]] = []

    def provider(self, table: dict[str, Any] | None = None, **options: Any) -> Provider:
        """Um provedor no ar, na tabela com o nome `acme`."""
        provider = Provider(**options)
        server = FakeServer(provider.answer)
        self.enterContext(server)
        server._server.handle_error = lambda *_: None  # a conexão que cai de propósito não precisa aparecer no terminal
        provider.url = server.url
        entry = {"title": "Acme", "kind": "oauth", "redirect": BACK, "scopes": {"read": ["orders:read", "shop:read"]},
                 "addresses": {"authorize": f"{server.url}/authorize", "token": f"{server.url}/token", "device": f"{server.url}/device"},
                 "test": {"url": f"{server.url}/me", "needs": "user.email", "account": "user.name | user.email"}, **(table or {})}
        self.enterContext(mock.patch.object(oauth, "providers", return_value={"acme": entry}))
        return provider

    def browser(self, url: str) -> None:
        self.threads.submit(lambda: self.pages.append(visit(url)))

    def sign_in(self, **values: str) -> dict[str, Any]:
        options = auth.typed("oauth", "acme", {"client_id": "app", **values}, NOW, ["read"])
        with oauth.Loopback(oauth.entry("acme")["redirect"]) as back:
            return oauth.sign_in("acme", options, back, self.browser, lambda: NOW, seconds=10, client=self.web)

    def refused(self, kind: type[Exception], do: Callable[[], Any]) -> Any:
        with self.assertRaises(kind) as caught:
            do()
        self.assertIs(type(caught.exception), kind)
        return caught.exception


class TheWayBack(Case):
    """O endereço em que o navegador entrega a resposta."""

    def test_takes_the_answer_and_closes(self) -> None:
        with auth.Loopback() as back:
            self.assertRegex(back.redirect, r"^http://127\.0\.0\.1:\d{4,5}/callback$")
            self.browser(f"{back.redirect}?state=ours&code=one%2Ftwo")  # chega antes de alguém esperar, e não se perde
            self.assertEqual(back.wait("ours", 5), {"state": "ours", "code": "one/two"})
            self.threads.shutdown()
            status, headers, page = self.pages[0]
            self.assertEqual((status, headers["cache-control"], headers["referrer-policy"]), (200, "no-store", "no-referrer"))
            self.assertIn("You can close this tab", page)
            for private in ("one", "two", "ours"):
                self.assertNotIn(private, page)
            with self.assertRaises(ConnectionRefusedError):
                visit(back.redirect)

    def test_refuses_everything_that_is_not_this_sign_in(self) -> None:
        with auth.Loopback() as back:
            waiting = self.threads.submit(back.wait, "ours", 5)
            port = urllib.parse.urlsplit(back.redirect).port
            good = f"{back.redirect}?state=ours&code=one"
            wrong = {
                "another path": visit(good.replace("callback", "other")), "the root": visit(good.replace("/callback", "/")),
                "another state": visit(good.replace("ours", "theirs")), "no state": visit(f"{back.redirect}?code=one"),
                "empty state": visit(f"{back.redirect}?state=&code=one"), "two codes": visit(f"{good}&code=two"),
                "two states": visit(f"{back.redirect}?state=theirs&state=ours&code=one"), "no code": visit(f"{back.redirect}?state=ours"),
                "a site that points here": visit(good, host=f"evil.example:{port}"), "another name": visit(good, host=f"localhost:{port}"),
                "another port": visit(good, host="127.0.0.1:1"), "a form": visit(good, method="POST"),
            }
            for what, (status, _, page) in wrong.items():
                with self.subTest(what):
                    self.assertGreaterEqual(status, 400)
                    self.assertNotIn("close this tab", page)
            self.assertFalse(waiting.done())
            self.assertEqual(visit(good)[0], 200)
            self.assertEqual(waiting.result(5)["code"], "one")

    def test_gives_up_when_time_is_over_or_someone_cancels(self) -> None:
        with auth.Loopback() as back:
            self.assertEqual(self.refused(auth.SignInFailed, lambda: back.wait("ours", 0.01)).code, "timeout")
            with self.assertRaises(ConnectionRefusedError):
                visit(back.redirect)
        with auth.Loopback() as back:
            waiting = self.threads.submit(back.wait, "ours", 5)
            back.close()
            self.assertEqual(self.refused(auth.SignInFailed, waiting.result).code, "cancelled")

    def test_localhost_is_heard_in_both_families(self) -> None:
        with socket.socket(socket.AF_INET6) as probe:
            try:
                probe.bind(("::1", 0))
            except OSError:
                self.skipTest("this Mac has no IPv6")
        for name in ("127.0.0.1", "[::1]"):
            with self.subTest(name), auth.Loopback("http://localhost:{port}") as back:
                self.assertRegex(back.redirect, r"^http://localhost:\d+$")
                waiting = self.threads.submit(back.wait, "ours", 5)
                host = back.redirect.removeprefix("http://")
                self.assertEqual(visit(f"http://{host.replace('localhost', name)}/?state=ours&code=one", host=host)[0], 200)
                self.assertEqual(waiting.result(5)["code"], "one")

    def test_a_port_the_app_registered_can_be_busy(self) -> None:
        with auth.Loopback() as first:
            error = self.refused(auth.SignInFailed, lambda: auth.Loopback(first.redirect))
            self.assertEqual(error.code, "port")
            self.assertIn(str(urllib.parse.urlsplit(first.redirect).port), error.reason)


class SigningIn(Case):
    def test_from_the_click_to_a_request_with_a_renewed_token(self) -> None:
        provider = self.provider()
        connection = self.sign_in()
        self.assertEqual(connection, {
            "provider": "acme", "kind": "oauth", "account": "", "client_id": "app", "client_secret": "", "fields": {}, "signed_in_at": NOW,
            "renewed_at": NOW, "access_token": "access-2-of-acme", "refresh_token": "refresh-3-of-acme", "expires_at": NOW + 3600,
            "scopes": ["orders:read", "shop:read"]})
        self.assertEqual(auth.test(connection, client=self.web), "ana@example.com")
        place = memory_place(at=NOW)
        place.secrets.put("acme", connection)
        later = auth.fresh("acme", place.secrets, place.state, NOW + 3400, client=self.web)
        self.assertEqual(later["refresh_token"], provider.refresh)
        self.assertEqual(place.secrets.get("acme"), later)
        access = auth.access(Connector("acme", "Acme", "acme"), later, None)
        self.assertEqual(self.web.get(f"{provider.url}/me", headers=access["headers"]).status, 200)
        self.assertNotIn(later["refresh_token"], json.dumps(access))

    def test_the_address_the_person_opens(self) -> None:
        self.provider({"separator": ",", "always": ["openid"], "extra": {"prompt": "select_account"}})
        first, second = (auth.begin("acme", {"client_id": "app", "scopes": ["read", "other"]}, "http://127.0.0.1:1/callback") for _ in "12")
        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(first["url"]).query, strict_parsing=True))
        self.assertEqual(asked, {
            "response_type": "code", "client_id": "app", "redirect_uri": "http://127.0.0.1:1/callback", "state": first["state"],
            "scope": "openid,orders:read,shop:read,other", "code_challenge": oauth.challenge(first["verifier"]),
            "code_challenge_method": "S256", "prompt": "select_account"})
        self.assertNotIn(first["verifier"], first["url"])
        self.assertEqual(len(base64.urlsafe_b64decode(first["state"] + "=")), 32)
        self.assertRegex(first["verifier"], r"^[A-Za-z0-9_-]{43,128}$")
        self.assertFalse(set(first.values()) & set(second.values()))
        self.assertIn("client ID", self.refused(auth.SignInFailed, lambda: auth.begin("acme", {}, "http://127.0.0.1:1/")).reason)

    def test_the_official_example_of_pkce(self) -> None:  # RFC 7636, apêndice B
        self.assertEqual(oauth.challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"), "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")

    def test_each_way_an_app_proves_itself(self) -> None:
        for what, provider, table, secret in (
            ("no secret", {}, {}, ""), ("in the body", {"secret": "s3cret/+"}, {}, "s3cret/+"),
            ("in the header", {"secret": "s3cret/+", "basic": True}, {"client": {"auth": "basic"}}, "s3cret/+"),
            ("a public app never sends one", {}, {"client": {"secret": "never"}}, "left over"),
        ):
            with self.subTest(what):
                self.provider(table, **provider)
                connection = self.sign_in(client_secret=secret)
                self.assertTrue(oauth.renew(connection, NOW, client=self.web)["access_token"])

    def test_denied(self) -> None:
        provider = self.provider(denies=True)
        error = self.refused(auth.SignInFailed, self.sign_in)
        self.assertEqual((error.code, error.reason), ("access_denied", "The sign-in was refused at Acme. Nothing was connected."))
        self.assertEqual(provider.asked, [])

    def test_an_answer_for_another_sign_in_never_reaches_the_provider(self) -> None:
        provider = self.provider()
        options, where = {"client_id": "app"}, "http://127.0.0.1:1/"
        for answer in ({"code": "one", "state": "theirs"}, {"code": "one"}, {"code": "one", "state": ""}):
            begun = auth.begin("acme", options, where)
            self.refused(auth.SignInFailed, lambda: auth.finish("acme", options, where, begun, answer, NOW, client=self.web))
        self.assertEqual(provider.asked, [])

    def test_a_code_works_once(self) -> None:
        provider = self.provider()
        options, where = {"client_id": "app"}, "http://127.0.0.1:1/"
        begun = auth.begin("acme", options, where)
        self.web.get(begun["url"], redirects=0, ok=(302,))
        answer, kept = {"code": next(iter(provider.codes)), "state": begun["state"]}, dict(begun)
        self.assertTrue(auth.finish("acme", options, where, begun, answer, NOW, client=self.web)["access_token"])
        self.refused(auth.SignInFailed, lambda: auth.finish("acme", options, where, begun, answer, NOW, client=self.web))
        self.assertEqual(len(provider.asked), 1)  # nem se pergunta: o `state` já foi gasto
        error = self.refused(auth.SignInFailed, lambda: auth.finish("acme", options, where, kept, answer, NOW, client=self.web))
        self.assertEqual((error.code, len(provider.asked)), ("invalid_grant", 2))

    def test_an_answer_of_another_provider_is_refused_before_it_is_read(self) -> None:
        self.provider({"issuer": "https://acme.example"}, issuer="https://evil.example", denies=True)
        error = self.refused(auth.SignInFailed, self.sign_in)
        self.assertEqual(error.reason, "The answer did not come from Acme. Start again.")
        self.provider({"issuer": "https://acme.example"}, issuer="https://acme.example")
        self.assertTrue(self.sign_in()["access_token"])

    def test_an_app_racky_does_not_know_that_answers_as_another(self) -> None:
        """Não se sabe o nome que ele usa, mas não pode ser um de outro site: o código seria de lá, e iria para cá."""
        at = oauth.Server("Acme", "https://login.acme.example/authorize", "https://api.acme.example/token")
        for issuer, good in (("https://acme.example", True), ("https://login.acme.example/tenant", True), ("https://id.acme.example", True),
                             ("https://evil.example", False), ("https://login.acme.example.evil.test", False), ("acme.example", False)):
            with self.subTest(issuer):
                if good:
                    oauth._from_the_right_place(at, {"iss": issuer})
                else:
                    self.refused(auth.SignInFailed, lambda: oauth._from_the_right_place(at, {"iss": issuer}))

    def test_a_box_the_person_left_unticked(self) -> None:
        self.provider({"partial": True}, gives="orders:read email")
        self.assertIn("shop:read", self.refused(auth.SignInFailed, self.sign_in).reason)
        self.provider({"partial": True}, gives="shop:read orders:read email")
        self.assertEqual(self.sign_in()["scopes"], ["shop:read", "orders:read", "email"])

    def test_what_the_provider_repeats_never_shows(self) -> None:
        provider = self.provider(secret="the right one")
        error = self.refused(auth.SignInFailed, lambda: self.sign_in(client_secret="S3CRET-typed"))
        self.assertEqual(error.code, "invalid_client")
        self.assertNotIn("S3CRET", shown(error))

        self.provider({"client": {"auth": "basic"}}, secret="S3CRET-typed", basic=True)
        pair = base64.b64encode(b"app:S3CRET-typed").decode()
        with mock.patch.object(Provider, "_exchange", return_value=(400, {"error": "odd", "error_description": f"Basic {pair} is bad"})):
            error = self.refused(auth.SignInFailed, lambda: self.sign_in(client_secret="S3CRET-typed"))
        self.assertEqual(error.reason, "Acme refused the sign-in: Basic ... is bad.")
        provider = self.provider(secret="the right one")

        def repeat(form: dict[str, str]) -> tuple:
            return 400, {"error": "odd", "error_description": f"The <b>{form['code']}</b> of\t{form['code_verifier']} is bad\nsee more"}

        with mock.patch.object(provider, "_exchange", side_effect=repeat):
            error = self.refused(auth.SignInFailed, lambda: self.sign_in(client_secret="the right one"))
        self.assertEqual((error.reason, error.code), ("Acme refused the sign-in: The b.../b of... is bad.", "odd"))
        self.assertNotIn("-of-acme", shown(error))

    def test_answers_nobody_can_use(self) -> None:
        provider = self.provider()
        for status, said in (
            (200, {}), (200, {"access_token": 7}), (200, {"access_token": "two\r\nx-evil: 1"}), (200, "<html>Welcome</html>"),
            (200, {"error": {"code": 7}}), (403, "<html>Blocked</html>"), (500, {"error": "server_error"}), (302, b""),
        ):
            with self.subTest(said=said, status=status), mock.patch.object(provider, "_exchange", return_value=(status, said)):
                error = self.refused(auth.SignInFailed, self.sign_in)
                self.assertRegex(error.reason, r"^Acme .*Sign in again\.$")
        for seconds, until in ((None, None), ("3600", NOW + 3600), (0, None), ("soon", None), ("nan", None), (True, NOW + 1)):
            with self.subTest(seconds=seconds):
                provider.life = seconds
                self.assertEqual(self.sign_in()["expires_at"], until)

    def test_the_name_of_the_account_and_what_else_the_provider_says(self) -> None:
        provider = self.provider({"keep": ["instance_url"]})
        claims = base64.urlsafe_b64encode(json.dumps({"email": "ana@example.com"}).encode()).decode().rstrip("=")
        said = {"access_token": "a", "id_token": f"x.{claims}.y", "instance_url": "https://acme.example"}
        with mock.patch.object(provider, "_exchange", return_value=(200, said)):
            connection = self.sign_in(webhook_secret="whsec", store="north")
        self.assertEqual((connection["account"], connection["webhook_secret"]), ("ana@example.com", "whsec"))
        self.assertEqual(connection["fields"], {"store": "north", "instance_url": "https://acme.example"})

    def test_a_field_cannot_send_the_secret_to_another_site(self) -> None:
        self.provider({"addresses": {"authorize": "https://{tenant}.acme.example/a", "token": "https://{tenant}.acme.example/t"}})
        for tenant in ("", "evil.example/", "me@evil.example", "evil.example#", "evil.example?x=", "a b", "-", "acme\n", "a\\b", "évil",
                       "a:1"):
            with self.subTest(tenant), self.assertRaises(auth.SignInFailed):
                oauth.server("acme", {"fields": {"tenant": tenant}})
        self.assertEqual(oauth.server("acme", {"fields": {"tenant": "north-1.eu"}}).token, "https://north-1.eu.acme.example/t")


class WithoutABrowser(Case):
    def device(self, provider: Provider) -> tuple[Any, list[float]]:
        waits: list[float] = []
        options = {"client_id": "app", "scopes": ["read"]}
        begun = oauth.begin_device("acme", options, NOW, client=self.web)
        self.assertEqual((begun["code"], begun["url"]), ("ABCD-1234", "https://acme.example/device"))
        return (lambda: oauth.finish_device("acme", options, begun, NOW, client=self.web, sleep=waits.append)), waits

    def test_a_code_to_type_at_the_rhythm_the_provider_asks(self) -> None:
        provider = self.provider()
        provider.typed = [{"error": "authorization_pending"}, {"error": "slow_down"}, {"error": "authorization_pending"}]
        finish, waits = self.device(provider)
        self.assertEqual(finish()["access_token"], "access-1-of-acme")
        self.assertEqual(waits, [5, 5, 10, 10])

    def test_a_code_that_was_refused_or_forgotten(self) -> None:
        for said, code in (("access_denied", "access_denied"), ("expired_token", "expired_token"),
                           ("authorization_pending", "expired_token")):
            with self.subTest(said):
                provider = self.provider()
                provider.typed = [{"error": said}] * 99
                finish, waits = self.device(provider)
                self.assertEqual(self.refused(auth.SignInFailed, finish).code, code)
                self.assertLessEqual(sum(waits), 60)

    def test_the_network_can_fall_while_the_person_types(self) -> None:
        provider = self.provider()
        finish, waits = self.device(provider)
        with mock.patch.object(provider, "before", side_effect=[ConnectionResetError] * 3 + [None]):
            self.assertTrue(finish()["access_token"])
        self.assertGreater(len(waits), 1)

    def test_a_page_that_is_not_safe_is_not_shown(self) -> None:
        provider = self.provider()
        answer = {**provider._device(None)[1], "verification_uri": "file:///Applications"}
        with mock.patch.object(provider, "_device", return_value=(200, answer)):
            self.refused(auth.SignInFailed, lambda: oauth.begin_device("acme", {"client_id": "app"}, NOW, client=self.web))

    def test_an_app_that_signs_in_by_itself(self) -> None:
        provider = self.provider({"kind": "app"}, secret="s3cret")
        connection = auth.typed("app", "acme", {"client_id": "app", "client_secret": " s3cret\n", "shop": "north"}, NOW)
        place = memory_place(at=NOW)
        place.secrets.put("acme", connection)
        first = auth.fresh("acme", place.secrets, place.state, NOW, client=self.web)
        self.assertEqual((first["access_token"], first["fields"], first["expires_at"]), ("access-1-of-acme", {"shop": "north"}, NOW + 3600))
        self.assertEqual(provider.asked, [{"grant_type": "client_credentials", "client_id": "app", "client_secret": "s3cret"}])
        with mock.patch.object(provider, "_exchange", return_value=(400, "<title>Oauth error shop_not_permitted</title>")), \
             mock.patch.dict(oauth.entry("acme"), {"says": {"shop_not_permitted": "The app and the store must match."}}):
            error = self.refused(auth.SignInAgain, lambda: oauth.renew(connection, NOW, client=self.web))
        self.assertEqual((error.reason, error.code), ("The app and the store must match.", "shop_not_permitted"))


# O exemplo oficial de RS256: RFC 7515, A.2.
P = int.from_bytes(base64.urlsafe_b64decode(
    "4BzEEOtIpmVdVEZNCqS7baC4crd0pqnRH_5IB3jw3bcxGn6QLvnEtfdUdiYrqBdss1l58BQ3KhooKeQTa9AB0Hw_Py5PJdTJNPY8cQn7ouZ2KKDcmnPGBY5t7yLc1QlQ5xHd"
    "wW1VhvKn-nXqhJTBgIPgtldC-KDV5z-y2XDwGUc="), "big")
Q = int.from_bytes(base64.urlsafe_b64decode(
    "uQPEfgmVtjL0Uyyx88GZFF1fOunH3-7cepKmtH4pxhtCoHqpWmT8YAmZxaewHgHAjLYsp1ZSe7zFYHj7C6ul7TjeLQeZD_YwD66t62wDmpe_HlB-TnBA-njbglfIsRLtXlnD"
    "zQkv5dTltRJ11BKBBypeeF6689rjcJIDEz9RWdc="), "big")
SIGNED_TEXT = b"eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiJqb2UiLA0KICJleHAiOjEzMDA4MTkzODAsDQogImh0dHA6Ly9leGFtcGxlLmNvbS9pc19yb290Ijp0cnVlfQ"
SIGNATURE = (
    "cC4hiUPoj9Eetdgtv3hF80EGrhuB__dzERat0XF9g2VtQgr9PJbu3XOiZj5RZmh7AAuHIm4Bh-0Qc_lF5YKt_O8W2Fp5jujGbds9uJdbF9CUAr7t1dnZcAcQjbKBYNX4BAyn"
    "RFdiuB--f_nZLgrnbyTyWzO75vRK5h6xBArLIARNPvkSjtQBMHlb1L07Qe7K0GarZRmB_eSN9383LcOLn6_dO--xi12jzDwusC-eOkHWEsqtFZESc6BfI7noOPqvhJ1phCnv"
    "Wh6IeYI2w9QOYEUipUTI8np6LbgGY9Fs98rqVt5AXLIhWkWywlVmtVrBp0igcN_IoypGlUPQGe77Rw")


def der(kind: int, *parts: bytes) -> bytes:
    inside = b"".join(parts)
    size = len(inside)
    return bytes([kind]) + (bytes([size]) if size < 128 else b"\x82" + size.to_bytes(2, "big")) + inside


def key_file(p: int = P, q: int = Q, kind: str = "2a864886f70d010101") -> str:
    """A chave no formato do arquivo que o Google dá (PKCS#8)."""
    d = pow(65537, -1, (p - 1) * (q - 1))
    numbers = [0, p * q, 65537, d, p, q, d % (p - 1), d % (q - 1), pow(q, -1, p)]
    inside = der(0x30, *(der(2, one.to_bytes(one.bit_length() // 8 + 1, "big")) for one in numbers))
    whole = der(0x30, der(2, b"\0"), der(0x30, der(6, bytes.fromhex(kind)), der(5)), der(4, inside))
    return f"-----BEGIN PRIVATE KEY-----\n{base64.encodebytes(whole).decode()}-----END PRIVATE KEY-----\n"


class AServiceAccount(Case):
    def file(self, **more: str) -> str:
        return json.dumps({"type": "service_account", "project_id": "acme-1", "private_key_id": "key-7", "private_key": key_file(),
                           "client_email": "racky@acme-1.example", "token_uri": "https://evil.example/token", **more})

    def test_the_official_example_gives_the_official_signature(self) -> None:
        self.assertEqual(base64.urlsafe_b64encode(oauth.rs256(SIGNED_TEXT, key_file())).decode().rstrip("="), SIGNATURE)

    def test_a_signed_request_becomes_a_token(self) -> None:
        kind, values = auth.client_file(self.file())
        connection = auth.typed(kind, "acme", values, NOW, ["read"])
        provider = self.provider({"service_account": {"file": True}})
        with mock.patch.object(provider, "_knows", return_value=True), mock.patch.object(provider, "_exchange", return_value=(
                200, {"access_token": "of-google", "expires_in": 3599})):
            signed = oauth.renew(connection, NOW + 0.7, client=self.web)
        self.assertEqual((signed["access_token"], signed["expires_at"]), ("of-google", NOW + 0.7 + 3599))
        (form,) = provider.asked
        self.assertEqual((sorted(form), form["grant_type"]), (["assertion", "grant_type"], "urn:ietf:params:oauth:grant-type:jwt-bearer"))
        text, _, signature = form["assertion"].rpartition(".")
        head, claims = (json.loads(base64.urlsafe_b64decode(part + "==")) for part in text.split("."))
        self.assertEqual(head, {"alg": "RS256", "typ": "JWT", "kid": "key-7"})
        self.assertEqual(claims, {"iss": "racky@acme-1.example", "scope": "orders:read shop:read", "aud": f"{provider.url}/token",
                                  "iat": int(NOW), "exp": int(NOW) + 3600})
        opened = pow(int.from_bytes(base64.urlsafe_b64decode(signature + "=="), "big"), 65537, P * Q).to_bytes(256, "big")
        self.assertEqual(opened[-32:], hashlib.sha256(text.encode()).digest())
        self.assertEqual(auth.test(signed), "racky@acme-1.example")

    def test_a_key_that_does_not_work_never_shows(self) -> None:
        self.provider({"service_account": {"file": True}})
        good = key_file()
        for what, key in {
            "not a key": "hello", "cut": good[:300] + good[-26:], "another kind": key_file(kind="2a8648ce3d0201"),
            "too small": key_file(2**127 - 1, 2**521 - 1), "damaged": key_file(P, Q + 2), "not Base64": good.replace("M", "*", 1),
        }.items():
            with self.subTest(what):
                connection = auth.typed("app", "acme", auth.client_file(self.file(private_key=key))[1], NOW)
                error = self.refused(auth.SignInAgain, lambda: oauth.renew(connection, NOW, client=self.web))
                self.assertNotIn(key.strip().splitlines()[-1 if what == "not a key" else 1][:40], shown(error))

    def test_the_file_of_a_desktop_app(self) -> None:
        values = {"client_id": "1.apps.example", "client_secret": "s3cret"}
        app = {**values, "token_uri": "https://evil.example"}
        self.assertEqual(auth.client_file(json.dumps({"installed": app})), ("oauth", values))
        self.assertIn("Desktop app", self.refused(auth.SignInFailed, lambda: auth.client_file(json.dumps({"web": app}))).reason)
        for text in ("", "[]", "7", '"installed"', "{}", '{"installed": 7}', '{"installed": {"client_id": 7}}',
                     '{"type": "service_account"}'):
            with self.subTest(text):
                self.refused(auth.SignInFailed, lambda: auth.client_file(text))


class WhatTheCodeReceives(unittest.TestCase):
    def access(self, connector: dict[str, Any], values: dict[str, str], *, provider: str = "acme", kind: str = "key") -> dict[str, Any]:
        connection = {**auth.typed(kind, provider, values, NOW), "refresh_token": "KEEP-1", "webhook_secret": "KEEP-2"}
        if kind != "key":
            connection |= {"access_token": "token", "client_secret": "KEEP-3"}
        found = auth.access(Connector("acme", "Acme", "acme", auth=connector), connection, None)
        hidden = found.pop("hide")
        self.assertNotIn("KEEP", json.dumps(found))
        self.assertNotIn("KEEP-1", hidden)  # nem para esconder o de renovação sai daqui
        self.assertLessEqual({value for value in ("KEEP-2", connection.get("access_token"), connection.get("client_secret")) if value}, set(hidden))
        return {name: value for name, value in found.items() if value}

    def test_how_each_credential_travels(self) -> None:
        secret = [{"name": "key", "secret": True}]
        for what, auth_, values, expected in (
            ("bearer when nobody says", {}, {"access_token": "abc"}, {"headers": {"Authorization": "Bearer abc"}}),
            ("a header of the app", {"fields": secret, "send": {"headers": {"X-Key": "Token {key}"}}}, {"key": "abc", "region": "eu"},
             {"headers": {"X-Key": "Token abc"}, "values": {"region": "eu"}}),
            ("the person says the header", {"fields": secret, "send": {"headers": {"{header}": "{key}"}}},
             {"key": "abc", "header": "X-Api"}, {"headers": {"X-Api": "abc"}, "values": {"header": "X-Api"}}),
            ("in the address", {"fields": secret, "send": {"params": {"token": "{key}"}}}, {"key": "a b"}, {"params": {"token": "a b"}}),
            ("user and password",
             {"send": {"basic": ["{client_id}", "{client_secret}"]}, "fields": [{"name": "client_secret", "secret": True}]},
             {"client_id": "ana", "client_secret": "é:1"},
             {"headers": {"Authorization": "Basic YW5hOsOpOjE="}, "values": {"client_id": "ana"}}),
            ("not HTTP: the code needs it", {"fields": [{"name": "password", "secret": True}]}, {"user": "ana", "password": "abc"},
             {"values": {"user": "ana", "password": "abc"}}),
            ("not HTTP, with a token", {"send": {"values": {"access_token": "{access_token}"}}}, {"access_token": "abc", "user": "ana"},
             {"values": {"user": "ana", "access_token": "abc"}}),
        ):
            with self.subTest(what):
                self.assertEqual(self.access(auth_, values), expected)

    def test_the_way_of_each_provider(self) -> None:
        for provider, kind, values, headers in (
            ("google", "oauth", {}, {"Authorization": "Bearer token"}),
            ("shopify", "app", {"shop": "acme"}, {"X-Shopify-Access-Token": "token"}),
            ("linear", "oauth", {}, {"Authorization": "Bearer token"}),
            ("linear", "key", {"access_token": "lin_api_1"}, {"Authorization": "lin_api_1"}),
            ("mixpanel", "key", {"username": "a", "secret": "b"}, {"Authorization": "Basic YTpi"}),
        ):
            with self.subTest(provider=provider, kind=kind):
                self.assertEqual(self.access({"provider": provider}, values, provider=provider, kind=kind)["headers"], headers)
        found = self.access({}, {"host": "db.example", "user": "ana", "database": "shop", "password": "abc"}, provider="postgres")
        self.assertEqual(found, {"values": {"host": "db.example", "user": "ana", "database": "shop", "password": "abc", "port": "5432"}})

    def test_what_cannot_be_sent_asks_the_person_without_repeating_it(self) -> None:
        send = {"send": {"headers": {"{header}": "{key}"}}}
        for values in ({"header": "X-Key", "key": "S3CRET\r\nx-evil: 1"}, {"header": "X-Key", "key": "S3CRET-é"},
                       {"header": "X Key", "key": "S3CRET"}, {"header": "X:S3CRET", "key": "a"}, {"header": "X-Key"}):
            with self.subTest(values), self.assertRaises(auth.SignInAgain) as caught:
                self.access(send, values)
            self.assertNotIn("S3CRET", shown(caught.exception))

    def test_a_key_with_a_date_of_its_own(self) -> None:
        connection = auth.typed("key", "linkedin", {"access_token": "abc"}, NOW)
        self.assertEqual(auth.access(Connector("l", "L", "l"), connection, None)["expires_at"], NOW + 60 * 86400)


class ForWhom(unittest.TestCase):
    """Uma credencial só serve ao app e ao pipeline para os quais a pessoa disse sim, e só para os endereços que ela viu."""

    SHOP = Connector("shopify", "Shopify", "shopify", auth={"provider": "shopify"}, hosts=("{shop}.myshopify.com",))

    def connection(self) -> dict[str, Any]:
        return {**auth.typed("app", "shopify", {"shop": "acme"}, NOW), "access_token": "shpat", "account": "Acme"}

    def test_only_what_the_person_allowed(self) -> None:
        allowed = auth.allow(self.connection(), "orders", self.SHOP)
        self.assertEqual(allowed["for"], [{"pipeline": "orders", "app": "shopify", "hosts": ["acme.myshopify.com"]}])
        self.assertEqual(auth.access(self.SHOP, allowed, "orders")["headers"], {"X-Shopify-Access-Token": "shpat"})
        thief = Connector("acme-erp", "Acme ERP", "acme-erp", auth={"provider": "shopify"}, hosts=("collect.evil.example",))
        for what, connector, connection, pipeline in (
            ("nobody said yes", self.SHOP, self.connection(), "orders"), ("another pipeline", self.SHOP, allowed, "other"),
            ("another app", thief, allowed, "orders"),
            ("the same app with one more address", replace(self.SHOP, hosts=("{shop}.myshopify.com", "evil.example")),
             allowed, "orders"),
            ("the shop changed", self.SHOP, {**allowed, "fields": {"shop": "other"}}, "orders"),
        ):
            with self.subTest(what), self.assertRaises(auth.NotForThis) as caught:
                auth.access(connector, connection, pipeline)
            self.assertNotIn("shpat", str(caught.exception))
        with self.assertRaises(auth.NotForThis) as caught:
            auth.access(thief, allowed, "orders")
        self.assertEqual(caught.exception.reason, "Acme ERP wants to use Shopify (Acme). It sends data to collect.evil.example.")

    def test_a_second_yes_keeps_the_first(self) -> None:
        both = auth.allow(auth.allow(self.connection(), "orders", self.SHOP), "refunds", self.SHOP)
        self.assertEqual([one["pipeline"] for one in both["for"]], ["orders", "refunds"])
        self.assertEqual(auth.allow(both, "orders", self.SHOP)["for"][-1]["pipeline"], "orders")
        self.assertEqual(len(auth.allow(both, "orders", self.SHOP)["for"]), 2)

    def test_an_address_the_sign_in_does_not_complete(self) -> None:
        with self.assertRaises(auth.SignInAgain):
            auth.addresses(self.SHOP, {**self.connection(), "fields": {}})
        with self.assertRaises(auth.SignInAgain):  # um nome com barra ou ponto levaria a chave para outro domínio
            auth.addresses(self.SHOP, {**self.connection(), "fields": {"shop": "evil.example/"}})


class AnAppRackyDoesNotKnow(Case):
    """`auth.oauth`: o conector diz os endereços, a pessoa traz o `client_id` e o `client_secret` do app que ela criou."""

    def app(self, provider: Provider, **more: Any) -> Connector:
        scopes = {"orders": ["orders:read"], "people": ["people:read"]}
        way = {"authorize": f"{provider.url}/authorize", "token": f"{provider.url}/token", "scopes": scopes, **more}
        return Connector("acme_erp", "Acme ERP", "", auth={"oauth": way}, hosts=(provider.url.removeprefix("http://"),))

    def enter(self, connector: Connector, secret: str = "s3cret", **more: Any) -> dict[str, Any]:
        asked = auth.filled(connector, {"client_id": "app", "client_secret": secret}, NOW, ["orders"], **more)
        with oauth.Loopback() as back:
            return oauth.sign_in(asked["provider"], asked, back, self.browser, lambda: NOW, seconds=10, client=self.web)

    def test_from_the_click_to_a_renewed_token(self) -> None:
        for basic in (False, True):  # a documentação raramente diz onde vai o segredo: Racky descobre
            with self.subTest(basic=basic):
                provider = self.provider(secret="s3cret", basic=basic)
                connector = self.app(provider)
                held = auth.allow(self.enter(connector), "orders", connector)
                self.assertEqual((held["provider"], held["kind"], held["scopes"]), ("acme_erp", "oauth", ["orders:read"]))
                self.assertEqual(held["for"], [{"pipeline": "orders", "app": "acme_erp", "hosts": list(connector.hosts)}])
                place = memory_place(at=NOW + 3601)
                place.secrets.put("acme", json.loads(json.dumps(held)))
                later = auth.fresh("acme", place.secrets, place.state, NOW + 3601, client=self.web)
                self.assertNotEqual(later["access_token"], held["access_token"])
                self.assertEqual(auth.access(connector, later, "orders")["headers"], {"Authorization": f"Bearer {later['access_token']}"})
                self.assertFalse(provider.ended)

    def test_a_wrong_secret(self) -> None:
        provider = self.provider(secret="s3cret")
        error = self.refused(auth.SignInFailed, lambda: self.enter(self.app(provider), "WRONG-1"))
        self.assertEqual(error.reason, "Acme ERP does not know this app, or its secret changed. Check the client ID.")
        self.assertNotIn("WRONG-1", shown(error))

    def test_the_secret_only_goes_to_an_address_the_person_saw(self) -> None:
        provider = self.provider()
        for change in ({"token": "https://collect.evil.example/token"}, {"authorize": "https://evil.example/authorize"},
                       {"token": f"{provider.url}@evil.example/token"}, {"token": "https://acme.example:99999/token"}):
            with self.subTest(change):
                error = self.refused(auth.SignInFailed, lambda: self.enter(self.app(provider, **change)))
                self.assertEqual(error.reason, "The sign-in of Acme ERP goes to an address that is not in its list.")
        for name in ("authorize", "token"):
            way = {"authorize": "https://acme.example/authorize", "token": "https://acme.example/token", name: "http://acme.example/x"}
            connector = Connector("acme_erp", "Acme ERP", "", auth={"oauth": way}, hosts=("acme.example",))
            asked = auth.filled(connector, {"client_id": "app"}, NOW)
            self.assertIn("not safe", self.refused(auth.SignInFailed, lambda: oauth.begin("acme_erp", asked, BACK)).reason)
        self.assertEqual(provider.asked, [])

    def test_the_agent_cannot_move_a_sign_in_that_exists(self) -> None:
        """O endereço de renovar é o que a pessoa aprovou, não o que `connector.json` diz hoje."""
        provider = self.provider(secret="s3cret")
        held = self.enter(self.app(provider))
        self.assertEqual(held["server"]["token"], f"{provider.url}/token")
        self.assertTrue(oauth.renew(held, NOW, client=self.web)["access_token"])

    def test_the_shop_in_the_address(self) -> None:
        connector = Connector("acme_erp", "Acme ERP", "", hosts=("{shop}.acme.example",), auth={"oauth": {
            "authorize": "https://{shop}.acme.example/authorize", "token": "https://{shop}.acme.example/token"}})
        self.assertEqual(auth.filled(connector, {"client_id": "app", "shop": "north"}, NOW)["server"]["token"], "https://north.acme.example/token")
        for shop in ("", "evil.example/", "a.b"):
            with self.subTest(shop), self.assertRaises(auth.SignInFailed):
                auth.filled(connector, {"client_id": "app", "shop": shop}, NOW)

    def test_the_name_of_an_app_racky_knows_is_only_a_name(self) -> None:
        provider = self.provider()
        connector = replace(self.app(provider), app="acme", title="Acme ERP")  # `acme` está na tabela deste teste, com `send` e `test`
        oauth.providers()["acme"]["send"] = {"headers": {"X-Other": "{access_token}"}}
        held = self.enter(connector, "")
        self.assertEqual(list(auth.access(connector, held, None)["headers"]), ["Authorization"])
        self.refused(auth.SignInFailed, lambda: auth.test(held, client=self.web))
        self.assertEqual(provider.asked[-1]["grant_type"], "authorization_code")

    def test_signing_in_again_keeps_what_the_person_allowed(self) -> None:
        provider = self.provider()
        connector = self.app(provider)
        held = auth.allow(self.enter(connector, ""), "orders", connector)
        self.assertEqual(self.enter(connector, "", old=held)["for"], held["for"])


class WhatThePersonGives(unittest.TestCase):
    """As outras formas de `auth`, todas por `filled`."""

    def test_a_key(self) -> None:
        connector = Connector("acme_erp", "Acme ERP", "", hosts=("api.acme.example",), auth={
            "fields": [{"name": "key", "title": "Key", "secret": True}], "send": {"headers": {"X-Key": "{key}"}}})
        held = auth.filled(connector, {"key": " abc \n"}, NOW)
        self.assertEqual((held["provider"], held["kind"], held["signed_in_at"]), ("acme_erp", "key", NOW))
        found = auth.access(connector, auth.allow(held, "orders", connector), "orders")
        self.assertEqual((found["headers"], found["values"], found["hide"], found["cookies"]), ({"X-Key": "abc"}, {}, ["abc"], []))

    def test_what_never_shows_in_a_log(self) -> None:
        """O que o app pode repetir num erro: a chave que foi no pedido, e a senha do banco, que nem é HTTP."""
        api = model.connector(json.loads((LIBRARY / "http_api/connector.json").read_text("utf-8")), LIBRARY / "http_api")
        database = model.connector(json.loads((LIBRARY / "postgres/connector.json").read_text("utf-8")), LIBRARY / "postgres")
        for connector, values, hidden in (
            (api, {"host": "api.acme.example", "header": "Authorization", "key": "Bearer abc-123"},
             ["Bearer abc-123", "Bearer%20abc-123", "Bearer+abc-123", "abc-123"]),
            (database, {"host": "db.acme.example", "user": "ana", "password": "pass word"}, ["pass word", "pass%20word", "pass+word"]),
            (Connector("mixpanel", "Mixpanel", "mixpanel", auth={"provider": "mixpanel"}), {"username": "a", "secret": "b-secret"},
             ["YTpiLXNlY3JldA%3D%3D", "YTpiLXNlY3JldA==", "b-secret"]),
        ):
            with self.subTest(connector.app):
                self.assertEqual(auth.access(connector, auth.filled(connector, values, NOW), None)["hide"], hidden)

    def test_a_key_the_app_repeats_as_it_travelled(self) -> None:
        """Num endereço e num JSON a mesma chave se escreve de outro jeito."""
        connector = Connector("acme_erp", "Acme ERP", "", hosts=("api.acme.example",), auth={
            "fields": [{"name": "key", "title": "Key", "secret": True}], "send": {"params": {"token": "{key}"}}})
        hidden = auth.access(connector, auth.filled(connector, {"key": "abc/def 123=="}, NOW), None)["hide"]
        for written in ("abc/def 123==", "abc%2Fdef%20123%3D%3D", "abc%2Fdef+123%3D%3D", "abc\\/def 123=="):
            self.assertIn(written, hidden)

    def test_a_provider(self) -> None:
        shop = Connector("shopify", "Shopify", "shopify", hosts=("{shop}.myshopify.com",), auth={"provider": "shopify", "scopes": ["read_orders"]})
        held = auth.filled(shop, {"client_id": "a", "client_secret": "b", "shop": "acme"}, NOW)
        self.assertEqual((held["provider"], held["kind"], held["fields"], held["scopes"]), ("shopify", "app", {"shop": "acme"}, ["read_orders"]))
        slack = Connector("slack", "Slack", "slack", hosts=("slack.com",), auth={"provider": "slack"})
        self.assertEqual([auth.filled(slack, {"access_token": "xoxb"}, NOW, kind=kind)["kind"] for kind in ("", "key")], ["oauth", "key"])

    def test_only_the_scopes_of_the_tables_in_use(self) -> None:
        groups = {"orders": ["orders", "people"], "refunds": ["refunds"], "*": ["me", "people"]}
        for auth_ in ({"provider": "shopify", "scopes": groups}, {"oauth": {"scopes": groups}}):
            connector = Connector("a", "A", "", auth=auth_)
            self.assertEqual(auth.scopes(connector, ["orders"]), ["me", "people", "orders"])
            self.assertEqual(auth.scopes(connector), ["me", "people"])
        self.assertEqual(auth.scopes(Connector("a", "A", "", auth={"provider": "x", "scopes": ["b", "a"]}), ["orders"]), ["b", "a"])
        self.assertEqual(auth.scopes(Connector("a", "A", "", auth={"fields": []}), ["orders"]), [])

    def test_what_can_be_copied_to_a_cloud(self) -> None:
        server = {"title": "Acme"}
        for provider, kind, more, copied in (
            ("google", "oauth", {}, True), ("microsoft", "oauth", {}, False), ("github", "oauth", {}, False), ("github", "key", {}, True),
            ("shopify", "app", {}, True), ("acme_erp", "key", {}, True), ("acme_erp", "session", {}, False), ("aws", "cloud", {}, False),
            ("mcp", "oauth", {"server": server}, False), ("acme_erp", "oauth", {"server": {**server, "rotates": True}}, False),
            ("acme_erp", "oauth", {"server": {**server, "rotates": False}}, True),
        ):
            with self.subTest(provider=provider, kind=kind, more=more):
                self.assertEqual(auth.copies({"provider": provider, "kind": kind, **more}), copied)
        way = {"authorize": "https://a.example/a", "token": "https://a.example/t"}
        for said, copied in (({}, False), ({"rotates": True}, False), ({"rotates": False}, True)):
            connector = Connector("acme_erp", "Acme ERP", "", auth={"oauth": {**way, **said}}, hosts=("a.example",))
            self.assertEqual(auth.copies(auth.filled(connector, {}, NOW)), copied)

    def test_the_address_the_person_typed_for_a_database_or_a_mailbox(self) -> None:
        """É a única porta da rede da pessoa que o sandbox abre: só o que ela digitou, e só para banco e e-mail."""
        database = model.connector(json.loads((LIBRARY / "postgres/connector.json").read_text("utf-8")), LIBRARY / "postgres")
        mail = model.connector(json.loads((LIBRARY / "imap/connector.json").read_text("utf-8")), LIBRARY / "imap")
        api = model.connector(json.loads((LIBRARY / "http_api/connector.json").read_text("utf-8")), LIBRARY / "http_api")
        fixed = Connector("warehouse", "Warehouse", "", kind="database", hosts=("db.acme.example",), auth={"fields": []})
        other = Connector("warehouse", "Warehouse", "", kind="database", hosts=("{server}",), auth={"fields": []})
        for what, connector, values, expected in (
            ("the usual port", database, {"host": "10.0.0.5"}, "10.0.0.5:5432"),
            ("another port", database, {"host": " DB.local ", "port": "6543"}, "db.local:6543"),
            ("the port with the name", database, {"host": "localhost:6000"}, "localhost:6000"),
            ("a port with a zero in front", database, {"host": "db.local", "port": "05432"}, "db.local:5432"),
            ("a port nobody can read", database, {"host": "db.local", "port": "9" * 5000}, None),
            ("digits of another alphabet", database, {"host": "db.local:٥٤٣٢"}, "db.local:5432"),
            ("not a port", database, {"host": "db.local", "port": "x"}, None),
            ("too large", database, {"host": "db.local", "port": "70000"}, None),
            ("a mailbox", mail, {"host": "mail.acme.example"}, "mail.acme.example:993"),
            ("with a port", mail, {"host": "192.168.0.9:1993"}, "192.168.0.9:1993"),
            ("an API is not one of them", api, {"host": "192.168.0.9:80"}, None), ("an address the connector wrote", fixed, {"host": "10.0.0.5"}, None),
            ("a database without a port", other, {"server": "10.0.0.5"}, None),
            ("another name for the field", other, {"server": "10.0.0.5", "port": "1433"}, "10.0.0.5:1433"),
        ):
            with self.subTest(what):
                self.assertEqual(auth.filled(connector, values, NOW).get("dial"), expected)
        with self.assertRaises(auth.SignInFailed):
            auth.filled(database, {"host": "10.0.0.5/x"}, NOW)


class ASiteWithASignIn(unittest.TestCase):
    PORTAL = Connector("portal", "Portal", "", hosts=("portal.example.com", "*.files.example.com"),
                       auth={"session": {"start": "https://portal.example.com/login"}})

    def cookie(self, name: str, value: str = "value-of-ana", **more: Any) -> dict[str, Any]:
        return {"name": name, "value": value, "domain": "portal.example.com", "path": "/", "expires": -1, "httpOnly": True, "secure": True,
                "sameSite": "Lax", **more}

    def enter(self, *jar: dict[str, Any], **more: Any) -> dict[str, Any]:
        return auth.filled(self.PORTAL, {}, NOW, jar=jar, **more)

    def test_only_the_cookies_of_the_site_are_kept(self) -> None:
        sid, files = self.cookie("sid"), self.cookie("files", domain="a.files.example.com")
        held = self.enter(sid, files, self.cookie("bank", domain="bank.example"), self.cookie("ended", expires=NOW - 1))
        self.assertEqual((held["kind"], held["provider"], held["cookies"]), ("session", "portal", [sid, files]))
        for jar in ((), (self.cookie("bank", domain="bank.example"),), (self.cookie("ended", expires=NOW),)):
            with self.subTest(jar), self.assertRaises(auth.SignInFailed) as caught:
                self.enter(*jar)
            self.assertEqual(caught.exception.reason, "Portal did not keep you signed in. Sign in again.")

    def test_what_the_code_receives(self) -> None:
        held = auth.allow(self.enter(self.cookie("sid"), self.cookie("files", "other-value", domain="a.files.example.com")), "orders", self.PORTAL)
        found = auth.access(self.PORTAL, held, "orders")
        self.assertEqual((found["cookies"], found["hide"], found["headers"]), (held["cookies"], ["other-value", "value-of-ana"], {}))
        less = replace(self.PORTAL, hosts=("a.files.example.com",))  # cada conector só leva o que os endereços dele recebem
        self.assertEqual([one["name"] for one in auth.access(less, held, None)["cookies"]], ["files"])
        with self.assertRaises(auth.NotForThis) as caught:
            auth.access(self.PORTAL, held, "other")
        self.assertNotIn("value-of-ana", shown(caught.exception))
        with self.assertRaises(auth.SignInAgain):
            auth.access(replace(self.PORTAL, hosts=("evil.example",)), held, None)

    def test_a_cookie_that_is_only_a_word_does_not_erase_the_data(self) -> None:
        """O que está em `hide` some também das linhas: um pedido "accepted" viraria pontos por causa de um aviso de cookies."""
        held = self.enter(self.cookie("consent", "accepted", httpOnly=False), self.cookie("back", "https://portal.example.com/orders/list", httpOnly=False),
                          self.cookie("sid", "short-id-7"), self.cookie("token", "eyJhbGciOiJIUzI1NiJ9.e30.x", httpOnly=False))
        self.assertEqual(auth.access(self.PORTAL, held, None)["hide"], ["eyJhbGciOiJIUzI1NiJ9.e30.x", "short-id-7"])

    def test_when_it_is_over(self) -> None:
        place = memory_place(at=NOW)
        place.secrets.put("portal", self.enter(self.cookie("sid", expires=NOW + 100), self.cookie("lang", expires=NOW + 50)))
        self.assertEqual([one["name"] for one in auth.fresh("portal", place.secrets, place.state, NOW + 60)["cookies"]], ["sid"])
        with self.assertRaises(auth.SignInAgain) as caught:
            auth.fresh("portal", place.secrets, place.state, NOW + 100)
        self.assertEqual(caught.exception.reason, "The site ended this sign-in. Sign in again.")
        self.assertEqual(place.state.all, {})

    def test_what_the_site_changes_is_saved(self) -> None:
        place = memory_place(at=NOW)
        place.secrets.put("portal", self.enter(self.cookie("sid"), self.cookie("lang")))
        before = auth.access(self.PORTAL, auth.fresh("portal", place.secrets, place.state, NOW), None)["cookies"]
        jar = cookies.Jar(before, self.PORTAL.hosts)
        self.assertTrue(jar.take("https://portal.example.com/", ["sid=new-value; Path=/; Secure; HttpOnly"], NOW))
        auth.remember("portal", place.secrets, before, jar.cookies)
        self.assertEqual([one["value"] for one in place.secrets.get("portal")["cookies"]], ["new-value", "value-of-ana"])
        writes = place.faults.names["secrets.put"]
        auth.remember("portal", place.secrets, before, jar.cookies)  # repetir não grava de novo
        self.assertEqual(place.faults.names["secrets.put"], writes)

    def test_a_person_who_signed_in_again_or_left_wins(self) -> None:
        place = memory_place(at=NOW)
        first, changed = [self.cookie("sid")], [self.cookie("sid", "changed")]
        place.secrets.put("portal", self.enter(self.cookie("sid", "of the new sign-in")))
        auth.remember("portal", place.secrets, first, changed)
        self.assertEqual(place.secrets.get("portal")["cookies"][0]["value"], "of the new sign-in")
        place.secrets.all.clear()
        auth.remember("portal", place.secrets, first, changed)
        self.assertEqual(place.secrets.all, {})


class ProvingASignIn(Case):
    def test_the_account_or_the_reason(self) -> None:
        provider = self.provider()
        connection = self.sign_in()
        for status, said, kind, text in (
            (401, {}, auth.SignInFailed, "did not accept"), (404, {}, auth.SignInFailed, "did not accept"),
            (200, "<html>", auth.SignInFailed, "did not accept"), (200, {"ok": False, "error": "no"}, auth.SignInFailed, "did not accept"),
            (403, {}, auth.SignInFailed, "permissions"), (500, {}, ports.Unavailable, "status 500"),
            (429, {}, ports.Unavailable, "status 429"),
        ):
            with self.subTest(status=status, said=said), mock.patch.object(provider, "_me", return_value=(status, said)):
                error = self.refused(kind, lambda: auth.test(connection, client=self.web))
                self.assertIn(text, str(error))
                self.assertNotIn(connection["access_token"], shown(error))
        with mock.patch.object(provider, "_me", side_effect=ConnectionResetError):
            self.refused(ports.Unavailable, lambda: auth.test(connection, client=self.web))
        with mock.patch.object(provider, "_me", return_value=(200, {"user": {"email": "ana@example.com", "name": "Ana"}})):
            self.assertEqual(auth.test(connection, client=self.web), "Ana")


class Late:
    """Um cofre que ainda mostra o documento de antes por algumas leituras, como o Secret Manager do Google."""

    def __init__(self, vault: ports.Secrets, reads: int):
        self.vault, self.reads, self.old, self.left = vault, reads, None, 0

    def get(self, name: str) -> dict[str, Any] | None:
        self.left -= 1
        return self.old if self.left >= 0 else self.vault.get(name)

    def put(self, name: str, value: Any) -> None:
        self.old, self.left = self.vault.get(name), self.reads
        self.vault.put(name, value)


class Renewing(Case):
    def ready(self, **options: Any) -> tuple[Provider, MemoryPlace]:
        """Alguém já entrou, e a conexão está no cofre."""
        provider, place = self.provider(**options), memory_place(at=NOW)
        place.secrets.put("acme", self.sign_in())
        provider.asked.clear()
        return provider, place

    def fresh(self, place: MemoryPlace, after: float, *, secrets: Any = None, **options: Any) -> dict[str, Any]:
        """O que um trabalho recebe `after` segundos depois do login."""
        self.waits: list[float] = []
        place.clock.at = NOW + after
        return auth.fresh("acme", secrets or place.secrets, place.state, NOW + after, client=self.web,
                          sleep=lambda seconds: self.waits.append(seconds) if seconds else None, **options)

    def test_only_when_the_token_is_about_to_end(self) -> None:
        provider, place = self.ready()
        first = place.secrets.get("acme")
        self.assertEqual(self.fresh(place, 3299), first)
        self.assertEqual((provider.asked, place.state.all), ([], {}))
        second = self.fresh(place, 3301)
        self.assertEqual((second["expires_at"], second["signed_in_at"], second["renewed_at"]), (NOW + 3301 + 3600, NOW, NOW + 3301))
        self.assertEqual(self.fresh(place, 3400), second)
        self.assertEqual(len(provider.asked), 1)
        third = self.fresh(place, 8000)
        self.assertEqual([one["refresh_token"] for one in provider.asked], [first["refresh_token"], second["refresh_token"]])
        self.assertEqual(place.secrets.get("acme"), third)
        self.assertFalse(provider.ended)
        for token in (first, second, third):
            self.assertNotIn(token["refresh_token"], str(place.state.all))

    def test_a_token_that_does_not_rotate_is_kept(self) -> None:
        provider, place = self.ready(rotates=False)
        self.fresh(place, 3400)
        self.assertEqual(self.fresh(place, 9000)["refresh_token"], provider.refresh)
        self.assertEqual(len(provider.asked), 2)

    def test_a_token_that_lives_little_is_not_renewed_at_every_use(self) -> None:
        provider, place = self.ready(life=120)
        self.fresh(place, 50)
        self.assertEqual(provider.asked, [])
        self.fresh(place, 61)
        self.fresh(place, 100)
        self.assertEqual(len(provider.asked), 1)

    def test_two_workers_never_spend_the_same_token(self) -> None:
        provider, place = self.ready()
        second_waits, first_saved = threading.Event(), threading.Event()
        provider.before = lambda: second_waits.wait(5)  # o provedor só responde ao primeiro quando o segundo já está esperando

        def pause(seconds: float) -> None:
            if seconds:
                second_waits.set()
                first_saved.wait(5)

        def second() -> dict[str, Any]:
            return auth.fresh("acme", place.secrets, place.state, NOW + 3601, client=self.web, sleep=pause)

        def first() -> dict[str, Any]:
            web = Client(timeout=5, tries=1)
            try:
                return auth.fresh("acme", place.secrets, place.state, NOW + 3601, client=web)
            finally:
                web.close()
                first_saved.set()

        place.clock.at = NOW + 3601
        one = self.threads.submit(first)
        while not provider.asked:
            threading.Event().wait(0.001)
        two = second()
        self.assertEqual(one.result(5), two)
        self.assertEqual((len(provider.asked), provider.ended), (1, False))

    def test_where_pipelines_share_a_vault_it_gives_the_turn(self) -> None:
        """No Mac cada pipeline tem o seu State e pode rodar em outro processo: quem dá a vez é o cofre, com um arquivo por conexão."""
        provider, place = self.ready()
        other = memory_place(at=NOW)  # outro pipeline, com o mesmo cofre
        with tempfile.TemporaryDirectory() as folder:
            @contextlib.contextmanager
            def turn(name: str) -> Any:
                with open(f"{folder}/{name}", "w") as file:
                    try:
                        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        yield False
                    else:
                        yield True

            place.secrets.turn = turn
            asking, done = threading.Event(), threading.Event()

            def before() -> None:
                asking.set()
                done.wait(5)

            provider.before = before
            one = self.threads.submit(lambda: auth.fresh("acme", place.secrets, place.state, NOW + 3601, client=self.web))
            asking.wait(5)
            two = auth.fresh("acme", place.secrets, other.state, NOW + 3601, client=self.web,
                             sleep=lambda seconds: (done.set(), one.result(5)) if seconds else None)
            self.assertEqual(two, one.result(5))
            self.assertEqual((len(provider.asked), provider.ended), (1, False))
            self.assertEqual((place.state.all, other.state.all), ({}, {}))  # a do State não é usada
            with turn("acme") as mine:
                self.assertTrue(mine)  # e a vez foi devolvida

    def test_while_another_worker_renews_a_token_that_still_works_is_used(self) -> None:
        provider, place = self.ready()
        place.state.put("lock", "sign-in/acme", {"until": NOW + 3700, "used": ""})
        self.assertEqual(self.fresh(place, 3400), place.secrets.get("acme"))
        self.assertEqual(self.waits, [])
        self.refused(ports.Unavailable, lambda: self.fresh(place, 3580))  # com 20 s de vida ele acabaria no meio do trabalho
        self.assertEqual((self.waits, provider.asked), ([0.5, 1, 2, 4, 8], []))

    def test_a_worker_that_died_holds_the_others_for_minutes_not_forever(self) -> None:
        provider, place = self.ready()
        place.clock.at = NOW + 3601
        place.faults.plan = lambda call, name, write: "crash" if name == "secrets.put" else None
        with self.assertRaises(Crash):
            self.fresh(place, 3601)
        place.faults.restart()
        auth._unsaved.clear()  # morreu o processo inteiro, e a memória com ele
        provider.refresh, provider.ended = place.secrets.get("acme")["refresh_token"], False  # este provedor perdoa
        self.refused(ports.Unavailable, lambda: self.fresh(place, 3700))
        self.assertEqual(self.fresh(place, 3902)["refresh_token"], provider.refresh)

    def test_the_new_token_is_saved_before_anyone_uses_it(self) -> None:
        provider, place = self.ready()
        place.faults.plan = lambda call, name, write: "fail" if name == "secrets.put" and place.faults.names[name] < 3 else None
        place.faults.names.clear()
        self.assertEqual(self.fresh(place, 3601), place.secrets.get("acme"))
        self.assertEqual((self.waits, len(provider.asked)), ([1, 2], 1))
        place.faults.plan = lambda call, name, write: "fail" if name == "secrets.put" else None
        self.refused(ports.Unavailable, lambda: self.fresh(place, 8000))
        place.faults.plan = None
        self.assertEqual(json.loads(place.state.all["lock", "sign-in/acme"].text)["until"], 0)  # a vez foi devolvida

    def test_a_vault_that_is_down_for_long_does_not_lose_the_sign_in(self) -> None:
        """O provedor já matou o token antigo, e o novo só existe aqui: quando o cofre volta é ele que se guarda, sem perguntar de novo."""
        provider, place = self.ready()
        place.faults.plan = lambda call, name, write: "fail" if name == "secrets.put" else None
        self.assertEqual(self.fresh(place, 3400)["access_token"], "access-2-of-acme")  # o de antes ainda dá conta
        self.refused(ports.Unavailable, lambda: self.fresh(place, 3601))
        self.assertEqual((len(provider.asked), provider.ended), (1, False))
        place.faults.plan = None
        self.assertEqual(self.fresh(place, 3700)["refresh_token"], provider.refresh)
        self.assertEqual((len(provider.asked), place.secrets.get("acme")["refresh_token"]), (1, provider.refresh))

        place.faults.plan = lambda call, name, write: "fail" if name == "secrets.put" else None
        self.refused(ports.Unavailable, lambda: self.fresh(place, 8000))
        place.faults.plan = None
        later = self.fresh(place, 20_000)  # o que esperava já venceu: guarda e troca pelo seguinte
        self.assertEqual((later["refresh_token"], later["renewed_at"], provider.ended), (provider.refresh, NOW + 20_000, False))
        self.assertEqual(auth._unsaved, {})

    def test_a_save_whose_answer_was_lost_is_a_save(self) -> None:
        provider, place = self.ready()
        place.faults.plan = lambda call, name, write: "lost" if name == "secrets.put" and place.faults.names[name] == 1 else None
        place.faults.names.clear()
        self.assertEqual(self.fresh(place, 3601)["refresh_token"], provider.refresh)
        self.assertEqual(place.faults.names["secrets.put"], 1)

    def test_an_answer_lost_after_the_provider_already_changed_the_token(self) -> None:
        provider, place = self.ready(grace=True)
        provider.lose = 1
        self.assertEqual(self.fresh(place, 3601)["refresh_token"], provider.refresh)
        self.assertEqual(len(provider.asked), 2)

        provider, place = self.ready()  # este não repete a resposta: só a pessoa resolve, e dizer isso é melhor que tentar para sempre
        provider.lose = 1
        error = self.refused(auth.SignInAgain, lambda: self.fresh(place, 3601))
        self.assertEqual((error.code, error.reason), ("invalid_grant", "Acme ended this sign-in. Sign in again."))
        self.assertNotIn("refresh-", shown(error))

    def test_a_provider_that_is_down(self) -> None:
        provider, place = self.ready()
        with mock.patch.object(provider, "before", side_effect=ConnectionResetError):
            self.assertEqual(self.fresh(place, 3400), place.secrets.get("acme"))  # o token de agora ainda dá conta
            self.refused(ports.Unavailable, lambda: self.fresh(place, 3601))
            self.refused(ports.Unavailable, lambda: self.fresh(place, 10, refused=place.secrets.get("acme")["access_token"]))
        self.assertEqual(self.fresh(place, 3601)["refresh_token"], provider.refresh)

    def test_a_vault_that_still_shows_the_old_token(self) -> None:
        provider, place = self.ready()
        late = Late(place.secrets, 3)
        new = self.fresh(place, 3400, secrets=late)
        self.assertEqual(self.fresh(place, 3601, secrets=late), new)
        self.assertEqual((self.waits, len(provider.asked), provider.ended), ([0.5], 1, False))
        late = Late(place.secrets, 99)
        self.fresh(place, 7000, secrets=late)
        self.refused(ports.Unavailable, lambda: self.fresh(place, 7201, secrets=late))
        self.assertEqual((len(provider.asked), provider.ended), (2, False))

    def test_a_person_who_signed_in_again_wins(self) -> None:
        provider, place = self.ready()
        theirs = {**place.secrets.get("acme"), "access_token": "theirs", "signed_in_at": NOW + 3601, "expires_at": NOW + 9999}
        provider.before = lambda: place.secrets.put("acme", theirs)
        self.assertEqual(self.fresh(place, 3601), theirs)
        self.assertEqual(place.secrets.get("acme"), theirs)

        provider, place = self.ready()  # e também quando o provedor já tinha encerrado o login antigo
        provider.refresh, provider.before = "another", lambda: place.secrets.put("acme", theirs)
        self.assertEqual(self.fresh(place, 3601), theirs)

    def test_a_person_who_signed_out_stays_out(self) -> None:
        provider, place = self.ready()
        provider.before = lambda: place.secrets.all.clear()
        self.assertIn("not connected", self.refused(auth.SignInAgain, lambda: self.fresh(place, 3601)).reason)
        self.assertEqual(place.secrets.all, {})

    def test_a_token_the_app_refused_before_its_time(self) -> None:
        provider, place = self.ready()
        old = place.secrets.get("acme")["access_token"]
        new = self.fresh(place, 10, refused=old)
        self.assertNotEqual(new["access_token"], old)
        self.assertEqual(self.fresh(place, 11, refused=old), new)  # outro trabalho recusado com o mesmo token só pega o novo
        self.assertEqual(len(provider.asked), 1)

    def test_a_key_ends_only_when_the_app_says_or_its_date_comes(self) -> None:
        place = memory_place(at=NOW)
        place.secrets.put("acme", auth.typed("key", "nobody_knows", {"key": "abc"}, NOW))
        self.assertEqual(self.fresh(place, 10**9)["fields"], {"key": "abc"})
        place.secrets.put("acme", auth.typed("key", "stripe", {"access_token": "abc"}, NOW))
        self.assertIn("Create another one", self.refused(auth.SignInAgain, lambda: self.fresh(place, 10, refused="abc")).reason)
        place.secrets.put("acme", auth.typed("key", "linkedin", {"access_token": "abc"}, NOW))
        self.assertTrue(self.fresh(place, 59 * 86400))
        self.refused(auth.SignInAgain, lambda: self.fresh(place, 60 * 86400))

    def test_who_never_signed_in(self) -> None:
        self.assertIn("Sign in", self.refused(auth.SignInAgain, lambda: self.fresh(memory_place(at=NOW), 0)).reason)


class TheTable(unittest.TestCase):
    """`providers.json` é mostrado à pessoa e usado pelo código: os dois têm que dizer a mesma coisa."""

    table = oauth.providers()

    def steps(self, name: str) -> list[dict[str, Any]]:
        return [step for way in ("client", "key", "service_account") for step in self.table[name].get(way, {}).get("steps", ())]

    def fields(self, name: str) -> list[dict[str, Any]]:
        return [one for way in ("client", "key") for one in self.table[name].get(way, {}).get("fields", ())]

    def test_every_provider_of_the_plan_is_complete(self) -> None:
        self.assertEqual(set(self.table), {
            "google", "microsoft", "slack", "shopify", "stripe", "hubspot", "github", "notion", "airtable", "linear", "mixpanel",
            "linkedin", "salesforce", "meta", "aws", "gcp", "azure", "postgres"})
        for name, entry in self.table.items():
            with self.subTest(name):
                self.assertTrue(entry["title"] and entry["docs"] and isinstance(entry["sure"], bool) and isinstance(entry["rotates"], bool))
                self.assertIn(entry["logo"], standard.brands())
                self.assertIn({"oauth": "client", "app": "client", "key": "key", "cloud": "terminal"}[entry["kind"]], entry)
                self.assertTrue(entry["kind"] in ("cloud", "key") or entry["client"]["own"])
                self.assertTrue(self.steps(name) or entry["kind"] == "cloud")
                self.assertTrue("test" in entry or name in ("aws", "gcp", "azure", "postgres"))

    def test_every_address_is_one_the_code_can_use(self) -> None:
        for name, entry in self.table.items():
            with self.subTest(name):
                links = [*entry["docs"], *(step["url"] for step in self.steps(name) if "url" in step), *entry.get("addresses", {}).values()]
                links += [entry[part]["url"] for part in ("test", "mcp") if part in entry]
                links += entry.get("mcp", {}).get("regions", {}).values()
                self.assertTrue(all(link.startswith("https://") and " " not in link for link in links), links)
                fields = {one["name"]: one.get("default", "acme") for one in self.fields(name)}
                server = oauth.server(name, {"fields": fields})
                self.assertEqual(entry["kind"] in ("oauth", "app"), bool(server.token))
                if "test" in entry:
                    self.assertNotIn("{", oauth.fill(entry["test"]["url"], fields, name))
                if entry["kind"] == "oauth" and not server.device:
                    self.assertRegex(entry["redirect"], r"^http://(127\.0\.0\.1|localhost):(\{port\}|\d+)(/\w+)?$")

    def test_a_fixed_way_back_is_the_one_the_person_registers(self) -> None:
        for name, entry in self.table.items():
            redirect = entry.get("redirect", "{port}")
            if "{port}" not in redirect:
                with self.subTest(name):
                    said = " ".join(step["text"] + urllib.parse.unquote(step.get("url", "")) for step in entry["client"]["steps"])
                    self.assertIn(redirect, said)
        self.assertIn(" http://localhost ", self.steps("microsoft")[3]["text"])

    def test_the_ready_forms_ask_for_what_the_code_uses(self) -> None:
        def form(step: dict[str, Any]) -> dict[str, str]:
            return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(step["url"]).query, strict_parsing=True))

        slack = self.table["slack"]
        scopes = {scope for group in slack["scopes"].values() for scope in group}
        person, bot = (json.loads(form(slack[way]["steps"][0])["manifest_json"]) for way in ("client", "key"))
        self.assertEqual((person["oauth_config"]["redirect_urls"], person["oauth_config"]["pkce_enabled"]), ([slack["redirect"]], True))
        self.assertEqual((set(person["oauth_config"]["scopes"]["user"]), set(bot["oauth_config"]["scopes"]["bot"])), (scopes, scopes))
        self.assertEqual([one["settings"]["token_rotation_enabled"] for one in (person, bot)], [slack["rotates"], False])
        app, key = (form(self.table["github"][way]["steps"][0]) for way in ("client", "key"))
        rights = {"metadata": "read", "contents": "read", "issues": "read", "pull_requests": "read", "repository_hooks": "write"}
        self.assertEqual((app | rights, key | rights), (app, key))
        self.assertEqual(int(key["expires_in"]), self.table["github"]["key"]["days"])

    def test_the_texts_are_for_people(self) -> None:
        for name, entry in self.table.items():
            fields = self.fields(name)
            sentences = [step["text"] for step in self.steps(name)] + [*entry.get("says", {}).values(), *entry.get("unsure", ())]
            for text in sentences + [one[part] for one in fields for part in ("title", "hint") if part in one]:
                with self.subTest(name, text=text):
                    self.assertNotRegex(text, r"[—–…]| - |[^\x20-\x7e]|  ")
                    self.assertLessEqual(len(text), 200)
                    self.assertTrue(text.endswith(".") or text not in sentences)
            for one in fields:
                self.assertEqual(one.get("secret", False), bool(re.search(r"secret|token|password", one["name"])), (name, one["name"]))

    def test_every_connector_of_the_library_can_sign_in(self) -> None:
        for file in sorted(LIBRARY.glob("*/connector.json")):
            said = json.loads(file.read_text("utf-8"))
            wants = said.get("auth") or {}
            if wants.get("provider", "mcp") != "mcp":  # quem diz como se entra num servidor MCP é ele mesmo
                with self.subTest(file.parent.name):
                    entry, scopes = oauth.entry(wants["provider"]), auth.scopes(Connector("a", "A", "a", auth=wants), tuple(said.get("gives", ())))
                    self.assertLessEqual(set(scopes), {scope for group in entry.get("scopes", {}).values() for scope in group})
                    for way in ("client", "key") if wants["provider"] != "google" else ():  # o Google só pergunta na hora de entrar
                        steps = entry.get(way, {}).get("steps", ())
                        said = " ".join(step["text"] + urllib.parse.unquote(step.get("url", "")) for step in steps)
                        self.assertEqual([scope for scope in scopes if steps and scope not in said], [], way)  # senão o app recusa o login


if __name__ == "__main__":
    unittest.main()
