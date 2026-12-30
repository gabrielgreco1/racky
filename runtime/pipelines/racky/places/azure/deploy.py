"""O Azure para quem cria pipelines: a conta, o plano, criar, pausar, apagar e ler. Quem muda a conta é o `az` da pessoa, depois do sim."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import time
from collections.abc import Callable, Mapping
from typing import Any

from racky.engine import hold
from racky.engine.kit import Kit
from racky.model import Pipeline
from racky.places import package
from racky.places.azure import clear, names, planner, ports, sign
from racky.places.azure.build import Build
from racky.places.azure.crashes import crashes
from racky.places.azure.session import Session
from racky.places.base import Account, Approval, Command, Deployment, Item, NotApproved, Plan, Save, Say, SignInNeeded, Thing
from racky.ports import Place, Unavailable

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

    def running(self, account: Account) -> list[Deployment]:
        found = self._session.arm(account.id).groups(clear.MANAGED, "true")
        return [self._known(account, one) for one in found if one["name"] == f"racky-{one['tags'].get(clear.PIPELINE)}"]

    def _known(self, account: Account, group: Mapping[str, Any]) -> Deployment:
        """Pela cópia do registro que fica com os dados. Quem não pode abrir os dados, ou achou uma criação que parou no começo, vê só o que a
        lista do grupo diz: dá para apagar, e para planejar de novo."""
        pipeline = group["tags"][clear.PIPELINE]
        there = {one["id"].lower() for one in self._session.arm(account.id).inside(group["name"])} | {group["id"].lower()}
        every = names.names(account.id, pipeline) | names.fix(account.id, pipeline)
        have = {what: name for what, name in every.items() if names.address(account.id, every, what).lower() in there}
        known = Deployment("azure", pipeline, account, group["location"], "", 0.0, state="creating",
                           names={what: name for what, name in every.items() if what in have or what not in (*names.HEAVY, *names.FIX)},
                           things=tuple(names.things(account.id, pipeline, have)))
        copy = None
        if "storage" in have:
            with contextlib.suppress(ports.NoPermission, Unavailable):
                copy = self.connect(known).files.get(names.RECORD)
        if copy:
            said = json.loads(copy)
            known = Deployment(**{**said, "account": account, "things": tuple(said["things"])})
        return known if "app" in have else dataclasses.replace(known, state="removing" if copy else "creating")

    def content(self, pipeline: Pipeline) -> dict[str, bytes]:
        return planner.content(pipeline)

    def plan(self, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
        return planner.plan(self._session, pipeline, account, current)

    def create(self, pipeline: Pipeline, plan: Plan, approval: Approval, secrets: Mapping[str, Mapping[str, Any]], say: Say, save: Save
               ) -> Deployment:
        content = self.content(pipeline)
        if plan.does == "remove" or package.digest(content) != plan.code:
            raise NotApproved("The code changed after this plan was made. Review it again.")
        with self._session.allowed(plan, approval) as session:
            return Build(session, pipeline, plan, content, approval.by, secrets, say, save).run()

    def connect(self, deployment: Deployment) -> Place:
        return self._session.connect(deployment)

    def pause(self, deployment: Deployment, on: bool) -> None:
        """Pausado, o motor guarda o que chega e não trabalha. O endereço continua dizendo que recebeu."""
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
