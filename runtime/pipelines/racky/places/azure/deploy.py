"""O Azure para quem cria pipelines: a conta, o plano, criar, pausar, apagar e ler. Quem muda a conta é o `az` da pessoa, depois do sim."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from racky.engine import hold
from racky.engine.kit import Kit
from racky.model import Pipeline
from racky.places import package
from racky.places.azure import brake, clear, planner, ports, sign
from racky.places.azure.build import Build
from racky.places.azure.crashes import crashes
from racky.places.azure.names import address
from racky.places.azure.session import Session
from racky.places.base import Account, Approval, Command, Deployment, NotApproved, Plan, Say, SignInNeeded, Thing
from racky.ports import Place

_SQL, _POSTGRES = "Microsoft.Sql/servers/databases", "Microsoft.DBforPostgreSQL/flexibleServers"
_STORAGE = "Microsoft.Storage/storageAccounts"
_EXPIRED = "Sign in to Azure again."


class AzureDeployer:
    place = "azure"

    def __init__(self, az: Command | None = None, *, addresses: Callable[[str, str], ports.Addresses] = ports.Addresses.of,
                 now: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
        """`addresses`, `now` e `sleep` só os testes trocam."""
        self._session = Session(az or Command("az", env=sign.AZ), addresses, now, sleep)

    def accounts(self) -> list[Account]:
        said = sign.ask_az(self._session.az, "account", "list", "--all")  # sem `--all` ele esconde a assinatura vencida, e ninguém entende
        if not said:
            raise SignInNeeded("Sign in to Azure.", [self._session.az.program, "login"])
        homes: dict[str, sign.Signer] = {}
        for one in said:  # um token serve para todas as assinaturas do mesmo diretório, e pedir um leva um segundo
            self._session.signers[one["id"]] = homes.setdefault(one["tenantId"], self._session.signer(one["id"]))
        found = [Account("azure", one["id"], one["name"], one["user"]["name"], choice=one["id"], problem=self._problem(one))
                 for one in said]
        if all(one.problem == _EXPIRED for one in found):
            raise SignInNeeded(_EXPIRED, [self._session.az.program, "login"])
        return found

    def _problem(self, said: Mapping[str, Any]) -> str:
        if said["cloudName"] != "AzureCloud":
            return "Racky works with the public Azure only."
        if said["state"] != "Enabled":
            return f"Azure says this subscription is {said['state'].lower()}. Look at it in portal.azure.com."
        try:
            allowed = self._session.arm(said["id"]).gives_permissions()
        except SignInNeeded:
            return _EXPIRED
        return "" if allowed else "You cannot give permissions here. Ask for the Owner role on this subscription."

    def found(self, account: Account) -> list[Thing]:
        arm, found = self._session.arm(account.id), []
        for one in arm.resources(_SQL, _POSTGRES, _STORAGE):
            if (one.get("tags") or {}).get(clear.MANAGED) == "true":
                continue  # é de um pipeline nosso
            found += _things(one)
            if one["type"].lower() == _STORAGE.lower() and one["kind"].startswith("Storage") and one["sku"]["tier"] == "Standard":
                found += [Thing("azure_queue", name, f"Queue in {one['name']}", "azure_queue", {"account": one["name"], "queue": name})
                          for name in arm.queues(one["id"])]
        return found

    def plan(self, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
        return planner.plan(self._session, pipeline, account, current)

    def create(self, pipeline: Pipeline, plan: Plan, approval: Approval, secrets: Mapping[str, Mapping[str, Any]], say: Say) -> Deployment:
        """Lança `build.Unfinished` se parar no meio."""
        session = self._session.allowed(plan, approval)
        if plan.does != "create" or package.version(planner.content(pipeline)) != plan.version:
            raise NotApproved("The code changed after this plan was made. Review it again.")
        return Build(session, pipeline, plan, approval.by, secrets, say).run()

    def connect(self, deployment: Deployment) -> Place:
        return self._session.connect(deployment)

    def pause(self, deployment: Deployment, on: bool) -> None:
        """Pausado, o motor guarda o que chega e não trabalha. Soltar também religa o app, se foi o freio de gasto que o desligou."""
        kit = Kit(self.connect(deployment), self._session.now)
        try:
            if on:
                hold.pause(kit, "person")
            else:
                brake.release(kit.state, self._session.now())
                self._start(deployment)
                hold.unpause(kit)
        finally:
            kit.close()

    def _start(self, deployment: Deployment) -> None:
        account = deployment.account.id
        if not self._session.arm(account).running(address(account, deployment.names, "app")):
            self._session.site(deployment).start()

    def removal(self, pipeline: str, deployment: Deployment, data: bool) -> Plan:
        return clear.plan(self._session.arm(deployment.account.id), pipeline, deployment, data)

    def remove(self, plan: Plan, deployment: Deployment, approval: Approval, say: Say) -> None:
        session = self._session.allowed(plan, approval)
        if plan.does != "remove":
            raise NotApproved("This is not a plan to remove anything.")
        clear.remove(session, plan, deployment, say)

    def crashes(self, deployment: Deployment, since: float) -> list[dict[str, Any]]:
        return crashes(self._session, deployment, since)


def _things(one: Mapping[str, Any]) -> list[Thing]:
    kind, name = one["type"].lower(), one["name"]
    if kind == _STORAGE.lower():
        return [Thing("azure_storage", name, "Storage account", "azure_blob", {"account": name})]
    if kind == _POSTGRES.lower():
        return [Thing("azure_postgres", name, "Azure Database for PostgreSQL", "postgres", {"host": f"{name}.postgres.database.azure.com"})]
    server, _, database = name.partition("/")
    if database == "master":  # do próprio servidor
        return []
    where = {"host": f"{server}.database.windows.net", "database": database}
    return [Thing("azure_sql", database, f"Azure SQL on {server}", "azure_sql", where)]
