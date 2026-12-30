"""Criar, receber um aviso, trocar o código, pausar e apagar, com a `aws` oficial contra o moto.

É a versão 2 dela, do pacote que a própria AWS publica, numa casa vazia. A função roda do zip que subiu. O moto não confere assinatura nem
permissão e não toca horário nem alarme: disso cuida `tests/test_aws_engine.py`, e de verdade só uma conta.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import warnings
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any
from unittest import mock

from racky.places import package
from racky.places.aws.deploy import AwsDeployer
from racky.places.aws.session import QUIET
from racky.places.base import Approval, Command, Deployment, Plan
from racky.ports import PlaceError
from tests.fakes.aws import live, shop
from tests.fakes.aws.shop import order

THINGS = [  # o que a pessoa já teria na conta
    "s3api create-bucket --bucket acme-exports", "sqs create-queue --queue-name orders-events",
    "rds create-db-instance --db-instance-identifier orders --engine postgres --db-instance-class db.t3.micro --db-name shop "
    "--allocated-storage 20 --master-username ana --master-user-password testing-only --publicly-accessible",
    "redshift create-cluster --cluster-identifier analytics --node-type ra3.large --master-username ana "
    "--master-user-password Testing-only1",
]


@unittest.skipIf(live.missing(), live.missing())
class OnMoto(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="racky-live-")))
        shutil.copytree(package.ENGINE, self.folder / "racky", ignore=shutil.ignore_patterns("__pycache__", "library", "control"))
        self.enterContext(mock.patch.object(package, "ENGINE", self.folder / "racky"))  # quem edita o motor agora não muda o pacote no meio
        self.enterContext(warnings.catch_warnings(action="ignore", category=ResourceWarning))  # as threads do motor, com a conexão delas
        url = self.enterContext(live.moto())
        self.enterContext(mock.patch.dict(os.environ, live.signed_in(self.folder / "home", url), clear=True))
        self.outside = self.enterContext(shop.Outside())
        self.command = Command("aws", env={**QUIET, "AWS_ENDPOINT_URL": url})
        self.deployer = AwsDeployer(self.command)
        self.account, = self.deployer.accounts()
        self.saved: list[Deployment] = []

    def aws(self, words: str) -> Any:
        """Um comando da pessoa, e não do Racky."""
        done = subprocess.run(["aws", *words.split(), "--profile", "acme"], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout) if done.stdout.strip() else None

    def write(self, tidy: str = "row", needs: str = "") -> None:
        files = {**self.outside.files(tidy), "requirements.txt": needs}
        self.pipeline = shop.folder(self.folder / "shop", files=files, nodes=self.outside.nodes())

    def create(self, current: Deployment | None = None) -> tuple[Plan, Deployment]:
        plan = self.deployer.plan(self.pipeline, self.account, current)
        return plan, self.deployer.create(self.pipeline, plan, yes(plan), shop.connections(self.pipeline), lambda _: None, self.saved.append)

    def remove(self, made: Deployment, data: bool) -> list[str]:
        """O que ainda está na conta."""
        plan = self.deployer.removal("shop-orders", made, data)
        self.assertNotIn("Found, made by Racky", {item.detail for item in plan.items if "/webhook-" not in item.name})
        return [item.service for item in self.deployer.remove(plan, made, yes(plan), lambda _: None, self.saved.append)]

    def names(self, made: Deployment, key: str) -> str:
        return "\n".join(zipfile.ZipFile(io.BytesIO(self.deployer.connect(made).files.get(key))).namelist())

    def stacks(self) -> set[str]:
        return {one["StackName"] for one in self.aws("cloudformation describe-stacks")["Stacks"]}

    def test_a_pipeline_from_nothing_to_nothing(self) -> None:
        self.write()
        plan, made = self.create()
        self.assertEqual({item.change for item in plan.items}, {"create"})
        address = self.deployer.connect(made).secrets.get("webhook-shop")["address"]  # o próprio pipeline o criou
        self.assertEqual({one["state"] for one in made.things}, {"made"})
        self.assertEqual(self.deployer.running(self.account), [made])
        self.assertEqual((self.outside.send(address, order(1)), self.outside.send(address, order(1), token="wrong")), (200, 401))
        self.assertEqual(self.outside.totals(), {"1": "1.50"})

        self.command.ran.clear()
        again, made = self.create(made)  # igual: nada muda, nem na lista nem na conta
        self.assertEqual({item.change for item in again.items}, {"keep"})
        self.assertEqual([one["command"] for one in self.command.ran if one["changes"]], [])

        self.write(tidy='{**row, "total": "1.00"}', needs="pydantic-core==2.41.5\n")
        self.command.ran.clear()
        plan, made = self.create(made)
        self.assertEqual((plan.does, [(item.service, item.change) for item in plan.items]), ("code", [("Code", "update")]))
        self.assertEqual([one["command"] for one in self.command.ran if one["changes"]], [])
        self.assertRegex(self.names(made, f"code/{plan.version}.zip"),  # o sistema da função, e não o deste Mac
                         r"\npipeline/packages/pydantic_core/\S+\.cpython-312-aarch64-linux-gnu\.so\n")

        self.deployer.pause(made, True)
        self.assertEqual(self.outside.send(address, order(2)), 200)
        self.assertEqual(self.outside.totals(), {"1": "1.50"})
        self.deployer.pause(made, False)
        self.assertEqual(self.outside.send(address, order(3)), 200)
        self.assertEqual(self.outside.totals()["3"], "1.00")

        self.assertEqual(self.stacks(), {"racky-shop-orders-data", "racky-shop-orders-app"})
        self.assertEqual(self.remove(made, data=False), ["S3", "DynamoDB", "CloudFormation"])
        self.assertEqual((self.stacks(), self.aws("ssm describe-parameters")["Parameters"]), ({"racky-shop-orders-data"}, []))
        self.assertEqual(self.remove(self.saved[-1], data=True), [])
        self.assertEqual((self.stacks(), self.aws("s3api list-buckets")["Buckets"]), (set(), []))
        self.assertEqual(self.aws("dynamodb list-tables")["TableNames"], [])
        last = self.deployer.plan(self.pipeline, self.account, None)
        self.assertEqual({item.change for item in last.items}, {"create"})

    def test_a_package_that_does_not_exist_for_aws_stops_before_anything(self) -> None:
        self.write(needs="pyobjc-core==11.1\n")
        with self.assertRaisesRegex(PlaceError, "A package of requirements.txt has no version ready for AWS"):
            self.create()
        self.assertEqual(self.stacks(), set())

    def test_what_is_already_in_the_account(self) -> None:
        for one in THINGS:
            self.aws(one)
        found = self.deployer.found(self.account)
        self.assertEqual(Counter((thing.title, thing.connector) for thing in found), Counter([
            ("orders", "postgres"), ("acme-exports", "s3"), ("analytics", "redshift"), ("orders-events", "sqs")]))
        database = next(thing for thing in found if thing.connector == "postgres")
        self.assertEqual((database.text, database.config["port"], database.config["database"]), ("Postgres on RDS", 5432, "shop"))


def yes(plan: Plan) -> Approval:
    return Approval(plan.hash, "app", time.time())


if __name__ == "__main__":
    unittest.main()
