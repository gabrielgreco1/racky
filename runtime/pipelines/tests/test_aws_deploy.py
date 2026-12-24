"""Planejar, criar, atualizar, pausar e apagar na AWS, com a ferramenta `aws` de mentira (`fakes/aws/cli.py`) na frente do PATH."""

from __future__ import annotations

import dataclasses
import io
import json
import os
import re
import tempfile
import time
import unittest
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any
from unittest import mock

from racky.places import package
from racky.places.aws.build import PATIENCE, Unfinished
from racky.places.aws.deploy import AwsDeployer
from racky.places.base import Account, Approval, Command, Deployment, NotApproved, Plan, SignInNeeded
from racky.ports import PlaceError
from tests.fakes.aws import shop
from tests.fakes.aws.cli import FakeCli, Said
from tests.fakes.aws.server import ACCOUNT, REGION, FakeAws, Wrong

DATA, APP = "racky-shop-orders-data", "racky-shop-orders-app"
KEEPS_REPLACED = {"Type": "Resource", "ResourceChange": {
    "Action": "Modify", "LogicalResourceId": "Files", "PhysicalResourceId": "racky-shop-orders-0a1b", "ResourceType": "AWS::S3::Bucket",
    "Replacement": "True", "Scope": ["Properties"],
    "Details": [{"Target": {}, "Evaluation": "Static", "ChangeSource": "DirectModification"}]}}


class Case(unittest.TestCase):
    program = False  # abrir a `aws` de mentira como programa a cada comando, ou responder aqui mesmo, que é bem mais rápido

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="racky-aws-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.aws = self.enterContext(FakeAws())
        self.cli = self.enterContext(FakeCli(self.aws))
        nowhere = {"AWS_CONFIG_FILE": str(self.folder / "config"), "AWS_SHARED_CREDENTIALS_FILE": str(self.folder / "credentials")}
        self.enterContext(mock.patch.dict(os.environ, {**self.cli.env, **nowhere}))
        if not self.program:
            self.enterContext(mock.patch("racky.places.base.subprocess.run", self.cli.instead))
        self.command = Command("aws", env={"AWS_ENDPOINT_URL": self.aws.url})
        self.deployer = AwsDeployer(self.command, now=self.aws.now, sleep=self.aws.pass_time)
        self.addCleanup(lambda: [door.close() for door in self.deployer._session._doors.values()])
        self.account = Account("aws", ACCOUNT, "acme", "ana@acme.com", REGION, "acme")
        self.said: list[str] = []
        self.pipeline = shop.folder(self.folder / "shop")
        engine = self.folder / "engine/http.py"  # um motor de um arquivo: aqui só importa que ele vai junto
        engine.parent.mkdir()
        engine.write_text("x = 1\n")
        self.enterContext(mock.patch.object(package, "ENGINE", engine.parent))

    def change(self, **changes: Any) -> None:
        self.pipeline = shop.folder(self.folder / "shop", **changes)

    def plan(self, current: Deployment | None = None) -> Plan:
        return self.deployer.plan(self.pipeline, self.account, current)

    def create(self, plan: Plan | None = None, current: Deployment | None = None) -> Deployment:
        plan = plan or self.plan(current)
        return self.deployer.create(self.pipeline, plan, yes(plan), shop.CONNECTIONS, self.said.append)

    def removal(self, deployment: Deployment, data: bool) -> Plan:
        return self.deployer.removal("shop-orders", deployment, data)

    def remove(self, deployment: Deployment, data: bool) -> None:
        plan = self.removal(deployment, data)
        self.deployer.remove(plan, deployment, yes(plan), self.said.append)

    def standing(self) -> list[str]:
        return sorted(stack["name"] for stack in self.cli.standing())


def yes(plan: Plan) -> Approval:
    return Approval(plan.hash, "app", time.time())


def rows(plan: Plan, change: str) -> list[str]:
    return [f"{item.service} {item.name}" for item in plan.items if item.change == change]


class TestPlan(Case):
    def test_it_lists_every_resource_in_words_and_only_reads(self) -> None:
        plan = self.plan()
        self.assertEqual(Counter(item.change for item in plan.items), {"create": len(plan.items)})
        found = [(item.service, item.name) for item in plan.items]
        self.assertEqual(Counter(service for service, _ in found), {
            "S3": 1, "DynamoDB": 1, "SQS": 2, "Lambda": 3, "IAM role": 4, "EventBridge": 1, "CloudWatch": 2, "Parameter Store": 3,
            "Code": 1, "CloudFormation": 2})
        self.assertIn(("Lambda", "racky-shop-orders-work"), found)
        self.assertIn(("Parameter Store", "/racky/shop-orders/webhook-shop"), found)
        self.assertEqual([item.name for item in plan.items if item.public], ["racky-shop-orders-receive"])
        self.assertEqual([item.service for item in plan.items if item.keeps], ["S3", "DynamoDB"])
        self.assertRegex(plan.cost, r"^(Under )?US\$ \d+( to \d+)? a month$")
        self.assertEqual((plan.place, plan.does, plan.region, plan.version), ("aws", "create", REGION, self.version()))
        self.assertEqual(sorted(plan.files), [f"{APP}.json", f"{DATA}.json"])
        self.assertEqual(self.cli.changed(), [])
        self.assertEqual({name for name, _ in self.aws.seen} - {"GetItem"}, set())
        for item in plan.items:
            self.assertNotRegex(item.detail, r"[–—]|^$")

    def version(self) -> str:
        return package.version(package.files(self.pipeline, "aws"))

    def test_every_resource_of_the_templates_is_in_one_row(self) -> None:
        self.change(nodes=shop.LONG)
        plan = self.plan()
        for body in plan.files.values():
            stack = json.loads(body)
            told = [id for row in stack["Metadata"]["Racky"] for id in row["makes"]]
            self.assertEqual(sorted(told), sorted(stack["Resources"]))
            for row in stack["Metadata"]["Racky"]:
                self.assertIn((row["service"], row["name"], row["detail"]), [(item.service, item.name, item.detail) for item in plan.items])

    def test_the_same_question_gives_the_same_hash_and_new_code_another(self) -> None:
        first = self.plan().hash
        self.assertEqual(self.plan().hash, first)
        self.change(files={"steps/tidy.py": "def tidy(row):\n    return {**row}\n"})
        self.assertNotEqual(self.plan().hash, first)

    def test_the_network_and_fargate_come_only_with_a_long_step_or_a_browser(self) -> None:
        self.assertFalse({"VPC", "Fargate"} & {item.service for item in self.plan().items})
        self.assertNotIn("describe-vpcs", {command[2] for command in self.cli.ran})
        self.change(nodes=shop.LONG)
        found = Counter(item.service for item in self.plan().items)
        self.assertEqual((found["VPC"], found["Fargate"]), (1, 2))

    def test_it_warns_about_the_limits_of_the_account(self) -> None:
        self.cli.free, self.cli.networks = 10, 5
        self.change(nodes=shop.LONG, region="us-east-1")
        plan = self.plan()
        text = " ".join(plan.warnings)
        self.assertIn("runs few functions at a time", text)
        self.assertIn("5 networks in us-east-1", text)
        self.assertNotIn("ReservedConcurrentExecutions", plan.files[f"{APP}.json"])

    def test_an_account_of_the_free_plan_says_when_aws_closes_it(self) -> None:
        self.assertNotIn("free plan", " ".join(self.plan().warnings))
        self.cli.closes = "2027-03-04T12:00:00+00:00"
        self.assertIn("This account is on the AWS free plan. AWS closes it on March 4, 2027, or before if its credits end, and this "
                      "pipeline stops. Move the account to the paid plan to keep it.", self.plan().warnings)
        self.cli.answers["freetier get-account-plan-state"] = "You cannot see that"  # sem poder perguntar, só falta o aviso
        self.assertNotIn("free plan", " ".join(self.plan().warnings))

    def test_what_it_gets_to_do_in_a_bucket_of_the_person(self) -> None:
        there = {"connector": "s3", "connection": "aws"}
        self.change(nodes={
            "archive": {**there, "kind": "destination", "title": "Archive", "after": ["tidy"], "how": "append",
                        "config": {"bucket": "acme-archive", "path": "orders/{date}.csv"}},
            "exports": {**there, "kind": "source", "title": "Exports", "start": {"every": "1h"}, "config": {"bucket": "acme-exports"}}})
        self.assertNotIn("your bucket", " ".join(self.plan().warnings))  # com a conexão, quem entra é a chave da pessoa
        nodes = tuple(dataclasses.replace(node, connection=None) if node.connector == "s3" else node for node in self.pipeline.nodes)
        self.pipeline = dataclasses.replace(self.pipeline, nodes=nodes)
        warnings = self.plan().warnings
        self.assertIn("Archive has no key of its own, so this pipeline gets to read and write files that begin with orders/ in your bucket "
                      "acme-archive.", warnings)
        self.assertIn("Exports has no key of its own, so this pipeline gets to read every file in your bucket acme-exports.", warnings)

    def test_a_far_region_says_whose_price_it_is(self) -> None:
        self.change(region="sa-east-1")
        self.assertIn("The price uses the AWS list for us-east-1. In sa-east-1 it can be up to twice as much.", self.plan().warnings)

    def test_what_it_refuses(self) -> None:
        elsewhere = Deployment("aws", "shop-orders", self.account, "sa-east-1", "0", 0.0)
        with self.assertRaisesRegex(PlaceError, "already in sa-east-1"):
            self.plan(elsewhere)
        self.change(region="cn-north-1")
        with self.assertRaisesRegex(PlaceError, "public regions"):
            self.plan()
        self.change(nodes={f"tidy{number}": {**shop.NODES["tidy"], "runs": "job"} for number in range(300)})
        with self.assertRaisesRegex(PlaceError, "Split it in two"):
            self.plan()

    def test_the_profile_must_still_be_of_the_account_the_person_chose(self) -> None:
        self.cli.profiles["acme"]["account"] = "999999999999"
        with self.assertRaisesRegex(PlaceError, "now in the account 999999999999, not 123456789012"):
            self.plan()

    def test_a_region_that_is_turned_off(self) -> None:
        whole = self.cli.answer

        def off(arguments: list[str]) -> Any:
            if arguments[0] in ("cloudformation", "ssm"):
                raise signed_out()
            return whole(arguments)
        with mock.patch.object(self.cli, "answer", off), self.assertRaisesRegex(PlaceError, "Turn that region on") as caught:
            self.plan()
        self.assertNotIsInstance(caught.exception, SignInNeeded)

    def test_signed_out_says_how_to_sign_in(self) -> None:
        self.cli.profiles["acme"] |= {"problem": "expired", "sso_session": "acme"}
        with self.assertRaises(SignInNeeded) as caught:
            self.plan()
        self.assertEqual(caught.exception.command, ["aws", "sso", "login", "--profile", "acme"])

    def test_a_stack_racky_did_not_create_is_left_alone(self) -> None:
        self.create()
        next(stack for stack in self.cli.standing() if stack["name"] == APP)["tags"] = []
        with self.assertRaisesRegex(PlaceError, f"a stack called {APP} that Racky did not create"):
            self.plan()

    def test_a_stack_aws_is_still_changing(self) -> None:
        self.create()
        stack = next(stack for stack in self.cli.standing() if stack["name"] == APP)
        for status, words in (("UPDATE_IN_PROGRESS", "still working"), ("UPDATE_ROLLBACK_FAILED", "Continue update rollback"),
                              ("DELETE_FAILED", "Remove the pipeline, then create it again")):
            with self.subTest(status), self.assertRaisesRegex(PlaceError, words):
                stack["status"] = status
                self.plan()


def signed_out() -> Exception:
    from tests.fakes.aws.cli import Said
    return Said("InvalidClientTokenId", "DescribeStacks", "The security token included in the request is invalid")


class TestCreate(Case):
    def test_it_makes_the_list_and_the_second_time_changes_nothing(self) -> None:
        deployment = self.create()
        self.assertEqual(self.standing(), [APP, DATA])
        self.assertEqual(self.cli.changed(), [
            "cloudformation create-change-set", "cloudformation execute-change-set", "s3api put-object", "s3api put-object",
            "cloudformation create-change-set", "cloudformation execute-change-set"])
        labels = [{"Key": "racky-managed", "Value": "true"}, {"Key": "racky-pipeline", "Value": "shop-orders"}]
        self.assertTrue(all(stack["tags"] == labels for stack in self.cli.standing()))
        self.assertEqual(sorted(self.aws.parameters), ["/racky/shop-orders/sheet-acme", "/racky/shop-orders/shop-acme"])
        self.assertEqual(sorted(key for key in self.aws.objects if key.startswith("code/")),
                         [f"code/{deployment.version}-aws.zip", f"code/{deployment.version}.zip"])
        self.assertEqual(deployment.address, f"{self.aws.url}/door")
        self.assertLessEqual({"bucket", "table", "queue", "dead", "work", "brake", "receive", "mapping"}, set(deployment.names))
        code = self.deployer.connect(deployment).state.get("meta", "code")
        self.assertEqual({**code.data, "at": 0}, {"version": deployment.version, "at": 0, "by": "app", "why": "published"})
        self.assertIn("Lambda racky-shop-orders-work is ready", self.said)
        self.assertIn("Sign-in shop-acme saved", self.said)

        again = self.plan(deployment)
        kept = [item.name for item in again.items if item.change == "keep"]
        self.assertEqual([item.name for item in again.items if item.name not in kept], ["/racky/shop-orders/webhook-shop"])  # do motor
        before, written = len(self.cli.changed()), self.writes()
        self.assertEqual(dataclasses.replace(self.create(again), at=0), dataclasses.replace(deployment, at=0))
        self.assertEqual((self.cli.changed()[before:], self.writes()), ([], written))

    def writes(self) -> list[str]:
        """O que mudou na conta sem passar pela `aws`. A pergunta à função é uma chamada, e não muda nada."""
        return [name for name, _ in self.aws.seen if re.match(r"Put|Delete|Update|Add|Send|Run|Stop|Set|PUT", name)]

    def test_no_secret_goes_through_the_terminal_the_plan_or_the_deployment(self) -> None:
        plan = self.plan()
        deployment = self.create(plan)
        told = json.dumps([self.cli.ran, self.command.ran, self.said, dict(plan.files), dict(deployment.names)])
        for secret in (shop.SECRET, "sheet-token-value", "fake/secret+key"):
            self.assertNotIn(secret, told)
            self.assertFalse(any(secret in json.dumps(stack["body"]) for stack in self.cli.standing()))

    def test_nothing_changes_without_the_yes_of_the_person_to_this_very_plan(self) -> None:
        plan = self.plan()
        other = Approval("0" * 64, "app", time.time())
        old = Approval(plan.hash, "app", time.time() - 3600)
        for approval in (other, old):
            with self.subTest(approval.hash[:4]), self.assertRaises(NotApproved):
                self.deployer.create(self.pipeline, plan, approval, shop.CONNECTIONS, self.said.append)
        self.change(files={"steps/tidy.py": "def tidy(row):\n    return None\n"})
        with self.assertRaisesRegex(NotApproved, "The code changed after this plan"):
            self.create(plan)
        self.assertEqual((self.cli.changed(), self.aws.objects, self.aws.parameters), ([], {}, {}))
        self.create()
        with self.assertRaises(NotApproved):  # um sim vale para uma vez, e não abre a ferramenta para o resto
            self.deployer._session.cli(self.account, REGION).ask("cloudformation", "delete-stack", "--stack-name", APP, changes=True)

    def test_new_code_is_one_row_and_only_the_functions_change(self) -> None:
        first = self.create()
        tags = {"racky-pipeline": "shop-orders"}
        self.aws.parameters["/racky/shop-orders/webhook-shop"] = {"Value": "{}", "Type": "SecureString", "tags": tags}
        self.change(files={"steps/tidy.py": "def tidy(row):\n    return {**row}\n"})
        plan = self.plan(first)
        self.assertEqual(rows(plan, "update"), [f"Code {plan.version}"])
        self.assertEqual(len(rows(plan, "keep")), len(plan.items) - 1)
        before = len(self.cli.changed())
        second = self.create(plan)
        self.assertEqual(self.cli.changed()[before:], ["s3api put-object", "s3api put-object", "cloudformation create-change-set",
                                                       "cloudformation execute-change-set"])
        self.assertEqual((second.version, second.names), (plan.version, first.names))
        self.assertEqual(self.deployer.connect(second).state.get("meta", "code").data["version"], plan.version)

    def test_a_node_that_leaves_takes_its_door_and_its_sign_in_along(self) -> None:
        first = self.create()
        self.change(nodes={"shop": {"start": {"every": "1h"}, "connection": "other-shop"}})
        plan = self.plan(first)
        self.assertIn("Lambda racky-shop-orders-receive", rows(plan, "delete"))
        self.assertIn("Parameter Store /racky/shop-orders/shop-acme", rows(plan, "delete"))
        self.assertIn("Parameter Store /racky/shop-orders/other-shop", rows(plan, "create"))
        self.assertFalse(any(item.public for item in plan.items if item.change != "delete"))
        self.cli.wanted = ("other-shop", "sheet-acme")
        second = self.create(plan)
        self.assertEqual((second.address, sorted(self.aws.parameters)), ("", ["/racky/shop-orders/sheet-acme"]))
        self.assertIn("Still without a sign-in: other-shop. What comes from there waits for it.", self.said)

    def test_a_repair_that_went_out_since_shows_up_and_gives_way(self) -> None:
        deployment = self.create()
        self.deployer.connect(deployment).state.put("meta", "code", {"version": "0a1b2c3d4e5f", "at": 0, "by": "app", "why": "fix"})
        plan = self.plan(deployment)
        self.assertIn(f"Code {plan.version}", rows(plan, "update"))
        self.create(plan)
        self.assertEqual(self.deployer.connect(deployment).state.get("meta", "code").data["version"], plan.version)

    def test_a_newer_token_in_the_cloud_is_not_replaced_by_the_old_one_of_the_mac(self) -> None:
        secrets = self.deployer.connect(self.create()).secrets
        mine = shop.CONNECTIONS["sheet-acme"]
        secrets.put("sheet-acme", {**mine, "access_token": "renewed there", "renewed_at": 1_700_000_500})
        self.create()
        self.assertEqual(secrets.get("sheet-acme")["access_token"], "renewed there")
        later = {**shop.CONNECTIONS, "sheet-acme": {**mine, "access_token": "signed in again", "signed_in_at": 1_700_009_000}}
        plan = self.plan()
        self.deployer.create(self.pipeline, plan, yes(plan), later, self.said.append)
        self.assertEqual(secrets.get("sheet-acme")["access_token"], "signed in again")

    def test_the_first_answers_can_take_a_while(self) -> None:
        said = {"errorType": "Refused", "errorMessage": "AWS refused GetItem: racky is not authorized to perform: dynamodb:GetItem"}
        early = [(200, said, {"x-amz-function-error": "Unhandled"})] * 3
        call = next(pattern for pattern in self.aws.functions if "work/invocations" in pattern)
        whole = self.aws.functions[call]
        self.aws.functions[call] = lambda fields: early.pop() if early else whole(fields)
        self.create()
        self.assertEqual(early, [])

    def test_a_door_that_never_opens_is_not_called_ready(self) -> None:
        self.aws.door = lambda *_: (403, {}, b"")
        started = self.aws.ahead
        with self.assertRaisesRegex(Unfinished, "The public address answers 403 instead of our code"):
            self.create()
        self.assertGreaterEqual(self.aws.ahead - started, PATIENCE)

    def test_a_function_that_breaks_is_not_called_ready_and_neither_is_it_the_next_time(self) -> None:
        call = next(pattern for pattern in self.aws.functions if "work/invocations" in pattern)
        self.aws.functions[call] = lambda fields: (200, {"errorType": "Runtime.ImportModuleError", "errorMessage": "No module named x"},
                                                   {"x-amz-function-error": "Unhandled"})
        for _ in range(2):
            with self.assertRaisesRegex(Unfinished, "racky-shop-orders-work stopped on an error: No module named x"):
                self.create()

    def test_an_address_closed_by_the_alarm_stays_closed(self) -> None:
        deployment = self.create()
        self.cli.door, self.aws.door = "AWS_IAM", lambda *_: (403, {}, b"")
        self.create(current=deployment)
        self.assertIn("The public address is closed because too many calls came in. Resume the pipeline to open it.", self.said)

    def test_requests_that_answer_nothing_are_repeated(self) -> None:
        self.aws.lost.update({"PutParameter": 1, "PutItem": 1, "GetItem": 1})
        self.create()
        self.assertEqual(self.standing(), [APP, DATA])


class TestPackages(Case):
    def setUp(self) -> None:
        super().setUp()
        self.change(files={"requirements.txt": "pydantic==2.12.0\n"})

    def test_the_packages_go_only_in_the_zip_aws_opens(self) -> None:
        self.cli.wheels = {"pydantic/__init__.py": "x = 1\n", "pydantic/__pycache__/a.pyc": "x", ".lock": ""}
        deployment = self.create()
        plain, whole = (self.names(f"code/{deployment.version}{end}.zip") for end in ("", "-aws"))
        self.assertEqual(whole - plain, {"site/pydantic/__init__.py"})
        self.assertEqual(plain - whole, set())
        uv = next(command for command in self.cli.ran if command[0] == "uv")
        self.assertEqual(uv[1:9], ["pip", "install", "--quiet", "--only-binary", ":all:", "--python-platform", "aarch64-manylinux_2_34",
                                   "--python-version"])
        code = next(item for item in self.plan().items if item.service == "Code")
        self.assertIn("with the packages of requirements.txt", code.detail)

    def names(self, key: str) -> set[str]:
        return set(zipfile.ZipFile(io.BytesIO(self.aws.objects[key][0])).namelist())

    def test_a_package_that_does_not_exist_for_aws_stops_before_the_account_is_touched(self) -> None:
        with mock.patch.object(self.cli, "uv", side_effect=Said("x", "y", "no wheels with a matching platform tag")), \
                self.assertRaisesRegex(PlaceError, "no version ready for AWS.*no wheels") as caught:
            self.create()
        self.assertNotIsInstance(caught.exception, Unfinished)
        self.assertEqual(self.cli.changed(), [])

    def test_too_much_for_a_function_stops_before_the_account_is_touched(self) -> None:
        self.cli.wheels = {f"big/{number}.so": "x" * 1_000_000 for number in range(4)}
        with mock.patch("racky.places.aws.build._BIG", 3), self.assertRaisesRegex(PlaceError, "MB, and AWS takes 3. Use fewer packages"):
            self.create()
        self.assertEqual(self.cli.changed(), [])


class TestHalfway(Case):
    """Falhar no meio diz o que ficou, e dali dá para continuar ou apagar."""

    def halfway(self, *, at: str, why: str = "Resource handler returned message: \"Limit exceeded (Service: Lambda, Status Code: 400)\""
                                             " (RequestToken: 0a, HandlerErrorCode: x)") -> Unfinished:
        self.cli.stop_at = {at: why}
        with self.assertRaises(Unfinished) as caught:
            self.create()
        self.cli.stop_at = {}
        return caught.exception

    def test_creating_stops_and_goes_on_later(self) -> None:
        error = self.halfway(at="Work")
        self.assertIn("AWS stopped at Lambda racky-shop-orders-work: Limit exceeded.", str(error))
        self.assertIn("In your account now: S3 racky-shop-orders-", str(error))
        self.assertIn("DynamoDB racky-shop-orders-state, 2 sign-ins. Plan again to go on from here, or remove the pipeline.", str(error))
        self.assertEqual((self.standing(), error.deployment.version), ([DATA], ""))
        with self.assertRaisesRegex(PlaceError, "did not finish"):
            self.deployer.connect(error.deployment)
        plan = self.plan(error.deployment)
        self.assertIn("DynamoDB racky-shop-orders-state", rows(plan, "keep"))
        self.assertIn("Lambda racky-shop-orders-work", rows(plan, "create"))
        self.assertEqual(self.create(plan).version, plan.version)
        self.assertEqual(self.standing(), [APP, DATA])

    def test_creating_stops_and_is_removed(self) -> None:
        deployment = self.halfway(at="Work").deployment
        self.remove(deployment, data=True)
        self.assertEqual((self.standing(), self.aws.objects, self.aws.parameters), ([], {}, {}))

    def test_nothing_was_created(self) -> None:
        said = str(self.halfway(at="State"))
        self.assertIn("AWS stopped at DynamoDB racky-shop-orders-state: Limit exceeded. Nothing was created.", said)

    def test_aws_does_not_even_start(self) -> None:
        refused = Said("AccessDenied", "ExecuteChangeSet", "ana is not authorized to perform: cloudformation:ExecuteChangeSet")
        with mock.patch.object(self.cli, "cloudformation_execute_change_set", side_effect=refused), self.assertRaises(Unfinished) as caught:
            self.create()
        self.assertEqual(str(caught.exception), "AWS refused ExecuteChangeSet: ana is not authorized to perform: "
                                                "cloudformation:ExecuteChangeSet. Nothing was created.")
        self.assertEqual({stack["status"] for stack in self.cli.stacks.values()}, {"DELETE_COMPLETE"})  # nem o nome ficou na conta
        self.create()
        self.assertEqual(self.standing(), [APP, DATA])

    def test_updating_stops_and_the_old_one_goes_on(self) -> None:
        first = self.create()
        self.change(files={"steps/tidy.py": "def tidy(row):\n    return {**row}\n"})
        error = self.halfway(at="Work")
        self.assertIn("The pipeline runs as it did before. Plan again to try once more.", str(error))
        self.assertEqual((error.deployment.version, error.deployment.names), (first.version, first.names))
        self.assertEqual(self.deployer.connect(first).state.get("meta", "code").data["version"], first.version)
        self.assertEqual(self.create().version, self.plan().version)

    def test_what_aws_would_do_beyond_the_list_stops_it(self) -> None:
        self.create()
        self.change(limits={"events_per_day": 5000})
        self.cli.extra = [KEEPS_REPLACED]
        self.cli.ran.clear()
        with self.assertRaisesRegex(Unfinished, "AWS would also change racky-shop-orders-0a1b, which is not on the list you approved. "
                                                "Nothing was changed."):
            self.create()
        self.assertEqual(self.cli.changed()[-2:], ["cloudformation create-change-set", "cloudformation delete-change-set"])
        self.assertNotIn("cloudformation execute-change-set", self.cli.changed())

    def test_a_bucket_with_data_is_never_replaced(self) -> None:
        self.create()
        stack = next(stack for stack in self.cli.standing() if stack["name"] == DATA)
        old = json.loads(stack["body"])
        old["Resources"]["Files"]["Properties"]["LifecycleConfiguration"] = {"Rules": []}
        stack["body"] = json.dumps(old)
        whole = self.cli.differences

        def replacing(*given: Any) -> list[dict[str, Any]]:
            found = whole(*given)
            for one in found:
                one["ResourceChange"]["Replacement"] = "True"
            return found
        with mock.patch.object(self.cli, "differences", replacing), \
                self.assertRaisesRegex(Unfinished, "AWS would replace racky-files, and what is in it would be lost. Nothing was changed."):
            self.create()

    def test_the_sign_in_ends_in_the_middle(self) -> None:
        whole = self.cli.cloudformation_execute_change_set

        def last(options: Any) -> None:
            whole(options)
            self.cli.profiles["acme"]["problem"] = "expired"
        with mock.patch.object(self.cli, "cloudformation_execute_change_set", last), self.assertRaises(Unfinished) as caught:
            self.create()
        self.assertIsInstance(caught.exception.__cause__, SignInNeeded)
        self.assertIn("Racky could not see what is in your account now", str(caught.exception))
        del self.cli.profiles["acme"]["problem"]
        self.create(current=caught.exception.deployment)
        self.assertEqual(self.standing(), [APP, DATA])


class TestRemove(Case):
    def setUp(self) -> None:
        super().setUp()
        self.deployment = self.create()
        self.place = self.deployer.connect(self.deployment)
        self.said.clear()

    def test_keeping_the_data(self) -> None:
        self.place.queue.send([{"t": "event"}, {"t": "event"}])
        plan = self.removal(self.deployment, False)
        self.assertEqual((plan.does, plan.cost), ("remove", "A few cents a month for the files and the table"))
        self.assertEqual([one.split()[0] for one in rows(plan, "keep")], ["S3", "DynamoDB", "CloudFormation"])
        self.assertIn("2 events in the queue will be lost.", plan.warnings)
        self.assertIn("Apps that still send events to this pipeline will get errors.", plan.warnings)
        self.assertIn("The files and the table stay. A new pipeline with this name uses them.", plan.warnings)
        self.deployer.remove(plan, self.deployment, yes(plan), self.said.append)
        self.assertEqual((self.standing(), self.aws.parameters), ([DATA], {}))
        self.assertTrue(self.aws.objects)
        self.assertIn("2 sign-ins erased", self.said)
        self.assertIn("The files and the table this pipeline had before are still in the account. It starts again from them.",
                      self.plan().warnings)
        self.create()
        self.assertEqual(self.standing(), [APP, DATA])

    def test_erasing_everything(self) -> None:
        self.place.files.put("raw/shop/2026-12-24/1.json", b"{}")
        plan = self.removal(self.deployment, True)
        self.assertEqual((rows(plan, "keep"), plan.cost), ([], "Nothing after this"))
        self.assertIn("Every file and the table are erased for good.", plan.warnings)
        self.deployer.remove(plan, self.deployment, yes(plan), self.said.append)
        self.assertEqual((self.standing(), self.aws.objects, self.aws.items, self.aws.parameters), ([], {}, {}, {}))
        self.assertEqual(self.removal(self.deployment, True).warnings, ("Nothing of this pipeline is left in this account.",))

    def test_every_sign_in_of_this_pipeline_goes_and_no_other(self) -> None:
        for name in (*(f"/racky/shop-orders/webhook-{number}" for number in range(12)), "/racky/shop/sheet-acme"):
            owner = name.split("/")[2]
            self.aws.parameters[name] = {"Value": "{}", "Type": "SecureString", "tags": {"racky-pipeline": owner}}
        self.remove(self.deployment, data=False)
        self.assertEqual(sorted(self.aws.parameters), ["/racky/shop/sheet-acme"])

    def test_it_needs_the_yes_to_this_very_plan(self) -> None:
        plan, made = self.removal(self.deployment, False), len(self.cli.changed())
        with self.assertRaises(NotApproved):
            self.deployer.remove(plan, self.deployment, yes(self.removal(self.deployment, True)), self.said.append)
        create = self.plan()
        with self.assertRaisesRegex(NotApproved, "not a plan to remove"):
            self.deployer.remove(create, self.deployment, yes(create), self.said.append)
        self.assertEqual(len(self.cli.changed()), made)

    def test_one_thing_does_not_leave_and_the_second_time_goes_on(self) -> None:
        self.cli.stop_at = {"Queue": "Internal failure"}
        with self.assertRaisesRegex(PlaceError, "AWS stopped at SQS racky-shop-orders-queue: Internal failure. What was not removed yet is "
                                                "still in your account. Remove the pipeline again to go on."):
            self.remove(self.deployment, data=False)
        self.assertEqual(self.standing(), [APP, DATA])
        self.remove(self.deployment, data=False)
        self.assertEqual(self.standing(), [DATA])


class TestRemoveJobs(Case):
    def setUp(self) -> None:
        super().setUp()
        self.change(nodes=shop.LONG)
        self.deployment = self.create()
        self.jobs = self.deployer.connect(self.deployment).jobs

    def test_running_jobs_stop_first(self) -> None:
        self.jobs.start("heavy", {"t": "step"})
        self.remove(self.deployment, data=True)
        self.assertIn("Stopping 1 job", self.said)
        self.assertEqual((self.standing(), {task["lastStatus"] for task in self.aws.tasks.values()}), ([], {"STOPPED"}))

    def test_a_job_that_starts_in_the_middle_does_not_hold_the_rest(self) -> None:
        self.jobs.start("heavy", {"t": "step"})
        task, = self.aws.tasks.values()
        whole, tries = self.cli.cloudformation_delete_stack, []

        def late(options: Any) -> None:
            if not tries:
                task["lastStatus"] = "RUNNING"  # como se o relógio tivesse ligado outra agora
            tries.append(options)
            whole(options)
        with mock.patch.object(self.cli, "cloudformation_delete_stack", late):
            self.remove(self.deployment, data=False)
        self.assertEqual((self.standing(), len(tries), task["lastStatus"]), ([DATA], 2, "STOPPED"))

    def test_the_cluster_is_already_gone(self) -> None:
        self.aws.refuse["ListTasks"] = [Wrong(400, "ClusterNotFoundException", "Cluster not found.")]
        self.remove(self.deployment, data=False)
        self.assertEqual(self.standing(), [DATA])


class TestAccounts(Case):
    def test_each_profile_with_who_is_signed_in(self) -> None:
        self.cli.profiles = {
            "acme": {"region": "sa-east-1"},
            "default": {"account": "210987654321", "arn": "arn:aws:iam::210987654321:root"},
            "old": {"region": "eu-west-1", "problem": "expired"}}
        self.cli.answers["iam list-account-aliases"] = {"AccountAliases": ["acme-lab"]}
        acme, default, old = self.deployer.accounts()
        self.assertEqual(acme, Account("aws", ACCOUNT, "acme", "ana@acme.com", "sa-east-1", "acme"))
        self.assertEqual(default, Account("aws", "210987654321", "acme-lab", "root", "", "default"))
        self.assertEqual((old.problem, old.choice, old.id), ("Sign in again", "old", ""))
        self.cli.answers["iam list-account-aliases"] = "You cannot see that"
        self.assertEqual(self.deployer.accounts()[1].name, "210987654321")
        self.assertEqual(self.cli.changed(), [])

    def test_no_profile_at_all(self) -> None:
        self.cli.profiles = {}
        with self.assertRaises(SignInNeeded) as caught:
            self.deployer.accounts()
        self.assertEqual(caught.exception.command, ["aws", "login"])

    def test_an_old_tool(self) -> None:
        with mock.patch.object(self.cli, "answer", side_effect=signed_out()), self.assertRaisesRegex(PlaceError, "too old"):
            self.deployer.accounts()

    def test_what_the_account_already_has(self) -> None:
        self.cli.answers |= {
            "rds describe-db-instances": {"DBInstances": [
                database("shop-prod", PubliclyAccessible=True, DBName="shop"), database("hidden"), database("mine", Engine="mysql"),
                database("part", DBClusterIdentifier="many"), {"DBInstanceIdentifier": "new", "Engine": "postgres"}]},
            "rds describe-db-clusters": {"DBClusters": [{"DBClusterIdentifier": "many", "Engine": "aurora-postgresql", "Port": 5432,
                                                         "Endpoint": "many.cluster-x.us-east-1.rds.amazonaws.com", "DatabaseName": "app"}]},
            "s3api list-buckets": {"Buckets": [{"Name": "acme-archive"}, {"Name": "racky-shop-orders-0a1b"}]},
            "redshift describe-clusters": {"Clusters": [{
                "ClusterIdentifier": "analytics", "DBName": "dev", "PubliclyAccessible": True,
                "Endpoint": {"Address": "analytics.x.us-east-1.redshift.amazonaws.com", "Port": 5439}}]},
            "redshift-serverless list-workgroups": "You cannot see that",
            "sqs list-queues": {"QueueUrls": [f"https://sqs.us-east-1.amazonaws.com/{ACCOUNT}/orders-events",
                                              f"https://sqs.us-east-1.amazonaws.com/{ACCOUNT}/racky-shop-orders-queue"]}}
        found = self.deployer.found(self.account)
        self.assertEqual([(thing.logo, thing.title, thing.text, thing.connector) for thing in found], [
            ("aws_rds", "shop-prod", "Postgres on RDS", "postgres"),
            ("aws_rds", "hidden", "Postgres on RDS, closed to the internet", "postgres"),
            ("aws_rds", "many", "Aurora Postgres on RDS", "postgres"), ("aws_s3", "acme-archive", "S3 bucket", "s3"),
            ("aws_redshift", "analytics", "Redshift", "redshift"), ("aws_sqs", "orders-events", "SQS queue", "sqs")])
        self.assertEqual(found[0].config, {"host": "shop-prod.x.us-east-1.rds.amazonaws.com", "port": 5432, "database": "shop"})
        self.assertEqual(self.cli.changed(), [])

    def test_an_empty_account_and_one_that_shows_nothing(self) -> None:
        nothing = {"rds describe-db-instances": {"DBInstances": []}, "rds describe-db-clusters": {"DBClusters": []},
                   "s3api list-buckets": {"Buckets": []}, "redshift describe-clusters": {"Clusters": []},
                   "redshift-serverless list-workgroups": {"workgroups": []}, "sqs list-queues": {}}
        self.cli.answers |= nothing
        self.assertEqual(self.deployer.found(self.account), [])
        self.cli.answers |= dict.fromkeys(nothing, "You cannot see that")
        with self.assertRaisesRegex(PlaceError, "You cannot see that"):
            self.deployer.found(self.account)


def database(name: str, **more: Any) -> dict[str, Any]:
    return {"DBInstanceIdentifier": name, "Engine": "postgres", "PubliclyAccessible": False,
            "Endpoint": {"Address": f"{name}.x.us-east-1.rds.amazonaws.com", "Port": 5432}, **more}


class TestTheTool(Case):
    """O caminho inteiro abrindo o programa `aws` que estiver primeiro no PATH."""

    program = True

    def test_from_the_account_to_nothing_left(self) -> None:
        self.assertEqual(self.deployer.accounts(), [self.account])
        self.change(files={"requirements.txt": "pydantic==2.12.0\n"})
        self.cli.wheels = {"pydantic/__init__.py": "x = 1\n"}
        deployment = self.create()
        self.assertEqual(self.deployer.connect(deployment).queue.depth().waiting, 0)
        self.remove(deployment, data=True)
        self.assertEqual(self.standing(), [])
        self.assertEqual({one["command"][0] for one in self.command.ran}, {"aws", "uv"})

    def test_no_tool(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": str(self.folder)}), \
                self.assertRaisesRegex(PlaceError, "aws is not installed on this Mac"):
            self.deployer.accounts()


class TestRunning(Case):
    def test_pause_asks_the_brake_of_the_pipeline(self) -> None:
        deployment = self.create()
        self.aws.seen.clear()
        self.deployer.pause(deployment, True)
        self.deployer.pause(deployment, False)
        path = "POST /2015-03-31/functions/racky-shop-orders-brake/invocations"
        self.assertEqual(self.aws.seen, [(path, {"racky": "pause", "on": True}), (path, {"racky": "pause", "on": False})])

    def test_pause_of_a_pipeline_that_did_not_finish(self) -> None:
        with self.assertRaisesRegex(PlaceError, "did not finish"):
            self.deployer.pause(Deployment("aws", "shop-orders", self.account, REGION, "", 0.0, names={"bucket": "b", "table": "t"}), True)

    def test_what_the_engine_could_not_write_down(self) -> None:
        deployment = self.create()
        at = int(self.aws.now()) * 1000
        self.aws.log_events = {"/racky/shop-orders/work": [line(at - 90_000_000, level="ERROR", message="long ago"), *(
            line(at + second * 1000, **said) for second, said in enumerate((
                {"level": "ERROR", "requestId": "a", "errorType": "Runtime.ImportModuleError", "errorMessage": "No module named 'x'",
                 "stackTrace": []},
                {"type": "platform.runtimeDone", "record": {"requestId": "a", "status": "error", "errorType": "Runtime.ImportModuleError"}},
                {"type": "platform.report", "record": {"requestId": "b", "status": "timeout"}},
                {"type": "platform.runtimeDone", "record": {"requestId": "b", "status": "timeout"}},
                {"type": "platform.runtimeDone", "record": {"requestId": "c", "status": "error", "errorType": "Runtime.OutOfMemory"}},
                {"type": "platform.runtimeDone", "record": {"requestId": "d", "status": "failure", "errorType": "Runtime.ExitError"}},
                {"level": "ERROR", "requestId": "e", "message": "The engine stopped in the middle of a batch", "errorType": "ValueError",
                 "errorMessage": "bad", "stackTrace": ['  File "tidy.py", line 3, in tidy\n']})))]}
        self.aws.log_events["/racky/shop-orders/work"].insert(1, {"timestamp": at, "message": "ERROR printed by a step"})
        found = self.deployer.crashes(deployment, at / 1000 - 60)
        self.assertEqual([(crash["where"], crash["kind"]) for crash in found], [
            ("work", "ValueError"), ("work", "Crash"), ("work", "OutOfMemory"), ("work", "Timeout"), ("work", "Runtime.ImportModuleError")])
        self.assertEqual(found[0]["text"], 'The engine stopped in the middle of a batch: bad\n  File "tidy.py", line 3, in tidy')
        self.assertEqual(found[0]["at"], at / 1000 + 6)
        self.assertIn("ran out of time", found[3]["text"])


def line(at: int, **said: Any) -> dict[str, Any]:
    text = json.dumps({"timestamp": "2026-12-24T03:00:00Z", **said}) + "\n"
    return {"timestamp": at, "message": text, "logStreamName": "x", "eventId": "1"}


if __name__ == "__main__":
    unittest.main()
