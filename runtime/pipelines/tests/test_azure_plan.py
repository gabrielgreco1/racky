"""O plano do Azure: a lista que a pessoa lê, o preço, os nomes, e tudo o que faz o plano parar antes de criar."""

from __future__ import annotations

import dataclasses
import json
import re
import unittest
from unittest import mock

from racky import model
from racky.places import package
from racky.places.azure import listing, planner, price, wheels
from racky.places.azure.names import names
from racky.places.azure.session import reason
from racky.places.base import Account, CommandFailed
from racky.ports import PlaceError
from tests.fakes.azure import shop
from tests.fakes.azure.account import HOME, SUBSCRIPTION
from tests.fakes.azure.case import ACCOUNT, Case
from tests.fakes.azure.cloud import EMAIL

NAMES = names(SUBSCRIPTION, "shop-orders")
GROUP = f"{HOME}/resourceGroups/{NAMES['group']}"
STORAGE = f"{GROUP}/providers/Microsoft.Storage/storageAccounts/{NAMES['storage']}"
SITE = f"{GROUP}/providers/Microsoft.Web/sites/{NAMES['app']}"
MACHINE = {"resourceId": f"{GROUP}/providers/Microsoft.Compute/virtualMachines/big", "changeType": "Create", "delta": None}
OWNER = f"{HOME}/providers/Microsoft.Authorization/roleDefinitions/8e3af657-a8ff-443c-a75c-2fe8c4bcb635"


class List(Case):
    def test_every_real_thing_is_on_it_in_plain_words(self):
        plan = self.plan(self.pipeline())
        self.assertEqual([(one.service, one.name, one.detail) for one in plan.items], [
            ("Resource group", "racky-shop-orders", "Holds everything below"),
            ("Function App", NAMES["app"], "Receives the events and works on them. Wakes up every minute"),
            ("Functions plan", "racky-shop-orders-plan", "Pay per use. At most 2 machines of 512 MB per function"),
            ("Storage account", NAMES["storage"], "Files, queue and state of this pipeline. None of it is public"),
            ("Blob container", "files", "What arrived and the rows of each run, for 90 days"),
            ("Blob container", "deploy", "The published code"),
            ("Queue", "work", "Each event waits here until it is done"),
            ("Queue", "work-poison", "What was not done in 20 tries, so you can send it again"),
            ("Table", "state", "The rows and events already seen"),
            ("Key Vault", NAMES["vault"], "Holds the sign-ins this pipeline uses"),
            ("Log store", "racky-shop-orders-logs", "Errors, for 30 days. At most 1 GB a day"),
            ("Monitoring", "racky-shop-orders-insights", "Sends errors to the log store. Azure may add its own free alert to it"),
            ("Identity", "racky-shop-orders", "How the pipeline proves who it is, without a password"),
            ("Permissions", "This pipeline", "Reads and writes its own data and sign-ins"),
            ("Permissions", EMAIL, "Lets you see and change the data and sign-ins of this pipeline"),
            ("Sign-in", "shop-acme", "Your Shop sign-in, goes only to shop.example.com"),
            ("Web address", "/in/shop", "Open to the internet, for what Shop sends. Its key is in the address"),
            ("Budget", "racky-shop-orders", f"E-mails {EMAIL} when a month passes 5 and 10, in the money of your bill. It stops nothing"),
            ("Code", plan.version, "0 steps and 2 connectors")])
        self.assertEqual({one.change for one in plan.items}, {"create"})
        self.assertEqual([one.service for one in plan.items if one.public], ["Web address"])
        self.assertEqual((plan.place, plan.pipeline, plan.region, plan.does), ("azure", "shop-orders", "eastus2", "create"))
        self.assertEqual(plan.cost, "Under US$ 4 a month")
        self.assertEqual(plan.warnings, (
            "The price counts 40,000 events a month.",
            "After 20,000 events in a day this pipeline pauses and asks you. What arrives waits, none lost."))

    def test_making_it_only_reads_and_the_same_question_has_the_same_answer(self):
        pipeline = self.pipeline()
        first = self.plan(pipeline)
        self.cloud.pass_time(3600)
        self.assertEqual((self.plan(pipeline).hash, self.az.changed, self.cloud.account.resources), (first.hash, [], {}))
        self.assertTrue(all(one.method == "GET" for one in self.cloud.asked("arm")))

    def test_another_code_limit_or_person_is_another_plan(self):
        plans = [self.plan(self.pipeline()), self.plan(self.with_new_code()), self.plan(self.pipeline(limits={"events_per_day": 100})),
                 self.deployer.plan(self.pipeline(), dataclasses.replace(ACCOUNT, person="bob@acme.example"), None)]
        self.assertEqual(len({plan.hash for plan in plans}), 4)
        self.assertIn("After 100 events in a day this pipeline pauses and asks you.", plans[2].warnings[1])

    def test_a_scheduled_pipeline_has_no_open_door_and_says_when_it_runs(self):
        plan = self.plan(self.pipeline(**shop.SCHEDULED))
        lines = {one.service: one.detail for one in plan.items}
        self.assertEqual([one for one in plan.items if one.public], [])
        self.assertEqual(lines["Function App"], "Runs the steps. Every day, 06:00. Checked every minute")
        self.assertEqual(lines["Functions plan"], "Pay per use. At most 4 machines of 512 MB per function")
        self.assertEqual(lines["Container job"], "Runs Prices, then stops. Starts from the public Python image")
        self.assertEqual(plan.cost, "Under US$ 2 a month")
        self.assertEqual(plan.warnings[0], "The price counts 30 runs a month, 30 seconds for a short step and 5 minutes for a long one.")

    def test_the_person_can_read_the_files_and_no_secret_is_in_them(self):
        plan = self.plan(self.pipeline())
        self.assertEqual(plan.files["stack.json"], (planner.INFRA / "stack.json").read_text(encoding="utf-8"))
        given = {name: one["value"] for name, one in json.loads(plan.files["parameters.json"])["parameters"].items()}
        self.assertEqual((given["names"], given["pipeline"], given["location"]), (NAMES, "shop-orders", "eastus2"))
        self.assertNotIn("webhook_secret", json.dumps(dataclasses.asdict(plan)))

    def test_a_person_without_an_e_mail_gets_no_budget(self):
        plan = self.deployer.plan(self.pipeline(), dataclasses.replace(ACCOUNT, person="a service"), None)
        self.assertEqual(([one for one in plan.items if one.service == "Budget"], plan.facts["budget"]), ([], 0))


class SignIns(Case):
    """Uma linha por credencial copiada para a conta, com todo endereço para onde ela pode ir."""

    def lines(self, *hosts, **changes):
        pipeline = self.pipeline(**changes)
        shop_app = dataclasses.replace(pipeline.connectors["shop"], hosts=tuple(hosts))
        pipeline = dataclasses.replace(pipeline, connectors={**pipeline.connectors, "shop": shop_app})
        return [one.detail for one in listing.sign_ins(pipeline, ())]

    def test_an_address_that_depends_on_the_account_says_the_part_that_never_changes(self):
        self.assertEqual(self.lines("{shop}.myshopify.com", "api.shop.example"),
                         ["Your Shop sign-in, goes only to api.shop.example and your myshopify.com address"])
        self.assertEqual(self.lines("{host}"), ["Your Shop sign-in, goes only to the address you typed when you signed in"])
        self.assertEqual(self.lines(), ["Your Shop sign-in, only checks what arrives and goes nowhere"])

    def test_two_apps_with_the_same_sign_in_are_one_line(self):
        self.assertEqual(self.lines("b.example", sheet={"connection": "shop-acme"}, sheet_auth=True),
                         ["Your Sheet and Shop sign-in, goes only to b.example and shop.example.com"])


class Packages(Case):
    """`requirements.txt` vai pronto para o Linux do Azure, dentro da pasta do pipeline: assim uma troca de código também leva os pacotes."""

    def with_packages(self, text):
        shop.write(self.root / "pipeline/requirements.txt", text)
        return model.load(self.root / "pipeline")

    def test_they_go_inside_the_code(self):
        self.pipeline()
        pipeline = self.with_packages("# to read PDFs\npypdf==6.1.0\n")
        found = planner.content(pipeline)
        self.assertEqual({name: data for name, data in found.items() if name.startswith("pipeline/packages/")},
                         {"pipeline/packages/pypdf/__init__.py": b"VERSION = '6.1.0'", "pipeline/packages/azure.txt": b"# to read PDFs\npypdf==6.1.0\n"})
        self.assertEqual(found["requirements.txt"], planner.LANGUAGE)
        self.assertEqual(package.digest(self.deployer.content(pipeline)), self.plan(pipeline).code)

    def test_the_frozen_copy_of_the_plan_is_used_as_it_is(self):
        self.pipeline()
        found = planner.content(self.with_packages("pypdf==6.1.0\n"))
        frozen = self.root / "frozen"
        for name, data in found.items():
            if name.startswith("pipeline/"):
                (frozen / name).parent.mkdir(parents=True, exist_ok=True)
                (frozen / name).write_bytes(data)
        with mock.patch.object(wheels, "Command", side_effect=AssertionError("asked for the packages again")):
            self.assertEqual(package.digest(planner.content(model.load(frozen / "pipeline"))), package.digest(found))
        shop.write(frozen / "pipeline/requirements.txt", "pypdf==6.2.0\n")  # outra lista: os de antes não servem
        self.assertEqual(planner.content(model.load(frozen / "pipeline"))["pipeline/packages/pypdf/__init__.py"], b"VERSION = '6.2.0'")

    def test_no_packages_no_program(self):
        self.pipeline()
        with mock.patch.object(wheels, "Command", side_effect=AssertionError("no package was asked")):
            for text in ("", "# nothing yet\n\n"):
                self.assertEqual([name for name in planner.content(self.with_packages(text)) if "packages/" in name], [])

    def test_one_that_does_not_exist_stops_the_plan(self):
        self.pipeline()
        with self.assertRaisesRegex(PlaceError, "^The packages in requirements.txt could not be prepared for Linux: No solution found when resolving "
                                                "dependencies: Because pandaz was not found .* require pandaz==9.9, we can conclude"):
            self.plan(self.with_packages("pandaz==9.9\n"))
        self.assertEqual(self.az.changed, [])


class Stops(Case):
    """O que não dá certo aparece no plano, antes de existir qualquer coisa."""

    def refuses(self, why, pipeline=None, account=ACCOUNT, current=None):
        with self.assertRaisesRegex(PlaceError, why):
            self.deployer.plan(pipeline or self.pipeline(), account, current)
        self.assertEqual(self.az.changed, [])

    def test_a_region_without_the_service(self):
        why = "^Azure Functions does not run in mars1 yet. Try another one, like eastus2 or brazilsouth.$"
        self.refuses(why, self.pipeline(region="mars1"))

    def test_a_group_with_our_name_that_is_not_ours(self):
        self.cloud.account.add("Microsoft.Storage/storageAccounts", "photos", NAMES["group"])
        self.refuses("^Azure already has a resource group called racky-shop-orders, and Racky did not create it. Give the pipeline another")

    def test_a_pipeline_does_not_move_by_itself(self):
        made, pipeline = self.made(), self.pipeline(region="brazilsouth")
        self.refuses("This pipeline is already in eastus2, in Acme. Remove it there first.", pipeline, current=made)
        self.refuses("This pipeline is already in eastus2. Remove it there first.", pipeline)  # mesmo sem o registro no Mac
        self.refuses("This pipeline is already in eastus2, in Acme.", self.pipeline(), Account("azure", "another", "Other"), made)

    def test_an_old_azure_tool(self):
        self.az.trouble = lambda command: "ERROR: unrecognized arguments: --validation-level Provider" if "what-if" in command else None
        self.refuses("The Azure tool on this Mac is too old. Update it with: brew upgrade azure-cli")

    def test_a_template_azure_refuses(self):
        said = ('ERROR: InvalidTemplateDeployment - The template deployment failed because of policy violation.\n'
                '{"code": "RequestDisallowedByPolicy", "message": "Resource \'x\' was disallowed by policy."}')
        self.az.trouble = lambda command: said if "what-if" in command else None
        self.refuses(re.escape("Azure refused this plan: Resource 'x' was disallowed by policy."))

    def answer(self, *changes, **more):
        """O Azure diz que faria também isto."""
        real = self.cloud.account.preview
        self.cloud.account.preview = lambda given: {**(said := real(given)), "changes": [*said["changes"], *changes], **more}

    def test_something_that_is_not_on_the_list(self):
        self.answer(MACHINE)
        self.refuses("Azure would also create Microsoft.Compute/virtualMachines/big, which is not in this plan. Nothing was changed.")

    def test_something_that_only_might_be_created(self):
        self.answer(potentialChanges=[MACHINE])
        self.refuses("Azure would also create Microsoft.Compute/virtualMachines/big")

    def test_something_that_would_be_deleted_even_if_it_is_ours(self):
        self.answer({"resourceId": STORAGE, "changeType": "Delete", "delta": None})
        self.refuses(f"Azure would also delete Microsoft.Storage/storageAccounts/{NAMES['storage']}")

    def test_a_permission_that_is_not_one_of_ours(self):
        for scope, who in ((GROUP, self.cloud.account.principal), (STORAGE, "a stranger")):
            with self.subTest(who):
                self.answer({"resourceId": f"{scope}/providers/Microsoft.Authorization/roleAssignments/1", "changeType": "Create",
                             "delta": None, "after": {"properties": {"principalId": who, "roleDefinitionId": OWNER}}})
                self.refuses("Azure would also create .*roleAssignments/1")

    def test_what_azure_cannot_tell_is_said_out_loud(self):
        self.answer({"resourceId": SITE, "changeType": "Unsupported", "unsupportedReason": "Too new.", "delta": None},
                    diagnostics=[{"level": "Warning", "code": "X", "message": "A nested\n template was skipped."}])
        self.assertEqual(self.plan(self.pipeline()).warnings[2:], (
            "Azure says: A nested template was skipped.", f"Azure cannot tell what would change in {NAMES['app']}: Too new."))


class Updates(Case):
    def asked_again(self):
        """O registro de um pipeline feito com um molde mais antigo: o plano pergunta de novo ao Azure o que mudaria."""
        made = self.made()
        return dataclasses.replace(made, names={**made.names, "template": "an older one"})

    def test_what_azure_changes_by_itself_is_not_a_change(self):
        """O `what-if` conta como apagado todo valor padrão que o molde não repete. O de mentira faz igual."""
        made = self.asked_again()
        self.cloud.account.find(SITE)["properties"]["clientAffinityEnabled"] = False
        plan = self.plan(self.pipeline(limits={"events_per_day": 20_000}), made)
        self.assertEqual({(one.service, one.change) for one in plan.items if one.change != "keep"}, {("Code", "update")})

    def test_a_setting_that_changes_marks_only_its_line(self):
        made = self.asked_again()
        store = self.cloud.account.find(f"{GROUP}/providers/Microsoft.OperationalInsights/workspaces/{NAMES['logs']}")
        store["properties"]["retentionInDays"] = 7
        self.assertEqual(self.changes(self.plan(self.pipeline(), made)), {"update": [f"Log store {NAMES['logs']}"]})

    def test_only_the_code_changed_so_the_list_is_one_line_and_azure_is_not_even_asked(self):
        """Um conserto de código fica pronto para aprovar em um segundo, e não em trinta."""
        made, _ = self.made(), self.pipeline()
        self.az.ran.clear()
        plan = self.plan(self.with_new_code(), made)
        self.assertEqual((plan.does, [(one.service, one.name, one.change) for one in plan.items]), ("code", [("Code", plan.version, "update")]))
        self.assertEqual([one for one in self.az.ran if "what-if" in one], [])

    def test_a_new_sign_in_is_not_only_code(self):
        """Uma credencial a mais vai para a conta: a pessoa vê a linha dela."""
        made, _ = self.made(), self.pipeline()
        plan = self.plan(self.pipeline(sheet={"connection": "sheet-ana"}, sheet_auth=True), made)
        self.assertEqual(plan.does, "create")
        self.assertEqual(self.changes(plan)["create"], ["Sign-in sheet-ana"])

    def test_a_creation_that_stopped_is_never_only_code(self):
        made, _ = self.made(), self.pipeline()
        self.assertEqual(self.plan(self.with_new_code(), dataclasses.replace(made, state="creating")).does, "create")

    def test_something_the_person_deleted_by_hand_comes_back(self):
        made = self.made()
        self.cloud.account.delete(f"{GROUP}/providers/Microsoft.Insights/components/{NAMES['insights']}")
        plan = self.plan(self.pipeline(), made)
        self.assertEqual(self.changes(plan), {"create": [f"Monitoring {NAMES['insights']}"], "update": ["Permissions This pipeline"]})
        self.create(self.pipeline(), made)
        self.assertEqual(self.changes(self.plan(self.pipeline(), made)), {})

    def test_a_new_identity_takes_the_place_of_one_deleted_by_hand(self):
        """O Azure guarda as permissões da antiga e recusa as da nova, que têm o mesmo nome. Só saem as que são nossas."""
        made = self.made()
        self.cloud.account.delete(f"{GROUP}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{NAMES['identity']}")
        self.cloud.account.add("Microsoft.Storage/storageAccounts", NAMES["storage"], NAMES["group"], **{"kind": "StorageV2"})
        kind = "Microsoft.Authorization/roleAssignments"
        theirs = f"{STORAGE}/providers/{kind}/theirs"
        self.cloud.account.resources[theirs.lower()] = {"id": theirs, "name": "theirs", "type": kind, "properties": {
            "principalId": "a colleague", "roleDefinitionId": "reader"}}
        plan = self.plan(self.pipeline(), made)
        self.assertEqual(self.changes(plan)["delete"], [f"Old permissions {NAMES['identity']}"])
        self.assertEqual((len(plan.facts["orphans"]), theirs in plan.facts["orphans"]), (5, False))
        self.create(self.pipeline(), made)
        self.assertIn(theirs.lower(), self.cloud.account.resources)
        self.assertEqual(self.changes(self.plan(self.pipeline(), made)), {})


class FirstTime(Case):
    """Uma assinatura que nunca usou estes serviços, ou que acabou de apagar um pipeline com o mesmo nome."""

    def test_services_are_turned_on_and_only_then_azure_checks_the_list(self):
        self.cloud.account.on -= {"Microsoft.Web", "Microsoft.App", "Microsoft.KeyVault"}
        pipeline = self.pipeline()
        plan = self.plan(pipeline)
        self.assertEqual([(one.name, one.detail) for one in plan.items if one.service == "Azure service"], [
            ("Microsoft.Web", "Turned on for this subscription. Free"), ("Microsoft.KeyVault", "Turned on for this subscription. Free")])
        self.assertIn("Azure could not check this list yet: The subscription is not registered to use namespace 'Microsoft.KeyVault'. "
                      "Racky asks again before it creates anything else.", plan.warnings)
        self.follow(pipeline, plan)
        self.assertEqual(self.az.changed[:3], ["provider register", "provider register", "deployment sub create"])
        self.assertEqual(self.said[:4], ["Turning on Microsoft.Web", "Turning on Microsoft.KeyVault", "Checking the list with Azure",
                                         "Creating everything on the list. This takes a few minutes"])

    def test_if_azure_then_wants_more_than_the_list_nothing_is_created(self):
        self.cloud.account.on -= {"Microsoft.Web"}
        real = self.cloud.account.preview
        self.cloud.account.preview = lambda given: {**(said := real(given)), "changes": [*said["changes"], MACHINE]}
        stopped = self.stops(self.pipeline())
        self.assertEqual(str(stopped), "Azure would also create Microsoft.Compute/virtualMachines/big, which is not in this plan. "
                                       "Nothing was changed. Nothing was created.")
        self.assertEqual((self.az.changed, self.cloud.account.resources), (["provider register"], {}))

    def test_a_deleted_vault_that_holds_the_name_is_on_the_list_and_goes_first(self):
        self.cloud.account.buried[NAMES["vault"]] = "eastus2"
        pipeline = self.pipeline()
        plan = self.plan(pipeline)
        self.assertEqual((plan.items[0].service, plan.items[0].name, plan.items[0].change), ("Deleted Key Vault", NAMES["vault"], "delete"))
        self.follow(pipeline, plan)
        self.assertEqual(self.az.changed[:2], ["keyvault purge", "deployment sub create"])


class Prices(Case):
    """Conferido à mão, com os preços públicos de dezembro de 2026."""

    def ask(self, region="eastus2", **changes):
        return price.price(self.pipeline(region=region, **changes), region, 512)

    def test_a_live_pipeline(self):
        # 40.000 webhooks de 1 s, 40.000 trabalhos de 1,5 s, 43.200 minutos de 1,5 s e 120 perguntas de 3 s: 165.160 s, ou 82.580 GB-s com
        # 512 MB. Cabe no que é de graça, e sobra 0,50 do armazenamento. Sem a graça: 82.580 x US$ 0,000026 = 2,15, mais 123.320 execuções a
        # US$ 0,40 o milhão = 0,05, mais 1 do armazenamento: 3,20.
        self.assertEqual(self.ask(), price.Price("Under US$ 4 a month", "The price counts 40,000 events a month.", 10))

    def test_a_region_costs_more(self):
        # 82.580 x US$ 0,000037 = 3,06. Com o resto, 4,11.
        self.assertEqual(self.ask("brazilsouth").words, "Under US$ 5 a month")
        self.assertEqual(self.ask("westeurope"), self.ask("brazilsouth"))  # sem preço conferido, vale o mais caro

    def test_the_fix_with_the_mac_closed_costs_the_looks_at_its_queues(self):
        # Duas filas olhadas a cada 30 s são 172.800 leituras por mês, a US$ 0,004 as dez mil: 0,07.
        plain, fixing = self.ask(), price.price(self.pipeline(), "eastus2", 512, True)
        self.assertEqual(fixing.counts, f"{plain.counts} The fix with the Mac closed has nothing running until something breaks. "
                                        "Azure looks at its two queues every 30 seconds, which costs about US$ 0.07 a month.")
        self.assertEqual(fixing.words, "US$ 1 to 4 a month")  # 0,50 + 0,07 a 3,20 + 0,07

    def test_a_browser_every_hour(self):
        # 720 vezes de 300 s: 216.000 s. O que passa dos 180.000 de graça custa 36.000 x US$ 0,00003 = 1,08, como na nota. Tudo: 6,48.
        found = self.ask(**shop.PORTAL)
        self.assertEqual(found.words, "US$ 2 to 10 a month")
        self.assertEqual(found.counts, "The price counts 40,000 events a month, and 5 minutes each time the container job runs.")

    def test_a_pipeline_that_runs_once_a_day(self):
        # O relógio: 43.200 minutos de 1 s em 512 MB são 21.600 dos 100.000 GB-s de graça. Mais 30 vezes, com dois nós curtos de 30 s e um longo
        # de 300 s. Sem a graça: 22.515 GB-s = 0,59, 43.290 execuções = 0,02, 9.000 s x US$ 0,00003 = 0,27, mais 0,30: 1,17.
        self.assertEqual(self.ask(**shop.SCHEDULED), price.Price(
            "Under US$ 2 a month", "The price counts 30 runs a month, 30 seconds for a short step and 5 minutes for a long one.", 10))

    def test_many_runs_a_day(self):
        # 8.640 vezes por mês com dois nós de 30 s, e o relógio: 285.120 GB-s. Além da graça, 185.120 x US$ 0,000026 = 4,81, mais 0,10; tudo, 7,74.
        found = self.ask(mode="runs", schedule={"every": "5m"}, source={"start": None})
        self.assertEqual((found.words, found.alarm), ("US$ 5 to 8 a month", 16))


class Names(unittest.TestCase):
    RULES = {"group": r"[a-z0-9-]{1,90}", "identity": r"[a-z0-9][a-z0-9-]{2,127}", "storage": r"[a-z0-9]{3,24}",
             "vault": r"(?=.{3,24}$)[a-z](-?[a-z0-9])+", "app": r"(?=.{2,60}$)[a-z0-9][a-z0-9-]*[a-z0-9]", "plan": r"[a-z0-9-]{1,60}",
             "logs": r"(?=.{4,63}$)[a-z0-9][a-z0-9-]*[a-z0-9]", "insights": r"[a-z0-9-]{1,260}",
             "environment": r"(?=.{1,32}$)[a-z](-?[a-z0-9])*", "job": r"(?=.{1,32}$)[a-z](-?[a-z0-9])*"}

    def test_fit_the_rules_of_azure_whatever_the_pipeline_is_called(self):
        for pipeline in ("abc", "shop-orders", "a" * 40, "a--b", "a" + "-" * 38 + "b", "customers-of-the-whole-north-region-2026"):
            found = names(SUBSCRIPTION, pipeline)
            self.assertEqual(set(found), set(self.RULES))
            for what, name in found.items():
                self.assertRegex(name, f"^(?:{self.RULES[what]})$", what)

    def test_two_pipelines_or_two_subscriptions_never_share_a_name(self):
        """`a--b` e `a-b` ficariam iguais no Container Apps, e dois nomes longos com o mesmo começo também."""
        alike = [names(SUBSCRIPTION, pipeline) for pipeline in ("a-b", "a--b", "customers-of-the-north-region-in-2026",
                                                                "customers-of-the-north-region-in-2027")]
        for what in self.RULES:
            self.assertEqual(len({one[what] for one in alike}), 4, what)
        other = names("another", "a-b")
        self.assertEqual({what for what in self.RULES if other[what] == alike[0][what]} & {"storage", "vault", "app"}, set())
        self.assertEqual(names(SUBSCRIPTION.upper(), "a-b"), alike[0])


class Reasons(unittest.TestCase):
    """O motivo de verdade vem no meio do que o `az` escreve, em cada comando de um jeito."""

    def test_finds_the_sentence_that_helps(self):
        for said, wanted in (
                ("ERROR: (AuthorizationFailed) The client does not have authorization.\nCode: AuthorizationFailed\n"
                 "Message: The client does not have authorization.", "The client does not have authorization."),
                ('ERROR: {"status":"Failed","error":{"code":"DeploymentFailed","message":"At least one resource failed.",'
                 '"details":[{"code":"Conflict","message":"{\\"error\\":{\\"code\\":\\"SkuNotAvailable\\",'
                 '\\"message\\":\\"No room in this region\\"}}"}]}}', "No room in this region."),
                ("WARNING: This command is in preview.\nERROR: The storage account named x is already taken.",
                 "The storage account named x is already taken."),
                ("ERROR: " + "long " * 200, ("long " * 200)[:397] + "..."),
                ("", "code 1.")):
            with self.subTest(wanted[:40]):
                self.assertEqual(reason(CommandFailed("az", 1, said)).removeprefix("az stopped: "), wanted)
        self.assertEqual(reason(PlaceError("Azure did not answer")), "Azure did not answer.")


if __name__ == "__main__":
    unittest.main()
