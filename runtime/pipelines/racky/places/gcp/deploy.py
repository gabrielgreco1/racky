"""O Google Cloud para quem cria pipelines: os projetos, o plano, criar, pausar, apagar e ler. Quem muda a conta é o `gcloud` da pessoa, e só
depois do sim."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from racky.engine import hold
from racky.engine.kit import Kit
from racky.model import Pipeline
from racky.places.base import Account, Approval, Command, Deployment, Item, NotApproved, Plan, Save, Say, Thing
from racky.places.gcp import clear, found, packages, planner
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

    def running(self, account: Account) -> list[Deployment]:
        return found.running(self._session, account)

    def content(self, pipeline: Pipeline) -> dict[str, bytes]:
        return packages.content(pipeline, self._uv)

    def plan(self, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
        return planner.plan(self._session, pipeline, self.content(pipeline), account, current)

    def create(self, pipeline: Pipeline, plan: Plan, approval: Approval, secrets: Mapping[str, Mapping[str, Any]], say: Say, save: Save) -> Deployment:
        if plan.does not in ("create", "code"):
            raise NotApproved("This is not a plan to create anything.")
        with self._session.allowed(plan, approval) as session:
            return Build(session, pipeline, self.content(pipeline), plan, approval.by, say, save).run(secrets)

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

    def remove(self, plan: Plan, deployment: Deployment, approval: Approval, say: Say, save: Save) -> list[Item]:
        if plan.does != "remove":
            raise NotApproved("This is not a plan to remove anything.")
        with self._session.allowed(plan, approval) as session:
            return clear.remove(session, plan, deployment, say, save)

    def crashes(self, deployment: Deployment, since: float) -> list[dict[str, Any]]:
        return crashes(self._session.google(deployment.account), deployment.names, since)
