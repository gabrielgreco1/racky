"""A AWS para quem cria pipelines: a conta, o plano, criar, pausar, apagar e ler. Quem muda a conta é a `aws` da pessoa, depois do sim."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from racky.engine import hold
from racky.engine.kit import Kit
from racky.model import Pipeline
from racky.places.aws import found, packages, planner
from racky.places.aws.build import Build
from racky.places.aws.clear import Removal
from racky.places.aws.crashes import crashes
from racky.places.aws.session import QUIET, Session
from racky.places.base import Account, Approval, Command, Deployment, Item, NotApproved, Plan, Save, Say, Thing
from racky.ports import Place


class AwsDeployer:
    place = "aws"

    def __init__(self, aws: Command | None = None, *, now: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
        """`now` e `sleep` só os testes trocam."""
        self._session = Session(aws or Command("aws", env=QUIET), now, sleep)

    def accounts(self) -> list[Account]:
        return found.accounts(self._session)

    def found(self, account: Account) -> list[Thing]:
        return found.found(self._session, account)

    def running(self, account: Account) -> list[Deployment]:
        return found.running(self._session, account)

    def content(self, pipeline: Pipeline) -> dict[str, bytes]:
        """O pacote inteiro, como roda lá: é ele que o plano congela e que um conserto publica (`swap.publish`)."""
        return packages.content(pipeline, self._session.aws.ran)

    def plan(self, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
        return planner.plan(self._session, pipeline, account, current, self.content(pipeline))[0]

    def create(self, pipeline: Pipeline, plan: Plan, approval: Approval, secrets: Mapping[str, Mapping[str, Any]], say: Say, save: Save) -> Deployment:
        with self._session.aws.allowed(plan, approval):
            return Build(self._session, pipeline, plan, approval.by, secrets, say, save).run()

    def connect(self, deployment: Deployment) -> Place:
        return self._session.place(deployment)

    def pause(self, deployment: Deployment, on: bool) -> None:
        """Quem para é o motor: o que chega continua entrando e fica guardado."""
        kit = Kit(self.connect(deployment), self._session.now)
        try:
            hold.pause(kit, "person") if on else hold.unpause(kit)
        finally:
            kit.close()

    def removal(self, pipeline: str, deployment: Deployment, data: bool) -> Plan:
        return Removal(self._session, pipeline, deployment).plan(data)

    def remove(self, plan: Plan, deployment: Deployment, approval: Approval, say: Say, save: Save) -> list[Item]:
        with self._session.aws.allowed(plan, approval):
            if plan.does != "remove":
                raise NotApproved("This is not a plan to remove anything.")
            return Removal(self._session, plan.pipeline, deployment).run(plan, say, save)

    def crashes(self, deployment: Deployment, since: float) -> list[dict[str, Any]]:
        return crashes(self._session.access(deployment.account, deployment.region), deployment, since)
