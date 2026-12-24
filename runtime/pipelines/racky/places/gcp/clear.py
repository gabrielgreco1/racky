"""Tira um pipeline do Google Cloud, ou uma parte que ele não usa mais.

Só sai o que está no registro do pipeline, existe e tem o nosso rótulo. O resto da conta nem é olhado.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Collection, Iterator, Mapping

from racky.places.base import CommandFailed, Deployment, Item, NotApproved, Plan, Say, SignInNeeded
from racky.places.gcp import budget, listing, look
from racky.places.gcp.listing import PARTS, thing
from racky.places.gcp.look import World
from racky.places.gcp.recipe import APIS, IMAGES, binding, deletion
from racky.places.gcp.session import COMMANDS, Order, Session, ordering, reason
from racky.ports import PlaceError, Unavailable

_DATA = ("database", "bucket")
_ABOUT = {  # o que acontece com cada coisa
    "clock": "Stops waking the pipeline", "receiver": "Its address stops answering", "worker": "Stops, even in the middle of a step",
    "job": "Stops, even in the middle of a step", "topic": "Topic and subscription. Work still waiting there is lost",
    "dead": "Topic and subscription. What never worked is lost", "secret": "Erased for good", "repository": "The copy of the browser image",
    "receive_account": "Loses every permission it had", "call_account": "Loses every permission it had",
    "work_account": "Loses every permission it had", "database": "What already ran and where each app stopped are erased for good",
    "bucket": "Every file is erased for good",
}
_LONG = {"database": 900, "bucket": 7200}  # segundos. Os arquivos saem um por um, e um pipeline movimentado guarda centenas de milhares
_GONE = re.compile(r"NOT_FOUND|not found|could not be found|does not exist|matched no objects|HTTPError 404")


def leaving(world: World, order: Callable[..., Order], pipeline: str, names: Mapping[str, str], keys: Collection[str]
            ) -> Iterator[tuple[str, list[Order]]]:
    """Os comandos que tiram cada uma destas coisas, na ordem de apagar. As chaves são as de `names`."""
    turns = list(PARTS)
    world.look(piece for key in keys for piece in _pieces(names, key))
    for key in sorted(keys, key=lambda key: (turns.index(key.partition(":")[0]), key)):
        there = [piece for piece in _pieces(names, key) if world.get(*piece) is not None and world.ours(*piece, pipeline)]
        if there:
            back = _take_back(world, order, names, key, keys) if key.endswith("_account") else ()
            yield key, [*back, *(order(*deletion(*piece, names), timeout=_LONG.get(piece[0], 300)) for piece in there)]


def plan(session: Session, pipeline: str, deployment: Deployment, data: bool) -> Plan:
    work = _every(session, pipeline, deployment, data)
    items = tuple(item for item, _ in work)
    stays = any(item.change == "keep" and item.keeps for item in items)
    return Plan("gcp", pipeline, deployment.account, deployment.region, deployment.version, items,
                "A few cents a month for what stays" if stays else "Nothing after this", does="remove",
                files={COMMANDS: "".join(f"{order}\n" for _, orders in work for order in orders)}, facts={"data": data})


def remove(session: Session, plan: Plan, deployment: Deployment, say: Say) -> None:
    every = functools.partial(_every, session, plan.pipeline, deployment, plan.facts["data"])
    work = [(item, orders) for item, orders in every() if orders]
    session.check(order for _, orders in work for order in orders)

    def gone() -> None:
        left = [f"{item.service} {item.name}" for item, orders in every() if orders]
        if left:
            raise Unavailable(f"Google still shows {listing.words(left, most=len(left))}.")

    try:
        for item, orders in work:
            say(f"Deleting {item.service} {item.name}{'. With many files this takes a while' if item.service == PARTS['bucket'].service else ''}")
            for order in orders:
                session.patiently(functools.partial(_delete, session, order), say)
        if work:
            say("Checking that nothing was left behind")
            session.patiently(gone, say)
    except (SignInNeeded, NotApproved):
        raise
    except PlaceError as error:
        raise PlaceError(f"{reason(error)} What was not removed yet is still in your account. Remove the pipeline again to go on.") from error


def _every(session: Session, pipeline: str, deployment: Deployment, data: bool) -> list[tuple[Item, list[Order]]]:
    """Cada linha com os comandos dela: o que já saiu não aparece, e o que fica não tem nenhum."""
    google, names = session.google(deployment.account), deployment.names
    on = look.turned_on(google, names["number"], APIS | IMAGES)
    world, order = World(google, names, on), ordering(deployment.account.id, deployment.account.person)
    keys = [key for key in names if listing.part(key) and (data or key not in _DATA)]
    goes = dict(leaving(world, order, pipeline, names, keys))
    found = [(listing.item(names, key, _ABOUT[key.partition(":")[0]], change="delete", keeps=key in _DATA), orders)
             for key, orders in goes.items()]
    for key in _DATA:
        if key not in goes and world.get(*thing(names, key)) is not None:
            text = "Stays: Racky did not write everything that is in it" if data else "Stays, with everything in it"
            found.append((listing.item(names, key, text, change="keep", keeps=True), []))
    limits = budget.removal(google, names, on, pipeline)
    return found + [(item, [order("billing", "budgets", "delete", name)] if name else []) for item, name in limits]


def _pieces(names: Mapping[str, str], key: str) -> list[tuple[str, str]]:
    """A assinatura de um tópico tem o nome dele, e sai antes."""
    kind, name = thing(names, key)
    return [("subscription", name), (kind, name)] if kind == "topic" else [(kind, name)]


def _take_back(world: World, order: Callable[..., Order], names: Mapping[str, str], key: str, keys: Collection[str]) -> Iterator[Order]:
    """As permissões da conta no que fica: apagar só a conta as deixaria lá por semanas."""
    member = f"serviceAccount:{thing(names, key)[1]}"
    stays = [("project", names["project"]), *(thing(names, one) for one in ("bucket", "topic") if one not in keys)]
    for kind, name in stays:
        for grant in sorted(world.grants(kind, name), key=lambda grant: (grant.role, grant.when)):
            if grant.member == member:
                yield order(*binding("remove", kind, name, names, grant))


def _delete(session: Session, order: Order) -> None:
    try:
        session.change(order)
    except CommandFailed as error:
        if not _GONE.search(error.said):  # já tinha saído
            raise
