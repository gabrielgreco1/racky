"""Os dois moldes: tudo que nasce está na lista, só o que o pipeline pede existe, e cada papel só alcança o que é dele."""

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path

from racky import model
from racky.places.aws import template
from racky.places.aws.clock import crons
from racky.ports import PlaceError
from tests.fakes.aws import shop
from tests.fakes.aws.clock import fires
from tests.fakes.aws.server import ACCOUNT, REGION
from tests.fakes.aws.stacks import Rights, Stacks

DAY = 86400
ZONES = ("UTC", "America/Sao_Paulo", "America/New_York", "America/Havana", "Europe/London", "Australia/Lord_Howe", "Asia/Kolkata")


def large(kinds=("function", "job", "browser"), stores=30, name="a" * 40):
    """O maior que faz sentido: o nome no limite e trinta lojas, cada uma com a sua conta."""
    nodes = [{"id": f"store-number-{i:02}", "kind": "source", "title": f"Store number {i}", "connector": "shopify",
              "connection": f"shopify-store-number-{i:02}", "config": {"shop": "a"}, "start": {"webhook": True}} for i in range(stores)]
    nodes += [{"id": f"step-number-{i:02}", "kind": "step", "title": f"Step {i}", "after": [f"store-number-{i:02}"], "code": "steps/a.py",
               "runs": kinds[i % len(kinds)]} for i in range(stores)]
    nodes += [{"id": "orders", "kind": "destination", "title": "Orders", "after": [f"step-number-{i:02}" for i in range(stores)],
               "connector": "postgres", "connection": "postgres-main", "key": ["order_id"], "config": {"table": "orders"}}]
    return model.parse({"racky": 1, "name": name, "place": "aws", "region": REGION, "mode": "live", "nodes": nodes})


class OnFolder(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def here(self, room=True, region=REGION, **changes):
        return template.Here(shop.folder(self.folder, **changes), ACCOUNT, region, room)

    def stacks(self, here):
        return Stacks(template.data(here).body(), template.app(here).body(), Version="abc123")

    def kinds(self, here):
        return {made["Type"].removeprefix("AWS::") for made in self.stacks(here).resources.values()}


class WhatExists(OnFolder):
    def test_every_resource_is_in_one_row_of_the_list(self):
        for nodes in ({}, shop.LONG):
            here = self.here(nodes=nodes)
            for stack in (template.data(here), template.app(here)):
                body = json.loads(stack.body())
                listed = [id for row in body["Metadata"]["Racky"] for id in row["makes"]]
                self.assertEqual(sorted(listed), sorted(body["Resources"]))
                for row in body["Metadata"]["Racky"]:
                    self.assertTrue(row["name"] and row["detail"], row)
                    self.assertNotRegex(row["detail"], r" [-\u2013] |\u2014")

    def test_what_holds_data_is_in_its_own_stack_and_is_closed(self):
        here = self.here()
        self.assertEqual(set(template.data(here).resources), {"Files", "FilesPolicy", "State"})
        self.assertFalse({"S3::Bucket", "DynamoDB::Table"} & {made["Type"][5:] for made in template.app(here).resources.values()})
        bucket = self.stacks(here).properties("Files")
        self.assertEqual(set(bucket["PublicAccessBlockConfiguration"].values()), {True})
        kept = {rule["Prefix"]: rule["ExpirationInDays"] for rule in bucket["LifecycleConfiguration"]["Rules"] if "Prefix" in rule}
        self.assertEqual(kept, template.KEEP_DAYS)
        self.assertNotIn("code/", kept)
        self.assertGreater(kept["queue/"], template.QUEUE_DAYS)  # o arquivo de uma mensagem dura mais do que ela

    def test_only_a_pipeline_that_takes_events_has_a_public_address(self):
        rows = [part for part in template.app(self.here()).parts if part.public]
        self.assertEqual([(row.service, row.detail) for row in rows], [("Lambda", "Takes events from Shop")])
        closed = self.here(nodes={"shop": {"start": {"every": "1h"}}})
        self.assertEqual([part for part in template.app(closed).parts if part.public], [])
        self.assertNotIn("Lambda::Url", self.kinds(closed))
        self.assertNotIn("address", {name.lower() for name in self.stacks(closed).outputs})

    def test_fargate_and_its_network_exist_only_for_a_long_node(self):
        def paid(kinds):
            return {kind for kind in kinds if kind.startswith(("ECS::", "EC2::"))}
        self.assertEqual(paid(self.kinds(self.here())), set())
        self.assertTrue({"ECS::Cluster", "ECS::TaskDefinition", "EC2::VPC"} <= paid(self.kinds(self.here(nodes=shop.LONG))))
        one = self.stacks(self.here(nodes={"site": shop.LONG["site"]}))
        self.assertEqual(json.loads(one.outputs["Tasks"]), {"site": "racky-shop-orders-browser"})
        self.assertNotIn("JobTask", one.resources)
        self.assertEqual(one.properties("JobsGroup")["SecurityGroupEgress"], [{"IpProtocol": "-1", "CidrIp": "0.0.0.0/0"}])
        self.assertNotIn("SecurityGroupIngress", one.properties("JobsGroup"))

    def test_in_runs_nothing_stays_on_between_two_runs(self):
        here = self.here(mode="runs", schedule={"at": "06:00", "zone": "America/Sao_Paulo"},
                         nodes={"shop": {"start": None}, "heavy": shop.LONG["heavy"]})
        stacks = self.stacks(here)
        clocks = [made["Properties"] for made in stacks.resources.values() if made["Type"] == "AWS::Scheduler::Schedule"]
        self.assertEqual({clock["ScheduleExpression"] for clock in clocks}, {"cron(0 6 * * ? *)", "rate(1 day)"})

    def test_the_brake_says_in_the_list_when_it_rings(self):
        stacks = self.stacks(self.here(limits={"events_per_day": 100_000}))
        row = next(part for part in template.app(self.here(limits={"events_per_day": 100_000})).parts if "Money" in part.makes)
        self.assertEqual(stacks.properties("Money")["Threshold"], 15)
        self.assertEqual(stacks.properties("Flood")["Threshold"], 1_000_000)
        self.assertIn("1,000,000 calls come in a day or a day of work costs over US$ 15", row.detail)
        self.assertEqual(stacks.properties("Money")["AlarmActions"], [stacks.attribute("Brake", "Arn")])
        for wrong in (0, -1, "many", True, 1.5):
            pipeline = dataclasses.replace(self.here().pipeline, limits={"events_per_day": wrong})
            with self.assertRaisesRegex(PlaceError, "events_per_day"):
                template.app(template.Here(pipeline, ACCOUNT, REGION))

    def test_a_new_account_keeps_the_executions_aws_asks_for(self):
        small = self.stacks(self.here(room=False))
        self.assertNotIn("ReservedConcurrentExecutions", small.properties("Receive"))
        self.assertEqual(small.properties("WorkQueue")["ScalingConfig"], {"MaximumConcurrency": template.FEW_WORKERS})
        self.assertEqual(self.stacks(self.here()).properties("Receive")["ReservedConcurrentExecutions"], template.RESERVED)

    def test_a_message_is_not_given_twice_while_the_function_runs(self):
        stacks = self.stacks(self.here(nodes={"tidy": {"timeout": 600}}))
        self.assertEqual(stacks.properties("Work")["Timeout"], 660)
        self.assertEqual(stacks.properties("Queue")["VisibilityTimeout"], 6 * 660)


class TheirBucket(OnFolder):
    """Um nó do S3 sem conexão usa o papel do pipeline, que só abre o que o nó diz."""

    def archive(self, kind="destination", **config):
        node = {"id": "archive", "kind": kind, "title": "Archive", "connector": "s3", "config": {"bucket": "acme-archive", **config},
                **({"after": ["tidy"], "how": "append"} if kind == "destination" else {"start": {"every": "1h"}})}
        pipeline = self.here(nodes={"archive": {**node, "connection": "aws"}}).pipeline
        nodes = tuple(dataclasses.replace(one, connection=None) if one.id == "archive" else one for one in pipeline.nodes)
        return template.Here(dataclasses.replace(pipeline, nodes=nodes), ACCOUNT, REGION)

    def can(self, here):
        """O que os dois papéis que rodam código podem no bucket, com os nomes que a AWS usa."""
        stacks, bucket = self.stacks(here), "arn:aws:s3:::acme-archive"
        asked = [("ListBucket", bucket), *((action, f"{bucket}/{key}") for key in ("orders/2026/a.csv", "other/a.csv")
                                           for action in ("GetObject", "PutObject", "DeleteObject"))]
        return {f"{action} {where.partition('archive/')[2]}".strip() for action, where in asked
                if Rights(stacks, "WorkRole").allows(f"s3:{action}", where, {})}

    def test_only_the_folder_of_the_node(self):
        self.assertEqual(self.can(self.archive(path=" /orders/{year}/{date}.csv")),
                         {"ListBucket", "GetObject orders/2026/a.csv", "PutObject orders/2026/a.csv"})
        self.assertEqual(self.can(self.archive("source", folder="orders/")), {"ListBucket", "GetObject orders/2026/a.csv"})
        self.assertEqual(self.can(self.archive("source")), {"ListBucket", "GetObject orders/2026/a.csv", "GetObject other/a.csv"})

    def test_a_node_with_its_own_key_gives_the_role_nothing(self):
        node = {"kind": "destination", "after": ["tidy"], "connector": "s3", "connection": "aws", "how": "append",
                "config": {"bucket": "acme-archive", "path": "orders/{date}.csv"}}
        self.assertEqual(self.can(self.here(nodes={"archive": node})), set())

    def test_a_name_that_would_open_more_than_one_bucket(self):
        for name in ("*", "acme-*", "acme/orders", "${AWS::AccountId}", "", None, "a"):
            with self.assertRaisesRegex(PlaceError, "Archive needs the name of a bucket"):
                template.app(self.archive(bucket=name))
        for path in ("${aws:username}/a.csv", "relatórios/a.csv"):  # o IAM leria o primeiro como uma variável, e não aceita toda letra
            rights = json.dumps(self.stacks(self.archive(path=path)).properties("WorkRole"))
            self.assertIn(f"acme-archive/{path[:1] if path[0] == '$' else 'relat'}*", rights)

    def test_the_list_says_it(self):
        row = next(part for part in template.app(self.archive(path="orders/{date}.csv")).parts if "WorkRole" in part.makes)
        self.assertEqual(row.detail, "1 table, 1 bucket, 2 queues, 2 sign-ins and your bucket acme-archive")


class SameInput(OnFolder):
    def test_the_same_pipeline_is_the_same_text(self):
        first, second = (template.app(self.here(nodes=shop.LONG)).body() for _ in range(2))
        self.assertEqual(first, second)

    def test_new_code_is_not_a_new_template(self):
        before = template.app(self.here()).body()
        self.assertEqual(before, template.app(self.here(files={"steps/tidy.py": "def tidy(row):\n    return None\n"})).body())
        self.assertNotIn("abc123", before)

    def test_two_accounts_and_two_regions_do_not_share_a_name(self):
        pipeline = self.here().pipeline
        heres = [template.Here(pipeline, *where) for where in ((ACCOUNT, REGION), (ACCOUNT, "eu-west-1"), ("210987654321", REGION))]
        self.assertEqual(len({here.bucket for here in heres}), 3)
        self.assertEqual(len({here.role("work") for here in heres[:2]}), 2)


class Limits(OnFolder):
    MOST = {"IAM::Role": ("RoleName", 64), "Lambda::Function": ("FunctionName", 64), "SQS::Queue": ("QueueName", 80),
            "S3::Bucket": ("BucketName", 63), "Scheduler::Schedule": ("Name", 64), "Scheduler::ScheduleGroup": ("Name", 64),
            "DynamoDB::Table": ("TableName", 255), "ECS::Cluster": ("ClusterName", 255), "ECS::TaskDefinition": ("Family", 255)}

    def test_the_longest_name_in_the_longest_region_fits(self):
        here = template.Here(large(), ACCOUNT, "ap-southeast-1")
        names = []
        for made in self.stacks(here).resources.values():
            where, most = self.MOST.get(made["Type"][5:], ("", 0))
            if where:
                names.append((made["Type"], made["Properties"][where]))
                self.assertLessEqual(len(names[-1][1]), most, names[-1])
        self.assertEqual(len(names), len(set(names)))

    def test_a_large_pipeline_fits_and_a_huge_one_says_so(self):
        for stack in (template.data, template.app):
            self.assertTrue(stack(template.Here(large(), ACCOUNT, REGION)).fits())
        self.assertFalse(template.app(template.Here(large(("job",), 90), ACCOUNT, REGION)).fits())  # noventa tarefas não cabem no ambiente
        self.assertFalse(template.app(template.Here(large(("function",), 200), ACCOUNT, REGION)).fits())


class Reach(OnFolder):
    """O que cada papel alcança, com as permissões avaliadas como a AWS avalia."""

    def setUp(self):
        super().setUp()
        here = self.here(nodes=shop.LONG)
        self.made = self.stacks(here)
        self.files, self.table = f"arn:aws:s3:::{here.bucket}", self.made.attribute("State", "Arn")
        self.secrets = f"arn:aws:ssm:{REGION}:{ACCOUNT}:parameter/racky/shop-orders"

    def may(self, role, action, resource, **context):
        return Rights(self.made, role).allows(action, resource, {name.replace("_", ":"): value for name, value in context.items()})

    def test_what_runs_cannot_change_its_own_code(self):
        for role in ("WorkRole", "JobRole"):
            self.assertTrue(self.may(role, "s3:PutObject", f"{self.files}/raw/1"))
            self.assertTrue(self.may(role, "s3:GetObject", f"{self.files}/code/abc.zip"))
            self.assertFalse(self.may(role, "s3:PutObject", f"{self.files}/code/abc.zip"))
            self.assertFalse(self.may(role, "s3:DeleteObject", f"{self.files}/code/abc.zip"))

    def test_the_public_function_only_puts_in_the_queue(self):
        role = "ReceiveRole"
        self.assertTrue(self.may(role, "sqs:SendMessage", self.made.attribute("Queue", "Arn")))
        self.assertTrue(self.may(role, "s3:PutObject", f"{self.files}/queue/big.json"))
        self.assertTrue(self.may(role, "ssm:GetParameter", f"{self.secrets}/shop-acme"))
        self.assertTrue(self.may(role, "ssm:GetParameter", f"{self.secrets}/webhook-shop"))
        self.assertTrue(self.may(role, "dynamodb:PutItem", self.table, dynamodb_LeadingKeys=["batch"]))
        for action, resource, context in (
                ("ssm:GetParameter", f"{self.secrets}/sheet-acme", {}), ("ssm:PutParameter", f"{self.secrets}/shop-acme", {}),
                ("s3:GetObject", f"{self.files}/raw/1", {}), ("s3:PutObject", f"{self.files}/raw/1", {}),
                ("dynamodb:PutItem", self.table, {"dynamodb_LeadingKeys": ["meta"]}),
                ("dynamodb:GetItem", self.table, {"dynamodb_LeadingKeys": ["batch"]}),
                ("sqs:ReceiveMessage", self.made.attribute("Queue", "Arn"), {})):
            self.assertFalse(self.may(role, action, resource, **context), (action, resource))

    def test_only_the_work_reads_the_queue_and_the_brake_sees_no_file_and_no_sign_in(self):
        """Quem pausa devolve à fila o que esperava: é tudo que o freio faz com os dados."""
        queue = self.made.attribute("Queue", "Arn")
        reads = {role for role in ("ReceiveRole", "WorkRole", "BrakeRole", "JobRole") if self.may(role, "sqs:ReceiveMessage", queue)}
        self.assertEqual(reads, {"WorkRole"})
        self.assertTrue(self.may("BrakeRole", "sqs:SendMessage", queue))
        for action, resource in (
                ("s3:GetObject", f"{self.files}/raw/1"), ("s3:PutObject", f"{self.files}/raw/1"), ("s3:ListBucket", self.files),
                ("ssm:GetParameter", f"{self.secrets}/shop-acme"), ("ecs:RunTask", self.made.ref("JobTask"))):
            self.assertFalse(self.may("BrakeRole", action, resource), action)

    def test_no_role_reaches_another_pipeline(self):
        """O nome de outro pipeline que começa igual também é outro."""
        for role in ("ReceiveRole", "WorkRole", "BrakeRole", "JobRole", "StartRole", "ClockRole"):
            for action, resource in (
                    ("ssm:GetParameter", f"arn:aws:ssm:{REGION}:{ACCOUNT}:parameter/racky/shop-orders-two/shop-acme"),
                    ("dynamodb:GetItem", f"{self.table}-two"), ("s3:GetObject", f"{self.files}two/raw/1"),
                    ("sqs:SendMessage", self.made.attribute("Queue", "Arn") + "-two"),
                    ("lambda:InvokeFunction", f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:racky-shop-orders-work-two"),
                    ("ecs:StopTask", f"arn:aws:ecs:{REGION}:{ACCOUNT}:task/racky-shop-orders-jobs-two/1")):
                self.assertFalse(self.may(role, action, resource), (role, action))

    def test_the_only_open_resource_is_a_list_aws_cannot_narrow(self):
        for id, made in self.made.resources.items():
            if made["Type"] == "AWS::IAM::Role":
                for rule in Rights(self.made, id).statements:
                    if "*" in (rule["Resource"], rule["Action"]):
                        self.assertEqual((rule["Action"], list(rule["Condition"])), ("ecs:ListTasks", ["ArnEquals"]))
                    self.assertFalse([action for action in rule["Action"] if "*" in action])

    def test_the_clock_only_calls_the_two_functions(self):
        rule, = Rights(self.made, "ClockRole").statements
        self.assertEqual((rule["Action"], rule["Resource"]),
                         ("lambda:InvokeFunction", [self.made.attribute("Work", "Arn"), self.made.attribute("Brake", "Arn")]))


class Clock(unittest.TestCase):
    """O Scheduler tem que acordar o motor em todo horário marcado, também nos dias em que o relógio muda."""

    def misses(self, timing, days):
        times, first = crons(timing), 1_767_225_600  # 1 de janeiro de 2026
        slots = timing.slots(first, first + days * DAY, 100_000)
        self.assertTrue(slots)
        return [slot for slot in slots if not any(fires(*one, slot) for one in times)]

    def test_every(self):
        for seconds in (60, 300, 420, 900, 5400, 3600, 7 * 3600, DAY, 2 * DAY, 5 * 60 * 7):
            self.assertEqual(self.misses(model.Timing(every=seconds), 15), [], seconds)

    def test_a_time_of_the_day(self):
        for zone in ZONES:
            for at in ("00:00", "01:30", "02:30", "03:00", "23:59"):
                for days in (None, (0, 1, 2, 3, 4), (6,)):
                    self.assertEqual(self.misses(model.Timing(at=at, zone=zone, days=days), 760), [], (zone, at, days))

    def test_the_hour_that_does_not_exist_has_a_second_alarm(self):
        self.assertEqual(crons(model.Timing(at="02:30", zone="America/New_York", days=(6,))),
                         [("cron(30 2 ? * SUN *)", "America/New_York"), ("cron(30 3 ? * SUN *)", "America/New_York")])
        self.assertEqual(crons(model.Timing(at="06:00", zone="America/Sao_Paulo")), [("cron(0 6 * * ? *)", "America/Sao_Paulo")])


if __name__ == "__main__":
    unittest.main()
