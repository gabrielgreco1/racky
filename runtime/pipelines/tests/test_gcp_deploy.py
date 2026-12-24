"""Criar, mudar e apagar um pipeline no Google Cloud, contra uma conta inteira de mentira (`fakes/gcp/cloud.py`)."""

import dataclasses
import json
import shlex
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from racky.places.base import Approval, Command, NotApproved, Plan, SignInNeeded
from racky.places.gcp import clear, session
from racky.ports import PlaceError
from tests.fakes.gcp.case import ACCOUNT, SIGN_INS, Case, changes, lines, yes
from tests.fakes.gcp.cloud import AGENT, BILLING, NEW, PERSON, RUN
from tests.fakes.gcp.server import NUMBER, PROJECT
from tests.fakes.gcp.wire import Wrong

BASE = "racky-hotel-prices"
WORK, IN, CALL = (f"{BASE}-{which}@{PROJECT}.iam.gserviceaccount.com" for which in ("work", "in", "call"))
MAPS = {"maps": {"kind": "step", "after": ["store"], "runs": "browser", "code": "steps/tidy.py", "text": "x", "timeout": 900}}


class Planning(Case):
    def test_it_only_reads(self):
        before = self.everything()
        self.plan(self.pipeline())
        self.assertEqual((self.everything(), self.gcloud.changes()), (before, []))

    def test_the_list_has_the_real_names_and_says_what_is_public(self):
        plan = self.plan(self.pipeline(nodes=MAPS))
        found = {(item.service, item.name) for item in plan.items}
        self.assertLessEqual({
            ("Cloud Run", f"{BASE}-in"), ("Cloud Run", f"{BASE}-work"), ("Cloud Scheduler", BASE), ("Pub/Sub", BASE),
            ("Pub/Sub", f"{BASE}_dead"), ("Cloud Storage", f"{NUMBER}-{BASE}"), ("Firestore", BASE), ("Artifact Registry", BASE),
            ("Secret Manager", f"{BASE}_store-main"), ("Secret Manager", f"{BASE}_google-acme"), ("Service account", f"{BASE}-work"),
            ("Code", plan.version)}, found)
        self.assertEqual([item.name for item in plan.items if item.public], [f"{BASE}-in"])
        self.assertEqual({item.change for item in plan.items}, {"create"})
        self.assertRegex(plan.cost, r"^US\$ \d+ to \d+ a month$")

    def test_everything_that_will_run_is_written_and_no_text_has_a_dash_for_a_pause(self):
        plan = self.plan(self.pipeline(nodes=MAPS))
        self.create(self.pipeline(nodes=MAPS), plan)
        self.assertEqual(sorted(self.gcloud.changes()), sorted(argv_of(line) for line in lines(plan) if line.startswith("gcloud ")))
        for text in (*(item.detail for item in plan.items), *plan.warnings, plan.cost, *self.said):
            self.assertNotRegex(text, r" [-–—] |—")

    def test_the_same_input_gives_the_same_plan(self):
        first = self.plan(self.pipeline())
        self.deployer = self.new_deployer()
        self.assertEqual(self.plan(self.pipeline()).hash, first.hash)
        self.assertNotEqual(self.plan(self.pipeline(limits={"events_per_day": 10})).hash, first.hash)

    def test_a_project_where_nothing_can_be_created(self):
        with self.assertRaisesRegex(PlaceError, "Ask for the Owner role"):
            self.deployer.plan(self.pipeline(), dataclasses.replace(ACCOUNT, problem="Ask for the Owner role."), None)
        self.cloud.projects[PROJECT]["billing"] = ""
        with self.assertRaisesRegex(PlaceError, "has no billing account"):
            self.plan(self.pipeline())
        self.cloud.projects[PROJECT]["lifecycleState"] = "DELETE_REQUESTED"
        self.cloud.projects[PROJECT]["billing"] = BILLING
        with self.assertRaisesRegex(PlaceError, "is not there any more"):
            self.plan(self.pipeline())

    def test_a_region_that_google_does_not_have(self):
        self.cloud.on |= {"run": 0.0}
        with self.assertRaisesRegex(PlaceError, "Cloud Run does not run in mars-east1. Try another one"):
            self.plan(self.pipeline(region="mars-east1"))

    def test_a_pipeline_does_not_move_by_itself(self):
        made = self.made()
        with self.assertRaisesRegex(PlaceError, "already in us-central1, in Demo project. Remove it there first"):
            self.plan(self.pipeline(region="southamerica-east1"), made)

    def test_a_thing_of_someone_else_with_our_name_is_not_taken(self):
        self.cloud.things[f"b/{NUMBER}-{BASE}"] = {"name": f"{NUMBER}-{BASE}", "labels": {"team": "sales"}, "location": "US"}
        self.cloud.objects[f"{NUMBER}-{BASE}"] = {}
        with self.assertRaisesRegex(PlaceError, "already a bucket called .* and Racky did not create it"):
            self.plan(self.pipeline())

    def test_a_database_with_other_data_is_not_taken(self):
        self.cloud.on |= {"firestore": 0.0}
        root = f"projects/{PROJECT}/databases/{BASE}"
        self.cloud.things[f"databases/{BASE}"] = {"name": root, "locationId": "us-central1"}
        self.cloud.firestore.databases[BASE] = {f"{root}/documents/orders/1": {}}
        with self.assertRaisesRegex(PlaceError, "already a Firestore database"):
            self.plan(self.pipeline())

    def test_a_thing_left_in_another_region(self):
        self.made()
        self.cloud.things[f"b/{NUMBER}-{BASE}"]["location"] = "EUROPE-WEST1"
        with self.assertRaisesRegex(PlaceError, "already in europe-west1"):
            self.plan(self.pipeline())


class Creating(Case):
    def test_nothing_happens_without_the_right_yes(self):
        pipeline = self.pipeline()
        plan, before = self.plan(pipeline), self.everything()
        old = Approval(plan.hash, "app", time.time() - 1801)
        for approval in (Approval("other", "app", time.time()), old):
            with self.assertRaises(NotApproved):
                self.deployer.create(pipeline, plan, approval, SIGN_INS, self.said.append)
        self.assertEqual((self.everything(), self.gcloud.changes(), self.said), (before, [], []))

    def test_the_first_time(self):
        made = self.made()
        self.assertEqual((made.place, made.pipeline, made.account, made.region), ("gcp", "hotel-prices", ACCOUNT, "us-central1"))
        self.assertEqual(made.address, f"https://{BASE}-in-{NUMBER}.us-central1.run.app")
        place = self.deployer.connect(made)
        self.assertEqual(place.state.get("meta", "code").data["version"], made.version)
        self.assertEqual(place.state.get("meta", "code").data["by"], "app")
        self.assertIsNotNone(place.files.get(f"code/{made.version}.zip"))
        self.assertEqual(place.secrets.get("google-acme"), SIGN_INS["google-acme"])
        self.assertEqual(place.queue.depth().waiting, 0)

    def test_each_account_has_only_what_it_uses(self):
        self.made(self.pipeline(nodes=MAPS))
        rights = {}
        for key, policy in self.cloud.policies.items():
            for one in policy["bindings"]:
                for member in one["members"]:
                    when = one.get("condition", {}).get("title", "")
                    rights.setdefault(member.removeprefix("serviceAccount:"), set()).add((key.split("/")[0], one["role"][6:], when))
        self.assertEqual(rights[CALL], {("services", "run.servicesInvoker", "")})
        self.assertEqual(rights[IN], {
            ("projects", "datastore.user", "own_database"), ("topics", "pubsub.publisher", ""), ("b", "storage.objectViewer", "code"),
            ("b", "storage.objectUser", "queue"), ("secrets", "secretmanager.secretAccessor", "")})
        self.assertEqual(rights[WORK], {
            ("projects", "datastore.user", "own_database"), ("topics", "pubsub.publisher", ""), ("b", "storage.objectViewer", "code"),
            ("b", "storage.objectUser", "not_code"), ("secrets", "secretmanager.secretAccessor", ""),
            ("secrets", "secretmanager.secretVersionManager", ""), ("jobs", "run.jobsExecutorWithOverrides", ""), ("jobs", "run.viewer", "")})
        self.assertEqual({key for key, *_ in rights[AGENT]}, {"serviceAccounts", "topics", "subscriptions"})
        held = {key for key, policy in self.cloud.policies.items() if any(f"serviceAccount:{IN}" in one["members"] for one in policy["bindings"])}
        self.assertNotIn(f"secrets/{BASE}_google-acme", held)  # quem recebe não abre o login do destino

    def test_a_secret_is_never_in_a_command_a_file_a_phrase_or_the_result(self):
        pipeline = self.pipeline()
        plan = self.plan(pipeline)
        made = self.create(pipeline, plan)
        seen = json.dumps([self.gcloud.ran, dict(plan.files), dataclasses.asdict(made), self.said, plan.facts, self.cloud.things])
        for number in (1, 2, 3):
            self.assertNotIn(f"very-secret-{number}", seen)

    def test_a_second_time_changes_nothing(self):
        pipeline, made = self.pipeline(), self.made()
        before, ran = self.everything(), len(self.gcloud.changes())
        plan = self.plan(pipeline, made)
        self.assertEqual((changes(plan), lines(plan)), ({}, []))
        again = self.create(pipeline, plan)
        self.assertEqual((self.everything(), len(self.gcloud.changes())), (before, ran))
        self.assertEqual((again.version, again.names), (made.version, made.names))

    def test_new_code_is_one_change(self):
        made = self.made()
        pipeline = self.pipeline(files={"steps/tidy.py": "def tidy(row):\n    return {**row, 'new': True}\n"})
        plan = self.plan(pipeline, made)
        self.assertEqual(changes(plan), {f"Code {plan.version}": "update"})
        self.assertEqual([line.rpartition("< ")[2] for line in lines(plan)], ["worker.json", "receiver.json"])
        after = self.create(pipeline, plan)
        self.assertNotEqual(after.version, made.version)
        self.assertEqual(self.deployer.connect(after).state.get("meta", "code").data["version"], after.version)
        self.assertEqual(changes(self.plan(pipeline, after)), {})

    def test_going_back_to_an_older_version_is_the_same_as_new_code(self):
        first = self.pipeline()
        made = self.made(first)
        newer = self.made(self.pipeline(files={"steps/tidy.py": "def tidy(row):\n    return None\n"}), made)
        back = self.made(self.pipeline(), newer)
        self.assertEqual(back.version, made.version)

    def test_a_container_that_changes_is_an_update(self):
        made = self.made(self.pipeline(nodes=MAPS))
        slower = {"maps": {**MAPS["maps"], "timeout": 1800}}
        plan = self.plan(self.pipeline(nodes=slower), made)
        self.assertIn("update", {item.change for item in plan.items if item.service == "Cloud Run job"})
        self.assertNotIn("update", {item.change for item in plan.items if item.service in ("Cloud Run", "Pub/Sub", "Cloud Scheduler")})

    def test_a_permission_someone_took_away_comes_back(self):
        pipeline, made = self.pipeline(), self.made()
        self.cloud.policies[f"topics/{BASE}"]["bindings"] = []
        plan = self.plan(pipeline, made)
        self.assertEqual(changes(plan), {f"Service account {BASE}-work": "update", f"Service account {BASE}-in": "update"})
        self.create(pipeline, plan)
        self.assertEqual(changes(self.plan(pipeline, made)), {})

    def test_what_the_pipeline_stops_using_goes_away(self):
        clean = self.pipeline()
        made = self.made(self.pipeline(nodes=MAPS))
        plan = self.plan(clean, made)
        gone = {name: change for name, change in changes(plan).items() if change == "delete"}
        self.assertEqual({name.rpartition(" ")[0] for name in gone}, {"Cloud Run job", "Artifact Registry"})
        after = self.create(clean, plan)
        self.assertFalse([key for key in self.cloud.things if key.startswith(("jobs/", "repositories/"))])
        self.assertFalse([name for name in after.names if name.startswith("job:") or name == "repository"])

    def test_what_it_stopped_using_is_not_forgotten_when_something_fails_before(self):
        clean = self.pipeline()
        made = self.made(self.pipeline(nodes=MAPS))
        self.gcloud.trouble["run services replace"] = ["ERROR: (gcloud.run.services.replace) FAILED_PRECONDITION: Not now."]
        stopped = self.broken(clean, made)
        for name in (f"Cloud Run job {made.names['job:maps']}", f"Artifact Registry {BASE}"):
            self.assertIn(name, f"{stopped}")
        self.made(clean, stopped.deployment)
        self.assertFalse([key for key in self.cloud.things if key.startswith(("jobs/", "repositories/"))])

    def test_a_connection_that_changes_names_leaves_no_secret_behind(self):
        made = self.made()
        other = self.pipeline(nodes={"sheet": {"connection": "google-new"}})
        plan = self.plan(other, made)
        self.assertEqual(changes(plan)[f"Secret Manager {BASE}_google-acme"], "delete")
        self.create(other, plan, {"google-new": {"access_token": "x"}})
        self.assertEqual(set(self.cloud.secrets), {f"{BASE}_google-new", f"{BASE}_store-main", f"{BASE}_webhook-store"})

    def test_the_token_the_pipeline_renewed_is_not_overwritten_by_the_old_one(self):
        pipeline, made = self.pipeline(), self.made()
        vault = self.deployer.connect(made).secrets
        newer = {**SIGN_INS["google-acme"], "access_token": "renewed", "renewed_at": 900}
        vault.put("google-acme", newer)
        self.made(pipeline, made)
        self.assertEqual(vault.get("google-acme"), newer)
        again = {**SIGN_INS["google-acme"], "access_token": "signed in again", "signed_in_at": 1000}
        self.create(pipeline, self.plan(pipeline, made), {"google-acme": again})
        self.assertEqual(vault.get("google-acme"), again)

    def test_packages_are_prepared_once(self):
        pipeline = self.pipeline(files={"requirements.txt": "tiny==1.0\n"})
        made = self.made(pipeline)
        held = self.cloud.objects[f"{NUMBER}-{BASE}"]
        self.assertEqual(len([name for name in held if name.startswith("code/packages-")]), 1)
        worker = self.cloud.things[f"services/{BASE}-work"]["spec"]["template"]["spec"]["containers"][0]
        self.assertIn("RACKY_PACKAGES", {one["name"] for one in worker["env"]})
        self.made(self.pipeline(files={"requirements.txt": "tiny==1.0\n", "steps/tidy.py": "def tidy(row):\n    return None\n"}), made)
        self.assertEqual(len([argv for argv in self.gcloud.ran if argv[0] == "uv"]), 1)

    def test_a_package_without_a_ready_wheel_says_so(self):
        self.gcloud.trouble["pip install"] = ["  × No solution found when resolving dependencies:\n  ╰─▶ Because tiny has no usable wheels"]
        error = self.broken(self.pipeline(files={"requirements.txt": "tiny\n"}))
        self.assertIn("could not be prepared for Linux: No solution found when resolving dependencies: Because tiny has no usable wheels", f"{error}")

    def test_a_paused_pipeline_stays_paused(self):
        pipeline, made = self.pipeline(), self.made()
        self.deployer.pause(made, True)
        self.assertEqual(self.deployer.connect(made).state.get("meta", "paused").data["why"], "person")
        newer = self.pipeline(files={"steps/tidy.py": "def tidy(row):\n    return None\n"})
        plan = self.plan(newer, made)
        self.assertIn("This pipeline is paused, and stays paused after this.", plan.warnings)
        made = self.create(newer, plan)
        self.assertIsNotNone(self.deployer.connect(made).state.get("meta", "paused"))
        self.deployer.pause(made, False)
        self.assertIsNone(self.deployer.connect(made).state.get("meta", "paused"))
        self.assertNotIn("This pipeline is paused, and stays paused after this.", self.plan(pipeline, made).warnings)


class Changed(Case):
    """O que mudou entre o plano e o sim."""

    def test_new_code_needs_another_look(self):
        plan = self.plan(self.pipeline())
        with self.assertRaisesRegex(NotApproved, "The code changed after this plan was made"):
            self.create(self.pipeline(files={"steps/tidy.py": "x = 1\n"}), plan)
        self.assertEqual(self.gcloud.changes(), [])

    def test_a_thing_that_disappeared_needs_another_look(self):
        pipeline, made = self.pipeline(), self.made()
        plan, ran = self.plan(pipeline, made), len(self.gcloud.changes())
        self.cloud._drop(f"clocks/{BASE}")
        with self.assertRaisesRegex(NotApproved, "Something changed in your account"):
            self.create(pipeline, plan)
        self.assertEqual(len(self.gcloud.changes()), ran)

    def test_what_someone_already_made_is_not_made_again(self):
        pipeline = self.pipeline()
        plan = self.plan(pipeline)
        self.made(pipeline)
        ran = len(self.gcloud.changes())
        self.create(pipeline, plan)
        self.assertEqual(len(self.gcloud.changes()), ran)

    def test_a_plan_is_only_for_what_it_does(self):
        pipeline, made = self.pipeline(), self.made()
        plan, gone = self.plan(pipeline, made), self.deployer.removal("hotel-prices", made, True)
        with self.assertRaisesRegex(NotApproved, "not a plan to create"):
            self.deployer.create(pipeline, gone, yes(gone), {}, self.said.append)
        with self.assertRaisesRegex(NotApproved, "not a plan to remove"):
            self.deployer.remove(plan, made, yes(plan), self.said.append)


class Stopping(Case):
    """O que falha no meio: o que é dito, o que ficou e como continuar."""

    REFUSED = "ERROR: (gcloud.{}) FAILED_PRECONDITION: The quota for this project was reached."

    def test_it_says_what_stayed_and_a_new_plan_goes_on_from_there(self):
        pipeline = self.pipeline()
        self.gcloud.trouble["secrets create"] = ["", self.REFUSED.format("secrets.create")]
        stopped = self.broken(pipeline)
        self.assertEqual(f"{stopped}", (
            f"FAILED_PRECONDITION: The quota for this project was reached. In your account now: Cloud Storage {NUMBER}-{BASE}, Firestore {BASE}, "
            f"Secret Manager {BASE}_store-main, Service account {BASE}-work, Service account {BASE}-in, Service account {BASE}-call. "
            "Plan again to go on from here, or remove the pipeline."))
        plan = self.plan(pipeline, stopped.deployment)
        half = {f"Service account {BASE}-{which}": "update" for which in ("work", "in", "call")}  # existem, sem as permissões
        self.assertEqual(changes(plan, but="create"), {
            f"Cloud Storage {NUMBER}-{BASE}": "keep", f"Firestore {BASE}": "keep", f"Secret Manager {BASE}_store-main": "keep", **half})
        self.assertEqual(self.create(pipeline, plan).version, plan.version)

    def test_wherever_it_stops_going_on_ends_in_the_same_place(self):
        pipeline = self.pipeline(nodes=MAPS)
        made = self.made(pipeline)
        whole, orders = self.cloud.picture(), self.gcloud.changes()
        self.removed(made)
        for place, order in enumerate(orders):
            if place % 4:
                continue
            with self.subTest(order[:70]):
                self.as_new(order)
                stopped = self.broken(pipeline)
                self.assertIn("The quota for this project was reached.", f"{stopped}")
                again = self.made(pipeline, stopped.deployment)
                self.assertEqual(self.cloud.picture(), whole)
                self.removed(again)

    def test_wherever_it_stops_it_can_be_removed(self):
        pipeline, empty = self.pipeline(nodes=MAPS), self.cloud.picture()
        made = self.made(pipeline)
        orders = self.gcloud.changes()
        self.removed(made)
        self.assertEqual(without_services(self.cloud.picture()), without_services(empty))
        for place, order in enumerate(orders):
            if place % 4 != 2:
                continue
            with self.subTest(order[:70]):
                self.as_new(order)
                self.removed(self.broken(pipeline).deployment)
                self.assertEqual(without_services(self.cloud.picture()), without_services(empty))

    def as_new(self, order):
        """Um projeto sem nada, em que este comando é recusado uma vez."""
        self.cloud.on = dict.fromkeys(NEW, 0.0)
        self.gcloud.trouble = {order: [self.REFUSED.format("x")]}

    def test_the_first_command_already_fails(self):
        self.gcloud.trouble["services enable"] = [self.REFUSED.format("services.enable")]
        self.assertEqual(f"{self.broken(self.pipeline())}", "FAILED_PRECONDITION: The quota for this project was reached. Nothing was created. "
                                                            "The Google services that were turned on stay on, and they are free.")

    def test_an_answer_that_was_lost_is_not_a_failure(self):
        pipeline = self.pipeline(nodes=MAPS)
        self.gcloud.lost = ["iam service-accounts create", "storage buckets create", "firestore databases create", "secrets create",
                            "artifacts repositories create", "pubsub topics create", "pubsub subscriptions create", "scheduler jobs create",
                            "run services replace", "run jobs replace", "projects add-iam-policy-binding"]
        made = self.made(pipeline)
        self.assertEqual(self.gcloud.lost, [])
        self.assertEqual(changes(self.plan(pipeline, made)), {})
        self.assertIn("UNAVAILABLE: The service is currently unavailable. This usually passes by itself. Trying again in 5 seconds.", self.said)

    def test_permissions_that_take_minutes_to_reach_everywhere(self):
        self.cloud.lag = 150
        began = self.cloud.now()
        self.made()
        self.assertGreater(self.cloud.now() - began, 150)
        self.assertTrue([one for one in self.said if "Trying again" in one])

    def test_a_permission_that_never_arrives_ends_with_the_reason(self):
        self.gcloud.trouble["iam service-accounts create"] = ["ERROR: (gcloud.iam.service-accounts.create) PERMISSION_DENIED: Permission "
                                                             "'iam.serviceAccounts.create' denied on resource (or it may not exist)."] * 99
        began = self.cloud.now()
        self.assertIn("Permission 'iam.serviceAccounts.create' denied", f"{self.broken(self.pipeline())}")
        self.assertLessEqual(self.cloud.now() - began, session.PATIENCE)

    def test_code_that_does_not_start_leaves_the_old_one_working(self):
        made = self.made()
        self.cloud.containers.breaks = "ModuleNotFoundError: No module named 'pandas'"
        newer = self.pipeline(files={"steps/tidy.py": "import pandas\n"})
        stopped = self.broken(newer, made)
        self.assertTrue(f"{stopped}".startswith("The code did not start in Google Cloud. It wrote: ModuleNotFoundError: No module named 'pandas'. "
                                                "The code from before is still running. In your account now: "), f"{stopped}")
        self.assertEqual(stopped.deployment.version, made.version)
        self.assertEqual(self.deployer.connect(made).state.get("meta", "code").data["version"], made.version)
        self.cloud.sleep(120)
        self.assertEqual(self.cloud.containers.heard[-1][1:], ("/tick", 204))
        self.cloud.containers.breaks = ""
        plan = self.plan(newer, stopped.deployment)
        self.assertEqual(changes(plan), {f"Code {plan.version}": "update", f"Cloud Run {BASE}-work": "update"})
        self.assertEqual(self.create(newer, plan).version, plan.version)

    def test_a_pipeline_that_does_not_answer(self):
        self.cloud.containers.call = lambda *_: 500
        self.cloud.log(f"services/{BASE}-work", "Memory limit of 1024 MiB exceeded.", request=True, ago=-60)
        self.assertIn("The code is there, but the pipeline did not answer in 10 minutes. It wrote: Memory limit of 1024 MiB exceeded.",
                      f"{self.broken(self.pipeline())}")

    def test_a_clock_that_cannot_come_in(self):
        def refused(clock):
            clock.update(status={"code": 7, "message": "PERMISSION_DENIED"})
        self.cloud._ring = refused
        self.assertIn("The clock did not wake the pipeline in 10 minutes. Google wrote: PERMISSION_DENIED. In your account now",
                      f"{self.broken(self.pipeline())}")

    def test_a_login_that_ends_in_the_middle(self):
        self.gcloud.trouble["pubsub topics create"] = ["ERROR: (gcloud.pubsub.topics.create) There was a problem refreshing your current auth "
                                                       "tokens: Reauthentication failed. Please run:\n\n  $ gcloud auth login\n"]
        stopped = self.broken(self.pipeline())
        self.assertIsInstance(stopped.__cause__, SignInNeeded)
        self.assertTrue(f"{stopped}".startswith("Sign in to Google Cloud again. In your account now: "), f"{stopped}")


class Limits(Case):
    """O limite de gasto do Google: um por projeto."""

    def item(self, plan):
        return next(item for item in plan.items if item.service == "Spending limit")

    def test_the_first_pipeline_creates_it(self):
        self.made()
        (budget,) = self.cloud.budgets.values()
        self.assertEqual(budget["spendCap"], {"inputState": "CONFIGURED"})
        self.assertEqual(budget["budgetFilter"]["services"], [RUN])

    def test_the_request_is_in_the_plan_and_only_that_is_sent(self):
        plan = self.plan(self.pipeline())
        self.assertEqual(lines(plan)[-1], f"POST https://billingbudgets.googleapis.com/v1/{BILLING}/budgets < spending-limit.json")
        self.create(self.pipeline(), plan)
        (budget,) = self.cloud.budgets.values()
        self.assertEqual({name: value for name, value in budget.items() if name != "name"}, json.loads(plan.files["spending-limit.json"]))

    def test_a_second_pipeline_raises_it(self):
        self.made()
        before = self.item(self.plan(self.pipeline()))
        other = self.pipeline("stock")
        plan = self.plan(other)
        self.assertEqual((before.change, self.item(plan).change), ("keep", "update"))
        self.create(other, plan)
        (budget,) = self.cloud.budgets.values()
        self.assertEqual(self.item(plan).name, f"USD {budget['amount']['specifiedAmount']['units']} a month")
        self.assertEqual(self.item(self.plan(other)).change, "keep")

    def test_the_one_that_a_person_made_is_kept(self):
        plan = self.plan(self.pipeline())
        theirs = {**json.loads(plan.files["spending-limit.json"]), "displayName": "My limit", "name": f"{BILLING}/budgets/mine",
                  "amount": {"specifiedAmount": {"currencyCode": "USD", "units": "5"}}}
        self.cloud.budgets[theirs["name"]] = theirs
        self.cloud.on |= {"billingbudgets": 0.0}
        plan = self.plan(self.pipeline())
        self.assertEqual((self.item(plan).change, self.item(plan).name), ("keep", "USD 5 a month"))
        self.assertIn("The spending limit of this project is USD 5 a month. With this pipeline it may be too low: 30 is safer.", plan.warnings)
        self.removed(self.create(self.pipeline(), plan))
        self.assertEqual(self.cloud.budgets, {theirs["name"]: theirs})

    def test_with_another_system_in_cloud_run_it_only_e_mails(self):
        self.cloud.on |= {"run": 0.0}
        self.cloud.things["services/shop"] = {"metadata": {"name": "shop", "labels": {}, "generation": 1}, "spec": {}, "ready": {"name": "shop-1"},
                                              "revision": {"name": "shop-1", "trouble": ""}, "url": "https://shop.run.app"}
        plan = self.plan(self.pipeline())
        self.assertIn("It stops nothing: something else here uses Cloud Run", self.item(plan).detail)
        self.create(self.pipeline(), plan)
        (budget,) = self.cloud.budgets.values()
        self.assertNotIn("spendCap", budget)

    def test_another_currency(self):
        self.cloud.billing |= {"currency": "BRL", "rate": 5.4}
        self.assertRegex(self.item(self.plan(self.pipeline())).name, r"^BRL \d+ a month$")

    def test_without_access_to_billing_the_rest_goes_on(self):
        self.cloud.billing["can"] = False
        plan = self.plan(self.pipeline())
        self.assertFalse([item for item in plan.items if item.service == "Spending limit"])
        self.assertTrue([one for one in plan.warnings if one.startswith("Racky cannot set a spending limit in Google")])
        self.create(self.pipeline(), plan)
        self.assertEqual(self.cloud.budgets, {})

    def test_a_limit_that_google_refuses_does_not_undo_the_rest(self):
        pipeline = self.pipeline()
        plan = self.plan(pipeline)
        self.cloud._capped = lambda body: self.fail_with(400, "INVALID_ARGUMENT", "Spend caps are not available for resellers.")
        made = self.create(pipeline, plan)
        self.assertEqual(self.said[-1], "The spending limit was not set. Google Cloud Billing refused: Spend caps are not available for "
                                        "resellers. Everything else is done. Plan again to try once more.")
        self.assertEqual(changes(self.plan(pipeline, made)), {self.name_of(plan): "create"})

    def fail_with(self, *wrong):
        raise Wrong(*wrong)

    def name_of(self, plan):
        return f"Spending limit {self.item(plan).name}"


class Removing(Case):
    def test_everything_goes_and_the_project_is_as_before(self):
        empty = self.cloud.picture()
        made = self.made(self.pipeline(nodes=MAPS))
        plan = self.removed(made)
        self.assertEqual({item.change for item in plan.items}, {"delete"})
        self.assertEqual(plan.cost, "Nothing after this")
        self.assertEqual(without_services(self.cloud.picture()), without_services(empty))
        self.assertEqual(self.deployer.removal("hotel-prices", made, True).items, ())

    def test_everything_that_will_run_is_written(self):
        made, ran = self.made(self.pipeline(nodes=MAPS)), len(self.gcloud.changes())
        plan = self.removed(made)
        self.assertEqual(self.gcloud.changes()[ran:], [argv_of(line) for line in lines(plan)])

    def test_the_data_stays_unless_the_person_wants_it_gone(self):
        made = self.made()
        plan = self.removed(made, data=False)
        self.assertEqual(changes(plan, but="delete"), {f"Firestore {BASE}": "keep", f"Cloud Storage {NUMBER}-{BASE}": "keep"})
        self.assertEqual(plan.cost, "A few cents a month for what stays")
        self.assertEqual({key for key in self.cloud.things if AGENT not in key}, {f"databases/{BASE}", f"b/{NUMBER}-{BASE}"})
        self.assertIn(f"code/{made.version}.zip", self.cloud.objects[f"{NUMBER}-{BASE}"])
        self.assertNotIn("serviceAccount:", json.dumps(self.cloud.picture()["policies"]))  # de uma conta que não existe mais
        self.assertEqual(set(changes(self.removed(made))), {f"Firestore {BASE}", f"Cloud Storage {NUMBER}-{BASE}"})

    def test_the_other_pipeline_of_the_project_is_not_touched(self):
        other = self.pipeline("stock")
        self.made(other)
        alone, plan = self.cloud.picture(), self.plan(other)
        self.removed(self.made())
        after = self.cloud.picture()
        self.assertEqual({**after, "budgets": []}, {**alone, "budgets": []})
        self.assertEqual({**changes(self.plan(other)), "x": lines(plan)}, {"x": []})

    def test_nothing_happens_without_the_right_yes(self):
        made = self.made()
        plan, before = self.deployer.removal("hotel-prices", made, True), self.everything()
        with self.assertRaises(NotApproved):
            self.deployer.remove(plan, made, Approval("other", "app", time.time()), self.said.append)
        self.assertEqual(self.everything(), before)

    def test_a_removal_that_stops_can_be_repeated(self):
        empty, made = self.cloud.picture(), self.made()
        self.gcloud.trouble["pubsub topics delete"] = ["ERROR: (gcloud.pubsub.topics.delete) FAILED_PRECONDITION: Not now."]
        plan = self.deployer.removal("hotel-prices", made, True)
        with self.assertRaisesRegex(PlaceError, "FAILED_PRECONDITION: Not now. What was not removed yet is still in your account. "
                                                "Remove the pipeline again to go on."):
            self.deployer.remove(plan, made, yes(plan), self.said.append)
        self.assertNotEqual(without_services(self.cloud.picture()), without_services(empty))
        self.removed(made)
        self.assertEqual(without_services(self.cloud.picture()), without_services(empty))

    def test_what_someone_already_deleted_is_not_an_error(self):
        made = self.made(self.pipeline(nodes=MAPS))
        plan = self.deployer.removal("hotel-prices", made, True)
        look = clear._every

        def late(*given):
            """Some no instante entre a pergunta e o comando."""
            found = look(*given)
            for key in (f"clocks/{BASE}", f"services/{BASE}-in", f"jobs/{made.names['job:maps']}", f"secrets/{BASE}_store-main"):
                if key in self.cloud.things:
                    self.cloud._drop(key)
            return found
        with mock.patch.object(clear, "_every", late):
            self.deployer.remove(plan, made, yes(plan), self.said.append)
        self.assertEqual(self.deployer.removal("hotel-prices", made, True).items, ())

    def test_what_is_not_ours_stays(self):
        made = self.made()
        self.cloud.things[f"topics/{BASE}"]["labels"] = {"team": "sales"}
        self.cloud.firestore.databases[BASE][f"projects/{PROJECT}/databases/{BASE}/documents/orders/1"] = {}
        plan = self.removed(made)
        self.assertIn(f"topics/{BASE}", self.cloud.things)
        self.assertEqual(changes(plan, but="delete"), {f"Firestore {BASE}": "keep"})
        self.assertIn("Racky did not write everything that is in it", next(item.detail for item in plan.items if item.service == "Firestore"))

    def test_a_spending_limit_that_is_holding_the_project_stays(self):
        made = self.made()
        (budget,) = self.cloud.budgets.values()
        budget["spendCap"] = {"inputState": "CONFIGURED", "outputState": "ENFORCED"}
        self.assertEqual(changes(self.removed(made), but="delete"), {f"Spending limit USD {budget['amount']['specifiedAmount']['units']} a month": "keep"})
        self.assertEqual(len(self.cloud.budgets), 1)

    def test_a_project_that_was_shut_down(self):
        made = self.made()
        self.cloud.on = {}
        self.assertEqual(self.deployer.removal("hotel-prices", made, True).items, ())


class Reading(Case):
    def test_the_projects_with_the_ones_that_work_first(self):
        more = {"projectNumber": "1", "lifecycleState": "ACTIVE", "can": None}
        self.cloud.projects |= {
            "acme-old": {**more, "projectId": "acme-old", "name": "Acme old", "lifecycleState": "DELETE_REQUESTED", "billing": BILLING},
            "acme-free": {**more, "projectId": "acme-free", "name": "Acme free", "billing": ""},
            "acme-look": {**more, "projectId": "acme-look", "name": "Acme look", "billing": BILLING, "can": ["storage.buckets.create"]},
            "sys-123": {**more, "projectId": "sys-123", "name": "My sheet", "billing": ""}}
        self.assertEqual([(one.id, one.person, one.problem) for one in self.deployer.accounts()], [
            (PROJECT, PERSON, ""), ("acme-free", PERSON, "This project has no billing account yet. Add one in Google Cloud."),
            ("acme-look", PERSON, "You cannot create things here. Ask for the Owner role on this project.")])

    def test_without_a_sign_in(self):
        self.gcloud.person = ""
        for ask, words in ((self.deployer.accounts, "Sign in to Google Cloud."), (lambda: self.deployer.found(ACCOUNT), "Sign in to Google Cloud again.")):
            with self.assertRaises(SignInNeeded) as needed:
                ask()
            self.assertEqual((f"{needed.exception}", needed.exception.command), (words, ["gcloud", "auth", "login"]))

    def test_what_the_project_has(self):
        self.made()
        self.cloud.on |= {"sqladmin": 0.0}
        self.cloud.datasets = [{"datasetReference": {"datasetId": "sales", "projectId": PROJECT}, "location": "US"}]
        self.cloud.things["b/acme-files"] = {"name": "acme-files", "location": "US"}
        self.cloud.things["topics/orders"] = {"name": f"projects/{PROJECT}/topics/orders"}
        self.cloud.databases = [
            {"name": "main", "databaseVersion": "POSTGRES_17", "ipAddresses": [{"type": "PRIMARY", "ipAddress": "34.1.2.3"}]},
            {"name": "inside", "databaseVersion": "POSTGRES_16", "ipAddresses": [{"type": "PRIVATE", "ipAddress": "10.0.0.3"}]},
            {"name": "old", "databaseVersion": "MYSQL_8_0", "ipAddresses": []}]
        self.assertEqual([(one.connector, one.title, one.text, dict(one.config)) for one in self.deployer.found(ACCOUNT)], [
            ("bigquery", "sales", "BigQuery dataset in US", {"project": PROJECT, "dataset": "sales"}),
            ("gcs", "acme-files", "Cloud Storage bucket", {"bucket": "acme-files"}),
            ("postgres", "main", "Postgres on Cloud SQL", {"host": "34.1.2.3", "port": 5432, "database": "postgres"}),
            ("postgres", "inside", "Postgres on Cloud SQL, closed to the internet", {}),
            ("pubsub", "orders", "Pub/Sub topic", {"project": PROJECT, "topic": "orders"})])

    def test_what_the_sign_in_does_not_reach_is_left_out(self):
        self.cloud.things["b/acme-files"] = {"name": "acme-files", "location": "US"}

        def refused(*_):
            raise Wrong(403, "PERMISSION_DENIED", "Access Denied")
        self.cloud._bigquery = refused
        self.assertEqual([one.title for one in self.deployer.found(ACCOUNT)], ["acme-files"])
        self.cloud._storage = refused
        with self.assertRaisesRegex(PlaceError, "Access Denied"):
            self.deployer.found(ACCOUNT)

    def test_what_the_engine_could_not_record(self):
        made = self.made(self.pipeline(nodes=MAPS))
        job = made.names["job:maps"]
        self.cloud.log("services/another", "not ours")
        self.cloud.log(f"services/{BASE}-in", "HTTP 500", request=True, ago=50)
        self.cloud.logs[-1].pop("textPayload")  # só a anotação de um pedido
        self.cloud.log(f"services/{BASE}-work", "Memory limit of 1024 MiB exceeded with 1030 MiB used.", ago=40, request=True)
        self.cloud.log(f"jobs/{job}", "Traceback (most recent call last):\n  File \"x\", line 1\nracky.ports.Unavailable: no answer", ago=30)
        self.cloud.log(f"services/{BASE}-work", "old", ago=5000)
        found = self.deployer.crashes(made, self.cloud.now() - 3600)
        self.assertEqual([(one["where"], one["kind"], one["text"].rpartition("\n")[2]) for one in found], [
            ("maps", "Unavailable", "racky.ports.Unavailable: no answer"),
            ("work", "", "Memory limit of 1024 MiB exceeded with 1030 MiB used.")])
        self.assertAlmostEqual(found[0]["at"], self.cloud.now() - 30, delta=1)


class Program(unittest.TestCase):
    """O `gcloud` como programa de verdade: o primeiro do PATH, com o que recebeu escrito num arquivo."""

    def test_what_it_receives(self):
        with tempfile.TemporaryDirectory() as folder:
            program, heard = Path(folder, "gcloud"), Path(folder, "heard.jsonl")
            program.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                               "said = {'argv': sys.argv[1:], 'stdin': sys.stdin.read(), 'env': {k: v for k, v in os.environ.items() if 'CLOUDSDK' in k}}\n"
                               f"open({str(heard)!r}, 'a').write(json.dumps(said) + '\\n')\nprint('ana@acme.com')\n")
            program.chmod(0o755)
            with mock.patch.dict("os.environ", {"PATH": f"{folder}:/usr/bin:/bin", "CLOUDSDK_CONFIG": folder}):
                gcloud = Command("gcloud", env=session.GCLOUD)
                plan = Plan("gcp", "x", ACCOUNT, "us-central1", "1", (), "", files={session.COMMANDS: "gcloud secrets create 'a b' < x.json\n"})
                opened = session.Session(gcloud).allowed(plan, yes(plan))
                opened.change(session.Order(("secrets", "create", "a b"), "x.json"), '{"a": 1}')
                with self.assertRaises(NotApproved):
                    session.Session(gcloud).change(session.Order(("secrets", "create", "a b"), "x.json"), "")
                with self.assertRaises(NotApproved):
                    opened.change(session.Order(("secrets", "delete", "a b")), "")
            (said,) = map(json.loads, heard.read_text().splitlines())
        self.assertEqual((said["argv"], said["stdin"]), (["secrets", "create", "a b"], '{"a": 1}'))
        self.assertEqual(said["env"], {**session.GCLOUD, "CLOUDSDK_CONFIG": folder})


def argv_of(line: str) -> str:
    return " ".join(shlex.split(line.partition(" < ")[0])[1:])


def without_services(picture):
    """O que fica depois de apagar tudo: os serviços ligados e a conta do próprio Pub/Sub."""
    return {**picture, "on": [], "things": {key: thing for key, thing in picture["things"].items() if AGENT not in key}}
