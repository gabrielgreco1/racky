"""Os cookies de um site em que a pessoa entrou: para onde vão, por quanto tempo, e o que cada resposta muda."""

from __future__ import annotations

import json
import unittest
from typing import Any

from racky import http
from racky.connect.cookies import Jar, live, merge, reaching, within
from tests.helpers import FakeServer

NOW = 1_790_000_000.0
DAY = 86400
SITE = "https://portal.example.com/orders/list?page=2"


def cookie(name: str, value: str = "1", **more: Any) -> dict[str, Any]:
    """Como o Playwright guarda."""
    return {"name": name, "value": value, "domain": "portal.example.com", "path": "/", "expires": -1, "httpOnly": False, "secure": False,
            "sameSite": "Lax", **more}


class Sending(unittest.TestCase):
    def test_which_cookies_go_in_a_request(self) -> None:
        hosts = ("portal.example.com", "api.example.com", "192.0.2.7")
        for what, one, url, goes in (
            ("the site itself", {}, SITE, True),
            ("only that host", {}, "https://api.example.com/", False),
            ("the whole domain", {"domain": ".example.com"}, "https://api.example.com/", True),
            ("a domain that only ends the same", {"domain": ".ample.com"}, SITE, False),
            ("a parent without the dot", {"domain": "example.com"}, SITE, False),
            ("capitals", {"domain": ".Example.com"}, "https://API.example.com/", True),
            ("part of a number is not a domain", {"domain": ".0.2.7"}, "https://192.0.2.7/", False),
            ("the same number", {"domain": "192.0.2.7"}, "https://192.0.2.7/", True),
            ("the folder", {"path": "/orders"}, SITE, True), ("the folder with a slash", {"path": "/orders/"}, SITE, True),
            ("the exact page", {"path": "/orders/list"}, SITE, True), ("another folder", {"path": "/order"}, SITE, False),
            ("a folder below", {"path": "/orders/list/2"}, SITE, False), ("no path in the address", {}, "https://portal.example.com", True),
            ("secure and encrypted", {"secure": True}, SITE, True), ("secure and open", {"secure": True}, SITE.replace("https", "http"), False),
            ("still good", {"expires": NOW + 1}, SITE, True), ("just ended", {"expires": NOW}, SITE, False),
            ("would break the header", {"value": "a\r\nx-evil: 1"}, SITE, False), ("two in one", {"value": "a; admin=1"}, SITE, False),
        ):
            with self.subTest(what):
                self.assertEqual(Jar([cookie("sid", **one)], hosts).header(url, NOW), "sid=" + one.get("value", "1") if goes else "")

    def test_never_to_an_address_that_is_not_in_the_list(self) -> None:
        everywhere = [cookie("sid", domain=".example.com")]
        for hosts, url, goes in (
            (["portal.example.com"], "https://evil.example.com/", False), ([], SITE, False), (["*.example.com"], SITE, True),
            (["*.example.com"], "https://example.com/", False), (["portal.example.com:8443"], SITE, False),
            (["portal.example.com:8443"], "https://portal.example.com:8443/", True), (["portal.example.com"], "https://portal.example.com:8443/", True),
            (["portal.example.com"], "https://portal.example.com:99999/", False),
            (["portal.example.com"], "https://portal.example.com@evil.example.com/", False),
        ):
            with self.subTest(hosts=hosts, url=url):
                jar = Jar(everywhere, hosts)
                self.assertEqual((jar.header(url, NOW), within(url, hosts)), ("sid=1" if goes else "", goes))
                self.assertEqual(jar.take(url, ["new=1"], NOW), goes)

    def test_the_order(self) -> None:
        jar = Jar([cookie("old"), cookie("new"), cookie("deep", path="/orders"), cookie("old", "2", path="/orders/list")], ["portal.example.com"])
        self.assertEqual(jar.header(SITE, NOW), "old=2; deep=1; old=1; new=1")


class Taking(unittest.TestCase):
    def take(self, *lines: str, url: str = SITE, start: Any = (), now: float = NOW) -> tuple[bool, list[dict[str, Any]]]:
        jar = Jar(start, ["*.example.com", "example.com", "192.0.2.7"])
        return jar.take(url, lines, now), jar.cookies

    def test_what_a_site_can_write(self) -> None:
        for line, expected in (
            ("sid=abc", {"path": "/orders"}),  # sem `Path`, vale a pasta da página
            ("sid=abc; Path=/; Secure; HttpOnly; SameSite=Strict", {"secure": True, "httpOnly": True, "sameSite": "Strict"}),
            ("  sid = abc ;path=/;SAMESITE=none", {"sameSite": "None"}), ("sid=abc; Path=here", {"path": "/orders"}),
            ("sid=abc; path=/; Domain=example.com", {"domain": ".example.com"}), ("sid=abc; path=/; Domain=.Example.COM", {"domain": ".example.com"}),
            ("sid=abc; path=/; Domain=", {}), ("sid=abc; path=/; Max-Age=60", {"expires": NOW + 60}),
            ("sid=abc; path=/; Expires=Fri, 25 Sep 2026 00:00:00 GMT", {"expires": 1790294400}),
            ("sid=abc; path=/; Expires=Friday, 25-Sep-26 00:00:00 GMT", {"expires": 1790294400}),
            ("sid=abc; path=/; Expires=Fri, 25 Sep 2026 00:00:00 GMT; Max-Age=60", {"expires": NOW + 60}),
            ("sid=abc; path=/; Max-Age=soon; Expires=later", {}), ("sid=abc; path=/; Max-Age=999999999999", {"expires": NOW + 400 * DAY}),
            ("sid=abc; path=/; Expires=Fri, 31 Dec 9999 23:59:59 GMT", {"expires": NOW + 400 * DAY}),
        ):
            with self.subTest(line):
                self.assertEqual(self.take(line), (True, [cookie("sid", "abc", **expected)]))
        self.assertEqual(self.take("a=b=c; path=/")[1], [cookie("a", "b=c")])
        self.assertEqual(self.take("sid=1", url="https://portal.example.com")[1], [cookie("sid")])

    def test_what_a_site_cannot_write(self) -> None:
        for line, url in (
            ("sid", SITE), ("=abc", SITE), ("", SITE), ("sid=a\x00b", SITE), ("sid=" + "x" * 4100, SITE),
            ("sid=1; Domain=other.example.com", SITE), ("sid=1; Domain=evil.example", SITE), ("sid=1; Domain=com", SITE),
            ("sid=1; Domain=sub.portal.example.com", SITE), ("sid=1; Domain=0.2.7", "https://192.0.2.7/"),
            ("sid=1; Secure", "http://portal.example.com/"), ("sid=1; Max-Age=0", SITE), ("sid=1; Expires=Mon, 01 Jan 1601 00:00:00 GMT", SITE),
        ):
            with self.subTest(line[:60]):
                self.assertEqual(self.take(line, url=url), (False, []))

    def test_a_change_replaces_and_a_past_date_deletes(self) -> None:
        start = [cookie("sid", "old", secure=True), cookie("lang", "pt")]
        self.assertEqual(self.take("sid=new; Path=/; Secure", start=start), (True, [cookie("sid", "new", secure=True), start[1]]))
        self.assertEqual(self.take("sid=new; Path=/orders", start=start)[1], [*start, cookie("sid", "new", path="/orders")])
        for gone in ("Max-Age=0", "Max-Age=-5", "Expires=Thu, 01 Jan 1970 00:00:00 GMT", "Expires=Mon, 01 Jan 1601 00:00:00 GMT"):
            with self.subTest(gone):
                self.assertEqual(self.take(f"sid=; Path=/; {gone}", start=start), (True, [start[1]]))
        self.assertEqual(self.take("sid=evil; Path=/", start=start, url="http://portal.example.com/"), (False, start))  # quem está no caminho não troca
        self.assertEqual(self.take("sid=old; Path=/; Secure", "lang=pt; Path=/", start=start), (False, start))

    def test_dates_as_sites_write_them(self) -> None:
        """RFC 6265, 5.1.1. Uma data que não se entende vira "sem prazo", e um cookie que o site apagou continuaria indo."""
        for text, expected in (
            ("Fri, 25-Sep-2026 00:00:00", 1790294400), ("Fri, 25 Sep 2026 00:00:00 +0300", 1790294400), ("Sep 25 00:00:00 2026", 1790294400),
            ("Fri Sep 25 2026 00:00:00 GMT-0300 (BRT)", 1790294400), ("25/sep/26 0:0:0", 1790294400), ("Thu, 01-Jan-70 00:00:01", None),
            ("Thu, 01-Jan-1970 00:00:00", None), ("Mon, 01-Jan-0001 00:00:00 GMT", None), ("Wed, 30 Feb 2027 00:00:00 GMT", -1),
            ("Fri, 25 Sep 2026 25:00:00 GMT", -1), ("Fri, 25 Sep 2026", -1), ("0", -1), ("²5 Sep 2026 00:00:00", -1), ("9" * 5000, -1),
        ):
            with self.subTest(text[:40]):
                changed, kept = self.take(f"sid=x; Path=/; Expires={text}", start=[cookie("sid")])
                self.assertEqual((changed, kept), (True, [] if expected is None else [cookie("sid", "x", expires=expected)]))

    def test_a_site_does_not_write_for_a_whole_country(self) -> None:
        for host, domain, goes in (("shop.co.uk", "co.uk", False), ("shop.com.br", ".com.br", False), ("portal.gov.br", "gov.br", False),
                                   ("a.shop.co.uk", "shop.co.uk", True), ("login.co.example", "co.example", True)):
            with self.subTest(host=host, domain=domain):
                jar = Jar([], [host, f"other.{domain.removeprefix('.')}"])
                self.assertEqual(jar.take(f"https://{host}/", [f"sid=1; Domain={domain}"], NOW), goes)

    def test_without_encryption_nobody_puts_a_cookie_in_front_of_a_secure_one(self) -> None:
        """Quem está no caminho escreveria `sid` numa pasta mais funda, e o dele iria na frente do cookie de verdade."""
        start, open = [cookie("sid", "ours", secure=True)], "http://portal.example.com/orders/"
        for line in ("sid=theirs; Path=/orders", "sid=theirs; Domain=example.com; Path=/"):
            with self.subTest(line):
                self.assertEqual(self.take(line, start=start, url=open), (False, start))
        self.assertTrue(self.take("lang=pt; Path=/orders", start=start, url=open)[0])
        self.assertTrue(self.take("sid=2; Path=/orders", start=start)[0])

    def test_a_site_that_never_stops_inventing_cookies(self) -> None:
        """O cofre recusa um documento com mais de 64 KB, e aí o login inteiro deixaria de ser guardado."""
        jar = Jar([cookie("sid", "old")], ["portal.example.com"])
        for at in range(2_000):
            jar.take(SITE, [f"visit-{at}={'x' * 100}; Path=/"], NOW)
        self.assertLess(len(json.dumps(jar.cookies)), 60_000)
        self.assertGreater(len(jar.cookies), 100)
        self.assertTrue(jar.take(SITE, ["sid=new; Path=/"], NOW))
        self.assertIn("sid=new", jar.header(SITE, NOW))

    def test_a_date_that_only_moves_is_not_saved_every_minute(self) -> None:
        """Um site que renova o prazo a cada resposta: guarda de vez em quando, e o que está guardado nunca vence antes da hora."""
        saved = [cookie("sid", expires=NOW + 3600)]
        writes = 0
        for minute in range(1, 24 * 60):
            now = NOW + 60 * minute
            jar = Jar(json.loads(json.dumps(saved)), ["portal.example.com"])
            self.assertEqual(jar.header(SITE, now), "sid=1")
            if jar.take(SITE, ["sid=1; Path=/; Max-Age=3600"], now):
                saved, writes = jar.cookies, writes + 1
        self.assertLess(writes, 24 * 10)
        self.assertGreater(writes, 24)
        self.assertEqual(self.take("sid=1; Path=/; Max-Age=3000", start=[cookie("sid", expires=NOW + 3600)])[1][0]["expires"], NOW + 3000)

    def test_letters_that_are_not_ascii_go_back_as_they_came(self) -> None:
        written = {"set-cookie": "nome=São João".encode().decode("latin-1")}
        with FakeServer(lambda seen: (200, seen.headers.get("cookie", "").encode("latin-1"), written)) as server:
            host = server.url.removeprefix("http://")
            web, jar = http.Client(timeout=5, tries=1), Jar([], [host])
            self.addCleanup(web.close)
            self.assertTrue(jar.take(server.url, web.get(server.url).cookies, NOW))
            self.assertEqual(jar.cookies[0]["value"], "São João")
            self.assertEqual(web.get(server.url, headers={"cookie": jar.header(server.url, NOW)}).body.decode(), "nome=São João")

    def test_two_cookies_in_one_answer(self) -> None:
        answer = {"set-cookie": "a=1; Expires=Fri, 25 Sep 2026 00:00:00 GMT"}
        with FakeServer(lambda seen: (200, "", answer)) as server:
            web = http.Client(timeout=5, tries=1)
            self.addCleanup(web.close)
            jar = Jar([], [server.url.removeprefix("http://")])
            jar.take(server.url, [*web.get(server.url).cookies, "b=2"], NOW)
            self.assertEqual(jar.header(server.url, NOW), "a=1; b=2")


class Keeping(unittest.TestCase):
    def test_only_what_the_addresses_can_receive(self) -> None:
        for hosts, domain, goes in (
            (["portal.example.com"], "portal.example.com", True), (["portal.example.com:8443"], "portal.example.com", True),
            (["portal.example.com"], ".example.com", True), (["portal.example.com"], "example.com", False),
            (["portal.example.com"], ".other.example.com", False), (["*.example.com"], "a.example.com", True), (["*.example.com"], ".a.example.com", True),
            (["*.example.com"], ".example.com", True), (["*.example.com"], "example.com", False), (["*.shop.example.com"], ".example.com", True),
            (["*.example.com"], "example.org", False), ([], ".example.com", False),
        ):
            with self.subTest(hosts=hosts, domain=domain):
                one = cookie("sid", domain=domain, path="/deep/down", secure=True)
                self.assertEqual(reaching([one], hosts), [one] if goes else [])
        self.assertEqual(live([cookie("a"), cookie("b", expires=NOW), cookie("c", expires=NOW + 1)], NOW), [cookie("a"), cookie("c", expires=NOW + 1)])

    def test_a_job_only_saves_what_it_changed(self) -> None:
        before = [cookie("sid", "1"), cookie("lang", "pt"), cookie("gone")]
        after = [cookie("sid", "2"), cookie("lang", "pt"), cookie("new")]
        elsewhere = cookie("other", domain="sso.example.com")
        self.assertEqual(merge([*before, elsewhere], before, after), [cookie("sid", "2"), cookie("lang", "pt"), elsewhere, cookie("new")])
        entered = [cookie("sid", "of a new sign-in"), cookie("lang", "en"), cookie("new", "9")]
        self.assertEqual(merge(entered, before, after), entered)  # a pessoa entrou de novo enquanto o trabalho rodava
        self.assertEqual(merge([], before, after), [cookie("new")])
        self.assertEqual(merge(before, before, before), before)


if __name__ == "__main__":
    unittest.main()
