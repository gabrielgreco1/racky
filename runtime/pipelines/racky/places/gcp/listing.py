"""A lista que a pessoa aprova: uma linha por coisa de verdade, em linguagem de gente. A chave de cada linha é a da coisa em `names`."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from racky.model import Pipeline
from racky.places.base import Item
from racky.places.gcp import brake
from racky.places.gcp.names import account, webhook
from racky.places.gcp.recipe import Recipe


@dataclass(frozen=True, slots=True)
class Part:
    kind: str  # em `look.KINDS`
    logo: str
    service: str


PARTS = {  # as chaves de `names` que são coisas na conta, na ordem de apagar: quem acorda e quem recebe sai antes de quem trabalha
    "clock": Part("clock", "gcp_scheduler", "Cloud Scheduler"),
    "receiver": Part("service", "gcp_run", "Cloud Run"),
    "worker": Part("service", "gcp_run", "Cloud Run"),
    "job": Part("job", "gcp_run", "Cloud Run job"),
    "topic": Part("topic", "gcp_pubsub", "Pub/Sub"),
    "dead": Part("topic", "gcp_pubsub", "Pub/Sub"),
    "secret": Part("secret", "gcp_secrets", "Secret Manager"),
    "repository": Part("repository", "gcp_artifact_registry", "Artifact Registry"),
    "receive_account": Part("account", "gcp_iam", "Service account"),
    "call_account": Part("account", "gcp_iam", "Service account"),
    "work_account": Part("account", "gcp_iam", "Service account"),
    "database": Part("database", "gcp_firestore", "Firestore"),
    "bucket": Part("bucket", "gcp_storage", "Cloud Storage"),
}


def part(key: str) -> Part | None:
    """`key` pode ter dois-pontos: `secret:store-main`."""
    return PARTS.get(key.partition(":")[0])


def thing(names: Mapping[str, str], key: str) -> tuple[str, str]:
    """O tipo e o nome inteiro, como `look.py` pergunta por ela."""
    kind = PARTS[key.partition(":")[0]].kind
    return kind, account(names, key) if kind == "account" else names[key]


def item(names: Mapping[str, str], key: str, detail: str, **more: Any) -> Item:
    about = PARTS[key.partition(":")[0]]
    return Item(about.logo, about.service, names[key], detail, **more)


def lines(recipe: Recipe) -> dict[str, Item]:
    return dict([*_containers(recipe), *_data(recipe), *_sign_ins(recipe), *_rest(recipe)])


def code(pipeline: Pipeline, version: str, change: str) -> Item:
    steps, apps = sum(node.kind == "step" for node in pipeline.nodes), len(pipeline.connectors)
    return Item("gcp_run", "Code", version, f"{steps} step{'s' * (steps != 1)} and {apps} connector{'s' * (apps != 1)}", change=change)


def words(titles: Sequence[str], most: int = 4) -> str:
    """Orders, Returns and Stock."""
    titles = list(dict.fromkeys(titles))
    if len(titles) > most:
        return f"{len(titles)} apps"
    return " and ".join(filter(None, (", ".join(titles[:-1]), titles[-1])))


def _containers(recipe: Recipe) -> Iterator[tuple[str, Item]]:
    names, pipeline = recipe.names, recipe.pipeline
    if "receiver" in names:
        apps = words([node.title for node in pipeline.nodes if node.webhook])
        yield "receiver", item(names, "receiver", f"Takes events from {apps} and puts them in the queue", public=True)
    most = f"at most {brake.limit(pipeline):,} times a day"
    yield "worker", item(names, "worker", f"Runs the pipeline when there is work, {most}. Not open to the internet")
    for node in recipe.long:
        how, minutes = "in a browser" if node.runs == "browser" else "on its own", max(1, round(node.timeout / 60))
        text = f"Runs {node.title} {how} for up to {minutes} minute{'s' * (minutes != 1)}, then turns off"
        yield f"job:{node.id}", item(names, f"job:{node.id}", text)
    yield "clock", item(names, "clock", "Wakes the pipeline every minute")


def _data(recipe: Recipe) -> Iterator[tuple[str, Item]]:
    names = recipe.names
    yield "topic", item(names, "topic", "Topic and subscription. Work waits here until it is done")
    yield "dead", item(names, "dead", "Topic and subscription. What never worked goes here, so you can send it again")
    yield "bucket", item(names, "bucket", "What arrived, the rows of each run and the code. Not public", keeps=True)
    yield "database", item(names, "database", "What already ran and where each app stopped", keeps=True)


def _sign_ins(recipe: Recipe) -> Iterator[tuple[str, Item]]:
    names, nodes = recipe.names, recipe.pipeline.nodes
    for connection in dict.fromkeys(node.connection for node in nodes if node.connection):
        apps = words([node.title for node in nodes if node.connection == connection])
        yield f"secret:{connection}", item(names, f"secret:{connection}", f"The sign-in for {apps}")
    for node in nodes:
        if node.webhook:
            key = f"secret:{webhook(node.id)}"
            yield key, item(names, key, f"The private address where {node.title} sends events")


def _rest(recipe: Recipe) -> Iterator[tuple[str, Item]]:
    about = {"repository": "Keeps a copy of Microsoft's browser image",
             "work_account": "Runs the pipeline. Reaches only its own data and sign-ins",
             "receive_account": "Takes events in. Cannot read the rows or run the steps",
             "call_account": "Lets the clock and the queue wake the pipeline, and nothing else"}
    for key, text in about.items():
        if key in recipe.names:
            yield key, item(recipe.names, key, text)
