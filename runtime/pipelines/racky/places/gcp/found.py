"""O que a pessoa já tem no Google Cloud: os projetos em que dá para criar, e os bancos, buckets e tópicos de um deles. Só lê."""

from __future__ import annotations

import functools
from collections.abc import Callable, Collection, Iterator, Mapping
from typing import Any

from racky.places.base import Account, SignInNeeded, Thing
from racky.places.gcp.api import Google, Refused
from racky.places.gcp.look import MANAGED, pages, read, turned_on
from racky.places.gcp.session import Session, together
from racky.places.gcp.token import signed_in
from racky.ports import PlaceError

# Do que cada parte do plano precisa no projeto. Quem é Owner tem todas; quem é Editor não pode dar permissão.
_NEEDS = ("resourcemanager.projects.setIamPolicy", "serviceusage.services.enable", "iam.serviceAccounts.create", "storage.buckets.create",
          "run.services.create", "secretmanager.secrets.create")


def accounts(session: Session) -> list[Account]:
    """Os projetos do login ativo do `gcloud`."""
    person = signed_in(session.gcloud.run, "auth", "list", "--filter=status:ACTIVE", "--format=value(account)", "--quiet").strip()
    if not person:
        raise SignInNeeded("Sign in to Google Cloud.", [session.gcloud.program, "auth", "login"])
    google = session.google(Account("gcp", "", "", person))
    every = pages(google, "projects", "projects", "projects", filter="lifecycleState:ACTIVE")
    projects = [one for one in every if not one["projectId"].startswith("sys-")]  # os que o Google cria para planilhas com script
    problems = together(google, functools.partial(_problem, google), [one["projectId"] for one in projects], width=16)
    found = [Account("gcp", one["projectId"], one.get("name") or one["projectId"], person, choice=one["projectId"], problem=problem)
             for one, problem in zip(projects, problems, strict=True)]
    return sorted(found, key=lambda one: (bool(one.problem), one.name.lower()))


def _problem(google: Google, project: str) -> str:
    given = google.call("projects", "POST", f"projects/{project}:testIamPermissions", json={"permissions": list(_NEEDS)}).json()
    if set(_NEEDS) - set(given.get("permissions", ())):
        return "You cannot create things here. Ask for the Owner role on this project."
    paid = read(google, "billing", f"projects/{project}/billingInfo") or {}
    return "" if paid.get("billingEnabled") else "This project has no billing account yet. Add one in Google Cloud."


def found(session: Session, account: Account) -> list[Thing]:
    """O que o login não deixa ver fica de fora. Se não deixa ver nada, o erro é dito."""
    google = session.google(account)
    project = read(google, "projects", f"projects/{account.id}")
    if project is None:
        raise PlaceError(f"The project {account.id} is not there any more.")
    asks = {"bigquery": _datasets, "storage": _buckets, "sqladmin": _databases, "pubsub": _topics}
    on = turned_on(google, project["projectNumber"], asks)
    answers = together(google, functools.partial(_allowed, google, account.id), [ask for api, ask in asks.items() if api in on])
    refused = [answer for answer in answers if isinstance(answer, Refused)]
    if refused and len(refused) == len(answers):
        raise refused[0]
    return [thing for answer in answers if isinstance(answer, list) for thing in answer]


def _allowed(google: Google, project: str, ask: Callable[[Google, str], Iterator[Thing]]) -> list[Thing] | Refused:
    try:
        return list(ask(google, project))
    except Refused as error:
        if error.status == 403:
            return error
        raise


def _datasets(google: Google, project: str) -> Iterator[Thing]:
    for one in _theirs(pages(google, "bigquery", f"projects/{project}/datasets", "datasets")):
        name = one["datasetReference"]["datasetId"]
        yield Thing("bigquery", name, f"BigQuery dataset in {one['location']}", "bigquery", {"project": project, "dataset": name})


def _buckets(google: Google, project: str) -> Iterator[Thing]:
    for one in _theirs(pages(google, "storage", "storage/v1/b", "items", project=project)):
        yield Thing("gcp_storage", one["name"], "Cloud Storage bucket", "gcs", {"bucket": one["name"]})


def _databases(google: Google, project: str) -> Iterator[Thing]:
    for one in pages(google, "sql", f"projects/{project}/instances", "items"):
        if one["databaseVersion"].startswith("POSTGRES"):
            public = next((address["ipAddress"] for address in one.get("ipAddresses", ()) if address["type"] == "PRIMARY"), "")
            text = "Postgres on Cloud SQL" + ("" if public else ", closed to the internet")
            yield Thing("gcp_sql", one["name"], text, "postgres", {"host": public, "port": 5432, "database": "postgres"} if public else {})


def _topics(google: Google, project: str) -> Iterator[Thing]:
    for one in _theirs(pages(google, "pubsub", f"projects/{project}/topics", "topics")):
        name = one["name"].rpartition("/")[2]
        yield Thing("gcp_pubsub", name, "Pub/Sub topic", "pubsub", {"project": project, "topic": name})


def _theirs(things: Collection[Mapping[str, Any]]) -> Iterator[Mapping[str, Any]]:
    """Sem o que é de um pipeline nosso."""
    return (one for one in things if (one.get("labels") or {}).get(MANAGED) != "true")
