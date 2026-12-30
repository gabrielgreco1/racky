"""Tira um pipeline do Google Cloud, ou uma parte que ele não usa mais.

Só sai o que está no registro do pipeline, ou tem o nosso rótulo com o nome dele, e ainda existe. O que fica é lido da conta e devolvido.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import replace

from racky.engine.opening import GOODBYE, closing
from racky.model import Connector
from racky.places.base import CommandFailed, Deployment, Item, NotApproved, Plan, Save, Say, SignInNeeded
from racky.places.gcp import listing, look, record
from racky.places.gcp.listing import DATA, PARTS
from racky.places.gcp.look import SHARED, Thing, World
from racky.places.gcp.names import webhook
from racky.places.gcp.recipe import APIS, IMAGES, binding, deletion
from racky.places.gcp.session import CHANGED, COMMANDS, PATIENCE, Order, Session, ordering, reason
from racky.ports import PlaceError

FOUND = "Found, made by Racky"
_OPEN = ("bucket", "topic", "secret")  # onde as contas do pipeline recebem permissão, além do projeto
_LONG = {"documents": 3600, "bucket": 7200}  # segundos. Os arquivos saem um por um, e um pipeline movimentado guarda centenas de milhares
_GONE = re.compile(r"NOT_FOUND|not found|could not be found|does not exist|matched no objects|HTTPError 404")


def leaving(world: World, order: Callable[..., Order], pipeline: str, names: Mapping[str, str], goes: Collection[Thing],
            stays: Iterable[Thing]) -> Iterator[tuple[Thing, list[Order]]]:
    """Os comandos que tiram cada uma destas coisas, na ordem de apagar. O que não existe mais, ou não tem o nosso rótulo, não sai. `stays` é o que
    pode ter ficado com uma permissão de quem sai: apagar só a conta a deixaria lá por semanas."""
    world.look(goes)
    turns, open = list(PARTS), [("project", names["project"]), *(thing for thing in stays if thing[0] in _OPEN and thing not in goes)]
    for thing in sorted(goes, key=lambda thing: (turns.index(thing[0]), thing[1])):
        if thing[0] not in SHARED and world.get(*thing) is not None and world.ours(*thing, pipeline):
            given = [(where, grant) for where in open for grant in world.grants(*where)] if thing[0] == "account" else []
            back = sorted((binding("remove", *where, names, grant) for where, grant in given if grant.member == f"serviceAccount:{thing[1]}"))
            yield thing, [order(*one, timeout=_LONG.get(thing[0], 300)) for one in (*back, *deletion(*thing, names))]


def plan(session: Session, pipeline: str, deployment: Deployment, data: bool) -> Plan:
    work = _every(session, pipeline, deployment, data).values()
    items = tuple(item for item, _ in work)
    stays = any(item.change == "keep" and item.keeps for item in items)
    warnings = ("Work that is still waiting is lost, and so is what the apps send from now on.",
                *(["Everything this pipeline stored is erased for good. It cannot be undone."] if data else []))
    return Plan("gcp", pipeline, deployment.account, deployment.region, deployment.version, items,
                "A few cents a month for what stays" if stays else "Nothing after this", warnings, "remove",
                files={COMMANDS: "".join(f"{order}\n" for _, orders in work for order in orders)},
                facts={"data": data, "things": [dict(one) for one in deployment.things]}, code=deployment.code)


def remove(session: Session, plan: Plan, deployment: Deployment, say: Say, save: Save) -> list[Item]:
    """Uma coisa que não sai não segura as outras. Um login que venceu, ou um sim que não vale mais, para tudo."""
    if (deployment.pipeline, deployment.account.id, deployment.region) != (plan.pipeline, plan.account.id, plan.region):
        raise NotApproved(CHANGED)
    every = functools.partial(_every, session, plan.pipeline, deployment, plan.facts["data"])
    work = {thing: (item, orders) for thing, (item, orders) in every().items() if orders}
    session.check(order for _, orders in work.values() for order in orders)
    left, why, done = {(one["kind"], one["name"]): one for one in deployment.things}, dict[Thing, str](), set[Thing]()

    def now() -> Deployment:
        return replace(deployment, state="removing", things=tuple(left.values()))
    save(now())
    apps = _goodbye(session, deployment, say) if ("service", deployment.names["worker"]) in work else []
    for thing, (item, orders) in work.items():
        say(f"Deleting {item.service} {item.name}{'. With many files this takes a while' if item.keeps else ''}")
        until = session.now() + (60 if why else PATIENCE)  # vinte coisas presas pelo mesmo motivo não podem levar horas
        try:
            for order in orders:
                session.patiently(functools.partial(_delete, session, order), say, until)
        except (SignInNeeded, NotApproved):
            raise
        except PlaceError as error:
            why[thing] = reason(error)
            continue
        done.add(thing)
        left.pop(thing, None)
        save(now())
    say("Checking what is still in your account")
    until = session.now() + PATIENCE
    while (still := every(done)).keys() & done and session.now() < until:
        session.sleep(5)  # algumas listas do Google ainda mostram por um tempo o que já saiu
    left = {thing: one for thing, one in left.items() if thing in still}
    save(now())
    if not plan.facts["data"] and ("bucket", deployment.names["bucket"]) in still:  # outro Mac tem de saber de quem são os dados que ficam
        record.write(session.connect(deployment).files, now())
    return [*(replace(item, detail=f"Not deleted. {why[thing]}") if thing in why else item for thing, (item, _) in still.items()), *apps]


def _every(session: Session, pipeline: str, deployment: Deployment, data: bool, done: Collection[Thing] = ()) -> dict[Thing, tuple[Item, list[Order]]]:
    """Cada linha com os comandos dela: o que já saiu não aparece, e o que fica não tem nenhum."""
    google, names = session.google(deployment.account), deployment.names
    world = World(google, names, look.turned_on(google, names["number"], APIS | IMAGES))
    known = [(one["kind"], one["name"]) for one in deployment.things]
    every = sorted(dict.fromkeys([*known, *world.labelled(pipeline)]), key=lambda thing: list(PARTS).index(thing[0]))
    world.look(every)
    # A regra que apaga os vencidos do Firestore leva minutos para sair, e sem documento nenhum ela não é nada.
    things = [thing for thing in every if (there := world.get(*thing)) is not None and not (thing in done and there.get("empty"))]
    order = ordering(deployment.account.id, deployment.account.person)
    goes = dict(leaving(world, order, pipeline, names, [thing for thing in things if data or thing[0] not in DATA], things))
    found = {}
    for thing in things:
        gone = PARTS[thing[0]].gone if thing in known else f"{FOUND}. {PARTS[thing[0]].gone}"
        stays = ("Stays: every pipeline of this project uses it" if thing[0] in SHARED else
                 "Stays, with everything in it" if world.ours(*thing, pipeline) else "Stays: it does not have the label of this pipeline any more")
        found[thing] = listing.item(thing, gone if thing in goes else stays, change="delete" if thing in goes else "keep"), goes.get(thing, [])
    return found


def _goodbye(session: Session, deployment: Deployment, say: Say) -> list[Item]:
    """Pede ao próprio pipeline que tire o endereço dele de cada app: é lá que o login está. Devolve o que a pessoa ainda tem de tirar à mão."""
    if "receiver" not in deployment.names:
        return []
    place, until = session.connect(deployment), session.now() + GOODBYE
    try:
        code = place.state.get("meta", "code")
        if code is None:  # nunca chegou a funcionar: nenhum app tem o endereço
            return []
        with record.opened(record.published(place.files, code.data["sha256"])) as pipeline:
            apps = {node.id: pipeline.connectors[node.connector or ""] for node in pipeline.nodes if node.webhook}
            messages = closing(pipeline, code.data["version"])

        def there() -> dict[str, bool]:
            """Os que ainda têm o endereço, e se foi o Racky que pôs."""
            papers = {id: place.secrets.get(webhook(id)) or {} for id in apps}
            return {id: "registered" in paper for id, paper in papers.items()
                    if "registered" in paper or paper.get("address") and (apps[id].receives or {}).get("register") != "api"}
        if any((left := there()).values()):
            say(f"Taking the address of this pipeline out of {listing.words(apps[id].title for id, ours in left.items() if ours)}")
            place.queue.send(messages)
        while any(left.values()) and session.now() < until:
            session.sleep(3)
            left = there()
    except SignInNeeded:
        raise
    except PlaceError as error:
        text = f"The apps that send events may still have this address. Take it out of each one. {reason(error)}"
        return [Item("gcp_run", "Web address", deployment.address, text, change="delete")]
    texts = {True: "It still sends events to this pipeline. Take the address out there", False: "You pasted the address of this pipeline there. Take it out"}
    return [Item(apps[id].logo, apps[id].title, f"/in/{id}", f"{texts[ours]}{_link(apps[id], ours)}", change="delete") for id, ours in left.items()]


def _link(app: Connector, ours: bool) -> str:
    where = (app.receives or {}).get("where") or ours and next(iter(app.docs), "")
    return f": {where}" if where else ""


def _delete(session: Session, order: Order) -> None:
    try:
        session.change(order)
    except CommandFailed as error:
        if not _GONE.search(error.said):  # já tinha saído
            raise
