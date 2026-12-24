"""O plano: o que o pipeline pede, o que já existe no projeto e o que falta. Só lê.

`make` faz o rascunho do trabalho que falta agora, e `plan` o põe em palavras. O `create` faz o rascunho de novo e só começa se ele ainda
couber no que a pessoa aprovou.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Iterator, Mapping
from dataclasses import astuple, dataclass, replace

from racky.model import Pipeline
from racky.places import package
from racky.places.base import Account, Deployment, Item, Plan
from racky.places.gcp import budget, listing, look, packages, ports
from racky.places.gcp import names as naming
from racky.places.gcp.api import Google
from racky.places.gcp.clear import leaving
from racky.places.gcp.containers import Code
from racky.places.gcp.look import World
from racky.places.gcp.price import price
from racky.places.gcp.recipe import APIS, IMAGES, Act, Recipe
from racky.places.gcp.session import COMMANDS, Order, Session
from racky.ports import PlaceError


@dataclass(frozen=True, slots=True)
class Live:
    """O que o pipeline diz de si mesmo agora, no State dele."""

    version: str = ""    # a do código que trabalha; vazia quando nunca subiu
    paused: bool = False
    tick: str = ""       # muda a cada batida do relógio


@dataclass(frozen=True, slots=True)
class Draft:
    recipe: Recipe
    world: World
    off: list[str]                 # serviços que o projeto ainda não ligou
    agent: bool                    # a conta do próprio Pub/Sub ainda não tem o que precisa, e talvez nem exista
    acts: list[tuple[Act, Order]]  # o que falta ou está diferente
    stale: dict[str, list[Order]]  # o que nenhuma parte usa mais, com a chave que tinha
    live: Live

    def commands(self) -> list[Order]:
        """Tudo o que vai rodar, na ordem."""
        first = [self.recipe.turn_on(self.off)] if self.off else []
        first += [self.recipe.make_agent()] if self.agent else []
        return [*first, *(order for _, order in self.acts), *(order for orders in self.stale.values() for order in orders)]


def plan(session: Session, pipeline: Pipeline, account: Account, current: Deployment | None) -> Plan:
    region, old = pipeline.region or "", current.names if current else {}
    if account.problem:
        raise PlaceError(account.problem)
    if current and (current.account.id, current.region) != (account.id, region):
        raise PlaceError(f"This pipeline is already in {current.region}, in {current.account.name}. Remove it there first.")
    google = session.google(account)
    paid = google.call("billing", "GET", f"projects/{account.id}/billingInfo").json()
    if not paid.get("billingEnabled"):
        raise PlaceError("This project has no billing account, so Google does not let anything be created in it.")
    draft = make(google, pipeline, account, region, old)
    recipe, billing = draft.recipe, paid["billingAccountName"]
    guess = price(pipeline, region, sum(key.startswith("secret:") for key in recipe.names))
    limit = budget.limit(google, recipe.names, billing, recipe.apis.keys() - set(draft.off), pipeline.name, guess.most)
    commands = [str(one) for one in (*draft.commands(), *([limit.ask] if limit.ask else ()))]
    texts = {**recipe.files, budget.FILE: limit.body}
    files = {name: text for name, text in texts.items() if any(line.endswith(f" < {name}") for line in commands)}
    warnings = [guess.counts, limit.warning, "This pipeline is paused, and stays paused after this." if draft.live.paused else ""]
    facts = {"names": dict(recipe.names), "old": dict(old), "running": draft.live.version, "billing": billing,
             "limit": list(astuple(limit.ask)) if limit.ask else None}
    return Plan("gcp", pipeline.name, account, region, recipe.code.version, tuple(_items(draft, limit.item, old)), guess.words,
                tuple(filter(None, warnings)), files={COMMANDS: "".join(f"{line}\n" for line in commands), **files}, facts=facts)


def make(google: Google, pipeline: Pipeline, account: Account, region: str, old: Mapping[str, str]) -> Draft:
    """`old` são os nomes do que já foi criado para este pipeline."""
    number = _number(google, account.id)
    names = naming.names(pipeline, account.id, number, region)
    content = package.files(pipeline, "gcp")
    code = Code(package.version(content), hashlib.sha256(package.pack(content)).hexdigest(), packages.place(content))
    recipe = Recipe(pipeline, names, account.person, code)
    on = look.turned_on(google, number, APIS | IMAGES)
    runs_here(google, account.id, region, on)
    world = World(google, names, on)
    things = list(dict.fromkeys((act.kind, act.name) for act in recipe.acts))
    world.look(things, [(act.kind, act.name) for act in recipe.acts if act.grant])
    look.refuse_others(world, things, pipeline.name, region)
    acts = [(act, order) for act in recipe.acts if (order := act.todo(world))]
    agent = any(act.grant and act.grant.member == recipe.agent for act, _ in acts)
    unused = [key for key in old if listing.part(key) and key not in names]
    stale = dict(leaving(world, recipe.order, pipeline.name, old, unused))
    return Draft(recipe, world, [name for name in recipe.apis if name not in on], agent, acts, stale, _live(google, names, world))


def runs_here(google: Google, project: str, region: str, on: Collection[str]) -> None:
    """Nem toda região tem os três. Só dá para perguntar com o serviço ligado: por isso o `create` pergunta de novo, depois de ligar."""
    path = f"projects/{project}/locations"
    for api, service, where, title in (("firestore", "firestore", path, "Firestore"), ("run", "run_v1", f"v1/{path}", "Cloud Run"),
                                       ("cloudscheduler", "scheduler", path, "Cloud Scheduler")):
        if api in on and region not in {one["locationId"] for one in look.pages(google, service, where, "locations")}:
            raise PlaceError(f"{title} does not run in {region or 'that region'}. Try another one, like us-central1 or southamerica-east1.")


def _number(google: Google, project: str) -> str:
    said = look.read(google, "projects", f"projects/{project}")
    if said is None or said.get("lifecycleState") != "ACTIVE":
        raise PlaceError(f"The project {project} is not there any more.")
    return str(said["projectNumber"])


def _live(google: Google, names: Mapping[str, str], world: World) -> Live:
    """Quem diz a versão é o State: um conserto troca o código sem publicar nada, e uma publicação que não subiu deixa a anterior atendendo."""
    worker = world.get("service", names["worker"])
    if worker is None or world.get("database", names["database"]) is None:
        return Live()
    state = ports.FirestoreState(google, f"projects/{names['project']}/databases/{names['database']}/documents")
    code, paused, health = (state.get("meta", key) for key in ("code", "paused", "health"))
    version = look.marks(worker).get("racky-version", "") if look.ready(worker) else ""
    if code and worker.get("latestReadyRevision"):
        version = code.data["version"]
    return Live(version, paused is not None, health.version if health else "")


def _items(draft: Draft, limit: Item | None, old: Mapping[str, str]) -> Iterator[Item]:
    recipe, running = draft.recipe, draft.live.version
    if draft.off:
        titles = listing.words([recipe.apis[name] for name in draft.off], most=len(draft.off))
        yield Item("gcp", "Google services", titles, "Turned on for this project. Free, and they stay on if you remove the pipeline")
    waiting = {id(act) for act, _ in draft.acts}
    code = {id(act) for act, _ in draft.acts if _only_code(draft.world, act)}
    for key, item in listing.lines(recipe).items():
        acts = {id(act) for act in recipe.acts if act.line == key}
        new = draft.world.get(*listing.thing(recipe.names, key)) is None
        yield replace(item, change="create" if new else "update" if acts & waiting - code else "keep")
    if limit:
        yield limit
    changed = code or running != recipe.code.version
    yield listing.code(recipe.pipeline, recipe.code.version, "create" if not running else "update" if changed else "keep")
    for key in draft.stale:
        yield listing.item(old, key, "Nothing in the pipeline uses it any more", change="delete")


def _only_code(world: World, act: Act) -> bool:
    """Um contêiner igual, só com outra versão dentro: quem conta isso é a linha "Code", uma vez só."""
    there = world.get(act.kind, act.name)
    if act.grant or there is None or "racky-version" not in act.marks:
        return False
    return look.ready(there) and look.marks(there).get("racky-shape") == act.marks["racky-shape"]
