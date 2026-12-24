"""As pilhas do CloudFormation: ler o que está de pé, trocar pelo molde que a pessoa aprovou, acompanhar e apagar.

Toda troca é um change set: antes de rodar, a AWS diz o que faria, e o que não está na lista aprovada para tudo.
"""

from __future__ import annotations

import contextlib
import json
import re
import secrets
import tempfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from racky.places.aws.session import Cli, Refusal, body_of
from racky.places.aws.template import compact
from racky.places.base import Say
from racky.ports import PlaceError, Unavailable

EVERY = 3       # segundos entre uma olhada e outra
LONGEST = 3600  # segundos acompanhando uma troca, que costuma levar de um a cinco minutos
_ALONE = 300    # segundos sem alcançar a AWS antes de desistir de acompanhar
_STACK = "AWS::CloudFormation::Stack"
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

    def runs(self, body: str, version: str) -> bool:
        """Já é este molde, com este código?"""
        new = json.loads(body)
        same = new["Resources"] == self.resources and new.get("Outputs") == self.body.get("Outputs")
        return same and ("Parameters" not in new or version == self.version)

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


class Stacks:
    def __init__(self, cli: Cli, now: Callable[[], float], sleep: Callable[[float], None]):
        self._cli, self._now, self._sleep = cli, now, sleep

    def look(self, name: str) -> Live | None:
        try:
            said = self._ask("describe-stacks", "--stack-name", name)["Stacks"][0]
        except Refusal as error:
            if error.kind == "ValidationError" and "does not exist" in str(error):
                return None
            raise
        if said["StackStatus"] in ("REVIEW_IN_PROGRESS", "DELETE_COMPLETE"):  # só um pedido de mudança que nunca rodou
            return None
        body = body_of(self._ask("get-template", "--stack-name", name, "--template-stage", "Original")["TemplateBody"])
        given = {one["ParameterKey"]: one["ParameterValue"] for one in said.get("Parameters") or ()}
        return Live(said["StackId"], name, said["StackStatus"], given.get("Version", ""), body,
                    {one["OutputKey"]: one["OutputValue"] for one in said.get("Outputs") or ()},
                    {one["Key"]: one["Value"] for one in said.get("Tags") or ()})

    def apply(self, name: str, body: str, version: str, labels: Mapping[str, str], say: Say) -> Live:
        """Deixa a pilha igual ao molde. Se já está, não pede nada."""
        live = self.look(name)
        if live:
            live.check(labels)
            if live.runs(body, version):
                return live
        change = self._propose(name, body, version, labels, live)
        if change:
            new = json.loads(body)
            surprise = _surprise(change, live, new["Resources"], version) if live else ""
            if surprise:
                self._forget(change, live)
                raise PlaceError(f"{surprise} Nothing was changed.")
            before = self._known(change["StackId"])
            try:
                self._ask("execute-change-set", "--change-set-name", change["ChangeSetId"], changes=True)
            except Refusal:
                with contextlib.suppress(PlaceError):  # o motivo que interessa é o primeiro
                    self._forget(change, live)
                raise
            self._follow(change["StackId"], before, new["Metadata"]["Racky"], ("CREATE_COMPLETE", "UPDATE_COMPLETE"), "ready", say)
        found = self.look(name)
        if not found:
            raise PlaceError(f"AWS said {name} was ready, and it is not there.")
        return found

    def delete(self, live: Live, say: Say) -> None:
        before = self._known(live.id)
        self._ask("delete-stack", "--stack-name", live.id, changes=True)
        self._follow(live.id, before, live.rows, ("DELETE_COMPLETE",), "gone", say)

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
                self._forget(change, live)
                why = change.get("StatusReason") or ""
                if live and ("didn't contain changes" in why or "No updates are to be performed" in why):
                    return None
                raise PlaceError(f"AWS did not accept the list for {name}: {why}")
            self._sleep(EVERY)
        return change

    def _forget(self, change: Mapping[str, Any], live: Live | None) -> None:
        self._ask("delete-change-set", "--change-set-name", change["ChangeSetId"], changes=True)
        if not live:  # o pedido já tinha feito a AWS guardar o nome da pilha
            self._ask("delete-stack", "--stack-name", change["StackId"], changes=True)

    def _follow(self, id: str, before: frozenset[str], rows: list[dict[str, Any]], good: tuple[str, ...], word: str, say: Say) -> None:
        """Diz cada linha da lista que termina, e volta quando a pilha termina. Lança com o motivo quando ela termina mal."""
        until, waiting, happened = self._now() + LONGEST, list(rows), []
        for event in self._news(id, before):
            if event:
                happened.append(event)
                done = {one["LogicalResourceId"] for one in happened if one["ResourceStatus"].endswith("_COMPLETE")}
                for row in [row for row in waiting if set(row["makes"]) <= done]:
                    waiting.remove(row)
                    say(f"{row['service']} {row['name']} is {word}")
                whole = event["ResourceType"] == _STACK and event["PhysicalResourceId"] == id
                if whole and event["ResourceStatus"] in good:
                    return
                if whole and not event["ResourceStatus"].endswith("_IN_PROGRESS"):
                    raise PlaceError(_reason(happened, rows))
            elif self._now() > until:
                raise PlaceError("AWS is taking more than an hour. It goes on by itself. Plan again later to see what is there.")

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


def _reason(events: list[dict[str, Any]], rows: list[dict[str, Any]]) -> str:
    """O primeiro erro é a causa. Os seguintes só dizem que o resto foi cancelado."""
    for event in events:
        why = event.get("ResourceStatusReason") or ""
        if event["ResourceStatus"].endswith("_FAILED") and "cancelled" not in why.lower() and event["ResourceType"] != _STACK:
            row = next((row for row in rows if event["LogicalResourceId"] in row["makes"]), None)
            what = f"{row['service']} {row['name']}" if row else event["LogicalResourceId"]
            inner = _WRAPPED.match(why)
            return f"AWS stopped at {what}: {_DETAIL.sub('', inner[1] if inner else why).strip(' .')[:400]}."
    return f"AWS stopped: {events[-1].get('ResourceStatusReason') or events[-1]['ResourceStatus']}"
