"""O plano: o que o pipeline pede, o que já existe na assinatura e o que o Azure diz que faria com o molde. Só lê."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import tempfile
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from racky.model import Pipeline
from racky.places import package
from racky.places.azure import brake, clear, listing
from racky.places.azure import names as named
from racky.places.azure.arm import Arm
from racky.places.azure.listing import Part, Person, long_nodes
from racky.places.azure.price import Price, price
from racky.places.azure.session import Session, reason
from racky.places.base import Account, CommandFailed, Deployment, Item, Plan
from racky.ports import PlaceError

INFRA = Path(__file__).parent / "infra"
SIZES = {"live": (512, 2), "runs": (2048, 4)}  # MB por máquina, e quantas máquinas no máximo para cada função
PLAYWRIGHT = "1.66.0"                          # a mesma versão na imagem e no pacote
LANGUAGE = "azure-functions==2.4.0"
_SERVICES = ("Microsoft.Web", "Microsoft.Storage", "Microsoft.KeyVault", "Microsoft.ManagedIdentity", "Microsoft.OperationalInsights",
             "Microsoft.Insights")


@dataclass(frozen=True, slots=True)
class _Seen:
    """O que a assinatura já tem."""

    there: frozenset[str]   # endereços, em minúscula: o grupo e o que há nele
    off: tuple[str, ...]    # serviços do Azure que ela ainda não ligou
    orphans: tuple[str, ...]  # permissões de uma identidade que já foi apagada
    held: bool              # um cofre apagado há menos de uma semana ainda segura o nome
    budget: bool
    stopped: bool           # o app existe e está desligado


def plan(session: Session, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
    region = pipeline.region or ""
    if account.problem:
        raise PlaceError(account.problem)
    if current and (current.account.id, current.region) != (account.id, region):
        raise PlaceError(f"This pipeline is already in {current.region}, in {current.account.name}. Remove it there first.")
    names, person = named.names(account.id, pipeline.name), session.person(account)
    at = {what: named.address(account.id, names, what).lower() for what in names}
    seen = _look(session, pipeline, account.id, region, names, at)
    parts = listing.parts(pipeline, account.id, names, person, *SIZES[pipeline.mode])
    files = _files(pipeline, region, names, person)
    template = hashlib.sha256("\0".join(files.values()).encode()).hexdigest()[:16]
    infra = current is None or current.names.get("template") != template or not all(part.there(seen.there) for part in parts)
    said, unsure = _ask(session, pipeline.name, account.id, region, files, seen) if infra else ({}, "")
    guess, version = price(pipeline, region, SIZES[pipeline.mode][0]), package.version(content(pipeline))
    budget = guess.alarm if "@" in person.name else 0
    heavy = bool(long_nodes(pipeline))
    stale = [named.address(account.id, names, what) for what in named.HEAVY if at[what] in seen.there and not heavy]
    kept = dict(current.names) if current else {}
    running = current.version if current and {at["app"], at["storage"]} <= seen.there else ""
    every = [*_before(seen, names), *listing.compare(said, parts, person, seen.there),
             *_after(pipeline, names, person, seen, budget, version, running),
             *(Item("azure_container_apps", "Not used any more", id.rpartition("/")[2], "No step needs it now", change="delete")
               for id in stale)]
    facts = {
        "names": {**kept, **{name: value for name, value in names.items() if heavy or name not in named.HEAVY}},
        "running": running, "address": current.address if current else "", "person": dataclasses.asdict(person), "template": template,
        "infra": infra, "checked": not unsure, "off": list(seen.off), "purge": seen.held, "orphans": list(seen.orphans), "stale": stale,
        "budget": 0 if seen.budget else budget, "stopped": seen.stopped,
    }
    return Plan("azure", pipeline.name, account, region, version, tuple(every), guess.words,
                tuple(_warnings(pipeline, said, unsure, guess, seen)), files=files, facts=facts)


def preview(session: Session, pipeline: str, account: str, region: str, files: Mapping[str, str]) -> Mapping[str, Any]:
    """O que o Azure faria com o molde. Não cria nada, nem o registro do pedido."""
    with on_disk(files) as (template, parameters):
        return session.run("deployment", "sub", "what-if", "--name", named.deployment(pipeline, region), "--location", region,
                           "--template-file", template, "--parameters", f"@{parameters}", "--validation-level", "Provider",
                           "--no-pretty-print", account=account, timeout=600)


@contextlib.contextmanager
def on_disk(files: Mapping[str, str]) -> Iterator[list[str]]:
    """Os arquivos numa pasta que só a pessoa abre, apagada no fim. Devolve os caminhos, na mesma ordem."""
    with tempfile.TemporaryDirectory(prefix="racky-") as folder:
        paths = [Path(folder, name) for name in files]
        for path, text in zip(paths, files.values(), strict=True):
            path.write_text(text, encoding="utf-8")
        yield [str(path) for path in paths]


def content(pipeline: Pipeline) -> dict[str, bytes]:
    """O código e, na raiz, os três arquivos que o Azure procura. A versão do pipeline sai daqui."""
    found = package.files(pipeline, "azure")
    wanted = b"--only-binary :all:\n" + LANGUAGE.encode() + b"\n" + found.get("pipeline/requirements.txt", b"")
    return found | {name: (INFRA / name).read_bytes() for name in ("host.json", "function_app.py")} | {"requirements.txt": wanted}


def _look(session: Session, pipeline: Pipeline, account: str, region: str, names: Mapping[str, str], at: Mapping[str, str]) -> _Seen:
    arm = session.arm(account)
    if region not in arm.regions():
        raise PlaceError(f"Azure Functions does not run in {region or 'that region'} yet. Try another one, like eastus2 or brazilsouth.")
    group = arm.group(names["group"])
    if group and not clear.ours(group, pipeline.name):
        raise PlaceError(f"Azure already has a resource group called {names['group']}, and Racky did not create it. "
                         "Give the pipeline another name.")
    if group and group["location"] != region:
        raise PlaceError(f"This pipeline is already in {group['location']}. Remove it there first.")
    there = frozenset({at["group"], *(one["id"].lower() for one in arm.inside(names["group"]))} if group else ())
    off = arm.off([*_SERVICES, *(["Microsoft.App"] if long_nodes(pipeline) else [])])
    return _Seen(there, tuple(off), tuple(_orphans(arm, account, names, there)),
                 at["vault"] not in there and arm.deleted_vault(names["vault"], region), bool(group) and arm.budget(names["group"]),
                 at["app"] in there and not arm.running(named.address(account, names, "app")))


def _orphans(arm: Arm, account: str, names: Mapping[str, str], there: Collection[str]) -> Iterator[str]:
    """Quando uma identidade é apagada, o Azure deixa as permissões dela para trás, e recusa a próxima que venha usar os mesmos nomes."""
    identity = named.address(account, names, "identity")
    if identity.lower() in there:
        return
    for what in dict.fromkeys(what for what, _ in listing.GRANTS):
        scope = named.address(account, names, what)
        if scope.lower() in there:
            ours = {named.grant(scope, identity, role) for place, role in listing.GRANTS if place == what}
            yield from (id for id in arm.permissions(scope) if id.rpartition("/")[2] in ours)


def _files(pipeline: Pipeline, region: str, names: Mapping[str, str], person: Person) -> dict[str, str]:
    """O molde e os parâmetros, exatos: é isto que o `create` manda. Nenhum segredo passa por aqui."""
    memory, instances = SIZES[pipeline.mode]
    given: dict[str, Any] = {
        "location": region, "pipeline": pipeline.name, "names": dict(names), "person": {"id": person.id, "type": person.kind},
        "functions": {"memory": memory, "instances": instances}}
    heavy = long_nodes(pipeline)
    if heavy:  # cinco minutos a mais para o contêiner abrir e instalar os pacotes
        given["job"] = {"timeout": max(node.timeout for node in heavy) + 300, "playwright": PLAYWRIGHT,
                        "browser": any(node.runs == "browser" for node in heavy)}
    parameters = {
        "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#", "contentVersion": "1.0.0.0",
        "parameters": {name: {"value": value} for name, value in given.items()}}
    return {"stack.json": (INFRA / "stack.json").read_text(encoding="utf-8"), "parameters.json": json.dumps(parameters, indent=2)}


def _ask(session: Session, pipeline: str, account: str, region: str, files: Mapping[str, str], seen: _Seen
         ) -> tuple[Mapping[str, Any], str]:
    """Com um serviço ainda desligado o Azure pode se negar a responder: o segundo valor diz por quê, e quem confere é o `create`."""
    try:
        return preview(session, pipeline, account, region, files), ""
    except CommandFailed as error:
        if "unrecognized arguments" in error.said:
            raise PlaceError("The Azure tool on this Mac is too old. Update it with: brew upgrade azure-cli") from error
        if not seen.off:
            raise PlaceError(f"Azure refused this plan: {reason(error)}") from error
        return {}, reason(error)


def _before(seen: _Seen, names: Mapping[str, str]) -> list[Item]:
    found = [Item("azure", "Azure service", name, "Turned on for this subscription. Free") for name in seen.off]
    if seen.held:
        found.append(Item("azure_keyvault", "Deleted Key Vault", names["vault"],
                          "Erased for good. It still holds the name this pipeline needs", change="delete"))
    if seen.orphans:
        found.append(Item("azure_identity", "Old permissions", names["identity"],
                          "Of an identity that is gone. Azure kept them", change="delete"))
    return found


def _after(pipeline: Pipeline, names: Mapping[str, str], person: Person, seen: _Seen, budget: int, version: str, running: str
           ) -> list[Item]:
    found = []
    if budget:
        text = f"E-mails {person.name} when a month passes {budget // 2} and {budget}, in the money of your bill. It stops nothing"
        found.append(Item("azure_monitor", "Budget", names["group"], text, change="keep" if seen.budget else "create"))
    steps, apps = sum(node.kind == "step" for node in pipeline.nodes), len(pipeline.connectors)
    text = f"{steps} step{'s' * (steps != 1)} and {apps} connector{'s' * (apps != 1)}"
    return [*found, Item("azure_functions", "Code", version, text,
                            change="keep" if version == running else "update" if running else "create")]


def _warnings(pipeline: Pipeline, said: Mapping[str, Any], unsure: str, guess: Price, seen: _Seen) -> Iterator[str]:
    yield guess.counts
    yield (f"Each function may run {brake.limit(pipeline):,} times a day. Past that the pipeline turns itself off, "
           "and only you can turn it on again.")
    if seen.stopped:
        yield "This pipeline is turned off now. This turns it on again."
    if unsure:
        yield f"Azure could not check this list yet: {unsure} Racky asks again before it creates anything else."
    for one in said.get("diagnostics") or ():
        yield f"Azure says: {' '.join(str(one.get('message')).split())[:300]}"
    for one in said.get("changes") or ():
        if one["changeType"] == "Unsupported":
            why = one.get("unsupportedReason") or "it does not say why"
            yield f"Azure cannot tell what would change in {one['resourceId'].rpartition('/')[2]}: {why}"
