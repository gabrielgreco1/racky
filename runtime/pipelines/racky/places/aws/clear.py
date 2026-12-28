"""Apaga um pipeline: os endereços nos apps, o que roda, as credenciais e, se a pessoa pediu, os dados. Só sai o que tem o nosso rótulo e está na
lista aprovada, e no fim quem diz o que sobrou é a conta."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator, Mapping
from typing import Any

from racky.engine.opening import GOODBYE
from racky.places.aws import ports, record, retention
from racky.places.aws.api import Refused
from racky.places.aws.cloudformation import EVERY, Done, Live, Stacks
from racky.places.aws.session import Session, sentence, together
from racky.places.aws.template import CLOSED, SLOW, listed, many
from racky.places.base import Deployment, Item, NotApproved, Plan, Save, Say, SignInNeeded
from racky.ports import Jobs, Place, PlaceError

_STOPPING = 180  # segundos: a AWS dá 30 para uma tarefa se despedir
_FOUND = "Found, made by Racky"


class Removal:
    def __init__(self, session: Session, pipeline: str, deployment: Deployment):
        self._session, self._pipeline, self._deployment = session, pipeline, deployment
        self._cli = session.cli(deployment.account, deployment.region)
        self._access = session.access(deployment.account, deployment.region)
        self._stacks = Stacks(self._cli, session.now, session.sleep)
        self._hooks: list[dict[str, Any]] = json.loads(deployment.names.get("hooks", "[]"))

    def plan(self, data: bool) -> Plan:
        held, app = self._look()
        items = tuple(self._items(held, app, self._cli.sign_ins(self._pipeline), data))
        cost = "A few cents a month for the files and the table" if held and not data else "Nothing after this"
        warnings = tuple(self._warnings(held, app, data)) if items else ("Nothing of this pipeline is left in this account.",)
        where = self._deployment
        return Plan("aws", self._pipeline, where.account, where.region, where.version, items, cost, warnings, does="remove")

    def run(self, plan: Plan, say: Say, save: Save) -> list[Item]:
        """O que ainda está na conta: com `delete`, o que não saiu e o motivo; com `keep`, o que a pessoa quis guardar."""
        goes = {(item.service, item.name) for item in plan.items if item.change == "delete"}
        held, app = self._look()
        for live in (held, app):
            if live and record.of(live) in goes and not {record.row(row) for row in self._rows(live)} <= goes:
                raise NotApproved("The account changed. Review it again.")
        log = record.Record(self._deployment, save)
        log.note(state="removing")
        doors: list[Item] = []
        why: list[str] = []

        def gone(row: Mapping[str, Any]) -> None:
            log.gone(record.row(row))
            say(f"{row['service']} {row['name']} is gone")

        def what_runs() -> None:
            if app and record.of(app) in goes:
                doors.extend(self._say_goodbye(held, app, say))
                self._stop_all(held, app, say, gone)

        def sign_ins() -> None:
            self._erase_sign_ins(goes, log, say)

        def what_is_kept() -> None:
            if held and record.of(held) in goes and not why:  # com algo ainda rodando, a tabela e o bucket ganhariam mais
                if held.names:
                    self._empty(held, say)
                self._stacks.delete(held, gone)
            elif held and held.names:
                ports.S3Files(self._access, held.names["bucket"]).delete([record.COPY])
        for step in (what_runs, sign_ins, what_is_kept):  # o que não sai não segura o resto
            try:
                step()
            except SignInNeeded:
                raise
            except PlaceError as error:
                why.append(sentence(error))
                say(why[-1])
        return [*doors, *self._left(goes, " ".join(why), log)]

    # O que existe ----------------------------------------------------------------------------------------------------------------
    def _look(self) -> tuple[Live | None, Live | None]:
        self._session.owner(self._deployment.account)
        held, app = together([lambda: self._stacks.look(f"racky-{self._pipeline}-data", empty=True),
                              lambda: self._stacks.look(f"racky-{self._pipeline}-app", empty=True)])
        for live in (held, app):
            if live and live.rows:  # a que só guarda o nome ainda não tem rótulo, nem nada dentro
                live.check(ports.labels(self._pipeline))
        return held, app

    def _items(self, held: Live | None, app: Live | None, sign_ins: Mapping[str, Any], data: bool) -> Iterator[Item]:
        """Uma linha por coisa que está na conta. O que não está no registro ficou de uma criação que parou, ou veio de outro Mac."""
        known = {(one["kind"], one["name"]) for one in self._deployment.things}

        def item(logo: str, key: record.Key, detail: str, change: str, public: bool = False, keeps: bool = False) -> Item:
            return Item(logo, *key, detail if key in known else _FOUND, change, public, keeps)
        for name in sign_ins:
            yield item("aws_secrets", record.sign_in(self._pipeline, name), "A sign-in, encrypted", "delete")
        for live, change in ((app, "delete"), (held, "delete" if data else "keep")):
            if live:
                for row in self._rows(live):
                    yield item(row["logo"], record.row(row), row["detail"], change, row["public"], row["keeps"])
                yield item("aws_cloudformation", record.of(live), "The list AWS built this from", change)

    def _rows(self, live: Live) -> list[Mapping[str, Any]]:
        return self._stacks.standing(live) if live.broken else live.rows

    def _warnings(self, held: Live | None, app: Live | None, data: bool) -> Iterator[str]:
        if app and any(row["public"] for row in app.rows):
            yield "The public address closes for good. Apps that still send events to it will get errors."
        if app and any(row["detail"] == CLOSED for row in app.rows):
            yield SLOW
        if app and "Think" in app.resources:
            yield retention.STAYS
        for hook in self._hooks:
            if hook["hand"]:
                where = hook["app"] if hook["link"] else "the app that sends it"
                yield f"The address of {hook['title']} stays in {where}, where you put it. Take it out there too{_at(hook)}."
        if app and app.rows and not app.broken:
            depth = self._place(held, app).queue.depth()
            if depth.waiting + depth.working:
                yield f"{many(depth.waiting + depth.working, 'event')} in the queue will be lost."
        if held and data:
            yield "Every file and the table are erased for good."
        elif held:
            yield "The files and the table stay. A new pipeline with this name uses them."

    def _left(self, goes: set[record.Key], why: str, log: record.Record) -> list[Item]:
        """Lido da conta agora, e é isto que o registro passa a dizer."""
        try:
            held, app = self._look()
            sign_ins = self._cli.sign_ins(self._pipeline)
            found = list(self._items(held, app, sign_ins, False))
        except SignInNeeded:
            raise
        except PlaceError as error:
            raise PlaceError(f"{why} Racky could not see what is still in your account: {error}".strip()) from error
        log.only({(item.service, item.name): "made" for item in found})
        log.note()
        return [dataclasses.replace(item, change="delete", detail=why or "Still in your account") if (item.service, item.name) in goes else item
                for item in found]

    # Os endereços ----------------------------------------------------------------------------------------------------------------
    def _say_goodbye(self, held: Live | None, app: Live, say: Say) -> list[Item]:
        """Pede ao pipeline que tire cada endereço do app dele, enquanto ainda existe quem saiba fazer isso. Devolve os que ficaram lá."""
        waiting = self._registered(self._hooks)
        if waiting and app.rows and not app.broken:
            say(f"Taking the address out of {listed(hook['app'] for hook in waiting)}")
            order = [{"t": "hook", "source": hook["source"], "on": False, "code": self._deployment.version} for hook in waiting]  # como `closing`
            self._place(held, app).queue.send(order)
            until = self._session.now() + GOODBYE
            while waiting and self._session.now() < until:
                self._session.sleep(EVERY)
                waiting = self._registered(waiting)
        for hook in waiting:
            say(f"{hook['app']} still has the address of this pipeline")
        return [Item(hook["logo"], hook["app"], f"Address of {hook['title']}", f"It still sends events here. Take the address out there{_at(hook)}.",
                     "delete") for hook in waiting]

    def _registered(self, hooks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Os que o motor pôs no app sozinho e ainda não tirou."""
        vault = ports.SsmSecrets(self._access, self._pipeline)
        return [hook for hook in hooks if (vault.get(f"webhook-{hook['source']}") or {}).get("registered")]

    # O que roda e o que guarda ---------------------------------------------------------------------------------------------------
    def _place(self, held: Live | None, app: Live) -> Place:
        return ports.place(self._access, self._pipeline, {**(held.names if held else {}), **app.names}, now=self._session.now)

    def _stop_all(self, held: Live | None, app: Live, say: Say, gone: Done) -> None:
        """Enquanto apaga, o relógio ainda pode ligar uma tarefa, e a AWS não apaga um cluster com tarefa ligada: aí falha, e na segunda
        vez não há mais quem ligue outra."""
        jobs = self._place(held, app).jobs if "cluster" in app.names else None
        if jobs:
            self._stop_jobs(jobs, say)
            try:
                return self._stacks.delete(app, gone)
            except SignInNeeded:
                raise
            except PlaceError:
                self._stop_jobs(jobs, say)
        self._stacks.delete(app, gone)

    def _stop_jobs(self, jobs: Jobs, say: Say) -> None:
        try:
            busy = jobs.running()
        except Refused as error:
            if error.kind == "ClusterNotFoundException":  # a primeira tentativa já o apagou
                return
            raise
        for job in busy:
            jobs.stop(job)
        if busy:
            say(f"Stopping {many(len(busy), 'job')}")
        until = self._session.now() + _STOPPING
        while any(jobs.state(job) in ("starting", "running") for job in busy) and self._session.now() < until:
            self._session.sleep(EVERY)

    def _erase_sign_ins(self, goes: set[record.Key], log: record.Record, say: Say) -> None:
        there = {record.sign_in(self._pipeline, name): parameters for name, parameters in self._cli.sign_ins(self._pipeline).items()}
        for key in there.keys() & goes:
            self._cli.erase(there[key])
            log.gone(key)
        if there.keys() & goes:
            say(f"{many(len(there.keys() & goes), 'sign-in')} erased")

    def _empty(self, held: Live, say: Say) -> None:
        """A AWS só apaga um bucket vazio."""
        files, count = ports.S3Files(self._access, held.names["bucket"]), 0
        while some := files.list(""):
            files.delete([one.key for one in some])
            count += len(some)
            say(f"{many(count, 'file')} erased")


def _at(hook: Mapping[str, Any]) -> str:
    return f": {hook['link']}" if hook["link"] else ""
