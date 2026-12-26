"""A tela Connections: o que está ligado, quem usa, e sair de verdade de todo lugar."""

from __future__ import annotations

import json
import threading
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest import mock

from racky.control.connections import FRESH, Connections, library
from racky.control.look import Seen
from racky.control.server import Problem
from racky.control.signin import SignIns
from racky.control.vault import Vault
from racky.control.views import connections as view
from racky.control.views import shapes
from racky.control.views.connections import App, Cloud
from racky.places.base import Account, Deployment, SignInNeeded, Thing
from racky.places.mac.ports import Secrets
from racky.ports import PlaceError, Unavailable
from tests.helpers_control import AGENT, PAGE, PERSON, app, house, pipeline

FIXTURES = Path(__file__).parent.parent / "fixtures" / "views"
SECRET = "sk_live_do_not_show_52"
ANA = Account("aws", "111", "Acme", "Ana")
SHOP = Thing("aws_rds", "shop-prod", "Postgres on RDS", "postgres", {"host": "shop.rds.example", "port": 5432, "database": "shop"})
ARCHIVE = Thing("aws_s3", "acme-archive", "S3 bucket", "s3", {"bucket": "acme-archive"})
PASSWORDS = Thing("aws_secrets", "4 passwords", "Secrets Manager", "")


def saved(app: str, title: str, **about: Any) -> dict[str, Any]:
    return {"provider": app, "title": title, "kind": "key", "app": app, "account": "Ana", "scopes": [], "at": 1.0, "fields": {}, "copies": True,
            "for": [], "places": [], "apps": {app: {"title": title, "mark": {"logo": app}, "ours": True}}, **about}


class ConnectionsCase(unittest.TestCase):
    def setUp(self) -> None:
        self.keychain = {"pipeline:stripe-main": json.dumps({"access_token": SECRET})}
        self.parts = house(self, vault=Vault, connections=Connections)
        self.parts.bridge.on = True
        self.parts.bridge.ask.side_effect = app(**{
            "vault.get": lambda args: {"value": self.keychain[args["name"]]} if args["name"] in self.keychain else {"state": "missing"},
            "vault.delete": lambda args: (self.keychain.pop(args["name"], None), {"state": "ok"})[1]})
        self.parts.plans.accounts.side_effect = lambda place, fresh=False: self.clouds[place]() if callable(self.clouds[place]) else self.clouds[place]
        self.clouds: dict[str, Any] = {"aws": [ANA], "gcp": [], "azure": []}
        self.piece = self.parts.connections

    def screen(self) -> dict[str, Any]:
        """A tela depois que as nuvens responderam."""
        for _ in range(3):
            self.piece.document()
            for job in list(self.parts.jobs._jobs.values()):
                self.assertTrue(job.wait(10))
        doc = self.piece.document()
        self.assertEqual(shapes.wrong("connections", {"rev": 1, **doc}), [])
        return doc

    def add(self, *names: str, id: str = "stripe-main", places: list[dict[str, str]] | None = None, **about: Any) -> None:
        for name in names:
            pipeline(self.parts, name)
        self.piece.save(id, saved("stripe", "Stripe", **{"for": [{"pipeline": name, "app": "stripe", "hosts": ["api.stripe.com"]} for name in names],
                                                         "places": places or [], **about}))

    def runs(self, name: str, place: str) -> None:
        shelf = self.parts.store.of(name)
        with shelf.turn:
            shelf.deployment = Deployment(place, name, Account(place, "1", "Acme"), "", "v1", 1.0)

    def card(self, group: str, id: str) -> dict[str, Any]:
        doc = self.screen()
        return next(one for one in (doc[group]["items"] if group == "found" else doc[group]) if one["id"] == id)


class ScreenTests(ConnectionsCase):
    def test_who_uses_it_and_who_stops_are_said_before_the_click(self) -> None:
        self.add("customer-360", "hotel-prices")
        card = self.card("others", "stripe-main")
        self.assertEqual((card["title"], card["state"]), ("Stripe", {"text": "Connected", "tone": "good"}))
        who, another, leave = card["menu"]
        self.assertEqual((who["label"], who["off"]), ("Stripe, as Ana", "Used by customer-360 and hotel-prices"))
        self.assertEqual((another["id"], another["args"]), ("sign_in", {"id": "stripe"}))
        self.assertEqual((leave["id"], leave["ask"]), (
            "connection.remove", "Sign out? customer-360 and hotel-prices stop asking for new data until you sign in again."))

    def test_the_others_are_one_click_away_and_a_connected_one_is_not_offered_twice(self) -> None:
        ids = [one["id"] for one in self.screen()["others"]]
        self.assertIn("stripe", ids)
        self.assertIn("bigquery", ids)
        self.assertFalse({"postgres", "mcp"} & set(ids))
        self.assertEqual(self.card("others", "bigquery")["text"], "Sign in with Google")
        self.add("customer-360")
        self.assertEqual([one["id"] for one in self.screen()["others"] if one["title"] == "Stripe"], ["stripe-main"])

    def test_one_the_app_does_not_accept_any_more(self) -> None:
        self.add("customer-360")
        self.parts.watch.seen.return_value = Seen(1.0, sign_ins={"stripe-main": {"node": "orders", "at": 1.0}})
        card = self.card("others", "stripe-main")
        self.assertEqual((card["state"], card["note"], card["action"]["label"], card["action"]["args"]), (
            None, "It does not accept this sign-in any more.", "Sign in again", {"connection": "stripe-main"}))

    def test_two_accounts_of_one_app_say_which_is_which(self) -> None:
        self.add("customer-360")
        self.add("hotel-prices", id="stripe-2", account="Ben")
        self.assertEqual([one["text"] for one in self.screen()["others"] if one["title"] == "Stripe"], ["Stripe, as Ana", "Stripe, as Ben"])

    def test_the_ai_accounts_come_from_the_app(self) -> None:
        self.assertEqual([one["text"] for one in self.screen()["ai"]], ["Open Racky to use this."] * 2)
        self.parts.bridge.pushed.return_value = {"agents": [
            {"id": "claude", "title": "Claude Code", "text": "Your Claude plan", "state": "in"},
            {"id": "codex", "title": "Codex", "text": "Your ChatGPT plan", "state": "out"}]}
        claude, codex = self.screen()["ai"]
        self.assertEqual((claude["places"], claude["state"]["text"]), (["This Mac"], "Signed in"))
        self.assertEqual((codex["places"], codex["state"]["text"], codex["note"]), ([], "Signed out", "Sign in inside Codex"))

    def test_the_pages_open_in_the_browser(self) -> None:
        gate = self.parts.gate = mock.Mock()
        gate.sessions.return_value = [{"id": "web-1"}, {"id": "web-2"}]
        self.assertEqual(self.screen()["pages"], {
            "text": "2 pages are open in your browser", "action": {"id": "pages.close", "label": "Close them", "style": "plain"}})
        self.piece.do("pages.close", {}, PERSON)
        self.assertEqual([call.args[0] for call in gate.close.call_args_list], ["web-1", "web-2"])

    def test_a_file_without_a_secret_that_survives_a_restart(self) -> None:
        self.add("customer-360")
        again = Connections(self.parts)
        self.assertEqual(again.saved(), self.piece.saved())
        self.assertNotIn(SECRET, (self.parts.home / "connections.json").read_text() + repr(self.screen()))


class CloudTests(ConnectionsCase):
    def cloud(self, id: str) -> dict[str, Any]:
        return self.card("clouds", id)

    def test_a_slow_cloud_never_holds_the_screen(self) -> None:
        free = threading.Event()
        self.clouds["aws"] = lambda: (free.wait(5), [ANA])[1]
        first = self.piece.document()["clouds"][0]
        self.assertEqual((first["note"], first["state"]), ("Checking", None))
        self.parts.watch.changed.reset_mock()
        free.set()
        self.assertEqual(self.cloud("aws")["state"], {"text": "Signed in", "tone": "good"})
        self.parts.watch.changed.assert_called_with()

    def test_each_state_of_a_cloud(self) -> None:
        def no(error: Exception) -> Any:
            return mock.Mock(side_effect=error)
        self.clouds = {"aws": no(PlaceError("The AWS tool is not installed on this Mac.")), "gcp": no(SignInNeeded("no", ["gcloud"])),
                       "azure": no(PlaceError("Azure said 500."))}
        aws, gcp, azure = self.screen()["clouds"]
        self.assertEqual((aws["note"], aws["action"]["args"], aws["menu"][0]["label"]), (
            "The AWS tool is not on this Mac yet.", {"url": "https://aws.amazon.com/cli/"}, "Check again"))
        self.assertEqual((gcp["text"], gcp["action"]["args"]), ("gcloud auth login", {"id": "gcp"}))
        self.assertEqual((azure["note"], azure["action"]["label"]), ("Azure said 500.", "Try again"))

    def test_it_asks_again_after_a_minute_and_after_a_sign_in(self) -> None:
        self.screen()
        self.clouds["gcp"] = [Account("gcp", "acme-data", "acme-data", "Ana")]
        self.assertIsNone(self.cloud("gcp")["state"])
        self.parts.now.pass_(1)
        self.piece.fresh("gcp")
        self.assertEqual(self.cloud("gcp")["state"]["text"], "Signed in")
        self.clouds["gcp"] = []
        self.parts.now.pass_(FRESH + 1)
        self.assertIsNone(self.cloud("gcp")["state"])

    def test_what_the_account_already_has(self) -> None:
        self.parts.plans.found.side_effect = lambda place: [SHOP, ARCHIVE, PASSWORDS] if place == "aws" else []
        self.parts.plans.adoptable.return_value = [Deployment("aws", "old-orders", ANA, "", "v1", 1.0)]
        found = self.screen()["found"]
        self.assertEqual((found["title"], [one["title"] for one in found["items"]]), (
            ["Found in your", "AWS", "account"], ["old-orders", "shop-prod", "acme-archive", "4 passwords"]))
        old, shop, _, passwords = found["items"]
        self.assertEqual((old["text"], old["action"]["label"]), ("Also running in this account, AWS", "Bring it here"))
        self.assertEqual((shop["id"], shop["action"]["args"], passwords["note"], passwords["action"]), (
            "rds:shop-prod", {"id": "rds:shop-prod"}, "Never copied", None))
        self.assertEqual(self.piece.do("pipeline.adopt", old["action"]["args"], PERSON), {"ok": True, "open": "old-orders"})
        self.parts.plans.adopt.assert_called_once_with("aws", "111", "old-orders")

    def test_adding_a_database_of_the_account_asks_only_for_the_password(self) -> None:
        self.parts.plans.found.side_effect = lambda place: [SHOP] if place == "aws" else []
        self.parts.signin = SignIns(self.parts)
        self.screen()
        opened = self.piece.do("connection.use", {"id": "rds:shop-prod"}, PERSON)["open"]
        sheet = self.parts.signin.document(opened.removeprefix("sign-in/"))
        self.assertFalse({"host", "port", "database"} & {one["id"] for one in sheet["fields"]}, "the address came from the account")
        self.assertIn("password", {one["id"] for one in sheet["fields"]})
        self.assertEqual(sheet["goes_to"]["text"], "Goes only to shop.rds.example.")
        self.assertEqual(self.card("found", "rds:shop-prod")["action"]["label"], "Add", "nobody typed the password yet")

    def test_adding_what_needs_no_password(self) -> None:
        queue = Thing("aws_sqs", "orders-events", "SQS queue", "sqs", {"queue": "orders-events"})
        self.parts.plans.found.side_effect = lambda place: [ARCHIVE, queue] if place == "aws" else []
        self.screen()
        for id, state in (("s3:acme-archive", "Connected"), ("sqs:orders-events", "Added")):     # sem conector nosso, só o endereço está guardado
            with self.subTest(id):
                self.assertEqual(self.piece.do("connection.use", {"id": id}, PERSON), {"ok": True})
                self.assertEqual(self.card("found", id)["state"]["text"], state)
        self.assertEqual(self.keychain.keys(), {"pipeline:stripe-main"})

    def test_a_thing_that_is_not_there_any_more(self) -> None:
        self.screen()
        with self.assertRaises(Problem) as no:
            self.piece.do("connection.use", {"id": "rds:gone"}, PERSON)
        self.assertIn("does not see this in your account", str(no.exception))


class LeavingTests(ConnectionsCase):
    def test_it_leaves_the_vault_and_every_cloud_that_has_a_copy(self) -> None:
        self.add("customer-360", "hotel-prices", places=[{"place": "aws", "pipeline": "customer-360"}])
        self.runs("customer-360", "aws")
        there = self.parts.watch.place.return_value.secrets
        self.assertEqual(self.piece.do("connection.remove", {"connection": "stripe-main"}, PERSON), {"ok": True})
        self.assertEqual((self.keychain, self.piece.saved()), ({}, []))
        name, empty = there.put.call_args.args
        self.assertEqual((name, empty["access_token"], empty["fields"], empty["for"]), ("stripe-main", "", {}, []))
        self.assertLessEqual({("customer-360",), ("hotel-prices",)}, {call.args for call in self.parts.watch.changed.call_args_list})

    def test_a_page_asks_this_mac_before_a_sign_in_is_erased(self) -> None:
        self.add("customer-360", "hotel-prices")
        self.parts.approvals.confirm.side_effect = Problem("This was not confirmed on this Mac, so nothing changed.", 409)
        with self.assertRaises(Problem):
            self.piece.do("connection.remove", {"connection": "stripe-main"}, PAGE)
        self.assertEqual((len(self.piece.saved()), len(self.keychain)), (1, 1))
        self.parts.approvals.confirm.assert_called_once_with(
            PAGE, "Sign out of Stripe (Ana)", ["customer-360 and hotel-prices stop asking for new data until you sign in again."])

    def test_a_cloud_that_does_not_answer_stays_on_the_screen(self) -> None:
        self.add("customer-360", places=[{"place": "aws", "pipeline": "customer-360"}])
        self.runs("customer-360", "aws")
        there = self.parts.watch.place.return_value.secrets
        there.put.side_effect = Unavailable("AWS did not answer.")
        with self.assertRaises(Problem) as no:
            self.piece.do("connection.remove", {"connection": "stripe-main"}, PERSON)
        self.assertEqual(str(no.exception), "Signed out on this Mac, but AWS still has a copy. AWS did not answer.")
        self.assertEqual(self.keychain, {}, "it left this Mac anyway")
        card = self.card("others", "stripe-main")
        self.assertEqual((card["state"], card["note"], card["action"]["label"]), (None, "Signed out here. AWS still has a copy.", "Erase it"))
        there.put.side_effect = None
        self.piece.do("connection.remove", card["action"]["args"], PERSON)
        self.assertEqual(self.piece.saved(), [])

    def test_a_token_being_renewed_is_not_erased_under_it(self) -> None:
        self.add("customer-360")
        with Secrets(self.parts.vault, self.parts.home / "locks").turn("stripe-main"), self.assertRaises(Problem) as no:
            self.piece.do("connection.remove", {"connection": "stripe-main"}, PERSON)
        self.assertIn("using this sign-in right now", str(no.exception))
        self.assertEqual(len(self.piece.saved()), 1)

    def test_only_a_person_presses_these(self) -> None:
        self.add("customer-360")
        for id in ("connection.remove", "connection.use", "pages.close", "pipeline.adopt"):
            with self.subTest(id), self.assertRaises(Exception) as no:
                self.piece.do(id, {"connection": "stripe-main"}, AGENT)
            self.assertEqual(getattr(no.exception, "status", 0), 403)
        self.assertEqual(len(self.piece.saved()), 1)
        with self.assertRaises(Problem):
            self.piece.do("connection.erase", {}, PERSON)


class ViewTests(unittest.TestCase):
    """Os exemplos são o alvo: o mesmo desenho, com as contas de lá."""

    def example(self, name: str) -> dict[str, Any]:
        return json.loads((FIXTURES / name).read_text("utf-8"))

    def test_the_example_card_by_card(self) -> None:
        names = ["customer-360", "hotel-prices"]
        shop = Thing("aws_rds", "shop-prod", "Postgres on RDS", "postgres")
        logs = Thing("aws_s3", "site-logs", "S3 bucket", "s3")
        clouds = [Cloud("aws", "aws login", "https://x.example", "in", selected=True, things=(shop, logs, PASSWORDS)),
                  Cloud("gcp", "gcloud auth login", "https://x.example", "out"), Cloud("azure", "az login", "https://x.example", "out")]
        mine: Mapping[str, Any] = {"id": "shopify", **saved("shopify", "Shopify")}
        rds = {"id": "shop-prod", **saved("postgres", "Postgres on RDS", found="rds:shop-prod", kind="key")}
        agents = [{"id": "claude", "title": "Claude Code", "text": "Your Claude plan", "state": "in"},
                  {"id": "codex", "title": "Codex", "text": "Your ChatGPT plan", "state": "in"}]
        more = [App("salesforce", "Salesforce", {"logo": "salesforce"}, "Salesforce")]
        doc = view.document([mine, rds], clouds, more, agents, {"shopify": names, "shop-prod": names}, (), 0)
        want = self.example("connections.json")
        want["ai"] = [{**one, "places": ["This Mac"]} for one in want["ai"]]   # o desenho mostra também uma máquina na nuvem, e nenhum login mora lá
        for part in ("title", "text", "ai", "ai_note", "clouds", "clouds_text", "found_note", "databases", "databases_add", "pages"):
            self.assertEqual(doc[part], want[part], part)
        cards = {one["id"]: one for one in (*want["others"], *want["found"]["items"])}
        self.assertEqual((doc["found"]["title"], doc["found"]["text"]), (want["found"]["title"], want["found"]["text"]))
        for one in doc["others"]:
            self.assertEqual(one, cards[one["id"]])
        for one in doc["found"]["items"][1:]:
            with self.subTest(one["id"]):
                self.assertEqual({**one, "id": ""}, {**cards[{"secrets:4 passwords": "secrets"}.get(one["id"], one["id"])], "id": ""})
        added, shown = doc["found"]["items"][0], cards["rds:shop-prod"]
        self.assertEqual((added["state"], added["menu"][0], added["menu"][-1]["ask"]), (shown["state"], shown["menu"][0], shown["menu"][-1]["ask"]))

    def test_a_database_with_a_host(self) -> None:
        one = {"id": "shop-prod", **saved("postgres", "Postgres", fields={"host": "db.acme.example", "database": "shop", "user": "racky"})}
        card, = view.document([one], [], [], None, {"shop-prod": []}, (), 1)["databases"]
        want = self.example("connections.databases.json")["databases"][0]
        self.assertEqual([card[name] for name in ("id", "mark", "title", "text", "state")], [want[name] for name in ("id", "mark", "title", "text", "state")])

    def test_every_app_of_the_library_has_a_card(self) -> None:
        self.assertGreater(len(library()), 10)


if __name__ == "__main__":
    unittest.main()
