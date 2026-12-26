"""O registro do que existe na conta (`Deployment`): gravado antes e depois de cada coisa, porque o app pode fechar no meio e nada pode ficar lá
sem que o Racky saiba. Uma cópia mora no bucket do pipeline: é por ela que outro Mac o assume."""

from __future__ import annotations

import dataclasses
import json
import urllib.parse
from collections.abc import Iterable, Mapping
from typing import Any

from racky.connect import oauth
from racky.model import Connector, Pipeline
from racky.places.aws.cloudformation import Live
from racky.places.base import Account, Deployment, Save

COPY = "racky/deployment.json"
Key = tuple[str, str]  # serviço e nome, como na linha do plano


class Record:
    def __init__(self, deployment: Deployment, save: Save):
        self.deployment, self._save = deployment, save
        self._things = {(one["kind"], one["name"]): dict(one) for one in deployment.things}

    def note(self, **changes: Any) -> None:
        things = tuple(self._things[key] for key in sorted(self._things))
        self.deployment = dataclasses.replace(self.deployment, **changes, things=things)
        self._save(self.deployment)

    def know(self, held: Live | None, app: Live | None) -> None:
        """Os nomes que a AWS deu: os das duas pilhas, e só os que valem agora."""
        names = {"hooks": self.deployment.names.get("hooks", "[]"), **(held.names if held else {}), **(app.names if app else {})}
        self.deployment = dataclasses.replace(self.deployment, names=names, address=names.get("address", "").rstrip("/"))

    def making(self, *keys: Key) -> None:
        """Antes de pedir. O que já existe continua como está: uma troca que falha não o tira da conta."""
        for key in keys:
            self._things.setdefault(key, _thing(key, "making"))
        self.note()

    def made(self, *keys: Key) -> None:
        self._things |= {key: _thing(key, "made") for key in keys}
        self.note()

    def gone(self, *keys: Key) -> None:
        for key in keys:
            self._things.pop(key, None)
        self.note()

    def only(self, things: Mapping[Key, str]) -> None:
        """O que a conta diz que existe, no lugar do que achávamos."""
        self._things = {key: _thing(key, state) for key, state in things.items()}


def _thing(key: Key, state: str) -> dict[str, str]:
    return {"kind": key[0], "name": key[1], "id": key[1], "state": state}


def of(live: Live) -> Key:
    return "CloudFormation", live.name


def row(one: Mapping[str, Any]) -> Key:
    return one["service"], one["name"]


def sign_in(pipeline: str, name: str) -> Key:
    return "Parameter Store", f"/racky/{pipeline}/{name}"


def standing(pipeline: str, stacks: Iterable[Live | None], sign_ins: Iterable[str]) -> dict[Key, str]:
    found = dict.fromkeys((sign_in(pipeline, name) for name in sign_ins), "made")
    for live in stacks:
        if live:
            state = "making" if live.status.endswith("_IN_PROGRESS") else "made"
            found |= dict.fromkeys((of(live), *map(row, live.rows)), state)
    return found


# A cópia -----------------------------------------------------------------------------------------------------------------------------
def written(deployment: Deployment) -> bytes:
    return json.dumps(dataclasses.asdict(deployment), indent=1).encode()


def read(copy: bytes, account: Account) -> Deployment:
    """`account` é a de quem lê: o perfil e a pessoa mudam de um Mac para outro."""
    said = json.loads(copy)
    return Deployment(**{**said, "account": account, "things": tuple(said["things"])})


# Os endereços ------------------------------------------------------------------------------------------------------------------------
def hooks(pipeline: Pipeline) -> str:
    """De que app é cada endereço de aviso e onde a pessoa o tira à mão: quem apaga já não tem a pasta do pipeline."""
    found = []
    for node in pipeline.of("source"):
        if node.webhook:
            app = pipeline.connectors[node.connector or ""]
            hand = (app.receives or {}).get("register") != "api"
            found.append({"source": node.id, "title": node.title, "app": app.title, "logo": app.logo, "link": _site(app), "hand": hand})
    return json.dumps(found)


def _site(app: Connector) -> str:
    """O site do app em que a pessoa cria a credencial, que é o mesmo em que ela vê os endereços de aviso. Vazio quando não o conhecemos."""
    provider = oauth.providers().get(app.auth.get("provider") or "", {})
    links = [step["url"] for way in ("client", "key") for step in provider.get(way, {}).get("steps", ()) if step.get("url")]
    return urllib.parse.urljoin(links[0], "/") if links else ""
