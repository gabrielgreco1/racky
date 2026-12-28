"""Cria ou atualiza, um passo de cada vez. Todo passo pode repetir: quem para no meio diz o que ficou, e um plano novo continua dali.

O registro é gravado antes e depois de cada coisa que nasce: se o app fechar no meio, o que está `making` pode existir, e o resto existe.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import re
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, TypeVar

from racky.engine import opening, swap
from racky.model import Pipeline
from racky.places import package, repair
from racky.places.azure import arm, fix, listing, names, planner
from racky.places.azure.crashes import crashes
from racky.places.azure.listing import Person
from racky.places.azure.ports import NoPermission, secret_name
from racky.places.azure.session import Session, reason
from racky.places.base import CommandFailed, Deployment, Plan, Save, Say, Unfinished
from racky.ports import Place, PlaceError, Unavailable

PATIENCE = 600  # segundos: o tempo que uma permissão nova pode levar para valer em todo o Azure
# O que o `az` escreve ao publicar. Passa sozinho: outra publicação no meio, uma permissão ou um endereço novo que ainda não chegou.
_PASSES = re.compile(r"ongoing deployment|another deployment is in progress|Status Code: (401|403|404|429|5\d\d)|not authorized|"
                     r"InaccessibleStorage|Failed to retrieve deployment status|Max retries exceeded|Connection aborted", re.I)
_SENT = re.compile(r"appears to be unhealthy|partially successful|still on-going|Failed to fetch host")  # o código já está lá
_PIP = re.compile(r'"[^"]*ERROR: ([^"\\|]+)')  # uma linha do pip, dentro do log em JSON
T = TypeVar("T")


class Build:
    def __init__(self, session: Session, pipeline: Pipeline, plan: Plan, content: dict[str, bytes], by: str,
                 secrets: Mapping[str, Mapping[str, Any]], say: Say, save: Save):
        self._session, self._pipeline, self._plan, self._content = session, pipeline, plan, content
        self._by, self._secrets, self._say, self._save = by, secrets, say, save
        self._facts, self._account, self._at = plan.facts, plan.account.id, session.now()
        self._person = Person(**plan.facts["person"])
        self._names: dict[str, str] = dict(plan.facts["names"])
        self._things = {(thing["kind"], thing["name"]): dict(thing) for thing in plan.facts["things"]}
        self._version, self._code, self._address = plan.facts["running"], plan.facts["code"], plan.facts["address"]

    def run(self) -> Deployment:
        self._save(self._made())
        for does, step in self._steps():
            self._say(does)
            try:
                step()
            except PlaceError as error:
                there = self._look()
                self._save(self._made())
                raise Unfinished(self._left(error, there), self._made()) from error
            self._save(self._made())
        done = self._made("ready")
        self._save(done)
        return done

    def _steps(self) -> Iterator[tuple[str, Callable[[], Any]]]:
        facts = self._facts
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
        if "fix" in facts and not facts["fix"]["granted"]:
            yield "Letting the fix use Claude", self._let
        if facts["budget"]:
            yield "Setting the budget e-mail", self._budget
        for name in listing.connections(self._pipeline):
            if name in self._secrets:
                yield f"Saving the sign-in {name}", functools.partial(self._save_secret, name)
        if facts["publish"]:
            yield "Publishing the code. This takes two or three minutes", self._publish
        yield "Saving the code that runs", self._keep
        if facts["infra"] or facts["publish"] or not facts["ready"]:
            yield "Waiting for the pipeline to answer", self._check
        if facts["stale"]:
            yield "Removing what no step needs now", self._drop
        if "unfix" in facts:
            yield "Removing what fixed it with the Mac closed", self._unfix
        yield "Starting it", self._open

    # Os passos -------------------------------------------------------------------------------------------------------------------
    def _confirm(self) -> None:
        """O serviço que faltava já está ligado: agora o Azure responde. Se ele fosse criar algo fora da lista, para aqui."""
        plan = self._plan
        said = planner.preview(self._session, plan.pipeline, self._account, plan.region, plan.files)
        listing.compare(said, self._parts(), self._person, ())

    def _create(self) -> None:
        """Um pedido só, e o Azure cria tudo: antes dele, cada coisa que falta entra no registro."""
        plan, record = self._plan, names.deployment(self._plan.pipeline, self._plan.region)
        order = {"kind": "record", "name": record, "id": f"/subscriptions/{self._account}/providers/Microsoft.Resources/deployments/{record}"}
        every = names.things(self._account, plan.pipeline, self._names)
        with planner.on_disk(plan.files) as (template, parameters), self._making(order, *every):
            made = self._change("deployment", "sub", "create", "--name", record, "--location", plan.region,
                                "--template-file", template, "--parameters", f"@{parameters}", timeout=3600)
        said = {name: one["value"] for name, one in made["properties"]["outputs"].items()}
        self._names |= {"template": self._facts["template"], "workspace": said["workspace"]}
        self._address = f"https://{said['host']}"

    def _let(self) -> None:
        """A permissão do pensador no recurso do Foundry da pessoa: fica fora do grupo, então é um pedido à parte, com o endereço exato."""
        at, home = names.address(self._account, self._names, "think_identity"), self._facts["fix"]["claude"]
        id, who = fix.on_claude(self._account, self._names, home), self._session.arm(self._account).principal(at)
        role = f"/subscriptions/{self._account}/providers/Microsoft.Authorization/roleDefinitions/{fix.CALLS_MODELS}"
        body = {"properties": {"roleDefinitionId": role, "principalId": who, "principalType": "ServicePrincipal"}}
        with (planner.on_disk({"permission.json": json.dumps(body)}) as (file,),
              self._making({"kind": "permission", "name": home.rpartition("/")[2], "id": id})):
            self._change("rest", "--method", "put", "--url", arm.grant(id), "--body", f"@{file}")

    def _budget(self) -> None:
        """Só avisa, e horas depois: quem para o gasto é o motor. Numa assinatura de menos de dois dias o Azure recusa, e isso não impede o
        resto."""
        when = {"half": (50, "Actual"), "full": (100, "Actual"), "soon": (100, "Forecasted")}
        body = {"properties": {
            "category": "Cost", "amount": self._facts["budget"], "timeGrain": "Monthly",
            "timePeriod": {"startDate": time.strftime("%Y-%m-01T00:00:00Z", time.gmtime(self._session.now()))},
            "notifications": {name: {"enabled": True, "operator": "GreaterThanOrEqualTo", "threshold": share, "thresholdType": kind,
                                     "contactEmails": [self._person.name]} for name, (share, kind) in when.items()}}}
        group = names.address(self._account, self._names, "group")
        thing = {"kind": "budget", "name": self._names["group"], "id": arm.budget_id(group)}
        with planner.on_disk({"budget.json": json.dumps(body)}) as (file,):
            try:
                with self._making(thing):
                    self._change("rest", "--method", "put", "--url", arm.budget(group), "--body", f"@{file}")
            except CommandFailed as error:
                del self._things["budget", self._names["group"]]
                self._say(f"Azure did not take the budget e-mail: {reason(error)} Everything else goes on. "
                          "Plan again in two days to add it.")

    def _save_secret(self, name: str) -> None:
        """O pipeline troca o token sozinho: publicar de novo não pode pôr por cima o antigo, que ficou no Mac. Para quais apps ele serve (`for`),
        quem diz é sempre o Mac, onde a pessoa disse sim."""
        vault, value = self._place().secrets, self._secrets[name]
        with self._making({"kind": "sign-in", "name": name, "id": f"{names.address(self._account, self._names, 'vault')}/secrets/{secret_name(name)}"}):
            kept = self._patiently(functools.partial(vault.get, name))
            if kept and _moment(kept) > _moment(value):
                value = {**kept, "for": value.get("for")}
            if kept != value:
                self._patiently(functools.partial(vault.put, name, value))

    def _publish(self) -> None:
        with tempfile.TemporaryDirectory(prefix="racky-") as folder:
            path = Path(folder, "code.zip")
            found = fix.told(self._names["queues"]) if "fix" in self._facts else {}
            path.write_bytes(package.pack(self._content | {"version.txt": self._plan.version.encode()} | found))
            self._patiently(lambda: self._send(path))
        self._names |= {"engine": self._facts["engine"], "published": self._plan.version}

    def _keep(self) -> None:
        """O código inteiro, em `code/`, e a ficha que diz que é ele que vale. Vem depois de publicar: o motor novo sabe ler o código velho por
        uns segundos, e o velho talvez não saiba ler o novo. Quem conserta roda só o Racky, e não alcança `code/`."""
        if "fix" in self._facts:
            racky = package.pack({name: data for name, data in self._content.items() if name.startswith("racky/")})
            self._patiently(lambda: self._place().files.put(f"{fix.BOOT}racky.zip", racky, type="application/zip"))
        self._patiently(lambda: swap.publish(self._place(), self._content, by=self._by, why="published", now=self._session.now()))
        self._version, self._code = self._plan.version, self._plan.code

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
        self._patiently(lambda: place.queue.send([{names.CHECK: {"id": id, "version": self._names["published"], "until": began + PATIENCE}}]))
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
        self._things = {key: thing for key, thing in self._things.items() if thing["id"] not in self._facts["stale"]}

    def _unfix(self) -> None:
        """As permissões primeiro. Depois os arquivos, que a regra do molde já não apaga, o papel, e quem o tinha, um de cada vez: o Azure
        não apaga um ambiente que ainda tem um job. Quem parar no meio passa aqui de novo."""
        gone = self._facts["unfix"]
        if gone["grants"]:
            self._change("role", "assignment", "delete", "--ids", *gone["grants"])
        if "fix" not in self._facts:
            files = self._place().files
            for folder in (*repair.KEEP_DAYS, fix.BOOT):
                while some := self._patiently(functools.partial(files.list, folder)):
                    self._patiently(functools.partial(files.delete, [one.key for one in some]))
        if gone["role"]:
            self._change("rest", "--method", "delete", "--url", arm.grant(gone["role"]))
        for id in gone["ids"]:
            self._change("resource", "delete", "--ids", id, timeout=1800)
        left = {*gone["grants"], *gone["ids"]}
        self._things = {key: thing for key, thing in self._things.items() if thing["id"] not in left}

    def _open(self) -> None:
        """A cópia do registro fica com os dados: é por ela que outro Mac assume o pipeline. Por último, o endereço de cada webhook entra no app e
        cada fonte faz a primeira pergunta."""
        self._look()  # uma criação que parou no meio pode ter anotado o que nunca nasceu
        for node in self._pipeline.of("source"):
            if node.webhook:
                self._things["address", node.id] = {"kind": "address", "name": node.id, "id": f"{self._address}/in/{node.id}", "state": "made"}
        self._save(self._made())
        place, copy = self._place(), json.dumps(dataclasses.asdict(self._made("ready")))
        self._patiently(lambda: place.files.put(names.RECORD, copy.encode(), type="application/json"))
        self._patiently(lambda: place.queue.send(opening.opening(self._pipeline, self._address, self._version)))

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

    def _parts(self) -> list[listing.Part]:
        every = names.names(self._account, self._plan.pipeline)
        every |= names.fix(self._account, self._plan.pipeline) if "fix" in self._facts else {}
        return listing.parts(self._pipeline, self._account, every, self._person, *planner.SIZES[self._pipeline.mode])

    def _place(self) -> Place:
        return self._session.connect(self._made())

    @contextlib.contextmanager
    def _making(self, *things: Mapping[str, str]) -> Iterator[None]:
        for thing in things:
            self._things.setdefault((thing["kind"], thing["name"]), {**thing, "state": "making"})
        self._save(self._made())
        yield
        for thing in things:
            self._things[thing["kind"], thing["name"]]["state"] = "made"

    def _made(self, state: str = "creating") -> Deployment:
        plan, things = self._plan, tuple(dict(thing) for thing in self._things.values())
        return Deployment("azure", plan.pipeline, plan.account, plan.region, self._version, self._at, self._address, dict(self._names), state,
                          things, self._code)

    def _look(self) -> set[str] | None:
        """Os endereços do que há no grupo agora, em minúscula. O que estava nascendo ou está lá, ou sai do registro. None quando não deu para
        ver: aí o registro fica como estava, porque tudo aquilo pode existir."""
        account, name = self._session.arm(self._account), self._names["group"]
        group = names.address(self._account, self._names, "group")
        try:
            there = {group.lower(), *(one["id"].lower() for one in account.inside(name))} if account.group(name) else set()
            there |= {arm.budget_id(group).lower()} if there and account.budget(name) else set()
            there |= {thing["id"].lower() for (kind, name), thing in self._things.items() if kind == "record" and account.recorded(name)}
            there |= {id.lower() for (kind, _), thing in self._things.items() if kind == "permission"
                      for id in account.permissions(thing["id"].partition("/providers/Microsoft.Authorization/")[0])}
            role = fix.role_at(self._account, self._plan.pipeline)
            there |= {role.lower()} if "fix" in self._facts and account.role(role) else set()
        except PlaceError:
            return None
        for key, thing in list(self._things.items()):
            if thing["id"].lower() in there:
                thing["state"] = "made"
            elif key[0] not in ("sign-in", "address") or group.lower() not in there:  # estes dois ficam dentro de outra coisa
                del self._things[key]
        return there

    def _left(self, error: PlaceError, there: set[str] | None) -> str:
        """O motivo, o que ficou na conta e o que dá para fazer."""
        why = reason(error)
        if there is None:
            return f"{why} Racky could not see what is in your account now. Plan again to go on from here, or remove the pipeline."
        found = [f"{part.item.service} {part.item.name}" for part in self._parts() if not part.grants and part.ids[0] in there]
        if not found:
            return f"{why} Nothing was created."
        found += [f"Budget {name}" for kind, name in self._things if kind == "budget"]
        still = " The code from before is still running." if self._version not in ("", self._plan.version) else ""
        return f"{why}{still} In your account now: {', '.join(found)}. Plan again to go on from here, or remove the pipeline."


def _moment(sign_in: Mapping[str, Any]) -> tuple[float, float]:
    return sign_in.get("signed_in_at") or 0, sign_in.get("renewed_at") or 0
