"""O começo de todo teste que cria um pipeline na conta de mentira."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest import mock

from racky import model
from racky.places.base import Account, Approval, Deployment, Plan
from racky.places.gcp.build import Unfinished
from racky.places.gcp.deploy import GcpDeployer
from tests.fakes.gcp import shop
from tests.fakes.gcp.cloud import PERSON, Cloud
from tests.fakes.gcp.containers import Pretend
from tests.fakes.gcp.gcloud import Gcloud
from tests.fakes.gcp.server import PROJECT

SIGN_INS = {"store-main": {"provider": "store", "kind": "key", "account": "Acme", "webhook_secret": "very-secret-1", "fields": {}, "signed_in_at": 100},
            "google-acme": {"provider": "google", "kind": "oauth", "account": "Acme", "access_token": "very-secret-2", "refresh_token": "very-secret-3",
                            "client_id": "x", "client_secret": "", "expires_at": 4e9, "scopes": ["sheets"], "fields": {}, "signed_in_at": 100}}
ACCOUNT = Account("gcp", PROJECT, "Demo project", PERSON, choice=PROJECT)


class Case(unittest.TestCase):
    containers: Any = Pretend

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cloud = self.enterContext(Cloud(self.containers))
        self.addCleanup(self.cloud.containers.close)
        self.enterContext(mock.patch("racky.places.package.ENGINE", self.published()))
        self.gcloud = Gcloud(self.cloud)
        self.enterContext(mock.patch("racky.places.base.subprocess.run", self.gcloud))
        self.deployer = self.new_deployer()
        self.said: list[str] = []

    def published(self) -> Path:
        """O que vai em `racky/` no pacote. Aqui quase nada: os contêineres rodam neste mesmo processo, com o motor que está em disco."""
        engine = self.root / "engine"
        engine.mkdir()
        (engine / "__init__.py").write_text("")
        return engine

    def new_deployer(self) -> GcpDeployer:
        """Como noutro dia: nada na memória."""
        made = GcpDeployer(addresses=self.cloud.addresses(), now=self.cloud.now, sleep=self.cloud.sleep)
        self.addCleanup(lambda: [google.close() for google in made._session.googles.values()])
        return made

    def pipeline(self, name: str = "hotel-prices", **changes: Any) -> model.Pipeline:
        """O pipeline de `shop.py`, sempre na mesma pasta: chamar de novo é a pessoa mudando os arquivos."""
        return model.load(shop.folder(self.root / name, **{"name": name, **changes}))

    def plan(self, pipeline: model.Pipeline, current: Deployment | None = None) -> Plan:
        return self.deployer.plan(pipeline, ACCOUNT, current)

    def create(self, pipeline: model.Pipeline, plan: Plan, sign_ins: Mapping[str, Any] = SIGN_INS) -> Deployment:
        return self.deployer.create(pipeline, plan, yes(plan), sign_ins, self.said.append)

    def made(self, pipeline: model.Pipeline | None = None, current: Deployment | None = None) -> Deployment:
        """Planeja, diz sim e cria."""
        pipeline = pipeline or self.pipeline()
        return self.create(pipeline, self.plan(pipeline, current))

    def broken(self, pipeline: model.Pipeline, current: Deployment | None = None) -> Unfinished:
        """O mesmo, quando tem de parar no meio."""
        with self.assertRaises(Unfinished) as stopped:
            self.made(pipeline, current)
        return stopped.exception

    def removed(self, deployment: Deployment, data: bool = True) -> Plan:
        plan = self.deployer.removal(deployment.pipeline, deployment, data)
        self.deployer.remove(plan, deployment, yes(plan), self.said.append)
        return plan

    def everything(self) -> str:
        """Tudo o que a conta guarda, como texto."""
        return json.dumps(self.cloud.picture(), sort_keys=True)


def yes(plan: Plan) -> Approval:
    return Approval(plan.hash, "app", time.time())


def changes(plan: Plan, *, but: str = "keep") -> dict[str, str]:
    """As linhas do plano que mudam alguma coisa."""
    return {f"{item.service} {item.name}": item.change for item in plan.items if item.change != but}


def lines(plan: Plan) -> list[str]:
    return plan.files["commands.txt"].splitlines()
