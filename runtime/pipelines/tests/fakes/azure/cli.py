"""O `az` de mentira: um programa de verdade, o primeiro do PATH, que repassa os argumentos ao Azure de mentira
e escreve o que ele responde.

Só aceita os comandos e as opções que o `az` de verdade tem (`tests/live/test_azure_cli.py` confere com a ajuda dele).
"""

from __future__ import annotations

import atexit
import functools
import io
import json
import os
import re
import stat
import sys
import tempfile
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest import mock

from tests.fakes.azure import account
from tests.fakes.azure.wire import Answer, Asked, Refused

# Roda dezenas de vezes por teste, então fala com o soquete direto: abrir `http.client` leva o dobro do resto todo.
PROGRAM = '''#!{python} -IS
import json, os, socket, sys
asked = json.dumps({{"args": sys.argv[1:],
                    "env": {{name: value for name, value in os.environ.items() if name.startswith("AZURE_")}}}}).encode()
with socket.create_connection(("127.0.0.1", int(os.environ["FAKE_AZ_PORT"])), 30) as server:
    server.sendall(b"POST /az HTTP/1.0\\r\\nContent-Length: %d\\r\\n\\r\\n%s" % (len(asked), asked))
    with server.makefile("rb") as answer:
        said = json.loads(answer.read().partition(b"\\r\\n\\r\\n")[2])
sys.stdout.write(said["out"])
sys.stderr.write(said["err"])
sys.exit(said["code"])
'''
COMMANDS: dict[str, set[str]] = {
    "account list": {"--all"},
    "account get-access-token": {"--resource"},
    "provider register": {"--namespace", "--wait"},
    "deployment sub what-if": {"--name", "--location", "--template-file", "--parameters", "--validation-level", "--no-pretty-print"},
    "deployment sub create": {"--name", "--location", "--template-file", "--parameters"},
    "deployment sub delete": {"--name"},
    "functionapp deployment source config-zip": {"--resource-group", "--name", "--src", "--build-remote", "--timeout"},
    "keyvault purge": {"--name", "--location"},
    "group delete": {"--name", "--yes"},
    "resource delete": {"--ids"},
    "role assignment delete": {"--ids"},
    "rest": {"--method", "--url", "--body"},
}
READS = {"account list", "account get-access-token", "deployment sub what-if"}


class Failed(Exception):
    """O `az` saiu com erro e escreveu isto."""

    def __init__(self, said: str, code: int = 1):
        super().__init__(said)
        self.said, self.code = said, code


@dataclass
class Cli:
    cloud: Any
    ran: list[list[str]] = field(default_factory=list)                   # tudo o que foi pedido, palavra por palavra
    trouble: Callable[[str], str | None] = field(default=lambda command: None)  # devolve o erro que este comando vai dar
    signed_in: bool = True
    grumbles: str = ""                                                   # publica, e mesmo assim sai com este erro
    packages: list[dict[str, bytes]] = field(default_factory=list)       # cada código publicado, por arquivo

    @property
    def changed(self) -> list[str]:
        """Os comandos que mudaram a conta, na ordem."""
        return [name for name in (command(arguments)[0] for arguments in self.ran) if name not in READS]

    def answer(self, asked: Asked) -> Answer:
        said = json.loads(asked.body)
        assert said["env"].get("AZURE_CORE_COLLECT_TELEMETRY") == "no", "the person's usage would be sent to Microsoft"
        self.ran.append(said["args"])
        try:
            name, options = command(said["args"])
            problem = self.trouble(name)
            if problem:
                raise Failed(problem)
            if not self.signed_in and name != "account list":
                raise Failed("ERROR: Please run 'az login' to setup account.")
            found = getattr(self, "_" + re.sub("[ -]", "_", name))(options)
        except (Failed, account.Broken) as failed:
            return Answer(200, {"code": 1 if isinstance(failed, account.Broken) else failed.code, "out": "", "err": failed.said})
        except Refused as refused:
            return Answer(200, {"code": 1, "out": "", "err": f"ERROR: ({refused.code}) {refused.message}\n"
                                f"Code: {refused.code}\nMessage: {refused.message}"})
        return Answer(200, {"code": 0, "out": "" if found is None else json.dumps(found), "err": ""})

    # Comandos --------------------------------------------------------------------------------------------------------------------
    def _account_list(self, options: dict[str, Any]) -> Any:
        if not self.signed_in:
            return []
        return [{"id": account.SUBSCRIPTION, "name": "Acme", "state": "Enabled", "isDefault": True, "cloudName": "AzureCloud",
                 "tenantId": self.cloud.tenant, "user": {"name": self.cloud.email, "type": "user"}}, *self.cloud.others]

    def _account_get_access_token(self, options: dict[str, Any]) -> Any:
        expires = int(self.cloud.now() + 3600)
        return {"accessToken": self.cloud.token(options["--resource"], expires), "expires_on": expires, "tokenType": "Bearer",
                "expiresOn": "2026-12-24 12:00:00.000000", "subscription": options["--subscription"], "tenant": self.cloud.tenant}

    def _provider_register(self, options: dict[str, Any]) -> None:
        self.cloud.account.on.add(options["--namespace"])

    def _deployment_sub_what_if(self, options: dict[str, Any]) -> Any:
        off = set(account.SERVICES[:-1]) - self.cloud.account.on
        if off:
            raise Refused(409, "MissingSubscriptionRegistration", f"The subscription is not registered to use namespace '{min(off)}'.")
        assert (options["--validation-level"], options["--no-pretty-print"]) == ("Provider", True)
        return self.cloud.account.preview(self._parameters(options))

    def _deployment_sub_create(self, options: dict[str, Any]) -> Any:
        name, region = options["--name"], options["--location"]
        if self.cloud.account.records.setdefault(name, region) != region:
            raise Refused(409, "InvalidDeploymentLocation",
                          f"The deployment '{name}' already exists in location '{self.cloud.account.records[name]}'.")
        outputs = self.cloud.account.create(self._parameters(options))
        return {"id": f"{account.HOME}/providers/Microsoft.Resources/deployments/{name}", "location": region, "name": name,
                "properties": {"mode": "Incremental", "provisioningState": "Succeeded", "outputs": outputs},
                "type": "Microsoft.Resources/deployments"}

    def _deployment_sub_delete(self, options: dict[str, Any]) -> None:
        del self.cloud.account.records[options["--name"]]

    def _functionapp_deployment_source_config_zip(self, options: dict[str, Any]) -> Any:
        site = self.cloud.account.find(f"{account.HOME}/resourceGroups/{options['--resource-group']}"
                                      f"/providers/Microsoft.Web/sites/{options['--name']}")
        assert (options["--build-remote"], site["type"]) == ("true", "Microsoft.Web/sites")
        with zipfile.ZipFile(io.BytesIO(Path(options["--src"]).read_bytes())) as code:
            self.packages.append({name: code.read(name) for name in code.namelist()})
        webhook = any((node.get("start") or {}).get("webhook") for node in json.loads(self.packages[-1]["pipeline/pipeline.json"])["nodes"])
        self.cloud.account.functions = ["clock", "work", *(["receive"] if webhook else [])]
        if self.grumbles:
            raise Failed(self.grumbles)
        return "Deployment was successful."

    def _keyvault_purge(self, options: dict[str, Any]) -> None:
        if self.cloud.account.buried.pop(options["--name"], None) != options["--location"]:
            raise Refused(404, "DeletedVaultNotFound", "The specified deleted vault does not exist.")

    def _group_delete(self, options: dict[str, Any]) -> None:
        assert options["--yes"], "the az would ask a question nobody can answer"
        self.cloud.account.delete(f"{account.HOME}/resourceGroups/{options['--name']}")

    def _resource_delete(self, options: dict[str, Any]) -> None:
        for id in options["--ids"]:
            self.cloud.account.delete(id)

    def _role_assignment_delete(self, options: dict[str, Any]) -> None:
        for id in options["--ids"]:
            self.cloud.account.delete(id)

    def _rest(self, options: dict[str, Any]) -> Any:
        found = re.fullmatch(rf"https://management\.azure\.com({account.HOME}/resourceGroups/[^/]+)"
                             r"/providers/Microsoft\.Consumption/budgets/([^/?]+)\?api-version=2023-11-01", options["--url"])
        assert found and options["--method"] in ("put", "delete"), options
        self.cloud.account.find(found[1])
        if options["--method"] == "delete":
            del self.cloud.account.budgets[found[2]]
            return None
        body = Path(options["--body"].removeprefix("@")).read_text(encoding="utf-8")
        self.cloud.account.budgets[found[2]] = json.loads(body)["properties"]
        return {"name": found[2]}

    @staticmethod
    def _parameters(options: dict[str, Any]) -> dict[str, Any]:
        """O `az` recusa um molde que não sabe ler. Pasta e arquivo são só da pessoa enquanto existem."""
        template = json.loads(Path(options["--template-file"]).read_text(encoding="utf-8"))
        path = Path(options["--parameters"].removeprefix("@"))
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        given = {name: one["value"] for name, one in json.loads(path.read_text(encoding="utf-8"))["parameters"].items()}
        needed = {name for name, one in template["parameters"].items() if "defaultValue" not in one and not one.get("nullable")}
        if not needed <= set(given) <= set(template["parameters"]):
            raise Refused(400, "InvalidTemplate", f"parameters {sorted(given)} do not match {sorted(template['parameters'])}")
        return given


def command(arguments: list[str]) -> tuple[str, dict[str, Any]]:
    """O nome e as opções. Recusa o que o `az` de verdade recusaria."""
    start = next((place for place, one in enumerate(arguments) if one.startswith("--")), len(arguments))
    name, options, last = " ".join(arguments[:start]), {}, ""
    if name not in COMMANDS:
        raise Failed(f"ERROR: '{name}' is misspelled or not recognized by the system.", 2)
    for one in arguments[start:]:
        if one.startswith("--"):
            last = one
            options[last] = True
        else:
            before = [] if options[last] is True else options[last]
            options[last] = [*before, one] if last == "--ids" else one
    unknown = set(options) - COMMANDS[name] - {"--output"} - ({"--subscription"} if name != "account list" else set())
    if unknown:
        raise Failed(f"ERROR: unrecognized arguments: {' '.join(sorted(unknown))}", 2)
    if name != "account list" and options.get("--subscription") != account.SUBSCRIPTION:
        raise Failed("ERROR: the command does not say which subscription", 2)
    return name, options


@functools.cache
def _program() -> tempfile.TemporaryDirectory[str]:
    """Um só para todos os testes: o macOS examina todo programa novo na primeira vez que ele abre, e isso leva um décimo de segundo."""
    folder = tempfile.TemporaryDirectory(prefix="fake-az-", ignore_cleanup_errors=True)
    program = Path(folder.name, "az")
    program.write_text(PROGRAM.format(python=sys.executable), encoding="utf-8")
    program.chmod(0o755)
    atexit.register(folder.cleanup)
    return folder


@contextmanager
def installed(cloud: Any) -> Iterator[Cli]:
    """O programa no PATH, com a configuração do `az` numa pasta vazia."""
    folder = _program().name
    env = {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}", "AZURE_CONFIG_DIR": f"{folder}/config", "FAKE_AZ_PORT": str(cloud.port)}
    with mock.patch.dict(os.environ, env):
        cloud.cli = Cli(cloud)
        yield cloud.cli
