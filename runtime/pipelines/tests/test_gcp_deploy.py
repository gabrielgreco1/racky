"""Criar, mudar e apagar um pipeline no Google Cloud, contra uma conta inteira de mentira (`fakes/gcp/cloud.py`)."""

import base64
import dataclasses
import json
import re
import shlex
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from racky.places import package
from racky.places.base import Approval, Command, NotApproved, Plan, SignInNeeded
from racky.places.gcp import clear, record, session
from racky.ports import PlaceError
from tests.fakes.gcp import shop
from tests.fakes.gcp.case import ACCOUNT, Case, changes, lines, yes
from tests.fakes.gcp.cloud import AGENT, BILLING, NEW, PERSON
from tests.fakes.gcp.server import NUMBER, PROJECT
from tests.fakes.gcp.shop import SIGN_INS
from tests.fakes.gcp.wire import Wrong

BASE = "racky-hotel-prices"
WORK, IN, CALL = (f"{BASE}-{which}@{PROJECT}.iam.gserviceaccount.com" for which in ("work", "in", "call"))
BUCKET, DATABASE = f"{NUMBER}-{BASE}", f"projects/{PROJECT}/databases/(default)"
NEWER = {"steps/tidy.py": "def tidy(row):\n    return {**row, 'new': True}\n"}
MAPS = {"maps": {"kind": "step", "after": ["store"], "runs": "browser", "code": "steps/tidy.py", "text": "x", "timeout": 900}}


class Planning(Case):
    def test_it_only_reads(self):
        before = self.everything()
        self.plan(self.pipeline())
        self.assertEqual((self.everything(), self.gcloud.changes()), (before, []))

    def test_each_real_thing_has_its_line(self):
        plan = self.plan(self.pipeline(nodes=MAPS))
        made = self.made(self.pipeline(nodes=MAPS))
        found = {(item.service, item.name) for item in plan.items}
        self.assertLessEqual({
            ("Cloud Run", f"{BASE}-in"), ("Cloud Run", f"{BASE}-work"), ("Cloud Scheduler", BASE), ("Pub/Sub topic", BASE), ("Pub/Sub topic", f"{BASE}_dead"),
            ("Pub/Sub subscription", BASE), ("Pub/Sub subscription", f"{BASE}_dead"), ("Cloud Storage", BUCKET), ("Firestore database", "(default)"),
            ("Firestore", BASE), ("Artifact Registry", BASE), ("Secret Manager", f"{BASE}_store-main"), ("Secret Manager", f"{BASE}_google-acme"),
            ("Service account", f"{BASE}-work"), ("Code", plan.version)}, found)
        self.assertEqual({item.change for item in plan.items}, {"create"})
        # O que se criou é o que foi mostrado: nada a mais na conta, e nada só no papel.
        shown = sorted(item.name for item in plan.items if item.service not in ("Google services", "Sign-in", "Web address", "Code"))
        self.assertEqual(sorted(one["name"].partition("@")[0] for one in made.things), shown)
        self.assertEqual(len([key for key in self.cloud.things if AGENT not in key]) + 1, len(shown))  # o grupo do Firestore não é uma coisa à parte
        self.assertRegex(plan.cost, r"^US\$ \d+ to \d+ a month$")

    def test_the_price_says_what_it_counted(self):
        """Um contêiner só de um nó custa mais que o resto do pipeline inteiro, e o motor o liga nos dois modos."""
        def told(**more):
            plan = self.plan(self.pipeline(**more))
            return max(map(int, re.findall(r"\d+", plan.cost))), plan.warnings[-1]
        few, counts = told()
        self.assertEqual(counts, "The price counts 40,000 events a month.")
        every = {"store": {"start": {"every": "1h"}, "runs": "browser", "timeout": 900}}
        many, counts = told(nodes=every)
        self.assertEqual(counts, "The price counts 40,000 events a month, and 730 times of 5 minutes in a container of its own.")
        self.assertGreater(many, few + 5)
        self.assertGreater(told(nodes=MAPS)[0], few + 5)

    def test_each_sign_in_says_where_it_can_go(self):
        shopify = {**shop.STORE, "hosts": ["{shop}.myshopify.com", "store.example.com"], "settings": [{"name": "shop", "title": "Shop", "on": "connection"}]}
        plan = self.plan(self.pipeline(files={"connectors/store/connector.json": json.dumps(shopify)}))
        self.assertEqual([(item.name, item.detail, item.logo) for item in plan.items if item.service == "Sign-in"], [
            ("store-main", "Your Store sign-in, goes only to store.example.com and your myshopify.com address", "shopify"),
            ("google-acme", "Your Sheet sign-in, goes only to sheets.example.com", "google_sheets")])

    def test_only_the_address_of_a_source_is_open_to_the_internet(self):
        plan = self.plan(self.pipeline(nodes=MAPS))
        self.assertEqual([(item.service, item.name, item.detail) for item in plan.items if item.public],
                         [("Web address", "/in/store", "Open to the internet, for what Store sends. Its key is in the address")])
        closed = self.plan(self.pipeline(nodes={"store": {"start": {"every": "1h"}}}))
        self.assertEqual([item for item in closed.items if item.public or item.name == f"{BASE}-in"], [])

    def test_the_schedule_is_in_the_words_of_the_person(self):
        plan = self.plan(self.pipeline(mode="runs", schedule={"at": "06:00"}, zone="America/Sao_Paulo", nodes={"store": {"start": None}}))
        self.assertEqual([item.detail for item in plan.items if item.service == "Cloud Scheduler"], ["Every day, 06:00, checked every minute"])

    def test_what_cannot_be_undone_is_also_a_warning(self):
        plan = self.plan(self.pipeline())
        self.assertIn("The free database of this project will be created in us-central1. Google never moves it, and every pipeline of this project "
                      "uses it.", plan.warnings)
        made = self.made()
        self.assertFalse([one for one in self.plan(self.pipeline(), made).warnings if "database" in one])
        plan = self.plan(self.pipeline(nodes={"sheet": {"connection": "google-new"}}), made)
        self.assertIn(f"{BASE}_google-acme leaves your account for good, because nothing uses it any more.", plan.warnings)

    def test_everything_that_will_run_is_written_and_no_text_has_a_dash_for_a_pause(self):
        plan = self.plan(self.pipeline(nodes=MAPS))
        made = self.create(self.pipeline(nodes=MAPS), plan)
        self.assertEqual(sorted(self.gcloud.changes()), sorted(argv_of(line) for line in lines(plan)))
        self.assertFalse([line for line in lines(plan) if " beta " in line or " alpha " in line])
        gone, left = self.removed(made)
        for text in (*(item.detail for item in (*plan.items, *gone.items, *left)), *plan.warnings, *gone.warnings, plan.cost, *self.said):
            self.assertNotRegex(text, r" [-–—] |—")

    def test_the_same_input_gives_the_same_plan(self):
        first = self.plan(self.pipeline())
        self.deployer = self.new_deployer()
        self.assertEqual(self.plan(self.pipeline()).hash, first.hash)
        self.assertNotEqual(self.plan(self.pipeline(limits={"events_per_day": 10})).hash, first.hash)
        made = self.made()
        self.assertEqual(self.plan(self.pipeline(), made).hash, self.plan(self.pipeline(), made).hash)
        self.assertEqual(self.deployer.removal("hotel-prices", made, True).hash, self.deployer.removal("hotel-prices", made, True).hash)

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
        self.cloud.things[f"b/{BUCKET}"] = {"name": BUCKET, "labels": {"team": "sales"}, "location": "US"}
        self.cloud.objects[BUCKET] = {}
        with self.assertRaisesRegex(PlaceError, "already a bucket called .* and Racky did not create it"):
            self.plan(self.pipeline())

    def test_the_free_database_the_project_already_has_is_used_wherever_it_is(self):
        self.cloud.on |= {"firestore": 0.0}
        theirs = f"{DATABASE}/documents/orders/1"
        self.cloud.things["databases/(default)"] = {"name": DATABASE, "locationId": "nam5", "type": "FIRESTORE_NATIVE", "databaseEdition": "STANDARD"}
        self.cloud.firestore.databases["(default)"] = {theirs: {"fields": {}}}
        plan = self.plan(self.pipeline())
        found = {item.service: item.change for item in plan.items if "Firestore" in item.service}
        self.assertEqual(found, {"Firestore database": "keep", "Firestore": "create"})
        self.removed(self.made())
        self.assertEqual(self.cloud.firestore.databases["(default)"], {theirs: {"fields": {}}})

    def test_a_free_database_of_another_kind_cannot_be_used(self):
        self.cloud.on |= {"firestore": 0.0}
        self.cloud.things["databases/(default)"] = {"name": DATABASE, "locationId": "nam5", "type": "DATASTORE_MODE"}
        with self.assertRaisesRegex(PlaceError, "was made for another kind of use, and Google allows only one. Choose another project"):
            self.plan(self.pipeline())

    def test_a_thing_left_in_another_region(self):
        self.made()
        self.cloud.things[f"b/{BUCKET}"]["location"] = "EUROPE-WEST1"
        with self.assertRaisesRegex(PlaceError, "already in europe-west1"):
            self.plan(self.pipeline())


class Creating(Case):
    def test_nothing_happens_without_the_right_yes(self):
        pipeline = self.pipeline()
        plan, before = self.plan(pipeline), self.everything()
        old = Approval(plan.hash, "app", time.time() - 1801)
        for approval in (Approval("other", "app", time.time()), old):
            with self.assertRaises(NotApproved):
                self.deployer.create(pipeline, plan, approval, SIGN_INS, self.said.append, self.saved.append)
        self.assertEqual((self.everything(), self.gcloud.changes(), self.said, self.saved), (before, [], [], []))

    def test_another_person_signed_in_stops_everything(self):
        pipeline = self.pipeline()
        plan, before = self.plan(pipeline), self.everything()
        self.gcloud.person = "bob@acme.com"
        with self.assertRaisesRegex(NotApproved, "This plan is for ana@acme.com, and the sign-in of Google Cloud is now bob@acme.com. Review it again"):
            self.create(pipeline, plan)
        self.assertEqual((self.everything(), self.gcloud.changes(), self.saved), (before, [], []))
        self.gcloud.person = PERSON
        made = self.create(pipeline, plan)
        gone, before = self.deployer.removal("hotel-prices", made, True), self.everything()
        self.gcloud.person = "bob@acme.com"
        with self.assertRaises(NotApproved):
            self.remove(gone, made)
        self.assertEqual(self.everything(), before)

    def test_the_first_time(self):
        made = self.made()
        self.assertEqual((made.place, made.pipeline, made.account, made.region), ("gcp", "hotel-prices", ACCOUNT, "us-central1"))
        self.assertEqual(made.address, f"https://{BASE}-in-{NUMBER}.us-central1.run.app")
        place = self.deployer.connect(made)
        self.assertEqual(place.state.get("meta", "code").data["version"], made.version)
        self.assertEqual(place.state.get("meta", "code").data["by"], "app")
        self.assertIsNotNone(place.files.get(f"code/{made.version}.zip"))
        self.assertEqual(place.secrets.get("google-acme"), SIGN_INS["google-acme"])
        self.assertEqual((made.state, {one["state"] for one in made.things}), ("ready", {"made"}))
        self.assertEqual(self.saved[-1], made)

    def test_at_the_end_the_record_is_in_the_account_and_the_first_work_is_in_the_queue(self):
        made = self.made()
        place = self.deployer.connect(made)
        self.assertEqual(dataclasses.replace(record.read(place.files, ACCOUNT), at=made.at), made)
        bodies = [json.loads(base64.b64decode(one["message"]["data"]))["body"] for one in self.cloud.subscriptions[BASE]["messages"]]
        waiting = sorted((one["t"], one["source"], one.get("base", "")) for one in bodies)
        self.assertEqual(waiting, [("hook", "store", made.address), ("poll", "store", "")])
        self.cloud.sleep(5)
        self.assertEqual(place.secrets.get("webhook-store")["registered"], {"id": "1"})

    def test_each_thing_is_written_down_before_and_after_it_is_made(self):
        pipeline, seen = self.pipeline(nodes=MAPS), {}

        def save(deployment):
            self.saved.append(deployment)
            for one in deployment.things:
                place = {"account": "serviceAccounts", "bucket": "b", "repository": "repositories", "clock": "clocks"}.get(one["kind"], f"{one['kind']}s")
                seen.setdefault((one["kind"], one["name"]), []).append((one["state"], f"{place}/{one['name']}" in self.cloud.things))
        plan = self.plan(pipeline)
        self.deployer.create(pipeline, plan, yes(plan), SIGN_INS, self.said.append, save)
        self.assertEqual({one.state for one in self.saved[:-1]}, {"creating"})
        for thing, moments in seen.items():
            if thing[0] != "documents":
                self.assertEqual(list(dict.fromkeys(moments)), [("making", False), ("made", True)], thing)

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
            ("projects", "datastore.user", "database"), ("topics", "pubsub.publisher", ""), ("b", "storage.objectViewer", "code"),
            ("b", "storage.objectUser", "queue"), ("secrets", "secretmanager.secretAccessor", "")})
        self.assertEqual(rights[WORK], {
            ("projects", "datastore.user", "database"), ("topics", "pubsub.publisher", ""), ("b", "storage.objectViewer", "code"),
            ("b", "storage.objectUser", "not_code"), ("secrets", "secretmanager.secretAccessor", ""),
            ("secrets", "secretmanager.secretVersionManager", ""), ("jobs", "run.jobsExecutorWithOverrides", ""), ("jobs", "run.viewer", "")})
        self.assertEqual({key for key, *_ in rights[AGENT]}, {"serviceAccounts", "topics", "subscriptions"})
        held = {key for key, policy in self.cloud.policies.items() if any(f"serviceAccount:{IN}" in one["members"] for one in policy["bindings"])}
        self.assertNotIn(f"secrets/{BASE}_google-acme", held)  # quem recebe não abre o login do destino

    def test_a_secret_is_never_in_a_command_a_file_a_phrase_or_the_result(self):
        pipeline = self.pipeline()
        plan = self.plan(pipeline)
        made = self.create(pipeline, plan)
        kept = self.cloud.objects[BUCKET]["racky/deployment.json"][0].decode()
        seen = json.dumps([self.gcloud.ran, dataclasses.asdict(plan), [dataclasses.asdict(one) for one in (made, *self.saved)], kept, self.said,
                           self.cloud.things, self.cloud.firestore.databases, list(self.cloud.objects[BUCKET])], default=str)
        for number in (1, 2, 3):
            self.assertNotIn(f"very-secret-{number}", seen)

    def test_a_second_time_changes_nothing(self):
        pipeline, made = self.pipeline(), self.made()
        self.cloud.sleep(5)  # o motor cadastra o endereço no app
        before, ran = self.everything(), len(self.gcloud.changes())
        plan = self.plan(pipeline, made)
        self.assertEqual((changes(plan.items), lines(plan), plan.does), ({}, [], "create"))
        again = self.create(pipeline, plan)
        self.assertEqual((self.everything(), len(self.gcloud.changes())), (before, ran))
        self.assertEqual((again.version, again.names), (made.version, made.names))

    def test_new_code_is_one_change_and_touches_no_resource(self):
        made = self.made()
        pipeline, ran, before = self.pipeline(files=NEWER), len(self.gcloud.changes()), self.cloud.picture()
        plan = self.plan(pipeline, made)
        self.assertEqual((plan.does, [(item.service, item.name, item.change) for item in plan.items]), ("code", [("Code", plan.version, "update")]))
        self.assertEqual(lines(plan), [])
        after = self.create(pipeline, plan)
        self.assertEqual((after.version, after.code, after.state), (plan.version, plan.code, "ready"))
        self.assertEqual((len(self.gcloud.changes()), self.cloud.picture()["things"]), (ran, before["things"]))
        self.assertEqual({one.state for one in self.saved[-3:]}, {"ready"})  # o pipeline nunca deixou de trabalhar
        self.assertEqual(self.deployer.connect(after).state.get("meta", "code").data["version"], after.version)
        self.assertEqual(changes(self.plan(pipeline, after).items), {})

    def test_new_code_the_pipeline_cannot_use_puts_the_old_one_back(self):
        made = self.made()
        self.cloud.containers.refuses = "steps/tidy.py does not open."
        stopped = self.broken(self.pipeline(files=NEWER), made)
        self.assertEqual(f"{stopped}", "The new code could not be used. steps/tidy.py does not open. The code from before is still running. "
                                       "Plan again to go on from here.")
        self.assertEqual((stopped.deployment.code, stopped.deployment.state), (made.code, "ready"))
        self.assertEqual(self.deployer.connect(made).state.get("meta", "code").data["version"], made.version)
        self.assertEqual(changes(self.plan(self.pipeline(), stopped.deployment).items), {})

    def test_a_new_engine_is_published_again(self):
        made = self.made()
        (self.root / "engine" / "core.py").write_text("newer = True\n")
        plan = self.plan(self.pipeline(), made)
        self.assertEqual((plan.does, changes(plan.items)),
                         ("create", {f"Cloud Run {BASE}-in": "update", f"Cloud Run {BASE}-work": "update", f"Code {plan.version}": "update"}))
        self.assertEqual([line.rpartition("< ")[2] for line in lines(plan)], ["worker.json", "receiver.json"])
        self.assertEqual(self.create(self.pipeline(), plan).version, plan.version)

    def test_going_back_to_an_older_version_is_the_same_as_new_code(self):
        first = self.pipeline()
        made = self.made(first)
        newer = self.made(self.pipeline(files=NEWER), made)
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
        self.cloud.policies[f"projects/{PROJECT}"]["bindings"] = self.cloud.policies[f"projects/{PROJECT}"]["bindings"][:1]
        plan = self.plan(pipeline, made)
        self.assertEqual(changes(plan.items), {f"Pub/Sub topic {BASE}": "update", f"Service account {BASE}-work": "update",
                                               f"Service account {BASE}-in": "update"})
        self.create(pipeline, plan)
        self.assertEqual(changes(self.plan(pipeline, made).items), {})

    def test_what_the_pipeline_stops_using_goes_away(self):
        made = self.made(self.pipeline(nodes=MAPS))
        clean = self.pipeline()
        plan = self.plan(clean, made)
        gone = {name: change for name, change in changes(plan.items).items() if change == "delete"}
        self.assertEqual({name.rpartition(" ")[0] for name in gone}, {"Cloud Run job", "Artifact Registry"})
        after = self.create(clean, plan)
        self.assertFalse([key for key in self.cloud.things if key.startswith(("jobs/", "repositories/"))])
        self.assertFalse([name for name in after.names if name.startswith("job:") or name == "repository"])

    def test_what_it_stopped_using_is_not_forgotten_when_something_fails_before(self):
        made = self.made(self.pipeline(nodes=MAPS))
        clean = self.pipeline()
        self.gcloud.trouble["run services replace"] = ["ERROR: (gcloud.run.services.replace) FAILED_PRECONDITION: Not now."]
        stopped = self.broken(clean, made)
        self.assertLessEqual({("job", made.names["job:maps"]), ("repository", BASE)}, {(one["kind"], one["name"]) for one in stopped.deployment.things})
        self.made(clean, stopped.deployment)
        self.assertFalse([key for key in self.cloud.things if key.startswith(("jobs/", "repositories/"))])

    def test_a_connection_that_changes_names_leaves_no_secret_behind(self):
        made = self.made()
        other = self.pipeline(nodes={"sheet": {"connection": "google-new"}})
        plan = self.plan(other, made)
        self.assertEqual(changes(plan.items)[f"Secret Manager {BASE}_google-acme"], "delete")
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

    def test_a_source_that_leaves_takes_its_address_out_of_the_app_first(self):
        made, order = self.made(), []
        self.cloud.sleep(5)
        vault, ring = self.deployer.connect(made).secrets, self.cloud._ring

        def tick(clock):
            """O que o relógio do motor faz com a fonte que saiu."""
            order.append(f"secrets/{BASE}_webhook-store" in self.cloud.things)
            if order[-1]:
                vault.put("webhook-store", {"key": "k", "address": "x"})
            ring(clock)
        self.cloud._ring = tick
        after = self.made(self.pipeline(nodes={"store": {"start": {"every": "1h"}}}), made)
        self.assertIn(True, order)
        self.assertFalse({f"secrets/{BASE}_webhook-store", f"services/{BASE}-in"} & self.cloud.things.keys())
        self.assertEqual((after.address, [one for one in self.said if "may still have" in one]), ("", []))

    def test_an_app_that_keeps_the_old_address_does_not_hold_the_change(self):
        made = self.made()
        self.cloud.sleep(5)
        self.made(self.pipeline(nodes={"store": {"start": {"every": "1h"}}}), made)
        self.assertIn("The app behind store may still have the old address. Take it out there.", self.said)
        self.assertNotIn(f"secrets/{BASE}_webhook-store", self.cloud.things)

    def test_packages_go_inside_the_package_and_a_code_change_takes_them(self):
        made = self.made(self.pipeline(files={"requirements.txt": "tiny==1.0\n"}))
        content = record.published(self.deployer.connect(made).files, made.code)
        self.assertEqual(content["pipeline/packages/tiny/__init__.py"], b"x = 1\n")
        self.assertEqual(package.digest(self.deployer.content(self.pipeline(files={"requirements.txt": "tiny==1.0\n"}))), made.code)   # o que `plans.py` congela
        plan = self.plan(self.pipeline(files={"requirements.txt": "tiny==1.0\n", **NEWER}), made)
        self.assertEqual((plan.does, lines(plan)), ("code", []))

    def test_a_package_without_a_ready_wheel_says_so(self):
        self.gcloud.trouble["pip install"] = ["  × No solution found when resolving dependencies:\n  ╰─▶ Because tiny has no usable wheels"]
        with self.assertRaisesRegex(PlaceError, "could not be prepared for Linux: No solution found when resolving dependencies: Because tiny has no "
                                                "usable wheels"):
            self.plan(self.pipeline(files={"requirements.txt": "tiny\n"}))
        self.assertEqual(self.gcloud.changes(), [])

    def test_a_paused_pipeline_stays_paused(self):
        pipeline, made = self.pipeline(), self.made()
        receiver = self.cloud.things[f"services/{BASE}-in"]
        self.deployer.pause(made, True)
        self.assertEqual(self.cloud.things[f"services/{BASE}-in"], receiver)  # o endereço continua aberto
        self.assertEqual(self.deployer.connect(made).state.get("meta", "paused").data["why"], "person")
        newer = self.pipeline(files=NEWER)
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

    def test_code_someone_else_published_needs_another_look(self):
        made = self.made()
        plan = self.plan(self.pipeline(files=NEWER), made)
        self.made(self.pipeline(files={"steps/tidy.py": "def tidy(row):\n    return None\n"}), made)
        with self.assertRaisesRegex(NotApproved, "Something changed in your account"):
            self.create(self.pipeline(files=NEWER), plan)

    def test_a_plan_is_only_for_what_it_does(self):
        pipeline, made = self.pipeline(), self.made()
        plan, gone = self.plan(pipeline, made), self.deployer.removal("hotel-prices", made, True)
        with self.assertRaisesRegex(NotApproved, "not a plan to create"):
            self.create(pipeline, gone)
        with self.assertRaisesRegex(NotApproved, "not a plan to remove"):
            self.remove(plan, made)


class Stopping(Case):
    """O que falha no meio: o que é dito, o que ficou e como continuar."""

    REFUSED = "ERROR: (gcloud.{}) FAILED_PRECONDITION: The quota for this project was reached."

    def test_it_says_what_stayed_and_a_new_plan_goes_on_from_there(self):
        pipeline = self.pipeline()
        self.gcloud.trouble["secrets create"] = ["", self.REFUSED.format("secrets.create")]
        stopped = self.broken(pipeline)
        self.assertEqual(f"{stopped}", (
            f"FAILED_PRECONDITION: The quota for this project was reached. In your account now: Service account {BASE}-work, Service account {BASE}-in, "
            f"Service account {BASE}-call, Cloud Storage {BUCKET}, Firestore database (default), Firestore {BASE}, Secret Manager {BASE}_store-main. "
            "Plan again to go on from here, or remove the pipeline."))
        self.assertEqual(stopped.deployment.state, "creating")
        plan = self.plan(pipeline, stopped.deployment)
        half = {f"Service account {BASE}-{which}": "update" for which in ("work", "in", "call")}  # existem, sem as permissões
        self.assertEqual(changes(plan.items, but="create"), {
            f"Cloud Storage {BUCKET}": "update", "Firestore database (default)": "keep", f"Firestore {BASE}": "keep",
            f"Secret Manager {BASE}_store-main": "update", **half})
        self.assertEqual(self.create(pipeline, plan).version, plan.version)

    def test_wherever_a_command_fails_going_on_ends_in_the_same_place(self):
        pipeline, empty = self.pipeline(nodes=MAPS), self.cloud.picture()
        made = self.made(pipeline)
        self.cloud.sleep(5)
        whole, orders = self.cloud.picture(), self.gcloud.changes()
        self.removed(made)
        for order in orders[::3]:
            with self.subTest(order[:70]):
                self.as_new(order)
                stopped = self.broken(pipeline)
                self.assertIn("The quota for this project was reached.", f"{stopped}")
                again = self.made(pipeline, stopped.deployment)
                self.cloud.sleep(5)
                self.assertEqual(self.cloud.picture(), whole)
                self.removed(again)
                self.assertEqual(what_is_ours(self.cloud.picture()), what_is_ours(empty))

    def test_wherever_the_app_closes_the_record_is_enough_to_go_on_or_to_remove(self):
        pipeline, empty = self.pipeline(nodes=MAPS), self.cloud.picture()
        made = self.made(pipeline)
        self.cloud.sleep(5)
        whole, moments = self.cloud.picture(), len(self.saved)
        self.removed(made)
        for moment in range(1, moments):
            goes_on = moment % 4 < 2  # uma coisa ainda por gravar e outra já gravada, para cada caminho
            with self.subTest(moment=moment, goes_on=goes_on):
                self.as_new()
                plan = self.plan(pipeline)
                with self.assertRaises(Closed):
                    self.deployer.create(pipeline, plan, yes(plan), SIGN_INS, self.said.append, self.closes(moment))
                self.deployer, left = self.new_deployer(), self.saved[-1]
                if goes_on:
                    left = self.made(pipeline, left)
                    self.cloud.sleep(5)
                    self.assertEqual(self.cloud.picture(), whole)
                self.removed(left)
                self.assertEqual(what_is_ours(self.cloud.picture()), what_is_ours(empty))

    def closes(self, moment):
        """O app fecha antes de gravar o registro pela vez `moment`: o que acabou de nascer ainda está como "making"."""
        left = iter(range(moment))

        def save(deployment):
            if next(left, None) is None:
                raise Closed
            self.saved.append(deployment)
        return save

    def as_new(self, order=""):
        """Um projeto sem nada, em que este comando é recusado uma vez."""
        self.cloud.on = dict.fromkeys(NEW, 0.0)
        self.cloud.things.pop("databases/(default)", None)
        self.cloud.firestore.databases.clear()
        self.gcloud.trouble = {order: [self.REFUSED.format("x")]} if order else {}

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
        self.assertEqual(changes(self.plan(pipeline, made).items), {})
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

    def test_an_engine_that_does_not_start_leaves_the_old_one_working(self):
        made = self.made()
        self.cloud.containers.breaks = "ModuleNotFoundError: No module named 'pandas'"
        (self.root / "engine" / "core.py").write_text("import pandas\n")
        stopped = self.broken(self.pipeline(), made)
        self.assertEqual(f"{stopped}", "The code did not start in Google Cloud. It wrote: ModuleNotFoundError: No module named 'pandas'. "
                                       "The code from before is still running. Plan again to go on from here.")
        self.assertEqual(stopped.deployment.version, made.version)
        self.assertEqual(self.deployer.connect(made).state.get("meta", "code").data["version"], made.version)
        self.cloud.sleep(120)
        self.assertEqual(self.cloud.containers.heard[-1][1:], ("/tick", 204))
        self.cloud.containers.breaks = ""
        plan = self.plan(self.pipeline(), stopped.deployment)
        self.assertEqual(changes(plan.items), {f"Code {plan.version}": "update", f"Cloud Run {BASE}-work": "update", f"Cloud Run {BASE}-in": "update"})
        self.assertEqual(self.create(self.pipeline(), plan).version, plan.version)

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


class Removing(Case):
    def test_everything_goes_but_the_database_of_the_project(self):
        empty = self.cloud.picture()
        made = self.made(self.pipeline(nodes=MAPS))
        plan, left = self.removed(made)
        self.assertEqual(changes(plan.items, but="delete"), {"Firestore database (default)": "keep"})
        self.assertEqual(plan.cost, "Nothing after this")
        self.assertEqual(what_is_ours(self.cloud.picture()), what_is_ours(empty))
        self.assertEqual([(item.name, item.change, item.detail) for item in left], [("(default)", "keep", "Stays: every pipeline of this project uses it")])
        self.assertEqual([one["kind"] for one in self.saved[-1].things], ["database"])
        self.assertEqual(changes(self.deployer.removal("hotel-prices", made, True).items), {})

    def test_everything_that_will_run_is_written(self):
        made, ran = self.made(self.pipeline(nodes=MAPS)), len(self.gcloud.changes())
        plan, _ = self.removed(made)
        self.assertEqual(self.gcloud.changes()[ran:], [argv_of(line) for line in lines(plan)])

    def test_the_address_leaves_the_app_before_anything_is_deleted(self):
        made = self.made()
        self.cloud.sleep(5)  # o motor cadastra
        began = self.cloud.now()
        _, left = self.removed(made)
        asked, first = (next(place for place, one in enumerate(self.said) if one.startswith(start)) for start in ("Taking the address", "Deleting"))
        self.assertEqual(self.said[asked], "Taking the address of this pipeline out of Store")
        self.assertLess(asked, first)
        self.assertEqual([item.name for item in left], ["(default)"])
        self.assertLess(self.cloud.now() - began, 30)

    def test_an_app_that_keeps_the_address_is_what_the_person_still_has_to_do(self):
        made = self.made()
        self.cloud.sleep(5)
        self.cloud.containers.stuck, began = True, self.cloud.now()
        _, left = self.removed(made)
        self.assertEqual([(item.service, item.name, item.change, item.detail) for item in left if item.change == "delete"], [
            ("Store", "/in/store", "delete",
             "It still sends events to this pipeline. Take the address out there: https://store.example.com/admin/webhooks")])
        self.assertTrue(60 <= self.cloud.now() - began < 90)
        self.assertEqual([key for key in self.cloud.things if AGENT not in key], ["databases/(default)"])  # o resto saiu do mesmo jeito

    def test_an_address_the_person_pasted_is_for_the_person_to_take_out(self):
        by_hand = {**shop.STORE, "receives": {**shop.STORE["receives"], "register": "hand", "where": "Settings"}}
        made = self.made(self.pipeline(files={"connectors/store/connector.json": json.dumps(by_hand)}))
        self.deployer.connect(made).secrets.put("webhook-store", {"key": "k", "address": "x"})
        began = self.cloud.now()
        _, left = self.removed(made)
        self.assertIn("You pasted the address of this pipeline there. Take it out: Settings", [item.detail for item in left])
        self.assertLess(self.cloud.now() - began, 30)  # esperar não adianta

    def test_the_data_stays_unless_the_person_wants_it_gone(self):
        made = self.made()
        plan, left = self.removed(made, data=False)
        stays = {f"Firestore {BASE}": "keep", f"Cloud Storage {BUCKET}": "keep", "Firestore database (default)": "keep"}
        self.assertEqual((changes(plan.items, but="delete"), changes(left, but="")), (stays, stays))
        self.assertEqual(plan.cost, "A few cents a month for what stays")
        self.assertEqual({key for key in self.cloud.things if AGENT not in key}, {"databases/(default)", f"b/{BUCKET}"})
        self.assertIn(f"code/{made.version}.zip", self.cloud.objects[BUCKET])
        self.assertNotIn("serviceAccount:", json.dumps(self.cloud.picture()["policies"]))  # de uma conta que não existe mais
        (kept,) = self.deployer.running(ACCOUNT)  # em outro Mac
        self.assertEqual((kept.state, {one["kind"] for one in kept.things}), ("removing", {"database", "documents", "bucket"}))
        plan, _ = self.removed(kept)
        self.assertEqual(changes(plan.items), {f"Firestore {BASE}": "delete", f"Cloud Storage {BUCKET}": "delete"})
        self.assertIn("Everything this pipeline stored is erased for good. It cannot be undone.", plan.warnings)

    def test_the_other_pipeline_of_the_project_is_not_touched(self):
        other = self.pipeline("stock")
        made = self.made(other)
        self.cloud.sleep(5)
        alone, documents = self.cloud.picture(), dict(self.cloud.firestore.databases["(default)"])
        self.removed(self.made())
        self.assertEqual(self.cloud.picture(), alone)
        kept = self.cloud.firestore.databases["(default)"]
        self.assertTrue(documents)
        self.assertEqual(kept.keys(), documents.keys())
        self.assertEqual(changes(self.plan(other, made).items), {})

    def test_nothing_happens_without_the_right_yes(self):
        made = self.made()
        plan, before = self.deployer.removal("hotel-prices", made, True), self.everything()
        with self.assertRaises(NotApproved):
            self.deployer.remove(plan, made, Approval("other", "app", time.time()), self.said.append, self.saved.append)
        self.assertEqual(self.everything(), before)

    def test_what_did_not_go_is_said_and_can_be_tried_again(self):
        empty, made = self.cloud.picture(), self.made()
        self.gcloud.trouble["pubsub topics delete"] = ["ERROR: (gcloud.pubsub.topics.delete) FAILED_PRECONDITION: Not now."]
        _, left = self.removed(made)
        self.assertEqual([(item.service, item.name, item.detail) for item in left if item.change == "delete"],
                         [("Pub/Sub topic", f"{BASE}_dead", "Not deleted. FAILED_PRECONDITION: Not now.")])
        self.assertEqual(({one["kind"] for one in self.saved[-1].things}, self.saved[-1].state), ({"topic", "database"}, "removing"))
        self.removed(self.saved[-1])
        self.assertEqual(what_is_ours(self.cloud.picture()), what_is_ours(empty))

    def test_a_login_that_ends_in_the_middle_stops_it_and_the_record_knows_what_is_left(self):
        made = self.made()
        self.gcloud.trouble["pubsub topics delete"] = ["ERROR: (gcloud.pubsub.topics.delete) There was a problem refreshing your current auth tokens: "
                                                       "Reauthentication failed. Please run:\n\n  $ gcloud auth login\n"]
        with self.assertRaises(SignInNeeded):
            self.removed(made)
        left = {one["kind"] for one in self.saved[-1].things}
        self.assertEqual((left & {"clock", "service", "topic", "bucket"}, self.saved[-1].state), ({"topic", "bucket"}, "removing"))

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
            left = self.remove(plan, made)
        self.assertEqual([item.name for item in left], ["(default)"])

    def test_what_is_not_ours_stays(self):
        made = self.made()
        self.cloud.things[f"topics/{BASE}"]["labels"] = {"team": "sales"}
        plan, left = self.removed(made)
        self.assertIn(f"topics/{BASE}", self.cloud.things)
        self.assertEqual({item.name: item.detail for item in plan.items if item.change == "keep"}, {
            BASE: "Stays: it does not have the label of this pipeline any more", "(default)": "Stays: every pipeline of this project uses it"})
        self.assertEqual({item.name for item in left}, {BASE, "(default)"})

    def test_what_has_our_label_and_is_not_in_the_record_is_found(self):
        made, empty = self.made(), {}
        lost = dataclasses.replace(made, things=tuple(one for one in made.things if one["kind"] not in ("topic", "account", "clock", "service")))
        plan, left = self.removed(lost)
        self.assertEqual({item.service for item in plan.items if item.detail.startswith("Found, made by Racky. ")},
                         {"Pub/Sub topic", "Service account", "Cloud Scheduler", "Cloud Run"})
        self.assertEqual(([item.name for item in left], what_is_ours(self.cloud.picture())["things"]), (["(default)"], empty))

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

    def test_another_mac_finds_the_pipelines_of_the_project(self):
        self.assertEqual(self.deployer.running(ACCOUNT), [])
        made = self.made()
        self.gcloud.trouble["secrets create"] = [Stopping.REFUSED.format("secrets.create")]
        self.broken(half := self.pipeline("stock"))
        self.cloud.things["b/acme-files"] = {"name": "acme-files", "location": "US", "labels": {"racky-pipeline": "x"}}
        bob = dataclasses.replace(ACCOUNT, person="bob@acme.com")
        self.deployer = self.new_deployer()
        ready, stopped = self.deployer.running(ACCOUNT)
        self.assertEqual((ready.names, ready.things, ready.code, ready.state), (made.names, made.things, made.code, "ready"))
        self.assertEqual((stopped.pipeline, stopped.state, stopped.region), ("stock", "creating", "us-central1"))
        self.assertEqual(self.made(half, stopped).state, "ready")
        self.assertEqual(changes(self.plan(self.pipeline(), ready).items), {})
        self.assertEqual(record.read(self.deployer.connect(made).files, bob).account.person, "bob@acme.com")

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
                order = session.Order(("secrets", "create", "a b"), "x.json")
                with session.Session(gcloud).allowed(plan, yes(plan)) as opened:
                    opened.change(order, '{"a": 1}')
                    with self.assertRaises(NotApproved):  # não está no plano
                        opened.change(session.Order(("secrets", "delete", "a b")), "")
                for closed in (opened, session.Session(gcloud, approved=opened.approved)):  # horas depois, o sim não vale mais
                    with self.assertRaises(NotApproved):
                        closed.change(order, "")
            _, said = map(json.loads, heard.read_text().splitlines())  # o primeiro perguntou quem está com o login
        self.assertEqual((said["argv"], said["stdin"]), (["secrets", "create", "a b"], '{"a": 1}'))
        self.assertEqual(said["env"], {**session.GCLOUD, "CLOUDSDK_CONFIG": folder})


def argv_of(line: str) -> str:
    return " ".join(shlex.split(line.partition(" < ")[0])[1:])


def what_is_ours(picture):
    """Sem o que fica depois de apagar tudo: os serviços ligados, a conta do próprio Pub/Sub e o banco do projeto."""
    stays = lambda key: AGENT in key or key == "databases/(default)"
    return {**picture, "on": [], "things": {key: thing for key, thing in picture["things"].items() if not stays(key)}}


class Closed(BaseException):
    """O app fechou, no meio de tudo."""
