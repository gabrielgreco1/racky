"""Apaga um pipeline: o que roda, os segredos e, se a pessoa pediu, os dados. Só sai o que tem o nosso rótulo e está na lista aprovada."""

from __future__ import annotations

from collections.abc import Iterator

from racky.places.aws import ports
from racky.places.aws.api import Refused
from racky.places.aws.cloudformation import EVERY, Live, Stacks
from racky.places.aws.session import Session, sentence, together
from racky.places.aws.template import many
from racky.places.base import Deployment, Item, Plan, Say, SignInNeeded
from racky.ports import Jobs, Place, PlaceError

_STOPPING = 180  # segundos: a AWS dá 30 para uma tarefa se despedir


class Removal:
    def __init__(self, session: Session, pipeline: str, deployment: Deployment):
        self._session, self._pipeline, self._deployment = session, pipeline, deployment
        self._cli = session.cli(deployment.account, deployment.region)
        self._access = session.access(deployment.account, deployment.region)
        self._stacks = Stacks(self._cli, session.now, session.sleep)

    def plan(self, data: bool) -> Plan:
        held, app = self._look()
        secrets = [Item("aws_secrets", "Parameter Store", f"/racky/{self._pipeline}/{name}", "A sign-in, encrypted", "delete")
                   for name in self._cli.sign_ins(self._pipeline)]
        items = [*_rows(app, True), *secrets, *_rows(held, data)]
        cost = "A few cents a month for the files and the table" if held and not data else "Nothing after this"
        warnings = tuple(self._warnings(held, app, data)) if items else ("Nothing of this pipeline is left in this account.",)
        where = self._deployment
        return Plan("aws", self._pipeline, where.account, where.region, where.version, tuple(items), cost, warnings, does="remove")

    def run(self, plan: Plan, say: Say) -> None:
        goes = {item.name for item in plan.items if item.change == "delete"}
        try:
            held, app = self._look()
            if app and app.name in goes:
                self._stop_all(app, say)
            self._erase_secrets(say)
            if held and held.name in goes:
                self._empty(held, say)
                self._stacks.delete(held, say)
        except SignInNeeded:
            raise
        except PlaceError as error:
            raise PlaceError(f"{sentence(error)} What was not removed yet is still in your account. "
                             "Remove the pipeline again to go on.") from error

    def _look(self) -> tuple[Live | None, Live | None]:
        self._session.owner(self._deployment.account)
        held, app = together([lambda: self._stacks.look(f"racky-{self._pipeline}-data"),
                              lambda: self._stacks.look(f"racky-{self._pipeline}-app")])
        for live in (held, app):
            if live:
                live.check(ports.labels(self._pipeline))
        return held, app

    def _warnings(self, held: Live | None, app: Live | None, data: bool) -> Iterator[str]:
        if app and any(row["public"] for row in app.rows):
            yield "Apps that still send events to this pipeline will get errors."
        if app and not app.broken:
            depth = self._place(app).queue.depth()
            if depth.waiting + depth.working:
                yield f"{many(depth.waiting + depth.working, 'event')} in the queue will be lost."
        if held and data:
            yield "Every file and the table are erased for good."
        elif held:
            yield "The files and the table stay. A new pipeline with this name uses them."

    def _place(self, app: Live) -> Place:
        names = {name.lower(): value for name, value in app.outputs.items()}
        return ports.place(self._access, self._pipeline, names, now=self._session.now)

    def _stop_all(self, app: Live, say: Say) -> None:
        """Enquanto apaga, o relógio ainda pode ligar uma tarefa, e a AWS não apaga um cluster com tarefa ligada: aí falha, e na segunda
        vez não há mais quem ligue outra."""
        jobs = self._place(app).jobs if "Cluster" in app.outputs else None
        if jobs:
            self._stop_jobs(jobs, say)
            try:
                return self._stacks.delete(app, say)
            except SignInNeeded:
                raise
            except PlaceError:
                self._stop_jobs(jobs, say)
        self._stacks.delete(app, say)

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

    def _erase_secrets(self, say: Say) -> None:
        """Todos os deste pipeline, e não só os da lista: o motor pode ter criado um depois do plano."""
        names = self._cli.sign_ins(self._pipeline)
        self._cli.erase_sign_ins(self._pipeline, names)
        if names:
            say(f"{many(len(names), 'sign-in')} erased")

    def _empty(self, held: Live, say: Say) -> None:
        """A AWS só apaga um bucket vazio."""
        files, count = ports.S3Files(self._access, held.resources["Files"]["Properties"]["BucketName"]), 0
        while some := files.list(""):
            files.delete([one.key for one in some])
            count += len(some)
            say(f"{many(count, 'file')} erased")


def _rows(live: Live | None, goes: bool) -> Iterator[Item]:
    if live:
        change = "delete" if goes else "keep"
        for row in live.rows:
            yield Item(row["logo"], row["service"], row["name"], row["detail"], change, row["public"], row["keeps"])
        yield Item("aws_cloudformation", "CloudFormation", live.name, "The list AWS built this from", change)
