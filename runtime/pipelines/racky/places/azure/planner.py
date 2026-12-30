"""O plano: o que o pipeline pede, o que já existe na assinatura e o que o Azure diz que faria com o molde. Só lê."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import tempfile
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from racky.model import EVENTS_PER_DAY, Pipeline
from racky.places import package, repair
from racky.places.azure import clear, fix, listing, wheels
from racky.places.azure import names as named
from racky.places.azure.arm import Arm
from racky.places.azure.listing import Part, Person, long_nodes
from racky.places.azure.price import Price, price
from racky.places.azure.session import Session, reason
from racky.places.base import Account, CommandFailed, Deployment, Item, Plan
from racky.ports import PlaceError

INFRA = Path(__file__).parent / "infra"
SIZES = {"live": (512, 2), "runs": (512, 4)}  # MB por máquina, e quantas máquinas no máximo para cada função. Passo pesado é `runs: job`
PLAYWRIGHT = "1.66.0"                         # a mesma versão na imagem e no pacote
LANGUAGE = b"--only-binary :all:\nazure-functions==2.4.0\ntzdata==2026.6\n"  # o que o Azure instala. A máquina dele pode não ter os fusos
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
    fix: fix.Seen           # o conserto com o Mac fechado


def plan(session: Session, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
    region = pipeline.region or ""
    if account.problem:
        raise PlaceError(account.problem)
    if current and (current.account.id, current.region) != (account.id, region):
        raise PlaceError(f"This pipeline is already in {current.region}, in {current.account.name}. Remove it there first.")
    names, person = named.names(account.id, pipeline.name), session.person(account)
    at = {what: named.address(account.id, names, what).lower() for what in names}
    seen = _look(session, pipeline, account.id, region, names, at, current.names if current else {})
    model = seen.fix.model
    fixing = named.fix(account.id, pipeline.name) if model else {}
    parts = listing.parts(pipeline, account.id, names | fixing, person, *SIZES[pipeline.mode])
    files = _files(pipeline, account.id, region, names, person, model)
    template = hashlib.sha256("\0".join(files.values()).encode()).hexdigest()[:16]
    infra = current is None or current.names.get("template") != template or not all(part.there(seen.there) for part in parts)
    said, unsure = _ask(session, pipeline.name, account.id, region, files, seen) if infra else ({}, "")
    code = content(pipeline)
    guess, version = price(pipeline, region, SIZES[pipeline.mode][0], model is not None), package.version(code)
    budget = guess.alarm if "@" in person.name else 0
    heavy = bool(long_nodes(pipeline))
    stale = [named.address(account.id, names, what) for what in named.HEAVY if at[what] in seen.there and not heavy]
    kept, things = (dict(current.names), current.things) if current else ({}, ())
    kept = {name: value for name, value in kept.items() if model or name not in (*named.FIX, "claude")}
    running = current.version if current and {at["app"], at["storage"]} <= seen.there else ""
    engine = _engine(pipeline, code, fix.told(fixing["queues"]) if model else {})
    every = [*_before(seen, names), *listing.compare(said, parts, person, seen.there),
             *listing.sign_ins(pipeline, _done("sign-in", things, at["vault"] in seen.there)),
             *listing.doors(pipeline, _done("address", things, bool(running))),
             *fix.lines(seen.fix),
             *_budget(names, person, seen, budget),
             *(Item("azure_container_apps", "Not used any more", id.rpartition("/")[2], "No step needs it now", change="delete")
               for id in stale)]
    steps, apps = sum(node.kind == "step" for node in pipeline.nodes), len(pipeline.connectors)
    published = Item("azure_functions", "Code", version, f"{steps} step{'s' * (steps != 1)} and {apps} connector{'s' * (apps != 1)}",
                     change="keep" if version == running else "update" if running else "create")
    ready = current is not None and current.state == "ready"
    only_code = ready and not infra and all(item.change == "keep" for item in every)
    facts = {
        "names": {**kept, **{name: value for name, value in names.items() if heavy or name not in named.HEAVY}, **fixing,
                  **({"claude": model.claude} if model else {})},
        "running": running, "code": current.code if current and running else "", "address": current.address if current else "",
        "things": [dict(thing) for thing in things], "person": dataclasses.asdict(person), "template": template, "infra": infra,
        "checked": not unsure, "off": list(seen.off), "purge": seen.held, "orphans": list(seen.orphans), "stale": stale,
        **({"fix": {"claude": model.claude, "granted": seen.fix.granted}} if model else {}),
        **({"unfix": seen.fix.gone} if seen.fix.gone else {}),
        "budget": 0 if seen.budget else budget, "ready": ready, "engine": engine, "publish": not running or kept.get("engine") != engine,
    }
    return Plan("azure", pipeline.name, account, region, version, (published,) if only_code else (*every, published), guess.words,
                tuple(_warnings(pipeline, said, unsure, guess, seen, names["vault"])), does="code" if only_code else "create", files=files, facts=facts,
                code=package.digest(code), steps=(fix.STEP,) if repair.cap(pipeline) and not model else ())


def _done(kind: str, things: Iterable[Mapping[str, str]], there: bool) -> set[str]:
    """O que já foi feito deste tipo, enquanto ainda existe quem guarde."""
    return {thing["name"] for thing in things if there and thing["kind"] == kind and thing["state"] == "made"}


def _engine(pipeline: Pipeline, code: Mapping[str, bytes], told: Mapping[str, bytes]) -> str:
    """O que só muda publicando no Azure: o motor, se existe a função que recebe, e onde estão as filas do conserto. O resto do código o
    próprio motor troca no ar."""
    fixed = {name: data for name, data in code.items() if not name.startswith(("pipeline/", "racky/library/"))}
    return package.version(fixed | {"receive": b"yes" if listing.receives(pipeline) else b"no"} | told)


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
    """O código com os pacotes dele e, na raiz, os três arquivos que o Azure procura. A versão do pipeline sai daqui."""
    return {**wheels.ready(package.files(pipeline, "azure")), "requirements.txt": LANGUAGE,
            **{name: (INFRA / name).read_bytes() for name in ("host.json", "function_app.py")}}


def _look(session: Session, pipeline: Pipeline, account: str, region: str, names: Mapping[str, str], at: Mapping[str, str],
          have: Mapping[str, str]) -> _Seen:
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
    fixing = fix.look(arm, account, pipeline.name, repair.cap(pipeline) > 0, have, there)
    off = arm.off([*_SERVICES, *(["Microsoft.App"] if fixing.model or long_nodes(pipeline) else [])])
    return _Seen(there | {fixing.role.lower()} - {""}, tuple(off), (*_orphans(arm, account, names, there), *fixing.orphans),
                 at["vault"] not in there and arm.deleted_vault(names["vault"], region), bool(group) and arm.budget(names["group"]), fixing)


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


def _files(pipeline: Pipeline, account: str, region: str, names: Mapping[str, str], person: Person,
           fixer: fix.Fix | None) -> dict[str, str]:
    """O molde e os parâmetros, exatos: é isto que o `create` manda. Nenhum segredo passa por aqui."""
    memory, instances = SIZES[pipeline.mode]
    given: dict[str, Any] = {
        "location": region, "pipeline": pipeline.name, "names": dict(names), "person": {"id": person.id, "type": person.kind},
        "python": wheels.PYTHON, "functions": {"memory": memory, "instances": instances}}
    heavy = long_nodes(pipeline)
    if heavy:  # cinco minutos a mais para o contêiner abrir e instalar os pacotes
        given["job"] = {"timeout": max(node.timeout for node in heavy) + 300, "playwright": PLAYWRIGHT,
                        "browser": any(node.runs == "browser" for node in heavy)}
    parameters = {
        "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#", "contentVersion": "1.0.0.0",
        "parameters": {name: {"value": value} for name, value in given.items()}}
    stack = (INFRA / "stack.json").read_text(encoding="utf-8")
    if fixer:
        extra = (INFRA / "repair.json").read_text(encoding="utf-8")
        stack = fix.stacked(stack, extra, fixer, account, pipeline.name, region, names, wheels.PYTHON)
    return {"stack.json": stack, "parameters.json": json.dumps(parameters, indent=2)}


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


def _budget(names: Mapping[str, str], person: Person, seen: _Seen, budget: int) -> list[Item]:
    if not budget:
        return []
    text = f"E-mails {person.name} when a month passes {budget // 2} and {budget}, in the money of your bill. It stops nothing"
    return [Item("azure_monitor", "Budget", names["group"], text, change="keep" if seen.budget else "create")]


def _warnings(pipeline: Pipeline, said: Mapping[str, Any], unsure: str, guess: Price, seen: _Seen, vault: str) -> Iterator[str]:
    yield guess.counts
    limit = pipeline.limits.get("events_per_day", EVENTS_PER_DAY)
    yield f"After {limit:,} events in a day this pipeline pauses and asks you. What arrives waits, none lost."
    if repair.cap(pipeline):
        yield from (repair.promise(pipeline), repair.ALONE) if seen.fix.model else (fix.MISSING,)
    if seen.held:
        yield f"The deleted Key Vault {vault} is erased for good, with every sign-in that was in it. This cannot be undone."
    if unsure:
        yield f"Azure could not check this list yet: {unsure} Racky asks again before it creates anything else."
    for one in said.get("diagnostics") or ():
        yield f"Azure says: {' '.join(str(one.get('message')).split())[:300]}"
    for one in said.get("changes") or ():
        if one["changeType"] == "Unsupported":
            why = one.get("unsupportedReason") or "it does not say why"
            yield f"Azure cannot tell what would change in {one['resourceId'].rpartition('/')[2]}: {why}"
