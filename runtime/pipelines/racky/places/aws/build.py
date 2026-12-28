"""Cria ou atualiza o que a pessoa aprovou. Todo passo pode repetir: quem para no meio deixa no registro o que existe, e dali dá para continuar
com o mesmo pedido ou apagar."""

from __future__ import annotations

import contextlib
import dataclasses
import math
import re
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from racky.engine import swap
from racky.engine.opening import opening
from racky.http import Client
from racky.model import Pipeline
from racky.places import package, repair
from racky.places.aws import packages, planner, ports, record, retention
from racky.places.aws.cloudformation import EVERY, Change, Live, Stacks
from racky.places.aws.session import Session, sentence
from racky.places.aws.template import many
from racky.places.base import Deployment, NotApproved, Plan, Save, Say, Unfinished
from racky.ports import PlaceError, Unavailable

PATIENCE = 120  # segundos: uma permissão nova demora um pouco para valer em toda a AWS
_SOON = re.compile(r"not authorized|AccessDenied")
T = TypeVar("T")


class Build:
    def __init__(self, session: Session, pipeline: Pipeline, plan: Plan, by: str, secrets: Mapping[str, Mapping[str, Any]], say: Say, save: Save):
        """Confere, sem mudar nada, que o código e a conta ainda são os que a pessoa aprovou."""
        if plan.does not in ("create", "code"):
            raise NotApproved("This is not a plan to create anything.")
        self._session, self._pipeline, self._plan, self._by, self._secrets, self._say = session, pipeline, plan, by, secrets, say
        self._content = packages.content(pipeline, session.aws.ran)
        if package.digest(self._content) != plan.code:
            raise NotApproved("The code changed after this plan was made. Review it again.")
        now, self._seen = planner.plan(session, pipeline, plan.account, None, self._content)
        if not _same(plan, now):
            raise NotApproved("The account changed. Review it again.")
        self._cli, self._access = session.cli(plan.account, plan.region), session.access(plan.account, plan.region)
        self._stacks = Stacks(self._cli, session.now, session.sleep)
        self._data, self._app = f"racky-{plan.pipeline}-data", f"racky-{plan.pipeline}-app"
        self._runs = self._seen.runs  # o SHA-256 do código que vale agora
        code = self._runs or "" if self._seen.app else ""
        self._record = record.Record(Deployment("aws", plan.pipeline, plan.account, plan.region, code[:12], session.now(), code=code,
                                                names={"hooks": record.hooks(pipeline)}), save)
        self._record.know(self._seen.data, self._seen.app)
        self._record.only(record.standing(plan.pipeline, (self._seen.data, self._seen.app), self._seen.secrets))

    def run(self) -> Deployment:
        try:
            if self._plan.does == "create":
                self._make()
            self._publish()
            self._record.note(version=self._plan.version, code=self._plan.code)
            self._check()
            self._open()
        except PlaceError as error:
            said = self._left(error)
            if isinstance(error, NotApproved):
                raise
            raise Unfinished(said, self._record.deployment) from error
        return self._record.deployment

    # Os recursos -----------------------------------------------------------------------------------------------------------------
    def _make(self) -> None:
        self._record.note(state="creating")
        changes = self._propose()
        try:
            held = self._apply(self._data, changes) or self._seen.data
            self._record.know(held, self._seen.app)
            self._upload()
            self._save_secrets()
            if not self._seen.app:  # ninguém roda ainda: a função já nasce com este código, e não com o de um pipeline apagado
                self._publish()
            app = self._apply(self._app, changes) or self._seen.app
            self._record.know(held, app)
            self._keep_messages()
        except PlaceError:
            self._forget(changes)
            raise
        self._drop_secrets()
        self._drop_code()
        if "think" not in (app.names if app else {}):  # desligado o conserto, sai também a regra que apagava estes arquivos
            self._drop_repairs()

    def _keep_messages(self) -> None:
        """Por último, porque vale para a conta inteira: se algo parar antes, ela fica como estava. Fora do registro: apagar não desfaz."""
        if retention.missing(self._seen.retention):
            retention.turn_on(self._cli)
            self._say(f"{retention.SERVICE} {retention.NAME} is ready")

    def _propose(self) -> dict[str, Change]:
        """As duas mudanças, antes de rodar qualquer uma: se a AWS faria mais do que a pessoa leu, nada mudou ainda."""
        changes: dict[str, Change] = {}
        try:
            for name in (self._data, self._app):
                self._record.making(("CloudFormation", name))
                change = self._stacks.propose(name, self._plan.files[f"{name}.json"], self._plan.version, ports.labels(self._plan.pipeline))
                if change:
                    changes[name] = change
        except PlaceError:
            self._forget(changes)
            raise
        return changes

    def _forget(self, changes: Mapping[str, Change]) -> None:
        for change in changes.values():
            with contextlib.suppress(PlaceError):  # o motivo que interessa é o primeiro
                self._stacks.forget(change)

    def _apply(self, name: str, changes: dict[str, Change]) -> Live | None:
        """A pilha como ficou, ou None quando não havia nada a mudar."""
        change = changes.pop(name, None)
        if not change:
            return None
        rows, old = [record.row(row) for row in change.rows], [record.row(row) for row in change.live.rows] if change.live else []
        self._record.making(*rows)
        self._stacks.execute(change, self._done)
        self._record.made(("CloudFormation", name), *rows)
        self._record.gone(*(row for row in old if row not in rows))
        live = self._stacks.look(name)
        if not live:
            raise PlaceError(f"AWS said {name} was ready, and it is not there.")
        return live

    def _done(self, row: Mapping[str, Any]) -> None:
        self._record.made(record.row(row))
        self._say(f"{row['service']} {row['name']} is ready")

    # O código e as credenciais ---------------------------------------------------------------------------------------------------
    def _upload(self) -> None:
        """O pacote que a AWS abre quando cria a função ou liga um contêiner."""
        files, key = self._files(), f"racky/{self._plan.version}.zip"
        if not files.list(key, limit=1):
            data = package.pack(self._content)
            self._say(f"Saving the code, {math.ceil(len(data) / 1e6)} MB")
            files.put(key, data, type="application/zip")

    def _drop_code(self) -> None:
        """Ficam o de agora e o anterior: um contêiner pode estar ligando com ele."""
        kept = {self._plan.version, self._seen.app.version if self._seen.app else ""}
        self._files().delete([one.key for one in self._files().list("racky/") if one.key.endswith(".zip") and one.key[6:-4] not in kept])

    def _drop_repairs(self) -> None:
        for folder in repair.KEEP_DAYS:
            while some := self._files().list(folder):
                self._files().delete([one.key for one in some])

    def _publish(self) -> None:
        names = {"queue": "", "dead": "", **self._record.deployment.names}  # antes da primeira criação não há fila, e aqui ela não é usada
        place = ports.place(self._access, self._plan.pipeline, names, now=self._session.now)
        swap.publish(place, self._content, by=self._by, why="published", now=self._session.now(), instead_of=self._runs)
        self._runs = self._plan.code

    def _save_secrets(self) -> None:
        """Por HTTPS, sem passar por argumento nem arquivo. O pipeline troca o token sozinho: criar de novo não pode pôr o antigo, que
        ficou no Mac, por cima do dele."""
        vault, listed = ports.SsmSecrets(self._access, self._plan.pipeline), {(item.service, item.name) for item in self._plan.items}
        for name, value in self._secrets.items():
            key = record.sign_in(self._plan.pipeline, name)
            if key not in listed:
                continue
            kept = vault.get(name)
            newest = value if kept is None or _moment(value) >= _moment(kept) else kept
            if (new := {**newest, "for": value.get("for") or []}) != kept:  # para quem ela serve é sempre o que a pessoa aprovou aqui
                self._record.making(key)
                vault.put(name, new)
                self._record.made(key)
                self._say(f"Sign-in {name} saved")

    def _drop_secrets(self) -> None:
        gone = {item.name.rpartition("/")[2] for item in self._plan.items if item.service == "Parameter Store" and item.change == "delete"}
        for name in sorted(gone & self._seen.secrets.keys()):
            self._cli.erase(self._seen.secrets[name])
            self._record.gone(record.sign_in(self._plan.pipeline, name))

    def _files(self) -> ports.S3Files:
        return ports.S3Files(self._access, self._record.deployment.names["bucket"])

    # O fim -----------------------------------------------------------------------------------------------------------------------
    def _check(self) -> None:
        """Pede ao próprio pipeline que leia tudo o que usa, com a permissão dele, e bate no endereço público."""
        self._say("Checking that it answers")
        said = self._patiently(lambda: self._session.call(self._record.deployment, "work", {"racky": "check"}))
        if said["version"] != self._plan.version:
            raise PlaceError(f"AWS still runs the code {said['version']}, not {self._plan.version}.")
        if said["missing"]:
            self._say(f"Still without a sign-in: {', '.join(said['missing'])}. What comes from there waits for it.")
        if self._record.deployment.address:
            self._patiently(self._knock)

    def _knock(self) -> None:
        """Um caminho que não existe: quem responde 404 é o nosso código. Sem permissão, a AWS responde 403 antes dele."""
        with contextlib.closing(Client(timeout=20.0)) as client:
            status = client.get(f"{self._record.deployment.address}/racky", ok=range(600)).status
        if status != 404:
            raise Unavailable(f"The public address answers {status} instead of our code.")

    def _patiently(self, step: Callable[[], T]) -> T:
        until = self._session.now() + PATIENCE
        while True:
            try:
                return step()
            except PlaceError as error:
                if self._session.now() > until or not (isinstance(error, Unavailable) or _SOON.search(str(error))):
                    raise
                self._session.sleep(EVERY)

    def _open(self) -> None:
        """A cópia do registro, e as primeiras ordens ao motor: pôr cada endereço no app dele e perguntar o que já existia. A cópia só diz
        "ready" depois delas: quem parou aqui no meio manda de novo, e o motor não faz nada duas vezes."""
        doors = [record.sign_in(self._plan.pipeline, f"webhook-{node.id}") for node in self._pipeline.of("source") if node.webhook]
        self._record.making(*doors)  # quem grava a chave de cada endereço é o motor
        end = record.Record(self._record.deployment, lambda _: None)
        end.made(*doors)
        end.note(state="ready")
        ready, copy, files = end.deployment, self._copy(), self._files()
        if not copy or dataclasses.replace(copy, at=ready.at) != ready:
            files.put(record.COPY, record.written(dataclasses.replace(ready, state="creating")), type="application/json")
            self._session.place(ready).queue.send(opening(self._pipeline, ready.address, ready.version))
            files.put(record.COPY, record.written(ready), type="application/json")
        self._record.made(*doors)
        self._record.note(state="ready")

    def _copy(self) -> Deployment | None:
        copy = self._files().get(record.COPY)
        return record.read(copy, self._plan.account) if copy else None

    def _left(self, error: PlaceError) -> str:
        """O motivo, o que está na conta agora e o que dá para fazer. O registro passa a dizer o mesmo."""
        why, before = sentence(error), self._seen.app
        try:
            held, app = self._stacks.look(self._data, empty=True), self._stacks.look(self._app, empty=True)
            things = record.standing(self._plan.pipeline, (held, app), self._cli.sign_ins(self._plan.pipeline))
            self._record.know(held, app)
            copy = self._copy() if held and held.names else None
        except PlaceError as problem:
            return f"{why} Racky could not see what is in your account now: {problem}"
        self._record.only(things)
        same = app and before and (app.version, app.body) == (before.version, before.body) and self._runs == self._seen.runs
        if same and copy and copy.state == "ready":
            self._record.note(state="ready")
            return f"{why} The pipeline runs as it did before. Plan again to try once more."
        self._record.note(state="creating")
        found = [f"{kind} {name}" for kind, name in things if kind != "Parameter Store"]
        count = len(things) - len(found)
        if not things:
            return f"{why} Nothing was created."
        return (f"{why} In your account now: {', '.join([*found, *([many(count, 'sign-in')] if count else [])])}. "
                "Plan again to go on from here, or remove the pipeline.")


def _same(plan: Plan, now: Plan) -> bool:
    """A conta ainda pede só o que a pessoa leu? Menos também serve: o mesmo plano continua o que parou no meio."""
    asked, asks = ({(item.service, item.name) for item in one.items if item.change != "keep"} for one in (plan, now))
    return now.facts["runs"] in (plan.facts["runs"], plan.code) and asks <= asked


def _moment(sign_in: Mapping[str, Any]) -> tuple[float, float]:
    return sign_in.get("signed_in_at") or 0, sign_in.get("renewed_at") or 0
