"""O Google Cloud para quem cria pipelines: os projetos, o plano, criar, pausar, apagar e ler. Quem muda a conta é o `gcloud` da pessoa, e só
depois do sim."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from racky.engine import hold
from racky.engine.kit import Kit
from racky.model import Pipeline
from racky.places.base import Account, Approval, Command, Deployment, NotApproved, Plan, Say, Thing
from racky.places.gcp import clear, found, planner
from racky.places.gcp.build import Build
from racky.places.gcp.crashes import crashes
from racky.places.gcp.session import GCLOUD, Session
from racky.ports import Place


class GcpDeployer:
    place = "gcp"

    def __init__(self, gcloud: Command | None = None, uv: Command | None = None, *, addresses: Mapping[str, str] | None = None,
                 now: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
        """`uv` prepara os pacotes de `requirements.txt`. `addresses`, `now` e `sleep` só os testes trocam."""
        self._session = Session(gcloud or Command("gcloud", env=GCLOUD), addresses or {}, now, sleep)
        self._uv = uv or Command("uv")

    def accounts(self) -> list[Account]:
        return found.accounts(self._session)

    def found(self, account: Account) -> list[Thing]:
        return found.found(self._session, account)

    def plan(self, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
        return planner.plan(self._session, pipeline, account, current)

    def create(self, pipeline: Pipeline, plan: Plan, approval: Approval, secrets: Mapping[str, Mapping[str, Any]], say: Say) -> Deployment:
        """Lança `build.Unfinished` se parar no meio."""
        session = self._session.allowed(plan, approval)
        if plan.does != "create":
            raise NotApproved("This is not a plan to create anything.")
        return Build(session, self._uv, pipeline, plan, approval.by, say).run(secrets)

    def connect(self, deployment: Deployment) -> Place:
        return self._session.connect(deployment)

    def pause(self, deployment: Deployment, on: bool) -> None:
        """Pausado, o motor guarda o que chega e não trabalha. Os contêineres não são tocados."""
        kit = Kit(self.connect(deployment), self._session.now)
        try:
            hold.pause(kit, "person") if on else hold.unpause(kit)
        finally:
            kit.close()

    def removal(self, pipeline: str, deployment: Deployment, data: bool) -> Plan:
        return clear.plan(self._session, pipeline, deployment, data)

    def remove(self, plan: Plan, deployment: Deployment, approval: Approval, say: Say) -> None:
        session = self._session.allowed(plan, approval)
        if plan.does != "remove":
            raise NotApproved("This is not a plan to remove anything.")
        clear.remove(session, plan, deployment, say)

    def crashes(self, deployment: Deployment, since: float) -> list[dict[str, Any]]:
        return crashes(self._session.google(deployment.account), deployment.names, since)
