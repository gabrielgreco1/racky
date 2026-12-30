"""A assinatura de mentira: o que existe nela, e o que o molde criaria ou mudaria.

Os recursos do molde vêm de `snapshots/`, resolvidos pelo Bicep oficial (`tests/live/test_azure_bicep.py`). O que só se sabe na hora de
criar, como o endereço do app, ganha aqui um valor inventado.
"""

from __future__ import annotations

import copy
import json
import re
import urllib.parse
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.fakes.azure import template
from tests.fakes.azure.wire import Answer, Asked, Refused

SUBSCRIPTION = "77777777-0000-4000-8000-888888888888"
HOME = f"/subscriptions/{SUBSCRIPTION}"
WORKSPACE = "aaaaaaaa-1111-4222-8333-bbbbbbbbbbbb"
SNAPSHOTS = Path(__file__).parent / "snapshots"
SERVICES = ("Microsoft.Web", "Microsoft.Storage", "Microsoft.KeyVault", "Microsoft.ManagedIdentity", "Microsoft.OperationalInsights",
            "Microsoft.Insights", "Microsoft.App")
_REFERENCE = re.compile(r"reference\('([^']+)', '[\d-]+'\)\.([\w.]+)")
# As versões da API que o Azure publica para o que é lido direto. As do molde quem confere é o Bicep.
VERSIONS = {"Microsoft.Authorization/permissions": "2022-04-01", "Microsoft.Web/geoRegions": "2024-04-01",
            "Microsoft.Consumption/budgets": "2023-11-01",
            "Microsoft.KeyVault/locations/deletedVaults": "2023-07-01", "Microsoft.ManagedIdentity/userAssignedIdentities": "2023-01-31",
            "Microsoft.Storage/storageAccounts/queueServices/queues": "2023-05-01", "Microsoft.Web/sites": "2024-04-01",
            "Microsoft.Web/sites/functions": "2024-04-01", "Microsoft.Authorization/roleAssignments": "2022-04-01",
            "Microsoft.Authorization/roleDefinitions": "2022-04-01", "Microsoft.CognitiveServices/accounts": "2024-10-01",
            "Microsoft.CognitiveServices/accounts/deployments": "2024-10-01"}
_FIXER = re.compile(r".+-(think|judge)")  # as identidades do conserto com o Mac fechado


class Broken(Refused):
    """O molde parou no meio. O texto é o que o `az` mostra: o erro de verdade vem dentro de outros dois."""

    def __init__(self, id: str):
        super().__init__(400, "DeploymentFailed",
                         "At least one resource deployment operation failed. Please list deployment operations for details.")
        self.said = (f"ERROR: ({self.code}) {self.message}\nCode: {self.code}\nMessage: {self.message}\nTarget: {id}\nException Details:"
                     "\t(RequestDisallowedByPolicy) Resource 'x' was disallowed by policy.\n\tCode: RequestDisallowedByPolicy"
                     f"\n\tMessage: Resource 'x' was disallowed by policy.\n\tTarget: {id}")


def _whose(grant: dict[str, Any]) -> dict[str, Any]:
    """O que o Azure não deixa trocar numa permissão. A condição ele deixa."""
    return {name: value for name, value in grant["properties"].items() if name not in ("condition", "conditionVersion")}


@dataclass
class Account:
    identity: str                                                          # client id da identidade do pipeline
    resources: dict[str, dict[str, Any]] = field(default_factory=dict)     # endereço em minúscula → recurso, pedaço ou permissão
    on: set[str] = field(default_factory=lambda: set(SERVICES))
    records: dict[str, str] = field(default_factory=dict)                  # registro do pedido → região
    buried: dict[str, str] = field(default_factory=dict)                   # cofre apagado → região
    budgets: dict[str, dict[str, Any]] = field(default_factory=dict)
    functions: list[str] = field(default_factory=list)                     # o que o Azure achou no código publicado
    rules: list[dict[str, Any]] = field(default_factory=lambda: [
        {"actions": ["*"], "notActions": [], "dataActions": [], "notDataActions": []}])
    breaks_after: int | None = None                                        # quantos recursos o molde cria antes de dar erro
    born: int = 1                                                          # quantas identidades já existiram com o nosso nome
    again: dict[str, int] = field(default_factory=dict)                    # o mesmo, de cada uma do conserto
    template: dict[str, Any] = field(default_factory=lambda: {"resources": {}})  # o último que o `az` mandou

    @property
    def principal(self) -> str:
        """Quem é a identidade do pipeline, para as permissões. Apagada e criada de novo, é outra."""
        return f"99999999-1111-4222-8333-{self.born:012d}"

    def who(self, name: str) -> tuple[str, str]:
        """(client id, principal) de uma identidade."""
        if not _FIXER.fullmatch(name):
            return self.identity, self.principal
        return tuple(str(uuid.uuid5(uuid.NAMESPACE_URL, text)) for text in (name, f"{name}/{self.again.get(name, 0)}"))

    def foundry(self, name: str = "ana-ai", model: str = "claude-opus-5-6", state: str = "Succeeded", **more: Any) -> dict[str, Any]:
        """O que a pessoa faz uma vez em ai.azure.com."""
        self.on.add("Microsoft.CognitiveServices")
        made = self.add("Microsoft.CognitiveServices/accounts", name, "ana-foundry", kind="AIServices",
                        properties={"customSubDomainName": name, "publicNetworkAccess": "Enabled", **more})
        made["deployments"] = [{"name": model, "properties": {"model": {"name": model, "format": "Anthropic"}, "provisioningState": state}}]
        return made

    def __post_init__(self) -> None:
        one = r"([^/]+)"
        self.routes: list[tuple[str, str, Callable[..., Answer]]] = [
            ("GET", f"{HOME}/providers/Microsoft.Authorization/permissions", lambda asked: _page(self.rules)),
            ("GET", f"{HOME}/providers/Microsoft.Web/geoRegions", self._regions),
            ("GET", f"{HOME}/providers/Microsoft.Resources/deployments/{one}", lambda asked, name: self._maybe(self.records, name)),
            ("GET", f"{HOME}/providers/Microsoft.KeyVault/locations/{one}/deletedVaults/{one}", self._deleted),
            ("GET", f"{HOME}/providers/{one}", self._service),
            ("GET", f"{HOME}/providers/Microsoft.CognitiveServices/accounts", lambda asked: _page(
                [one for one in self.resources.values() if one["type"] == "Microsoft.CognitiveServices/accounts"])),
            ("GET", f"(/.+/accounts/{one})/deployments", lambda asked, at, _: _page(self.find(at)["deployments"])),
            ("GET", f"({HOME}/providers/Microsoft.Authorization/roleDefinitions/{one})", lambda asked, at, _: Answer(200, self.find(at))),
            ("GET", f"({HOME}/resourceGroups/{one}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/({one}))", self._identity),
            ("GET", f"{HOME}/resources", self._everything),
            ("GET", f"{HOME}/resourceGroups", self._groups),
            ("GET", f"({HOME}/resourceGroups/{one})/resources", lambda asked, group, _: _page([_plain(one) for one in self.inside(group)])),
            ("GET", f"{HOME}/resourceGroups/{one}/providers/Microsoft.Consumption/budgets/{one}",
             lambda asked, _, name: self._maybe(self.budgets, name)),
            ("GET", f"(/.+)/providers/Microsoft.Authorization/roleAssignments", self._grants),
            ("GET", f"(/.+/storageAccounts/{one})/queueServices/default/queues",
             lambda asked, at, _: _page(self._under(f"{at}/queueServices/default/queues/"))),
            ("GET", f"(/.+/sites/{one})/functions", lambda asked, at, site: _page([{"name": f"{site}/{name}"} for name in self.functions])),
            ("GET", f"({HOME}/resourceGroups/{one}(?:/providers/{one}/{one}/{one})?)", lambda asked, at, *_: Answer(200, self.find(at))),
        ]

    def answer(self, asked: Asked) -> Answer:
        path = "/" + asked.path
        kind = re.sub(r".*/providers/([^/]+)/(.+)", lambda found: f"{found[1]}/{'/'.join(found[2].split('/')[::2])}", path)
        if VERSIONS.get(kind, asked.query["api-version"]) != asked.query["api-version"]:
            raise Refused(400, "InvalidApiVersionParameter", f"{kind} {asked.query['api-version']}")
        for method, route, run in self.routes:
            found = re.fullmatch(route, path, re.IGNORECASE)
            if found and method == asked.method:
                return run(asked, *found.groups())
        raise Refused(404, "ResourceNotFound", f"{asked.method} {path}")

    # O que existe ----------------------------------------------------------------------------------------------------------------
    def find(self, id: str) -> dict[str, Any]:
        if id.lower() not in self.resources:
            raise Refused(404, "ResourceNotFound", id)
        return self.resources[id.lower()]

    def inside(self, group: str) -> list[dict[str, Any]]:
        """As coisas inteiras: um contêiner, uma fila ou uma permissão não aparece na lista do Azure."""
        return [one for id, one in self.resources.items() if id.startswith(f"{group}/".lower()) and id.count("/") == 8]

    def add(self, kind: str, name: str, group: str = "other", /, **more: Any) -> dict[str, Any]:
        """Algo que a pessoa já tinha na conta."""
        self.resources.setdefault(f"{HOME}/resourceGroups/{group}".lower(), {
            "id": f"{HOME}/resourceGroups/{group}", "name": group, "type": "Microsoft.Resources/resourceGroups", "location": "eastus2"})
        parts = zip(kind.split("/")[1:], name.split("/"), strict=True)
        id = f"{HOME}/resourceGroups/{group}/providers/{kind.split('/')[0]}/" + "/".join(f"{one}/{title}" for one, title in parts)
        self.resources[id.lower()] = {"id": id, "name": name, "type": kind, "location": "eastus2", **more}
        return self.resources[id.lower()]

    def delete(self, id: str) -> None:
        """Leva junto os pedaços e as permissões. Um cofre fica guardado, e um app que sai leva o plano que ficou vazio."""
        id = id.lower()
        if id not in self.resources:
            return
        for one in [one for one in self.resources if one == id or one.startswith(f"{id}/")]:
            gone = self.resources.pop(one)
            if gone["type"] == "Microsoft.KeyVault/vaults":
                self.buried[gone["name"]] = gone["location"]
            if gone["type"] == "Microsoft.Web/sites":
                self.functions = []
                self.delete(gone["properties"]["serverFarmId"])
            if gone["type"] == "Microsoft.ManagedIdentity/userAssignedIdentities":
                if _FIXER.fullmatch(gone["name"]):
                    self.again[gone["name"]] = self.again.get(gone["name"], 0) + 1
                else:
                    self.born += 1
            if gone["type"] == "Microsoft.Resources/resourceGroups":
                self.budgets.pop(gone["name"], None)

    # O molde ---------------------------------------------------------------------------------------------------------------------
    def wanted(self, given: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Os recursos e as saídas do molde com estes parâmetros."""
        for path in sorted(SNAPSHOTS.glob("*.json")):
            kept = json.loads(path.read_text(encoding="utf-8"))
            if kept["parameters"] == given:
                extra = template.added(self.template, SUBSCRIPTION)
                return [*(self._held(self._days(one)) for one in kept["resources"]), *extra], kept["outputs"]
        raise AssertionError(f"no snapshot has these parameters: run `python3 -m tests.live.test_azure_bicep write`\n"
                             f"{json.dumps(given, indent=1)}")

    def _held(self, one: dict[str, Any]) -> dict[str, Any]:
        """A permissão do motor com a condição que este molde põe nela."""
        if one["type"] != "Microsoft.Authorization/roleAssignments" or "/microsoft.storage/" not in one["id"].lower() \
                or not one["properties"]["principalId"].startswith("[reference("):
            return one
        more = template.held(self.template, SUBSCRIPTION).get(one["properties"]["roleDefinitionId"].lower(), {})
        return {**one, "properties": {**one["properties"], **more}}

    def _days(self, one: dict[str, Any]) -> dict[str, Any]:
        """A regra que apaga arquivos velhos, com as pastas que este molde diz."""
        if one["type"] != "Microsoft.Storage/storageAccounts/managementPolicies" or "main" not in self.template["resources"]:
            return one
        made, rules = copy.deepcopy(one), []
        for folder, days in template.kept_days(json.dumps(self.template["resources"]["main"])).items():
            rule = copy.deepcopy(made["properties"]["policy"]["rules"][0]) | {"name": folder}
            rule["definition"]["filters"]["prefixMatch"] = [f"files/{folder}/"]
            rule["definition"]["actions"]["baseBlob"]["delete"]["daysAfterModificationGreaterThan"] = days
            rules.append(rule)
        made["properties"]["policy"]["rules"] = rules
        return made

    def preview(self, given: dict[str, Any]) -> dict[str, Any]:
        """A resposta do `what-if`, no formato que o `az` imprime e com o ruído que a de verdade tem."""
        changes = []
        resources, _ = self.wanted(given)
        for one in resources:
            before = self.resources.get(one["id"].lower())
            delta = _delta(before, one) if before else None
            kind = "Create" if before is None else "Modify" if delta else "NoChange"
            changes.append({"resourceId": one["id"], "changeType": kind, "before": before, "after": one,
                            "delta": delta, "unsupportedReason": None})
        group = resources[0]["id"]
        known = {one["id"].lower() for one in resources}
        changes += [{"resourceId": one["id"], "changeType": "Ignore",
                     "before": one, "after": None, "delta": None, "unsupportedReason": None}
                    for one in self.inside(group) if one["id"].lower() not in known]
        return {"status": "Succeeded", "changes": changes, "potentialChanges": [], "diagnostics": [], "error": None}

    def create(self, given: dict[str, Any]) -> dict[str, Any]:
        """As saídas. Um cofre apagado há pouco ainda segura o nome."""
        resources, outputs = self.wanted(given)
        for one in resources:
            if one["name"] in self.buried:
                raise Refused(409, "ConflictError", f"A vault with the same name already exists in deleted state: {one['name']}")
        for place, one in enumerate(resources):
            if place == self.breaks_after:
                raise Broken(one["id"])
            made, before = self._resolve(one), self.resources.get(one["id"].lower(), {})
            if one["type"] == "Microsoft.Authorization/roleAssignments":
                self._knows(made["properties"]["roleDefinitionId"])
                self.find(one["id"].partition("/providers/Microsoft.Authorization/")[0])  # só se dá permissão no que já existe
            if one["type"] == "Microsoft.Authorization/roleAssignments" and before and _whose(before) != _whose(made):
                raise Refused(400, "RoleAssignmentUpdateNotPermitted",
                              "Tenant ID, application ID, principal ID, and scope are not allowed to be updated.")
            self.resources[one["id"].lower()] = {**before, **made}
        return {name: {"type": "String", "value": self._resolve(value)} for name, value in outputs.items()}

    def _knows(self, role: str) -> None:
        """Um papel nosso (GUID versão 5) precisa existir antes de alguém o receber. Os prontos são da Microsoft."""
        if uuid.UUID(role.rpartition("/")[2]).version == 5 and role.lower() not in self.resources:
            raise Refused(400, "RoleDefinitionDoesNotExist", role)

    def allow(self, id: str, properties: dict[str, Any]) -> None:
        """Uma permissão dada à parte do molde. O papel que não existe, o lugar que não existe e a troca de dono são recusados."""
        scope, _, name = id.partition("/providers/Microsoft.Authorization/roleAssignments/")
        self.find(scope)
        before = self.resources.get(id.lower())
        if before and before["properties"] != properties:
            raise Refused(400, "RoleAssignmentUpdateNotPermitted", name)
        self.resources[id.lower()] = {"id": id, "name": name, "type": "Microsoft.Authorization/roleAssignments", "properties": properties}

    def drop_role(self, id: str) -> None:
        self.find(id)
        if any(one["properties"]["roleDefinitionId"].lower() == id.lower() for one in self.resources.values()
               if one["type"] == "Microsoft.Authorization/roleAssignments"):
            raise Refused(400, "RoleDefinitionHasAssignments", "There are existing role assignments referencing role.")
        self.delete(id)

    def _identity(self, asked: Asked, at: str, group: str, name: str, *_: str) -> Answer:
        client, principal = self.who(self.find(at)["name"])
        return Answer(200, {**self.find(at), "properties": {"clientId": client, "principalId": principal}})

    def _resolve(self, value: Any) -> Any:
        """Troca `[reference(...).x]` pelo que o Azure inventaria."""
        if isinstance(value, dict):
            return {name: self._resolve(one) for name, one in value.items()}
        if isinstance(value, list):
            return [self._resolve(one) for one in value]
        if not isinstance(value, str) or not value.startswith("["):
            return value
        text = _REFERENCE.sub(lambda found: f"'{self._made(found[1], found[2])}'", value[1:-1])
        text = re.sub(r"listKeys\('[^']+', '[\d-]+'\)\.\w+", "'the-key-of-the-log-store'", text)
        whole = re.fullmatch(r"format\((.+)\)", text)
        pattern, *parts = re.findall(r"'([^']*)'", whole[1] if whole else text)
        for place, part in enumerate(parts):
            pattern = pattern.replace(f"{{{place}}}", part)
        return pattern

    def _made(self, id: str, what: str) -> str:
        name = id.rpartition("/")[2]
        client, principal = self.who(name)
        return {"principalId": principal, "clientId": client, "customerId": WORKSPACE,
                "defaultHostName": f"{name}.azurewebsites.net",
                "ConnectionString": "InstrumentationKey=00000000", "primaryEndpoints.blob": f"https://{name}.blob.core.windows.net/"}[what]

    # Respostas -------------------------------------------------------------------------------------------------------------------
    def _regions(self, asked: Asked) -> Answer:
        assert asked.query["sku"] == "FlexConsumption"
        return _page([{"name": name} for name in ("East US 2", "Brazil South", "West Europe")])

    def _service(self, asked: Asked, name: str) -> Answer:
        return Answer(200, {"namespace": name, "registrationState": "Registered" if name in self.on else "NotRegistered"})

    def _deleted(self, asked: Asked, region: str, name: str) -> Answer:
        if self.buried.get(name) != region:
            raise Refused(404, "DeletedVaultNotFound")
        return Answer(200, {"name": name})

    def _everything(self, asked: Asked) -> Answer:
        types = [one.lower() for one in re.findall(r"resourceType eq '([^']+)'", asked.query["$filter"])]
        found = [_plain(one) for one in self.resources.values() if one["type"].lower() in types]
        size, start = 2, int(asked.query.get("$skiptoken", 0))  # páginas curtas, para o próximo endereço ser sempre usado
        said = {"value": found[start:start + size]}
        if len(found) > start + size:
            said["nextLink"] = (f"http://{asked.headers['host']}/arm{HOME}/resources?api-version={asked.query['api-version']}"
                                f"&$filter={urllib.parse.quote(asked.query['$filter'])}&$skiptoken={start + size}")
        return Answer(200, said)

    def _groups(self, asked: Asked) -> Answer:
        """Sem rótulo nenhum, o grupo vem sem o campo."""
        name, value = re.fullmatch(r"tagName eq '([^']+)' and tagValue eq '([^']+)'", asked.query["$filter"]).groups()
        return _page([_plain(one) for one in self.resources.values() if one["type"] == "Microsoft.Resources/resourceGroups"
                      and one.get("tags", {}).get(name) == value])

    def _grants(self, asked: Asked, scope: str) -> Answer:
        assert asked.query["$filter"] == "atScope()"
        above = {"id": f"{HOME}/providers/Microsoft.Authorization/roleAssignments/of-the-subscription", "properties": {"scope": HOME}}
        found = [{**one, "properties": {**one["properties"], "scope": scope}}
                 for one in self._under(f"{scope}/providers/Microsoft.Authorization/")]
        return _page([above, *found])  # o Azure também conta as que vêm de cima

    def _under(self, start: str) -> list[dict[str, Any]]:
        return [{**one, "name": one["name"].rpartition("/")[2]} for id, one in self.resources.items() if id.startswith(start.lower())]

    @staticmethod
    def _maybe(known: dict[str, Any], name: str) -> Answer:
        if name not in known:
            raise Refused(404, "NotFound", name)
        return Answer(200, {"name": name})


def _delta(before: Any, after: Any) -> list[dict[str, Any]]:
    """Folha por folha. O que o molde não diz aparece como apagado, e o que só se sabe na hora de criar aparece como mudado."""
    found: list[dict[str, Any]] = []

    def one(path: str, kind: str, children: list[dict[str, Any]] | None = None) -> None:
        found.append({"path": path, "propertyChangeType": kind, "before": old, "after": new, "children": children})
    pairs = {**before, **after} if isinstance(after, dict) else range(max(len(before), len(after)))
    for name in pairs:
        old, new = (side.get(name) if isinstance(side, dict) else side[name] if name < len(side) else None for side in (before, after))
        if isinstance(old, dict) and isinstance(new, dict):
            found += [{**inner, "path": f"{name}.{inner['path']}"} for inner in _delta(old, new)]
        elif isinstance(old, list) and isinstance(new, list):
            inside = _delta(old, new)
            if inside:
                one(str(name), "Array", inside)
        elif old != new:
            one(str(name), "Create" if old is None else "Delete" if new is None else "Modify")
    return found


def _plain(one: dict[str, Any]) -> dict[str, Any]:
    """O que a lista diz de cada recurso: nada de `properties`."""
    return {name: value for name, value in one.items() if name not in ("properties", "apiVersion")}


def _page(found: list[Any]) -> Answer:
    return Answer(200, {"value": found})


