"""As pilhas do CloudFormation: ler o que está de pé, trocar pelo molde que a pessoa aprovou, acompanhar e apagar.

Toda troca é um change set, que só nasce depois do sim: antes de rodar, a AWS diz o que faria, e o que não está na lista aprovada para tudo.
"""

from __future__ import annotations

import contextlib
import json
import re
import secrets
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from racky.places.aws.session import Cli, Refusal, body_of
from racky.places.aws.template import compact
from racky.places.base import NotApproved
from racky.ports import PlaceError, Unavailable

EVERY = 3       # segundos entre uma olhada e outra
LONGEST = 3600  # segundos acompanhando uma troca, que costuma levar de um a cinco minutos
_ALONE = 300    # segundos sem alcançar a AWS antes de desistir de acompanhar
_STACK = "AWS::CloudFormation::Stack"
Done = Callable[[Mapping[str, Any]], None]
_HOLDS = frozenset({"AWS::S3::Bucket", "AWS::DynamoDB::Table", "AWS::SQS::Queue"})  # trocar por outro perderia o que tem dentro
_WRAPPED = re.compile(r'^Resource handler returned message: "(.*?)"?(?: \(RequestToken: .*)?$', re.DOTALL)
_DETAIL = re.compile(r" \(Service: .*$", re.DOTALL)


@dataclass(frozen=True, slots=True)
class Live:
    """Uma pilha que existe na conta."""

    id: str
    name: str
    status: str
    version: str  # do código, quando a pilha tem
    body: Mapping[str, Any]
    outputs: Mapping[str, str]
    labels: Mapping[str, str]

    @property
    def rows(self) -> list[dict[str, Any]]:
        return self.body["Metadata"]["Racky"]

    @property
    def resources(self) -> Mapping[str, Any]:
        return self.body["Resources"]

    @property
    def names(self) -> dict[str, str]:
        """Como os contratos os chamam: é isto que vai em `Deployment.names`."""
        return {name.lower(): value for name, value in self.outputs.items()}

    def runs(self, body: str) -> bool:
        """Já é este molde? O código novo não conta: ele se troca com tudo no ar (`swap.publish`)."""
        new = json.loads(body)
        return new["Resources"] == self.resources and new.get("Outputs") == self.body.get("Outputs")

    def check(self, labels: Mapping[str, str]) -> None:
        """Lança quando não é nossa ou quando a AWS não deixa mexer nela agora."""
        if not labels.items() <= self.labels.items():
            raise PlaceError(f"AWS has a stack called {self.name} that Racky did not create. Give the pipeline another name.")
        if self.status.endswith("_IN_PROGRESS"):
            raise PlaceError("AWS is still working on this pipeline. Try again in a few minutes.")
        if self.status == "UPDATE_ROLLBACK_FAILED":
            raise PlaceError(f"AWS could not undo the last change. Open {self.name} in CloudFormation and choose Continue update rollback.")

    @property
    def broken(self) -> bool:
        """Parou no meio da criação ou de apagar: a AWS só aceita apagar."""
        return self.status == "ROLLBACK_COMPLETE" or self.status.endswith("_FAILED")


@dataclass(frozen=True, slots=True)
class Change:
    """Um change set que a AWS já preparou, com o que ela diz que faria."""

    said: Mapping[str, Any]
    rows: Sequence[Mapping[str, Any]]
    live: Live | None


class Stacks:
    def __init__(self, cli: Cli, now: Callable[[], float], sleep: Callable[[float], None]):
        self._cli, self._now, self._sleep = cli, now, sleep

    def look(self, name: str, *, empty: bool = False) -> Live | None:
        """`empty`: também uma que só guarda o nome, de uma mudança pedida que nunca rodou."""
        try:
            said = self._ask("describe-stacks", "--stack-name", name)["Stacks"][0]
        except Refusal as error:
            if error.kind == "ValidationError" and "does not exist" in str(error):
                return None
            raise
        waiting = said["StackStatus"] == "REVIEW_IN_PROGRESS"
        if said["StackStatus"] == "DELETE_COMPLETE" or waiting and not empty:
            return None
        body = {"Metadata": {"Racky": []}, "Resources": {}} if waiting else body_of(
            self._ask("get-template", "--stack-name", name, "--template-stage", "Original")["TemplateBody"])
        given = {one["ParameterKey"]: one["ParameterValue"] for one in said.get("Parameters") or ()}
        return Live(said["StackId"], name, said["StackStatus"], given.get("Version", ""), body,
                    {one["OutputKey"]: one["OutputValue"] for one in said.get("Outputs") or ()},
                    {one["Key"]: one["Value"] for one in said.get("Tags") or ()})

    def propose(self, name: str, body: str, version: str, labels: Mapping[str, str]) -> Change | None:
        """Pede a mudança, sem rodar. None: a pilha já é igual ao molde. Lança `NotApproved` se a AWS faria mais do que a pessoa leu."""
        live, new = self.look(name), json.loads(body)
        if live:
            live.check(labels)
            if live.runs(body):
                return None
        said = self._propose(name, body, version, labels, live)
        if not said:
            return None
        surprise = _surprise(said, live, new["Resources"], version) if live else ""
        change = Change(said, new["Metadata"]["Racky"], live)
        if surprise:
            self.forget(change)
            raise NotApproved(f"The account changed. Review it again. {surprise}")
        return change

    def forget(self, change: Change) -> None:
        self._ask("delete-change-set", "--change-set-name", change.said["ChangeSetId"], changes=True)
        if not change.live:  # o pedido já tinha feito a AWS guardar o nome da pilha
            self._ask("delete-stack", "--stack-name", change.said["StackId"], changes=True)

    def execute(self, change: Change, done: Done) -> None:
        id = change.said["StackId"]
        before = self._known(id)
        try:
            self._ask("execute-change-set", "--change-set-name", change.said["ChangeSetId"], changes=True)
        except Refusal:
            with contextlib.suppress(PlaceError):  # o motivo que interessa é o primeiro
                self.forget(change)
            raise
        self._follow(id, before, change.rows, "UPDATE" if change.live else "CREATE", done)

    def delete(self, live: Live, done: Done) -> None:
        before = self._known(live.id) if live.rows else frozenset()
        self._ask("delete-stack", "--stack-name", live.id, changes=True)
        if live.rows:
            self._follow(live.id, before, live.rows, "DELETE", done)

    def standing(self, live: Live) -> list[Mapping[str, Any]]:
        """As linhas de que ainda sobra algum recurso. Uma pilha que parou no meio de apagar já não tem todas."""
        said = self._ask("describe-stack-resources", "--stack-name", live.id)["StackResources"]
        there = {one["LogicalResourceId"] for one in said if one["ResourceStatus"] != "DELETE_COMPLETE"}
        return [row for row in live.rows if there.intersection(row["makes"])]

    def _propose(self, name: str, body: str, version: str, labels: Mapping[str, str], live: Live | None) -> dict[str, Any] | None:
        """O change set pronto, ou None quando a AWS não vê nada a mudar."""
        given = ["--parameters", f"ParameterKey=Version,ParameterValue={version}"] if "Parameters" in json.loads(body) else []
        kind = ["--change-set-type", "UPDATE"] if live else ["--change-set-type", "CREATE", "--on-stack-failure", "DELETE"]
        with tempfile.TemporaryDirectory(prefix="racky-") as folder:
            file = Path(folder, "template.json")
            file.write_text(compact(body), encoding="utf-8")
            made = self._ask("create-change-set", "--stack-name", name, "--change-set-name", f"racky-{secrets.token_hex(8)}", *kind,
                             "--template-body", f"file://{file}", *given, "--capabilities", "CAPABILITY_NAMED_IAM",
                             "--tags", *(f"Key={key},Value={value}" for key, value in labels.items()), changes=True)
        while (change := self._ask("describe-change-set", "--change-set-name", made["Id"]))["Status"] != "CREATE_COMPLETE":
            if change["Status"] == "FAILED":
                self.forget(Change(change, (), live))
                why = change.get("StatusReason") or ""
                if live and ("didn't contain changes" in why or "No updates are to be performed" in why):
                    return None
                raise PlaceError(f"AWS did not accept the list for {name}: {why}")
            self._sleep(EVERY)
        return change

    def _follow(self, id: str, before: frozenset[str], rows: Sequence[Mapping[str, Any]], doing: str, done: Done) -> None:
        """Chama `done` a cada linha da lista que termina, e volta quando a pilha termina. Lança com o motivo quando ela termina mal."""
        good = {"DELETE_COMPLETE"} if doing == "DELETE" else {"CREATE_COMPLETE", "UPDATE_COMPLETE"}
        until, waiting, happened = self._now() + LONGEST, list(rows), []
        for event in self._news(id, before):
            if event:
                whole = event["ResourceType"] == _STACK and event["PhysicalResourceId"] == id
                if not happened and not (whole and event["ResourceStatus"] == f"{doing}_IN_PROGRESS"):
                    continue  # ainda é o fim da vez anterior, que a AWS mostrou atrasado
                happened.append(event)
                ready = {one["LogicalResourceId"] for one in happened if one["ResourceStatus"] in good}  # desfazer também termina coisas, e não é isto
                for row in [row for row in waiting if set(row["makes"]) <= ready]:
                    waiting.remove(row)
                    done(row)
                if whole and event["ResourceStatus"] == f"{doing}_COMPLETE":
                    return
                if whole and not event["ResourceStatus"].endswith("_IN_PROGRESS"):
                    raise PlaceError(_reason(happened, rows))
            elif self._now() > until:
                raise PlaceError("AWS is taking more than an hour, and goes on by itself.")

    def _news(self, id: str, before: frozenset[str]) -> Iterator[dict[str, Any] | None]:
        """Cada acontecimento novo da pilha, na ordem, e um None a cada olhada."""
        known, alone = set(before), 0
        while True:
            try:
                events, alone = self._events(id), 0
            except Unavailable:  # a AWS segue sozinha, e este Mac pode só ter dormido
                events, alone = [], alone + EVERY
                if alone >= _ALONE:
                    raise
            for event in reversed(events):
                if event["EventId"] not in known:
                    known.add(event["EventId"])
                    yield event
            yield None
            self._sleep(EVERY)

    def _known(self, id: str) -> frozenset[str]:
        return frozenset(event["EventId"] for event in self._events(id))

    def _events(self, id: str) -> list[dict[str, Any]]:
        """Os últimos, o mais novo primeiro."""
        return self._ask("describe-stack-events", "--stack-name", id, "--max-items", "200")["StackEvents"]

    def _ask(self, *arguments: str, changes: bool = False) -> Any:
        return self._cli.ask("cloudformation", *arguments, changes=changes)


def _surprise(change: Mapping[str, Any], live: Live, new: Mapping[str, Any], version: str) -> str:
    """O que a AWS faria e a pessoa não viu. Vazio: nada.

    Quem só depende de um recurso da lista pode vir junto. Quando a AWS não sabe se ele muda, marca `Dynamic`, e quase sempre não muda.
    """
    text = {id: json.dumps(made) for id, made in new.items()}
    listed = {id for id in {*new, *live.resources} if new.get(id) != live.resources.get(id)}
    if version != live.version:
        listed |= {id for id in text if "${Version}" in text[id] or '{"Ref": "Version"}' in text[id]}
    for resource in (one["ResourceChange"] for one in change.get("Changes") or ()):
        id, details = resource["LogicalResourceId"], resource.get("Details") or ()
        name = resource.get("PhysicalResourceId") or id
        if resource["Action"] == "Modify" and details and all(detail["Evaluation"] == "Dynamic" for detail in details):
            continue
        if id not in listed and not any(f'"{other}"' in text.get(id, "") for other in listed):
            return f"AWS would also change {name}, which is not on the list you approved."
        lost = resource["Action"] == "Remove" or resource.get("Replacement") in ("True", "Conditional")
        if lost and resource["ResourceType"] in _HOLDS:
            return f"AWS would replace {name}, and what is in it would be lost."
    return ""


def _reason(events: list[dict[str, Any]], rows: Sequence[Mapping[str, Any]]) -> str:
    """O primeiro erro é a causa. Os seguintes só dizem que o resto foi cancelado."""
    for event in events:
        why = event.get("ResourceStatusReason") or ""
        if event["ResourceStatus"].endswith("_FAILED") and "cancelled" not in why.lower() and event["ResourceType"] != _STACK:
            row = next((row for row in rows if event["LogicalResourceId"] in row["makes"]), None)
            what = f"{row['service']} {row['name']}" if row else event["LogicalResourceId"]
            inner = _WRAPPED.match(why)
            return f"AWS stopped at {what}: {_DETAIL.sub('', inner[1] if inner else why).strip(' .')[:400]}."
    return f"AWS stopped: {events[-1].get('ResourceStatusReason') or events[-1]['ResourceStatus']}"
