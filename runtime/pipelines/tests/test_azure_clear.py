"""Apagar um pipeline do Azure: a lista, a ordem, o que fica, e parar no meio."""

from __future__ import annotations

import unittest

from racky.places.azure.names import names
from racky.places.base import SignInNeeded
from racky.ports import PlaceError
from tests.fakes.azure import shop
from tests.fakes.azure.account import HOME, SUBSCRIPTION
from tests.fakes.azure.case import Case, yes

NAMES = names(SUBSCRIPTION, "shop-orders")
GROUP = f"{HOME}/resourceGroups/{NAMES['group']}"
STORAGE = f"{GROUP}/providers/Microsoft.Storage/storageAccounts/{NAMES['storage']}"
ALERT = "microsoft.alertsManagement/smartDetectorAlertRules"


class Removal(Case):
    def list(self, made, data=True):
        return self.deployer.removal("shop-orders", made, data)

    def remove(self, made, data=True):
        plan = self.list(made, data)
        self.deployer.remove(plan, made, yes(plan), self.said.append)

    def lines(self, plan, change="delete"):
        return [f"{one.service} {one.name}" for one in plan.items if one.change == change]

    def left(self):
        """O que sobrou na assinatura: os grupos e as coisas inteiras, e o que ela guarda fora deles."""
        account = self.cloud.account
        whole = sorted(one["name"] for id, one in account.resources.items() if id.count("/") <= 8)
        return whole, [*account.records, *account.buried, *account.budgets]


class Everything(Removal):
    def test_the_list_says_what_is_lost(self):
        made = self.made()
        plan = self.list(made)
        self.assertEqual([(one.service, one.name, one.detail) for one in plan.items], [
            ("Function App", NAMES["app"], "Its address stops answering"),
            ("Functions plan", NAMES["plan"], "Goes with the app"),
            ("Monitoring", NAMES["insights"], "Goes with the app"),
            ("Log store", NAMES["logs"], "Azure keeps a free copy for 14 days, then erases it"),
            ("Key Vault", NAMES["vault"], "The sign-ins are erased for good"),
            ("Identity", NAMES["identity"], "Loses every permission it had"),
            ("Storage account", NAMES["storage"], "Every file, the queue and the state are erased for good"),
            ("Budget", NAMES["group"], "No more e-mails about what it costs"),
            ("Resource group", NAMES["group"], "Goes with everything in it")])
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
        self.assertEqual(self.lines(plan), [f"Deleted Key Vault {NAMES['vault']}"])
        self.remove(made)
        self.assertEqual(self.left(), ([], []))


class WithoutTheData(Removal):
    def test_only_the_storage_stays_and_a_new_pipeline_goes_on_from_it(self):
        made = self.made()
        self.deployer.connect(made).state.put("row:orders", "7", {"total": "9.90"})
        plan = self.list(made, data=False)
        self.assertEqual(self.lines(plan, "keep"), [f"Storage account {NAMES['storage']}", f"Resource group {NAMES['group']}"])
        self.assertEqual(plan.cost, "A few cents a month for the storage account")
        self.remove(made, data=False)
        self.assertEqual(self.az.changed, [*["resource delete"] * 5, "rest", "keyvault purge", "deployment sub delete"])
        self.assertEqual(self.left(), ([NAMES["group"], NAMES["storage"]], []))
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
        self.assertEqual((self.lines(plan, "keep"), plan.items[-1].detail),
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
        with self.assertRaisesRegex(PlaceError, "^my-site is new in the group racky-shop-orders, and Racky did not create it. What was"):
            self.deployer.remove(plan, made, yes(plan), self.said.append)
        self.assertEqual(self.az.changed, [])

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
        self.assertEqual(self.lines(self.list(made)), [f"Deleted Key Vault {NAMES['vault']}"])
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
