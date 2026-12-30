"""O que já existe no projeto, perguntado ao próprio Google: 200 é existe, 404 é não existe, e qualquer outra resposta para tudo.

Uma coisa é sempre o par (tipo, nome): `("topic", "racky-ads")`. É com ele que o plano, o registro (`Deployment.things`) e o apagar falam dela.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from racky.places.gcp.api import Google, Refused
from racky.places.gcp.session import together
from racky.ports import PlaceError

Thing = tuple[str, str]
SHARED = ("database", "role")  # de todos os pipelines do projeto: fica quando um deles sai
CALLS = ["aiplatform.endpoints.predict"]  # tudo o que o papel `rackyCallsClaude` permite
MANAGED, PIPELINE = "racky-managed", "racky-pipeline"


@dataclass(frozen=True, slots=True)
class Kind:
    title: str    # como aparece no meio de uma frase
    api: str      # com ele desligado, não há nada desse tipo no projeto, e o Google recusa a pergunta
    service: str  # a porta em `api.py`
    path: str
    many: str = ""  # o campo da lista de todas as do projeto; só nos tipos em que o rótulo, ou a descrição, diz de quem é cada uma


KINDS = {
    "account": Kind("service account", "iam", "iam", "projects/{project}/serviceAccounts/{name}", "accounts"),
    "bucket": Kind("bucket", "storage", "storage", "storage/v1/b/{name}", "items"),
    "database": Kind("Firestore database", "firestore", "firestore", "projects/{project}/databases/{name}"),
    "documents": Kind("group of Firestore documents", "firestore", "firestore", "projects/{project}/databases/{database}/collectionGroups/{name}"),
    "topic": Kind("Pub/Sub topic", "pubsub", "pubsub", "projects/{project}/topics/{name}", "topics"),
    "subscription": Kind("Pub/Sub subscription", "pubsub", "pubsub", "projects/{project}/subscriptions/{name}", "subscriptions"),
    "secret": Kind("secret", "secretmanager", "secrets", "projects/{project}/secrets/{name}", "secrets"),
    "repository": Kind("Artifact Registry repository", "artifactregistry", "artifacts",
                       "projects/{project}/locations/{region}/repositories/{name}", "repositories"),
    "service": Kind("Cloud Run service", "run", "run", "projects/{project}/locations/{region}/services/{name}", "services"),
    "job": Kind("Cloud Run job", "run", "run", "projects/{project}/locations/{region}/jobs/{name}", "jobs"),
    "clock": Kind("Cloud Scheduler job", "cloudscheduler", "scheduler", "projects/{project}/locations/{region}/jobs/{name}", "jobs"),
    "role": Kind("custom role", "iam", "iam", "projects/{project}/roles/{name}"),
    "project": Kind("project", "", "projects", "projects/{name}"),
}


def path(thing: Thing, names: Mapping[str, str]) -> str:
    """O nome inteiro dela no Google."""
    return KINDS[thing[0]].path.format(**{**names, "name": thing[1]})


@dataclass(frozen=True, slots=True)
class Grant:
    """Uma permissão: quem, o quê e, quando não é para tudo, a condição (em CEL)."""

    member: str
    role: str
    when: str = ""
    title: str = field(default="", compare=False)  # o nome da condição: para tirar uma permissão, o Google pede os dois iguais


class World:
    """O projeto como ele está. Cada coisa é perguntada uma vez só: para ver o que mudou, abra outro."""

    def __init__(self, google: Google, names: Mapping[str, str], on: Collection[str]):
        self._google, self._names, self._on = google, names, on
        self._there: dict[Thing, dict[str, Any] | None] = {}
        self._grants: dict[Thing, frozenset[Grant]] = {}

    def look(self, things: Iterable[Thing], granted: Collection[Thing] = ()) -> None:
        """Pergunta por todas ao mesmo tempo, e pelas permissões das que existem e estão em `granted`."""
        new = [thing for thing in dict.fromkeys(things) if thing not in self._there]
        self._there.update(zip(new, together(self._google, self._ask, new), strict=True))
        new = [thing for thing in dict.fromkeys(granted) if self._there.get(thing) is not None and thing not in self._grants]
        self._grants.update(zip(new, together(self._google, self._policy, new), strict=True))

    def get(self, kind: str, name: str) -> dict[str, Any] | None:
        """O que o Google diz dela, ou None."""
        self.look([(kind, name)])
        return self._there[kind, name]

    def grants(self, kind: str, name: str) -> frozenset[Grant]:
        self.look([(kind, name)], [(kind, name)])
        return self._grants.get((kind, name), frozenset())

    def ours(self, kind: str, name: str, pipeline: str) -> bool:
        """Se foi o Racky que criou, para este pipeline. O que ele guarda no Firestore não tem rótulo, mas mora num lugar que é só dele."""
        found = marks(self.get(kind, name) or {})
        if kind == "documents":
            return name == f"racky-{pipeline}"
        return found.get(MANAGED) == "true" and found.get(PIPELINE) == pipeline

    def filled(self, secret: str) -> bool:
        """Um segredo nasce vazio, e quem parou no meio pode não ter chegado a copiar o login."""
        return read(self._google, "secrets", f"{path(('secret', secret), self._names)}/versions/latest") is not None

    def labelled(self, pipeline: str) -> list[Thing]:
        """Tudo do projeto que tem o nosso rótulo com o nome deste pipeline, esteja ou não no registro dele."""
        kinds = [name for name, kind in KINDS.items() if kind.many and kind.api in self._on]
        found = [(kind, one) for kind, every in zip(kinds, together(self._google, self._every, kinds), strict=True) for one in every]
        return [(kind, one["name"].rpartition("/")[2]) for kind, one in found
                if marks(one).get(MANAGED) == "true" and marks(one).get(PIPELINE) == pipeline]

    def _every(self, name: str) -> list[dict[str, Any]]:
        kind = KINDS[name]
        whose = {"project": self._names["project"]} if name == "bucket" else {}
        return pages(self._google, kind.service, path((name, ""), self._names).rstrip("/"), kind.many, **whose)

    def _ask(self, thing: Thing) -> dict[str, Any] | None:
        kind, where = KINDS[thing[0]], path(thing, self._names)
        if kind.api and kind.api not in self._on:
            return None
        if thing[0] == "documents":
            return self._documents(thing[1], where)
        said = read(self._google, kind.service, where)
        return None if said is None or said.get("deleteTime") else said

    def _documents(self, name: str, where: str) -> dict[str, Any] | None:
        """O grupo em si não é uma coisa: ele está lá se há um documento nele ou a regra que apaga os vencidos."""
        database = self.get("database", self._names["database"])
        if database is None or not fits(database):
            return None
        rule = "ttlConfig" in (read(self._google, "firestore", f"{where}/fields/expires") or {})
        ask = {"structuredQuery": {"from": [{"collectionId": name, "allDescendants": True}], "limit": 1}}
        said = self._google.call("firestore", "POST", f"{where.partition('/collectionGroups/')[0]}/documents:runQuery", json=ask).json()
        some = any("document" in one for one in said)
        return {"labels": {"racky-rule": "on" if rule else "off"}, "empty": not some} if rule or some else None

    def _policy(self, thing: Thing) -> frozenset[Grant]:
        where, service = path(thing, self._names), KINDS[thing[0]].service
        if service == "storage":
            said = self._google.call(service, "GET", f"{where}/iam", params={"optionsRequestedPolicyVersion": "3"}).json()
        elif service == "projects":  # sem pedir a versão 3, ele esconde as condições
            said = self._google.call(service, "POST", f"{where}:getIamPolicy", json={"options": {"requestedPolicyVersion": 3}}).json()
        else:
            said = self._google.call(service, "POST" if service == "iam" else "GET", f"{where}:getIamPolicy").json()
        return frozenset(Grant(member, one["role"], when.get("expression", ""), when.get("title", ""))
                         for one in said.get("bindings", ()) for when in [one.get("condition") or {}] for member in one.get("members", ()))


def read(google: Google, service: str, path: str, **params: str) -> dict[str, Any] | None:
    try:
        return google.call(service, "GET", path, params=params).json()
    except Refused as error:
        if error.status == 404:
            return None
        raise


def pages(google: Google, service: str, path: str, field: str, **params: str) -> list[dict[str, Any]]:
    """Todas as páginas de uma lista."""
    found: list[dict[str, Any]] = []
    while True:
        said = google.call(service, "GET", path, params=params).json()
        found += said.get(field) or []
        if not said.get("nextPageToken"):
            return found
        params["pageToken"] = said["nextPageToken"]


def turned_on(google: Google, number: str, apis: Iterable[str]) -> set[str]:
    """Quais destes serviços o projeto já ligou. Sem o `.googleapis.com` do fim."""
    names = [f"projects/{number}/services/{name}.googleapis.com" for name in apis]
    said = google.call("apis", "GET", f"projects/{number}/services:batchGet", params=[("names", name) for name in names]).json()
    return {one["name"].rpartition("/")[2].removesuffix(".googleapis.com") for one in said.get("services", ()) if one["state"] == "ENABLED"}


def marks(thing: Mapping[str, Any]) -> dict[str, str]:
    """Os rótulos que o Racky põe em tudo. Conta de serviço e relógio não aceitam: neles os mesmos pares ficam no fim da descrição."""
    said = [word.split("=", 1) for word in str(thing.get("description") or "").split() if word.startswith("racky-") and "=" in word]
    return {**dict(said), **(thing.get("labels") or {})}


def ready(thing: Mapping[str, Any]) -> bool:
    """Um contêiner do Cloud Run pode existir e nunca ter subido, e um papel apagado ainda aparece por semanas. O resto, se existe, está
    pronto."""
    return not thing.get("deleted") and (thing.get("terminalCondition") or {}).get("state", "CONDITION_SUCCEEDED") == "CONDITION_SUCCEEDED"


def fits(database: Mapping[str, Any]) -> bool:
    return (database["type"], database.get("databaseEdition", "STANDARD")) == ("FIRESTORE_NATIVE", "STANDARD")


def refuse_others(world: World, things: Iterable[Thing], pipeline: str, region: str) -> None:
    """Uma coisa de outra pessoa com o nosso nome: melhor parar que tomar conta dela. O banco e o papel são o contrário: são de todos do
    projeto."""
    for kind, name in things:
        thing = world.get(kind, name)
        if thing is None or kind == "project":
            continue
        if kind == "database":
            if not fits(thing):
                raise PlaceError("The free database of this project was made for another kind of use, and Google allows only one. Choose another project.")
            continue
        if kind == "role":
            if not thing.get("deleted") and thing.get("includedPermissions") != CALLS:  # quem o recebe poderia mais do que o plano diz
                raise PlaceError(f"The role {name} of this project does more than call a model, or does not do it. In Google Cloud, "
                                 f"leave only {CALLS[0]} in it.")
            continue
        if not world.ours(kind, name, pipeline):
            raise PlaceError(f"There is already a {KINDS[kind].title} called {name} in this project, and Racky did not create it. "
                             "Give the pipeline another name.")
        where = str(thing.get("location") or "").lower()
        if where and where != region:
            raise PlaceError(f"This pipeline is already in {where}. Remove it there first.")
