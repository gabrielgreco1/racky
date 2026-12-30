"""A assinatura da pessoa, pela API de gerência do Azure e com o login dela. Só lê: quem muda alguma coisa é o `az`, depois do sim."""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Container, Iterable, Iterator, Mapping
from typing import Any

from racky.places.azure.ports import Service
from racky.places.azure.sign import MANAGEMENT, Sign
from racky.ports import PlaceError

_RESOURCES = "2021-04-01"
_WEB = "2024-04-01"
_ROLES = "2022-04-01"
_BUDGET = "2023-11-01"
_MODELS = "2024-10-01"
_IDENTITY = "2023-01-31"


class Arm:
    def __init__(self, address: str, sign: Sign, subscription: str):
        self._service = Service("Azure", address, sign)
        self._address = address
        self._home = f"/subscriptions/{subscription}"

    # A assinatura --------------------------------------------------------------------------------------------------------------
    def gives_permissions(self, what: str = "roleAssignments") -> bool:
        """Dono ou administrador de acesso. Quem só colabora cria tudo, menos as permissões que o pipeline precisa. Com `roleDefinitions`,
        se também cria papéis: há um administrador que só dá os que já existem."""
        rules = self._all(f"{self._home}/providers/Microsoft.Authorization/permissions", _ROLES)
        return any(_allows(rule, f"Microsoft.Authorization/{what}/write") for rule in rules)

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

    def groups(self, tag: str, value: str) -> list[dict[str, Any]]:
        """Os grupos de recursos com este rótulo."""
        return list(self._all(f"{self._home}/resourceGroups", _RESOURCES, **{"$filter": f"tagName eq '{tag}' and tagValue eq '{value}'"}))

    def queues(self, storage: str) -> list[str]:
        return [one["name"] for one in self._all(f"{storage}/queueServices/default/queues", "2023-05-01")]

    def foundries(self) -> list[str]:
        """Os recursos onde pode haver um modelo publicado."""
        return [one["id"] for one in self._foundries()]

    def claude(self, model: str, used: str) -> tuple[str, str] | None:
        """(endereço, nome na internet) do recurso do Foundry onde a pessoa publicou este modelo, com o nome dele. O que o pipeline já usa
        vem primeiro. Sem nome próprio na internet, ou fechado para ela, um recurso não atende o pensador."""
        for one in sorted(self._foundries(), key=lambda one: (one["id"].lower() != used.lower(), one["id"])):
            said = one["properties"]
            host = said.get("customSubDomainName") or ""
            if not re.fullmatch(r"[A-Za-z0-9-]{2,64}", host) or said.get("publicNetworkAccess") == "Disabled":
                continue
            for made in self._all(f"{one['id']}/deployments", _MODELS):
                what = made["properties"]
                if made["name"] == model == what["model"]["name"] and what.get("provisioningState") == "Succeeded":
                    return one["id"], host.lower()
        return None

    def _foundries(self) -> Iterator[dict[str, Any]]:
        if not self.off(["Microsoft.CognitiveServices"]):
            yield from self._all(f"{self._home}/providers/Microsoft.CognitiveServices/accounts", _MODELS)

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
        return self._get(budget_id(f"{self._home}/resourceGroups/{group}"), _BUDGET) is not None

    def recorded(self, deployment: str) -> bool:
        return self._get(f"{self._home}/providers/Microsoft.Resources/deployments/{deployment}", _RESOURCES) is not None

    def functions(self, site: str) -> set[str]:
        return {one["name"].rpartition("/")[2] for one in self._all(f"{site}/functions", _WEB)}

    def permissions(self, scope: str) -> list[str]:
        """Os endereços das permissões dadas exatamente em `scope`, sem as que vêm de cima. Nenhuma quando ele já não existe."""
        found = self._all(f"{scope}/providers/Microsoft.Authorization/roleAssignments", _ROLES, **{"$filter": "atScope()"}, unless={404})
        return [one["id"] for one in found if one["properties"]["scope"].lower() == scope.lower()]

    def role(self, id: str) -> bool:
        return self._get(id, _ROLES) is not None

    def principal(self, identity: str) -> str:
        """Quem é esta identidade para as permissões."""
        found = self._get(identity, _IDENTITY)
        if found is None:
            raise PlaceError(f"The identity {identity.rpartition('/')[2]} is not there.")
        return found["properties"]["principalId"]

    # Por dentro ------------------------------------------------------------------------------------------------------------------
    def _get(self, path: str, version: str) -> Any:
        """None quando não existe."""
        found = self._service.ask("GET", path, params={"api-version": version}, unless={404})
        return found.json() if found else None

    def _all(self, path: str, version: str, unless: Container[int] = (), **ask: str) -> Iterator[dict[str, Any]]:
        found = self._service.ask("GET", path, params={"api-version": version, **ask}, unless=unless)
        if found is None:
            return
        page = found.json()
        yield from page["value"]
        while page.get("nextLink"):
            if not page["nextLink"].startswith(f"{self._address}/"):  # o token da pessoa só vai para o Azure
                raise PlaceError("Azure gave an address Racky does not trust.")
            page = self._service.ask("GET", page["nextLink"]).json()
            yield from page["value"]


def budget(group: str) -> str:
    """O endereço completo do orçamento de um grupo, para o `az rest`: o comando próprio do `az` não faz um com aviso por e-mail."""
    return f"{MANAGEMENT.rstrip('/')}{budget_id(group)}?api-version={_BUDGET}"


def budget_id(group: str) -> str:
    return f"{group}/providers/Microsoft.Consumption/budgets/{group.rpartition('/')[2]}"


def grant(id: str) -> str:
    """O endereço completo de uma permissão, ou de um papel, para o `az rest`: ele repete sem erro, e o comando próprio do `az` não."""
    return f"{MANAGEMENT.rstrip('/')}{id}?api-version={_ROLES}"


def _allows(rule: Mapping[str, Any], action: str) -> bool:
    def fits(patterns: Iterable[str]) -> bool:
        return any(fnmatch.fnmatchcase(action.lower(), pattern.lower()) for pattern in patterns)
    return fits(rule["actions"]) and not fits(rule["notActions"])
