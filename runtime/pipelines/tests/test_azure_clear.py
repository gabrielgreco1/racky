"""Apagar um pipeline do Azure: a lista, a ordem, o que fica, e parar no meio."""

from __future__ import annotations

import dataclasses
import unittest
from unittest import mock

from racky.places.azure.names import deployment, names
from racky.places.base import SignInNeeded, Unfinished
from racky.ports import PlaceError
from tests.fakes.azure import shop
from tests.fakes.azure.account import HOME, SUBSCRIPTION
from tests.fakes.azure.case import ACCOUNT, Case, Engine, yes

NAMES, RECORD = names(SUBSCRIPTION, "shop-orders"), deployment("shop-orders", "eastus2")
GROUP = f"{HOME}/resourceGroups/{NAMES['group']}"
STORAGE = f"{GROUP}/providers/Microsoft.Storage/storageAccounts/{NAMES['storage']}"
ALERT = "microsoft.alertsManagement/smartDetectorAlertRules"


class Removal(Case):
    def list(self, made, data=True):
        return self.deployer.removal("shop-orders", made, data)

    def lines(self, plan, change="delete"):
        return [f"{one.service} {one.name}" for one in plan.items if one.change == change]


class Everything(Removal):
    def test_the_list_says_what_is_lost(self):
        made = self.made()
        plan = self.list(made)
        self.assertEqual([(one.service, one.name, one.detail) for one in plan.items], [
            ("Function App", NAMES["app"], "Racky takes its address out of each app first, then it stops answering"),
            ("Functions plan", NAMES["plan"], "Goes with the app"),
            ("Monitoring", NAMES["insights"], "Goes with the app"),
            ("Log store", NAMES["logs"], "Azure keeps a free copy for 14 days, then erases it"),
            ("Key Vault", NAMES["vault"], "The sign-ins are erased for good"),
            ("Identity", NAMES["identity"], "Loses every permission it had"),
            ("Storage account", NAMES["storage"], "Every file, the queue and the state are erased for good"),
            ("Budget", NAMES["group"], "No more e-mails about what it costs"),
            ("Resource group", NAMES["group"], "Goes with everything in it"),
            ("Deployment record", RECORD, "The note Azure kept of how all this was created")])
        self.assertEqual(plan.warnings, ("Every file, the queue and the state are erased for good. This cannot be undone.",
                                         "The sign-ins are erased for good. This cannot be undone."))
        self.assertEqual([one.name for one in plan.items if one.keeps], [NAMES["storage"]])
        self.assertEqual((plan.does, plan.cost, self.az.changed, self.list(made).hash), ("remove", "Nothing after this", [], plan.hash))

    def test_nothing_is_left_not_even_the_name_of_the_vault(self):
        made = self.made()
        self.cloud.account.add("Microsoft.Storage/storageAccounts", "photos")
        self.remove(made)
        self.assertEqual(self.az.changed, ["group delete", "keyvault purge", "deployment sub delete"])
        self.assertEqual(self.left(), (["other", "photos"], []))
        self.assertEqual(self.said, ["Deleting the resource group racky-shop-orders. This takes a few minutes",
                                     "Erasing the sign-ins for good"])
        again = self.create()
        self.assertEqual(again.names, made.names)

    def test_with_a_container_too(self):
        made = self.create(self.pipeline(**shop.PORTAL))
        self.assertEqual(self.lines(self.list(made))[2:4],
                         [f"Container job {NAMES['job']}", f"Container environment {NAMES['environment']}"])
        self.remove(made)
        self.assertEqual(self.left(), ([], []))

    def test_twice(self):
        made = self.made()
        self.remove(made)
        self.az.ran.clear()
        plan = self.list(made)
        self.assertEqual(plan.items, ())
        self.remove(made)
        self.assertEqual(self.az.changed, [])

    def test_what_a_failed_creation_left(self):
        self.cloud.account.breaks_after = 12
        stopped = self.stops(self.pipeline())
        self.assertNotIn(f"Function App {NAMES['app']}", self.lines(self.list(stopped.deployment)))
        self.remove(stopped.deployment)
        self.assertEqual(self.left(), ([], []))

    def test_a_vault_the_person_already_deleted_still_holds_the_sign_ins(self):
        made = self.made()
        self.cloud.account.delete(GROUP)
        plan = self.list(made)
        self.assertEqual(self.lines(plan), [f"Deleted Key Vault {NAMES['vault']}", f"Deployment record {RECORD}"])
        self.remove(made)
        self.assertEqual(self.left(), ([], []))


class Goodbye(Removal):
    """Antes de sair, o endereço sai de cada app: senão ele fica chamando um lugar que não existe mais."""

    LINK = "https://shop.example.com/webhooks"

    def with_the_address(self, **paper):
        made = self.made()
        self.deployer.connect(made).secrets.put("webhook-shop", {"key": "k", "address": "https://x/in/shop/k", **paper})
        return made

    def answers(self, does=lambda engine, message: None):
        """O motor de lá atende o pedido de tirar o endereço."""
        def work(engine, messages, deadline):
            for message in messages:
                self.assertEqual((message.body["t"], message.body["source"], message.body["on"], self.az.changed), ("hook", "shop", False, []))
                does(engine, message)
                engine.place.queue.ack(message)
        self.enterContext(mock.patch.object(Engine, "work", work))

    def test_the_pipeline_takes_it_out_before_anything_is_deleted(self):
        made = self.with_the_address(registered={"id": 7})
        self.answers(lambda engine, message: engine.place.secrets.put("webhook-shop", {"key": "k"}))
        start = self.cloud.now()
        self.assertEqual(self.remove(made), [])
        self.assertLess(self.cloud.now() - start, 10)
        self.assertEqual((self.said[0], self.left()), ("Taking the address out of each app. This takes up to 60 seconds", ([], [])))

    def test_an_app_that_did_not_let_go_does_not_hold_the_removal(self):
        made, start = self.with_the_address(registered={"id": 7}), self.cloud.now()
        self.answers()
        left, = self.remove(made)
        self.assertEqual((left.service, left.name, left.detail, left.public), (
            "Shop", "/in/shop", f"It still sends events here. Take the address out there: {self.LINK}", True))
        self.assertTrue(60 <= self.cloud.now() - start < 70)
        self.assertEqual((self.left(), [thing["kind"] for thing in self.saved[-1].things]), (([], []), ["address"]))

    def test_an_address_the_person_pasted_is_the_person_who_takes_it_out(self):
        left, = self.remove(self.with_the_address())
        self.assertEqual(left.detail, f"You pasted this address there. Take it out: {self.LINK}")
        self.assertEqual(self.said[0], "Deleting the resource group racky-shop-orders. This takes a few minutes")

    def test_the_code_that_ran_is_gone(self):
        made = self.with_the_address(registered={"id": 7})
        self.deployer.connect(made).files.delete([f"code/{made.version}.zip"])
        left, = self.remove(made)
        self.assertEqual((left.name, left.detail), ("/in/shop", "The app that sends here may still have this address. Take it out there."))
        self.assertEqual(self.left(), ([], []))

    def test_a_removal_that_stops_does_not_forget_who_still_sends(self):
        made = self.with_the_address(registered={"id": 7})
        self.answers()
        self.az.trouble = lambda command: "ERROR: Azure broke here." if command == "group delete" else None
        with self.assertRaises(Unfinished) as stopped:
            self.remove(made)
        self.az.trouble = lambda command: None
        self.az.ran.clear()
        left, = self.remove(stopped.exception.deployment)
        self.assertEqual((left.name, self.left()), ("/in/shop", ([], [])))

    def test_a_pipeline_that_only_asks_has_nobody_to_say_goodbye_to(self):
        made = self.create(self.pipeline(source={"start": {"every": "6h"}}))
        self.said.clear()
        self.saved.clear()
        self.az.trouble = lambda command: self.assertEqual([one.state for one in self.saved], ["removing"]) if command == "group delete" else None
        self.assertEqual((self.remove(made), self.said[0]), ([], "Deleting the resource group racky-shop-orders. This takes a few minutes"))


class WithoutTheData(Removal):
    def test_only_the_storage_stays_and_a_new_pipeline_goes_on_from_it(self):
        made = self.made()
        self.deployer.connect(made).state.put("row:orders", "7", {"total": "9.90"})
        plan = self.list(made, data=False)
        self.assertEqual(self.lines(plan, "keep"), [f"Storage account {NAMES['storage']}", f"Resource group {NAMES['group']}"])
        self.assertEqual(plan.cost, "A few cents a month for the storage account")
        left = self.remove(made, data=False)
        self.assertEqual([f"{one.service} {one.name}" for one in left], self.lines(plan, "keep"))
        self.assertEqual(self.az.changed, [*["resource delete"] * 5, "rest", "keyvault purge", "deployment sub delete"])
        self.assertEqual(self.left(), ([NAMES["group"], NAMES["storage"]], []))
        self.assertEqual({thing["kind"] for thing in self.deployer.running(ACCOUNT)[0].things}, {"group", "storage"})
        pipeline = self.pipeline()
        self.assertEqual(self.changes(self.plan(pipeline))["delete"], [f"Old permissions {NAMES['identity']}"])
        again = self.create(pipeline)
        self.assertEqual(self.deployer.connect(again).state.get("row:orders", "7").data, {"total": "9.90"})
        self.assertEqual(self.changes(self.plan(pipeline, again)), {})

    def test_when_there_is_no_storage_yet_the_group_goes_too(self):
        self.cloud.account.breaks_after = 1
        stopped = self.stops(self.pipeline())
        self.assertEqual(self.left()[0], [NAMES["group"]])
        self.assertIn(f"Resource group {NAMES['group']}", self.lines(self.list(stopped.deployment, data=False)))
        self.remove(stopped.deployment, data=False)
        self.assertEqual(self.left()[0], [])


class NotOurs(Removal):
    """Só sai o que tem o nosso rótulo e está no registro."""

    def test_something_of_the_person_in_the_group_stays_and_so_does_the_group(self):
        made = self.made()
        self.cloud.account.add("Microsoft.Web/sites", "my-site", NAMES["group"], properties={"serverFarmId": "/x"})
        plan = self.list(made)
        self.assertEqual((self.lines(plan, "keep"), plan.items[-2].detail),
                         ([f"Resource group {NAMES['group']}"], "Stays: my-site is there too, and Racky did not create it"))
        self.remove(made)
        self.assertNotIn("group delete", self.az.changed)
        self.assertEqual(self.left(), (["my-site", NAMES["group"]], []))

    def test_something_with_our_name_but_not_our_label_stays(self):
        made = self.made()
        self.cloud.account.find(STORAGE)["tags"] = {"racky-managed": "true"}
        self.assertNotIn(f"Storage account {NAMES['storage']}", self.lines(self.list(made)))
        self.remove(made)
        self.assertIn(NAMES["storage"], self.left()[0])

    def test_something_that_arrives_after_the_yes_stops_everything(self):
        made = self.made()
        plan = self.list(made)
        self.cloud.account.add("Microsoft.Web/sites", "my-site", NAMES["group"], properties={"serverFarmId": "/x"})
        with self.assertRaisesRegex(PlaceError, "^my-site is new in the group racky-shop-orders, and it was not on the list. What was"):
            self.deployer.remove(plan, made, yes(plan), self.said.append, self.saved.append)
        self.assertEqual(self.az.changed, [])

    def test_ours_but_not_in_the_record_is_on_the_list_and_says_so(self):
        """Um registro perdido no meio não deixa nada para trás sem a pessoa saber."""
        made = self.made()
        forgot = dataclasses.replace(made, things=tuple(thing for thing in made.things if thing["kind"] != "vault"))
        plan = self.list(forgot)
        self.assertEqual({one.service: one.detail for one in plan.items if one.detail.startswith("Found, made by Racky")},
                         {"Key Vault": "Found, made by Racky. The sign-ins are erased for good"})
        self.assertEqual((self.remove(forgot), self.left()), ([], ([], [])))

    def test_what_loses_our_label_after_the_yes_stays_and_the_answer_says_so(self):
        made = self.made()
        plan = self.list(made, data=False)
        self.cloud.account.find(f"{GROUP}/providers/Microsoft.KeyVault/vaults/{NAMES['vault']}")["tags"] = {}
        left = self.deployer.remove(plan, made, yes(plan), self.said.append, self.saved.append)
        self.assertEqual([(one.service, one.detail) for one in left], [
            ("Storage account", "Stays, with the files, the queue and the state"),
            ("Resource group", f"Stays: {NAMES['vault']} is there too, and Racky did not create it")])
        self.assertIn(NAMES["vault"], self.left()[0])

    def test_a_group_that_is_not_ours_is_never_touched(self):
        made = self.made()
        self.cloud.account.find(GROUP)["tags"]["racky-pipeline"] = "another"
        with self.assertRaisesRegex(PlaceError, "Racky did not create the resource group racky-shop-orders, so it will not touch it."):
            self.list(made)

    def test_the_alert_azure_makes_by_itself_does_not_hold_the_group(self):
        made, title = self.made(), f"failure anomalies - {NAMES['insights']}"
        self.cloud.account.add(ALERT, title, NAMES["group"])
        self.assertIn(f"Alert {title}", self.lines(self.list(made, data=False), "keep"))
        self.assertIn(f"Alert {title}", self.lines(self.list(made)))
        self.remove(made)
        self.assertEqual(self.left(), ([], []))


class InTheMiddle(Removal):
    def test_says_so_and_the_next_time_goes_on(self):
        made, busy = self.made(), "Azure is busy with this one."

        def trouble(command):
            if self.az.changed.count("resource delete") > 2:
                return f"ERROR: (Conflict) {busy}\nCode: Conflict\nMessage: {busy}"
        self.az.trouble = trouble
        with self.assertRaises(PlaceError) as found:
            self.remove(made, data=False)
        self.assertEqual(str(found.exception), f"{busy} What was not removed yet is still in your account. "
                                               "Remove the pipeline again to go on.")
        self.az.trouble = lambda command: None
        plan = self.list(made, data=False)
        self.assertEqual(self.lines(plan)[0], f"Log store {NAMES['logs']}")  # o app, o plano e o Monitoring já foram
        self.remove(made, data=False)
        self.assertEqual(self.lines(self.list(made)), [f"Storage account {NAMES['storage']}", f"Resource group {NAMES['group']}"])

    def test_the_group_went_but_the_vault_did_not(self):
        made = self.made()
        self.az.trouble = lambda command: "ERROR: Azure broke here." if command == "keyvault purge" else None
        with self.assertRaisesRegex(PlaceError, "^Azure broke here. What was not removed yet"):
            self.remove(made)
        self.az.trouble = lambda command: None
        self.assertEqual(self.lines(self.list(made)), [f"Deleted Key Vault {NAMES['vault']}", f"Deployment record {RECORD}"])
        self.remove(made)
        self.assertEqual(self.left(), ([], []))

    def test_a_sign_in_that_expires_asks_for_a_new_one(self):
        made = self.made()
        self.az.trouble = lambda command: "ERROR: Please run 'az login' to setup account." if command == "group delete" else None
        with self.assertRaises(SignInNeeded) as found:
            self.remove(made)
        self.assertEqual(found.exception.command, ["az", "login"])


if __name__ == "__main__":
    unittest.main()
