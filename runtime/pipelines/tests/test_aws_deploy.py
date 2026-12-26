"""Planejar, criar, atualizar, pausar e apagar na AWS, com a ferramenta `aws` de mentira (`fakes/aws/cli.py`) na frente do PATH."""

from __future__ import annotations

import dataclasses
import io
import itertools
import json
import os
import re
import tempfile
import time
import unittest
import zipfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from racky.engine.opening import closing, opening
from racky.engine.swap import publish
from racky.places import package
from racky.places.aws.api import Access
from racky.places.aws.build import PATIENCE
from racky.places.aws.deploy import AwsDeployer
from racky.places.base import Account, Approval, Command, Deployment, Item, NotApproved, Plan, SignInNeeded, Unfinished
from racky.ports import PlaceError
from tests.fakes.aws import shop
from tests.fakes.aws.cli import CHANGING, FakeCli, Said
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
        self.saved: list[Deployment] = []
        self.pipeline = shop.folder(self.folder / "shop")
        engine = self.folder / "engine/http.py"  # um motor de um arquivo: aqui só importa que ele vai junto
        engine.parent.mkdir()
        engine.write_text("x = 1\n")
        self.enterContext(mock.patch.object(package, "ENGINE", engine.parent))

    def change(self, **changes: Any) -> None:
        self.pipeline = shop.folder(self.folder / "shop", **changes)

    @property
    def connections(self) -> dict[str, Any]:
        return shop.connections(self.pipeline)

    def plan(self, current: Deployment | None = None) -> Plan:
        return self.deployer.plan(self.pipeline, self.account, current)

    def create(self, plan: Plan | None = None, current: Deployment | None = None) -> Deployment:
        plan = plan or self.plan(current)
        return self.deployer.create(self.pipeline, plan, yes(plan), self.connections, self.said.append, self.saved.append)

    def removal(self, deployment: Deployment, data: bool) -> Plan:
        return self.deployer.removal("shop-orders", deployment, data)

    def remove(self, deployment: Deployment, data: bool) -> list[Item]:
        plan = self.removal(deployment, data)
        return self.deployer.remove(plan, deployment, yes(plan), self.said.append, self.saved.append)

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
            "S3": 1, "DynamoDB": 1, "SQS": 2, "Lambda": 3, "Public address": 1, "IAM role": 4, "EventBridge": 1, "CloudWatch": 2, "Parameter Store": 3,
            "Code": 1, "CloudFormation": 2})
        details = {item.name: item.detail for item in plan.items}
        self.assertEqual(details["/racky/shop-orders/sheet-acme"], "Your Sheet sign-in, goes only to sheets.example.com")
        self.assertIn(("Lambda", "racky-shop-orders-work"), found)
        self.assertIn(("Parameter Store", "/racky/shop-orders/webhook-shop"), found)
        self.assertEqual([(item.service, item.detail) for item in plan.items if item.public],
                         [("Public address", "Open to the internet, for the events of Shop")])
        self.assertEqual([item.service for item in plan.items if item.keeps], ["S3", "DynamoDB"])
        self.assertRegex(plan.cost, r"^(Under )?US\$ \d+( to \d+)? a month$")
        code = package.digest(self.deployer.content(self.pipeline))
        self.assertEqual((plan.place, plan.does, plan.region, plan.code, plan.version), ("aws", "create", REGION, code, code[:12]))
        self.assertEqual(sorted(plan.files), [f"{APP}.json", f"{DATA}.json"])
        self.assertEqual(self.cli.changed(), [])
        self.assertEqual({name for name, _ in self.aws.seen} - {"GetItem"}, set())
        for item in plan.items:
            self.assertNotRegex(item.detail, r"[–—]|^$")

    def test_a_sign_in_says_every_address_it_goes_to(self) -> None:
        """O nome da loja está na conexão, e a conexão não chega no plano."""
        host = {"name": "host", "title": "Host", "needed": True, "on": "connection"}
        sheet = {**shop.SHEET, "hosts": ["{host}", "files.example.com"], "settings": [*shop.SHEET["settings"], host]}
        store = {**shop.SHOP, "hosts": ["{shop}.example.com"], "settings": [*shop.SHOP["settings"], {**host, "name": "shop"}]}
        self.change(files={"connectors/sheet/connector.json": json.dumps(sheet), "connectors/shop/connector.json": json.dumps(store)},
                    nodes={"shop": {"connection": "acme"}, "sheet": {"connection": "acme"}})
        row = next(item for item in self.plan().items if item.name == "/racky/shop-orders/acme")
        self.assertEqual(row.detail, "Your Shop and Sheet sign-in, goes only to files.example.com, the address you typed when you signed in "
                                     "and your example.com address")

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
                        "config": {"path": "orders/{date}.csv"}},
            "exports": {**there, "kind": "source", "title": "Exports", "start": {"every": "1h"}}})
        self.assertNotIn("your bucket", " ".join(self.plan().warnings))  # com a conexão, quem entra é a chave da pessoa
        nodes = tuple(dataclasses.replace(node, connection=None, config={**node.config, "bucket": f"acme-{node.id}"})  # sem ela, o nó diz qual
                      if node.connector == "s3" else node for node in self.pipeline.nodes)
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

    def test_another_account_signed_in_since_the_plan_stops_everything(self) -> None:
        plan = self.plan()
        self.cli.profiles["acme"]["account"] = "999999999999"
        with self.assertRaisesRegex(NotApproved, "now in the account 999999999999"):
            self.create(plan)
        self.cli.profiles["acme"]["account"] = ACCOUNT
        made = self.create(plan)
        removal, ran = self.removal(made, True), len(self.cli.changed())
        self.cli.profiles["acme"]["account"] = "999999999999"
        with self.assertRaisesRegex(NotApproved, "now in the account 999999999999"):
            self.deployer.remove(removal, made, yes(removal), self.said.append, self.saved.append)
        self.assertEqual(len(self.cli.changed()), ran)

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
        plan = self.plan()
        deployment = self.create(plan)
        self.assertEqual(self.standing(), [APP, DATA])
        self.assertEqual(self.cli.changed(), ["cloudformation create-change-set"] * 2 + ["cloudformation execute-change-set"] * 2)
        labels = [{"Key": "racky-managed", "Value": "true"}, {"Key": "racky-pipeline", "Value": "shop-orders"}]
        self.assertTrue(all(stack["tags"] == labels for stack in self.cli.standing()))
        self.assertEqual(sorted(self.aws.parameters), ["/racky/shop-orders/sheet-acme", "/racky/shop-orders/shop-acme"])
        self.assertEqual(sorted(self.aws.objects), [f"code/{deployment.version}.zip", f"racky/{deployment.version}.zip", "racky/deployment.json"])
        self.assertEqual(deployment.address, f"{self.aws.url}/door")
        self.assertLessEqual({"bucket", "table", "queue", "dead", "work", "receive"}, set(deployment.names))
        self.assertEqual((deployment.state, deployment.version, deployment.code), ("ready", plan.version, plan.code))
        code = self.place(deployment).state.get("meta", "code")
        self.assertEqual({**code.data, "at": 0}, {"version": plan.version, "sha256": plan.code, "commit": "", "at": 0, "by": "app", "why": "published"})
        self.assertIn("Lambda racky-shop-orders-work is ready", self.said)
        self.assertIn("Sign-in shop-acme saved", self.said)
        self.assertEqual(self.sent(), opening(self.pipeline, deployment.address, plan.version))

        again = self.plan(deployment)
        kept = [item.name for item in again.items if item.change == "keep"]
        self.assertEqual([item.name for item in again.items if item.name not in kept], ["/racky/shop-orders/webhook-shop"])  # do motor
        before, written = len(self.cli.changed()), self.writes()
        self.assertEqual(dataclasses.replace(self.create(again), at=0), dataclasses.replace(deployment, at=0))
        self.assertEqual((self.cli.changed()[before:], self.writes()), ([], written))

    def test_the_record_says_everything_that_is_in_the_account_and_is_never_late(self) -> None:
        deployment = self.create()
        made = {(one["kind"], one["name"]) for one in deployment.things if one["state"] == "made"}
        listed = {(item.service, item.name) for item in self.plan().items if item.service != "Code"}
        self.assertEqual((made, len(deployment.things)), (listed, len(listed)))
        self.assertEqual(({one.state for one in self.saved[:-1]}, self.saved[-1]), ({"creating"}, deployment))
        states = [{one["name"]: one["state"] for one in saved.things if one["kind"] == "Lambda"}.get("racky-shop-orders-work") for saved in self.saved]
        self.assertEqual(list(dict.fromkeys(states)), [None, "making", "made"])

    def place(self, deployment: Deployment) -> Any:
        return self.deployer.connect(deployment)

    def sent(self) -> list[dict[str, Any]]:
        return [json.loads(message["body"]) for message in self.aws.queues["racky-shop-orders-queue"]]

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
                self.deployer.create(self.pipeline, plan, approval, self.connections, self.said.append, self.saved.append)
        self.change(files={"steps/tidy.py": "def tidy(row):\n    return None\n"})
        with self.assertRaisesRegex(NotApproved, "The code changed after this plan"):
            self.create(plan)
        self.assertEqual((self.cli.changed(), self.aws.objects, self.aws.parameters), ([], {}, {}))
        self.create()
        with self.assertRaises(NotApproved):  # um sim vale para uma vez, e não abre a ferramenta para o resto
            self.deployer._session.cli(self.account, REGION).ask("cloudformation", "delete-stack", "--stack-name", APP, changes=True)

    def with_its_door(self) -> Deployment:
        """Criado, e com a chave do endereço que o motor grava logo depois."""
        deployment = self.create()
        tags = {"racky-managed": "true", "racky-pipeline": "shop-orders"}
        self.aws.parameters["/racky/shop-orders/webhook-shop"] = {"Value": '{"key": "k"}', "Type": "SecureString", "tags": tags}
        return deployment

    def test_when_only_the_code_changed_no_resource_is_in_the_plan(self) -> None:
        first = self.with_its_door()
        self.change(files={"steps/tidy.py": "def tidy(row):\n    return {**row}\n"})
        plan = self.plan(first)
        self.assertEqual((plan.does, rows(plan, "update"), len(plan.items), dict(plan.files)), ("code", [f"Code {plan.version}"], 1, {}))
        before = len(self.cli.changed())
        second = self.create(plan)
        self.assertEqual(self.cli.changed()[before:], [])
        self.assertEqual((second.version, second.code, second.names, second.things), (plan.version, plan.code, first.names, first.things))
        self.assertEqual(self.place(second).state.get("meta", "code").data["version"], plan.version)
        self.assertIn({"t": "poll", "source": "shop", "slot": f"first-{plan.version}", "code": plan.version}, self.sent())
        self.assertEqual({item.change for item in self.plan(second).items}, {"keep"})

    def test_a_new_engine_changes_the_functions(self) -> None:
        first = self.with_its_door()
        (self.folder / "engine/http.py").write_text("x = 2\n")
        plan = self.plan(first)
        self.assertEqual(plan.does, "create")
        self.assertIn("Lambda racky-shop-orders-work", rows(plan, "update"))
        self.assertIn("SQS racky-shop-orders-queue", rows(plan, "keep"))
        self.create(plan)
        self.change(files={"steps/tidy.py": "def tidy(row):\n    return {**row}\n"}, limits={"events_per_day": 7000})
        third = self.create()
        kept = sorted(key for key in self.aws.objects if key.startswith("racky/") and key.endswith(".zip"))
        self.assertEqual(kept, sorted(f"racky/{version}.zip" for version in (plan.version, third.version)))  # a de agora e a anterior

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
        plan = self.plan(deployment)
        content = self.deployer.content(self.pipeline) | {"pipeline/steps/tidy.py": b"def tidy(row):\n    return None\n"}
        publish(self.place(deployment), content, by="app", why="fix", now=self.aws.now())
        with self.assertRaisesRegex(NotApproved, "The account changed. Review it again."):  # o sim não era para desfazer este conserto
            self.create(plan)
        plan = self.plan(deployment)
        self.assertIn(f"Code {plan.version}", rows(plan, "update"))
        self.create(plan)
        self.assertEqual(self.place(deployment).state.get("meta", "code").data["version"], plan.version)

    def test_a_newer_token_in_the_cloud_is_not_replaced_by_the_old_one_of_the_mac(self) -> None:
        secrets = self.deployer.connect(self.create()).secrets
        mine = self.connections["sheet-acme"]
        secrets.put("sheet-acme", {**mine, "access_token": "renewed there", "renewed_at": 1_700_000_500})
        self.create()
        self.assertEqual(secrets.get("sheet-acme")["access_token"], "renewed there")
        later = {**self.connections, "sheet-acme": {**mine, "access_token": "signed in again", "signed_in_at": 1_700_009_000}}
        plan = self.plan()
        self.deployer.create(self.pipeline, plan, yes(plan), later, self.said.append, self.saved.append)
        self.assertEqual(secrets.get("sheet-acme")["access_token"], "signed in again")
        secrets.put("sheet-acme", {**mine, "access_token": "renewed there", "signed_in_at": 1_700_010_000})
        more = {**self.connections, "sheet-acme": {**mine, "for": [*mine["for"], {"pipeline": "shop-orders", "app": "other", "hosts": ["x.example.com"]}]}}
        self.deployer.create(self.pipeline, plan, yes(plan), more, self.said.append, self.saved.append)
        kept = secrets.get("sheet-acme")
        self.assertEqual((kept["access_token"], kept["for"]), ("renewed there", more["sheet-acme"]["for"]))  # o token de lá, o uso aprovado aqui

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

    def test_requests_that_answer_nothing_are_repeated(self) -> None:
        self.aws.lost.update({"PutParameter": 1, "PutItem": 1, "GetItem": 1})
        self.create()
        self.assertEqual(self.standing(), [APP, DATA])


class TestPackages(Case):
    def setUp(self) -> None:
        super().setUp()
        self.change(files={"requirements.txt": "pydantic==2.12.0\n"})

    def test_the_packages_go_ready_in_the_code_and_a_new_code_takes_them_too(self) -> None:
        self.cli.wheels = {"pydantic/__init__.py": "x = 1\n", "pydantic/__pycache__/a.pyc": "x", ".lock": "", "bin/run": "#!/this/mac/python"}
        deployment = self.create()
        for key in (f"code/{deployment.version}.zip", f"racky/{deployment.version}.zip"):
            self.assertEqual({name for name in self.names(key) if name.startswith("pipeline/packages/")},
                             {"pipeline/packages/pydantic/__init__.py", "pipeline/packages/aws.txt"})
        uv = next(command for command in self.cli.ran if command[0] == "uv")
        self.assertEqual(uv[1:10], ["pip", "install", "--quiet", "--only-binary", ":all:", "--python-platform", "aarch64-manylinux_2_34",
                                    "--python-version", "3.12"])
        code = next(item for item in self.plan().items if item.service == "Code")
        self.assertIn("with the packages of requirements.txt", code.detail)

    def test_the_copy_of_the_plan_brings_the_packages_and_those_of_a_mac_do_not_count(self) -> None:
        self.cli.wheels = {"pydantic/__init__.py": "x = 1\n"}
        plan = self.plan()
        content = self.deployer.content(self.pipeline)
        self.cli.wheels = {"pydantic/__init__.py": "x = 2\n"}  # saiu uma versão nova entre o plano e o sim
        with self.assertRaisesRegex(NotApproved, "The code changed after this plan"):
            self.create(plan)
        self.change(files={"requirements.txt": "pydantic==2.12.0\n", "packages/other.so": "mac"})
        self.assertNotIn("pipeline/packages/other.so", self.deployer.content(self.pipeline))
        (self.folder / "shop/packages/other.so").unlink()
        self.change(files={name.removeprefix("pipeline/"): text.decode() for name, text in content.items() if name.startswith("pipeline/")})
        self.assertEqual(self.create(plan).code, plan.code)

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
        with mock.patch("racky.places.aws.packages._BIG", 3), self.assertRaisesRegex(PlaceError, "MB, and AWS takes 3. Use fewer packages"):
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
        self.assertIn("In your account now: CloudFormation racky-shop-orders-data, S3 racky-shop-orders-", str(error))
        self.assertIn("DynamoDB racky-shop-orders-state, 2 sign-ins. Plan again to go on from here, or remove the pipeline.", str(error))
        self.assertEqual((self.standing(), error.deployment.version, error.deployment.state), ([DATA], "", "creating"))
        self.assertEqual(self.saved[-1], error.deployment)
        self.assertEqual({one["kind"] for one in error.deployment.things}, {"CloudFormation", "S3", "DynamoDB", "Parameter Store"})
        with self.assertRaisesRegex(PlaceError, "did not finish"):
            self.deployer.connect(error.deployment)
        plan = self.plan(error.deployment)
        self.assertIn("DynamoDB racky-shop-orders-state", rows(plan, "keep"))
        self.assertIn("Lambda racky-shop-orders-work", rows(plan, "create"))
        self.assertEqual(self.create(plan).version, plan.version)
        self.assertEqual(self.standing(), [APP, DATA])

    def test_creating_stops_and_is_removed(self) -> None:
        deployment = self.halfway(at="Work").deployment
        self.assertEqual(self.remove(deployment, data=True), [])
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
        self.change(files={"steps/tidy.py": "def tidy(row):\n    return {**row}\n"}, nodes={"tidy": {"timeout": 300}})
        error = self.halfway(at="Work")
        self.assertIn("The pipeline runs as it did before. Plan again to try once more.", str(error))
        self.assertEqual((error.deployment.state, error.deployment.version, error.deployment.names), ("ready", first.version, first.names))
        self.assertEqual(self.deployer.connect(first).state.get("meta", "code").data["version"], first.version)
        self.assertEqual(self.create().version, self.plan().version)

    def surprised(self, words: str) -> None:
        """A AWS faria mais do que a pessoa leu: nada muda, e nada do que foi pedido fica na conta."""
        plan, before, objects = self.plan(), len(self.cli.changed()), dict(self.aws.objects)
        with self.assertRaisesRegex(NotApproved, f"^The account changed. Review it again. {words}"):
            self.create(plan)
        self.assertNotIn("cloudformation execute-change-set", self.cli.changed()[before:])
        self.assertEqual((self.cli.changes, self.aws.objects, self.saved[-1].state), ({}, objects, "ready"))

    def test_what_aws_would_do_beyond_the_list_stops_it(self) -> None:
        self.create()
        self.change(limits={"events_per_day": 5000})
        self.cli.extra = [KEEPS_REPLACED]
        self.surprised("AWS would also change racky-shop-orders-0a1b, which is not on the list you approved.")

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
        with mock.patch.object(self.cli, "differences", replacing):
            self.surprised("AWS would replace racky-files, and what is in it would be lost.")

    def test_the_account_changed_between_the_plan_and_the_yes(self) -> None:
        self.create()
        self.change(limits={"events_per_day": 5000})
        plan = self.plan()
        stack = next(stack for stack in self.cli.standing() if stack["name"] == APP)
        body = json.loads(stack["body"])
        body["Resources"]["Queue"]["Properties"]["MessageRetentionPeriod"] = 60  # alguém mexeu na fila
        stack["body"], ran = json.dumps(body), len(self.cli.changed())
        with self.assertRaisesRegex(NotApproved, "^The account changed. Review it again.$"):
            self.create(plan)
        self.assertEqual(len(self.cli.changed()), ran)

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


class Killed(BaseException):
    """O app fechou. Nenhum `except` do Racky segura isto."""


class TestKilled(unittest.TestCase):
    """O app pode fechar em qualquer ponto: o que está na conta está sempre no último registro, e dali dá para continuar ou apagar."""

    def moments(self, begin: Callable[[Case], Callable[[], Any]], then: Callable[[Case], None]) -> None:
        """Repete o trabalho fechando o app no primeiro ponto, no segundo... até ele chegar ao fim. Um ponto é gravar o registro, e antes e
        depois de cada pedido que muda a conta."""
        for stop in itertools.count():
            case = Case()
            case.setUp()
            try:
                work, steps = begin(case), itertools.count()

                def step() -> None:
                    if next(steps) == stop:
                        raise Killed

                def around(real: Callable[..., Any], changes: Callable[..., bool]) -> Callable[..., Any]:
                    def asked(*given: Any, **options: Any) -> Any:
                        if not changes(*given, **options):
                            return real(*given, **options)
                        step()
                        said = real(*given, **options)
                        step()
                        return said
                    return asked
                commands = around(case.cli.instead, lambda words, **_: words[0] == "aws" and bool(CHANGING.match(words[2])))
                calls = around(Access.send, lambda _, service, method, url, headers=(), **__: method in ("PUT", "POST") and (
                    service == "s3" or bool(re.search(r"\.(Put|Delete|Send|Update)", dict(headers).get("x-amz-target", "")))))
                save = case.saved.append
                case.saved = mock.Mock(append=lambda one: (save(one), step()))
                with mock.patch("racky.places.base.subprocess.run", commands), mock.patch.object(Access, "send", calls):
                    try:
                        work()
                        self.assertGreater(stop, 20)
                        return
                    except Killed:
                        case.saved = save.__self__
                with self.subTest(stop=stop):
                    self.assertEqual(self.unknown(case), set())
                    then(case)
            finally:
                case.doCleanups()

    def unknown(self, case: Case) -> set[tuple[str, str]]:
        """O que está na conta e não está no registro."""
        known = {(one["kind"], one["name"]) for one in case.saved[-1].things} if case.saved else set()
        there = {("CloudFormation", stack["name"]) for stack in case.cli.stacks.values() if stack["status"] != "DELETE_COMPLETE"}
        there |= {(row["service"], row["name"]) for stack in case.cli.standing() for row in json.loads(stack["body"])["Metadata"]["Racky"]}
        return (there | {("Parameter Store", name) for name in case.aws.parameters}) - known

    def creating(self, case: Case) -> Callable[[], Any]:
        case.first = case.plan()
        return lambda: case.create(case.first)

    def test_creating_goes_on_with_the_same_yes(self) -> None:
        def go_on(case: Case) -> None:
            made = case.create(case.first)
            self.assertEqual((made.state, case.standing(), made.version), ("ready", [APP, DATA], case.first.version))
            sent = [json.loads(message["body"]) for message in case.aws.queues["racky-shop-orders-queue"]]
            self.assertIn(opening(case.pipeline, made.address, made.version)[0], sent)
            self.assertEqual(json.loads(case.aws.objects["racky/deployment.json"][0])["state"], "ready")
        self.moments(self.creating, go_on)

    def test_creating_and_then_removing_leaves_nothing(self) -> None:
        def give_up(case: Case) -> None:
            if case.saved:
                self.assertEqual(case.remove(case.saved[-1], data=True), [])
            self.assertEqual(({stack["status"] for stack in case.cli.stacks.values()} - {"DELETE_COMPLETE"}, case.aws.objects, case.aws.parameters),
                             (set(), {}, {}))
        self.moments(self.creating, give_up)

    def test_changing_goes_on_with_the_same_yes(self) -> None:
        def begin(case: Case) -> Callable[[], Any]:
            case.create()
            case.change(files={"steps/tidy.py": "def tidy(row):\n    return {**row}\n"}, nodes={"tidy": {"timeout": 300}})
            return self.creating(case)

        def go_on(case: Case) -> None:
            made = case.create(case.first)
            self.assertEqual((made.state, case.standing(), made.version), ("ready", [APP, DATA], case.first.version))
            self.assertEqual({item.change for item in case.plan(made).items if "webhook" not in item.name}, {"keep"})
        self.moments(begin, go_on)

    def test_removing_goes_on(self) -> None:
        def begin(case: Case) -> Callable[[], Any]:
            made = case.create()
            return lambda: case.remove(made, data=True)

        def go_on(case: Case) -> None:
            self.assertEqual(case.saved[-1].state, "removing")
            self.assertEqual(case.remove(case.saved[-1], data=True), [])
            self.assertEqual((case.standing(), case.aws.objects, case.aws.parameters, case.saved[-1].things), ([], {}, {}, ()))
        self.moments(begin, go_on)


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
        self.assertIn("4 events in the queue will be lost.", plan.warnings)  # estes dois, e as primeiras ordens da criação
        self.assertIn("The public address closes for good. Apps that still send events to it will get errors.", plan.warnings)
        self.assertIn("The address of Shop stays in the app that sends it, where you put it. Take it out there too.", plan.warnings)
        self.assertIn("The files and the table stay. A new pipeline with this name uses them.", plan.warnings)
        left = self.deployer.remove(plan, self.deployment, yes(plan), self.said.append, self.saved.append)
        self.assertEqual((self.standing(), self.aws.parameters), ([DATA], {}))
        self.assertEqual([(item.change, item.service) for item in left], [("keep", "S3"), ("keep", "DynamoDB"), ("keep", "CloudFormation")])
        self.assertNotIn("racky/deployment.json", self.aws.objects)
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
        self.assertEqual(self.deployer.remove(plan, self.deployment, yes(plan), self.said.append, self.saved.append), [])
        self.assertEqual((self.standing(), self.aws.objects, self.aws.items, self.aws.parameters), ([], {}, {}, {}))
        self.assertEqual((self.saved[-1].things, self.saved[-1].state), ((), "removing"))
        self.assertEqual(self.removal(self.deployment, True).warnings, ("Nothing of this pipeline is left in this account.",))

    def hold(self, name: str, value: str = "{}", owner: str = "shop-orders") -> None:
        """Uma credencial que está na conta, com o rótulo de um pipeline."""
        tags = {"racky-managed": "true", "racky-pipeline": owner}
        self.aws.parameters[f"/racky/{name}"] = {"Value": value, "Type": "SecureString", "tags": tags}

    def test_what_is_not_in_the_record_is_shown_as_found_and_only_what_was_shown_goes(self) -> None:
        for number in range(12):
            self.hold(f"shop-orders/webhook-{number}")
        self.hold("shop-orders/sheet-acme.0a1b2c3d.1")
        self.hold("shop/sheet-acme", owner="shop")
        plan = self.removal(self.deployment, False)
        self.assertEqual({item.name.rpartition("/")[2] for item in plan.items if item.detail == "Found, made by Racky"},
                         {f"webhook-{number}" for number in range(12)})
        self.hold("shop-orders/webhook-late")  # nasceu depois que a pessoa leu a lista
        left = self.deployer.remove(plan, self.deployment, yes(plan), self.said.append, self.saved.append)
        self.assertEqual(sorted(self.aws.parameters), ["/racky/shop-orders/webhook-late", "/racky/shop/sheet-acme"])
        self.assertIn(("/racky/shop-orders/webhook-late", "delete", "Found, made by Racky"), [(item.name, item.change, item.detail) for item in left])

    def test_the_addresses_leave_the_apps_first(self) -> None:
        self.api_door()
        ordered = self.watch_orders(lambda: self.hold("shop-orders/webhook-shop", '{"key": "k", "address": "https://x"}'))
        self.assertEqual(self.remove(self.deployment, data=True), [])
        self.assertEqual(ordered, closing(self.pipeline, self.deployment.version))
        self.assertIn("Taking the address out of Shop", self.said)

    def test_an_address_that_did_not_leave_the_app_is_said_with_the_link(self) -> None:
        self.api_door()
        ordered, started = self.watch_orders(lambda: None), self.aws.ahead
        left = self.remove(self.deployment, data=True)
        self.assertEqual((self.standing(), len(ordered)), ([], 1))
        self.assertGreaterEqual(self.aws.ahead - started, 60)
        self.assertEqual(left, [Item("shopify", "Shop", "Address of Shop",
                                     "It still sends events here. Take the address out there: https://dev.shopify.com/.", "delete")])

    def api_door(self) -> None:
        """A loja deixa o Racky pôr o endereço sozinho, e o motor já o pôs."""
        shop_app = {**shop.SHOP, "auth": {**shop.SHOP["auth"], "provider": "shopify"}, "receives": {**shop.SHOP["receives"], "register": "api"}}
        self.change(files={"connectors/shop/connector.json": json.dumps(shop_app)})
        self.deployment = self.create()
        self.hold("shop-orders/webhook-shop", '{"key": "k", "address": "https://x", "registered": {"id": 7}}')
        self.assertNotIn("where you put it", " ".join(self.removal(self.deployment, True).warnings))

    def watch_orders(self, act: Callable[[], None]) -> list[dict[str, Any]]:
        """O que chega na fila com `hook` e `on: false`; `act` é o que o motor faz com isso."""
        found, whole = [], self.aws.sqs_SendMessageBatch

        def sending(fields: dict[str, Any]) -> Any:
            for entry in fields["Entries"]:
                body = json.loads(entry["MessageBody"])
                if body["t"] == "hook" and not body["on"]:
                    self.assertEqual(self.standing(), [APP, DATA])
                    found.append(body)
                    act()
            return whole(fields)
        self.aws.sqs_SendMessageBatch = sending
        return found

    def test_it_needs_the_yes_to_this_very_plan(self) -> None:
        plan, made = self.removal(self.deployment, False), len(self.cli.changed())
        with self.assertRaises(NotApproved):
            self.deployer.remove(plan, self.deployment, yes(self.removal(self.deployment, True)), self.said.append, self.saved.append)
        create = self.plan()
        with self.assertRaisesRegex(NotApproved, "not a plan to remove"):
            self.deployer.remove(create, self.deployment, yes(create), self.said.append, self.saved.append)
        self.assertEqual(len(self.cli.changed()), made)

    def test_one_thing_does_not_leave_and_the_second_time_goes_on(self) -> None:
        self.cli.stop_at = {"Queue": "Internal failure"}
        why = "AWS stopped at SQS racky-shop-orders-queue: Internal failure."
        left = self.remove(self.deployment, data=False)
        self.assertEqual([(item.service, item.name) for item in left if (item.change, item.detail) == ("delete", why)], [
            ("SQS", "racky-shop-orders-queue"), ("CloudFormation", APP)])  # e nada do que saiu
        self.assertEqual(self.aws.parameters, {})
        self.assertEqual([item.service for item in left if item.change == "keep"], ["S3", "DynamoDB", "CloudFormation"])
        self.assertIn(why, self.said)
        self.assertEqual({(one["kind"], one["name"]) for one in self.saved[-1].things}, {(item.service, item.name) for item in left})
        self.assertEqual([item.change for item in self.remove(self.saved[-1], data=False)], ["keep"] * 3)
        self.assertEqual(self.standing(), [DATA])

    def test_the_stack_changed_after_the_person_read_the_list(self) -> None:
        plan = self.removal(self.deployment, False)
        stack = next(stack for stack in self.cli.standing() if stack["name"] == APP)
        body = json.loads(stack["body"])
        body["Metadata"]["Racky"].append({**body["Metadata"]["Racky"][0], "name": "racky-shop-orders-new"})
        stack["body"], ran = json.dumps(body), len(self.cli.changed())
        with self.assertRaisesRegex(NotApproved, "The account changed. Review it again."):
            self.deployer.remove(plan, self.deployment, yes(plan), self.said.append, self.saved.append)
        self.assertEqual(len(self.cli.changed()), ran)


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
        self.assertEqual(self.deployer.connect(deployment).queue.depth().waiting, 2)
        self.assertEqual(self.remove(deployment, data=True), [])
        self.assertEqual(self.standing(), [])
        self.assertEqual({one["command"][0] for one in self.command.ran}, {"aws", "uv"})

    def test_no_tool(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": str(self.folder)}), \
                self.assertRaisesRegex(PlaceError, "^The AWS tool is not installed on this Mac. Install it in Connections.$"):
            self.deployer.accounts()


class TestRunning(Case):
    def test_pause_is_a_note_for_the_engine_and_touches_no_resource(self) -> None:
        deployment = self.create()
        state, ran = self.deployer.connect(deployment).state, len(self.cli.changed())
        self.deployer.pause(deployment, True)
        self.assertEqual(state.get("meta", "paused").data["why"], "person")
        self.deployer.pause(deployment, False)
        self.assertIsNone(state.get("meta", "paused"))
        self.assertEqual((len(self.cli.changed()), [name for name, _ in self.aws.seen if name.startswith("PUT /")]), (ran, []))

    def test_another_mac_finds_what_is_already_there(self) -> None:
        self.assertEqual(self.deployer.running(self.account), [])
        made, there = self.create(), dataclasses.replace(self.account, choice="work", person="bob@acme.com")
        self.cli.profiles["work"] = {"region": "sa-east-1"}
        found, = self.deployer.running(there)
        self.assertEqual(dataclasses.replace(found, account=self.account), made)
        self.assertEqual(found.account, there)
        ran = len(self.cli.changed())
        self.assertEqual(self.deployer.connect(found).state.get("meta", "code").data["version"], made.version)
        self.assertNotIn("Found, made by Racky", [item.detail for item in self.deployer.removal("shop-orders", found, True).items])
        del self.aws.objects["racky/deployment.json"]  # parou antes do fim, ou só os dados ficaram
        found, = self.deployer.running(there)
        self.assertEqual((found.pipeline, found.state, found.names["work"], len(found.things)),
                         ("shop-orders", "creating", "racky-shop-orders-work", len(made.things) - 1))
        next(stack for stack in self.cli.standing() if stack["name"] == APP)["tags"] = []
        self.assertEqual(len(self.deployer.running(there)), 1)
        self.assertEqual(len(self.cli.changed()), ran)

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
