"""O começo de todo teste de `deploy.py`: uma assinatura vazia, o `az` de mentira no PATH, e um relógio que só anda quando alguém espera."""

from __future__ import annotations

import atexit
import copy
import datetime as dt
import functools
import shutil
import subprocess
import tempfile
import time
import types
import unittest
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, ClassVar
from unittest import mock
from zoneinfo import ZoneInfo

from racky import model
from racky.connect import auth
from racky.engine import worker
from racky.places import package
from racky.places.azure import deploy, entry, listing, ports
from racky.places.base import Account, Approval, Deployment, Item, Plan, Unfinished
from tests.fakes.azure import cli, functions, shop
from tests.fakes.azure.account import SUBSCRIPTION
from tests.fakes.azure.cloud import EMAIL, FakeAzure, clients

ACCOUNT = Account("azure", SUBSCRIPTION, "Acme", EMAIL, choice=SUBSCRIPTION)
SECRET = "whsec-9f8e7d6c5b4a"
SECRETS = {"shop-acme": {"provider": "shop", "kind": "key", "account": "Acme", "fields": {"key": "the-shop-key"}, "webhook_secret": SECRET,
                         "signed_in_at": 1_766_000_000}}


def allowed(pipeline: model.Pipeline, secrets: Mapping[str, Mapping[str, Any]] = SECRETS) -> dict[str, Mapping[str, Any]]:
    """O que o app entrega: cada credencial, com os usos que a pessoa permitiu."""
    return {name: functools.reduce(lambda kept, app: auth.allow(kept, pipeline.name, app), listing.connections(pipeline)[name], one)
            for name, one in secrets.items()}


def yes(plan: Plan) -> Approval:
    return Approval(plan.hash, "app", time.time())


@functools.cache
def _engine() -> tempfile.TemporaryDirectory[str]:
    """O motor como estava no primeiro teste: a versão do pacote sai dele, e mudaria no meio se alguém gravasse um arquivo agora."""
    folder = tempfile.TemporaryDirectory(prefix="racky-engine-", ignore_cleanup_errors=True)
    shutil.copytree(package.ENGINE, Path(folder.name, "racky"), ignore=shutil.ignore_patterns("__pycache__", "library", "control"))
    atexit.register(folder.cleanup)
    return folder


class Closed(BaseException):
    """O app fechou, ou o Mac desligou: ninguém trata este erro."""


class Engine:
    """Para criar não é preciso motor: quem responde à conferência é `entry.py`. O de verdade anda em `test_azure_engine.py`."""

    def __init__(self, place: Any, pipeline: model.Pipeline, *_: Any, **__: Any):
        self.place, self.pipeline = place, pipeline

    def work(self, messages: list[Any], deadline: float) -> None:
        """O que o lugar manda no fim: fica anotado."""
        for message in messages:
            self.done.append(dict(message.body))
            self.place.queue.ack(message)

    done: ClassVar[list[dict[str, Any]]] = []


class Case(unittest.TestCase):
    real_engine = False
    _kept: ClassVar[list[Any]] = []

    def setUp(self) -> None:
        self.cloud = self.enterContext(FakeAzure(strict=True))
        self.az = self.enterContext(cli.installed(self.cloud))
        self.enterContext(clients())
        self.enterContext(mock.patch.object(ports.Addresses, "of", self.cloud.addresses_of))
        self.enterContext(mock.patch.object(package, "ENGINE", Path(_engine().name, "racky")))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.host = functions.Host(self.cloud, self.root / "host")
        if self.real_engine:
            self.enterContext(mock.patch.object(worker, "time", types.SimpleNamespace(
                time=self.cloud.now, sleep=self.cloud.pass_time, monotonic=time.monotonic)))
            self.addCleanup(lambda: self.host.close())  # um teste pode trocar o `self.host`
        else:
            self.enterContext(mock.patch.object(entry, "Engine", Engine))
            self.enterContext(mock.patch.object(subprocess, "run", self.az.instead))
            self.enterContext(mock.patch.object(Engine, "done", []))
        self.said: list[str] = []
        self.saved: list[Deployment] = []
        self.deployer = deploy.AzureDeployer(addresses=self.cloud.addresses_of, now=self.cloud.now, sleep=self.sleep)

    def sleep(self, seconds: float) -> None:
        self.cloud.pass_time(seconds)
        self.host.work()

    def until_new_york(self, hour: int) -> None:
        """Até a próxima vez que o relógio de lá marcar esta hora."""
        now = dt.datetime.fromtimestamp(self.cloud.now(), ZoneInfo("America/New_York"))
        then = now.replace(hour=hour, minute=0, second=5, microsecond=0)
        if then <= now:
            then = (then.replace(tzinfo=None) + dt.timedelta(days=1)).replace(tzinfo=ZoneInfo("America/New_York"))
        self.cloud.pass_time(then.timestamp() - now.timestamp())

    def pipeline(self, **changes: Any) -> model.Pipeline:
        return model.load(shop.folder(self.root / "pipeline", **changes))

    def with_new_code(self) -> model.Pipeline:
        """O mesmo pipeline, com uma linha diferente no conector."""
        shop.write(self.root / "pipeline/connectors/shop/connector.py", f"{shop.SHOP_CODE}\n# changed\n")
        return model.load(self.root / "pipeline")

    def plan(self, pipeline: model.Pipeline, current: Deployment | None = None) -> Plan:
        return self.deployer.plan(pipeline, ACCOUNT, current)

    def create(self, pipeline: model.Pipeline | None = None, current: Deployment | None = None,
               secrets: Mapping[str, Mapping[str, Any]] = SECRETS) -> Deployment:
        pipeline = pipeline or self.pipeline()
        return self.follow(pipeline, self.plan(pipeline, current), secrets)

    def follow(self, pipeline: model.Pipeline, plan: Plan, secrets: Mapping[str, Mapping[str, Any]] = SECRETS) -> Deployment:
        """O sim a este plano, e o que vem dele."""
        return self.deployer.create(pipeline, plan, yes(plan), allowed(pipeline, secrets), self.said.append, self.saved.append)

    def remove(self, made: Deployment, data: bool = True) -> list[Item]:
        plan = self.deployer.removal(made.pipeline, made, data)
        return self.deployer.remove(plan, made, yes(plan), self.said.append, self.saved.append)

    def made(self) -> Deployment:
        """Um pipeline já criado, com o `self.az` ainda sem nenhum comando.

        O primeiro teste cria de verdade, os outros recebem uma cópia.
        """
        cloud = self.cloud
        parts = [(vars(where), name) for where, name in (
            (cloud.account, "resources"), (cloud.account, "records"), (cloud.account, "budgets"), (cloud.account, "functions"),
            (cloud.blob, "boxes"), (cloud.table, "rows"), (cloud.vault, "secrets"), (self.az, "packages"))]
        if not Case._kept:
            Case._kept.append(self.create())
            Case._kept.append(copy.deepcopy([where[name] for where, name in parts]))
            for told in (self.az.ran, self.said, self.saved):
                told.clear()
        deployment, contents = Case._kept
        for (where, name), content in zip(parts, copy.deepcopy(contents), strict=True):
            where[name] = content
        return deployment

    def stops(self, pipeline: model.Pipeline, current: Deployment | None = None,
              secrets: Mapping[str, Mapping[str, Any]] = SECRETS) -> Unfinished:
        """Cria esperando que pare no meio."""
        with self.assertRaises(Unfinished) as found:
            self.create(pipeline, current, secrets)
        return found.exception

    def closes(self, at: int, kept: bool, do: Callable[[], Any]) -> bool:
        """Faz e morre na gravação `at` do registro: logo antes dela (o que acabou de acontecer na conta fica sem anotação), ou logo depois, se
        `kept`. O que ficou gravado está em `self.saved`. False: acabou antes."""
        self.saved.clear()

        class Saved(list[Deployment]):
            def append(self, one: Deployment) -> None:
                if len(self) == at and not kept:
                    raise Closed
                super().append(one)
                if len(self) == at + 1 and kept:
                    raise Closed
        self.saved = Saved()
        try:
            do()
        except Closed:
            return True
        finally:
            self.saved = list(self.saved)
        return False

    def left(self) -> tuple[list[str], list[str]]:
        """O que sobrou na assinatura: os grupos e as coisas inteiras, e o que ela guarda fora deles."""
        account = self.cloud.account
        whole = sorted(one["name"] for id, one in account.resources.items() if id.count("/") <= 8)
        return whole, [*account.records, *account.buried, *account.budgets]

    def changes(self, plan: Plan) -> dict[str, list[str]]:
        """O que muda, por tipo de mudança: {"create": ["Storage account racky..."]}. O que fica como está não entra."""
        found: dict[str, list[str]] = {}
        for item in plan.items:
            if item.change != "keep":
                found.setdefault(item.change, []).append(f"{item.service} {item.name}")
        return found
