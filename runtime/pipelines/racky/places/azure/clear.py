"""Apaga um pipeline: com os dados, o grupo inteiro; sem eles, tudo menos o armazenamento.

Só sai o que tem o nosso rótulo. O que tem o rótulo e não está no registro aparece na lista como "Found, made by Racky". Se há mais alguma
coisa no grupo, ele fica, e as nossas saem uma a uma. No fim, quem diz o que sobrou é a conta, lida de novo.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import tempfile
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from racky import model
from racky.engine.opening import GOODBYE, closing
from racky.places.azure import fix
from racky.places.azure.arm import Arm, budget, budget_id, grant
from racky.places.azure.names import RECORD, address
from racky.places.azure.names import deployment as record_of
from racky.places.azure.ports import NoPermission
from racky.places.azure.session import Session, reason
from racky.places.base import Deployment, Item, Plan, Save, Say, SignInNeeded, Unfinished
from racky.ports import Place, PlaceError

MANAGED, PIPELINE = "racky-managed", "racky-pipeline"
_STORAGE, _VAULT = "microsoft.storage/storageaccounts", "microsoft.keyvault/vaults"
# Na ordem de apagar: quem usa sai antes de quem é usado.
_KINDS = {
    "microsoft.web/sites": ("azure_functions", "Function App", "Racky takes its address out of each app first, then it stops answering"),
    "microsoft.web/serverfarms": ("azure_functions", "Functions plan", "Goes with the app"),
    "microsoft.app/jobs": ("azure_container_apps", "Container job", "Stops, even in the middle of a step"),
    "microsoft.app/managedenvironments": ("azure_container_apps", "Container environment", "Goes with the job"),
    "microsoft.insights/components": ("azure_monitor", "Monitoring", "Goes with the app"),
    "microsoft.operationalinsights/workspaces": ("azure_logs", "Log store", "Azure keeps a free copy for 14 days, then erases it"),
    _VAULT: ("azure_keyvault", "Key Vault", "The sign-ins are erased for good"),
    "microsoft.managedidentity/userassignedidentities": ("azure_identity", "Identity", "Loses every permission it had"),
    _STORAGE: ("azure_storage", "Storage account", "Every file, the queue and the state are erased for good"),
}
_ALERTS = {"microsoft.alertsmanagement/smartdetectoralertrules", "microsoft.insights/actiongroups"}  # o Azure cria sozinho com o Monitoring


def ours(resource: Mapping[str, Any], pipeline: str) -> bool:
    tags = resource.get("tags") or {}
    return tags.get(MANAGED) == "true" and tags.get(PIPELINE) == pipeline


def plan(session: Session, pipeline: str, deployment: Deployment, data: bool) -> Plan:
    arm, names, region = session.arm(deployment.account.id), deployment.names, deployment.region
    group = arm.group(names["group"])
    if group and not ours(group, pipeline):
        raise PlaceError(f"Racky did not create the resource group {names['group']}, so it will not touch it.")
    mine, alerts, others = _split(arm, pipeline, names["group"]) if group else ([], [], [])
    known = {thing["id"].lower() for thing in deployment.things}
    files = address(deployment.account.id, names, "storage").lower()  # a das filas do conserto não guarda dado
    goes = [one for one in mine if data or one["id"].lower() != files]
    whole = bool(group) and goes == mine and not others
    held, watched = arm.deleted_vault(names["vault"], region), bool(group) and arm.budget(names["group"])
    record = record_of(pipeline, region)
    recorded = arm.recorded(record)
    fixing = fix.look(arm, deployment.account.id, pipeline, False, names, {one["id"].lower() for one in mine})
    items = [_item(one, one in goes, one["id"].lower() in known, one["id"].lower() == files) for one in mine]
    if held:
        items.append(Item("azure_keyvault", "Deleted Key Vault", names["vault"], "The sign-ins in it are erased for good", change="delete"))
    if watched:
        items.append(Item("azure_monitor", "Budget", names["group"], "No more e-mails about what it costs", change="delete"))
    items += [Item("azure_identity", "Permission" if "/roleAssignments/" in id else "Role", fix.called(id),
                   "Of the fix with the Mac closed", change="delete") for id in fix.leaving({**fixing.gone, "ids": ()})]
    text = f"Azure made it by itself. {'Goes with the group' if whole else 'It is free, and stays'}"
    items += [Item("azure_monitor", "Alert", one["name"], text, change="delete" if whole else "keep") for one in alerts]
    if group:
        text = ("Goes with everything in it" if whole else "Stays, with the storage account" if not others else
                f"Stays: {others[0]['name']} is there too, and Racky did not create it")
        items.append(Item("azure", "Resource group", names["group"], text, change="delete" if whole else "keep"))
    if recorded:
        items.append(Item("azure", "Deployment record", record, "The note Azure kept of how all this was created", change="delete"))
    vault = held or any(_kind(one) == _VAULT for one in goes)
    warnings = [f"{what} erased for good. This cannot be undone." for what, lost in (
        ("Every file, the queue and the state are", any(one["id"].lower() == files for one in goes)), ("The sign-ins are", vault)) if lost]
    facts = {"data": data, "whole": whole, "ids": [one["id"] for one in goes], "vault": vault, "budget": watched and not whole, "record": recorded,
             "unfix": {name: fixing.gone.get(name) or [] for name in ("grants", "role")},
             "person": dataclasses.asdict(session.person(deployment.account))}
    cost = "Nothing after this" if goes == mine else "A few cents a month for the storage account"
    return Plan("azure", pipeline, deployment.account, region, deployment.version, tuple(items), cost, tuple(warnings), does="remove", facts=facts,
                code=deployment.code)


def remove(session: Session, plan: Plan, deployment: Deployment, say: Say, save: Save) -> list[Item]:
    removal = _Removal(session, plan, deployment, say, save)
    try:
        return removal.run()
    except SignInNeeded:
        raise
    except PlaceError as error:
        raise Unfinished(f"{reason(error)} What was not removed yet is still in your account. Remove the pipeline again to go on.",
                         removal.deployment) from error


class _Removal:
    def __init__(self, session: Session, plan: Plan, deployment: Deployment, say: Say, save: Save):
        self._session, self._plan, self._say, self._save = session, plan, say, save
        self._names, self._region, self._account = deployment.names, deployment.region, deployment.account.id
        self._arm = session.arm(self._account)
        self.deployment = dataclasses.replace(deployment, state="removing")  # o registro, sempre com o que ainda falta

    def run(self) -> list[Item]:
        self._save(self.deployment)
        left = self._goodbye()
        self._unfix()
        if self._plan.facts["whole"]:
            self._group()
        else:
            self._one_by_one()
        if self._plan.facts["vault"] and self._arm.deleted_vault(self._names["vault"], self._region):
            self._say("Erasing the sign-ins for good")
            self._change("keyvault", "purge", "--name", self._names["vault"], "--location", self._region)
        record = record_of(self._plan.pipeline, self._region)
        if self._plan.facts["record"] and self._arm.recorded(record):
            self._change("deployment", "sub", "delete", "--name", record)
        self._gone(f"/subscriptions/{self._account}/providers/Microsoft.Resources/deployments/{record}")
        if not self._plan.facts["data"] and address(self._account, self._names, "storage").lower() in self._inside():
            with contextlib.suppress(NoPermission):  # quem só apaga pode não abrir os dados
                note = json.dumps(dataclasses.asdict(self.deployment)).encode()
                self._session.connect(self.deployment).files.put(RECORD, note, type="application/json")
        still = plan(self._session, self._plan.pipeline, self.deployment, self._plan.facts["data"]).items
        return [*left, *(dataclasses.replace(item, detail="Still in your account") if item.change == "delete" else item for item in still)]

    # Despedir -------------------------------------------------------------------------------------------------------------------
    def _goodbye(self) -> list[Item]:
        """Tira o endereço de cada app enquanto ainda há quem faça isso: a credencial está lá, e não neste Mac. Devolve os que ficaram, e eles
        ficam também no registro: se apagar parar no meio, a próxima vez fala deles de novo."""
        opened = [thing for thing in self.deployment.things if thing["kind"] == "address"]
        if not opened:
            return []
        try:
            found = self._unhook(self._session.connect(self.deployment))
        except SignInNeeded:
            raise
        except (PlaceError, ValueError, OSError, zipfile.BadZipFile, model.Invalid) as error:  # apagar não espera: a pessoa tira ela mesma
            self._say(f"Racky could not see which apps still have the address: {error}")
            text = "The app that sends here may still have this address. Take it out there."
            found = {thing["name"]: Item("webhook", "Web address", f"/in/{thing['name']}", text, "delete", public=True) for thing in opened}
        gone = [thing for thing in opened if thing["name"] not in found]
        self.deployment = dataclasses.replace(self.deployment, things=tuple(one for one in self.deployment.things if one not in gone))
        self._save(self.deployment)
        return list(found.values())

    def _unhook(self, place: Place) -> dict[str, Item]:
        pipeline, version = _published(place)
        apps = {node.id: pipeline.connectors[node.connector or ""] for node in pipeline.of("source") if node.webhook}

        def there() -> dict[str, bool]:
            """As fontes cujo endereço ainda está no app, e se foi o Racky que pôs."""
            papers = {id: place.secrets.get(f"webhook-{id}") or {} for id in apps}
            return {id: bool(paper.get("registered")) for id, paper in papers.items()
                    if paper.get("registered") or paper.get("address") and (apps[id].receives or {}).get("register") != "api"}
        left = there()
        if any(left.values()) and address(self._account, self._names, "app").lower() in self._inside():
            self._say(f"Taking the address out of each app. This takes up to {GOODBYE} seconds")
            until = self._session.now() + GOODBYE
            place.queue.send(closing(pipeline, version))
            while any(left.values()) and self._session.now() < until:
                self._session.sleep(3)
                left = there()
        texts = {True: "It still sends events here. Take the address out there", False: "You pasted this address there. Take it out"}
        where = {id: (apps[id].receives or {}).get("where") for id in left}
        return {id: Item(apps[id].logo, apps[id].title, f"/in/{id}", texts[ours] + (f": {where[id]}" if where[id] else "."), "delete", public=True)
                for id, ours in left.items()}

    # Apagar o que não fica no grupo ----------------------------------------------------------------------------------------------
    def _unfix(self) -> None:
        """As permissões e o papel do conserto com o Mac fechado, enquanto ainda dá para achar de quem são."""
        gone = self._plan.facts["unfix"]
        there = [id for id in gone["grants"] if id in self._arm.permissions(id.partition("/providers/Microsoft.Authorization/")[0])]
        if there or gone["role"]:
            self._say("Taking back the permissions of the fix with the Mac closed")
        if there:
            self._change("role", "assignment", "delete", "--ids", *there)
        if gone["role"] and self._arm.role(gone["role"]):
            self._change("rest", "--method", "delete", "--url", grant(gone["role"]))
        for id in gone["grants"]:
            self._gone(id)

    # Apagar ---------------------------------------------------------------------------------------------------------------------
    def _group(self) -> None:
        name = self._names["group"]
        if self._arm.group(name) is None:
            return self._gone(address(self._account, self._names, "group"))
        seen = {id.lower() for id in self._plan.facts["ids"]}
        new = [one for id, one in self._inside().items() if id not in seen and _kind(one) not in _ALERTS]
        if new:  # chegou depois do plano que a pessoa leu
            raise PlaceError(f"{new[0]['name']} is new in the group {name}, and it was not on the list.")
        self._say(f"Deleting the resource group {name}. This takes a few minutes")
        self._change("group", "delete", "--name", name, "--yes")
        self._gone(address(self._account, self._names, "group"))

    def _one_by_one(self) -> None:
        for id in self._plan.facts["ids"]:
            # O Azure apaga o plano sozinho, junto com o app. E o rótulo pode ter saído depois do sim: aí não é mais nosso.
            one = self._inside().get(id.lower())
            if one and ours(one, self._plan.pipeline):
                self._say(f"Deleting {id.rpartition('/')[2]}")
                self._change("resource", "delete", "--ids", id)
            self._gone(id)
        if self._plan.facts["budget"] and self._arm.budget(self._names["group"]):
            self._change("rest", "--method", "delete", "--url", budget(address(self._account, self._names, "group")))
        self._gone(budget_id(address(self._account, self._names, "group")))

    def _inside(self) -> dict[str, dict[str, Any]]:
        name = self._names["group"]
        return {one["id"].lower(): one for one in self._arm.inside(name)} if self._arm.group(name) else {}

    def _gone(self, id: str) -> None:
        """Sai do registro com tudo o que ficava dentro."""
        kept = tuple(one for one in self.deployment.things if not f"{one['id']}/".lower().startswith(f"{id}/".lower()))
        self.deployment = dataclasses.replace(self.deployment, things=kept)
        self._save(self.deployment)

    def _change(self, *arguments: str) -> None:
        self._session.run(*arguments, account=self._account, changes=True, timeout=3600)


def _published(place: Place) -> tuple[model.Pipeline, str]:
    """O pipeline que está rodando e a versão dele, pela cópia que fica com os dados: a pasta deste Mac pode já ser outra."""
    running = place.state.get("meta", "code")
    version = running.data["version"] if running else ""
    code = place.files.get(f"code/{version}.zip")
    if code is None:
        raise ValueError("The code of this pipeline is not there any more.")
    with tempfile.TemporaryDirectory(prefix="racky-") as folder, zipfile.ZipFile(io.BytesIO(code)) as archive:
        archive.extractall(folder, [name for name in archive.namelist() if name.startswith("pipeline/")])
        return model.load(Path(folder, "pipeline")), version


def _split(arm: Arm, pipeline: str, group: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """O que há no grupo: o nosso, na ordem de apagar, o que o Azure fez sozinho, e o que não é nosso."""
    there, order = arm.inside(group), list(_KINDS)
    mine = [one for one in there if ours(one, pipeline)]
    alerts = [one for one in there if _kind(one) in _ALERTS and one not in mine]
    others = [one for one in there if one not in mine and one not in alerts]
    return sorted(mine, key=lambda one: order.index(_kind(one)) if _kind(one) in order else -1), alerts, others


def _kind(resource: Mapping[str, Any]) -> str:
    return resource["type"].lower()


def _item(resource: Mapping[str, Any], goes: bool, known: bool, data: bool) -> Item:
    logo, service, text = _KINDS.get(_kind(resource), ("azure", resource["type"], "Erased for good"))
    if _kind(resource) == _STORAGE and not data:
        text = "Only held the orders of the fix with the Mac closed"
    text = text if goes else "Stays, with the files, the queue and the state"
    return Item(logo, service, resource["name"], text if known else f"Found, made by Racky. {text}",
                change="delete" if goes else "keep", keeps=data)
