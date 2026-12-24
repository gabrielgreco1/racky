"""Apaga um pipeline: com os dados, o grupo inteiro; sem eles, tudo menos o armazenamento.

Só sai o que tem o nosso rótulo e está no registro do pipeline. Se há mais alguma coisa no grupo, ele fica, e as nossas saem uma a uma.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from racky.places.azure.arm import Arm, budget
from racky.places.azure.names import address
from racky.places.azure.names import deployment as record_of
from racky.places.azure.session import Session, reason
from racky.places.base import Deployment, Item, Plan, Say, SignInNeeded
from racky.ports import PlaceError

MANAGED, PIPELINE = "racky-managed", "racky-pipeline"
_STORAGE, _VAULT = "microsoft.storage/storageaccounts", "microsoft.keyvault/vaults"
# Na ordem de apagar: quem usa sai antes de quem é usado.
_KINDS = {
    "microsoft.web/sites": ("azure_functions", "Function App", "Its address stops answering"),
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


def plan(arm: Arm, pipeline: str, deployment: Deployment, data: bool) -> Plan:
    names, region = deployment.names, deployment.region
    group = arm.group(names["group"])
    if group and not ours(group, pipeline):
        raise PlaceError(f"Racky did not create the resource group {names['group']}, so it will not touch it.")
    mine, alerts, others = _split(arm, pipeline, names) if group else ([], [], [])
    goes = [one for one in mine if data or _kind(one) != _STORAGE]
    whole = bool(group) and goes == mine and not others
    held, watched = arm.deleted_vault(names["vault"], region), bool(group) and arm.budget(names["group"])
    items = [_item(one, one in goes) for one in mine]
    if held:
        items.append(Item("azure_keyvault", "Deleted Key Vault", names["vault"], "The sign-ins in it are erased for good", change="delete"))
    if watched:
        items.append(Item("azure_monitor", "Budget", names["group"], "No more e-mails about what it costs", change="delete"))
    text = f"Azure made it by itself. {'Goes with the group' if whole else 'It is free, and stays'}"
    items += [Item("azure_monitor", "Alert", one["name"], text, change="delete" if whole else "keep") for one in alerts]
    if group:
        text = ("Goes with everything in it" if whole else "Stays, with the storage account" if not others else
                f"Stays: {others[0]['name']} is there too, and Racky did not create it")
        items.append(Item("azure", "Resource group", names["group"], text, change="delete" if whole else "keep"))
    facts = {"whole": whole, "ids": [one["id"] for one in goes], "vault": held or any(_kind(one) == _VAULT for one in goes),
             "budget": watched and not whole}
    cost = "Nothing after this" if goes == mine else "A few cents a month for the storage account"
    return Plan("azure", pipeline, deployment.account, region, deployment.version, tuple(items), cost, does="remove", facts=facts)


def remove(session: Session, plan: Plan, deployment: Deployment, say: Say) -> None:
    try:
        _Removal(session, plan, deployment, say).run()
    except SignInNeeded:
        raise
    except PlaceError as error:
        raise PlaceError(f"{reason(error)} What was not removed yet is still in your account. Remove the pipeline again to go on."
                         ) from error


class _Removal:
    def __init__(self, session: Session, plan: Plan, deployment: Deployment, say: Say):
        self._session, self._plan, self._say = session, plan, say
        self._names, self._region, self._account = deployment.names, deployment.region, deployment.account.id
        self._arm = session.arm(self._account)

    def run(self) -> None:
        if self._plan.facts["whole"]:
            self._group()
        else:
            self._one_by_one()
        if self._plan.facts["vault"] and self._arm.deleted_vault(self._names["vault"], self._region):
            self._say("Erasing the sign-ins for good")
            self._change("keyvault", "purge", "--name", self._names["vault"], "--location", self._region)
        record = record_of(self._plan.pipeline, self._region)
        if self._arm.recorded(record):
            self._change("deployment", "sub", "delete", "--name", record)

    def _group(self) -> None:
        name = self._names["group"]
        if self._arm.group(name) is None:
            return
        _, _, others = _split(self._arm, self._plan.pipeline, self._names)
        if others:  # chegou depois do plano que a pessoa leu
            raise PlaceError(f"{others[0]['name']} is new in the group {name}, and Racky did not create it.")
        self._say(f"Deleting the resource group {name}. This takes a few minutes")
        self._change("group", "delete", "--name", name, "--yes")

    def _one_by_one(self) -> None:
        for id in self._plan.facts["ids"]:
            if self._arm.exists(id):  # o Azure apaga o plano sozinho, junto com o app
                self._say(f"Deleting {id.rpartition('/')[2]}")
                self._change("resource", "delete", "--ids", id)
        if self._plan.facts["budget"] and self._arm.budget(self._names["group"]):
            self._change("rest", "--method", "delete", "--url", budget(address(self._account, self._names, "group")))

    def _change(self, *arguments: str) -> None:
        self._session.run(*arguments, account=self._account, changes=True, timeout=3600)


def _split(arm: Arm, pipeline: str, names: Mapping[str, str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """O que há no grupo: o nosso, na ordem de apagar, o que o Azure fez sozinho, e o que não é nosso."""
    there = arm.inside(names["group"])
    order = list(_KINDS)
    mine = [one for one in there if _kind(one) in order and ours(one, pipeline) and one["name"] in names.values()]
    alerts = [one for one in there if _kind(one) in _ALERTS]
    others = [one for one in there if one not in mine and one not in alerts]
    return sorted(mine, key=lambda one: order.index(_kind(one))), alerts, others


def _kind(resource: Mapping[str, Any]) -> str:
    return resource["type"].lower()


def _item(resource: Mapping[str, Any], goes: bool) -> Item:
    logo, service, text = _KINDS[_kind(resource)]
    return Item(logo, service, resource["name"], text if goes else "Stays, with the files, the queue and the state",
                change="delete" if goes else "keep", keeps=_kind(resource) == _STORAGE)
