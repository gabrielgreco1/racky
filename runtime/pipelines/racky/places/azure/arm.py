"""A assinatura da pessoa, pela API de gerência do Azure e com o login dela. Só lê: quem muda alguma coisa é o `az`, depois do sim."""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from racky.places.azure.ports import Service
from racky.places.azure.sign import MANAGEMENT, Sign
from racky.ports import PlaceError

_RESOURCES = "2021-04-01"
_WEB = "2024-04-01"
_ROLES = "2022-04-01"
_BUDGET = "2023-11-01"


class Arm:
    def __init__(self, address: str, sign: Sign, subscription: str):
        self._service = Service("Azure", address, sign)
        self._address = address
        self._home = f"/subscriptions/{subscription}"

    # A assinatura --------------------------------------------------------------------------------------------------------------
    def gives_permissions(self) -> bool:
        """Dono ou administrador de acesso. Quem só colabora cria tudo, menos as permissões que o pipeline precisa."""
        rules = self._all(f"{self._home}/providers/Microsoft.Authorization/permissions", _ROLES)
        return any(_allows(rule, "Microsoft.Authorization/roleAssignments/write") for rule in rules)

    def regions(self) -> set[str]:
        """Onde existe o plano Flex Consumption."""
        found = self._all(f"{self._home}/providers/Microsoft.Web/geoRegions", _WEB, sku="FlexConsumption")
        return {one["name"].lower().replace(" ", "") for one in found}

    def off(self, services: Iterable[str]) -> list[str]:
        """Dos serviços pedidos, os que a assinatura ainda não ligou."""
        return [name for name in services if self._get(f"{self._home}/providers/{name}", _RESOURCES)["registrationState"] != "Registered"]

    def resources(self, *types: str) -> Iterator[dict[str, Any]]:
        wanted = " or ".join(f"resourceType eq '{one}'" for one in types)
        yield from self._all(f"{self._home}/resources", _RESOURCES, **{"$filter": wanted})

    def queues(self, storage: str) -> list[str]:
        return [one["name"] for one in self._all(f"{storage}/queueServices/default/queues", "2023-05-01")]

    # Um pipeline ----------------------------------------------------------------------------------------------------------------
    def group(self, name: str) -> dict[str, Any] | None:
        return self._get(f"{self._home}/resourceGroups/{name}", _RESOURCES)

    def inside(self, group: str) -> list[dict[str, Any]]:
        """O que há no grupo, um nível só: containers, filas e tabelas são do armazenamento e não aparecem."""
        return list(self._all(f"{self._home}/resourceGroups/{group}/resources", _RESOURCES))

    def deleted_vault(self, name: str, region: str) -> bool:
        """Cofre apagado fica uma semana guardado, e o nome dele preso."""
        return self._get(f"{self._home}/providers/Microsoft.KeyVault/locations/{region}/deletedVaults/{name}", "2023-07-01") is not None

    def budget(self, group: str) -> bool:
        return self._get(_budget(f"{self._home}/resourceGroups/{group}"), _BUDGET) is not None

    def recorded(self, deployment: str) -> bool:
        return self._get(f"{self._home}/providers/Microsoft.Resources/deployments/{deployment}", _RESOURCES) is not None

    def exists(self, id: str) -> bool:
        """Pela lista do grupo: ela não pede a versão da API de cada serviço."""
        return any(one["id"].lower() == id.lower() for one in self.inside(id.split("/")[4]))

    def running(self, site: str) -> bool:
        found = self._get(site, _WEB)
        return found is not None and found["properties"]["state"] == "Running"

    def functions(self, site: str) -> set[str]:
        return {one["name"].rpartition("/")[2] for one in self._all(f"{site}/functions", _WEB)}

    def permissions(self, scope: str) -> list[str]:
        """Os endereços das permissões dadas exatamente em `scope`, sem as que vêm de cima."""
        found = self._all(f"{scope}/providers/Microsoft.Authorization/roleAssignments", _ROLES, **{"$filter": "atScope()"})
        return [one["id"] for one in found if one["properties"]["scope"].lower() == scope.lower()]

    # Por dentro ------------------------------------------------------------------------------------------------------------------
    def _get(self, path: str, version: str) -> Any:
        """None quando não existe."""
        found = self._service.ask("GET", path, params={"api-version": version}, unless={404})
        return found.json() if found else None

    def _all(self, path: str, version: str, **ask: str) -> Iterator[dict[str, Any]]:
        page = self._service.ask("GET", path, params={"api-version": version, **ask}).json()
        yield from page["value"]
        while page.get("nextLink"):
            if not page["nextLink"].startswith(f"{self._address}/"):  # o token da pessoa só vai para o Azure
                raise PlaceError("Azure gave an address Racky does not trust.")
            page = self._service.ask("GET", page["nextLink"]).json()
            yield from page["value"]


def budget(group: str) -> str:
    """O endereço completo do orçamento de um grupo, para o `az rest`: o comando próprio do `az` não faz um com aviso por e-mail."""
    return f"{MANAGEMENT.rstrip('/')}{_budget(group)}?api-version={_BUDGET}"


def _budget(group: str) -> str:
    return f"{group}/providers/Microsoft.Consumption/budgets/{group.rpartition('/')[2]}"


def _allows(rule: Mapping[str, Any], action: str) -> bool:
    def fits(patterns: Iterable[str]) -> bool:
        return any(fnmatch.fnmatchcase(action.lower(), pattern.lower()) for pattern in patterns)
    return fits(rule["actions"]) and not fits(rule["notActions"])
