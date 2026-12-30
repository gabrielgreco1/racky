"""O conserto com o Mac fechado no Google Cloud: o que ele cria, o que cada papel alcança, e que desligado nada disto existe."""

import json
import re
import unittest

from racky.http import Client, HTTPError
from racky.places import repair
from racky.places.gcp import claude, containers, entry, ports
from racky.places.gcp.api import Google, Refused
from racky.places.gcp.look import CALLS
from racky.places.gcp.names import CALLER, names
from racky.places.gcp.ports import FixFiles, StorageFiles
from racky.places.gcp.token import of_service
from racky.ports import PlaceError
from tests.fakes.gcp.case import Case, changes, lines
from tests.fakes.gcp.cloud import ROLES
from tests.fakes.gcp.containers import nothing_leaves
from tests.fakes.gcp.server import NUMBER, PROJECT, REGION
from tests.fakes.gcp.wire import Wrong
from tests.fakes.repair import PUBLISH, each_in_its_folders, for_the_person, standing_in

BASE = "racky-hotel-prices"
WORK, IN, CALL, THINK, JUDGE = (f"{BASE}-{which}@{PROJECT}.iam.gserviceaccount.com" for which in ("work", "in", "call", "think", "judge"))
BUCKET, ROLE = f"{NUMBER}-{BASE}", f"projects/{PROJECT}/roles/{CALLER}"
ON = {"limits": {"repair_usd_per_day": 2}}
JOB = {"repair": "r1", "round": 1, "usd": 0.5}
LONG = {"tidy": {"runs": "job", "timeout": 900}}
FOLDERS = ("boot/", "code/", "raw/", "runs/", "flush/", "queue/", "logs/", "jobs/", "racky/", "repair/in/",
           "repair/tried/", "repair/verdict/", "repair/done/")


def said(plan, change):
    return sorted(name for name, one in changes(plan.items).items() if one == change)


class Off(Case):
    def test_without_a_limit_or_with_zero_nothing_of_it_is_in_the_plan(self):
        plain, zero = self.plan(self.pipeline()), self.plan(self.pipeline(limits={"repair_usd_per_day": 0}))
        self.assertEqual((zero.items[:-1], zero.warnings, zero.cost, zero.facts["names"]),
                         (plain.items[:-1], plain.warnings, plain.cost, plain.facts["names"]))
        self.assertEqual([line for line in lines(zero) if "code" not in line], [line for line in lines(plain) if "code" not in line])
        for plan in (plain, zero):
            whole = json.dumps([str(plan.items), plan.warnings, plan.facts, dict(plan.files)])
            self.assertNotRegex(whole, r"(?i)claude|repair/|-think|-judge|aiplatform|condition=None")

    def test_nor_in_the_account(self):
        self.made(self.pipeline(limits={"repair_usd_per_day": 0}))
        self.assertNotRegex(self.everything(), r"(?i)claude|repair/|-think|-judge|aiplatform")


class Planned(Case):
    def test_a_line_for_each_thing_the_limit_and_what_only_the_person_does(self):
        before = {(item.service, item.name) for item in self.plan(self.pipeline()).items}
        plan = self.plan(self.pipeline(**ON))
        new = [item for item in plan.items if (item.service, item.name) not in before]
        self.assertEqual(sorted(item.service for item in new),
                         ["Cloud Run job"] * 2 + ["Code", "Custom role", "Google services"] + ["Service account"] * 2)
        self.assertFalse(any(item.public for item in new))
        self.assertIn("Agent Platform", next(item.name for item in new if item.service == "Google services"))
        self.assertIn("Claude fixes this pipeline while your Mac is closed. Up to US$ 2 a day, only when something breaks.", plan.warnings)
        self.assertIn(repair.ALONE, plan.warnings)
        self.assertEqual(for_the_person(self, plan), ["Open Model Garden", "See how to share"])
        self.assertTrue(plan.steps[0]["url"].endswith(f"/model-garden/claude-opus-5-6?project={PROJECT}"))
        self.assertEqual(self.plan(self.pipeline(limits={"repair_usd_per_day": 0})).steps, ())
        for text in (*(item.detail for item in plan.items), *plan.warnings):
            self.assertNotRegex(text, r" [-–—] |—")

    def test_what_was_shown_is_what_is_made_and_nothing_waits_running(self):
        pipeline = self.pipeline(nodes=LONG, **ON)
        plan = self.plan(pipeline)
        made = self.create(pipeline, plan)
        shown = sorted(item.name for item in plan.items if item.service not in ("Google services", "Sign-in", "Web address", "Code"))
        self.assertEqual(sorted(one["name"].partition("@")[0] for one in made.things), shown)
        self.assertEqual(self.cloud.jobs, {name: {} for key, name in made.names.items() if key.startswith("job:")})
        self.assertFalse([line for line in lines(plan) if " beta " in line or " alpha " in line])
        after = self.plan(pipeline, made)
        self.assertEqual((changes(after.items), lines(after)), ({}, []))
        self.assertEqual(after.steps, ())

    def test_the_names_do_not_meet_those_of_a_node(self):
        pipeline = self.pipeline(nodes={"think": {"kind": "step", "after": ["store"], "runs": "job", "code": "steps/tidy.py",
                                                  "text": "x"}}, **ON)
        found = names(pipeline, PROJECT, NUMBER, REGION)
        self.assertNotEqual(found["job:think"], found["job:@think"])
        for key in ("job:@think", "job:@judge"):
            self.assertRegex(found[key], r"^[a-z][a-z0-9-]{0,61}[a-z0-9]$")
        long = names(self.pipeline("a-pipeline-with-a-very-long-name-here", **ON), PROJECT, NUMBER, REGION)
        self.assertEqual([len(long[key]) <= 30 for key in ("think_account", "judge_account")], [True, True])
        self.assertNotEqual(long["think_account"], long["judge_account"])


class Rights(Case):
    """Perguntado à própria conta, depois de criar: quem alcança o quê."""

    def setUp(self):
        super().setUp()
        self.deployment = self.made(self.pipeline(nodes=LONG, **ON))

    def reaches(self, who, verb):
        files = f"projects/_/buckets/{BUCKET}/objects"
        return [folder for folder in FOLDERS if self.cloud.may(who, f"storage.objects.{verb}", f"b/{BUCKET}", f"{files}/{folder}x")]

    def test_the_folders_of_each_role(self):
        for who, role in ((THINK, repair.THINK), (JUDGE, repair.JUDGE)):
            self.assertEqual(self.reaches(who, "get"), sorted(["boot/", *repair.READS[role]], key=FOLDERS.index))
            self.assertEqual(self.reaches(who, "create"), sorted(repair.WRITES[role], key=FOLDERS.index))
            self.assertEqual(self.reaches(who, "delete"), [])
            self.assertFalse(self.cloud.may(who, "storage.objects.list", f"b/{BUCKET}", f"projects/_/buckets/{BUCKET}"))

    def test_whoever_runs_the_code_of_the_pipeline_only_asks(self):
        ours = ["code/", "boot/", "racky/", "repair/tried/", "repair/verdict/", "repair/done/"]
        for verb in ("create", "delete"):
            self.assertEqual(self.reaches(WORK, verb), [folder for folder in FOLDERS if folder not in ours])
        self.assertEqual(self.reaches(WORK, "get"), [folder for folder in FOLDERS if folder != "racky/"])

    def test_neither_has_anything_else_anywhere(self):
        """Toda permissão que cada um tem na conta inteira, e onde. Nenhum login, nenhum banco, nenhuma fila."""
        def given(who):
            return sorted((key, one["role"]) for key, policy in self.cloud.policies.items() for one in policy["bindings"]
                          if f"serviceAccount:{who}" in one["members"])
        files = [(f"b/{BUCKET}", "roles/storage.objectCreator"), (f"b/{BUCKET}", "roles/storage.objectViewer")]
        self.assertEqual(given(JUDGE), files)
        self.assertEqual(given(THINK), [*files, (f"projects/{PROJECT}", ROLE)])

    def test_only_the_thinker_calls_a_model_and_the_role_does_only_that(self):
        self.assertEqual([who for who in (WORK, IN, CALL, THINK, JUDGE) if self.cloud.may(who, CALLS[0], "")], [THINK])
        self.assertEqual(self.cloud.things[f"roles/{CALLER}"]["includedPermissions"], ["aiplatform.endpoints.predict"])
        self.assertFalse([role for role, can in ROLES.items() if any("aiplatform" in one for one in can)])

    def test_only_the_work_starts_them(self):
        for role in repair.READS:
            key = f"jobs/{self.deployment.names[f'job:{role}']}"
            def can(what, key=key):
                return [who for who in (WORK, IN, CALL, THINK, JUDGE) if self.cloud.may(who, what, key)]
            self.assertEqual(can("run.jobs.run"), [WORK])
            self.assertEqual(can("run.jobs.runWithOverrides"), [])  # trocar o comando seria rodar qualquer coisa com a conta do juiz

    def test_they_die_on_time_run_once_and_know_only_where_the_files_are(self):
        for role, who in ((repair.THINK, THINK), (repair.JUDGE, JUDGE)):
            task = self.cloud.things[f"jobs/{self.deployment.names[f'job:{role}']}"]["spec"]["template"]["spec"]["template"]["spec"]
            self.assertEqual((task["maxRetries"], int(task["timeoutSeconds"]), task["serviceAccountName"]),
                             (0, repair.SECONDS[role] + containers._START, who))
            env = {one["name"]: one["value"] for one in task["containers"][0]["env"]}
            self.assertEqual(set(json.loads(env["RACKY_NAMES"])), {"project", "region", "bucket"})

    def test_the_files_of_a_fix_do_not_stay_forever(self):
        rules = self.cloud.things[f"b/{BUCKET}"]["lifecycle"]["rule"]
        self.assertIn({"action": {"type": "Delete"}, "condition": {"age": 30, "matchesPrefix": ["repair/"]}}, rules)


class Changing(Case):
    def test_turning_it_on_and_off_in_a_pipeline_that_is_there(self):
        first = self.made()
        was = self.cloud.picture()
        plan = self.plan(self.pipeline(**ON), first)
        self.assertEqual(said(plan, "delete"), [])
        second = self.create(self.pipeline(**ON), plan)
        files = f"projects/_/buckets/{BUCKET}/objects"  # no Google permissões se somam: a de antes tem de ter saído
        self.assertEqual([one for one in ("repair/verdict/x", "repair/tried/x", "code/x", "repair/in/x", "runs/x")
                          if self.cloud.may(WORK, "storage.objects.create", f"b/{BUCKET}", f"{files}/{one}")], ["repair/in/x", "runs/x"])
        place = self.deployer.connect(second)
        for key in ("repair/in/r1.zip", "repair/tried/r1/1.zip"):
            place.files.put(key, b"x")

        plan = self.plan(self.pipeline(), second)
        self.assertEqual(said(plan, "delete"), sorted([
            f"Cloud Run job {second.names['job:@think']}", f"Cloud Run job {second.names['job:@judge']}",
            f"Service account {BASE}-think", f"Service account {BASE}-judge"]))
        third = self.create(self.pipeline(), plan)
        now = self.cloud.picture()
        self.assertEqual(sorted(set(now["things"]) - set(was["things"])), [f"roles/{CALLER}"])  # sem ninguém, não dá nada
        self.assertEqual(now["policies"], was["policies"])
        self.assertEqual([key for key in self.cloud.objects[BUCKET] if key.startswith("repair/")], [])
        self.assertEqual(now["things"][f"b/{BUCKET}"], was["things"][f"b/{BUCKET}"])
        self.assertEqual(third.names, first.names)
        fourth = self.create(self.pipeline(**ON), self.plan(self.pipeline(**ON), third))  # e liga outra vez, com o papel que já estava lá
        self.assertTrue(self.cloud.may(THINK, CALLS[0], ""))
        self.assertEqual(changes(self.plan(self.pipeline(**ON), fourth).items), {})

    def test_only_another_number_runs_no_command(self):
        made = self.made(self.pipeline(**ON))
        plan = self.plan(self.pipeline(limits={"repair_usd_per_day": 5}), made)
        self.assertEqual(lines(plan), [])
        self.assertIn("Up to US$ 5 a day", " ".join(plan.warnings))

    def test_removing_leaves_only_what_is_of_the_whole_project(self):
        made = self.made(self.pipeline(**ON))
        plan, left = self.removed(made)
        self.assertEqual([(item.service, item.change) for item in left], [("Custom role", "keep"), ("Firestore database", "keep")])
        self.assertTrue(all("every pipeline of this project uses it" in item.detail for item in left))
        self.assertFalse([line for line in lines(plan) if "iam roles" in line])
        self.assertNotRegex(self.everything(), r"-think|-judge|repair/")
        self.assertEqual([key for key, policy in self.cloud.policies.items() if BASE in json.dumps(policy)], [])

    def test_another_pipeline_uses_the_same_role(self):
        self.made(self.pipeline(**ON))
        plan = self.plan(self.pipeline("ads", **ON))
        self.assertEqual({item.change for item in plan.items if item.service == "Custom role"}, {"keep"})
        self.assertFalse([line for line in lines(plan) if "iam roles" in line])

    def test_a_role_that_somebody_deleted_comes_back_and_one_that_does_more_is_not_used(self):
        made = self.made(self.pipeline(**ON))
        self.cloud.things[f"roles/{CALLER}"]["deleted"] = True
        plan = self.plan(self.pipeline(**ON), made)
        self.assertEqual([line.split(" --")[0] for line in lines(plan)], [f"gcloud iam roles undelete {CALLER}"])
        self.create(self.pipeline(**ON), plan)
        self.assertTrue(self.cloud.may(THINK, CALLS[0], ""))
        self.cloud.things[f"roles/{CALLER}"]["includedPermissions"] = [*CALLS, "secretmanager.versions.access"]
        with self.assertRaisesRegex(PlaceError, f"The role {CALLER} of this project does more than call a model"):
            self.plan(self.pipeline(**ON), made)

    def test_pausing_runs_no_command(self):
        made = self.made(self.pipeline(**ON))
        before = len(self.gcloud.changes())
        self.deployer.pause(made, True)
        self.assertEqual(self.gcloud.changes()[before:], [])

    def test_a_creation_that_stops_in_the_middle_goes_on(self):
        self.gcloud.trouble["iam roles create"] = ["ERROR: (gcloud.iam.roles.create) INVALID_ARGUMENT: no more roles."]
        stopped = self.broken(self.pipeline(**ON))
        self.assertIn("no more roles", str(stopped))
        self.made(self.pipeline(**ON), stopped.deployment)
        self.assertTrue(self.cloud.may(THINK, CALLS[0], ""))

    def test_a_crash_of_theirs_is_said(self):
        made = self.made(self.pipeline(**ON))
        self.cloud.log(f"jobs/{made.names['job:@judge']}", "Traceback (most recent call last):\nMemoryError: x")
        self.assertEqual([(one["where"], one["kind"]) for one in self.deployer.crashes(made, 0)], [("@judge", "MemoryError")])


class WholeWay(Case):
    """O pedido do motor, com a conta dele, até o arquivo do fim, com a conta de cada um."""

    def setUp(self):
        super().setUp()
        self.deployment = self.made(self.pipeline(nodes=LONG, **ON))
        self.person, google = self.deployer.connect(self.deployment), self.google_of(WORK)
        self.place = ports.place(google, "hotel-prices", self.deployment.names, self.deployment.version, now=self.cloud.now)

    def google_of(self, who):
        google = Google(of_service(f"{self.cloud.url}/metadata/{who}", self.cloud.now), self.cloud.addresses(who))
        self.addCleanup(google.close)
        return google

    def files_of(self, who):
        return FixFiles(self.google_of(who), BUCKET)

    def test_the_thinker_writes_and_the_judge_answers(self):
        self.place.files.put("repair/in/r1.zip", b"the code")
        self.cloud.claude = lambda body: {"tried": body["ask"]}
        missed = []

        def think(files, endpoint, job):
            missed.append(files.get("repair/verdict/r1/1.json"))  # ainda não há: o Google diz "proibido" a quem não pode listar
            if not files.put("repair/tried/r1/began", b"", if_absent=True):
                return
            client, body = Client(tries=1), json.dumps({"ask": files.get("repair/in/r1.zip").decode()}).encode()
            try:
                headers = {**endpoint.headers("POST", endpoint.url, body), "content-type": "application/json"}
                said = client.post(endpoint.url, data=body, headers=headers).json()
            finally:
                client.close()
            files.put("repair/tried/r1/1.zip", said["tried"].encode(), if_absent=True)

        def judge(files, job):
            files.put("repair/verdict/r1/1.json", files.get("repair/tried/r1/1.zip"), if_absent=True)
        states = []
        with standing_in(think, judge) as ran:
            for role in ("@think", "@think", "@judge"):
                run = self.place.jobs.start(role, JOB)
                states.append(self.place.jobs.state(run))
                self.assertEqual(self.cloud.containers.work_jobs(), 1)
                states.append(self.place.jobs.state(run))
        self.assertEqual(states, ["starting", "done"] * 3)
        self.assertEqual([(who, job) for who, _, job in ran],
                         [("think", JOB | {"seconds": 1260})] * 2 + [("verdict", JOB | {"seconds": 600})])
        self.assertEqual(missed, [None, None])
        self.assertEqual(self.place.files.get("repair/verdict/r1/1.json"), b"the code")
        self.assertEqual([name for name, _ in self.cloud.seen].count("rawPredict"), 1)

    def test_the_order_waits_where_both_can_read_it_and_changes_nothing_of_the_job(self):
        run = self.place.jobs.start("@judge", JOB)
        name, _, execution = run.partition("/")
        self.assertEqual(name, self.deployment.names["job:@judge"])
        self.assertEqual(self.cloud.jobs[name][execution]["asked"], {})
        self.assertEqual(json.loads(self.place.files.get(f"repair/in/jobs/{execution}.json")), JOB)
        self.assertEqual(self.place.files.list("jobs/"), [])
        self.place.jobs.start("tidy", {"x": 1})
        self.assertEqual(len(self.place.files.list("jobs/")), 1)

    def test_an_order_that_is_late_is_waited_for_and_one_that_never_comes_ends_it(self):
        addresses = self.cloud.addresses(JUDGE)
        env = {"RACKY_ADDRESSES": json.dumps(addresses), "CLOUD_RUN_EXECUTION": "x-1",
               "RACKY_NAMES": json.dumps({"project": PROJECT, "region": REGION, "bucket": BUCKET})}
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            if len(slept) == 3:
                self.place.files.put("repair/in/jobs/x-1.json", json.dumps(JOB).encode())
        with standing_in() as ran:
            entry.fix("@judge", env, self.cloud.now, sleep)
            with self.assertRaisesRegex(RuntimeError, "No order came"):
                entry.fix("@judge", {**env, "CLOUD_RUN_EXECUTION": "x-2"}, self.cloud.now, slept.append)
        self.assertEqual([job for _, _, job in ran], [JOB | {"seconds": 600}])
        self.assertLess(sum(slept), containers._START)

    def test_the_order_to_publish_arrives_as_it_was_asked_and_can_be_asked_again(self):
        with standing_in() as ran:
            for _ in range(2):
                self.place.jobs.start("@think", PUBLISH)
                self.assertEqual(self.cloud.containers.work_jobs(), 1)
        self.assertEqual([(who, job) for who, _, job in ran], [("think", PUBLISH | {"seconds": 1260})] * 2)

    def test_each_in_its_folders(self):
        self.person.files.put("code/old.zip", b"old")
        each_in_its_folders(self, lambda key: self.cloud.objects[BUCKET].get(key, (None,))[0], {
            "engine": StorageFiles(self.google_of(WORK), BUCKET), "think": self.files_of(THINK), "judge": self.files_of(JUDGE)})

    def test_google_refuses_what_is_outside_their_folders(self):
        self.person.files.put("repair/done/r1.json", b"{}")
        thinker, judge = self.files_of(THINK), self.files_of(JUDGE)
        self.assertIsNone(thinker.get("repair/done/r1.json"))
        self.assertIsNone(judge.get("runs/x"))
        for files, key in ((thinker, "repair/verdict/r1/1.json"), (judge, "repair/tried/r1/1.zip"), (judge, "code/x.zip"),
                           (judge, "repair/in/r1.zip")):
            with self.assertRaises(Refused):
                files.put(key, b"x")
        self.assertTrue(judge.put("repair/verdict/r1/1.json", b"yes", if_absent=True))
        self.assertFalse(judge.put("repair/verdict/r1/1.json", b"no", if_absent=True))
        self.cloud.refuse["upload"] = [Wrong(412, "conditionNotMet", "At least one of the pre-conditions you specified did not hold.")]
        self.assertFalse(judge.put("repair/verdict/r1/2.json", b"no", if_absent=True))  # a outra resposta que ele pode dar
        with self.assertRaises(Refused):  # nem por cima do próprio
            judge.put("repair/verdict/r1/1.json", b"no")
        self.assertEqual(self.place.files.get("repair/verdict/r1/1.json"), b"yes")

    def test_the_judge_cannot_call_claude(self):
        def ask(who):
            found = claude.endpoint(of_service(f"{self.cloud.url}/metadata/{who}"), PROJECT)
            self.assertEqual((found.shape, found.url), (
                "vertex", "https://aiplatform.googleapis.com/v1/projects/demo-project/locations/global/"
                          "publishers/anthropic/models/claude-opus-5-6:rawPredict"))
            client = Client(tries=1)
            self.addCleanup(client.close)
            with nothing_leaves(self.cloud):
                headers = {**found.headers("POST", found.url, b"{}"), "content-type": "application/json"}
                return client.post(found.url, data=b"{}", headers=headers)
        self.assertEqual(ask(THINK).status, 200)
        with self.assertRaises(HTTPError) as refused:
            ask(JUDGE)
        self.assertEqual(refused.exception.status, 403)

    def test_no_key_of_any_kind_is_kept(self):
        self.assertNotRegex(self.everything(), re.compile("api[_-]?key|x-goog-api-key", re.IGNORECASE))


if __name__ == "__main__":
    unittest.main()
