"""O que já existe no projeto, perguntado ao próprio Google: 200 é existe, 404 é não existe, e qualquer outra resposta para tudo."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from racky.places.gcp.api import Google, Refused
from racky.places.gcp.session import together
from racky.ports import PlaceError

MANAGED, PIPELINE = "racky-managed", "racky-pipeline"


@dataclass(frozen=True, slots=True)
class Kind:
    title: str   # como aparece no meio de uma frase
    api: str     # com ele desligado, não há nada desse tipo no projeto, e o Google recusa a pergunta
    service: str  # a porta em `api.py`
    path: str


KINDS = {
    "account": Kind("service account", "iam", "iam", "projects/{project}/serviceAccounts/{name}"),
    "bucket": Kind("bucket", "storage", "storage", "storage/v1/b/{name}"),
    "database": Kind("Firestore database", "firestore", "firestore", "projects/{project}/databases/{name}"),
    "expiry": Kind("Firestore rule", "firestore", "firestore", "projects/{project}/databases/{name}/collectionGroups/docs/fields/expires"),
    "topic": Kind("Pub/Sub topic", "pubsub", "pubsub", "projects/{project}/topics/{name}"),
    "subscription": Kind("Pub/Sub subscription", "pubsub", "pubsub", "projects/{project}/subscriptions/{name}"),
    "secret": Kind("secret", "secretmanager", "secrets", "projects/{project}/secrets/{name}"),
    "repository": Kind("Artifact Registry repository", "artifactregistry", "artifacts",
                       "projects/{project}/locations/{region}/repositories/{name}"),
    "service": Kind("Cloud Run service", "run", "run", "projects/{project}/locations/{region}/services/{name}"),
    "job": Kind("Cloud Run job", "run", "run", "projects/{project}/locations/{region}/jobs/{name}"),
    "clock": Kind("Cloud Scheduler job", "cloudscheduler", "scheduler", "projects/{project}/locations/{region}/jobs/{name}"),
    "project": Kind("project", "", "projects", "projects/{name}"),
}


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
        self._there: dict[tuple[str, str], dict[str, Any] | None] = {}
        self._grants: dict[tuple[str, str], frozenset[Grant]] = {}

    def look(self, things: Iterable[tuple[str, str]], granted: Collection[tuple[str, str]] = ()) -> None:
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
        """Se foi o Racky que criou, para este pipeline. O Firestore não tem rótulo: um banco com o nosso nome é nosso quando só tem dentro o
        que o Racky escreve."""
        if kind == "database":
            path = f"projects/{self._names['project']}/databases/{name}/documents:listCollectionIds"
            return set(self._google.call("firestore", "POST", path, json={}).json().get("collectionIds", ())) <= {"racky"}
        found = marks(self.get(kind, name) or {})
        return found.get(MANAGED) == "true" and found.get(PIPELINE) == pipeline

    def _ask(self, thing: tuple[str, str]) -> dict[str, Any] | None:
        kind = KINDS[thing[0]]
        if kind.api and kind.api not in self._on:
            return None
        said = read(self._google, kind.service, self._path(thing))
        if said is None or said.get("deleteTime") or thing[0] == "expiry" and "ttlConfig" not in said:  # o campo existe sempre, a regra não
            return None
        return said

    def _policy(self, thing: tuple[str, str]) -> frozenset[Grant]:
        path, service = self._path(thing), KINDS[thing[0]].service
        if service == "storage":
            said = self._google.call(service, "GET", f"{path}/iam", params={"optionsRequestedPolicyVersion": "3"}).json()
        elif service == "projects":  # sem pedir a versão 3, ele esconde as condições
            said = self._google.call(service, "POST", f"{path}:getIamPolicy", json={"options": {"requestedPolicyVersion": 3}}).json()
        else:
            said = self._google.call(service, "POST" if service == "iam" else "GET", f"{path}:getIamPolicy").json()
        return frozenset(Grant(member, one["role"], when.get("expression", ""), when.get("title", ""))
                         for one in said.get("bindings", ()) for when in [one.get("condition") or {}] for member in one.get("members", ()))

    def _path(self, thing: tuple[str, str]) -> str:
        return KINDS[thing[0]].path.format(**{**self._names, "name": thing[1]})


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
    """Um contêiner do Cloud Run pode existir e nunca ter subido. O resto, se existe, está pronto."""
    return (thing.get("terminalCondition") or {}).get("state", "CONDITION_SUCCEEDED") == "CONDITION_SUCCEEDED"


def refuse_others(world: World, things: Iterable[tuple[str, str]], pipeline: str, region: str) -> None:
    """Uma coisa de outra pessoa com o nosso nome: melhor parar que tomar conta dela."""
    for kind, name in things:
        thing = world.get(kind, name)
        if thing is None or kind in ("expiry", "project"):
            continue
        if not world.ours(kind, name, pipeline):
            raise PlaceError(f"There is already a {KINDS[kind].title} called {name} in this project, and Racky did not create it. "
                             "Give the pipeline another name.")
        where = str(thing.get("locationId") or thing.get("location") or "").lower()
        if where and where != region:
            raise PlaceError(f"This pipeline is already in {where}. Remove it there first.")
