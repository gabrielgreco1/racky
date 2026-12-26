"""Criar, atualizar, pausar e ler um pipeline no Azure, com o `az` e a assinatura de mentira. O plano está em `test_azure_plan.py`, e apagar
em `test_azure_clear.py`."""

from __future__ import annotations

import dataclasses
import json
import shutil
import time
from unittest import mock

from racky.engine import opening
from racky.places import package
from racky.places.azure import planner
from racky.places.azure.names import RECORD, names
from racky.places.base import Account, Approval, NotApproved, SignInNeeded, Unfinished
from racky.ports import PlaceError
from tests.fakes.azure import cloud, shop
from tests.fakes.azure.account import HOME, SUBSCRIPTION
from tests.fakes.azure.case import ACCOUNT, SECRET, SECRETS, Case, Engine, allowed, yes
from tests.fakes.azure.cli import READS
from tests.fakes.azure.cloud import EMAIL
from tests.fakes.azure.wire import Answer

NAMES = names(SUBSCRIPTION, "shop-orders")
FIRST = ["deployment sub create", "rest", "functionapp deployment source config-zip"]
# O que o `az` 2.92 escreve ao publicar em Flex Consumption, tirado do código dele.
BUSY = "ERROR: There may be an ongoing deployment. Please track your deployment in https://x.scm.azurewebsites.net/api/deployments/latest"
NEW_ADDRESS = ("ERROR: The command failed with an unexpected error. Here is the traceback:\n"
               "ERROR: HTTPSConnectionPool(host='x.scm.azurewebsites.net', port=443): Max retries exceeded with url: "
               "/api/publish?RemoteBuild=true&Deployer=az_cli (Caused by NameResolutionError(\"Failed to resolve "
               "'x.scm.azurewebsites.net'\"))\nTraceback (most recent call last):\n  File \"x.py\", line 1, in x")
NOT_INSTALLED = ("ERROR: Zip deployment failed. {'id': '1', 'status': 3, 'status_text': '', 'complete': True}. "
                 "These are the deployment logs: \n"
                 '[{"log_time": "2026-12-24T03:00:00Z", "message": "Running oryx build...", "type": 0}, '
                 '{"log_time": "2026-12-24T03:00:09Z", "message": "ERROR: Could not find a version that satisfies the requirement '
                 'pandaz==9.9 (from versions: none)\\nERROR: No matching distribution found for pandaz==9.9 | Exit code: 1 | '
                 'Please review your requirements.txt", "type": 1}]')


class Accounts(Case):
    def test_each_subscription_says_what_it_lacks(self):
        def other(id, **changes):
            return {"id": id, "name": id, "state": "Enabled", "cloudName": "AzureCloud",
                    "tenantId": self.cloud.tenant, "user": {"name": EMAIL}, **changes}
        self.cloud.others = [other("old-trial", state="Disabled"), other("china", cloudName="AzureChinaCloud")]
        self.assertEqual(self.deployer.accounts(), [
            ACCOUNT,
            Account("azure", "old-trial", "old-trial", EMAIL, choice="old-trial",
                    problem="Azure says this subscription is disabled. Look at it in portal.azure.com."),
            Account("azure", "china", "china", EMAIL, choice="china", problem="Racky works with the public Azure only.")])
        self.assertEqual(self.az.changed, [])

    def test_who_cannot_give_permissions_is_told_before_anything(self):
        """É o papel Contributor: cria tudo, menos as permissões que o pipeline precisa."""
        self.cloud.account.rules = [{"actions": ["*"],
                                     "notActions": ["Microsoft.Authorization/*/Delete", "Microsoft.Authorization/*/Write"]}]
        account = self.deployer.accounts()[0]
        self.assertEqual(account.problem, "You cannot give permissions here. Ask for the Owner role on this subscription.")
        with self.assertRaisesRegex(PlaceError, "Ask for the Owner role"):
            self.deployer.plan(self.pipeline(), account, None)

    def test_without_a_sign_in_the_screen_gets_the_command_that_fixes_it(self):
        self.az.signed_in = False
        with self.assertRaises(SignInNeeded) as none:
            self.deployer.accounts()
        self.az.signed_in = True
        self.az.trouble = lambda command: "ERROR: AADSTS700082: expired.\nInteractive authentication is needed. Please run:\naz login" \
            if command == "account get-access-token" else None
        with self.assertRaises(SignInNeeded) as expired:
            self.deployer.accounts()
        self.assertEqual([one.exception.command for one in (none, expired)], [["az", "login"]] * 2)
        self.assertEqual([str(one.exception) for one in (none, expired)], ["Sign in to Azure.", "Sign in to Azure again."])

    def test_finds_what_the_person_already_has(self):
        self.made()
        add = self.cloud.account.add
        add("Microsoft.Sql/servers/databases", "acme/master")
        add("Microsoft.Sql/servers/databases", "acme/sales")
        add("Microsoft.DBforPostgreSQL/flexibleServers", "warehouse")
        add("Microsoft.Storage/storageAccounts", "acmefiles", kind="StorageV2", sku={"name": "Standard_LRS", "tier": "Standard"})
        add("Microsoft.Storage/storageAccounts/queueServices/queues", "acmefiles/default/orders")
        add("Microsoft.Storage/storageAccounts", "acmedisks", kind="FileStorage", sku={"name": "Premium_LRS", "tier": "Premium"})
        found = self.deployer.found(ACCOUNT)
        self.assertEqual([(one.logo, one.title, one.text, one.connector, dict(one.config)) for one in found], [
            ("azure_sql", "sales", "Azure SQL on acme", "azure_sql", {"host": "acme.database.windows.net", "database": "sales"}),
            ("azure_postgres", "warehouse", "Azure Database for PostgreSQL", "postgres", {"host": "warehouse.postgres.database.azure.com"}),
            ("azure_storage", "acmefiles", "Storage account", "azure_blob", {"account": "acmefiles"}),
            ("azure_queue", "orders", "Queue in acmefiles", "azure_queue", {"account": "acmefiles", "queue": "orders"}),
            ("azure_storage", "acmedisks", "Storage account", "azure_blob", {"account": "acmedisks"})])


class Approvals(Case):
    def test_nothing_is_created_without_a_yes_to_this_very_plan(self):
        pipeline = self.pipeline()
        plan = self.plan(pipeline)
        for wrong, why in ((Approval("other", "app", time.time()), "changed after it was approved"),
                           (Approval(plan.hash, "app", time.time() - 1801), "older than 30 minutes")):
            with self.assertRaisesRegex(NotApproved, why):
                self.deployer.create(pipeline, plan, wrong, SECRETS, self.said.append, self.saved.append)
        with self.assertRaisesRegex(NotApproved, "The code changed after this plan was made"):
            self.follow(self.with_new_code(), plan)
        self.assertEqual((self.az.changed, self.cloud.account.resources, self.saved), ([], {}, []))

    def test_another_person_signed_in_stops_everything(self):
        """Quem leu o plano foi uma, e o `az` agora usaria a conta de outra."""
        pipeline, made = self.pipeline(), self.made()
        creation, removal = self.plan(pipeline, made), self.deployer.removal("shop-orders", made, True)
        with_another = {
            "in the same company": lambda: setattr(self.cloud, "token", lambda audience, expires: cloud.token(audience, "bob", expires)),
            "in another": lambda: setattr(self.az, "trouble", lambda command: "ERROR: The subscription doesn't exist in cloud 'AzureCloud'.")}
        for who, signs_in in with_another.items():
            signs_in()
            with self.subTest(who), self.assertRaisesRegex(NotApproved, f"^Azure is signed in with another account now. Sign in as {EMAIL}, or make"):
                self.follow(pipeline, creation)
            with self.subTest(who), self.assertRaisesRegex(NotApproved, "signed in with another account"):
                self.deployer.remove(removal, made, yes(removal), self.said.append, self.saved.append)
        self.assertEqual((self.az.changed, self.saved), ([], []))

    def test_the_yes_to_one_plan_opens_nothing_else(self):
        self.create(current=self.made())
        with self.assertRaisesRegex(NotApproved, "nobody approved it"):
            self.deployer._session.run("group", "delete", "--name", NAMES["group"], "--yes", account=SUBSCRIPTION, changes=True)

    def test_a_plan_only_goes_through_its_own_door(self):
        made, pipeline = self.made(), self.pipeline()
        removal, creation = self.deployer.removal("shop-orders", made, True), self.plan(pipeline, made)
        with self.assertRaises(NotApproved):
            self.follow(pipeline, removal)
        with self.assertRaises(NotApproved):
            self.deployer.remove(creation, made, yes(creation), self.said.append, self.saved.append)
        self.assertEqual(self.az.changed, [])


class Create(Case):
    def test_the_first_time_everything_is_created_and_answers(self):
        pipeline = self.pipeline()
        made = self.create(pipeline)
        self.assertEqual(self.az.changed, FIRST)
        self.assertEqual((made.place, made.pipeline, made.account, made.region), ("azure", "shop-orders", ACCOUNT, "eastus2"))
        self.assertEqual(made.version, package.version(planner.content(pipeline)))
        self.assertEqual(made.address, f"https://{NAMES['app']}.azurewebsites.net")
        self.assertEqual({name: value for name, value in made.names.items() if name in NAMES},
                         {name: value for name, value in NAMES.items() if name not in ("job", "environment")})
        self.assertEqual(self.said, ["Creating everything on the list. This takes a few minutes", "Setting the budget e-mail",
                                     "Saving the sign-in shop-acme", "Publishing the code. This takes two or three minutes",
                                     "Saving the code that runs", "Waiting for the pipeline to answer", "Starting it"])
        self.assertEqual(self.deployer.connect(made).secrets.get("shop-acme"), allowed(pipeline)["shop-acme"])

    def test_at_the_end_the_record_stays_with_the_data_and_the_pipeline_is_told_to_start(self):
        """A cópia é por onde outro Mac o assume. O endereço de cada webhook só entra no app de lá de dentro, onde a credencial está."""
        pipeline = self.pipeline()
        made = self.create(pipeline)
        self.assertEqual(json.loads(self.deployer.connect(made).files.get(RECORD)), json.loads(json.dumps(dataclasses.asdict(made))))
        self.assertEqual((made.state, made.code), ("ready", package.digest(planner.content(pipeline))))
        self.host.work()
        self.assertEqual(Engine.done, opening.opening(pipeline, made.address, made.version))
        self.assertEqual([one["t"] for one in Engine.done], ["hook", "poll"])

    def test_the_record_is_written_before_and_after_each_thing(self):
        """Se o app fechar no meio, nada fica na conta sem ninguém saber."""
        nascent = {}

        def look(what):
            nascent[what] = [thing["kind"] for thing in self.saved[-1].things if thing["state"] == "making"]
        self.az.trouble = lambda command: None if command in READS else look(command)
        self.cloud.refuse = lambda asked: look("vault") if (asked.service, asked.method) == ("vault", "PUT") else None
        self.create()
        whole = ["group", "identity", "storage", "vault", "app", "plan", "logs", "insights"]
        self.assertEqual(nascent, {"deployment sub create": ["record", *whole], "rest": ["budget"], "vault": ["sign-in"], FIRST[-1]: []})
        self.assertEqual({one.state for one in self.saved[:-1]}, {"creating"})
        last = self.saved[-1]
        self.assertEqual((last.state, {thing["state"] for thing in last.things}), ("ready", {"made"}))
        self.assertEqual([thing["kind"] for thing in last.things], ["record", *whole, "budget", "sign-in", "address"])
        self.assertLessEqual({thing["id"].lower() for thing in last.things if thing["kind"] in whole}, set(self.cloud.account.resources))

    def test_no_secret_goes_to_a_command_the_plan_or_the_record(self):
        pipeline = self.pipeline()
        plan = self.plan(pipeline)
        made = self.follow(pipeline, plan)
        told = [json.dumps(self.az.ran), json.dumps(dataclasses.asdict(plan)), *(json.dumps(dataclasses.asdict(one)) for one in (made, *self.saved)), *self.said,
                *(str(data) for content in self.az.packages for data in content.values())]
        self.assertEqual([one for one in told if SECRET in one], [])

    def test_every_command_says_which_subscription_and_asks_for_json(self):
        self.create()
        for arguments in self.az.ran:
            self.assertEqual(arguments[-2:], ["--output", "json"])
            self.assertTrue("--subscription" in arguments or arguments[:2] == ["account", "list"], arguments)

    def test_doing_it_again_changes_nothing(self):
        pipeline, made = self.pipeline(), self.made()
        before = json.dumps(self.cloud.account.resources, sort_keys=True)
        self.cloud.pass_time(3600)
        plan = self.plan(pipeline, made)
        self.assertEqual(self.changes(plan), {})
        again = self.follow(pipeline, plan)
        self.assertEqual((self.az.changed, self.said), ([], ["Saving the sign-in shop-acme", "Saving the code that runs", "Starting it"]))
        self.assertEqual(json.dumps(self.cloud.account.resources, sort_keys=True), before)
        self.assertEqual(dataclasses.replace(again, at=made.at), made)

    def test_new_code_is_one_change_and_no_command(self):
        """O motor que já está lá troca o código sozinho, em segundos."""
        made, _ = self.made(), self.pipeline()
        pipeline = self.with_new_code()
        plan = self.plan(pipeline, made)
        self.assertEqual((plan.does, self.changes(plan)), ("code", {"update": [f"Code {plan.version}"]}))
        after = self.follow(pipeline, plan, {})
        self.assertEqual(self.az.changed, [])
        self.assertEqual((after.version, after.code, after.names, after.address), (plan.version, plan.code, made.names, made.address))
        self.assertNotEqual(after.version, made.version)
        place = self.deployer.connect(after)
        self.assertEqual((place.state.get("meta", "code").data["version"], place.files.get(f"code/{after.version}.zip") is not None), (plan.version, True))

    def test_a_new_racky_is_published_and_the_pipeline_answers_before_it_counts(self):
        """O motor não troca a si mesmo."""
        made, engine = self.made(), self.root / "engine"
        shutil.copytree(package.ENGINE, engine)
        shop.write(engine / "engine/newer.py", "")
        with mock.patch.object(package, "ENGINE", engine):
            after = self.create(current=made)
            self.assertEqual(self.az.changed, ["functionapp deployment source config-zip"])
            self.assertIn("Waiting for the pipeline to answer", self.said)
            self.assertEqual(self.changes(self.plan(self.pipeline(), after)), {})
            self.az.ran.clear()
            new = self.create(self.with_new_code(), after)
        self.assertEqual((self.az.changed, new.names["published"]), ([], after.version))

    def test_a_pipeline_that_stops_receiving_loses_the_function_that_receives(self):
        made = self.made()
        self.create(self.pipeline(source={"start": {"every": "6h"}}), made)
        self.assertEqual((self.az.changed, self.cloud.account.functions), (["functionapp deployment source config-zip"], ["clock", "work"]))

    def test_the_published_code_is_the_one_in_the_files_and_the_one_the_engine_looks_for(self):
        """O motor troca de código por `meta/code`: um conserto antigo ali desfaria a publicação nova."""
        made = self.made()
        place = self.deployer.connect(made)
        kept, now = place.files.get(f"code/{made.version}.zip"), place.state.get("meta", "code").data
        sent = dict(self.az.packages[-1])
        self.assertEqual(sent.pop("version.txt"), made.version.encode())
        self.assertEqual((kept, package.version(sent)), (package.pack(sent), made.version))
        self.assertEqual((now["version"], now["by"], now["why"]), (made.version, "app", "published"))

    def test_the_package_has_what_azure_looks_for_and_nothing_else(self):
        self.made()
        found = set(self.az.packages[-1])
        self.assertLessEqual({"host.json", "function_app.py", "requirements.txt", "version.txt", "pipeline/pipeline.json",
                              "racky/engine/worker.py", "racky/places/azure/entry.py", "racky/places/azure/ports.py"}, found)
        self.assertEqual([name for name in found if "tests" in name or "infra/" in name or "/control/" in name or "places/aws" in name], [])
        self.assertIn(b"--only-binary :all:\nazure-functions==2.4.0\n", self.az.packages[-1]["requirements.txt"])


class SignIns(Case):
    def renew(self, made, **document):
        """O pipeline trocou o token sozinho."""
        self.deployer.connect(made).secrets.put("shop-acme", document)

    def kept(self, made):
        return self.deployer.connect(made).secrets.get("shop-acme")

    def test_the_old_token_of_the_mac_never_replaces_the_one_the_pipeline_renewed(self):
        old = {"token": "1", "signed_in_at": 100, "renewed_at": 100}
        made = self.create(secrets={"shop-acme": old})
        new = {**self.kept(made), "token": "2", "renewed_at": 900}
        self.renew(made, **new)
        self.create(current=made, secrets={"shop-acme": old})
        self.assertEqual(self.kept(made), new)

    def test_but_a_new_app_the_person_allowed_still_gets_in(self):
        """Quem diz para quais apps a credencial serve é o Mac; o token que vale continua sendo o do pipeline."""
        old = {"token": "1", "signed_in_at": 100, "renewed_at": 100}
        made = self.create(secrets={"shop-acme": old})
        self.renew(made, **{**self.kept(made), "token": "2", "renewed_at": 900})
        self.create(self.pipeline(sheet={"connection": "shop-acme"}, sheet_auth=True), made, {"shop-acme": old})
        self.assertEqual((self.kept(made)["token"], [one["app"] for one in self.kept(made)["for"]]), ("2", ["sheet", "shop"]))

    def test_a_new_sign_in_replaces_it(self):
        made = self.create(secrets={"shop-acme": {"token": "1", "signed_in_at": 100, "renewed_at": 100}})
        self.renew(made, token="2", signed_in_at=100, renewed_at=900)
        self.create(current=made, secrets={"shop-acme": {"token": "3", "signed_in_at": 200}})
        self.assertEqual(self.kept(made)["token"], "3")

    def test_the_same_document_is_not_written_again(self):
        self.create(current=self.made())
        self.assertEqual([len(versions) for versions in self.cloud.vault.secrets.values()], [1])

    def test_a_long_one_gets_there_whole(self):
        """Os cookies de um site passam dos 25 KB que o Key Vault aceita."""
        made = self.create(secrets={"shop-acme": {**SECRETS["shop-acme"], "cookies": "c" * 60_000}})
        self.assertEqual(self.kept(made)["cookies"], "c" * 60_000)

    def test_says_which_one_is_missing(self):
        self.create(secrets={})
        self.assertIn("Still without a sign-in: shop-acme. What comes from there waits for it.", self.said)


class Steps(Case):
    """Os nós longos ou com navegador, que rodam num contêiner."""

    def test_the_container_comes_with_the_first_node_that_needs_it_and_goes_with_the_last(self):
        made, heavy = self.made(), self.pipeline(**shop.PORTAL)
        plan = self.plan(heavy, made)
        self.assertEqual(self.changes(plan), {
            "create": [f"Container job {NAMES['job']}", f"Container environment {NAMES['environment']}"],
            "update": [f"Function App {NAMES['app']}", "Permissions This pipeline", f"Code {plan.version}"]})
        with_job = self.create(heavy, made)
        self.assertEqual((with_job.names["job"], self.deployer.connect(with_job).jobs is not None), (NAMES["job"], True))
        plain = self.pipeline()
        plan = self.plan(plain, with_job)
        self.assertEqual(self.changes(plan), {"update": [f"Function App {NAMES['app']}", f"Code {plan.version}"],
                                              "delete": [f"Not used any more {NAMES['job']}", f"Not used any more {NAMES['environment']}"]})
        without = self.create(plain, with_job)
        self.assertEqual(without.names, made.names)
        self.assertEqual(self.az.changed[-1], "resource delete")
        self.assertEqual([one for one in self.cloud.account.resources if "/microsoft.app/" in one], [])
        self.assertEqual(self.changes(self.plan(plain, without)), {})


class Azure(Case):
    """O que o Azure faz de propósito e parece defeito."""

    def test_a_new_permission_takes_minutes_to_be_worth_something(self):
        def refuse(asked):
            early = self.cloud.ahead < 200 and asked.service in ("vault", "blob", "queue")
            return Answer(403, {"error": {"code": "ForbiddenByRbac"}}) if early else None
        self.cloud.refuse = refuse
        made = self.create()
        self.assertTrue(made.version)
        self.assertTrue(any("This is normal right after creating. Trying again in 5 seconds." in one for one in self.said))

    def test_a_permission_that_never_comes_stops_after_ten_minutes(self):
        self.cloud.refuse = lambda asked: Answer(403, {"error": {"code": "ForbiddenByRbac"}}) if asked.service == "vault" else None
        stopped = self.stops(self.pipeline())
        self.assertIn("did not give permission (403 ForbiddenByRbac)", str(stopped))
        self.assertGreater(self.cloud.ahead, 540)
        self.assertLessEqual(self.cloud.ahead, 600)

    def test_a_publication_that_azure_was_too_busy_for_is_sent_again(self):
        left = [2]

        def trouble(command):
            if command == "functionapp deployment source config-zip" and left[0]:
                left[0] -= 1
                return BUSY if left[0] else NEW_ADDRESS
        self.az.trouble = trouble
        self.assertTrue(self.create().version)
        self.assertEqual(self.az.changed.count("functionapp deployment source config-zip"), 3)

    def test_unhealthy_is_only_an_opinion_and_the_check_decides(self):
        self.az.grumbles = "ERROR: Deployment was successful but the app appears to be unhealthy. Please check the app logs."
        self.assertTrue(self.create().version)
        self.assertIn("Azure says: Deployment was successful but the app appears to be unhealthy. Please check the app logs. "
                      "Racky checks that itself now.", self.said)

    def test_a_package_that_does_not_install_says_which(self):
        self.az.trouble = lambda command: NOT_INSTALLED if "config-zip" in command else None
        self.assertIn("Azure could not install the packages: No matching distribution found for pandaz==9.9. Check requirements.txt: "
                      "each one needs a ready version for Linux. In your account now: ", str(self.stops(self.pipeline())))

    def test_code_that_does_not_start_brings_the_log_with_it(self):
        self.host.work = lambda: None
        self.cloud.logs.rows = [["2026-12-24T03:00:00Z", "work", "ModuleNotFoundError", "No module named 'pandaz'"]]
        stopped = self.stops(self.pipeline())
        self.assertIn("The code is there, but the pipeline did not answer in 10 minutes. "
                      "Azure wrote: No module named 'pandaz'", str(stopped))

    def test_a_log_that_cannot_be_read_does_not_hide_the_reason(self):
        self.host.work = lambda: None
        self.cloud.refuse = lambda asked: Answer(400, {"error": {"code": "BadArgumentError"}}) if asked.service == "logs" else None
        self.assertRegex(str(self.stops(self.pipeline())),
                         "did not answer in 10 minutes. Racky could not read the log to say why: .*BadArgumentError")

    def test_a_function_azure_did_not_find_is_not_a_success(self):
        real = self.cloud.account.answer

        def answer(asked):
            if asked.path.endswith("/functions"):
                self.cloud.account.functions.clear()
            return real(asked)
        self.cloud.account.answer = answer
        self.assertIn("Azure did not find the function clock, receive, work in the code.", str(self.stops(self.pipeline())))

    def test_a_budget_azure_refuses_does_not_stop_the_rest(self):
        said = 'ERROR: Bad Request({"error":{"code":"400","message":"The subscription is not old enough"}})'
        self.az.trouble = lambda command: said if command == "rest" else None
        self.assertTrue(self.create().version)
        self.assertIn("Azure did not take the budget e-mail: The subscription is not old enough. Everything else goes on. "
                      "Plan again in two days to add it.", self.said)


class InTheMiddle(Case):
    """Parar no meio diz o que ficou, e o plano seguinte continua dali."""

    def fails(self, which, said="ERROR: (InternalServerError) Azure broke here.\nCode: InternalServerError\nMessage: Azure broke here."):
        self.az.trouble = lambda command: said if command == which else None

    def goes_on(self, stopped, pipeline):
        """Planeja de novo com o que sobrou e termina."""
        self.az.trouble = lambda command: None
        made = self.create(pipeline, stopped.deployment)
        self.assertEqual(self.changes(self.plan(pipeline, made)), {})
        return made

    def test_at_the_very_first_step_nothing_exists(self):
        pipeline = self.pipeline()
        self.fails("deployment sub create")
        stopped = self.stops(pipeline)
        self.assertEqual(str(stopped), "Azure broke here. Nothing was created.")
        self.assertEqual((stopped.deployment.version, stopped.deployment.address), ("", ""))
        self.goes_on(stopped, pipeline)

    def test_half_of_the_template(self):
        """O Azure não desfaz: o que nasceu antes do erro fica."""
        pipeline = self.pipeline()
        self.cloud.account.breaks_after = 12
        stopped = self.stops(pipeline)
        self.assertRegex(str(stopped), "^Resource 'x' was disallowed by policy. In your account now: Resource group racky-shop-orders, .*"
                                       f"Storage account {NAMES['storage']}.*Plan again to go on from here, or remove the pipeline.$")
        self.assertNotIn("Function App", str(stopped))
        self.cloud.account.breaks_after = None
        plan = self.plan(pipeline, stopped.deployment)
        self.assertIn(f"Function App {NAMES['app']}", self.changes(plan)["create"])
        self.goes_on(stopped, pipeline)

    def test_the_publication(self):
        pipeline = self.pipeline()
        self.fails("functionapp deployment source config-zip", "ERROR: The scm site is locked")
        stopped = self.stops(pipeline)
        self.assertRegex(str(stopped),
                         f"^The scm site is locked. In your account now: .*Function App {NAMES['app']}.*, or remove the pipeline.$")
        self.assertEqual((stopped.deployment.version, stopped.deployment.address), ("", f"https://{NAMES['app']}.azurewebsites.net"))
        plan = self.plan(pipeline, stopped.deployment)
        self.assertEqual(self.changes(plan), {"create": ["Web address /in/shop", f"Code {plan.version}"]})
        self.goes_on(stopped, pipeline)

    def test_an_update_says_that_the_old_code_still_runs(self):
        made, pipeline = self.made(), self.pipeline(source={"start": {"every": "6h"}})
        self.fails("functionapp deployment source config-zip", "ERROR: The scm site is locked")
        stopped = self.stops(pipeline, made)
        self.assertRegex(str(stopped), "^The scm site is locked. The code from before is still running. In your account now: ")
        self.assertEqual(stopped.deployment.version, made.version)
        self.goes_on(stopped, pipeline)

    def test_an_update_that_adds_things_says_what_is_there(self):
        made, pipeline = self.made(), self.pipeline(**shop.PORTAL)
        self.fails("deployment sub create")
        stopped = self.stops(pipeline, made)
        self.assertRegex(str(stopped), "^Azure broke here. The code from before is still running. In your account now: Resource group ")
        self.assertNotIn("Container job", str(stopped))
        self.goes_on(stopped, pipeline)

    def test_what_is_there_cannot_be_seen(self):
        """Sem saber, nada sai do registro: tudo aquilo pode existir."""
        def answer(asked):
            return Answer(400, {"error": {"code": "Broken"}}) if self.az.changed and asked.service == "arm" else None
        self.cloud.refuse = answer
        self.fails("deployment sub create")
        stopped = self.stops(self.pipeline())
        self.assertRegex(str(stopped), "^Azure broke here. Racky could not see what is in your account now. Plan again to go on")
        self.assertEqual({thing["state"] for thing in stopped.deployment.things}, {"making"})
        self.assertEqual(self.saved[-1], stopped.deployment)

    def test_a_sign_in_that_expires_in_the_middle_can_be_told_apart(self):
        self.fails("functionapp deployment source config-zip", "ERROR: AADSTS70043: expired.\nTo re-authenticate, please run:\naz login")
        stopped = self.stops(self.pipeline())
        self.assertIsInstance(stopped.__cause__, SignInNeeded)
        self.assertIn("Sign in to Azure again. In your account now:", str(stopped))


class Closed(Case):
    """O app fecha, ou o Mac desliga, em qualquer ponto: o registro que ficou basta para continuar e para apagar."""

    def at_every_point(self, kept, then):
        """`then` recebe o registro que ficou, e deixa a conta vazia de novo."""
        pipeline, at = self.pipeline(), 0
        while self.closes(at, kept, lambda: self.create(pipeline)):
            record = self.saved[-1] if self.saved else None
            with self.subTest(at, kept=kept, making=[thing["kind"] for thing in record.things if thing["state"] == "making"] if record else None):
                then(pipeline, record)
                self.assertEqual(self.left(), ([], []))
            at += 1
        self.assertGreater(at, 12)
        self.remove(self.saved[-1])

    def test_a_second_creation_goes_on(self):
        def goes_on(pipeline, record):
            made = self.create(pipeline, record)
            self.assertEqual((made.state, {thing["state"] for thing in made.things}), ("ready", {"made"}))
            self.assertEqual(self.changes(self.plan(pipeline, made)), {})
            self.assertEqual(self.remove(made), [])
        self.at_every_point(False, goes_on)

    def test_a_removal_cleans(self):
        for kept in (False, True):
            self.at_every_point(kept, lambda _, record: self.assertEqual(self.remove(record) if record else [], []))


class InThisAccount(Case):
    """Os pipelines que já estão na conta: é como outro Mac os assume."""

    def test_the_copy_of_the_record_says_everything(self):
        made = self.made()
        self.cloud.account.add("Microsoft.Storage/storageAccounts", "photos")
        self.assertEqual(self.deployer.running(ACCOUNT), [made])
        other = dataclasses.replace(ACCOUNT, person="bob@acme.example")
        self.assertEqual(self.deployer.running(other), [dataclasses.replace(made, account=other)])
        self.assertEqual(self.az.changed, [])

    def test_without_permission_to_read_the_copy_the_group_still_shows_it(self):
        """Quem continuar daqui recebe a permissão, e quem quiser pode apagar."""
        made = self.made()
        self.cloud.refuse = lambda asked: Answer(403, {"error": {"code": "ForbiddenByRbac"}}) if asked.service == "blob" else None
        found, = self.deployer.running(ACCOUNT)
        self.cloud.refuse = lambda asked: None
        self.assertEqual((found.pipeline, found.region, found.state, found.version), ("shop-orders", "eastus2", "creating", ""))
        again = self.create(current=found)
        self.assertEqual((again.state, again.address, again.version), ("ready", made.address, made.version))

    def test_a_creation_that_stopped_and_a_removal_that_kept_the_data(self):
        self.cloud.account.breaks_after = 12
        self.stops(self.pipeline())
        self.cloud.account.breaks_after = None
        found, = self.deployer.running(ACCOUNT)
        self.assertEqual((found.state, "app" in {thing["kind"] for thing in found.things}), ("creating", False))
        self.remove(self.create(current=found), data=False)
        found, = self.deployer.running(ACCOUNT)
        self.assertEqual((found.state, found.version != ""), ("removing", True))
        self.assertEqual((self.remove(found), self.left()), ([], ([], [])))
        self.assertEqual(self.deployer.running(ACCOUNT), [])

    def test_a_removal_that_stopped_does_not_look_ready(self):
        made = self.made()
        self.az.trouble = lambda command: "ERROR: Azure broke here." if self.az.changed.count("resource delete") > 1 else None
        with self.assertRaises(Unfinished):
            self.remove(made, data=False)
        self.az.trouble = lambda command: None
        found, = self.deployer.running(ACCOUNT)
        self.assertEqual((found.state, found.address), ("removing", made.address))

    def test_a_group_the_person_labelled_by_hand_is_not_one(self):
        self.cloud.account.add("Microsoft.Storage/storageAccounts", "photos")
        self.cloud.account.find(f"{HOME}/resourceGroups/other")["tags"] = {"racky-managed": "true", "racky-pipeline": "shop-orders"}
        self.assertEqual(self.deployer.running(ACCOUNT), [])


class Running(Case):
    """Ler, pausar e soltar um pipeline que já existe."""

    def test_reads_what_the_pipeline_wrote_with_the_sign_in_of_the_person(self):
        made = self.made()
        place = self.deployer.connect(made)
        self.assertEqual((place.name, place.pipeline, place.info["address"], place.info["version"]),
                         ("azure", "shop-orders", made.address, made.version))
        place.state.put("run", "1", {"rows": 3})
        self.assertEqual(place.state.get("run", "1").data, {"rows": 3})
        self.assertIsNone(place.jobs)

    def test_pausing_is_a_note_the_engine_reads_and_letting_go_erases_it(self):
        made = self.made()
        state = self.deployer.connect(made).state
        self.deployer.pause(made, True)
        self.assertEqual(state.get("meta", "paused").data["why"], "person")
        self.deployer.pause(made, False)
        self.assertIsNone(state.get("meta", "paused"))
        self.assertEqual(self.az.changed, [])

    def test_crashes_come_from_the_log_of_azure(self):
        made = self.made()
        self.cloud.logs.rows = [["2026-12-24T03:00:00.5Z", "work", "MemoryError", "out of memory"],
                                ["2026-12-24T02:00:00Z", "", None, "Killed"]]
        self.assertEqual(self.deployer.crashes(made, 1_766_500_000), [
            {"at": 1_798_081_200.5, "where": "work", "kind": "MemoryError", "text": "out of memory"},
            {"at": 1_798_077_600.0, "where": "", "kind": "", "text": "Killed"}])
        asked = self.cloud.asked("logs")[-1]
        self.assertEqual(asked.path, f"v1/workspaces/{made.names['workspace']}/query")
        self.assertRegex(asked.json()["timespan"], r"^2025-12-23T14:26:40Z/20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_a_pipeline_that_never_got_a_log_has_no_crashes(self):
        made = dataclasses.replace(self.made(), names={})
        self.assertEqual(self.deployer.crashes(made, 0), [])


if __name__ == "__main__":
    import unittest
    unittest.main()
