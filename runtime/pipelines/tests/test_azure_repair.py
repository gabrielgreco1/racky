"""O conserto com o Mac fechado no Azure: o que ele cria, o que cada papel alcança, e que desligado nada disto existe."""

import base64
import contextlib
import dataclasses
import io
import json
import re
import unittest
import uuid
import zipfile

from racky.http import Client, HTTPError
from racky.places import repair
from racky.places.azure import claude, crashes, fix, names, planner
from racky.places.azure.ports import FixBlobs, NoPermission, Service, StorageQueue, mark
from racky.places.azure.sign import MANAGEMENT, STORAGE, Signer, managed
from racky.places.base import Unfinished
from racky.ports import PlaceError
from tests.fakes.azure import container, functions, shop, template
from tests.fakes.azure.account import HOME, SUBSCRIPTION
from tests.fakes.azure.case import ACCOUNT, Case
from tests.fakes.azure.cli import READS
from tests.fakes.azure.cloud import PERSON, ROLES, holds
from tests.fakes.azure.wire import Refused
from tests.fakes.repair import PUBLISH, each_in_its_folders, for_the_person, standing_in

ON, OFF = {"limits": {"repair_usd_per_day": 2}}, {"limits": {"repair_usd_per_day": 0}}
JOB = {"repair": "r1", "round": 1, "usd": 0.5}
FIX = names.fix(SUBSCRIPTION, "shop-orders")
ROLE = fix.role_at(SUBSCRIPTION, "shop-orders").lower()
FOLDERS = ("boot/", "code/", "jobs/", "logs/", "queue/", "raw/", "runs/", "racky/", "repair/in/", "repair/tried/", "repair/verdict/",
           "repair/done/")
BLOBS = "Microsoft.Storage/storageAccounts/blobServices/containers/blobs"
ASSIGNED = "/providers/microsoft.authorization/roleassignments/"


class FixCase(Case):
    def setUp(self):
        super().setUp()
        self.cloud.account.foundry()

    def everything(self):
        return json.dumps([list(self.cloud.account.resources), self.saved[-1].names if self.saved else {}])

    def of(self, name):
        """Toda permissão que uma identidade tem na conta: (endereço de onde vale, papel)."""
        _, principal = self.cloud.account.who(name)
        return sorted((id.partition(ASSIGNED)[0], one["properties"]["roleDefinitionId"].lower())
                      for id, one in self.cloud.account.resources.items()
                      if ASSIGNED in id and one["properties"]["principalId"] == principal)


class Off(Case):
    def test_without_a_limit_or_with_zero_nothing_of_it_is_in_the_plan(self):
        self.cloud.account.foundry()
        plain, zero = self.plan(self.pipeline()), self.plan(self.pipeline(**OFF))
        self.assertEqual((zero.items[:-1], zero.warnings, zero.cost, zero.files),
                         (plain.items[:-1], plain.warnings, plain.cost, plain.files))
        self.assertEqual(plain.files["stack.json"], (planner.INFRA / "stack.json").read_text(encoding="utf-8"))
        for plan in (plain, zero):
            whole = json.dumps([str(plan.items), plan.warnings, plan.facts, dict(plan.files)])
            self.assertNotRegex(whole, r"(?i)claude|repair|-think|-judge|cognitive|unfix")

    def test_nor_in_the_account_and_no_model_is_looked_for(self):
        self.cloud.account.foundry()
        made = self.create(self.pipeline(**OFF))
        there = json.dumps([list(self.cloud.account.resources), dataclasses.asdict(made)])
        self.assertNotRegex(there, r"(?i)-think|-judge|roledefinitions")
        self.assertNotIn(fix.FILE, self.az.packages[-1])
        self.assertFalse([key for key in self.cloud.blob.boxes["files"] if key.startswith(("repair/", "boot/"))])
        self.assertFalse([one for one in self.cloud.asked("arm") if "CognitiveServices" in one.path])

    def test_a_node_never_starts_with_the_name_of_a_role(self):
        self.create(self.pipeline(**shop.SCHEDULED))
        place = self.deployer.connect(self.saved[-1])
        with self.assertRaisesRegex(PlaceError, "cannot be fixed with the Mac closed yet"):
            place.jobs.start("@think", JOB)
        self.assertEqual(self.cloud.arm.executions, {})


class Planned(FixCase):
    def test_a_line_for_each_thing_and_the_limit(self):
        before = {(item.service, item.name) for item in self.plan(self.pipeline()).items}
        plan = self.plan(self.pipeline(**ON))
        new = [item for item in plan.items if (item.service, item.name) not in before]
        self.assertEqual(sorted(item.service for item in new),
                         ["Code", "Container environment", *["Container job"] * 2, *["Identity"] * 2, "Permission", *["Queue"] * 2, "Role",
                          "Storage account"])
        self.assertEqual({item.change for item in plan.items}, {"create"})
        self.assertFalse(any(item.public for item in new))
        self.assertIn("Claude fixes this pipeline while your Mac is closed. Up to US$ 2 a day, only when something breaks.", plan.warnings)
        self.assertIn(repair.ALONE, plan.warnings)
        self.assertEqual(next(item.detail for item in plan.items if item.service == "Permissions"), "Reads and writes its own data and "
                         "sign-ins, and leaves orders for the two jobs of the fix, which it cannot start or change")
        self.assertEqual(plan.steps, ())
        for text in (*(item.detail for item in plan.items), *plan.warnings):
            self.assertNotRegex(text, r" [-–—] |—")

    def test_without_the_model_nothing_is_made_and_the_plan_says_what_only_the_person_does(self):
        plain = self.plan(self.pipeline())
        for one in ({"model": "claude-opus-4-8"}, {"state": "Failed"}, {"publicNetworkAccess": "Disabled"}, {"customSubDomainName": None}):
            with self.subTest(one):
                self.cloud.account.foundry(**one)
                plan = self.plan(self.pipeline(**ON))
                self.assertEqual((plan.items[:-1], plan.files), (plain.items[:-1], plain.files))
                self.assertEqual([text for text in plan.warnings if "Claude" in text], [fix.MISSING])
                self.assertEqual(for_the_person(self, plan), ["Open Foundry"])
        self.assertIn("claude-opus-5-6", fix.MISSING)
        self.assertEqual(plain.steps, ())
        self.assertNotIn("Up to US$", " ".join(plan.warnings))

    def test_a_subscription_that_never_had_foundry(self):
        self.cloud.account.on.discard("Microsoft.CognitiveServices")
        plan = self.plan(self.pipeline(**ON))
        self.assertIn(fix.MISSING, plan.warnings)
        self.assertEqual(plan.steps, (fix.STEP,))

    def test_who_cannot_create_a_role_is_told_before_anything(self):
        self.cloud.account.rules[0]["notActions"] = ["Microsoft.Authorization/roleDefinitions/write"]
        self.plan(self.pipeline())
        with self.assertRaisesRegex(PlaceError, "cannot create a role in this subscription"):
            self.plan(self.pipeline(**ON))

    def test_what_was_shown_is_what_is_made_and_nothing_waits_running(self):
        pipeline = self.pipeline(**ON)
        made = self.create(pipeline)
        self.assertTrue(set(FIX.values()) <= {one["name"] for one in made.things})
        self.assertIn(("permission", "ana-ai"), {(one["kind"], one["name"]) for one in made.things})
        self.assertEqual({one["state"] for one in made.things}, {"made"})
        self.assertEqual(self.cloud.arm.executions, {})
        after = self.plan(pipeline, made)
        self.assertEqual((self.changes(after), after.does), ({}, "code"))
        self.assertEqual((after.facts["infra"], after.facts["publish"]), (False, False))

    def test_names_fit_azure_whatever_the_pipeline_is_called(self):
        for name in ("a", "a-pipeline-with-a-very-long-name-that-goes-on"):
            every = names.names(SUBSCRIPTION, name) | names.fix(SUBSCRIPTION, name)
            self.assertEqual(len({every[what] for what in ("job", "think", "judge")}), 3)
            self.assertEqual(len({every[what] for what in ("identity", "think_identity", "judge_identity")}), 3)
            self.assertNotEqual(every["fix"], every["environment"])
            self.assertNotEqual(every["queues"], every["storage"])
            self.assertRegex(every["queues"], r"^[a-z0-9]{3,24}$")
            for what in ("think", "judge", "fix"):
                self.assertRegex(every[what], r"^[a-z][a-z0-9-]{0,30}[a-z0-9]$")


class Rights(FixCase):
    """Perguntado à própria conta, depois de criar: quem alcança o quê."""

    def setUp(self):
        super().setUp()
        self.deployment = self.create(self.pipeline(**shop.SCHEDULED, **ON))

    def reaches(self, job, action, part=""):
        id = fix.on_files(SUBSCRIPTION, "shop-orders", self.deployment.names, job).lower()
        given = self.cloud.account.resources[id]["properties"]
        self.assertEqual((given["conditionVersion"], given["roleDefinitionId"].lower()), ("2.0", ROLE))
        return [folder for folder in FOLDERS if holds(given["condition"], f"{BLOBS}/{action}", part, "files", f"{folder}x")]

    def test_the_folders_of_each_role(self):
        for job, role in (("think", repair.THINK), ("judge", repair.JUDGE)):
            self.assertEqual(self.reaches(job, "read"), sorted(["boot/", *repair.READS[role]], key=FOLDERS.index))
            self.assertEqual(self.reaches(job, "add/action"), sorted(repair.WRITES[role], key=FOLDERS.index))
            self.assertEqual(self.reaches(job, "read", "Blob.List"), [])

    def test_whoever_runs_the_code_of_the_pipeline_only_asks(self):
        """Lê tudo, e não grava, não troca, não apaga nem renomeia o que é da pessoa, do pensador ou do juiz. Fora de `files` nada muda: as
        funções da Microsoft guardam as coisas delas em outros contêineres da mesma conta."""
        def can(action, box="files"):
            return [one for one in FOLDERS if holds(fix.engine_condition(), f"{BLOBS}/{action}", "", box, f"{one}x")]
        self.assertEqual(can("read"), list(FOLDERS))
        self.assertTrue(holds(fix.engine_condition(), f"{BLOBS}/read", "Blob.List", "files", ""))
        for action in ("write", "add/action", "delete", "deleteBlobVersion/action", "move/action", "tags/write", "runAsSuperUser/action",
                       "permanentDelete/action", "manageOwnership/action", "modifyPermissions/action"):
            self.assertEqual(can(action), ["jobs/", "logs/", "queue/", "raw/", "runs/", "repair/in/"], action)
            self.assertEqual(can(action, "azure-webjobs-hosts"), list(FOLDERS))

    def test_the_role_reads_and_adds_and_nothing_else(self):
        role = self.cloud.account.resources[ROLE]["properties"]
        self.assertEqual(role["permissions"], [{"actions": [], "notActions": [], "dataActions": [f"{BLOBS}/read", f"{BLOBS}/add/action"],
                                                "notDataActions": []}])
        self.assertEqual(role["assignableScopes"], [f"{HOME}/resourceGroups/racky-shop-orders"])

    def test_neither_has_anything_else_anywhere(self):
        """Nenhum cofre, nenhuma tabela, e fila só a sua. E o papel que chama modelo só vale no recurso da pessoa."""
        def queue(job):
            return [(fix.queue(SUBSCRIPTION, self.deployment.names, job).lower(),
                     f"{HOME}/providers/Microsoft.Authorization/roleDefinitions/{role}".lower()) for role in fix.TAKES]
        files = (f"{names.address(SUBSCRIPTION, self.deployment.names, 'storage')}/blobServices/default/containers/files".lower(), ROLE)
        model = f"{HOME}/resourceGroups/ana-foundry/providers/Microsoft.CognitiveServices/accounts/ana-ai".lower()
        calls = f"{HOME}/providers/Microsoft.Authorization/roleDefinitions/{fix.CALLS_MODELS}".lower()
        self.assertEqual(self.of(FIX["judge_identity"]), sorted([files, *queue("judge")]))
        self.assertEqual(self.of(FIX["think_identity"]), sorted([files, *queue("think"), (model, calls)]))
        engine = self.of("racky-shop-orders")
        self.assertFalse([one for one in engine if one[1] in (calls, ROLE)])

    def service(self, address, who, audience=STORAGE):
        """Um serviço aberto com a identidade do motor (`identity`) ou com a de um dos dois."""
        client = self.cloud.account.who("racky-shop-orders" if who == "identity" else FIX[who])[0]
        signer = Signer(managed({**self.cloud.identity, "AZURE_CLIENT_ID": client}), self.cloud.now)
        return Service("Azure", address, signer.bearer(audience), StorageQueue.VERSION if audience == STORAGE else "")

    def test_whoever_runs_the_code_of_the_pipeline_cannot_start_them_nor_change_what_they_run(self):
        """No Container Apps, começar um job já é poder trocar o comando dele. O motor não tem direito nenhum ali, nem o de olhar."""
        for job in ("think", "judge"):
            at = names.address(SUBSCRIPTION, self.deployment.names, job)
            self.assertFalse([id for id in self.cloud.account.resources if id.startswith(f"{at}{ASSIGNED}".lower())])
            for who in ("identity", "think_identity", "judge_identity"):
                arm = self.service(f"{self.cloud.addresses.management}{at}", who, MANAGEMENT)
                for method, path in (("POST", "/start"), ("PUT", ""), ("PATCH", ""), ("DELETE", ""), ("GET", ""), ("GET", "/executions/x"),
                                     ("POST", "/executions/x/stop")):
                    with self.subTest(job=job, who=who, method=method, path=path), self.assertRaises(NoPermission):
                        arm.ask(method, path, params={"api-version": "2025-07-01"}, json={"template": {"containers": []}})
        self.assertEqual(self.cloud.arm.executions, {})
        node = f"{self.cloud.addresses.management}{names.address(SUBSCRIPTION, self.deployment.names, 'job')}"  # o dos nós continua dele
        self.assertEqual(self.service(node, "identity", MANAGEMENT).ask("POST", "/start", params={"api-version": "2025-07-01"}).status, 200)

    def test_the_engine_only_adds_to_the_two_queues_and_each_job_only_empties_its_own(self):
        body = "<QueueMessage><MessageText>e30=</MessageText></QueueMessage>"
        asks = {"add": ("POST", "/{}/messages", {"messagettl": 60}, body), "peek": ("GET", "/{}/messages", {"peekonly": "true"}, None),
                "take": ("GET", "/{}/messages", {}, None), "count": ("GET", "/{}", {"comp": "metadata"}, None),
                "drop": ("DELETE", "/{}/messages/x", {"popreceipt": "y"}, None), "clear": ("DELETE", "/{}/messages", {}, None),
                "change": ("PUT", "/{}/messages/x", {"popreceipt": "y", "visibilitytimeout": 0}, body), "make": ("PUT", "/{}", {}, None),
                "erase": ("DELETE", "/{}", {}, None)}
        address = self.deployer._session.addresses(self.deployment.names["queues"], "").queue
        for who in ("identity", "think_identity", "judge_identity"):
            service, may = self.service(address, who), set()
            for queue in ("think", "judge"):
                for does, (method, path, params, data) in asks.items():
                    try:
                        service.ask(method, path.format(queue), params=params, data=data, unless={"MessageNotFound"})
                    except NoPermission:
                        continue
                    may.add((queue, does))
            with self.subTest(who):
                self.assertEqual(may, {(queue, "add") for queue in ("think", "judge")} if who == "identity" else {
                    (who.removesuffix("_identity"), does) for does in ("peek", "take", "count", "drop")})

    def test_publishing_proves_the_engine_can_leave_an_order(self):
        place = next(iter(self.host.doors._engines.values())).place
        place.jobs.check()
        at = fix.on_queue(SUBSCRIPTION, self.deployment.names, "judge", "identity", fix.ASKS)
        self.cloud.account.delete(at)
        with self.assertRaises(NoPermission):
            place.jobs.check()

    def test_nothing_runs_until_there_is_an_order(self):
        """A mensagem que o motor põe ao publicar, para provar que pode, some em um segundo."""
        self.assertEqual([len(some) for some in self.cloud.orders.queues.values()], [1, 1])
        self.cloud.pass_time(2)
        for _ in range(24 * 60 * 60 // fix.POLL):
            self.assertEqual(container.look(self.cloud), [])
            self.cloud.pass_time(fix.POLL)
        self.assertEqual(self.cloud.arm.executions, {})

    def test_they_die_on_time_run_once_and_know_only_where_the_files_are(self):
        for job, role in (("think", repair.THINK), ("judge", repair.JUDGE)):
            made = self.cloud.account.resources[names.address(SUBSCRIPTION, self.deployment.names, job).lower()]
            set_, box = made["properties"]["configuration"], made["properties"]["template"]["containers"][0]
            self.assertEqual((set_["triggerType"], set_["replicaRetryLimit"], set_["replicaTimeout"]),
                             ("Event", 0, repair.SECONDS[role] + 300))
            self.assertNotIn("manualTriggerConfig", set_)
            scale = set_["eventTriggerConfig"]["scale"]
            self.assertEqual((scale["minExecutions"], scale["maxExecutions"], scale["pollingInterval"]), (0, 1, fix.POLL))
            self.assertEqual([rule["identity"] for rule in scale["rules"]], list(made["identity"]["userAssignedIdentities"]))
            self.assertEqual(scale["rules"][0]["metadata"]["queueName"], job)
            self.assertNotIn("secrets", set_)
            self.assertEqual(list(made["identity"]["userAssignedIdentities"]),
                             [names.address(SUBSCRIPTION, self.deployment.names, f"{job}_identity")])
            env = {one["name"]: one["value"] for one in box["env"]}
            self.assertEqual(set(env), {"AZURE_CLIENT_ID", "RACKY_PIPELINE", "RACKY_STORAGE", "RACKY_QUEUES", "RACKY_FIX", "RACKY_CLAUDE"})
            self.assertEqual((env["RACKY_FIX"], env["RACKY_CLAUDE"]), (job, "ana-ai" if job == "think" else ""))
            self.assertEqual(env["AZURE_CLIENT_ID"], self.cloud.account.who(FIX[f"{job}_identity"])[0])

    def test_the_files_of_a_fix_do_not_stay_forever(self):
        plain = template.kept_days((planner.INFRA / "stack.json").read_text(encoding="utf-8"))
        self.assertEqual(template.kept_days(json.dumps(self.cloud.account.template)), {**plain, "repair": 30})

    def test_what_the_box_runs_is_the_file_beside_the_template(self):
        """`repair.json` leva `repair.py` inteiro, e foi escrito sem o compilador."""
        kept = json.loads((planner.INFRA / "repair.json").read_text(encoding="utf-8"))
        box, = kept["resources"]["jobs"]["properties"]["template"]["containers"]
        self.assertEqual(box["args"], [(planner.INFRA / "repair.py").read_text(encoding="utf-8")])

    def test_no_key_of_any_kind_is_kept(self):
        told = json.dumps([self.cloud.account.resources, dataclasses.asdict(self.deployment), self.az.ran])
        self.assertNotRegex(told, re.compile("api[_-]?key", re.IGNORECASE))


class Changing(FixCase):
    def in_group(self):
        return {id for id in self.cloud.account.resources if "ana-foundry" not in id}

    def test_turning_it_on_and_off_in_a_pipeline_that_is_there(self):
        first = self.made()
        self.cloud.account.foundry()
        was, rules = set(self.cloud.account.resources), self.rules()
        plan = self.plan(self.pipeline(**ON), first)
        self.assertNotIn("delete", self.changes(plan))
        second = self.follow(self.pipeline(**ON), plan)
        self.assertIn(ROLE, self.cloud.account.resources)
        place = self.deployer.connect(second)
        for key in ("repair/in/r1.zip", "repair/tried/r1/1.zip"):
            place.files.put(key, b"x")
        self.assertNotEqual(self.rules(), rules)
        self.assertEqual(self.held(), {"files": fix.engine_condition()})  # na mesma permissão que já existia

        plan = self.plan(self.pipeline(), second)
        self.assertEqual(sorted(line.removeprefix("Not used any more ") for line in self.changes(plan)["delete"]),
                         sorted([*FIX.values(), "Permission on ana-ai", ROLE.rpartition("/")[2]]))
        third = self.follow(self.pipeline(), plan)
        self.assertEqual(set(self.cloud.account.resources), was)
        self.assertEqual((self.rules(), self.held()), (rules, {}))
        self.assertFalse([key for key in self.cloud.blob.boxes["files"] if key.startswith(("repair/", "boot/"))])
        self.assertNotIn(fix.FILE, self.az.packages[-1])
        self.assertEqual(set(third.names), set(first.names))
        self.assertEqual({one["name"] for one in third.things}, {one["name"] for one in first.things})
        self.assertEqual(self.changes(self.plan(self.pipeline(), third)), {})
        fourth = self.create(self.pipeline(**ON), third)  # e liga outra vez: as identidades são outras, com o mesmo nome
        self.assertEqual(self.changes(self.plan(self.pipeline(**ON), fourth)), {})
        self.assertEqual(len(self.of(FIX["think_identity"])), 4)

    def another_day(self, turn):
        """A conta vazia de novo, com o Foundry da pessoa, e o pipeline criado (já com o conserto, para quem vai desligar)."""
        start, self.cloud.account.born = self.made(), 1
        self.cloud.account.foundry()
        self.host = functions.Host(self.cloud, self.root / f"host-{uuid.uuid4()}")
        return start if turn else self.create(self.pipeline(**ON), start)

    def held(self):
        """As condições nas três permissões do motor na conta de armazenamento: o que ela abre → a condição."""
        opens = {next(iter(ROLES[what])): what for what in ("queue", "table")}
        account = names.address(SUBSCRIPTION, names.names(SUBSCRIPTION, "shop-orders"), "storage").lower()
        given = [one["properties"] for id, one in self.cloud.account.resources.items() if id.startswith(f"{account}{ASSIGNED}")
                 and one["properties"]["principalId"] == self.cloud.account.principal]
        self.assertEqual(len(given), 3)
        return {opens.get(one["roleDefinitionId"].rpartition("/")[2], "files"): one["condition"] for one in given if "condition" in one}

    def rules(self):
        return next(json.dumps(one["properties"]) for one in self.cloud.account.resources.values()
                    if one["type"].endswith("managementPolicies"))

    def test_only_another_number_changes_nothing_in_the_account(self):
        made = self.create(self.pipeline(**ON))
        plan = self.plan(self.pipeline(limits={"repair_usd_per_day": 5}), made)
        self.assertEqual((plan.does, [item.service for item in plan.items]), ("code", ["Code"]))
        self.assertIn("Up to US$ 5 a day", " ".join(plan.warnings))

    def test_removing_leaves_nothing_but_what_is_of_the_person(self):
        made = self.create(self.pipeline(**shop.SCHEDULED, **ON))
        plan = self.deployer.removal(made.pipeline, made, True)
        gone = {f"{item.service} {item.name}" for item in plan.items if item.change == "delete"}
        self.assertTrue({f"Role {ROLE.rpartition('/')[2]}", "Permission Permission on ana-ai", f"Container job {FIX['think']}"}
                        <= gone, gone)
        self.assertEqual([item for item in self.remove(made) if item.change == "delete"], [])
        self.assertEqual(self.in_group(), set())
        self.assertEqual(sorted(id.count("/") for id in self.cloud.account.resources), [4, 8])  # o grupo e o recurso da pessoa, e só

    def test_what_the_person_deleted_by_hand_does_not_hide_the_permission_on_their_resource(self):
        made = self.create(self.pipeline(**ON))
        for id in self.in_group():
            del self.cloud.account.resources[id]
        self.assertEqual(len([id for id in self.cloud.account.resources if ASSIGNED in id]), 1)
        self.remove(made)
        self.assertFalse([id for id in self.cloud.account.resources if ASSIGNED in id])

    def test_removing_from_another_mac_finds_the_same(self):
        self.create(self.pipeline(**ON))
        del self.cloud.blob.boxes["files"][names.RECORD]  # nem a cópia do registro
        found, = self.deployer.running(ACCOUNT)
        self.assertNotIn("claude", found.names)
        self.remove(found)
        self.assertEqual(self.in_group(), set())
        self.assertFalse([id for id in self.cloud.account.resources if ASSIGNED in id])

    def test_an_identity_deleted_by_hand_is_made_again_with_its_permissions(self):
        made = self.create(self.pipeline(**ON))
        for who in ("think_identity", "judge_identity", "identity"):
            with self.subTest(who):
                before = self.of(made.names[who])
                self.assertGreater(len(before), 2)
                self.cloud.account.delete(names.address(SUBSCRIPTION, made.names, who))
                self.host = functions.Host(self.cloud, self.root / f"host-{who}")  # o molde muda a configuração do app, e ele abre de novo
                made = self.create(self.pipeline(**ON), made)
                self.assertEqual(self.of(made.names[who]), before)
                self.assertEqual(self.changes(self.plan(self.pipeline(**ON), made)), {})

    def test_removing_and_keeping_the_data_still_takes_the_two_queues(self):
        made = self.create(self.pipeline(**ON))
        plan = self.deployer.removal(made.pipeline, made, False)
        said = {item.name: (item.change, item.detail) for item in plan.items if item.service == "Storage account"}
        self.assertEqual(said, {made.names["storage"]: ("keep", "Stays, with the files, the queue and the state"),
                                FIX["queues"]: ("delete", "Only held the orders of the fix with the Mac closed")})
        self.assertNotIn("Every file", " ".join(plan.warnings))
        self.remove(made, data=False)
        left = [one["name"] for one in self.cloud.account.resources.values() if one["type"] == "Microsoft.Storage/storageAccounts"]
        self.assertEqual(left, [made.names["storage"]])
        self.assertFalse([name for name in FIX.values() if name in json.dumps(list(self.cloud.account.resources))])

    def test_the_model_moved_to_another_resource(self):
        made = self.create(self.pipeline(**ON))
        self.cloud.account.find(made.names["claude"])["deployments"].clear()
        self.cloud.account.foundry("new-ai")
        plan = self.plan(self.pipeline(**ON), made)
        self.assertEqual(self.changes(plan)["delete"], ["Not used any more Permission on ana-ai"])
        again = self.follow(self.pipeline(**ON), plan)
        self.assertEqual([at.rpartition("/")[2] for at, _ in self.of(FIX["think_identity"]) if "cognitive" in at], ["new-ai"])
        self.assertEqual(self.changes(self.plan(self.pipeline(**ON), again)), {})

    def test_a_model_the_person_took_away_turns_it_off_and_says_how_to_bring_it_back(self):
        made = self.create(self.pipeline(**ON))
        self.cloud.account.find(made.names["claude"])["deployments"].clear()
        plan = self.plan(self.pipeline(**ON), made)
        self.assertIn(fix.MISSING, plan.warnings)
        self.assertEqual(plan.steps, (fix.STEP,))
        self.follow(self.pipeline(**ON), plan)
        self.assertNotIn("-think", self.everything())

    def test_pausing_changes_nothing_of_it(self):
        made = self.create(self.pipeline(**ON))
        before = json.dumps(self.cloud.account.resources, sort_keys=True)
        self.deployer.pause(made, True)
        self.assertEqual(json.dumps(self.cloud.account.resources, sort_keys=True), before)

    def test_a_change_that_stops_in_the_middle_goes_on(self):
        """Morre em cada gravação do registro, ligando e desligando: planejar de novo termina o que faltou."""
        for turn in (ON, {}):
            for at in range(40):
                for kept in (False, True):
                    with self.subTest(turn=turn, at=at, kept=kept):
                        start = self.another_day(turn)
                        plan = self.plan(self.pipeline(**turn), start)
                        stopped = self.closes(at, kept, lambda p=plan, t=turn: self.follow(self.pipeline(**t), p))
                        last = self.saved[-1] if self.saved else start
                        done = self.create(self.pipeline(**turn), last)
                        self.assertEqual(self.changes(self.plan(self.pipeline(**turn), done)), {})
                        self.assertEqual(any("-think" in id for id in self.cloud.account.resources), bool(turn))
                        self.assertEqual(ROLE in self.cloud.account.resources, bool(turn))
                        self.cloud.account.resources.clear()
                if not stopped:
                    break
            self.assertFalse(stopped)

    def at_every_command(self, do):
        """`do()` com o Azure recusando o comando 1, depois só o 2, até nenhum. Entre um e outro, `do` arruma a conta."""
        for at in range(1, 40):
            count = iter(range(1, 1000))
            self.az.trouble = lambda command, at=at, count=count: (
                "ERROR: (Conflict) Busy.\nCode: Conflict\nMessage: Busy." if command not in READS and next(count) == at else None)
            with self.subTest(at=at):
                if not do():
                    return self.assertGreater(at, 3)
        self.fail("it never ended")

    def test_azure_refusing_any_command_leaves_what_the_next_time_finishes(self):
        for turn in (ON, {}):
            def change(turn=turn):
                refused, self.az.trouble = self.az.trouble, lambda command: None
                start = self.another_day(turn)
                plan, self.az.trouble = self.plan(self.pipeline(**turn), start), refused
                try:
                    done = self.follow(self.pipeline(**turn), plan)
                except Unfinished as stopped:
                    self.az.trouble = lambda command: None
                    done = self.create(self.pipeline(**turn), stopped.deployment)
                    finished = False
                else:
                    finished = True
                self.az.trouble = lambda command: None
                self.assertEqual(self.changes(self.plan(self.pipeline(**turn), done)), {})
                self.assertEqual({any(name in id for id in self.cloud.account.resources) for name in (*FIX.values(), ROLE)}, {bool(turn)})
                self.cloud.account.resources.clear()
                return not finished
            self.at_every_command(change)

    def test_a_removal_that_stops_anywhere_finishes_the_next_time(self):
        def remove():
            refused, self.az.trouble = self.az.trouble, lambda command: None
            made = self.another_day({})
            self.az.trouble = refused
            try:
                self.remove(made)
                stopped = False
            except Unfinished as error:
                self.az.trouble = lambda command: None
                self.remove(error.deployment)
                stopped = True
            self.assertEqual((self.in_group(), [id for id in self.cloud.account.resources if ASSIGNED in id]), (set(), []))
            return stopped
        self.at_every_command(remove)

    def test_azure_refusing_the_permission_is_said_and_the_next_time_goes_on(self):
        allow = self.cloud.account.allow

        def refuses(id, properties):
            raise Refused(403, "AuthorizationFailed", "The client does not have authorization to perform action.")
        self.cloud.account.allow = refuses
        with self.assertRaises(Unfinished) as found:
            self.create(self.pipeline(**ON))
        self.assertIn(FIX["think"], str(found.exception))
        self.cloud.account.allow = allow
        self.create(self.pipeline(**ON), found.exception.deployment)
        self.assertEqual(len(self.of(FIX["think_identity"])), 4)

    def test_a_crash_of_theirs_says_whose_it_is(self):
        made = self.create(self.pipeline(**shop.SCHEDULED, **ON))
        query = crashes._query(made.names)
        for column in ('column_ifexists("JobName_s", "")', "ContainerGroupName_s"):
            self.assertIn(f"Origin=case({column} startswith '{FIX['think']}', '@think', "
                          f"{column} startswith '{FIX['judge']}', '@judge', 'job')", query)
        self.assertEqual(crashes._query(self.made().names), crashes._QUERY)


class WholeWay(FixCase):
    """O pedido do motor, com a identidade dele, até o arquivo do fim, com a identidade de cada um."""

    def setUp(self):
        super().setUp()
        self.deployment = self.create(self.pipeline(**shop.SCHEDULED, **ON))
        self.cloud.pass_time(2)  # a mensagem que provou a permissão já sumiu
        self.place = next(iter(self.host.doors._engines.values())).place

    def signer(self, job):
        client, _ = self.cloud.account.who(FIX[f"{job}_identity"])
        return Signer(managed({**self.cloud.identity, "AZURE_CLIENT_ID": client}), self.cloud.now)

    def files_of(self, job):
        return FixBlobs(self.cloud.addresses.blob, self.signer(job).bearer(STORAGE))

    def ask(self, endpoint, body):
        """O mesmo pedido, no servidor daqui."""
        url = endpoint.url.replace("https://ana-ai.services.ai.azure.com", f"{self.cloud.url}/claude")
        self.assertNotEqual(url, endpoint.url)
        client = Client(tries=1)
        self.addCleanup(client.close)
        return client.post(url, data=body, headers={**endpoint.headers("POST", endpoint.url, body), "content-type": "application/json"})

    def test_the_thinker_writes_and_the_judge_answers(self):
        self.place.files.put("repair/in/r1.zip", b"the code")
        self.cloud.claude.says = lambda body: {"tried": body["ask"]}
        missed = []

        def think(files, endpoint, job):
            missed.append(files.get("repair/verdict/r1/1.json"))
            if not files.put("repair/tried/r1/began", b"", if_absent=True):
                return
            said = self.ask(endpoint, json.dumps({"ask": files.get("repair/in/r1.zip").decode()}).encode()).json()
            files.put("repair/tried/r1/1.zip", said["tried"].encode(), if_absent=True)

        def judge(files, job):
            files.put("repair/verdict/r1/1.json", files.get("repair/tried/r1/1.zip"), if_absent=True)
        states = []
        with standing_in(think, judge) as ran:
            for role in ("@think", "@think", "@judge"):
                run = self.place.jobs.start(role, JOB)
                self.assertRegex(run, f"^{role}/[0-9a-f]{{32}}$")
                states.append(self.place.jobs.state(run))
                container.run(self.cloud, self.root / "boxes")
                states.append(self.place.jobs.state(run))
        self.assertEqual(states, ["starting", "done"] * 3)
        self.assertEqual([(who, job) for who, _, job in ran],
                         [("think", JOB | {"seconds": 1260})] * 2 + [("verdict", JOB | {"seconds": 600})])
        self.assertEqual(missed, [None, None])
        self.assertEqual(self.place.files.get("repair/verdict/r1/1.json"), b"the code")
        self.assertEqual(len(self.cloud.asked("claude")), 1)

    def test_what_they_run_is_only_racky_with_no_code_of_the_pipeline(self):
        inside = zipfile.ZipFile(io.BytesIO(self.place.files.get("boot/racky.zip"))).namelist()
        self.assertFalse([name for name in inside if not name.startswith("racky/")])
        self.assertTrue({"racky/places/azure/entry.py", "racky/repair/think.py", "racky/repair/verdict.py"} <= set(inside))

    def test_the_order_waits_where_both_can_read_it_and_a_node_keeps_its_own(self):
        run = self.place.jobs.start("@judge", JOB).rpartition("/")[2]
        self.assertEqual(json.loads(self.place.files.get(f"repair/in/jobs/{run}.json"))["payload"], JOB)
        self.assertEqual([json.loads(base64.b64decode(one.text)) for one in self.waiting("judge")], [{"order": run}])  # e nada mais
        self.assertEqual(self.waiting("think"), [])
        self.assertEqual(self.place.files.list("jobs/"), [])
        node = self.place.jobs.start("prices", {"x": 1})
        self.assertNotIn("/", node)
        self.assertEqual([one.key for one in self.place.files.list("jobs/")], [f"jobs/{node}.json"])

    def waiting(self, job):
        now = self.cloud.now()
        return [one for one in self.cloud.orders.queues[job] if one.ends is None or one.ends > now]

    def polls(self, seconds):
        """O Azure olha as filas este tempo todo. Devolve quantos contêineres abriram; o que morre lá dentro só vira `Failed`."""
        before = len(self.cloud.arm.executions)
        for _ in range(seconds // fix.POLL):
            with contextlib.suppress(Exception, SystemExit):
                container.run(self.cloud, self.root / "boxes")
            self.cloud.pass_time(fix.POLL)
        return len(self.cloud.arm.executions) - before

    def test_an_order_that_comes_twice_runs_once(self):
        with standing_in() as ran:
            for role in ("think", "judge"):
                run = self.place.jobs.start(f"@{role}", JOB)
                self.cloud.orders.queues[role] *= 2
                self.cloud.orders.queues[role][1] = dataclasses.replace(self.cloud.orders.queues[role][1], id=str(uuid.uuid4()))
                self.assertEqual(self.polls(300), 2)
                self.assertEqual(self.place.jobs.state(run), "done")
                self.assertEqual(self.waiting(role), [])
        self.assertEqual([who for who, _, _ in ran], ["think", "verdict"])

    def test_an_order_that_never_gets_to_start_is_dropped_after_three_tries_and_ends(self):
        boot = self.cloud.blob.boxes["files"].pop("boot/racky.zip")
        with standing_in() as ran:
            run = self.place.jobs.start("@think", JOB)
            self.assertEqual(self.polls(repair.WAITS), 4)  # três que falharam, e a que jogou fora
            self.assertEqual((self.waiting("think"), self.place.jobs.state(run)), ([], "starting"))
            self.cloud.blob.boxes["files"]["boot/racky.zip"] = boot
            self.assertEqual(self.polls(3600), 0)
        self.assertEqual((ran, self.place.jobs.state(run)), ([], "gone"))

    def test_a_first_try_that_fails_does_not_lose_the_order(self):
        boot = self.cloud.blob.boxes["files"].pop("boot/racky.zip")
        with standing_in() as ran:
            run = self.place.jobs.start("@think", JOB)
            self.assertEqual(self.polls(fix.POLL), 1)
            self.cloud.blob.boxes["files"]["boot/racky.zip"] = boot
            self.assertEqual(self.polls(300), 1)
        self.assertEqual((len(ran), self.place.jobs.state(run)), (1, "done"))

    def test_an_order_nobody_opens_dies_by_itself(self):
        run = self.place.jobs.start("@think", JOB)
        self.cloud.pass_time(repair.WAITS - 1)
        self.assertEqual((self.place.jobs.state(run), len(self.waiting("think"))), ("starting", 1))
        self.cloud.pass_time(120)
        with standing_in() as ran:
            self.assertEqual(self.polls(3600), 0)
        self.assertEqual((ran, self.place.jobs.state(run)), ([], "gone"))

    def test_an_order_the_engine_gave_up_on_does_not_begin(self):
        """A mensagem que alguém pôs de novo muito depois: o motor já disse que este conserto acabou."""
        run = self.place.jobs.start("@think", JOB)
        kept = self.waiting("think")[0]
        self.cloud.pass_time(repair.WAITS + 1)
        self.cloud.orders.queues["think"] = [dataclasses.replace(kept, ends=None)]
        with standing_in() as ran:
            self.assertEqual(self.polls(300), 1)
        self.cloud.pass_time(60)
        self.assertEqual((ran, self.place.jobs.state(run)), ([], "gone"))

    def test_who_dies_in_the_middle_does_not_come_back_and_is_over(self):
        def breaks(*_):
            raise RuntimeError("broken")
        with standing_in(think=breaks) as ran:
            run = self.place.jobs.start("@think", JOB)
            self.assertEqual(self.polls(3600), 1)
            self.assertEqual((len(ran), self.place.jobs.state(run)), (1, "failed"))

    def test_who_is_killed_before_saying_the_end_is_gone_when_its_time_is_over(self):
        for role, job in (("@think", "think"), ("@judge", "judge")):
            with standing_in():
                run = self.place.jobs.start(role, JOB)
                self.assertEqual(self.polls(fix.POLL), 1)
            del self.cloud.blob.boxes["files"][mark(role, run.rpartition("/")[2], "ended")]
            self.assertEqual(self.place.jobs.state(run), "running")
            self.cloud.pass_time(repair.SECONDS[role] - fix.POLL)
            self.assertEqual(self.place.jobs.state(run), "running")
            self.cloud.pass_time(120)
            self.assertEqual((job, self.place.jobs.state(run)), (job, "gone"))

    def test_what_is_not_an_order_is_thrown_away_and_runs_nothing(self):
        address = self.deployer._session.addresses(self.deployment.names["queues"], "").queue
        engine = Service("Storage Queue", address, self.engine().bearer(STORAGE), StorageQueue.VERSION)
        texts = [b"", b"{}", b"[]", b"1", b'{"order": 5}', b'{"order": "../../code/x"}', b'{"order": "' + b"a" * 32 + b'"}', b"\xff"]
        with standing_in() as ran:
            for text in texts:
                with self.subTest(text):
                    body = f"<QueueMessage><MessageText>{base64.b64encode(text).decode()}</MessageText></QueueMessage>"
                    engine.ask("POST", "/judge/messages", data=body)
                    self.assertEqual((self.polls(300), self.waiting("judge")), (1, []))
        self.assertEqual(ran, [])
        self.assertNotIn("Failed", self.cloud.arm.executions.values())

    def engine(self):
        return Signer(managed(self.cloud.identity), self.cloud.now)

    def test_the_engine_reads_what_they_said_of_an_order_and_cannot_write_it(self):
        for role in ("@think", "@judge"):
            for what in ("began", "ended"):
                with self.assertRaises(NoPermission):
                    self.place.files.put(mark(role, "a" * 32, what), b'{"ok": true, "at": 0}')

    def test_nothing_here_stops_them_and_stopping_a_node_still_works(self):
        run, node = self.place.jobs.start("@think", JOB), self.place.jobs.start("prices", {"x": 1})
        asked = len(self.cloud.asked("arm"))
        self.place.jobs.stop(run)
        self.assertEqual(len(self.cloud.asked("arm")), asked)
        self.place.jobs.stop(node)
        self.assertEqual((self.place.jobs.state(run), self.place.jobs.state(node)), ("starting", "failed"))

    def test_the_order_to_publish_arrives_as_it_was_asked_and_can_be_asked_again(self):
        with standing_in() as ran:
            for _ in range(2):
                self.place.jobs.start("@think", PUBLISH)
                container.run(self.cloud, self.root / "boxes")
        self.assertEqual([(who, job) for who, _, job in ran], [("think", PUBLISH | {"seconds": 1260})] * 2)

    def test_each_in_its_folders(self):
        boxes = self.cloud.blob.boxes["files"]
        self.deployer.connect(self.deployment).files.put("code/old.zip", b"old")  # com o login da pessoa, que continua podendo
        each_in_its_folders(self, lambda key: self.cloud.blob.boxes["files"][key].data if key in boxes else None, {
            "engine": self.place.files, "think": self.files_of("think"), "judge": self.files_of("judge")})

    def test_azure_refuses_what_is_outside_their_folders(self):
        self.deployer.connect(self.deployment).files.put("repair/done/r1.json", b"{}")
        self.place.files.put("runs/x", b"{}")
        thinker, judge = self.files_of("think"), self.files_of("judge")
        self.assertIsNone(thinker.get("repair/done/r1.json"))
        self.assertIsNone(judge.get("runs/x"))
        for files, key in ((thinker, "repair/verdict/r1/1.json"), (judge, "repair/tried/r1/1.zip"), (judge, "code/x.zip"),
                           (judge, "repair/in/r1.zip")):
            with self.assertRaises(NoPermission):
                files.put(key, b"x")
        with self.assertRaises(NoPermission):
            thinker.list("repair/in/")
        self.assertTrue(judge.put("repair/verdict/r1/1.json", b"yes", if_absent=True))
        self.assertFalse(judge.put("repair/verdict/r1/1.json", b"no", if_absent=True))
        with self.assertRaises(NoPermission):  # nem por cima do próprio
            judge.put("repair/verdict/r1/1.json", b"no")
        self.assertEqual(self.place.files.get("repair/verdict/r1/1.json"), b"yes")

    def test_the_judge_cannot_call_claude(self):
        thinker, judge = (claude.endpoint(self.signer(job), "ana-ai") for job in ("think", "judge"))
        self.assertEqual((thinker.shape, thinker.url), ("foundry", "https://ana-ai.services.ai.azure.com/anthropic/v1/messages"))
        self.assertEqual(self.ask(thinker, b"{}").status, 200)
        with self.assertRaises(HTTPError) as refused:
            self.ask(judge, b"{}")
        self.assertEqual(refused.exception.status, 403)

    def test_the_vault_the_queue_and_the_state_are_closed_to_both(self):
        addresses = self.cloud.addresses
        for job in ("think", "judge"):
            for service, at in (("vault", addresses.vault), ("queue", addresses.queue), ("table", addresses.table)):
                asked = type("Asked", (), {"service": service, "path": "", "method": "GET"})
                self.assertFalse(self.cloud._allowed(self.cloud.account.who(FIX[f"{job}_identity"])[1], asked), (job, service, at))
        self.assertNotEqual(self.cloud.account.who(FIX["think_identity"])[1], PERSON)
        self.assertEqual(uuid.UUID(ROLE.rpartition("/")[2]).version, 5)


if __name__ == "__main__":
    unittest.main()
