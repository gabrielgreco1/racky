"""Cria ou atualiza, um passo de cada vez. Todo passo pode repetir: quem para no meio diz o que ficou, e um plano novo continua dali."""

from __future__ import annotations

import functools
import json
import re
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, TypeVar

from racky.model import Pipeline
from racky.places import package
from racky.places.azure import arm, brake, listing, names, planner
from racky.places.azure.crashes import crashes
from racky.places.azure.listing import Person
from racky.places.azure.ports import NoPermission
from racky.places.azure.session import Session, reason
from racky.places.base import CommandFailed, Deployment, Plan, Say
from racky.ports import Place, PlaceError, Unavailable

PATIENCE = 600  # segundos: o tempo que uma permissão nova pode levar para valer em todo o Azure
# O que o `az` escreve ao publicar. Passa sozinho: outra publicação no meio, uma permissão ou um endereço novo que ainda não chegou.
_PASSES = re.compile(r"ongoing deployment|another deployment is in progress|Status Code: (401|403|404|429|5\d\d)|not authorized|"
                     r"InaccessibleStorage|Failed to retrieve deployment status|Max retries exceeded|Connection aborted", re.I)
_SENT = re.compile(r"appears to be unhealthy|partially successful|still on-going|Failed to fetch host")  # o código já está lá
_PIP = re.compile(r'"[^"]*ERROR: ([^"\\|]+)')  # uma linha do pip, dentro do log em JSON
T = TypeVar("T")


class Unfinished(PlaceError):
    """Parou no meio. `deployment` é o que já existe: com ele dá para planejar de novo e continuar, ou apagar. O motivo está em
    `__cause__`."""

    def __init__(self, message: str, deployment: Deployment):
        super().__init__(message)
        self.deployment = deployment


class Build:
    def __init__(self, session: Session, pipeline: Pipeline, plan: Plan, by: str, secrets: Mapping[str, Mapping[str, Any]], say: Say):
        self._session, self._pipeline, self._plan, self._by, self._secrets, self._say = session, pipeline, plan, by, secrets, say
        self._facts, self._account = plan.facts, plan.account.id
        self._names: dict[str, str] = dict(plan.facts["names"])
        self._version, self._address = plan.facts["running"], plan.facts["address"]
        self._content = planner.content(pipeline)

    def run(self) -> Deployment:
        for does, step in self._steps():
            self._say(does)
            try:
                step()
            except PlaceError as error:
                raise Unfinished(self._left(error), self._made()) from error
        return self._made()

    def _steps(self) -> Iterator[tuple[str, Callable[[], Any]]]:
        facts, publish = self._facts, self._version != self._plan.version
        for name in facts["off"]:
            yield f"Turning on {name}", functools.partial(self._change, "provider", "register", "--namespace", name, "--wait", timeout=900)
        if facts["purge"]:
            yield "Erasing the deleted Key Vault", functools.partial(
                self._change, "keyvault", "purge", "--name", self._names["vault"], "--location", self._plan.region, timeout=900)
        if facts["orphans"]:
            yield "Taking back the permissions of the old identity", functools.partial(
                self._change, "role", "assignment", "delete", "--ids", *facts["orphans"])
        if facts["infra"] and not facts["checked"]:
            yield "Checking the list with Azure", self._confirm
        if facts["infra"]:
            yield "Creating everything on the list. This takes a few minutes", self._create
        if facts["budget"]:
            yield "Setting the budget e-mail", self._budget
        if self._secrets:
            yield "Saving the sign-ins", self._save_secrets
        if facts["stopped"]:
            yield "Turning the pipeline on again", self._wake
        if publish:
            yield "Saving a copy of the code", self._keep
            yield "Publishing the code. This takes two or three minutes", self._publish
        if facts["infra"] or publish:
            yield "Waiting for the pipeline to answer", self._check
        if facts["stale"]:
            yield "Removing what no step needs now", self._drop

    # Os passos -------------------------------------------------------------------------------------------------------------------
    def _confirm(self) -> None:
        """O serviço que faltava já está ligado: agora o Azure responde. Se ele fosse criar algo fora da lista, para aqui."""
        plan, person = self._plan, Person(**self._facts["person"])
        every, size = names.names(self._account, plan.pipeline), planner.SIZES[self._pipeline.mode]
        said = planner.preview(self._session, plan.pipeline, self._account, plan.region, plan.files)
        listing.compare(said, listing.parts(self._pipeline, self._account, every, person, *size), person, ())

    def _create(self) -> None:
        plan = self._plan
        with planner.on_disk(plan.files) as (template, parameters):
            made = self._change("deployment", "sub", "create", "--name", names.deployment(plan.pipeline, plan.region),
                                "--location", plan.region, "--template-file", template, "--parameters", f"@{parameters}", timeout=3600)
        said = {name: one["value"] for name, one in made["properties"]["outputs"].items()}
        self._names |= {"template": self._facts["template"], "workspace": said["workspace"]}
        self._address = f"https://{said['host']}"

    def _budget(self) -> None:
        """Só avisa, e horas depois: quem para o gasto é `brake.py`. Numa assinatura de menos de dois dias o Azure recusa, e isso não
        impede o resto."""
        when = {"half": (50, "Actual"), "full": (100, "Actual"), "soon": (100, "Forecasted")}
        body = {"properties": {
            "category": "Cost", "amount": self._facts["budget"], "timeGrain": "Monthly",
            "timePeriod": {"startDate": time.strftime("%Y-%m-01T00:00:00Z", time.gmtime(self._session.now()))},
            "notifications": {name: {"enabled": True, "operator": "GreaterThanOrEqualTo", "threshold": share, "thresholdType": kind,
                                     "contactEmails": [self._facts["person"]["name"]]} for name, (share, kind) in when.items()}}}
        address = arm.budget(names.address(self._account, self._names, "group"))
        with planner.on_disk({"budget.json": json.dumps(body)}) as (file,):
            try:
                self._change("rest", "--method", "put", "--url", address, "--body", f"@{file}")
            except CommandFailed as error:
                self._say(f"Azure did not take the budget e-mail: {reason(error)} Everything else goes on. "
                          "Plan again in two days to add it.")

    def _save_secrets(self) -> None:
        """O pipeline troca o token sozinho: publicar de novo não pode pôr por cima o antigo, que ficou no Mac."""
        vault = self._place().secrets
        for name, value in self._secrets.items():
            kept = self._patiently(functools.partial(vault.get, name))
            if kept is None or kept != value and _moment(value) >= _moment(kept):
                self._patiently(functools.partial(vault.put, name, value))

    def _wake(self) -> None:
        brake.release(self._place().state, self._session.now())
        self._session.site(self._made()).start()

    def _keep(self) -> None:
        """O código inteiro, em `code/`: é de lá que o contêiner baixa, e é por ele que se volta a uma versão."""
        code = package.pack(self._content)
        self._patiently(lambda: self._place().files.put(f"code/{self._plan.version}.zip", code, type="application/zip"))

    def _publish(self) -> None:
        with tempfile.TemporaryDirectory(prefix="racky-") as folder:
            path = Path(folder, "code.zip")
            path.write_bytes(package.pack(self._content | {"version.txt": self._plan.version.encode()}))
            self._patiently(lambda: self._send(path))
        # Um conserto que trocou o código sem publicar deixou esta ficha para trás. Ela vale mais que o publicado, então agora diz o mesmo.
        now = {"version": self._plan.version, "at": self._session.now(), "by": self._by, "why": "published"}
        self._place().state.put("meta", "code", now)
        self._version = self._plan.version

    def _send(self, path: Path) -> None:
        try:
            self._change("functionapp", "deployment", "source", "config-zip", "--resource-group", self._names["group"],
                         "--name", self._names["app"], "--src", str(path), "--build-remote", "true", "--timeout", "600", timeout=1800)
        except CommandFailed as error:
            pip = _PIP.findall(error.said)
            if pip:
                raise PlaceError(f"Azure could not install the packages: {pip[-1].strip().rstrip('.')}. Check requirements.txt: each one "
                                 "needs a ready version for Linux.") from error
            if _SENT.search(error.said):
                self._say(f"Azure says: {reason(error)} Racky checks that itself now.")
            elif _PASSES.search(error.said):
                raise Unavailable(f"Azure did not take the code: {reason(error)}") from error
            else:
                raise

    def _check(self) -> None:
        """Pede uma resposta ao próprio pipeline, pela fila: prova que o código novo subiu e que a identidade dele alcança o que precisa."""
        place, began, id = self._place(), self._session.now(), uuid.uuid4().hex
        self._patiently(lambda: place.queue.send([{names.CHECK: {"id": id, "version": self._plan.version, "until": began + PATIENCE}}]))
        while (answer := self._patiently(lambda: place.state.get(names.CHECK, id))) is None:
            if self._session.now() >= began + PATIENCE:
                raise PlaceError(f"The code is there, but the pipeline did not answer in {PATIENCE // 60} minutes.{self._why(began)}")
            self._session.sleep(5)
        wanted = {"work", "clock", *(["receive"] if listing.receives(self._pipeline) else [])}
        lost = wanted - self._session.arm(self._account).functions(names.address(self._account, self._names, "app"))
        if lost:
            raise PlaceError(f"Azure did not find the function {', '.join(sorted(lost))} in the code.")
        if answer.data["missing"]:
            self._say(f"Still without a sign-in: {', '.join(answer.data['missing'])}. What comes from there waits for it.")

    def _why(self, since: float) -> str:
        try:
            found = crashes(self._session, self._made(), since)
        except PlaceError as error:
            return f" Racky could not read the log to say why: {error}"
        return f" Azure wrote: {' '.join(found[0]['text'].split())[:300]}" if found else ""

    def _drop(self) -> None:
        self._change("resource", "delete", "--ids", *self._facts["stale"], timeout=1800)
        self._names = {name: value for name, value in self._names.items() if name not in names.HEAVY}

    # Por dentro ------------------------------------------------------------------------------------------------------------------
    def _change(self, *arguments: str, **options: Any) -> Any:
        return self._session.run(*arguments, account=self._account, changes=True, **options)

    def _patiently(self, step: Callable[[], T]) -> T:
        until, wait = self._session.now() + PATIENCE, 5
        while True:
            try:
                return step()
            except (NoPermission, Unavailable) as error:
                if self._session.now() + wait > until:
                    raise
                self._say(f"{error} This is normal right after creating. Trying again in {wait} seconds.")
                self._session.sleep(wait)
                wait = min(60, wait * 2)

    def _place(self) -> Place:
        return self._session.connect(self._made())

    def _made(self) -> Deployment:
        plan, at = self._plan, self._session.now()
        return Deployment("azure", plan.pipeline, plan.account, plan.region, self._version, at, self._address, dict(self._names))

    def _left(self, error: PlaceError) -> str:
        """O motivo, o que ficou na conta e o que dá para fazer."""
        why, account = reason(error), self._session.arm(self._account)
        try:
            group = self._names["group"]
            there = {group, *(one["name"] for one in account.inside(group))} if account.group(group) else set()
        except PlaceError as problem:
            return f"{why} Racky could not see what is in your account now: {problem}"
        found = [f"{item.service} {item.name}" for item in self._plan.items if item.name in there and item.change != "delete"]
        if not found:
            return f"{why} Nothing was created."
        still = " The code from before is still running." if self._version not in ("", self._plan.version) else ""
        return f"{why}{still} In your account now: {', '.join(found)}. Plan again to go on from here, or remove the pipeline."


def _moment(sign_in: Mapping[str, Any]) -> tuple[float, float]:
    return sign_in.get("signed_in_at") or 0, sign_in.get("renewed_at") or 0
