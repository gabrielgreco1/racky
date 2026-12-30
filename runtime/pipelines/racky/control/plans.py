"""Os planos: o que será criado, mudado ou apagado num lugar, congelado, e o andamento depois do sim.

Planejar não escreve nada na conta. O sim vale para o que está em `plans/<id>.zip` e no JSON do plano, e tudo é conferido de novo antes do primeiro
comando. Quem cria anda numa linha própria; o que ele já fez está sempre no disco (`deployment.json`), porque o app pode fechar no meio.

Mudar de lugar: o novo nasce parado, ao lado do velho. Só depois da cópia do estado ele passa a ser o que vale, e o velho fica parado em
`Shelf.others` até a pessoa apagar.
"""

from __future__ import annotations

import contextlib
import re
import shlex
import tempfile
import threading
import time
import traceback
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from racky import model
from racky.control import words
from racky.control.folder import OURS, node_at, put, rewritten, shown, spread, theirs, unzipped, wanted, write
from racky.control.gate import Who
from racky.control.parts import Doc, Files, Parts
from racky.control.server import Problem
from racky.control.store import Change, Link, Planned, Shelf, same_place, save
from racky.engine import hold, move
from racky.engine.kit import Kit
from racky.model import Pipeline
from racky.places import package
from racky.places.base import Account, Approval, Deployer, Deployment, Item, NotApproved, Plan, SignInNeeded, Thing, Unfinished, heard
from racky.ports import Place, PlaceError, Unavailable

FRESH = 60            # segundos que a lista de contas vale sem perguntar de novo
SETTLE = 300          # segundos que o que já estava na fila tem para sair dela, antes de copiar o estado
PATIENCE = 120        # e que a cópia espera por um lugar que não respondeu ou ainda está terminando alguma coisa
MOVING = "moving"     # `why` em `meta/paused`: só esta pausa se desfaz sozinha quando a mudança não dá certo
REGIONS = {"aws": "us-east-1", "gcp": "us-central1", "azure": "eastus2"}   # quando nem a pasta nem a conta dizem uma; a pessoa a lê no plano
AGAIN = {"id": "plan.make", "label": "Make the plan again", "style": "primary"}
NOTHING = "Nothing changed since the last time, so there is nothing to approve."
CLOSED = "Racky closed before this was over. What it had done until then is still there."
_SECRET = re.compile(r"--?[\w-]*(password|token|api-key|account-key|access-key|secret-string|connection-string|headers?)")


class Plans:
    def __init__(self, parts: Parts, sleep: Callable[[float], None] = time.sleep):
        self._parts, self._sleep = parts, sleep
        self._known: dict[str, tuple[float, list[Account] | PlaceError]] = {}   # lugar → quando respondeu, e as contas ou o não
        self._asking: dict[str, threading.Lock] = {}
        self._told: set[tuple[str, str]] = set()                                # (pipeline, lugar antigo) que ainda recebe avisos, dito uma vez
        self._lock = threading.Lock()

    def open(self) -> None:
        for name in self._parts.store.names():
            shelf = self._parts.store.of(name)
            for planned in shelf.plans:
                if planned.state == "creating":
                    try:
                        self._cut_short(shelf, planned)
                    except Problem as error:                           # o registro não abre: isso a tela já diz, e o plano não anda mesmo assim
                        self._parts.log.error("%s: %s", name, error)
                        shelf.keep(replace(planned, state="failed", error=CLOSED))

    def _cut_short(self, shelf: Shelf, planned: Planned) -> None:
        there = next((one for one in _all(shelf) if _is_for(one, planned.plan)), None)
        if planned.plan.does != "remove" and there and there.state == "ready" and there.at >= planned.at and same_place(there, shelf.deployment):
            shelf.keep(replace(planned, state="done", rows=dict.fromkeys(_moving_rows(planned.plan), "done")))   # faltou só anotar
            self._go_on_aside(shelf.name, there)                       # e, numa mudança de lugar, talvez ligar o novo
            return
        doing = next((row for row, state in planned.rows.items() if state == "doing"), "")
        rows = {row: "failed" if state == "doing" else state for row, state in planned.rows.items()}
        shelf.keep(replace(planned, state="failed", error=CLOSED, failed=doing, rows=rows))
        old = shelf.deployment
        if planned.plan.does != "remove" and old and not _is_for(old, planned.plan):
            self._go_on_aside(shelf.name, old)

    def _go_on_aside(self, name: str, one: Deployment) -> None:
        threading.Thread(target=self._go_on, args=(name, one), name=f"racky-resume-{name}", daemon=True).start()

    # As contas ---------------------------------------------------------------------------------------------------------------------------
    def accounts(self, place: str, *, fresh: bool = False) -> list[Account]:
        known = self._known.get(place)
        if known is None or fresh:
            self._ask(place, None if fresh else 0.0)
            known = self._known[place]
        elif self._parts.now() - known[0] >= FRESH:
            threading.Thread(target=self._look_again, args=(place,), name=f"racky-accounts-{place}", daemon=True).start()
        if isinstance(known[1], PlaceError):
            raise known[1].with_traceback(None)
        return list(known[1])

    def _ask(self, place: str, since: float | None) -> None:
        """Uma pergunta por vez em cada lugar. Quem esperou por outra não repete a pergunta, a não ser que tenha pedido a resposta de agora."""
        deployer = self._deployer(place)
        with self._lock:
            asking = self._asking.setdefault(place, threading.Lock())
        with asking:
            if since is not None and place in self._known and self._known[place][0] > since:
                return
            try:
                answer: list[Account] | PlaceError = deployer.accounts()
            except Unavailable:       # sem rede não se sabe nada: a resposta de antes continua valendo
                raise
            except PlaceError as error:
                answer = error
            self._known[place] = self._parts.now(), answer

    def _look_again(self, place: str) -> None:
        with self._lock:
            asking = self._asking.setdefault(place, threading.Lock())
        if asking.locked():
            return
        before = self._known[place]
        try:
            self._ask(place, before[0])
        except PlaceError as error:
            self._parts.log.info("The accounts of %s could not be read: %s", place, error)
            return
        if str(self._known[place][1]) != str(before[1]):
            self._parts.watch.changed()

    def found(self, place: str) -> list[Thing]:
        deployer = self._deployer(place)
        return [thing for account in self.accounts(place) if not account.problem for thing in deployer.found(account)]

    def _signed_in(self, place: str) -> list[Account]:
        """As contas de agora. Um plano nunca se apoia numa resposta guardada."""
        try:
            return self.accounts(place, fresh=True)
        except SignInNeeded:
            raise Problem(f"Sign in to {_title(place)} first.", 409, _sign_in(place)) from None
        except PlaceError as error:
            raise Problem(str(error), 502, _sign_in(place) if "not installed" in str(error) else None) from None

    def _account(self, shelf: Shelf, place: str) -> Account:
        """A que a pessoa escolheu; a em que ele já roda; a única que há. Com mais de uma, nunca se adivinha."""
        known, chosen, running = self._signed_in(place), shelf.choice["account"], shelf.deployment
        if not known:
            raise Problem(f"There is no account in {_title(place)} to use yet.", 409, _sign_in(place))
        if chosen and chosen["place"] == place:
            account = _match(known, chosen["id"], chosen["choice"])
        elif running and running.place == place:
            account = _match(known, running.account.id, running.account.choice)
        else:
            account = known[0] if len(known) == 1 else None
            if account is None:
                raise Problem(f"You have {len(known)} accounts in {_title(place)}. Choose which one {shelf.name} uses.", 409)
        if account is None:
            name = chosen["name"] if chosen and chosen["place"] == place else running.account.name
            raise Problem(f"You are not signed in to {name} any more. Sign in again, or choose another account.", 409, _sign_in(place))
        if account.problem:
            raise Problem(f"{account.name} cannot be used yet. {account.problem}.".replace("..", "."), 409, _sign_in(place))
        return account

    def _only(self, place: str) -> Account | None:
        """A única conta que já se sabe haver ali, sem perguntar: serve para sugerir a região, que a pessoa lê no plano."""
        known = self._known.get(place, (0.0, []))[1]
        return known[0] if isinstance(known, list) and len(known) == 1 else None

    def _deployer(self, place: str) -> Deployer:
        if place not in self._parts.watch.places:
            raise Problem(f"Racky cannot use {_title(place)} on this Mac.", 409)
        return self._parts.watch.places[place]

    # O que a pessoa e o agente escolhem --------------------------------------------------------------------------------------------------
    def choose(self, name: str, *, place: str = "", account: str = "", region: str = "") -> None:
        shelf = self._parts.store.of(name)
        folder = Path(shelf.link.folder)
        before = model.draft(folder)[0]
        place = place or before.place
        found = None
        if account:
            found = _named(self.accounts(place), account)
            if found is None:
                raise Problem("This account is not in the list any more. Look again.", 404)
            if found.problem:
                raise Problem(f"{found.name} cannot be used yet. {found.problem}.".replace("..", "."), 409)
        stays = before.region if place == before.place and (shelf.deployment or not (found and found.region)) else ""
        region = "" if place == "mac" else region or stays or _region(place, found or self._only(place))
        text = rewritten(folder, lambda text, data: put(put(text, ("place",), place), ("region",), region))
        with shelf.turn:
            write(folder / "pipeline.json", text.encode())
            if found or place != before.place:
                shelf.choose(account=asdict(found) if found else None)
        self._parts.watch.changed(name)
        self._plan_again(shelf)

    def step(self, name: str, node: str, runs: str, why: str, who: Who) -> None:
        if runs not in model.WORK:
            raise Problem("Choose a function, a job or a browser.")
        shelf = self._parts.store.of(name)
        file, whose = Path(shelf.link.folder) / "pipeline.json", "mine" if who.person else "claude"
        text = rewritten(file.parent, lambda text, data: put(text, (*node_at(data, node), "runs"), runs))
        with shelf.turn:
            choice = shelf.choice
            shelf.choose(**{whose: {**choice[whose], node: {"runs": runs, "why": words.short(why, 300)}}})
            theirs_ = choice["mine"].get(node)
            if who.person or not theirs_:
                write(file, text.encode())
        self._parts.watch.changed(name)
        if who.person:
            self._plan_again(shelf)
        elif theirs_ and theirs_["runs"] != runs:
            raise Problem(f"The person chose {theirs_['runs']} for {node}, and that stays. Your suggestion is next to it on the screen.", 409)

    def use(self, name: str, choice: str) -> None:
        shelf = self._parts.store.of(name)
        running, live, chosen = shelf.deployment, self._parts.changes.live(name), shelf.choice
        ours = {node: one["runs"] for node, one in chosen["claude"].items()}
        if choice == "today":
            if running is None or live is None:
                raise Problem(f"{name} is not running yet.", 409)
            runs = {node.id: node.runs for node in live.nodes}
            new = {"account": None, "mine": {node: {"runs": runs[node], "why": "As it runs today."} for node in ours if node in runs and runs[node] != ours[node]}}
        elif choice == "claude":
            runs, new = ours, {"mine": {node: one for node, one in chosen["mine"].items() if node not in ours}}   # senão o plano devolveria a da pessoa
        else:
            runs, new = {node: one["runs"] for node, one in chosen["mine"].items()}, {}
        if not runs:
            raise Problem("There is no such choice any more. Look again.", 409)

        def edit(text: str, data: dict[str, Any]) -> str:
            if choice == "today":
                text = put(put(text, ("place",), running.place), ("region",), running.region)
            for place, node in enumerate(data["nodes"]):
                if (want := runs.get(node.get("id"))) and node.get("runs", "function") != want:
                    text = put(text, ("nodes", place, "runs"), want)
            return text
        folder = Path(shelf.link.folder)
        text = rewritten(folder, edit)
        with shelf.turn:
            write(folder / "pipeline.json", text.encode())
            shelf.choose(**new)
        self._parts.watch.changed(name)
        self._plan_again(shelf)

    def signed_in(self, name: str) -> None:
        shelf = self._parts.store.of(name)
        if shelf.plans and shelf.plans[0].state == "open" and shelf.plans[0].missing and not self._parts.signin.missing(name):
            self._plan_again(shelf)

    def _plan_again(self, shelf: Shelf) -> None:
        """Um plano na tela, ou um pipeline que já roda, não muda com a escolha: ela pede outro plano, que chega sozinho."""
        if shelf.deployment is None and not (shelf.plans and shelf.plans[0].state == "open"):
            return

        def make() -> None:
            try:
                self.make(shelf.name, "person")
            except (Problem, PlaceError) as error:
                if str(error) != NOTHING:                              # voltou a ser como já roda: não há plano, e não há nada a contar
                    shelf.log("fact", title="The new plan could not be made", text=str(error), tone="warn")
                self._parts.watch.changed(shelf.name)
        threading.Thread(target=make, name=f"racky-plan-{shelf.name}", daemon=True).start()

    # Planejar ----------------------------------------------------------------------------------------------------------------------------
    def make(self, name: str, by: str) -> Planned | Change:
        shelf = self._parts.store.of(name)
        _still(shelf)
        id, before = shelf.new_id("p"), shelf.deployment
        if before and before.state == "removing":
            raise Problem(f"{name} is only half deleted {_at(before.place)}. Finish that first.", 409,
                          {"id": "remove", "label": "Delete the rest", "style": "danger"})
        running = self._parts.changes.running(name) if before and before.state == "ready" else {}   # traz antes o conserto que a nuvem fez
        draft = self._draft(shelf)
        account = self._account(shelf, draft.place)
        draft = self._draft(shelf, account)
        current = self._current(shelf, draft, account)
        moving = before is not None and not same_place(before, current)
        if moving and before.state != "ready":
            raise Problem(f"Creating {name} {_at(before.place)} stopped in the middle. Remove it from there first, or go on with it there.", 409)
        told: list[Doc] = []
        with _listening(draft.place, told.append):
            plan, content = self._frozen(draft, account, current)
        if running and not moving:
            packages, files = wanted(content) != wanted(running), _changed(running, content)
            if plan.does == "code" and files and not packages:
                return self._change(shelf, files, content, by)
            if all(item.change == "keep" for item in plan.items) or plan.does == "code" and not packages:
                self._put_away(shelf, ("open", "failed"))
                raise Problem(NOTHING, 409)
        files, hosts = self._parts.changes.told(running, content, shelf.link.agent)
        planned = Planned(id, plan, self._parts.now(), by, undoes=self._parts.changes.undoes(name, content), base=package.digest(running) if running else "",
                          files=files, hosts=hosts)
        save(shelf.pack("plans", id), package.pack(content))
        for file, text in plan.files.items():
            save(shelf.folder / "plans" / id / Path(file).name, text.encode())
        _tell(shelf, id, told)
        kept = self._keep_newest(shelf, planned)
        if kept is planned and (missing := tuple(one.connection for one in self._parts.signin.missing(name))):   # só agora o login sabe que lugar é
            kept = replace(planned, missing=missing)
            shelf.keep(kept)
        self._parts.watch.changed(name)
        return kept

    def _draft(self, shelf: Shelf, account: Account | None = None) -> Pipeline:
        """A pasta de agora. Com a conta já escolhida, também o que falta escrever nela: a região, e onde a pessoa quis que cada passo rodasse."""
        folder = Path(shelf.link.folder)
        if account:
            def edit(text: str, data: dict[str, Any]) -> str:
                if account.place != "mac" and not data.get("region"):
                    text = put(text, ("region",), _region(account.place, account))
                for place, node in enumerate(data["nodes"]):
                    if (mine := shelf.choice["mine"].get(node.get("id"))) and node.get("runs", "function") != mine["runs"]:
                        text = put(text, ("nodes", place, "runs"), mine["runs"])
                return text
            with shelf.turn:
                before, text = (folder / "pipeline.json").read_text("utf-8"), rewritten(folder, edit)
                if text != before:
                    write(folder / "pipeline.json", text.encode())
        draft, problems = model.draft(folder)
        problems = [one for one in problems if one.kind != "note" and (account or one.path != "region")]   # sem conta ainda não se sabe a região
        if problems:
            raise Problem(f"{shelf.name} is not ready for a plan. {problems[0]}", 409)
        return draft

    def _current(self, shelf: Shelf, draft: Pipeline, account: Account) -> Deployment | None:
        """O que já existe dele nesta conta e região. Na mesma conta, em outra região: o que roda, e o lugar mesmo diz que não dá."""
        before = shelf.deployment
        for one in _all(shelf):
            if (one.place, one.account.id, one.region) == (draft.place, account.id, draft.region or ""):
                return one
        return before if before and (before.place, before.account.id) == (draft.place, account.id) else None

    def _frozen(self, draft: Pipeline, account: Account, current: Deployment | None) -> tuple[Plan, Files]:
        """O plano e o pacote que ele congela. Tudo sai de uma cópia: a pasta pode mudar enquanto a nuvem responde."""
        deployer, title = self._deployer(draft.place), _title(draft.place)
        try:
            with tempfile.TemporaryDirectory(prefix="racky-") as folder:
                content = package.files(draft, draft.place)
                pipeline = _opened(content, Path(folder))
                if whole := getattr(deployer, "content", None):   # com os pacotes de requirements.txt, já prontos para o lugar
                    content = whole(pipeline)
                    pipeline = _opened(content, Path(folder))
                plan = deployer.plan(pipeline, account, current)
        except SignInNeeded:
            raise Problem(f"Sign in to {title} first.", 409, _sign_in(draft.place)) from None
        except model.Invalid as error:
            raise Problem(f"{draft.name} is not ready for a plan. {error.problems[0]}", 409) from None
        except ValueError as error:               # uma chave na pasta, ou uma pasta grande demais
            raise Problem(words.sentence(str(error)), 409) from None
        except PlaceError as error:
            raise Problem(str(error), 409) from None
        if package.digest(content) != plan.code:
            raise Problem(f"Racky cannot keep the packages of requirements.txt for {title} yet. Take them out to use it.", 409)
        return plan, content

    def _change(self, shelf: Shelf, files: list[str], content: Files, by: str) -> Change:
        change = self._parts.changes.propose(shelf.name, content, kind="change", title=f"New code for {shelf.name}", why=f"Changes {words.listed(files)}.",
                                             by=shelf.link.agent if by == "agent" else "person")
        self._put_away(shelf, ("open",))
        return change

    def _put_away(self, shelf: Shelf, states: Sequence[str]) -> None:
        with shelf.turn:
            for planned in shelf.plans:
                if planned.state in states:
                    shelf.keep(replace(planned, state="discarded"))

    def _keep_newest(self, shelf: Shelf, planned: Planned) -> Planned:
        """Dois planos feitos ao mesmo tempo: vale o que começou por último, que leu a pasta mais nova."""
        with shelf.turn:
            _still(shelf)
            newer = next((one for one in shelf.plans if one.id > planned.id and one.state == "open"), None)
            if newer:
                shelf.keep(replace(planned, state="discarded"))
                return newer
            self._put_away(shelf, ("open",))
            shelf.keep(planned)
            return planned

    def removal(self, name: str, by: str, *, keep_data: bool = True, place: str = "") -> Planned:
        shelf = self._parts.store.of(name)
        _still(shelf)
        there = next((one for one in _all(shelf) if not place or one.place == place), None)
        if there is None:
            raise Problem(f"Nothing of {name} was created{f' {_at(place)}' if place else ''}, so there is nothing to delete.", 409)
        id, account = shelf.new_id("p"), _match(self._signed_in(there.place), there.account.id, there.account.choice)
        if account is None or account.problem:
            raise Problem(f"You are not signed in to {there.account.name} any more. Sign in again to delete what is there.", 409, _sign_in(there.place))
        told: list[Doc] = []
        with _listening(there.place, told.append):
            try:
                plan = self._deployer(there.place).removal(name, replace(there, account=account), not keep_data)
            except SignInNeeded:
                raise Problem(f"Sign in to {_title(there.place)} first.", 409, _sign_in(there.place)) from None
            except PlaceError as error:
                raise Problem(str(error), 409) from None
        _tell(shelf, id, told)
        planned = self._keep_newest(shelf, Planned(id, plan, self._parts.now(), by, keep_data=keep_data))
        self._parts.watch.changed(name)
        return planned

    def forget(self, name: str) -> None:
        shelf = self._parts.store.of(name)
        if not shelf.going.acquire(blocking=False):
            raise Problem("This pipeline is changing now. Wait for it to finish.", 409)
        try:
            _still(shelf)
            self._parts.store.forget(name)
        finally:
            shelf.going.release()
        self._parts.signin.gone(name)
        self._parts.watch.stopped(name)

    def discard(self, name: str, id: str) -> None:
        shelf = self._parts.store.of(name)
        with shelf.turn:
            planned = _waiting(shelf, id)
            shelf.keep(replace(planned, state="discarded"))
        self._parts.agents.tell(name, "The person closed the plan without approving it. Nothing changed.")
        self._parts.watch.changed(name)

    def terminal(self, name: str) -> list[Doc]:
        shelf = self._parts.store.of(name)
        last = shelf.plans[:1]
        return [{one: line[one] for one in ("who", "logo", "text", "tone")} for line in (shelf.lines(f"plans/{last[0].id}.jsonl") if last else ())]

    # O sim -------------------------------------------------------------------------------------------------------------------------------
    def approve(self, name: str, id: str, approval: Approval) -> None:
        shelf = self._parts.store.of(name)
        plan = _waiting(shelf, id).plan
        try:
            approval.check(plan, self._parts.now())
        except NotApproved as error:
            raise Problem(str(error), 409, AGAIN) from None
        if not shelf.going.acquire(blocking=False):
            raise Problem("Another change of this pipeline is going live. Try again in a moment.", 409)
        try:
            content, secrets = self._still_true(shelf, _waiting(shelf, id))
            with shelf.turn:
                planned = replace(_waiting(shelf, id), state="creating", rows={}, error="", failed="")
                shelf.keep(planned)
            threading.Thread(target=self._carry, args=(shelf, planned, approval, content, secrets), name=f"racky-build-{name}", daemon=True).start()
        except BaseException:
            shelf.going.release()
            raise
        self._parts.watch.changed(name)

    def _still_true(self, shelf: Shelf, planned: Planned) -> tuple[Files, Mapping[str, Mapping[str, Any]]]:
        """Tudo de novo, na hora do sim: quem está logado, o pacote congelado, o que roda agora e os logins."""
        plan = planned.plan
        if plan.account not in self._signed_in(plan.place):
            raise Problem(f"The account in {_title(plan.place)} is not the one of this plan any more. Look at it again.", 409, AGAIN)
        if plan.does == "remove":
            return {}, {}
        try:
            content = unzipped(shelf.pack("plans", planned.id).read_bytes())
        except (OSError, zipfile.BadZipFile):
            content = {}
        if package.digest(content) != plan.code:
            raise Problem("The code kept for this plan is damaged. Make the plan again.", 409, AGAIN)
        if planned.base:
            code = self._parts.watch.place(shelf.name).state.get("meta", "code")
            if code is None or code.data["sha256"] != planned.base:
                raise Problem("The code that runs changed after this plan was made, and the plan would undo that. Make it again.", 409, AGAIN)
        return content, self._parts.signin.secrets(shelf.name, plan.place)

    def _carry(self, shelf: Shelf, planned: Planned, approval: Approval, content: Files, secrets: Mapping[str, Mapping[str, Any]]) -> None:
        """Numa linha própria. Acabe como acabar, a tela diz o que ficou e a vez é devolvida."""
        name, plan = shelf.name, planned.plan
        progress, does = _Progress(self._parts, shelf, planned, secrets), "Deleting" if plan.does == "remove" else "Creating"
        try:
            with _listening(plan.place, progress.line):
                if plan.does == "remove":
                    told = self._remove(shelf, plan, approval, progress)
                else:
                    told = self._create(shelf, plan, approval, content, secrets, progress)
        except (Problem, PlaceError) as error:
            told = f"{does} {name} {_at(plan.place)} stopped. {progress.failed(str(error))}"
        except Exception:
            self._parts.log.error("%s %s stopped\n%s", does, name, progress.hidden(traceback.format_exc()))
            told = f"{does} {name} {_at(plan.place)} stopped. {progress.failed('Racky had a problem of its own. What was done until then is still there.')}"
        finally:
            shelf.going.release()
        self._parts.watch.changed(name, now=True)
        self._parts.agents.tell(name, told)

    def _create(self, shelf: Shelf, plan: Plan, approval: Approval, content: Files, secrets: Mapping[str, Mapping[str, Any]], progress: _Progress) -> str:
        before, deployer = shelf.deployment, self._deployer(plan.place)
        moving = before is not None and not _is_for(before, plan)
        still = False

        def keep(record: Deployment) -> None:
            nonlocal still
            if moving:
                shelf.others = [*(one for one in shelf.others if not same_place(one, record)), record]
                still = still or self._hold(deployer, record)
            else:
                shelf.deployment = record
            progress.made(record)
        with tempfile.TemporaryDirectory(prefix="racky-") as folder:
            try:
                made = deployer.create(_opened(content, Path(folder)), plan, approval, secrets, progress.say, keep)
            except Unfinished as error:
                keep(error.deployment)
                if not error.deployment.things and before is None:     # desfez tudo: nada ficou lá
                    shelf.deployment = None
                raise
        if moving:
            if not still:
                self._hold(deployer, made)
                raise PlaceError(f"The new one started before the data arrived, so {shelf.name} still runs {_at(before.place)}. "
                                 f"Remove it from {_title(plan.place)}, then try again.")
            self._move(shelf, before, made, progress)
        else:
            shelf.moved(made)
        why = f"Moved from {_title(before.place)} to {_title(plan.place)}" if moving else f"{'Updated' if before else 'Created'} {_at(plan.place)}"
        progress.over()
        self._write_down(shelf.name, content, made, approval.by, why)
        return f"The person approved the plan. {shelf.name} runs {_at(plan.place)} now."

    def _write_down(self, name: str, content: Files, made: Deployment, by: str, why: str) -> None:
        """No histórico. O que falhar aqui a vigia completa: já está no ar, e isso é o que a tela diz."""
        try:
            self._parts.watch.started(name)
            if package.digest(content) != made.code:                   # o lugar pôs os pacotes dele junto
                content = self._parts.changes.running(name)
            self._parts.changes.record(name, content, by=by, why=why, kind="plan")
        except (Problem, PlaceError, OSError) as error:
            self._parts.log.warning("The new version of %s is not in its history yet: %s", name, error)

    # Mudar de lugar ----------------------------------------------------------------------------------------------------------------------
    def _move(self, shelf: Shelf, old: Deployment, new: Deployment, progress: _Progress) -> None:
        there, here = self._deployer(old.place).connect(old), self._deployer(new.place).connect(new)
        with contextlib.closing(Kit(there, self._parts.now)) as kit:
            paused = kit.state.get("meta", "paused")
            stopped = paused is not None and not hold.over(paused.data, kit.now()) and paused.data["why"] != MOVING
            if not stopped or paused.data.get("until"):                # a do teto do dia acabaria sozinha à meia-noite, com o novo já ligado
                progress.say(f"Pausing it {_at(old.place)}. What arrives waits")
                with kit.telling():
                    kit.state.put("meta", "paused", {"why": MOVING, "at": kit.now(), "until": None, **({"before": paused.data} if stopped else {})})
        try:
            self._settled(there, old.place)
            self._copy(there, here, progress.say)
            if auto := there.state.get("meta", "auto_fix"):
                here.state.put("meta", "auto_fix", auto.data)
            if stopped:
                here.state.put("meta", "paused", paused.data)          # a pessoa, ou o teto do dia, o tinha parado, e parado ele continua
        except Exception:
            self._go_on(shelf.name, old)
            raise
        shelf.moved(new)
        if stopped:
            return
        progress.say(f"Turning it on {_at(new.place)}")
        try:
            with contextlib.closing(Kit(here, self._parts.now)) as kit:
                hold.unpause(kit)
        except PlaceError as error:
            raise PlaceError(f"Everything is {_at(new.place)} now, but it is still paused. Choose Resume. {error}") from error

    def _copy(self, there: Place, here: Place, say: Callable[[str], None]) -> None:
        """Repetir continua de onde parou, então uma rede que falhou ou um passo que ainda termina não desfazem a mudança."""
        until = self._parts.now() + PATIENCE
        while True:
            try:
                move.copy(there, here, say, now=self._parts.now)
                return
            except Unavailable:
                if self._parts.now() >= until:
                    raise
            self._sleep(5)

    def late(self, name: str) -> int:
        """Traz para onde ele roda os avisos que ainda chegaram ao endereço de antes de uma mudança: há app em que só a pessoa troca o endereço."""
        shelf = self._parts.store.of(name)
        now = shelf.deployment
        if now is None or now.state != "ready" or any(one.state == "creating" for one in shelf.plans[:1]):
            return 0
        return sum(self._bring(shelf, old, now) for old in shelf.others if old.state == "ready")

    def _bring(self, shelf: Shelf, old: Deployment, now: Deployment) -> int:
        there = self._deployer(old.place).connect(old)
        if there.state.get("meta", "paused") is None or there.state.get("meta", "moved"):   # uma cópia que não chegou a valer guarda o que é daqui
            return 0
        many = move.late(there, self._deployer(now.place).connect(now))
        if many and (shelf.name, old.place) not in self._told:
            self._told.add((shelf.name, old.place))
            shelf.log("fact", title=f"Events still arrive {_at(old.place)}", tone="warn",
                      text=f"Racky brings them to {_title(now.place)} while it is open. Change the address in the app that sends them.")
        return many

    def _hold(self, deployer: Deployer, record: Deployment) -> bool:
        """Para o novo assim que ele tem onde anotar isso, antes de existir quem trabalhe. Falso: ainda não tem."""
        if not any(thing["state"] == "made" for thing in record.things):
            return False
        try:
            with contextlib.closing(Kit(deployer.connect(record), self._parts.now)) as kit:
                hold.pause(kit, MOVING)
        except (PlaceError, KeyError):                                 # o registro ainda não tem o nome da tabela, ou ela ainda não responde
            return False
        return True

    def _settled(self, place: Place, where: str) -> None:
        """O que ele já tinha começado acaba, e o que estava na fila passa para o estado, antes da cópia: a fila não vai junto."""
        until = self._parts.now() + SETTLE
        while (depth := place.queue.depth()).working or depth.waiting:
            if self._parts.now() >= until:
                raise PlaceError(f"{words.many(depth.working + depth.waiting, 'event')} still in line {_at(where)}, so nothing moved. "
                                 "Try again in a few minutes.")
            self._sleep(2)

    def _go_on(self, name: str, old: Deployment) -> None:
        """A mudança parou: o que vale volta a trabalhar, se quem o parou fomos nós."""
        try:
            with contextlib.closing(Kit(self._deployer(old.place).connect(old), self._parts.now)) as kit:
                paused = kit.state.get("meta", "paused")
                if paused and paused.data["why"] == MOVING and (before := paused.data.get("before")):
                    with kit.telling():
                        kit.state.put("meta", "paused", before)        # se já passou da hora dela, o relógio de lá desfaz
                elif paused and paused.data["why"] == MOVING:
                    hold.unpause(kit)
        except (Problem, PlaceError) as error:
            self._parts.log.warning("%s stays paused: %s", name, error)
            self._parts.store.of(name).log("fact", title=f"{name} is still paused", tone="warn", text=f"Racky could not resume it {_at(old.place)}. Choose Resume.")
        self._parts.watch.changed(name, now=True)

    # Apagar ------------------------------------------------------------------------------------------------------------------------------
    def _remove(self, shelf: Shelf, plan: Plan, approval: Approval, progress: _Progress) -> str:
        there = next((one for one in _all(shelf) if _is_for(one, plan)), None)
        if there is None:
            raise Problem("It is not there any more.", 409)
        main, record = same_place(there, shelf.deployment), there
        if not main and there.state == "ready" and shelf.deployment and shelf.deployment.state == "ready":
            try:
                self._bring(shelf, there, shelf.deployment)
            except PlaceError as error:
                raise PlaceError(f"Events still wait {_at(there.place)}, and Racky could not bring them to {_title(shelf.deployment.place)}. {error}") from error

        def keep(new: Deployment) -> None:
            nonlocal record
            record = new
            if main:
                shelf.deployment = new
            else:
                shelf.others = [new if same_place(one, new) else one for one in shelf.others]
            progress.made(new)
        left = self._deployer(plan.place).remove(plan, replace(there, account=plan.account), approval, progress.say, keep)
        stuck = [item for item in left if item.change == "delete"]
        if not stuck or not record.things:                             # não roda mais: o que a pessoa guardou fica anotado ao lado
            others = [one for one in shelf.others if not same_place(one, record)]
            shelf.others = [*others, record] if record.things else others
            if main:
                (shelf.folder / "seen.json").unlink(missing_ok=True)   # tem linhas da pessoa, e não há mais o que mostrar com ela
                shelf.deployment = None
                self._parts.watch.stopped(shelf.name)
            if not _all(shelf):
                self._parts.signin.gone(shelf.name)
        progress.remains(left)
        if stuck:
            details = " ".join(dict.fromkeys(words.sentence(item.detail).rstrip(".") + "." for item in stuck))
            raise PlaceError(f"{words.listed([f'{item.service} {item.name}' for item in stuck])} {'is' if len(stuck) == 1 else 'are'} still there. {details}")
        progress.over()
        kept = f" What was kept: {words.listed([item.name for item in left])}." if left else " Nothing is left there."
        return f"The person deleted {shelf.name} {_at(plan.place)}.{kept}"

    # De outro Mac ------------------------------------------------------------------------------------------------------------------------
    def adoptable(self) -> list[Deployment]:
        """Os pipelines nossos que estão nas contas da pessoa e que esta casa não conhece."""
        here, found = set(), []
        for name in self._parts.store.names():
            with contextlib.suppress(Problem):                         # registro estragado: é por aqui que ele volta
                here |= {(one.place, one.account.id, one.region, name) for one in _all(self._parts.store.of(name))}
        for place, deployer in self._parts.watch.places.items():
            try:
                accounts = [] if place == "mac" else [one for one in self.accounts(place) if not one.problem]
                found += [one for account in accounts for one in deployer.running(account)]
            except PlaceError as error:
                self._parts.log.info("What runs in %s could not be listed: %s", place, error)
        return [one for one in found if (one.place, one.account.id, one.region, one.pipeline) not in here]

    def adopt(self, place: str, account: str, name: str) -> None:
        deployer = self._deployer(place)
        mine = _named(self._signed_in(place), account)
        found = next((one for one in deployer.running(mine) if one.pipeline == name), None) if mine else None
        if found is None:
            raise Problem(f"{name} is not in this account any more.", 404)
        known = name in self._parts.store.names()
        folder = Path(self._parts.store.of(name).link.folder) if known else self._parts.work / name
        if known:
            try:
                runs = self._parts.store.of(name).deployment
            except Problem:                                            # estragado é justamente o que se vem consertar
                runs = None
            if runs:
                raise Problem(f"There is already a pipeline called {name} running from this Mac.", 409)
        elif folder.exists() and any(folder.iterdir()):
            raise Problem(f"There is already a folder {folder}. Rename it, then bring this one here.", 409)
        code = deployer.connect(found).state.get("meta", "code") if found.state == "ready" else None
        if not known:
            self._parts.store.add(name, Link(str(folder)))
        shelf = self._parts.store.of(name)
        if code is None:                                               # parou no meio lá: daqui só dá para apagar
            shelf.others = [found]
            self._parts.watch.changed(name)
            return
        with shelf.going:                                              # senão a vigia toma este código por um conserto da nuvem
            shelf.deployment = found
            content = self._parts.changes.running(name)
            if not (folder / "pipeline.json").exists():
                for file, data in content.items():
                    if file.startswith(OURS) and theirs(file):
                        write(folder / file.removeprefix(OURS), data)
            self._parts.changes.record(name, content, by="app", why="Brought here from another Mac", kind="plan")
        self._parts.watch.started(name)


class _Progress:
    """O andamento de um plano: as linhas da aba Terminal e o estado de cada linha da tabela. Só a linha de trabalho dele escreve aqui."""

    def __init__(self, parts: Parts, shelf: Shelf, planned: Planned, secrets: Mapping[str, Mapping[str, Any]]):
        self._parts, self._shelf, self._planned, self._secret = parts, shelf, planned, sorted(set(_strings(secrets)), key=len, reverse=True)
        there = next((one for one in _all(shelf) if _is_for(one, planned.plan)), None)
        self._before = {(one["kind"], one["name"]) for one in there.things} if there else set()   # numa atualização, já estava pronto antes de começar
        self._touched: set[tuple[str, str]] = set()

    def line(self, line: Doc) -> None:
        text = self._clean(line["text"])
        _tell(self._shelf, self._planned.id, [{**line, "text": text}])
        self._parts.watch.changed(self._shelf.name)

    def say(self, text: str) -> None:
        self.line(_said(text))

    def made(self, record: Deployment) -> None:
        """O que o lugar anotou, nas linhas que a pessoa leu. Duas coisas com o mesmo nome (uma Lambda e o endereço dela): a linha acaba com a última."""
        now = {(one["kind"], one["name"].partition("@")[0]): one["state"] for one in record.things}
        self._touched |= {key for key, state in now.items() if state == "making"}
        before, rows = {(kind, name.partition("@")[0]) for kind, name in self._before}, dict(self._planned.rows)
        for name in _moving_rows(self._planned.plan):
            if self._planned.plan.does == "remove":
                mine = [key for key in before if key[1] == name]
                if mine and not any(key in now for key in mine):
                    rows[name] = "done"
                continue
            mine = [key for key in now if key[1] == name and (key in self._touched or key not in before)]
            if mine:
                rows[name] = "doing" if any(now[key] == "making" for key in mine) else "done"
        self._keep(rows=rows)

    def remains(self, left: Sequence[Item]) -> None:
        stuck = {item.name for item in left if item.change == "delete"}
        rows = {name: "failed" if name in stuck else "done" for name in _moving_rows(self._planned.plan)}
        self._keep(rows=rows, left=tuple(dict.fromkeys(item.name for item in left)))

    def failed(self, text: str) -> str:
        text, rows = self._clean(text), {name: "failed" if state == "doing" else state for name, state in self._planned.rows.items()}
        self._tell_last(text)
        self._keep(state="failed", error=text, rows=rows, failed=next((name for name, state in rows.items() if state == "failed"), ""))
        return text

    def over(self) -> None:
        self._keep(state="done", rows=dict.fromkeys(_moving_rows(self._planned.plan), "done"))

    def _tell_last(self, text: str) -> None:
        _tell(self._shelf, self._planned.id, [{**_said(text), "tone": "bad"}])

    def hidden(self, text: str) -> str:
        for secret in self._secret:
            text = text.replace(secret, "•••")
        return text

    def _clean(self, text: str) -> str:
        return words.short(self.hidden(text), 1000)

    def _keep(self, **changes: Any) -> None:
        new = replace(self._planned, **changes)
        if new != self._planned:
            self._planned = new
            self._shelf.keep(new)
            self._parts.watch.changed(self._shelf.name)


# A aba Terminal --------------------------------------------------------------------------------------------------------------------------
@contextlib.contextmanager
def _listening(place: str, line: Callable[[Doc], None]) -> Iterator[None]:
    """Cada comando de verdade que rodar aqui dentro vira uma linha."""
    token = heard.set(lambda ran: line({"who": "Racky", "logo": place, "text": _command(ran["command"]), "tone": "bad" if ran["code"] else "neutral"}))
    try:
        yield
    finally:
        heard.reset(token)


def _command(command: Sequence[str]) -> str:
    """O comando como a pessoa o digitaria. Nenhum segredo deveria estar num argumento; se algum estiver, não é aqui que ele aparece."""
    said, hide = [Path(command[0]).name], False
    for one in command[1:]:
        name, equals, _ = one.partition("=")
        secret = _SECRET.fullmatch(name) is not None
        said.append("•••" if hide else f"{name}=•••" if secret and equals else shlex.quote(words.middle(one, 160)))
        hide = secret and not equals
    return " ".join(said)


def _said(text: str) -> Doc:
    return {"who": "", "logo": "", "text": text, "tone": "neutral"}


def _tell(shelf: Shelf, id: str, lines: Sequence[Doc]) -> None:
    (shelf.folder / "plans").mkdir(mode=0o700, parents=True, exist_ok=True)
    for line in lines:
        shelf.append(f"plans/{id}.jsonl", {"at": shelf.now(), **line})


def _strings(data: Any) -> Iterator[str]:
    """Os textos de um documento secreto. Um curto ("BR", "443") apagaria palavras que não são segredo."""
    if isinstance(data, Mapping):
        data = list(data.values())
    if isinstance(data, (list, tuple)):
        for one in data:
            yield from _strings(one)
    elif isinstance(data, str) and len(data) >= 8:
        yield data


# Miúdos ----------------------------------------------------------------------------------------------------------------------------------
def _all(shelf: Shelf) -> list[Deployment]:
    """O que existe dele, o que vale primeiro."""
    return [*([shelf.deployment] if shelf.deployment else ()), *shelf.others]


def _is_for(one: Deployment, plan: Plan) -> bool:
    return (one.place, one.account.id, one.region) == (plan.place, plan.account.id, plan.region)


def _changed(running: Files, content: Files) -> list[str]:
    return [shown(file) for file in sorted({*running, *content}) if theirs(file) and running.get(file) != content.get(file)]


def _moving_rows(plan: Plan) -> list[str]:
    return list(dict.fromkeys(item.name for item in plan.items if item.change != "keep"))


def _opened(content: Files, folder: Path) -> Pipeline:
    """O pipeline congelado. Só a parte dele: os conectores do Racky vêm da biblioteca instalada, como quando ele foi empacotado."""
    spread({file: data for file, data in content.items() if file.startswith(OURS)}, folder)
    return model.load(folder)


def _match(known: Sequence[Account], id: str, choice: str) -> Account | None:
    """A mesma conta. O perfil só desempata: um perfil que passou a apontar para outra conta não é ela."""
    same = [one for one in known if (one.id == id if id else one.choice == choice)]
    return next((one for one in same if one.choice == choice), same[0] if same else None)


def _named(known: Sequence[Account], one: str) -> Account | None:
    """O que a tela manda de volta: o perfil, ou o número da conta."""
    return _match(known, "", one) or _match(known, one, one)


def _region(place: str, account: Account | None) -> str:
    return "" if place == "mac" else account.region if account and account.region else REGIONS[place]


def _waiting(shelf: Shelf, id: str) -> Planned:
    planned = shelf.plan(id)
    if planned.state != "open":
        raise Problem("This plan is not waiting for you any more. Look at the newest one.", 409)
    return planned


def _still(shelf: Shelf) -> None:
    if any(planned.state == "creating" for planned in shelf.plans):
        raise Problem("A plan of this pipeline is being carried out. Wait for it to finish.", 409)


def _title(place: str) -> str:
    return words.PLACES.get(place, place)


def _at(place: str) -> str:
    return "on this Mac" if place == "mac" else f"in {_title(place)}"


def _sign_in(place: str) -> Doc:
    return {"id": "sign_in", "label": f"Sign in to {_title(place)}", "style": "primary", "args": {"provider": place}}


__all__ = ["Plans"]
