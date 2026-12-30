"""O que vai para o Azure, como está no disco: o molde já compilado, o `host.json` e os dois programas que o Azure roda sozinho.

`tests/fakes/azure/snapshots/` é cada recurso que o molde cria, resolvido pelo compilador oficial em `tests/live/test_azure_bicep.py`.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from racky import model
from racky.engine import clock
from racky.places.azure import entry, listing, planner
from racky.places.azure.listing import Person
from racky.places.azure.names import names
from racky.places.azure.ports import StorageQueue
from tests.fakes.azure import shop
from tests.fakes.azure.arm import SUBSCRIPTION
from tests.fakes.azure.cloud import EMAIL, PERSON
from tests.helpers import FakeServer

SNAPSHOTS = Path(__file__).parent / "fakes/azure/snapshots"
CASES: dict[str, dict[str, Any]] = {"live": {}, "browser": shop.PORTAL, "runs": shop.SCHEDULED}
ANA = Person(PERSON, "User", EMAIL)
STACK = (planner.INFRA / "stack.json").read_text(encoding="utf-8")
HOST = json.loads((planner.INFRA / "host.json").read_text(encoding="utf-8"))


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def look(self, case: str) -> tuple[model.Pipeline, list[listing.Part], dict[str, dict[str, Any]]]:
        """O pipeline deste caso, as linhas que o plano mostraria e o que o molde cria, por endereço."""
        pipeline = model.load(shop.folder(self.folder / case, **CASES[case]))
        parts = listing.parts(pipeline, SUBSCRIPTION, names(SUBSCRIPTION, pipeline.name), ANA, *planner.SIZES[pipeline.mode])
        made = json.loads((SNAPSHOTS / f"{case}.json").read_text(encoding="utf-8"))["resources"]
        return pipeline, parts, {one["id"].lower(): one for one in made}

    def one(self, made: dict[str, dict[str, Any]], kind: str) -> dict[str, Any]:
        found, = (one for one in made.values() if one["type"] == kind)
        return found


class TheList(Case):
    def test_shows_everything_the_template_creates_and_nothing_else(self):
        for case in CASES:
            with self.subTest(case):
                _, parts, made = self.look(case)
                said = {"changes": [{"resourceId": one["id"], "changeType": "Create", "after": one} for one in made.values()]}
                self.assertEqual({item.change for item in listing.compare(said, parts, ANA, ())}, {"create"})
                shown = {id for part in parts if not part.grants for id in part.ids}
                self.assertEqual(shown, {id for id in made if listing._GRANT not in id})
                self.assertEqual(sum(len(part.grants) for part in parts), sum(listing._GRANT in id for id in made))

    def test_its_numbers_are_the_ones_of_the_template(self):
        for case in CASES:
            with self.subTest(case):
                _, parts, made = self.look(case)
                said = {f"{part.item.service} {part.item.name}": part.item.detail for part in parts}
                scale = self.one(made, "Microsoft.Web/sites")["properties"]["functionAppConfig"]["scaleAndConcurrency"]
                logs = self.one(made, "Microsoft.OperationalInsights/workspaces")["properties"]
                self.assertIn(f"At most {scale['maximumInstanceCount']} machines of {scale['instanceMemoryMB']:,} MB",
                              said["Functions plan racky-shop-orders-plan"])
                self.assertEqual(said["Log store racky-shop-orders-logs"],
                                 f"Errors, for {logs['retentionInDays']} days. At most {logs['workspaceCapping']['dailyQuotaGb']} GB a day")
                self.assertIn(f"for {self.days(made)['raw']} days", said["Blob container files"])
                self.assertIn(f"not done in {StorageQueue.LIVES} tries", said["Queue work-poison"])

    def days(self, made):
        rules = self.one(made, "Microsoft.Storage/storageAccounts/managementPolicies")["properties"]["policy"]["rules"]
        return {rule["definition"]["filters"]["prefixMatch"][0].removeprefix("files/").rstrip("/"):
                rule["definition"]["actions"]["baseBlob"]["delete"]["daysAfterModificationGreaterThan"]
                for rule in rules if rule["enabled"]}

    def test_files_live_as_long_as_on_the_mac_and_what_is_still_needed_never_expires(self):
        _, _, made = self.look("live")
        self.assertEqual(self.days(made), {"jobs": 7, **{folder.rstrip("/"): age // 86_400 for folder, age in clock.OLD.items()}})


class Safety(Case):
    def test_everything_that_can_carry_our_label_does(self):
        for case in CASES:
            _, _, made = self.look(case)
            for one in made.values():
                if one["id"].count("/") <= 8:  # o que está dentro de outra coisa não tem rótulo
                    self.assertEqual(one["tags"], {"racky-managed": "true", "racky-pipeline": "shop-orders"}, one["id"])

    def test_nothing_is_public_but_the_app_and_it_only_speaks_https(self):
        _, _, made = self.look("browser")
        storage, app = (self.one(made, kind)["properties"] for kind in ("Microsoft.Storage/storageAccounts", "Microsoft.Web/sites"))
        wanted = {"allowBlobPublicAccess": False, "allowSharedKeyAccess": False, "supportsHttpsTrafficOnly": True,
                  "minimumTlsVersion": "TLS1_2"}
        self.assertEqual({name: storage[name] for name in wanted}, wanted)
        self.assertEqual((app["httpsOnly"], app["siteConfig"]["minTlsVersion"]), (True, "1.2"))
        for kind, name, value in (("blobServices/containers", "publicAccess", "None"),
                                  ("basicPublishingCredentialsPolicies", "allow", False)):
            self.assertEqual({one["properties"][name] for one in made.values() if one["type"].endswith(kind)}, {value})
        self.assertIs(self.one(made, "Microsoft.Insights/components")["properties"]["DisableLocalAuth"], True)
        self.assertNotIn("ingress", json.dumps(self.one(made, "Microsoft.App/jobs")))

    def test_no_secret_goes_through_it(self):
        """O que o molde pede não tem lugar para segredo, e a única chave que ele usa vai de um serviço do Azure para outro."""
        self.assertEqual(set(json.loads(STACK)["parameters"]), {"location", "pipeline", "names", "person", "functions", "job", "python"})
        self.assertEqual(re.findall(r"list\w*\(", STACK), ["listKeys("])
        self.assertIn('"sharedKey": "[listKeys(', STACK)
        self.assertNotIn("securestring", STACK.lower())

    def test_the_pipeline_only_gets_ready_made_roles_and_only_on_its_own_things(self):
        for case in CASES:
            _, _, made = self.look(case)
            where = {id.partition(listing._GRANT)[0] for id in made if listing._GRANT in id}
            self.assertTrue(where < set(made), case)
            self.assertNotIn(self.one(made, "Microsoft.Resources/resourceGroups")["id"].lower(), where)


class TheHost(unittest.TestCase):
    """Os prazos de uma execução, que estão em três lugares."""

    def test_azure_waits_longer_than_the_work_takes(self):
        hours, minutes, seconds = map(int, HOST["functionTimeout"].split(":"))
        self.assertEqual(hours * 3600 + minutes * 60 + seconds, entry.LEASE)
        self.assertLessEqual(entry.WORK + 60, entry.LEASE)

    def test_one_message_at_a_time_and_we_give_up_before_azure_does(self):
        """Quem escolhe quantas mensagens entram juntas é `entry.py`, que olha se alguma já voltou."""
        queues = HOST["extensions"]["queues"]
        self.assertEqual((queues["batchSize"], queues["newBatchThreshold"], queues["messageEncoding"]), (1, 0, "base64"))
        self.assertGreater(queues["maxDequeueCount"], StorageQueue.LIVES)

    def test_the_address_of_a_webhook_has_no_prefix(self):
        self.assertEqual(HOST["extensions"]["http"]["routePrefix"], "")


class ThePackage(Case):
    def test_runs_alone(self):
        """O que é publicado, num processo que não vê o resto do repositório: só o que está no pacote e o módulo que o Azure põe lá."""
        at, content = self.folder / "app", planner.content(model.load(shop.folder(self.folder / "pipeline")))
        for name, data in {**content, "version.txt": b"abc", "azure/functions.py": _STAND_IN}.items():
            (at / name).parent.mkdir(parents=True, exist_ok=True)
            (at / name).write_bytes(data)
        run = ("import sys; sys.path.insert(0, sys.argv[1]); import function_app, os; "
               "print(*function_app.app.names, os.environ['RACKY_VERSION'])")
        done = subprocess.run([sys.executable, "-I", "-B", "-c", run, str(at)], cwd=self.folder, capture_output=True, text=True, timeout=30)
        self.assertEqual((done.stdout, done.stderr), ("receive work clock abc\n", ""))


_STAND_IN = b'''
class AuthLevel: ANONYMOUS = 0
class HttpRequest: ...
class HttpResponse: ...
class QueueMessage: ...
class TimerRequest: ...
class FunctionApp:
    def __init__(self, http_auth_level): self.names = []
    def function_name(self, name): return lambda run: self.names.append(name) or run
    def route(self, **_): return lambda run: run
    queue_trigger = timer_trigger = route
'''


class TheContainer(Case):
    """`infra/job.py`: roda antes de existir qualquer código nosso no contêiner."""

    def setUp(self):
        super().setUp()
        self.text = (planner.INFRA / "job.py").read_text(encoding="utf-8")
        self.program: dict[str, Any] = {"__name__": "step"}
        exec(compile(self.text, "job.py", "exec"), self.program)
        self.waited: list[float] = []

    def test_the_template_carries_it_whole(self):
        for case in ("browser", "runs"):
            container, = self.one(self.look(case)[2], "Microsoft.App/jobs")["properties"]["template"]["containers"]
            self.assertEqual((container["command"], container["args"]), (["python3", "-c"], [self.text]))

    @contextlib.contextmanager
    def cloud(self, files: dict[str, Any], **env: str):
        """Os arquivos do pipeline, cada um com as respostas que dá, em ordem: um status, um conteúdo, ou uma lista deles."""
        left = {path: list(answer) if isinstance(answer, list) else [answer] for path, answer in files.items()}

        def answer(seen):
            if seen.path == "/identity":
                return (200, {"access_token": "t"}) if seen.headers["x-identity-header"] == "h" else (401, {})
            said = left.get(seen.path, [404])
            one = said.pop(0) if len(said) > 1 else said[0]
            return (one, "") if isinstance(one, int) else (200, one)
        with FakeServer(answer) as server:
            env = {"AZURE_CLIENT_ID": "c", "IDENTITY_ENDPOINT": f"{server.url}/identity", "IDENTITY_HEADER": "h", "RACKY_STORAGE": "s",
                   "CONTAINER_APP_JOB_EXECUTION_NAME": "shop-orders-1", **env}
            self.program |= {"STORAGE": f"{server.url}/", "HOME": str(self.folder / "home")}
            with mock.patch.dict("os.environ", env), mock.patch("time.sleep", self.waited.append), \
                 mock.patch("os.execv", side_effect=lambda *_: setattr(self, "given", dict(os.environ))) as execv, \
                 mock.patch("subprocess.run") as pip:
                yield server, execv, pip

    def package(self, **extra: bytes) -> bytes:
        return planner.package.pack({"racky/__init__.py": b"", **{f"pipeline/{name}": data for name, data in extra.items()}})

    def test_waits_for_the_order_then_gets_the_code_of_that_version(self):
        files = {"/jobs/shop-orders-1.json": [404, 404, '{"version": "abc", "payload": {}}'], "/code/abc.zip": self.package()}
        with self.cloud(files) as (server, execv, pip):
            self.program["main"]()
        self.assertEqual((self.waited, pip.called), ([2, 2], False))
        self.assertEqual(execv.call_args.args[1][1:], ["-m", "racky.places.azure.entry", "job"])
        self.assertTrue((self.folder / "home/app/racky/__init__.py").exists())
        self.assertEqual(self.given["PYTHONPATH"], f"{self.folder}/home/app:{self.folder}/home/app/pipeline/packages")
        said = {(seen.headers["authorization"], seen.headers["x-ms-version"], "x-ms-date" in seen.headers) for seen in server.seen[1:]}
        self.assertEqual(said, {("Bearer t", "2023-11-03", True)})

    def test_the_packages_that_come_in_the_code_are_used_as_they_are(self):
        with self.cloud(self.ordered()) as (_, _, pip):
            self.program["main"]()
        self.assertEqual((pip.called, (self.folder / "home/app/pipeline/packages/pypdf.py").exists()), (False, True))

    def test_the_browser_has_another_python_so_it_gets_its_own(self):
        """Só os prontos: um pacote que precisa compilar rodaria código de fora na hora de instalar."""
        with self.cloud(self.ordered(), PLAYWRIGHT="1.66.0") as (_, _, pip):
            self.program["main"]()
        inside = f"{self.folder}/home/app/pipeline"
        self.assertEqual(pip.call_args.args[0][1:], [
            "-m", "pip", "install", "--quiet", "--no-cache-dir", "--only-binary", ":all:", "--target", f"{inside}/packages",
            "playwright==1.66.0", "tzdata", "-r", f"{inside}/requirements.txt"])
        self.assertFalse(Path(inside, "packages/pypdf.py").exists())

    def ordered(self) -> dict[str, Any]:
        code = self.package(**{"requirements.txt": b"pypdf==6.1.0", "packages/pypdf.py": b""})
        return {"/jobs/shop-orders-1.json": '{"version": "abc"}', "/code/abc.zip": code}

    def test_a_stumble_is_tried_again_and_a_refusal_is_not(self):
        with self.cloud({"/a": [500, 429, "done"], "/b": 403, "/c": 503}) as (server, *_):
            self.assertEqual((self.program["fetch"](f"{server.url}/a", {}), self.waited), (b"done", [1, 2]))
            for path, asked in (("/b", 1), ("/c", 6)):
                with self.assertRaises(self.program["urllib"].error.HTTPError):
                    self.program["fetch"](server.url + path, {})
                self.assertEqual(sum(seen.path == path for seen in server.seen), asked)

    def test_without_an_order_or_its_code_it_stops_and_says_why(self):
        order = {"/jobs/shop-orders-1.json": '{"version": "abc"}'}
        for files, why, waited in (({}, "No order came for this job.", 120),
                                   (order, "The code abc is gone. Publish the pipeline again.", 0)):
            self.waited.clear()
            with self.subTest(why), self.cloud(files) as (_, execv, _), self.assertRaises(SystemExit) as found:
                self.program["main"]()
            self.assertEqual((found.exception.code, sum(self.waited), execv.called), (why, waited, False))


if __name__ == "__main__":
    unittest.main()
