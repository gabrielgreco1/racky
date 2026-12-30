"""A lista que a pessoa aprova, em linguagem de gente: uma linha por coisa de verdade, por login copiado para lá e por endereço aberto."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from racky import model
from racky.model import Connector, Node, Pipeline
from racky.places import repair
from racky.places.base import Item
from racky.places.gcp.look import Thing
from racky.places.gcp.names import account, webhook
from racky.places.gcp.recipe import Recipe


@dataclass(frozen=True, slots=True)
class Part:
    logo: str
    service: str
    gone: str  # o que acontece quando ela sai


PARTS = {  # os tipos de `look.KINDS` que são coisas do pipeline, na ordem de apagar: quem acorda sai antes de quem trabalha
    "clock": Part("gcp_scheduler", "Cloud Scheduler", "Stops waking the pipeline"),
    "service": Part("gcp_run", "Cloud Run", "Stops, even in the middle of a step"),
    "job": Part("gcp_run", "Cloud Run job", "Stops, even in the middle of a step"),
    "subscription": Part("gcp_pubsub", "Pub/Sub subscription", "Work still waiting in it is lost"),
    "topic": Part("gcp_pubsub", "Pub/Sub topic", "Takes no more work in"),
    "secret": Part("gcp_secrets", "Secret Manager", "Erased for good. The sign-in on this Mac stays"),
    "repository": Part("gcp_artifact_registry", "Artifact Registry", "The copy of the browser image"),
    "account": Part("gcp_iam", "Service account", "Loses every permission it had"),
    "role": Part("gcp_iam", "Custom role", ""),
    "documents": Part("gcp_firestore", "Firestore", "What already ran and where each app stopped are erased for good"),
    "database": Part("gcp_firestore", "Firestore database", ""),
    "bucket": Part("gcp_storage", "Cloud Storage", "Every file is erased for good"),
}
DATA = ("documents", "bucket")


def item(thing: Thing, detail: str, **more: Any) -> Item:
    part = PARTS[thing[0]]
    return Item(part.logo, part.service, thing[1].partition("@")[0], detail, keeps=thing[0] in DATA, **more)


def lines(recipe: Recipe) -> dict[Thing, str]:
    """Cada coisa do pipeline com o que ela faz, na ordem da tela."""
    return dict([*_containers(recipe), *_data(recipe), *_sign_ins(recipe), *_rest(recipe)])


def code(pipeline: Pipeline, version: str, change: str) -> Item:
    steps, apps = sum(node.kind == "step" for node in pipeline.nodes), len(pipeline.connectors)
    return Item("gcp_run", "Code", version, f"{steps} step{'s' * (steps != 1)} and {apps} connector{'s' * (apps != 1)}", change=change)


def connections(pipeline: Pipeline, copied: Collection[str]) -> Iterator[Item]:
    """Uma linha por login que vai para lá, com todo endereço para onde ele pode ir."""
    for name, apps in _connections(pipeline).items():
        goes = sorted({_goes(host) for app in apps for host in app.hosts})
        text = f"goes only to {words(goes, most=len(goes))}" if goes else "only checks what arrives and goes nowhere"
        yield Item(apps[0].logo, "Sign-in", name, f"Your {words([app.title for app in apps])} sign-in, {text}",
                   change="keep" if name in copied else "create")


def doors(pipeline: Pipeline, opened: Collection[str]) -> Iterator[Item]:
    """Uma linha por endereço aberto para a internet."""
    for node in _receiving(pipeline):
        app = pipeline.connectors[node.connector or ""]
        yield Item(app.logo, "Web address", f"/in/{node.id}", f"Open to the internet, for what {app.title} sends. Its key is in the address",
                   change="keep" if node.id in opened else "create", public=True)


def limit(pipeline: Pipeline) -> int:
    """O teto de eventos por dia: quem conta e pausa é o motor."""
    return int(pipeline.limits.get("events_per_day", model.EVENTS_PER_DAY))


def words(titles: Iterable[str], most: int = 4) -> str:
    """Orders, Returns and Stock."""
    titles = list(dict.fromkeys(titles))
    if len(titles) > most:
        return f"{len(titles)} apps"
    return " and ".join(filter(None, (", ".join(titles[:-1]), titles[-1])))


def _containers(recipe: Recipe) -> Iterator[tuple[Thing, str]]:
    names, pipeline = recipe.names, recipe.pipeline
    if "receiver" in names:
        yield ("service", names["receiver"]), f"Takes events from {words(node.title for node in _receiving(pipeline))} and puts them in the queue"
    yield ("service", names["worker"]), (f"Runs the pipeline when there is work. Pauses after {limit(pipeline):,} events in a day. "
                                         "Not open to the internet")
    for node in recipe.long:
        how, minutes = "in a browser" if node.runs == "browser" else "on its own", max(1, round(node.timeout / 60))
        yield ("job", names[f"job:{node.id}"]), f"Runs {node.title} {how} for up to {minutes} minute{'s' * (minutes != 1)}, then turns off"
    does = {repair.THINK: "Asks Claude for the fix when something breaks, then turns off",
            repair.JUDGE: "Tries the fix on data you already have, with no sign-in, then turns off. "
                          "Google does not close the internet for it"}
    for role in recipe.repairs:
        yield ("job", names[f"job:{role}"]), does[role]
    yield ("clock", names["clock"]), f"{pipeline.schedule.words()}, checked every minute" if pipeline.schedule else "Wakes the pipeline every minute"


def _data(recipe: Recipe) -> Iterator[tuple[Thing, str]]:
    names = recipe.names
    yield ("topic", names["topic"]), "Every piece of work goes through it"
    yield ("subscription", names["topic"]), "Work waits here until it is done"
    yield ("topic", names["dead"]), "Takes what never worked"
    yield ("subscription", names["dead"]), "Hands over what never worked, so you can send it again"
    yield ("bucket", names["bucket"]), "What arrived, the rows of each run and the code. Not public"
    yield ("database", names["database"]), "The free database of this project, shared by all its pipelines. It stays if you remove this one"
    yield ("documents", names["base"]), "What already ran and where each app stopped, inside that database"


def _sign_ins(recipe: Recipe) -> Iterator[tuple[Thing, str]]:
    for name, apps in _connections(recipe.pipeline).items():
        yield ("secret", recipe.names[f"secret:{name}"]), f"Holds your {words([app.title for app in apps])} sign-in"
    for node in _receiving(recipe.pipeline):
        yield ("secret", recipe.names[f"secret:{webhook(node.id)}"]), f"Holds the private address where {node.title} sends events"


def _rest(recipe: Recipe) -> Iterator[tuple[Thing, str]]:
    names = recipe.names
    if "repository" in names:
        yield ("repository", names["repository"]), "Keeps a copy of Microsoft's browser image"
    about = {"work_account": "Runs the pipeline. Reaches its own files and sign-ins, and the shared database",
             "receive_account": "Takes events in. Opens only the sign-ins that prove who sent them",
             "call_account": "Lets the clock and the queue wake the pipeline, and nothing else",
             "think_account": f"Calls the models of this project. {repair.ADDS}",
             "judge_account": "Reads the code, and reads and writes only the files of a fix"}
    for key, text in about.items():
        if key in names:
            yield ("account", account(names, key)), text
    if "caller" in names:
        yield ("role", names["caller"]), ("Lets who has it call a model, and nothing else. All pipelines of this project share it, and "
                                          "it stays if you remove this one")


def _receiving(pipeline: Pipeline) -> list[Node]:
    return [node for node in pipeline.nodes if node.webhook]


def _connections(pipeline: Pipeline) -> Mapping[str, Sequence[Connector]]:
    """Cada login que o pipeline usa, e os apps que o recebem."""
    found: dict[str, list[Connector]] = {}
    for node in pipeline.nodes:
        if node.connection:
            app, apps = pipeline.connectors[node.connector or ""], found.setdefault(node.connection, [])
            apps += [app] if app not in apps else []
    return found


def _goes(host: str) -> str:
    """O plano não recebe os logins: do endereço que muda com a conta (`{shop}.myshopify.com`) só se sabe o pedaço fixo."""
    fixed = re.sub(r"\{\w+\}\.?", "", host)
    return host if fixed == host else f"your {fixed} address" if fixed else "the address you typed when you signed in"
