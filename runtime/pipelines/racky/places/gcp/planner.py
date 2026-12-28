"""O plano: o que o pipeline pede, o que já existe no projeto e o que falta. Só lê.

`make` faz o rascunho do trabalho que falta agora, e `plan` o põe em palavras. O `create` faz o rascunho de novo e só começa se ele ainda
couber no que a pessoa aprovou.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass

from racky.model import Pipeline
from racky.places import repair
from racky.places.base import Account, Deployment, Item, NotApproved, Plan
from racky.places.gcp import listing, look, packages, ports
from racky.places.gcp import names as naming
from racky.places.gcp.api import Google
from racky.places.gcp.clear import leaving
from racky.places.gcp.look import Thing, World
from racky.places.gcp.price import price
from racky.places.gcp.recipe import APIS, IMAGES, Act, Recipe
from racky.places.gcp.session import CHANGED, COMMANDS, Order, Session
from racky.ports import PlaceError

_GARDEN = "https://console.cloud.google.com/agent-platform/publishers/anthropic/model-garden"
_SHARING = "https://docs.cloud.google.com/gemini/platform/models/capabilities/request-response-logging"


@dataclass(frozen=True, slots=True)
class Live:
    """O que o pipeline diz de si mesmo agora, no State dele."""

    code: str = ""       # o SHA-256 do código que trabalha; vazio quando nunca subiu
    paused: bool = False
    tick: str = ""       # muda a cada batida do relógio


@dataclass(frozen=True, slots=True)
class Draft:
    recipe: Recipe
    world: World
    off: list[str]                   # serviços que o projeto ainda não ligou
    agent: bool                      # a conta do próprio Pub/Sub ainda não tem o que precisa, e talvez nem exista
    acts: list[tuple[Act, Order]]    # o que falta ou está diferente
    stale: dict[Thing, list[Order]]  # o que nenhuma parte usa mais
    live: Live

    def commands(self) -> list[Order]:
        """Tudo o que vai rodar, na ordem."""
        first = [self.recipe.turn_on(self.off)] if self.off else []
        first += [self.recipe.make_agent()] if self.agent else []
        return [*first, *(order for _, order in self.acts), *(order for orders in self.stale.values() for order in orders)]


def plan(session: Session, pipeline: Pipeline, content: dict[str, bytes], account: Account, current: Deployment | None) -> Plan:
    region = pipeline.region or ""
    if account.problem:
        raise PlaceError(account.problem)
    if current and (current.account.id, current.region) != (account.id, region):
        raise PlaceError(f"This pipeline is already in {current.region}, in {current.account.name}. Remove it there first.")
    google = session.google(account)
    if not google.call("billing", "GET", f"projects/{account.id}/billingInfo").json().get("billingEnabled"):
        raise PlaceError("This project has no billing account, so Google does not let anything be created in it.")
    things = current.things if current else ()
    draft = make(google, pipeline, content, account, region, ((one["kind"], one["name"]) for one in things))
    recipe, live = draft.recipe, draft.live
    commands = [str(one) for one in draft.commands()]
    files = {name: text for name, text in recipe.files.items() if any(line.endswith(f" < {name}") for line in commands)}
    guess = price(pipeline, region, sum(key.startswith("secret:") for key in recipe.names))
    warnings = [*_warnings(draft), guess.counts, "This pipeline is paused, and stays paused after this." if live.paused else ""]
    does = "code" if live.code not in ("", recipe.code.sha256) and not commands else "create"
    items = [listing.code(pipeline, recipe.code.version, "update")] if does == "code" else _items(draft)
    return Plan("gcp", pipeline.name, account, region, recipe.code.version, tuple(items), guess.words, tuple(filter(None, warnings)), does,
                files={COMMANDS: "".join(f"{line}\n" for line in commands), **files},
                facts={"names": dict(recipe.names), "things": [dict(one) for one in things], "running": live.code}, code=recipe.code.sha256,
                steps=tuple(_steps(draft)))


def make(google: Google, pipeline: Pipeline, content: dict[str, bytes], account: Account, region: str, made: Iterable[Thing]) -> Draft:
    """`made` é o que já foi criado para este pipeline."""
    number = _number(google, account.id)
    names = naming.names(pipeline, account.id, number, region)
    recipe = Recipe(pipeline, names, account.person, packages.code(content))
    on = look.turned_on(google, number, APIS | IMAGES | recipe.apis)
    runs_here(google, account.id, region, on)
    world = World(google, names, on)
    things = list(dict.fromkeys(act.thing for act in recipe.acts))
    world.look(things, [act.thing for act in recipe.acts if act.grant])
    look.refuse_others(world, things, pipeline.name, region)
    acts = [(act, order) for act in recipe.acts if (order := act.todo(world))]
    agent = any(act.grant and act.grant.member == recipe.agent for act, _ in acts)
    stale = dict(leaving(world, recipe.order, pipeline.name, names, [thing for thing in made if thing not in things], things))
    return Draft(recipe, world, [name for name in recipe.apis if name not in on], agent, acts, stale, _live(google, pipeline.name, names, world))


def again(google: Google, pipeline: Pipeline, content: dict[str, bytes], plan: Plan) -> Draft:
    """O rascunho de agora, para um plano que já tem o sim da pessoa. O código deste plano já pode estar lá, se uma tentativa parou no fim."""
    draft = make(google, pipeline, content, plan.account, plan.region, ((one["kind"], one["name"]) for one in plan.facts["things"]))
    if draft.live.code not in (plan.facts["running"], plan.code) or dict(draft.recipe.names) != dict(plan.facts["names"]):
        raise NotApproved(CHANGED)
    return draft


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


def _live(google: Google, pipeline: str, names: Mapping[str, str], world: World) -> Live:
    """Quem diz a versão é o State: um conserto troca o código sem publicar nada, e uma publicação que não subiu deixa a anterior atendendo."""
    worker = world.get("service", names["worker"])
    if worker is None or world.get("database", names["database"]) is None:
        return Live()
    state = ports.FirestoreState(google, f"projects/{names['project']}/databases/{names['database']}/documents", pipeline)
    code, paused, health = (state.get("meta", key) for key in ("code", "paused", "health"))
    return Live(code.data["sha256"] if code and worker.get("latestReadyRevision") else "", paused is not None, health.version if health else "")


def _steps(draft: Draft) -> Iterator[dict[str, str]]:
    """Os termos do modelo só a pessoa pode aceitar."""
    names = draft.recipe.names
    if draft.recipe.repairs and draft.world.get("job", names[f"job:{repair.THINK}"]) is None:
        yield {"title": "Open Model Garden", "url": f"{_GARDEN}/{repair.MODEL}?project={names['project']}",
               "text": f"Before the first fix, press Enable on the page of {repair.TITLE}. That accepts its terms."}
        yield {"title": "See how to share", "url": _SHARING,
               "text": f"Then let Google show Anthropic what goes to {repair.TITLE}, which this model asks for. Use the location global."}


def _warnings(draft: Draft) -> Iterator[str]:
    """O que não dá para desfazer, e o que a pessoa ainda tem de fazer."""
    recipe = draft.recipe
    if recipe.repairs:
        yield repair.promise(recipe.pipeline)
        yield repair.ALONE
    if any(act.kind == "database" for act, _ in draft.acts):
        yield (f"The free database of this project will be created in {recipe.names['region']}. Google never moves it, and every pipeline of this "
               "project uses it.")
    lost = [name for kind, name in draft.stale if kind == "secret"]
    if lost:
        yield f"{listing.words(lost, most=len(lost))} {'leaves' if len(lost) == 1 else 'leave'} your account for good, because nothing uses it any more."


def _items(draft: Draft) -> Iterator[Item]:
    recipe, world, pipeline, names = draft.recipe, draft.world, draft.recipe.pipeline, draft.recipe.names
    if draft.off:
        titles = listing.words([recipe.apis[name] for name in draft.off], most=len(draft.off))
        yield Item("gcp", "Google services", titles, "Turned on for this project. Free, and they stay on if you remove the pipeline")
    waiting = {act.line for act, _ in draft.acts}
    for thing, text in listing.lines(recipe).items():
        yield listing.item(thing, text, change="create" if world.get(*thing) is None else "update" if thing in waiting else "keep")
    there = {key.partition(":")[2]: name for key, name in names.items() if key.startswith("secret:") and world.get("secret", name)}
    yield from listing.connections(pipeline, [connection for connection, name in there.items() if world.filled(name)])
    open = "receiver" in names and world.get("service", names["receiver"]) is not None
    yield from listing.doors(pipeline, [node.id for node in pipeline.nodes if open and naming.webhook(node.id) in there])
    running = draft.live.code
    yield listing.code(pipeline, recipe.code.version, "create" if not running else "keep" if running == recipe.code.sha256 else "update")
    for thing in draft.stale:
        yield listing.item(thing, "Nothing in the pipeline uses it any more", change="delete")
