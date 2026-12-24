"""A AWS para quem cria pipelines: a conta, o plano, criar, pausar, apagar e ler. Quem muda a conta é a `aws` da pessoa, depois do sim."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from racky.model import Pipeline
from racky.places.aws import found, planner
from racky.places.aws.build import Build
from racky.places.aws.clear import Removal
from racky.places.aws.crashes import crashes
from racky.places.aws.session import QUIET, Session
from racky.places.base import Account, Approval, Command, Deployment, NotApproved, Plan, Say, Thing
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

    def plan(self, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
        return planner.plan(self._session, pipeline, account, current)

    def create(self, pipeline: Pipeline, plan: Plan, approval: Approval, secrets: Mapping[str, Mapping[str, Any]], say: Say) -> Deployment:
        """Lança `build.Unfinished` se parar no meio."""
        return Build(self._session.allowed(plan, approval), pipeline, plan, approval.by, secrets, say).run()

    def connect(self, deployment: Deployment) -> Place:
        return self._session.place(deployment)

    def pause(self, deployment: Deployment, on: bool) -> None:
        """Pausado, o motor guarda o que chega e não trabalha. Soltar também religa o que um alarme de gasto tiver fechado."""
        self._session.call(deployment, "brake", {"racky": "pause", "on": on})

    def removal(self, pipeline: str, deployment: Deployment, data: bool) -> Plan:
        return Removal(self._session, pipeline, deployment).plan(data)

    def remove(self, plan: Plan, deployment: Deployment, approval: Approval, say: Say) -> None:
        session = self._session.allowed(plan, approval)
        if plan.does != "remove":
            raise NotApproved("This is not a plan to remove anything.")
        Removal(session, plan.pipeline, deployment).run(plan, say)

    def crashes(self, deployment: Deployment, since: float) -> list[dict[str, Any]]:
        return crashes(self._session.access(deployment.account, deployment.region), deployment, since)
