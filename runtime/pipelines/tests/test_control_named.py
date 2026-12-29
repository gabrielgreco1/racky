"""Os sites citados no pedido: quem é reconhecido, o logo que o próprio site publica, e a tela antes de qualquer desenho."""

from __future__ import annotations

import base64
import struct
import unittest
import zlib
from unittest import mock

from racky.control import apps, icons, look, named
from racky.control.apps import Apps
from racky.control.server import Problem
from racky.control.store import Link
from racky.control.views import agent, pipeline as page, shapes
from tests import looks
from tests.helpers_control import house, pipeline


def png(dots: list[tuple[int, int, int, int]], wide: int = 16) -> bytes:
    rows = b"".join(b"\0" + b"".join(bytes(dot) for dot in dots[at:at + wide]) for at in range(0, len(dots), wide))

    def part(name: bytes, inside: bytes) -> bytes:
        return struct.pack(">I", len(inside)) + name + inside + struct.pack(">I", zlib.crc32(name + inside))
    return icons.PNG + part(b"IHDR", struct.pack(">IIBBBBB", wide, len(dots) // wide, 8, 6, 0, 0, 0)) + part(b"IDAT", zlib.compress(rows)) + part(b"IEND", b"")


RED, BLACK, CLEAR = (200, 20, 20, 255), (0, 0, 0, 255), (0, 0, 0, 0)
LOGO = png([RED] * 256)
PAGE = b'<!doctype html><head><link rel="mask-icon" href="/mask.svg"><link rel="icon" sizes="32x32" href="/small.png"><link rel="apple-touch-icon" href="https://cdn.example/touch.png">'


def names(asked: str) -> list[str]:
    return [one.app for one in named.find(asked)]


class FindTest(unittest.TestCase):
    def test_the_request_that_started_this(self) -> None:
        found = named.find("Quero uma pipeline para extrair notícias do G1 e da Folha de São Paulo todos os dias de 1 em 1 hora")
        self.assertEqual([(one.app, one.title, one.docs[0]) for one in found],
                         [("g1", "G1", "https://g1.globo.com"), ("folha", "Folha de S.Paulo", "https://www.folha.uol.com.br")])
        self.assertEqual(found[1].short, "Folha")
        self.assertEqual([app for app, (title, _, _) in named.sites().items() if "…" in named.short(app, title)], [])

    def test_names_addresses_and_ready_apps_in_the_order_they_were_said(self) -> None:
        self.assertEqual(names("prices from https://www.kabum.com.br/ofertas, loja.acme.com.br and Amazon"), ["kabum", "acme", "amazon"])
        self.assertEqual(names("CNN Brasil and CNN"), ["cnn_brasil", "cnn"])
        self.assertEqual(names("orders from Shopify and Stripe"), ["shopify", "stripe"])
        self.assertEqual(names("the FOLHA DE S. PAULO, folha and folha.uol.com.br"), ["folha"])

    def test_what_is_not_a_source_is_not_guessed(self) -> None:
        for asked in ("send it to Slack and Google Sheets", "save in precos.csv and send to ana@acme.com", "veja o valor de cada exame no terra", "", "steps/clean.py",
                      "tell me by Gmail"):
            self.assertEqual(names(asked), [], asked)

    def test_every_name_of_the_list_leads_to_its_own_site(self) -> None:
        for app, (title, host, said) in named.sites().items():
            self.assertRegex(app, named.NAME)
            self.assertEqual(named.of(host), (app, title))
            for one in said:
                self.assertEqual(names(f"news of {one} every day"), [app], one)


class IconTest(unittest.TestCase):
    def test_the_best_one_the_page_declares_comes_first(self) -> None:
        self.assertEqual(icons.links(PAGE, "https://acme.example/a/b"), ["https://cdn.example/touch.png", "https://acme.example/small.png",
                                                                         "https://acme.example/apple-touch-icon.png", "https://acme.example/favicon.ico"])
        drawn = icons.links(b'<link rel="shortcut icon" href="f.ico"><link rel=icon type="image/svg+xml" href=l.svg><base href="/x/">', "https://acme.example")
        self.assertEqual(drawn[:2], ["https://acme.example/x/l.svg", "https://acme.example/x/f.ico"])

    def test_an_old_ico_becomes_a_png(self) -> None:
        dots = b"".join(struct.pack("<BBBB", 20, 20, 200, 255) for _ in range(4))
        body = struct.pack("<IiiHHIIiiII", 40, 2, 4, 1, 32, 0, 0, 0, 0, 0, 0) + dots + b"\0" * 8
        made = icons.from_ico(struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", 2, 2, 0, 0, 1, 32, len(body), 22) + body)
        self.assertEqual(struct.unpack_from(">II", made, 16), (2, 2))
        self.assertFalse(icons.fades(made))
        for bad in (b"", b"\0\0\1\0", b"\0\0\1\0\1\0" + b"\xff" * 16, LOGO):
            self.assertIsNone(icons.from_ico(bad))

    def test_black_on_nothing_fades_on_a_dark_screen(self) -> None:
        self.assertTrue(icons.fades(png([BLACK, CLEAR] * 128)))
        for seen in (png([RED, CLEAR] * 128), png([BLACK] * 256), LOGO, b"", icons.PNG + b"x" * 40):
            self.assertFalse(icons.fades(seen))


class ScreenTest(unittest.TestCase):
    def setUp(self) -> None:
        self.parts = house(self, apps=Apps)
        self.apps: Apps = self.parts.apps
        self.root = pipeline(self.parts, files={})
        self.shelf = self.parts.store.of("daily-orders")

    def bring(self, those: list, answers: dict[str, bytes]) -> None:
        def get(host, parts, patience=0):
            if (data := answers.get(f"{host}{parts.path}")) is None:
                raise Problem("not there")
            return data
        with mock.patch.object(apps, "_get", side_effect=get):
            self.apps.found("daily-orders", those)
            for one in those:
                if job := self.parts.jobs.get(f"named:daily-orders:{one.app}"):
                    self.assertTrue(job.wait(5))

    def test_the_logo_comes_from_the_icon_that_the_page_points_to(self) -> None:
        self.bring(named.find("g1.globo.com"), {"g1.globo.com": PAGE, "cdn.example/touch.png": LOGO})
        one, = named.kept(self.shelf)
        self.assertEqual((one.logo, named.mark("daily-orders", one, {})), ("logo.png", {"logo": "@daily-orders/g1"}))
        self.assertIn(base64.b64encode(LOGO), self.apps.logo("@daily-orders/g1", True))

    def test_a_site_that_gives_none_keeps_its_letters(self) -> None:
        self.bring(named.find("folha"), {})
        self.assertEqual(named.mark("daily-orders", named.kept(self.shelf)[0], {}), {"letters": "FD"})

    def test_a_dark_logo_gets_a_white_card(self) -> None:
        self.bring(named.find("g1"), {"g1.globo.com": PAGE, "cdn.example/touch.png": png([BLACK, CLEAR] * 128)})
        self.assertIn(b'fill="#fff"', self.apps.logo("@daily-orders/g1", True))
        self.assertNotIn(b'fill="#fff"', self.apps.logo("@daily-orders/g1", False))

    def test_the_connector_of_that_site_is_born_with_the_logo(self) -> None:
        self.bring(named.find("g1"), {"g1.globo.com": PAGE, "cdn.example/touch.png": LOGO})
        self.apps.make("daily-orders", "g1_news", "https://g1.globo.com/ultimas-noticias/")
        mine = self.apps._mine("daily-orders")["g1_news"]
        self.assertEqual((mine.logo, mine.title, (mine.folder / "logo.png").read_bytes()), ("logo.png", "G1", LOGO))
        self.assertEqual(len(named.kept(self.shelf)), 1)

    def test_what_was_kept_by_hand_with_a_bad_name_is_left_out(self) -> None:
        self.shelf.write("named.json", [{"app": "../../x", "title": "x", "site": "https://x.example"}, 3, {"app": "nothing"}, {"app": "shopify"}])
        self.assertEqual([one.app for one in named.kept(self.shelf)], ["shopify"])
        self.shelf.write("named.json", {"app": "g1"})
        self.assertEqual(named.kept(self.shelf), ())


LINK = Link("/nowhere", asked="News of G1 and Folha every hour.", session="s-1")


class BeforeTheDrawingTest(unittest.TestCase):
    ASKED = "News of G1 and Folha every hour."

    def look(self, state: str = "working", **more) -> look.Look:
        return looks.empty(link=LINK, named=tuple(named.find(self.ASKED)), talk=(),
                           session={"state": state, "text": "", "said": "", "session": "s-1"}, **more)

    def test_the_sites_and_the_agent_are_there_at_once(self) -> None:
        doc = page.document(self.look(), "steps")
        self.assertEqual(shapes.wrong("pipeline", {"rev": 1, **doc}), [])
        boxes = {one["id"]: one for one in doc["canvas"]["nodes"]}
        self.assertEqual([(boxes[id]["shape"], boxes[id]["state"], boxes[id]["title"]) for id in ("g1", "folha")],
                         [("tile", "building", "G1"), ("tile", "building", "Folha de S.Paulo")])
        self.assertEqual((boxes["reader"]["title"], boxes["reader"]["text"]), ("Claude Code", "Reading your request"))
        self.assertEqual(doc["badge"]["text"], "Being built")
        self.assertNotIn("events", doc["strip"]["count"])

    def test_the_request_opens_the_conversation(self) -> None:
        self.assertEqual([(one["kind"], one["text"]) for one in agent.document(self.look("starting"))["messages"]], [("user", self.ASKED)])
        again = looks.empty(link=LINK, talk=({"id": "1", "who": "user", "text": self.ASKED, "at": 5},))
        self.assertEqual(len(agent.document(again)["messages"]), 1)
