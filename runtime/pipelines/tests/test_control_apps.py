"""Os apps nas telas e no terminal, o logo que só entra pelo Racky, e a pasta de um conector que nasce e sai."""

from __future__ import annotations

import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from racky import model
from racky.connect import standard
from racky.control import apps, look
from racky.control.apps import Apps
from racky.control.server import Problem
from racky.control.views import shapes
from racky.places.base import Account, SignInNeeded
from tests.helpers_control import house, pipeline

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><path d="M0 0h10v10z"/></svg>'
PNG = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 64, 32) + b"\x08\x06\x00\x00\x00" + b"\x00" * 8 + b"IEND\xaeB`\x82"
ACME = {"racky": 1, "app": "acme", "title": "Acme", "about": "Shipments of Acme.", "hosts": ["api.acme.example"], "docs": ["https://docs.acme.example/api"],
        "asks": {"every": "1h"},
        "gives": {"shipments": {"key": ["id"], "fields": {"id": {"type": "id", "needed": True}}}}}
SLACK = {"id": "slack-acme", "provider": "slack", "app": "slack", "account": "Acme", "scopes": ["chat:write"], "at": 1, "for": [], "places": ["mac"]}
FROM = "https://www.acme.example/brand/logo.svg"


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.parts = house(self, apps=Apps)
        self.apps: Apps = self.parts.apps
        self.root = pipeline(self.parts, files={"connectors/acme/connector.json": ACME, "connectors/acme/connector.py": "def test(ctx):\n    return {}\n"})

    def about(self) -> dict:
        return json.loads((self.root / "connectors/acme/connector.json").read_text("utf-8"))

    def refuses(self, part: str, do, *args) -> None:
        with self.assertRaises(Problem) as caught:
            do(*args)
        self.assertIn(part, str(caught.exception))


class ScreensTest(Case):
    def test_every_document_is_what_the_screens_expect(self) -> None:
        self.parts.connections.saved.return_value = [SLACK]
        for kind, doc in (("library", {"rev": 1, **self.apps.library()}), ("add", self.apps.add("daily-orders", "source", "", "")), ("add",
            self.apps.add("daily-orders", "source", "", "acme erp")),
                          ("add", self.apps.add("daily-orders", "step", "checks", "")), ("new", self.apps.new())):
            self.assertEqual(shapes.wrong(kind, doc), [], kind)

    def test_the_library_has_all_and_the_ones_written_here_apart(self) -> None:
        doc = self.apps.library()
        self.assertEqual({one["id"] for one in doc["items"]}, {file.parent.name for file in model.LIBRARY.glob("*/connector.json")})
        self.assertEqual([one["id"] for one in doc["yours"]], ["@daily-orders/acme"])
        self.assertEqual(doc["yours"][0]["mark"], {"letters": "AC"})
        (self.root / "connectors/acme/connector.json").write_text(json.dumps(ACME | {"title": "Acme ERP"}))
        self.assertEqual(self.apps.library()["yours"][0]["mark"], {"letters": "AE"}, "the same letters as in the drawing")

    def test_a_search_finds_or_offers_to_build(self) -> None:
        found = self.apps.add("daily-orders", "source", "", "shopify")
        self.assertEqual(([one["id"] for one in found["items"]], found["ask"]), (["shopify"], None))
        self.assertEqual(self.apps.add("daily-orders", "source", "", "acme erp")["ask"]["action"]["args"], {"name": "acme erp"})
        self.refuses("Choose an app or a step", self.apps.add, "daily-orders", "check", "", "")

    def test_on_this_mac_nothing_that_only_arrives_by_webhook_is_offered(self) -> None:
        self.assertNotIn("webhook", [one["id"] for one in self.apps.add("daily-orders", "source", "", "")["items"]])
        file = self.root / "pipeline.json"
        file.write_text(file.read_text().replace('"place": "mac"', '"place": "aws"'))
        self.assertIn("webhook", [one["id"] for one in self.apps.add("daily-orders", "source", "", "")["items"]])

    def test_a_step_offers_only_where_someone_signed_in(self) -> None:
        self.assertNotIn("slack", [one["id"] for one in self.apps.add("daily-orders", "step", "checks", "")["items"]])
        self.parts.connections.saved.return_value = [SLACK]
        slack = next(one for one in self.apps.add("daily-orders", "step", "checks", "")["items"] if one["id"] == "slack")
        self.assertEqual((slack["title"], slack["text"], slack["action"]["args"]), ("Slack message", "Signed in as Acme", {"app": "slack", "after": "checks"}))

    def test_a_new_pipeline_starts_in_the_cloud_that_is_signed_in(self) -> None:
        def accounts(place: str) -> list[Account]:
            if place == "gcp":
                return [Account("gcp", "acme-data", "Acme")]
            raise SignInNeeded("Sign in.", ["x"])
        self.parts.plans.accounts.side_effect = accounts
        self.assertEqual([(one["id"], one["text"]) for one in self.apps.new()["places"] if one["selected"]], [("gcp", "Signed in")])
        self.parts.plans.accounts.side_effect = SignInNeeded("Sign in.", ["x"])
        self.assertEqual([one["id"] for one in self.apps.new()["places"] if one["selected"]], ["mac"])


class AboutTest(Case):
    def test_every_app_tells_enough_to_draw_it(self) -> None:
        for file in model.LIBRARY.glob("*/connector.json"):
            app, about = file.parent.name, json.loads(file.read_text("utf-8"))
            said = self.apps.about(app, "")
            for table in about.get("gives") or {}:
                self.assertIn(f"Table {table}", said, app)
            for line in said.splitlines():
                if line.startswith("In pipeline.json: "):
                    node = json.loads(line.removeprefix("In pipeline.json: "))
                    self.assertEqual(node["connector"], app)
            self.assertIn("Sign-in: ", said)
            self.assertNotRegex(said, r"docs/pipelines|racky\.clean")

    def test_accounts_are_named_and_a_key_never_is(self) -> None:
        self.parts.connections.saved.return_value = [{**SLACK, "secret": "xoxb-1"}]
        for asked in ("slack", ""):
            said = self.apps.about(asked, "daily-orders")
            self.assertIn("- slack-acme: Slack, Acme (chat:write)", said)
            self.assertNotIn("xoxb", said)

    def test_what_nobody_has_says_the_ways_out(self) -> None:
        self.assertIn("racky pipeline connector new acme_erp", self.apps.about("Acme ERP", "daily-orders"))
        self.assertIn("in connectors/acme/", self.apps.about("acme", "daily-orders"))


class MakeTest(Case):
    def test_a_new_one_is_there_and_the_agent_is_told(self) -> None:
        self.assertIn("guide connector", self.apps.make("daily-orders", "carrier", ""))
        folder = self.root / "connectors/carrier"
        self.assertEqual(sorted(one.name for one in folder.iterdir()), ["connector.json", "connector.py", "samples"])
        self.parts.agents.made.assert_called_once_with("daily-orders", "carrier")
        self.refuses("already there", self.apps.make, "daily-orders", "carrier", "")

    def test_a_copy_of_ours_loses_what_only_ours_proved(self) -> None:
        self.assertIn("Copied the ready Shopify", self.apps.make("daily-orders", "shopify", ""))
        copy = json.loads((self.root / "connectors/shopify/connector.json").read_text("utf-8"))
        self.assertNotIn("built", copy)
        self.assertEqual((self.root / "connectors/shopify/connector.py").read_bytes(), (model.LIBRARY / "shopify/connector.py").read_bytes())
        self.assertEqual(list((self.root / "connectors/shopify").rglob("__pycache__")), [])

    def test_a_site_needs_a_sign_in_only_when_its_node_says_so(self) -> None:
        self.apps.make("daily-orders", "portal", "https://portal.acme.example/login?next=%2F")
        about = json.loads((self.root / "connectors/portal/connector.json").read_text("utf-8"))
        self.assertEqual((about["kind"], about["hosts"],
                          about["auth"]), ("site", ["portal.acme.example"], {"session": {"start": "https://portal.acme.example/login?next=%2F"}}))
        file = self.root / "pipeline.json"
        file.write_text(file.read_text().replace('"exchange_rates"', '"public_site"'))
        self.apps.make("daily-orders", "public_site", "https://acme.example/prices")
        self.assertEqual(json.loads((self.root / "connectors/public_site/connector.json").read_text("utf-8"))["auth"], {})

    def test_names_and_addresses_that_are_not(self) -> None:
        for name in ("../x", "Acme Shop", "a/b", "", "x" * 60, "acme.json"):
            self.refuses("lowercase", self.apps.make, "daily-orders", name, "")
        for site in ("ftp://acme.example", "https://localhost/x", "https://127.0.0.1", "https://acme.example:8443/", "https://ana:key@acme.example/",
                     "https://", "file:///etc/hosts", "https://[::1", "https://acme.example:x/"):
            self.refuses("as it is on the internet", self.apps.make, "daily-orders", "portal", site)
        self.assertEqual([one.name for one in (self.root / "connectors").iterdir()], ["acme"])

    def test_a_link_does_not_take_a_file_out_of_the_folder(self) -> None:
        outside = self.parts.home / "outside"
        outside.mkdir(parents=True)
        (self.root / "connectors/away").symlink_to(outside)
        for do, args in ((self.apps.make, ("away", "")), (self.apps.drop, ("away",))):
            self.refuses("link to another place", do, "daily-orders", *args)
        self.assertEqual(list(outside.iterdir()), [])

    def test_drop_keeps_the_files_and_says_who_still_uses_it(self) -> None:
        file = self.root / "pipeline.json"
        file.write_text(file.read_text().replace('"exchange_rates"', '"acme"'))
        self.assertIn("rates still names it", self.apps.drop("daily-orders", "acme"))
        self.assertFalse((self.root / "connectors/acme").exists())
        self.assertEqual(len(list((self.root / ".racky").glob("acme-*/connector.json"))), 1)
        self.refuses("There is no connectors/acme/", self.apps.drop, "daily-orders", "acme")
        self.refuses("There is no", self.apps.drop, "daily-orders", "../steps")


class LogoTest(Case):
    def bring(self, *answers: bytes | str, address: str = FROM):
        with mock.patch.object(apps, "_get", side_effect=answers) as self.asked:
            return self.apps.bring("daily-orders", "acme", address)

    def test_the_official_one_is_kept_with_where_it_came_from(self) -> None:
        said = self.bring(SVG)
        self.assertEqual(said, {"file": "connectors/acme/logo.svg", "from": FROM, "sha256": hashlib.sha256(SVG).hexdigest()})
        self.assertEqual(self.about()["logo"], {"file": "logo.svg", "from": FROM, "sha256": hashlib.sha256(SVG).hexdigest()})
        self.assertEqual(self.apps.logo("@daily-orders/acme", False), SVG)
        self.assertEqual([one for one in standard.check(self.root / "connectors/acme") if "logo" in one.path], [])

    def test_a_png_reaches_the_screen_inside_an_svg(self) -> None:
        self.bring(PNG)
        self.assertEqual(self.about()["logo"]["file"], "logo.png")
        self.assertTrue(self.apps.logo("@daily-orders/acme", True).startswith(b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 32"><image'))

    def test_only_https_on_a_site_of_the_brand_in_every_hop(self) -> None:
        for address in ("http://www.acme.example/logo.svg", "file:///etc/passwd", "https://ana@www.acme.example/x", "https://www.acme.example:8443/x"):
            self.refuses("https address", lambda address=address: self.bring(SVG, address=address))
        for address in ("https://evil.example/logo.svg", "https://acme.example.evil.example/x", "https://notacme.example/x", "https://127.0.0.1/x"):
            self.refuses("is not a site of Acme", lambda address=address: self.bring(SVG, address=address))
            self.asked.assert_not_called()
        self.refuses("is not a site of Acme", self.bring, "https://169.254.169.254/latest", SVG)
        self.refuses("https address", self.bring, "http://www.acme.example/plain.svg", SVG)
        self.refuses("keeps sending", self.bring, *["/again"] * 9)
        self.assertNotIn("logo", self.about())
        self.assertEqual(self.bring("/files/logo.svg", SVG)["from"], FROM)

    def test_what_is_not_a_safe_picture_stays_out(self) -> None:
        for data, part in ((b"<html>Not found</html>", ""), (SVG.replace(b"<path", b"<script>x()</script><path"),
                                                             ""), (SVG.replace(b"<path", b'<path onload="x()"'), ""), (SVG[:40], ""),
                           (b'<svg xmlns="http://www.w3.org/2000/svg"></svg>', "nothing drawn"), (b"x" * (standard.MAX_LOGO + 1),
                                   "larger than 200 KB"), (PNG[:30], "whole PNG")):
            self.refuses(part or "Racky needs the logo", self.bring, data) if data[:6] != b"<html>" else self.refuses(
                "does not say where its logo is", self.bring, data, b"", b"")
        self.assertEqual(sorted(one.name for one in (self.root / "connectors/acme").iterdir()), ["connector.json", "connector.py"])

    def test_the_door_refuses_this_mac_even_if_a_site_points_to_it(self) -> None:
        """Sem rede: quem recusa é o túnel, antes de ligar."""
        with mock.patch.object(apps, "_domains", return_value=["localhost"]):
            self.refuses("could not open localhost", self.apps.bring, "daily-orders", "acme", "https://localhost/logo.svg")

    def test_a_picture_the_agent_put_there_or_changed_is_checked_again(self) -> None:
        self.bring(SVG)
        file = self.root / "connectors/acme/logo.svg"
        file.write_bytes(SVG.replace(b"<path", b"<script>x()</script><path"))
        self.assertIsNone(self.apps.logo("@daily-orders/acme", False))
        file.unlink()
        file.symlink_to("/etc/hosts")
        self.assertIsNone(self.apps.logo("@daily-orders/acme", False))

    def test_names_that_are_not_a_logo(self) -> None:
        for name in ("nothing", "../brands.json", "@nobody/acme", "@daily-orders/nothing", "@daily-orders/../acme", ""):
            self.assertIsNone(self.apps.logo(name, False), name)
        self.assertTrue(self.apps.logo("shopify", True))
        self.refuses("There is no connectors/shopify/", self.apps.bring, "daily-orders", "shopify", FROM)


class PathTest(unittest.TestCase):
    def test_within_and_questions(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (root / "in").mkdir()
        (root / "away").symlink_to("/etc")
        self.assertEqual(look.within(root, "in/new.txt"), root / "in/new.txt")
        for given in ("../x", "/etc/hosts", "away/hosts", "in/../../x"):
            self.assertIsNone(look.within(root, given), given)
        lines = [{"kind": "question", "id": "q1", "text": "A?"}, {"kind": "answer", "question": "q1", "text": "1"}, {"kind": "question", "id": "q2",
            "text": "B?"}, {"kind": "answer", "question": "q1", "text": "2"}]
        self.assertEqual([(line["id"], answer) for line, answer in look.questions(lines)], [("q1", "2"), ("q2", None)])


if __name__ == "__main__":
    unittest.main()
