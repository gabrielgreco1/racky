"""O conserto com o Mac fechado na AWS: o que passa a existir com um teto por dia, o que cada papel alcança, e o pedido do começo ao fim.

A tabela "Três papéis" da spec 08 é conferida no molde gerado, com as permissões avaliadas como a AWS avalia.
"""

from __future__ import annotations

import json
import time
import types
import unittest
from collections import Counter
from unittest import mock

from racky.http import Client
from racky.places import repair
from racky.places.aws import entry, ports, retention, template
from racky.places.aws.api import Access
from racky.places.aws.session import Cli
from racky.places.aws.sign import Keys, Login
from racky.places.base import Approval, Command, CommandFailed, Item, NotApproved, Unfinished
from racky.ports import PlaceError, Unavailable
from tests.fakes.aws import shop
from tests.fakes.aws.server import ACCOUNT, ID, REGION, SECRET, TOKEN, FakeAws, Wrong
from tests.fakes.aws.stacks import Rights
from tests.fakes.repair import PUBLISH, each_in_its_folders, for_the_person, standing_in
from tests.test_aws_deploy import APP, DATA, Case, rows
from tests.test_aws_engine import Running
from tests.test_aws_entry import OnAws
from tests.test_aws_template import OnFolder

ON = {"limits": {"repair_usd_per_day": 2}}
JOB = {"repair": "r1", "round": 1, "usd": 1.5}
ASK = r"POST /model/global.anthropic.claude-opus-5-6/invoke"
FOLDERS = ("repair/in/r1.zip", "repair/tried/r1/1.zip", "repair/verdict/r1/1.json", "repair/done/r1.json", "raw/1", "runs/1", "code/1.zip",
           "racky/1.zip", "racky/deployment.json", "queue/1.json")


class Off(OnFolder):
    def test_without_a_limit_or_with_zero_nothing_of_it_exists(self):
        plain = [stack(self.here()).body() for stack in (template.data, template.app)]
        self.assertEqual([stack(self.here(limits={"repair_usd_per_day": 0})).body() for stack in (template.data, template.app)], plain)
        for word in ("think", "judge", "bedrock", "repair/", "EC2::"):
            self.assertNotIn(word, "".join(plain).replace("Think", "think").replace("Judge", "judge"))

    def test_with_a_limit_the_rest_stays_as_it_was(self):
        """Só muda o que tem de saber do conserto: a função que o começa, o papel dela e o prazo dos arquivos."""
        for nodes in ({}, shop.LONG):
            off, on = ({**template.data(here).resources, **template.app(here).resources}
                       for here in (self.here(nodes=nodes), self.here(nodes=nodes, **ON)))
            self.assertEqual({id for id in off if off[id] != on[id]}, {"Files", "Work", "WorkRole", *(["JobRole"] if nodes else [])})
            self.assertEqual({id for id in on if id not in off}, {
                "Think", "ThinkOnce", "ThinkRole", "ThinkLogs", "Judge", "JudgeOnce", "JudgeRole", "JudgeLogs", "JudgeNetwork",
                "JudgeRoutes", "JudgeGroup", "JudgeDoor", "JudgeSubnetA", "JudgeSubnetARoutes", "JudgeSubnetB", "JudgeSubnetBRoutes"})


class On(OnFolder):
    def setUp(self):
        super().setUp()
        self.at = self.here(nodes=shop.LONG, **ON)
        self.made = self.stacks(self.at)
        self.files = f"arn:aws:s3:::{self.at.bucket}"

    def may(self, role, action, resource, **context):
        return Rights(self.made, role).allows(action, resource, {name.replace("_", ":"): value for name, value in context.items()})

    def reach(self, role, action, context=None):
        return {key for key in FOLDERS if Rights(self.made, role).allows(action, f"{self.files}/{key}", context or {})}

    def test_the_folders_of_each_role(self):
        self.assertEqual(self.reach("ThinkRole", "s3:GetObject"),
                         {"repair/in/r1.zip", "repair/tried/r1/1.zip", "repair/verdict/r1/1.json", "code/1.zip"})
        self.assertEqual(self.reach("JudgeRole", "s3:GetObject"), {"repair/in/r1.zip", "repair/tried/r1/1.zip"})
        new = {"s3:if-none-match": "*"}
        self.assertEqual(self.reach("ThinkRole", "s3:PutObject", new), {"repair/tried/r1/1.zip", "repair/done/r1.json", "code/1.zip"})
        self.assertEqual(self.reach("JudgeRole", "s3:PutObject", new), {"repair/verdict/r1/1.json"})
        for role in ("ThinkRole", "JudgeRole"):  # sem dizer "só se não estiver lá", ou para apagar, nada
            self.assertEqual((self.reach(role, "s3:PutObject"), self.reach(role, "s3:DeleteObject")), (set(), set()))

    def test_whoever_runs_the_code_of_the_pipeline_only_asks(self):
        """A função que trabalha e o contêiner de um passo longo têm o mesmo motor."""
        for role in ("WorkRole", "JobRole"):
            self.assertEqual(self.reach(role, "s3:GetObject"), set(FOLDERS))
            for action in ("s3:PutObject", "s3:DeleteObject"):
                self.assertEqual(self.reach(role, action), {"repair/in/r1.zip", "raw/1", "runs/1", "queue/1.json"}, (role, action))

    def test_neither_sees_a_sign_in_the_table_the_queue_or_a_function(self):
        for role in ("ThinkRole", "JudgeRole"):
            actions = {action for rule in Rights(self.made, role).statements
                       for action in ([rule["Action"]] if isinstance(rule["Action"], str) else rule["Action"])}
            self.assertEqual({action.partition(":")[0] for action in actions}, {"logs", "s3", "bedrock" if role == "ThinkRole" else "ec2"})
            self.assertEqual({action for action in actions if action.startswith("s3:")}, {"s3:GetObject", "s3:PutObject"})
            self.assertFalse(any("*" in action for action in actions))
        for name in ("Think", "Judge"):
            given = self.made.properties(name)["Environment"]["Variables"]
            self.assertFalse({"RACKY_QUEUE", "RACKY_DEAD", "RACKY_CLUSTER", "RACKY_THINK", "RACKY_JUDGE"} & set(given))

    def test_only_the_thinker_calls_only_this_model(self):
        profile = f"arn:aws:bedrock:{REGION}:{ACCOUNT}:inference-profile/global.anthropic.claude-opus-5-6"
        model, call = "foundation-model/anthropic.claude-opus-5-6", "bedrock:InvokeModel"
        through = {"bedrock:InferenceProfileArn": profile}
        asked = [(profile, {"aws:RequestedRegion": REGION}),
                 (f"arn:aws:bedrock:{REGION}::{model}", {"aws:RequestedRegion": REGION, **through}),
                 (f"arn:aws:bedrock:::{model}", {"aws:RequestedRegion": "unspecified", **through})]
        for role in ("ThinkRole", "JudgeRole", "WorkRole", "JobRole", "ReceiveRole", "BrakeRole", "ClockRole"):
            self.assertEqual([Rights(self.made, role).allows(call, *one) for one in asked], [role == "ThinkRole"] * 3, role)
        wrong = [(f"arn:aws:bedrock:{REGION}::{model}", {"aws:RequestedRegion": REGION}),  # sem passar pelo endereço que a conta escolheu
                 (profile.replace("opus-5-6", "fable-5-2"), {"aws:RequestedRegion": REGION}),
                 (profile, {"aws:RequestedRegion": "eu-west-1"})]
        self.assertFalse(any(Rights(self.made, "ThinkRole").allows(call, *one) for one in wrong))

    def test_only_the_work_starts_them(self):
        for name in ("Think", "Judge"):
            starts = {role for role in ("WorkRole", "JobRole", "ReceiveRole", "BrakeRole", "ClockRole", "ThinkRole", "JudgeRole")
                      if self.may(role, "lambda:InvokeFunction", self.made.attribute(name, "Arn"))}
            self.assertEqual(starts, {"WorkRole"})

    def test_the_judge_has_no_way_out_to_the_internet(self):
        """Uma rede só dele, sem portão para fora. A única porta é a do S3, e ela só abre os consertos deste pipeline."""
        given = self.made.properties("Judge")["VpcConfig"]
        self.assertEqual(given["SubnetIds"], [self.made.ref("JudgeSubnetA"), self.made.ref("JudgeSubnetB")])
        vpc = self.made.ref("JudgeNetwork")
        inside = {id for id, one in self.made.resources.items() if one["Properties"].get("VpcId") == {"Ref": "JudgeNetwork"}}
        self.assertEqual(inside, {"JudgeRoutes", "JudgeGroup", "JudgeDoor", "JudgeSubnetA", "JudgeSubnetB"})
        for id, one in self.made.resources.items():
            if one["Type"] in ("AWS::EC2::Route", "AWS::EC2::VPCGatewayAttachment", "AWS::EC2::NatGateway",
                               "AWS::EC2::VPCPeeringConnection"):
                said = json.dumps(self.made.properties(id))
                self.assertFalse(self.made.ref("JudgeRoutes") in said or vpc in said, id)
        for letter in "AB":
            self.assertFalse(self.made.properties(f"JudgeSubnet{letter}").get("MapPublicIpOnLaunch"))
            self.assertEqual(self.made.properties(f"JudgeSubnet{letter}Routes")["RouteTableId"], self.made.ref("JudgeRoutes"))
        door = self.made.properties("JudgeDoor")
        rule, = door["PolicyDocument"]["Statement"]
        self.assertEqual((door["VpcEndpointType"], door["ServiceName"]), ("Gateway", f"com.amazonaws.{REGION}.s3"))
        self.assertEqual((rule["Resource"], sorted(rule["Action"])), (f"{self.files}/repair/*", ["s3:GetObject", "s3:PutObject"]))
        self.assertNotIn("SecurityGroupIngress", self.made.properties("JudgeGroup"))
        self.assertNotIn("VpcConfig", self.made.properties("Think"))

    def test_the_code_of_the_judge_cannot_touch_the_network_that_aws_builds_with_its_role(self):
        me = self.made.attribute("Judge", "Arn")
        for action in ("ec2:CreateNetworkInterface", "ec2:DeleteNetworkInterface", "ec2:DescribeSubnets"):
            self.assertTrue(self.may("JudgeRole", action, "*"))
            self.assertFalse(self.may("JudgeRole", action, "*", lambda_SourceFunctionArn=me))

    def test_the_network_goes_before_the_role_that_aws_needs_to_undo_it(self):
        self.assertEqual(self.made.resources["JudgeNetwork"]["DependsOn"], ["JudgeRole"])

    def test_they_die_on_time_run_once_and_nothing_wakes_them(self):
        for name in ("Think", "Judge"):
            self.assertEqual(self.made.properties(name)["Timeout"], repair.SECONDS[f"@{name.lower()}"])
            once = self.made.properties(f"{name}Once")
            self.assertEqual((once["FunctionName"], once["MaximumRetryAttempts"]), (f"racky-shop-orders-{name.lower()}", 0))
            self.assertNotIn("ProvisionedConcurrencyConfig", self.made.properties(name))
            for id, one in self.made.resources.items():
                if one["Type"] in ("AWS::Scheduler::Schedule", "AWS::Lambda::EventSourceMapping", "AWS::Lambda::Permission",
                                   "AWS::Lambda::Url"):
                    self.assertNotIn(self.made.attribute(name, "Arn"), json.dumps(self.made.properties(id)))

    def test_the_files_of_a_fix_do_not_stay_forever(self):
        rules = self.made.properties("Files")["LifecycleConfiguration"]["Rules"]
        self.assertEqual({rule["Prefix"]: rule["ExpirationInDays"] for rule in rules if "Prefix" in rule},
                         {**template.KEEP_DAYS, "repair/": 30})

    def test_every_resource_is_in_one_row_and_it_fits(self):
        for stack in (template.data(self.at), template.app(self.at)):
            body = json.loads(stack.body())
            self.assertEqual(sorted(id for row in body["Metadata"]["Racky"] for id in row["makes"]), sorted(body["Resources"]))
            self.assertTrue(stack.fits())
            for row in body["Metadata"]["Racky"]:
                self.assertNotRegex(row["detail"], r" [-–] |—|^$")


class Deploy(Case):
    """O plano, ligar, desligar e apagar."""

    def there(self) -> set[str]:
        return {id for stack in self.cli.standing() for id in json.loads(stack["body"])["Resources"]}

    def test_the_plan_says_what_is_made_the_limit_and_what_only_the_person_does(self) -> None:
        before = {(item.service, item.name) for item in self.plan().items}
        self.change(**ON)
        plan = self.plan()
        new = [item for item in plan.items if (item.service, item.name) not in before]
        self.assertEqual(Counter(item.service for item in new), {"Lambda": 2, "IAM role": 2, "VPC": 1, "Code": 1, "Amazon Bedrock": 1})
        self.assertFalse(any(item.public for item in new))
        self.assertIn("Claude fixes this pipeline while your Mac is closed. Up to US$ 2 a day, only when something breaks.", plan.warnings)
        self.assertIn(repair.ALONE, plan.warnings)
        self.assertEqual(for_the_person(self, plan), ["Open Amazon Bedrock"])
        self.assertEqual(plan.steps[0]["url"], f"https://console.aws.amazon.com/bedrock/home?region={REGION}")
        self.assertNotRegex(" ".join(plan.warnings), r" [-–] |—")

    def test_no_limit_and_zero_are_the_same_plan(self) -> None:
        plain = self.plan()
        self.change(limits={"repair_usd_per_day": 0})
        zero = self.plan()
        self.assertEqual((zero.items[:-1], zero.warnings, zero.files, zero.cost, zero.steps),
                         (plain.items[:-1], plain.warnings, plain.files, plain.cost, ()))
        self.create(zero)
        self.assertEqual((self.cli.retention, self.asked("get"), self.asked("put")), ("inherit", 0, 0))

    def test_turning_it_on_and_off_in_a_pipeline_that_is_there(self) -> None:
        first = self.create()
        was = self.there()
        self.change(**ON)
        plan = self.plan(first)
        self.assertEqual(rows(plan, "delete"), [])
        self.assertIn("VPC racky-shop-orders-judge", rows(plan, "create"))
        second = self.create(plan)
        self.assertLessEqual({"Think", "Judge", "ThinkRole", "JudgeRole"}, self.there())
        self.assertEqual((second.names["think"], second.names["judge"]), ("racky-shop-orders-think", "racky-shop-orders-judge"))
        self.assertEqual(self.plan(second).steps, ())
        self.aws.objects["repair/in/r1.zip"] = self.aws.objects["repair/tried/r1/1.zip"] = (b"x", 0.0, {})

        self.change()
        plan = self.plan(second)
        self.assertEqual(sorted(rows(plan, "delete")), [
            "IAM role racky-shop-orders-judge-us-east-1", "IAM role racky-shop-orders-think-us-east-1", "Lambda racky-shop-orders-judge",
            "Lambda racky-shop-orders-think", "VPC racky-shop-orders-judge"])
        self.assertIn(template.SLOW, plan.warnings)
        third = self.create(plan)
        self.assertEqual((self.there(), set(third.names) & {"think", "judge"}), (was, set()))
        self.assertEqual([key for key in self.aws.objects if key.startswith("repair/")], [])  # a regra que os apagava também saiu
        self.assertFalse({one["name"] for one in third.things} & {"racky-shop-orders-judge", "racky-shop-orders-think"})

    def asked(self, verb: str) -> int:
        return sum(line[1:3] == ["bedrock", f"{verb}-account-data-retention"] for line in self.cli.ran)

    def test_letting_aws_keep_the_messages_is_a_row_and_happens_only_after_a_yes(self) -> None:
        self.change(**ON)
        plan = self.plan()
        row, = (item for item in plan.items if item.service == "Amazon Bedrock")
        self.assertEqual((row.name, row.detail, row.change), ("data retention", "AWS keeps the messages for 30 days", "create"))
        self.assertIn("a person at AWS may read it. This is turned on for the whole account in us-east-1.", " ".join(plan.warnings))
        with self.assertRaises(NotApproved):
            self.deployer.create(self.pipeline, plan, Approval("other", "app", time.time()), self.connections, self.said.append,
                                 self.saved.append)
        with self.assertRaisesRegex(NotApproved, "nobody approved it"):  # nem quem chame direto, sem um plano aprovado em volta
            retention.turn_on(Cli(self.command, "acme", REGION))
        self.assertEqual((self.cli.retention, self.asked("put")), ("inherit", 0))
        made = self.create(plan)
        line, = (line for line in self.cli.ran if line[1:3] == ["bedrock", "put-account-data-retention"])
        self.assertEqual(line, ["aws", "bedrock", "put-account-data-retention", "--mode", "aws_review", "--profile", "acme",
                                "--region", REGION, "--output", "json"])
        self.assertEqual(self.cli.changed()[-1], "bedrock put-account-data-retention")  # depois de tudo que é só deste pipeline
        self.assertIn("Amazon Bedrock data retention is ready", self.said)
        self.assertNotIn("Amazon Bedrock", {one["kind"] for one in made.things})        # o que apagar o pipeline desfaz
        self.assertNotIn("Amazon Bedrock", {item.service for item in self.plan(made).items})

    def test_an_account_that_already_lets_aws_keep_them_has_no_row(self) -> None:
        self.change(**ON)
        for self.cli.retention in ("aws_review", "provider_data_share"):
            was, plan = self.cli.retention, self.plan()
            self.assertNotIn("Amazon Bedrock", {item.service for item in plan.items})
            self.assertNotIn("may read it", " ".join(plan.warnings))
        self.create(plan)
        self.assertEqual((self.cli.retention, self.asked("put")), (was, 0))

    def test_a_choice_somebody_made_is_changed_and_not_in_silence(self) -> None:
        self.change(**ON)
        for self.cli.retention, said in (("none", "to keep nothing"), ("default", "to follow each model")):
            plan = self.plan()
            self.assertEqual(rows(plan, "update"), ["Amazon Bedrock data retention"])
            self.assertIn(f"Someone had set Amazon Bedrock {said} in this account. This changes that.", plan.warnings)

    def test_somebody_who_turns_it_off_after_the_yes_is_not_overruled(self) -> None:
        self.change(**ON)
        self.cli.retention = "aws_review"
        plan = self.plan()
        self.cli.retention = "none"
        with self.assertRaisesRegex(NotApproved, "The account changed"):
            self.create(plan)
        self.assertEqual((self.cli.retention, self.standing()), ("none", []))

    def test_a_fix_that_is_there_and_an_account_that_went_back(self) -> None:
        self.change(**ON)
        made = self.create()
        self.cli.retention = "none"
        plan = self.plan(made)
        self.assertEqual((plan.does, rows(plan, "update"), plan.steps), ("create", ["Amazon Bedrock data retention"], ()))
        self.create(plan)
        self.assertEqual(self.cli.retention, "aws_review")

    def test_when_nobody_can_say_the_person_is_told_what_to_do(self) -> None:
        self.change(**ON)
        self.cli.answers["bedrock get-account-data-retention"] = "not authorized to perform: bedrock:GetAccountDataRetention"
        plan = self.plan()
        self.assertEqual(for_the_person(self, plan), ["See what to allow", "Open Amazon Bedrock"])
        del self.cli.answers["bedrock get-account-data-retention"]
        old = CommandFailed("aws", 252, "aws: [ERROR]: An error occurred (ParamValidation): argument operation: Found invalid choice "
                                        "'get-account-data-retention'\n\nusage: aws [options]")
        real = Command.run

        def run(command: Command, *words: str, **options: object) -> str:
            if words[0] == "bedrock":
                raise old
            return real(command, *words, **options)
        with mock.patch.object(Command, "run", run):
            other = self.plan()
        self.assertEqual(for_the_person(self, other), ["Update the AWS tool", "Open Amazon Bedrock"])
        for one in (plan, other):
            self.assertNotIn("Amazon Bedrock", {item.service for item in one.items})

    def test_an_account_that_refuses_it_stops_there_and_can_go_on(self) -> None:
        self.change(**ON)
        self.cli.answers["bedrock put-account-data-retention"] = "with an explicit deny in a service control policy"
        plan = self.plan()
        with self.assertRaisesRegex(Unfinished, "explicit deny in a service control policy") as stopped:
            self.create(plan)
        self.assertNotIn("Amazon Bedrock", {one["kind"] for one in stopped.exception.deployment.things})
        self.cli.answers.clear()
        self.assertIn("Amazon Bedrock data retention", rows(self.plan(), "create"))
        self.assertEqual(self.create(plan).state, "ready")
        self.assertEqual(self.cli.retention, "aws_review")

    def test_removing_does_not_undo_it_and_says_so(self) -> None:
        plain = self.create()
        self.assertNotIn(retention.STAYS, self.removal(plain, True).warnings)
        self.change(**ON)
        made = self.create()
        plan = self.removal(made, True)
        self.assertIn(retention.STAYS, plan.warnings)
        self.assertNotIn("Amazon Bedrock", {item.service for item in plan.items})
        self.assertEqual(self.remove(made, True), [])
        self.assertEqual((self.cli.retention, self.asked("put")), ("aws_review", 1))

    def test_only_another_number_changes_nothing_in_the_account(self) -> None:
        self.change(**ON)
        self.create()
        before = len(self.cli.changed())
        self.change(limits={"repair_usd_per_day": 5})
        plan = self.plan()
        self.assertIn("Up to US$ 5 a day", " ".join(plan.warnings))
        self.create(plan)
        self.assertEqual(self.cli.changed()[before:], [])

    def test_removing_leaves_nothing(self) -> None:
        self.change(**ON)
        made = self.create()
        self.aws.objects["repair/in/r1.zip"] = (b"x", 0.0, {})
        self.assertIn(template.SLOW, self.removal(made, True).warnings)
        self.assertEqual(self.remove(made, True), [])
        self.assertEqual((self.standing(), self.aws.objects, self.aws.parameters), ([], {}, {}))

    def test_removing_and_keeping_the_data(self) -> None:
        self.change(**ON)
        left = self.remove(self.create(), False)
        self.assertEqual(({item.change for item in left}, self.standing()), ({"keep"}, [DATA]))
        self.assertTrue(all(isinstance(item, Item) for item in left))

    def test_an_account_with_many_networks_is_told(self) -> None:
        self.change(**ON)
        self.cli.networks = 4
        self.assertNotIn("networks in", " ".join(self.plan().warnings))
        self.change(nodes=shop.LONG, **ON)  # aqui são duas a mais
        self.assertIn("4 networks in us-east-1", " ".join(self.plan().warnings))

    def test_pausing_touches_no_resource(self) -> None:
        self.change(**ON)
        made, before = self.create(), len(self.cli.changed())
        self.deployer.pause(made, True)
        self.assertEqual(self.cli.changed()[before:], [])

    def test_a_crash_of_theirs_is_said_and_without_them_nobody_asks(self) -> None:
        self.change(**ON)
        made = self.create()
        line = {"type": "platform.report", "record": {"requestId": "1", "status": "timeout"}}
        self.aws.log_events["/racky/shop-orders/judge"] = [{"timestamp": 5000, "message": json.dumps(line)}]
        self.assertEqual([(one["where"], one["kind"]) for one in self.deployer.crashes(made, 0)], [("@judge", "Timeout")])
        self.change()
        made = self.create()
        self.aws.seen.clear()
        self.deployer.crashes(made, 0)
        self.assertNotIn("/racky/shop-orders/judge", [fields["logGroupName"] for _, fields in self.aws.seen])

    def test_a_creation_that_stops_in_the_middle_goes_on(self) -> None:
        self.change(**ON)
        plan = self.plan()
        self.cli.stop_at["JudgeNetwork"] = "The maximum number of VPCs has been reached."
        with self.assertRaises(PlaceError):
            self.create(plan)
        self.assertEqual(self.standing(), [DATA])
        self.cli.stop_at.clear()
        self.create(plan)
        self.assertEqual(self.standing(), [APP, DATA])


class Start(unittest.TestCase):
    """O motor pede um papel pelo nome, como pede um nó longo."""

    def setUp(self):
        self.aws = self.enterContext(FakeAws())
        self.aws.later = r"/2015-03-31/functions/racky-x-(think|judge)/invocations"
        self.slept = []
        self.access = Access(Login(lambda: Keys(ID, SECRET, TOKEN)), REGION, endpoint=self.aws.url, sleep=self.slept.append)
        self.addCleanup(self.access.close)
        names = {"think": "racky-x-think", "judge": "racky-x-judge"}
        self.names = {**self.aws.names(), **names}
        self.jobs = ports.place(self.access, "x", self.names, now=self.aws.now).jobs

    def test_each_role_goes_to_its_function_and_is_over_when_its_time_is(self):
        for role, seconds in repair.SECONDS.items():
            job = self.jobs.start(role, JOB)
            self.assertEqual((self.aws.calls.pop(), self.jobs.state(job)), ((f"racky-x-{role[1:]}", JOB), "running"))
            self.aws.pass_time(repair.WAITS + seconds - 5)
            self.assertEqual(self.jobs.state(job), "running")
            self.aws.pass_time(10)
            self.assertEqual(self.jobs.state(job), "gone")
            self.jobs.stop(job)  # não há o que parar, e não é erro

    def test_two_of_the_same_second_are_not_the_same_job(self):
        with mock.patch.object(self.aws, "now", return_value=5.0):
            self.assertNotEqual(self.jobs.start("@judge", JOB), self.jobs.start("@judge", JOB))

    def test_a_long_node_still_goes_to_fargate(self):
        job = self.jobs.start("hotels", {"node": "hotels"})
        self.assertEqual((self.jobs.state(job), self.jobs.running(), self.aws.calls), ("starting", [job], []))
        self.jobs.stop(job)
        self.assertEqual((self.jobs.state(job), self.jobs.running()), ("failed", []))

    def test_a_pipeline_without_containers_has_only_the_two(self):
        names = {name: value for name, value in self.names.items() if name not in ("cluster", "tasks", "subnets", "group")}
        jobs = ports.place(self.access, "x", names, now=self.aws.now).jobs
        self.assertEqual((jobs.running(), jobs.state("0a1b")), ([], "gone"))
        with self.assertRaises(PlaceError):
            jobs.start("hotels", {})
        few = {name: value for name, value in names.items() if name not in ("think", "judge")}
        self.assertIsNone(ports.place(self.access, "x", few).jobs)

    def test_a_function_that_aws_is_still_getting_ready_is_asked_later(self):
        """Depois de duas semanas parada a AWS desliga a rede da função, e a primeira chamada só a acorda."""
        ask = "POST /2015-03-31/functions/racky-x-judge/invocations"
        for status, kind in ((409, "ResourceConflictException"), (502, "ResourceNotReadyException"), (429, "TooManyRequestsException")):
            self.aws.refuse[ask] = [Wrong(status, kind, "The function is not ready.")] * 9
            with self.subTest(kind), self.assertRaises(Unavailable):
                self.jobs.start("@judge", JOB)
        self.assertEqual(self.aws.calls, [])


class Entries(OnAws):
    """A Lambda entrega o pedido como ele foi feito: o próprio trabalho, sem envelope."""

    def test_each_function_opens_its_role_with_the_time_that_is_left(self):
        with standing_in() as ran:
            self.assertIsNone(entry.think(JOB, types.SimpleNamespace(get_remaining_time_in_millis=lambda: 1_260_000)))
            self.assertIsNone(entry.judge(JOB, types.SimpleNamespace(get_remaining_time_in_millis=lambda: 600_000)))
        (one, endpoint, job), judged = ran
        self.assertEqual((one, job), ("think", {**JOB, "seconds": 1250}))
        self.assertEqual(judged, ("verdict", None, {**JOB, "seconds": 590}))
        self.assertEqual((endpoint.url, endpoint.shape), (
            f"https://bedrock-runtime.{REGION}.amazonaws.com/model/global.anthropic.claude-opus-5-6/invoke", "bedrock"))

    def test_neither_opens_the_engine(self):
        with standing_in():
            for one in (entry.think, entry.judge):
                one(JOB, types.SimpleNamespace(get_remaining_time_in_millis=lambda: 600_000))
        self.assertEqual((entry._engine.cache_info().currsize, entry._place.cache_info().currsize), (0, 0))

    def test_the_call_to_claude_is_signed_with_the_identity_of_the_function(self):
        """A assinatura é conferida pela AWS de mentira sobre os bytes que chegaram."""
        self.aws.functions[ASK] = lambda fields: (200, {"got": fields})

        def ask(files, endpoint, job):
            here = endpoint.url.replace(f"https://bedrock-runtime.{REGION}.amazonaws.com", self.aws.url)
            headers = endpoint.headers("POST", here, b'{"a": 1}')
            client = Client(tries=1)
            try:
                url = f"{self.aws.url}/{endpoint.url.split('/', 3)[3]}"
                self.answers = [client.post(url, data=body, headers=headers, ok=range(600)).status for body in (b'{"a": 1}', b'{"a": 2}')]
            finally:
                client.close()
        with standing_in(ask):
            entry.think(JOB, types.SimpleNamespace(get_remaining_time_in_millis=lambda: 600_000))
        self.assertEqual(self.answers, [200, 403])  # os mesmos cabeçalhos com outro corpo não valem


class Folders(Case):
    """Pedido à AWS de mentira com o papel de cada um, como a função dele o faz."""

    def test_each_in_its_folders(self) -> None:
        self.change(**ON)
        made = self.create()
        self.aws.objects["code/old.zip"] = (b"old", 0.0, {})
        access = Access(Login(lambda: Keys(ID, SECRET, TOKEN)), REGION, endpoint=self.aws.url, sleep=lambda seconds: None)
        self.addCleanup(access.close)

        class As:
            """Os arquivos com um papel na mão."""

            def __init__(self, role, kind):
                self._rights, self._files = Rights(test.cli.made(), role), kind(access, made.names["bucket"])

            def __getattr__(self, name):
                def does(*given, **more):
                    with mock.patch.object(test.aws, "rights", self._rights):
                        return getattr(self._files, name)(*given, **more)
                return does
        test = self
        each_in_its_folders(self, lambda key: self.aws.objects.get(key, (None,))[0], {
            "engine": As("WorkRole", ports.S3Files), "think": As("ThinkRole", ports.FixFiles), "judge": As("JudgeRole", ports.FixFiles)})


class WholeWay(Running):
    """O pedido do motor, com o papel dele, até o arquivo do fim, com o papel de cada um."""

    def test_the_order_to_publish_arrives_as_it_was_asked_and_can_be_asked_again(self) -> None:
        self.start(**ON)
        self.host.settle()
        with standing_in() as ran:
            for _ in range(2):
                with self.host.as_role(self.cli.made(), "work"):
                    self.place.jobs.start("@think", PUBLISH)
                self.assertEqual(self.host.fixes(), 1)
        self.assertEqual([(who, {**job, "seconds": 0}) for who, _, job in ran], [("think", {**PUBLISH, "seconds": 0})] * 2)

    def test_the_work_asks_the_thinker_writes_and_the_judge_answers(self) -> None:
        self.start(**ON)
        self.aws.functions[ASK] = lambda fields: (200, {"tried": fields["ask"]})
        self.host.settle()
        self.aws.objects["repair/in/r1.zip"] = (b"the code", 0.0, {})
        missed = []

        def think(files, endpoint, job):
            missed.append(files.get("repair/verdict/r1/1.json"))  # ainda não há: a AWS diz "proibido" a quem não pode listar
            if not files.put("repair/tried/r1/began", b"", if_absent=True):
                return
            client, body = Client(tries=1), files.get("repair/in/r1.zip")
            try:
                asked = json.dumps({"ask": body.decode()}).encode()
                said = client.post(endpoint.url, data=asked, headers=endpoint.headers("POST", endpoint.url, asked)).json()
            finally:
                client.close()
            files.put("repair/tried/r1/1.zip", said["tried"].encode(), if_absent=True)

        def judge(files, job):
            files.put("repair/verdict/r1/1.json", files.get("repair/tried/r1/1.zip"), if_absent=True)
        with standing_in(think, judge) as ran:
            for role in ("@think", "@think", "@judge"):  # a AWS às vezes entrega o mesmo pedido duas vezes
                with self.host.as_role(self.cli.made(), "work"):
                    self.place.jobs.start(role, JOB)
                self.assertEqual(self.host.fixes(), 1)
        self.assertEqual((len(ran), missed), (3, [None, None]))
        self.assertEqual(self.aws.objects["repair/verdict/r1/1.json"][0], b"the code")
        self.assertEqual(len([name for name, _ in self.aws.seen if name == ASK]), 1)


if __name__ == "__main__":
    unittest.main()
