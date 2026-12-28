"""Resolve o pedaço que `fix.py` pendura no molde, `infra/repair.json`, como o Azure faria: expressões, cópias e referências.

Ele foi escrito à mão, sem o compilador, então aqui cada nome, parâmetro ou função que não existe é um erro. O que só se sabe na hora de
criar fica como nos arquivos de `snapshots/`: `[reference('<endereço>', '<versão>').x]`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from racky.places.azure.names import grant

_TOKEN = re.compile(r"\s*('(?:[^']|'')*'|[A-Za-z_]\w*|\d+|[()\[\],.])")


@dataclass
class Late:
    """Um valor que só existe depois de criar."""

    text: str


@dataclass
class Module:
    subscription: str
    group: str
    template: Mapping[str, Any]
    given: Mapping[str, Any]
    at: dict[str, tuple[str, str]] = field(default_factory=dict)  # nome no molde → (endereço, versão), do que já foi resolvido
    index: int = 0

    def resources(self) -> list[dict[str, Any]]:
        if set(self.given) != set(self.template["parameters"]):
            raise AssertionError(f"parameters {sorted(self.given)} do not match {sorted(self.template['parameters'])}")
        found = []
        for name, one in self.template["resources"].items():
            many = self.value(one["copy"]["count"]) if "copy" in one else 1
            for self.index in range(many):
                made = self.value({key: value for key, value in one.items() if key not in ("copy", "dependsOn", "existing")})
                self.waits(one.get("dependsOn", ()))
                id = self.address(made)
                self.at[f"{name}[{self.index}]" if "copy" in one else name] = id, made["apiVersion"]
                made.pop("scope", None)
                if not one.get("existing"):
                    found.append({"id": id, **made, "name": id.rpartition("/")[2]})
            self.at.setdefault(name, ("", ""))
        return found

    def waits(self, names: Any) -> None:
        for name in self.value(list(names)):
            if name not in self.at:
                raise AssertionError(f"{name} is not made yet")

    def address(self, made: Mapping[str, Any]) -> str:
        if made["type"] == "Microsoft.Authorization/roleDefinitions":
            return f"/subscriptions/{self.subscription}/providers/{made['type']}/{made['name']}"
        if "scope" in made:
            return f"{made['scope']}/providers/{made['type']}/{made['name']}"
        return self.resource(made["type"], *made["name"].split("/"))

    def resource(self, kind: str, *names: str) -> str:
        service, *kinds = kind.split("/")
        pairs = "/".join(f"{one}/{name}" for one, name in zip(kinds, names, strict=True))
        return f"/subscriptions/{self.subscription}/resourceGroups/{self.group}/providers/{service}/{pairs}"

    # Expressões ------------------------------------------------------------------------------------------------------------------
    def value(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {self.value(name): self.value(one) for name, one in value.items()}
        if isinstance(value, list):
            return [self.value(one) for one in value]
        if not isinstance(value, str) or not (value.startswith("[") and value.endswith("]")):
            return value
        self.left = _TOKEN.findall(value[1:-1])
        if "".join(self.left) != re.sub(r"\s+(?=(?:[^']*'[^']*')*[^']*$)", "", value[1:-1]):
            raise AssertionError(f"cannot read {value}")
        found = self.read()
        if self.left:
            raise AssertionError(f"left over in {value}: {self.left}")
        return f"[{found.text}]" if isinstance(found, Late) else found

    def read(self) -> Any:
        word = self.left.pop(0)
        if word.startswith("'"):
            found: Any = word[1:-1].replace("''", "'")
        elif word.isdigit():
            found = int(word)
        else:
            self.take("(")
            given = []
            while self.left[0] != ")":
                given.append(self.read())
                if self.left[0] == ",":
                    self.left.pop(0)
            self.take(")")
            found = getattr(self, f"do_{word}")(*given)
        while self.left and self.left[0] in (".", "["):
            if self.left.pop(0) == ".":
                name = self.left.pop(0)
                found = Late(f"{found.text}.{name}") if isinstance(found, Late) else found[name]
            else:
                found = found[self.read()]
                self.take("]")
        return found

    def take(self, wanted: str) -> None:
        if self.left.pop(0) != wanted:
            raise AssertionError(f"expected {wanted}")

    def do_parameters(self, name: str) -> Any: return self.given[name]
    def do_variables(self, name: str) -> Any: return self.template["variables"][name]
    def do_copyIndex(self) -> int: return self.index
    def do_length(self, some: Any) -> int: return len(some)
    def do_split(self, text: str, by: str) -> list[str]: return text.split(by)
    def do_json(self, text: str) -> Any: return float(text)
    def do_format(self, text: str, *parts: Any) -> str: return text.format(*parts)
    def do_guid(self, scope: str, who: str, role: str) -> str: return grant(scope, who, role)
    def do_createArray(self, *some: Any) -> list[Any]: return list(some)
    def do_equals(self, one: Any, other: Any) -> bool: return one == other
    def do_if(self, yes: bool, one: Any, other: Any) -> Any: return one if yes else other
    def do_null(self) -> None: return None
    def do_resourceId(self, kind: str, *names: str) -> str: return self.resource(kind, *names)
    def do_resourceGroup(self) -> dict[str, str]: return {"id": f"/subscriptions/{self.subscription}/resourceGroups/{self.group}"}

    def do_subscriptionResourceId(self, kind: str, name: str) -> str:
        return f"/subscriptions/{self.subscription}/providers/{kind}/{name}"

    def do_reference(self, name: str) -> Late:
        return Late("reference('{}', '{}')".format(*self.at[name]))

    def do_listKeys(self, name: str, version: str) -> Late:
        if self.at[name][1] != version:
            raise AssertionError(f"{name} is {self.at[name][1]}, not {version}")
        return Late(f"listKeys('{self.at[name][0]}', '{version}')")


def added(whole: Mapping[str, Any], subscription: str) -> list[dict[str, Any]]:
    """Os recursos do pedaço `repair` de um molde. Nenhum quando ele não o tem."""
    one = whole["resources"].get("repair")
    if one is None:
        return []
    inside = one["properties"]
    if (one["dependsOn"], one["type"], inside["mode"]) != (["main"], "Microsoft.Resources/deployments", "Incremental"):
        raise AssertionError(one["type"])
    return Module(subscription, one["resourceGroup"], inside["template"],
                  {name: value["value"] for name, value in inside["parameters"].items()}).resources()


def held(whole: Mapping[str, Any], subscription: str) -> dict[str, dict[str, str]]:
    """A condição que o molde põe em cada papel do motor nos arquivos, na fila e na tabela: papel → {"conditionVersion", "condition"}."""
    main = whole["resources"].get("main")
    if main is None or "condition" not in main["properties"]["template"]["resources"]["appOnStorage"]["properties"]:
        return {}
    module, found = Module(subscription, "", main["properties"]["template"], {}), {}
    one = module.template["resources"]["appOnStorage"]
    for module.index in range(module.value(one["copy"]["count"])):
        made = {name: module.value(one["properties"][name]) for name in ("roleDefinitionId", "conditionVersion", "condition")}
        found[made.pop("roleDefinitionId").lower()] = {name: value for name, value in made.items() if value is not None}
    return found


def kept_days(text: str) -> dict[str, int]:
    """Quantos dias vive cada pasta, como está escrito no molde."""
    said = {found for found in re.findall(r"items\(createObject\(([^)]*)\)\)", text)}
    if len(said) != 1:
        raise AssertionError(f"the rules do not agree: {said}")
    return {name: int(days) for name, days in re.findall(r"'(\w+)', (\d+)", said.pop())}
