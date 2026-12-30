"""O código no ar e as trocas dele: conserto, conversa, ajuste e volta a uma versão antiga.

Quem diz o que roda é `meta/code` do lugar, e quem grava ali é só `swap.publish`. A pasta do pipeline é o rascunho: ela recebe o que passou a valer, e
nunca é relida para decidir o que vai ao ar. Tudo que espera um sim está congelado em `changes/<id>.zip`.

Em `<nome>/live/` ficam as cópias daqui do que roda, a de agora e a anterior: é delas que saem as telas e a base de cada junção.
"""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from racky import http, model
from racky.control import away, words
from racky.control.folder import ASKED, DESIGN, LIBRARY, OURS, READY, inside, node_at, put, rewritten, shown, spread, theirs, unzipped, wanted, write
from racky.control.gate import Who
from racky.control.jobs import PATIENCE, Job
from racky.control.parts import Doc, Files, Parts
from racky.control.server import Problem
from racky.control.store import Change, Shelf, Version, save
from racky.engine import asks, swap
from racky.model import Node, Pipeline
from racky.places import package
from racky.places.base import Approval
from racky.ports import Conflict, Place, PlaceError

VALID = 1800      # segundos que um sim vale, como em `Approval.check`
ALONE = 3         # consertos sem pergunta por dia
AGAIN = 30        # segundos até buscar de novo uma cópia que falta
SHOWN = 400       # linhas de um arquivo de dados na tela; de código e de desenho vão todas
AROUND = 3        # linhas iguais em volta de cada diferença
WIDE = 160        # letras que cabem numa linha da tela: o que passa disto vai para a linha de baixo, e não para fora dela
ANSWERED = "This is not waiting for an answer any more. Look at it again."
CHANGED = "The code that runs changed after this was made, so it was not used. Ask for it again."
_PEOPLE = ("app", "web")
# O que `settings` pode mudar num nó. O resto (código, ligações, conta) muda por outra porta
_FIELDS = ("title", "text", "start", "config", "tables", "rules", "when", "key", "how", "tries", "timeout")
_WHOLE = ("zone", "client", "about", "limits.events_per_day", "limits.repair_usd_per_day")
_CALLED = {"repair_usd_per_day": "Fix with this Mac closed", "events_per_day": "Events a day"}     # como a tela chama o campo
_NUMBERS = ("limits.events_per_day", "limits.repair_usd_per_day", "tries", "timeout")


class Changes:
    def __init__(self, parts: Parts):
        self._parts = parts
        self._live: dict[str, tuple[str, Pipeline]] = {}  # nome → (sha256, o pipeline aberto)
        self._asked: dict[str, float] = {}                # nome → quando fomos buscar a cópia que falta
        self._lock = threading.RLock()

    # O que roda --------------------------------------------------------------------------------------------------------------------------
    def live(self, name: str) -> Pipeline | None:
        """Nunca espera a rede: sem a cópia do que o lugar diz que vale, devolve a de antes e vai buscar por fora."""
        shelf, seen = self._parts.store.of(name), self._parts.watch.seen(name)
        if shelf.deployment is None:
            self._live.pop(name, None)
            return None
        sha256 = (seen.code.get("sha256") if seen else "") or _last(shelf)
        known = self._live.get(name)
        if not sha256 or known and known[0] == sha256:
            return known[1] if known else None
        folder = self._opened(shelf, sha256)
        if folder is None:
            self._fetch(name)
            return known[1] if known else None
        found = model.draft(folder)[0]
        self._live[name] = sha256, found
        return found

    def running(self, name: str) -> Files:
        return self._now(name)[1]

    def _now(self, name: str) -> tuple[Mapping[str, Any], Files]:
        """A ficha que vale e o pacote dela, perguntados ao lugar agora. O que foi consertado na nuvem entra no histórico e na pasta antes de qualquer
        outra coisa: um plano feito sem isso jogaria o conserto fora."""
        place, shelf = self._parts.watch.place(name), self._parts.store.of(name)
        doc = place.state.get("meta", "code")
        if doc is None:
            raise Problem(f"{name} is not running yet. Make a plan first.", 409)
        self.absorb(name, doc.data)
        return doc.data, self._content(shelf, doc.data, place)

    def _content(self, shelf: Shelf, code: Mapping[str, Any], place: Place | None = None) -> Files:
        pack = shelf.folder / "live" / f"{code['version']}.zip"
        if pack.is_file():
            with contextlib.suppress(zipfile.BadZipFile):
                content = unzipped(pack.read_bytes())
                if package.digest(content) == code["sha256"]:
                    return content
        content = _published(place or self._parts.watch.place(shelf.name), code)
        self._hold(shelf, content)
        return content

    def _hold(self, shelf: Shelf, content: Files) -> None:
        """Guarda a cópia daqui e larga as velhas. A anterior fica: uma tela pode estar lendo dela, e é a base de uma junção."""
        with self._lock:
            pack = shelf.folder / "live" / f"{package.version(content)}.zip"
            save(pack, package.pack(content))
            for old in sorted(pack.parent.glob("*.zip"), key=lambda file: file.stat().st_mtime_ns, reverse=True)[2:]:
                old.unlink()
                shutil.rmtree(old.with_suffix(""), ignore_errors=True)

    def _opened(self, shelf: Shelf, sha256: str) -> Path | None:
        """A pasta em que o pacote está aberto, ou None quando ele não está aqui."""
        folder = shelf.folder / "live" / sha256[:12]
        with self._lock:
            if not folder.is_dir():
                pack = folder.with_name(f"{folder.name}.zip")
                if not pack.is_file():
                    return None
                part = Path(tempfile.mkdtemp(prefix="new-", dir=folder.parent))
                spread(unzipped(pack.read_bytes()), part)
                os.replace(part, folder)
        return folder

    def _fetch(self, name: str) -> None:
        now = time.monotonic()
        if now - self._asked.get(name, float("-inf")) < AGAIN:
            return
        self._asked[name] = now

        def get() -> None:
            try:
                self._now(name)
                self._parts.watch.changed(name)
            except (Problem, PlaceError) as error:
                self._parts.log.info("The code of %s could not be read: %s", name, error)
        threading.Thread(target=get, name=f"racky-code-{name}", daemon=True).start()

    # Propor ------------------------------------------------------------------------------------------------------------------------------
    def propose(self, name: str, content: Files, *, kind: str, title: str, why: str, by: str, node: str = "", incident: str = "",
                tested: Sequence[Mapping[str, str]] = (), auto: str = "") -> Change:
        shelf = self._parts.store.of(name)
        code, base = self._now(name)
        content = _whole(content, base)
        sha256 = package.digest(content)
        if sha256 == code["sha256"]:
            raise Problem("This is the code that already runs, so there is nothing to approve.", 409)
        old, new = self._checked(base), self._checked(content)
        node = node or _only_node(base, content, new)
        change = Change(shelf.new_id("c"), kind, words.short(title, 120), words.short(why, 300), by, self._parts.now(), code["sha256"], sha256, node, "ready", tuple(tested),
                        _differences(base, content, new, node), _new_hosts(old, new), incident, auto, ". ".join(self.undoes(name, content)))
        save(shelf.pack("changes", change.id), package.pack(content))
        with shelf.turn:
            _still(shelf)
            for other in shelf.changes:
                if other.state == "ready" and (other.node, other.kind) == (node, kind):
                    shelf.keep(replace(other, state="discarded"))
            shelf.keep(change)
        self._parts.watch.changed(name)
        return change

    def _checked(self, content: Files, refused: Callable[[model.Problem], str] | None = None) -> Pipeline:
        """O pipeline deste pacote, ou o primeiro problema dele, dito por `refused`. Lido de uma pasta que já não existe quando isto volta."""
        with tempfile.TemporaryDirectory(prefix="racky-") as folder:
            spread(content, Path(folder))
            try:
                return model.load(folder)
            except model.Invalid as error:
                raise Problem(refused(error.problems[0]) if refused else f"This code would not run. {error.problems[0]}", 409) from None

    def told(self, base: Files, content: Files, agent: str) -> tuple[tuple[Doc, ...], tuple[Doc, ...]]:
        new = self._checked(content)
        if base:
            return _differences(base, content, new, ""), _new_hosts(self._checked(base), new)
        alone = replace(new, nodes=tuple(node for node in new.of("destination") if not node.connection and not new.connectors[node.connector].ours))
        hosts = dict.fromkeys(host for _, _, host, _ in _goes(alone))      # com login, a pessoa leu para onde vai quando entrou
        return (), tuple({"host": words.visible(host), "text": f"The rows go there. {words.AGENTS[agent]} wrote this connector."} for host in hosts)

    def undoes(self, name: str, content: Files) -> tuple[str, ...]:
        shelf = self._parts.store.of(name)
        versions = shelf.versions
        found = undone(versions, _sums(content))
        if not found:
            return ()
        look = self.live(name) or model.draft(shelf.link.folder)[0]
        return tuple(undoing(version, versions, look, self._parts.now()) for version in found)

    def keep(self, name: str) -> None:
        shelf, running = self._parts.store.of(name), self.running(name)
        mine = package.files(model.draft(shelf.link.folder)[0], shelf.deployment.place)
        with shelf.turn:
            for file in returning(shelf.versions, _sums(mine)):
                if file.startswith(OURS):
                    self._join(shelf, {file: mine[file]} if file in mine else {}, {file: running[file]} if file in running else {})
        self._parts.watch.changed(name)

    # Decidir -----------------------------------------------------------------------------------------------------------------------------
    def approve(self, name: str, id: str, approval: Approval | None) -> None:
        shelf = self._parts.store.of(name)
        code, base = self._now(name)
        with self._alone(name):
            change = shelf.change(id)
            if change.state != "ready":
                raise Problem(CHANGED if change.state == "stale" else ANSWERED, 409)
            self._allowed(name, change, approval)
            content = unzipped(shelf.pack("changes", id).read_bytes())
            if package.digest(content) != change.sha256:
                raise Problem("The code kept for this change is damaged. Discard it and ask for it again.", 409)
            if code["sha256"] != change.base:
                shelf.keep(replace(change, state="stale"))
                raise Problem(CHANGED, 409)
            by = approval.by if approval else "auto"
            self._publish(name, shelf, base, content, by=by, kind=change.kind, why=_line(change.title, change.why), node=change.node, change=change)
        if approval is None:
            shelf.who("auto", "fix.approve", fix=id, hash=change.sha256)
        elif change.kind == "fix":
            try:
                self._ask(name, lambda auto: asks.drop(auto, change.node))
            except PlaceError as error:          # o código já vale: o próximo só espera a pessoa mais uma vez
                self._parts.log.info("The next fix of %s still waits for the person: %s", change.node, error)
        waited = ""
        try:
            self._use(name, change)
            waited = " What was waiting for it goes through by itself: there is nothing to send again, and it can take a few minutes." if change.incident else ""
        finally:
            if approval:
                self._parts.agents.tell(name, f'The person approved "{change.title}". It is live now, and the folder has it.{waited}')

    def discard(self, name: str, id: str) -> None:
        shelf = self._parts.store.of(name)
        with shelf.turn:
            change = shelf.change(id)
            if change.state != "ready":
                raise Problem(ANSWERED, 409)
            shelf.keep(replace(change, state="discarded"))
        self._parts.agents.tell(name, f'The person discarded "{change.title}". What runs did not change.')
        self._parts.watch.changed(name)

    def _allowed(self, name: str, change: Change, approval: Approval | None) -> None:
        if approval is not None:
            if approval.hash != change.sha256:
                raise Problem("This changed after it was approved. Look at it again.", 409)
            if self._parts.now() - approval.at > VALID:
                raise Problem("This approval is older than 30 minutes. Look at the change and approve it again.", 409)
            return
        on = self._parts.watch.place(name).state.get("meta", "auto_fix")
        live = self.live(name)
        today = [version for version in self._parts.store.of(name).versions if version.by in ("auto", "cloud")
                 and words.day(version.at, self._parts.now(), live.zone if live else "UTC") == "today"]
        waits = (change.auto or asks.went_back(self._parts.watch.place(name).state, change.node, change.incident) and asks.WENT_BACK or change.kind != "fix" and "it is not a fix" or not (on and on.data.get("on")) and "fixing without asking is off"
                 or change.hosts and "it sends data to a new address" or len(change.files) != 1 and "it changes more than one file"
                 or not (change.tested and all(one["state"] == "ok" for one in change.tested)) and "not every check passed"
                 or len(today) >= ALONE and f"{ALONE} fixes already went live today")
        if waits:
            raise Problem(f"This fix waits for the person: {waits}.", 409)

    def _publish(self, name: str, shelf: Shelf, base: Files, content: Files, *, by: str, kind: str, why: str, node: str = "", change: Change | None = None,
                 draft: Callable[[], list[str]] | None = None) -> None:
        """Põe no ar no lugar de `base` e conta aqui, dentro de `_alone`. `draft` escreve na pasta; sem ele, `_join`. Quem morre depois de publicar e antes
        de anotar é completado por `absorb`."""
        place = self._parts.watch.place(name)
        try:
            code = swap.publish(place, content, by=by, why=why, now=self._parts.now(), instead_of=package.digest(base))
        except Conflict:
            if change:
                shelf.keep(replace(change, state="stale"))
            raise Problem(CHANGED, 409) from None
        self._landed(name, shelf, content, code, kind=kind, node=node, change=change, draft=draft or (lambda: self._join(shelf, base, content)))

    def _landed(self, name: str, shelf: Shelf, content: Files, code: Mapping[str, Any], *, kind: str, node: str, change: Change | None, draft: Callable[[], list[str]]) -> None:
        with shelf.turn:
            kept = draft()
            if change:
                state = "applied" if _who(code) in ("auto", "cloud") else "approved"
                shelf.keep(replace(change, state=state))
                shelf.log("fact", title=f"{'Fix' if change.kind == 'fix' else 'Change'} {state} and live", text=words.short(change.why, 200), tone="ai", node=node)
            if kept:
                several = len(kept) > 1
                text = f"The new code is live. {words.listed(kept)} {'have' if several else 'has'} your own changes in the same lines, so your {'files' if several else 'file'} stayed as {'they were' if several else 'it was'}."
                shelf.log("fact", title="Your edits stayed", text=f"{text} The next plan would undo what is live there: ask Claude to join the two.", tone="warn", node=node)
            # Por último: é a versão no histórico que diz a `absorb` que nada ficou pela metade
            self.record(name, content, by=_who(code), why=code["why"], kind=kind, change=change.id if change else "", node=node)
        if change and change.kind == "fix" and node and not kept and change.tested and all(one["state"] == "ok" for one in change.tested):
            # sem isto, o código consertado voltaria a "sendo escrito" no dia em que o pipeline saísse do ar
            self._parts.agents.proved(name, node, "real test" if self._checked(content).node(node).kind == "source" else "sample test")
        self._parts.watch.changed(name, now=True)

    def _use(self, name: str, change: Change | None = None) -> None:
        """O motor abre o código novo já, e o que este erro segurou anda de novo: os segurados voltam à fila, a corrida parada continua de onde parou, e o app
        que o código velho lia errado é lido de novo."""
        incident = change.incident if change else ""
        try:
            engine = self._parts.watch.engine(name)
            engine.swap.look(now=True)
            if incident:
                engine.release(incident)
            if change:
                engine.again(incident, {one["file"].split("/")[1] for one in change.files if one["file"].startswith("connectors/")})
            if incident:
                doc = self._parts.watch.place(name).state.get("incident", incident)
                run = doc.data.get("run") if doc else None
                if run and (engine.runs.going(run) or engine.runs.read(run)["state"] == "failed"):  # pode ter parado só num galho
                    engine.resume(run)
        except (PlaceError, ValueError) as error:
            self._parts.log.warning("What waited in %s stays there: %s", name, error)
            again = {"id": "release", "label": "Send them again", "style": "primary", "args": {"incident": incident}} if incident else None
            raise Problem(f"The new code is live, but what was waiting is still there. {error}", 502, again) from None
        self._parts.watch.changed(name, now=True)

    # Voltar ------------------------------------------------------------------------------------------------------------------------------
    def rollback(self, name: str, version: int, who: Who) -> None:
        """Testar pede a rede, e pode passar do tempo de um pedido: aí segue sozinho, e a tela mostra quando valer."""
        who.must_be_person()
        shelf = self._parts.store.of(name)
        found = next((one for one in shelf.versions if one.number == version), None)
        if found is None:
            raise Problem(f"There is no version {version}.", 404)
        begun = time.monotonic()

        def work(job: Job) -> None:
            try:
                self._back(job, name, shelf, found, who)
            except (Problem, PlaceError) as error:
                if time.monotonic() > begun + PATIENCE:  # quem clicou já não espera a resposta
                    shelf.log("fact", title=f"Version {version} did not come back", text=str(error), tone="warn")
                    self._parts.watch.changed(name)
                raise
        job = self._parts.jobs.do(f"rollback:{name}", work)
        if job.wait():
            self._parts.jobs.take(job)

    def _back(self, job: Job, name: str, shelf: Shelf, found: Version, who: Who) -> None:
        code, base = self._now(name)
        if found.sha256 == code["sha256"]:
            raise Problem(f"Version {found.number} is the one that runs.", 409)
        try:
            old = self._content(shelf, {"version": found.version, "sha256": found.sha256})
        except Problem:
            raise Problem(f"Version {found.number} is not kept any more, so Racky cannot go back to it.", 404) from None
        content = _whole(old, base, ready={file: data for file, data in old.items() if file.startswith(READY)})
        content[DESIGN] = _staying(content[DESIGN], base[DESIGN])
        job.say(f"Testing version {found.number}")
        why = f"Back to version {found.number}: {found.why}"
        self._tested(name, found.number, base, content)
        lost = undone(shelf.versions, _sums(content))
        self._said_no(name, shelf, lost)
        if not self._fits(shelf, base, content):
            with shelf.turn:
                self._join(shelf, base, content)
            self._parts.plans.make(name, "person")
            return
        nodes = {one.node for one in lost}         # voltar mexe no que foi desfeito, não no que a versão antiga mexeu
        with self._alone(name):
            self._publish(name, shelf, base, content, by=who.level, kind="rollback", why=why, node=nodes.pop() if len(nodes) == 1 else "")
        self._parts.agents.tell(name, f"The person went back to version {found.number}. It is live now, and the folder has it.")
        self._use(name)

    # O que a pessoa desfez não entra de novo sozinho (`engine/asks.py`)
    def _said_no(self, name: str, shelf: Shelf, lost: Sequence[Version]) -> None:
        """Antes de voltar: se parar no meio, fica um "não" a mais, e nunca um conserto que entra de novo sem ninguém ver."""
        state, incidents = self._parts.watch.place(name).state, {change.id: change.incident for change in shelf.changes}
        found = {(one.node, asks.kind(state, incidents.get(one.change, ""))) for one in lost if one.kind == "fix" and one.by in ("auto", "cloud") and one.node}

        def note(auto: Mapping[str, Any]) -> Mapping[str, Any]:
            for node, kind in sorted(found):
                auto = asks.add(auto, node, kind)
            return auto
        self._ask(name, note)

    def _ask(self, name: str, change: Callable[[Mapping[str, Any]], Mapping[str, Any]]) -> None:
        """Desligado não há o que guardar: ligar já é um sim novo."""
        state = self._parts.watch.place(name).state
        doc = state.get("meta", "auto_fix")
        if doc and doc.data.get("on") and (new := change(doc.data)) != doc.data:
            state.put("meta", "auto_fix", dict(new), expect=doc.version)

    def _tested(self, name: str, number: int, base: Files, content: Files) -> None:
        """Só o que depende de fora: passo e conferência dão hoje o mesmo que davam quando a versão era nova; um app pode ter mudado."""
        now, then = self._checked(base), self._checked(content)
        apps = {node.connector: node for node in then.of("source") if node.connector and _reads(content, then, node) != _reads(base, now, node)}
        if not apps:
            return
        with tempfile.TemporaryDirectory(prefix="racky-") as folder:
            spread(content, Path(folder))
            for app, node in apps.items():
                held = next((one for one in self._parts.connections.saved() if one["id"] == node.connection and not one.get("left")), None) if node.connection else {}
                if held is None:
                    raise Problem(f"Version {number} could not be tested, because {node.title} is not signed in on this Mac. Sign in, then go back again.", 409,
                                  {"id": "sign_in", "label": f"Sign in to {node.title}", "style": "primary", "args": {"node": node.id}})
                report = self._parts.harness.connector(Path(folder), app, live=held)
                if not report.ok:
                    wrong = next((check["text"] for check in report.checks if check["state"] == "bad"), report.text)
                    raise Problem(f"Version {number} cannot read {node.title} any more: {words.short(wrong, 200)} The code that runs stays.", 409)

    # Ajustes -----------------------------------------------------------------------------------------------------------------------------
    def settings(self, name: str, node: str, values: Mapping[str, Any], who: Who, sure: Callable[[], None] = lambda: None) -> Doc:
        shelf, values = self._parts.store.of(name), dict(values)
        agent = values.pop("repair.agent", None) if node == "pipeline" else None
        if agent is not None and agent != shelf.link.agent:
            who.must_be_person()
            if agent not in ("claude", "codex"):
                raise Problem("Choose Claude or Codex.")
            shelf.link = replace(shelf.link, agent=agent)
        deployment = shelf.deployment
        if deployment is None:
            self._write_draft(shelf, self._edit_draft(shelf, node, values))
            self._parts.watch.changed(name)
            return {"say": "Saved."}
        code, base = self._now(name)
        waiting = next((one for one in shelf.changes if (one.state, one.kind, one.node, one.base) == ("ready", "settings", node, code["sha256"])), None)
        start = base if who.person or waiting is None else unzipped(shelf.pack("changes", waiting.id).read_bytes())  # o ajuste de antes ainda espera: vão os dois
        text = start[DESIGN].decode()
        if node not in ("start", "pipeline") and all(one.get("id") != node for one in json.loads(text)["nodes"]):  # só existe no rascunho
            self._write_draft(shelf, self._edit_draft(shelf, node, values))
            self._parts.watch.changed(name)
            return {"say": "Saved. It goes live with the next plan."}
        content = start | {DESIGN: edited(text, node, values).encode()}
        self._checked(content, lambda problem: self._not_saved(name, node, problem))
        draft = self._edit_draft(shelf, node, values)
        if content == base:
            return {"say": "Saved."}
        if not who.person:
            self._write_draft(shelf, draft)
            if not self._fits(shelf, base, content):
                return self._plan(name, "agent")
            title = "when it runs" if node == "start" else name if node == "pipeline" else self._checked(content).node(node).title
            made = self.propose(name, content, kind="settings", title=f"New settings for {title}", why=_told(values), by=shelf.link.agent, node="" if node in ("start", "pipeline") else node)
            return {"say": "The person approves it before it is used.", "open": f"panel/{name}/steps/{made.node or node}/fix"}
        if not self._fits(shelf, base, content):
            self._write_draft(shelf, draft)
            return self._plan(name, "person")
        sure()
        with self._alone(name):
            self._publish(name, shelf, base, content, by=who.level, kind="settings", why=f"Settings: {_told(values)}", node="" if node in ("start", "pipeline") else node,
                          draft=lambda: self._write_draft(shelf, draft))
        self._use(name)
        return {"say": "Saved. It is live now."}

    def _not_saved(self, name: str, node: str, problem: model.Problem) -> str:
        """Quem preencheu um campo o conhece pelo nome que leu na tela, não pelo lugar dele no arquivo."""
        look, field = self.live(name), problem.path.rpartition(".")[2]
        app = look.connectors.get(look.node(node).connector) if look and problem.node == node else None
        title = next((one["title"] for one in app.settings if one["name"] == field and one.get("title")), "") if app else ""
        title = words.short(title or _CALLED.get(field) or field.replace("_", " ").capitalize(), 60)
        return f"Not saved. {title}{' ' if problem.message[:1].islower() else ': '}{problem.message} {problem.hint}".rstrip()

    def _edit_draft(self, shelf: Shelf, node: str, values: Mapping[str, Any]) -> str | None:
        """O pipeline.json da pasta com estes valores, ou None quando a pasta não tem este nó."""
        def edit(text: str, data: dict[str, Any]) -> str:
            if node not in ("start", "pipeline"):
                node_at(data, node)
            return edited(text, node, values)
        try:
            return rewritten(Path(shelf.link.folder), edit)
        except Problem as error:
            if shelf.deployment and error.status in (404, 409):  # vale no que roda, mesmo sem dar para escrever na pasta
                return None
            raise

    def _write_draft(self, shelf: Shelf, text: str | None) -> list[str]:
        """Devolve o que ficou da pessoa, como `_join`: aqui, nunca nada."""
        if text is not None:
            with shelf.turn:
                write(Path(shelf.link.folder) / "pipeline.json", text.encode())
        return []

    def _fits(self, shelf: Shelf, base: Files, content: Files) -> bool:
        """Dá para trocar só o código? Horário, login, tamanho e fonte que recebe avisos são recursos numa nuvem: aí quem sabe é o plano dela."""
        deployment = shelf.deployment
        if deployment is None or deployment.place == "mac" or _shape(self._checked(base)) == _shape(self._checked(content)):
            return True
        with tempfile.TemporaryDirectory(prefix="racky-") as folder:
            spread(content, Path(folder))
            return self._parts.watch.places[deployment.place].plan(model.load(folder), deployment.account, deployment).does == "code"

    def _plan(self, name: str, by: str) -> Doc:
        job = self._parts.jobs.do(f"plan:{name}:{self._parts.agents.digest(name)}", lambda job: self._parts.plans.make(name, by))
        if not job.wait():
            return {"say": "Saved. The plan opens here when it is ready."}
        made = self._parts.jobs.take(job)
        view, tab = ("steps", "fix") if isinstance(made, Change) else ("where", "plan")
        first = model.draft(self._parts.store.of(name).link.folder)[0].nodes[0].id
        return {"say": "Saved. It needs your approval before it is used.", "open": f"panel/{name}/{view}/{first}/{tab}"}

    # O que valeu sem a gente, e o registro ------------------------------------------------------------------------------------------------
    def absorb(self, name: str, code: Mapping[str, Any]) -> None:
        """Também completa o que o serviço publicou e não chegou a anotar, porque morreu bem ali."""
        shelf = self._parts.store.of(name)
        if not code.get("sha256") or code["sha256"] == _last(shelf) or shelf.going.locked() or shelf.deployment is None or _creating(shelf):
            return
        with self._alone(name):
            content = self._content(shelf, code)
            written = {version.change for version in shelf.versions}
            change = next((one for one in shelf.changes if one.state in ("ready", "approved", "applied") and one.sha256 == code["sha256"] and one.id not in written), None)
            ours = change is not None
            kind = change.kind if change else "change" if _who(code) in _PEOPLE else "fix"
            before = shelf.versions[-1] if shelf.versions else None
            base: Files = {}
            if before:
                try:
                    base = self._content(shelf, {"version": before.version, "sha256": before.sha256})
                except (Problem, PlaceError) as error:  # sem a base, o que está na pasta fica como está
                    self._parts.log.info("The version before of %s is gone: %s", name, error)
            if change is None and base and _who(code) == "cloud":
                change = self._healed(name, shelf, code, base, content)
            self._landed(name, shelf, content, code, kind=kind, node=change.node if change else _only_node(base, content, self._checked(content)), change=change,
                         draft=lambda: self._join(shelf, base, content))
            if not ours and _who(code) not in _PEOPLE:
                shelf.who(_who(code), "fix.approve", version=code["version"])
        if ours:
            self._use(name, change)

    def _healed(self, name: str, shelf: Shelf, code: Mapping[str, Any], base: Files, content: Files) -> Change:
        """O conserto que a nuvem pôs no ar sozinha, com a diferença: é o que a pessoa lê quando abre o Racky, e o que ela pode desfazer."""
        place, old, new = self._parts.watch.place(name), self._checked(base), self._checked(content)
        fix = away.fixed(place.state, code["sha256"])
        node = str(fix.get("node") or "") or _only_node(base, content, new)
        title = next((one.title for one in new.nodes if one.id == node), name)
        return Change(shelf.new_id("c"), "fix", f"Fix for {words.short(title, 100)}", words.short(str(code.get("why") or ""), 300), "cloud", float(code.get("at") or self._parts.now()),
                      package.digest(base), code["sha256"], node, "applied", away.tested(place.files, fix) if fix else (),
                      _differences(base, content, new, node), _new_hosts(old, new), str(fix.get("incident") or ""))

    def record(self, name: str, content: Files, *, by: str, why: str, kind: str, change: str = "", node: str = "") -> None:
        shelf, sha256 = self._parts.store.of(name), package.digest(content)
        with shelf.turn:
            self._hold(shelf, content)
            deployment = shelf.deployment
            if deployment and deployment.state == "ready" and deployment.code != sha256:
                shelf.deployment = replace(deployment, version=sha256[:12], code=sha256)
            for other in shelf.changes:
                if other.state == "ready" and other.base != sha256 and other.id != change:
                    shelf.keep(replace(other, state="stale"))
            if _last(shelf) != sha256:
                shelf.add_version(Version(0, sha256[:12], sha256, self._parts.now(), by, words.short(why, 300), change, kind, node, _sums(content)))
            self._parts.agents.commit(name, why)

    # A pasta -----------------------------------------------------------------------------------------------------------------------------
    def _join(self, shelf: Shelf, base: Files, content: Files) -> list[str]:
        """Leva para a pasta o que mudou de `base` para `content`. Devolve os arquivos em que a mudança da pessoa ficou."""
        folder, kept = Path(shelf.link.folder), []
        for file in sorted({*base, *content}):
            was, new = base.get(file), content.get(file)
            if was == new or not file.startswith(OURS) or file.startswith(READY):
                continue
            path = folder / inside(file.removeprefix(OURS))
            mine = _mine(folder, path)
            if mine == new:
                continue
            if mine is False or mine != was and (joined := self._merged(mine, was, new)) is None:
                kept.append(file.removeprefix(OURS))
            elif new is None:
                path.unlink()
            else:
                write(path, new if mine == was else joined)
        return kept

    def _merged(self, mine: bytes | None, was: bytes | None, new: bytes | None) -> bytes | None:
        """As duas mudanças juntas, ou None quando mexeram no mesmo lugar, ou quando não há git neste Mac."""
        if mine is None or was is None or new is None or not os.environ.get("RACKY_GIT") or b"\0" in mine + was + new:
            return None
        with tempfile.TemporaryDirectory(prefix="racky-") as folder:
            files = [Path(folder, name) for name in ("mine", "was", "new")]
            for file, data in zip(files, (mine, was, new), strict=True):
                file.write_bytes(data)
            done = self._git("merge-file", "-p", *map(str, files))
            return done.stdout if done.returncode == 0 else None

    def _git(self, *arguments: str) -> subprocess.CompletedProcess[bytes]:
        """Sem nada da pessoa: nem os ganchos, nem a assinatura, nem os filtros da configuração dela rodam aqui."""
        quiet = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "commit.gpgsign=false", "-c", "user.name=Racky", "-c", "user.email=racky@localhost")
        return subprocess.run([os.environ["RACKY_GIT"], *quiet, *arguments], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, cwd=self._parts.work if self._parts.work.is_dir() else None,
                              env={"PATH": os.environ.get("PATH", ""), "HOME": str(self._parts.home), "LC_ALL": "C", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"})

    @contextlib.contextmanager
    def _alone(self, name: str) -> Iterator[None]:
        """Uma troca por vez em cada pipeline, e nenhuma com um plano andando. A vez do pipeline (`turn`) não serve para isto: publicar fala com a rede."""
        shelf = self._parts.store.of(name)
        _still(shelf)
        if not shelf.going.acquire(blocking=False):
            raise Problem("Another change of this pipeline is going live. Try again in a moment.", 409)
        try:
            yield
        finally:
            shelf.going.release()


# O histórico -----------------------------------------------------------------------------------------------------------------------------
def undone(versions: Sequence[Version], files: Mapping[str, str]) -> list[Version]:
    """As versões cujo trabalho se perderia se `files` (arquivo → resumo, como em `Version.files`) passasse a valer: as que mexeram num arquivo depois
    da última vez em que ele era assim. A mais nova primeiro."""
    found: dict[int, Version] = {}
    for file, since in returning(versions, files).items():
        for before, version in zip(versions[since:], versions[since + 1:], strict=False):
            if version.files.get(file) != before.files.get(file):
                found[version.number] = version
    return [found[number] for number in sorted(found, reverse=True)]


def returning(versions: Sequence[Version], files: Mapping[str, str]) -> dict[str, int]:
    """Cada arquivo que voltaria a um conteúdo antigo, e a última versão (o lugar dela na lista) em que ele era assim."""
    now, found = versions[-1].files if versions else {}, {}
    for file in sorted({*now, *files}):
        same = [at for at, version in enumerate(versions) if version.files.get(file) == files.get(file)]
        if files.get(file) != now.get(file) and same:
            found[file] = same[-1]
    return found


def undoing(version: Version, versions: Sequence[Version], pipeline: Pipeline, now: float) -> str:
    """Undoes the fix of Dec 23 to Shopify"""
    day, what = words.day(version.at, now, pipeline.zone), "fix" if version.kind == "fix" else "change"
    title = next((node.title for node in pipeline.nodes if node.id == version.node), "")
    if not title:
        before = next((one.files for one in versions if one.number == version.number - 1), {})
        title = words.listed([shown(file) for file in sorted({*before, *version.files}) if before.get(file) != version.files.get(file)])
    return f"Undoes {day}'s {what} to {title}" if day in ("today", "yesterday") else f"Undoes the {what} of {day} to {title}"


def _sums(content: Files) -> dict[str, str]:
    return {file: hashlib.sha256(data).hexdigest() for file, data in sorted(content.items()) if theirs(file)}


def _last(shelf: Shelf) -> str:
    versions = shelf.versions
    return versions[-1].sha256 if versions else ""


def _who(code: Mapping[str, Any]) -> str:
    return code["by"] if code.get("by") in (*_PEOPLE, "auto") else "cloud"


def _creating(shelf: Shelf) -> bool:
    return any(plan.state == "creating" for plan in shelf.plans)


def _still(shelf: Shelf) -> None:
    if _creating(shelf):
        raise Problem("A plan of this pipeline is being carried out. Wait for it to finish.", 409)


# O pacote --------------------------------------------------------------------------------------------------------------------------------
def _whole(content: Files, base: Files, ready: Files | None = None) -> Files:
    """`content` com o motor e os pacotes do que roda. Um pacote de `requirements.txt` diferente nunca passa calado: ou são os que já foram
    aprovados (`ready`, os de uma versão antiga), ou é preciso um plano."""
    kept = {file: data for file, data in base.items() if not theirs(file)}
    if wanted(content) != wanted(base):
        if ready is None or wanted(content) and not ready:
            raise Problem("This changes requirements.txt, and new packages need a plan. Make a plan instead.", 409)
        kept = {file: data for file, data in kept.items() if not file.startswith(READY)} | ready
    return kept | {file: data for file, data in content.items() if theirs(file)}


def _staying(old: bytes, now: bytes) -> bytes:
    """Voltar uma versão nunca muda o pipeline de lugar, mesmo que naquela época ele rodasse em outro."""
    text, was, here = old.decode(), json.loads(old), json.loads(now)
    for field in ("place", "region"):
        if was.get(field) != here.get(field):
            text = put(text, (field,), here.get(field))
    return text.encode()


def _published(place: Place, code: Mapping[str, Any]) -> Files:
    data = place.files.get(f"code/{code['version']}.zip")
    if data is None:
        raise Problem(f"The code of version {code['version']} is not kept any more.", 404)
    content = unzipped(data)
    if package.digest(content) != code["sha256"]:
        raise Problem(f"The code of version {code['version']} arrived damaged. Try again.", 502)
    return content


def _mine(folder: Path, path: Path) -> bytes | None | bool:
    """O que está na pasta da pessoa: os bytes, None se não há arquivo, ou False quando o caminho sai dela por um atalho."""
    if any(one.is_symlink() for one in (path, *path.parents) if folder in one.parents) or path.is_dir():
        return False
    return path.read_bytes() if path.is_file() else None


# O que a pessoa lê antes do sim ------------------------------------------------------------------------------------------------------------
def _differences(base: Files, content: Files, pipeline: Pipeline, node: str) -> tuple[Doc, ...]:
    """TODOS os arquivos diferentes, os do nó principal primeiro."""
    files = [file for file in {*base, *content} if theirs(file) and base.get(file) != content.get(file)]
    ours = {file for file in files if node and _node_of(pipeline, file) == node}
    return tuple({"file": shown(file), **_difference(file, base.get(file), content.get(file))} for file in sorted(files, key=lambda file: (file not in ours, file)))


def _difference(file: str, was: bytes | None, new: bytes | None) -> Doc:
    try:
        before, after = ([] if data is None else data.decode().split("\n") for data in (was, new))
        if b"\0" in (was or b"") + (new or b""):
            raise ValueError
    except ValueError:
        size = "Deleted" if new is None else f"Not text, {words.size(len(new))}" + (f", was {words.size(len(was))}" if was is not None else ", new")
        return {"note": size, "lines": []}
    lines: list[Doc] = []
    many = dict.fromkeys("-+", 0)
    for group in difflib.SequenceMatcher(None, before, after, autojunk=False).get_grouped_opcodes(AROUND):
        lines += [{"op": " ", "n": group[0][3], "text": "…"}] if lines else []
        for what, a, b, c, d in group:
            if what == "equal":
                lines += _lines(" ", after, c, d)
                continue
            many["-"], many["+"] = many["-"] + b - a, many["+"] + d - c
            lines += _lines("-", before, a, b) + _lines("+", after, c, d)
    note = "New file" if was is None else "Deleted" if new is None else f"{words.many(max(many.values()), 'line')} changed"
    if len(lines) > SHOWN and not file.endswith((".py", "/pipeline.json", "/connector.json", "/requirements.txt")):  # amostra e tabela: dado, não o que roda
        lines, note = lines[:SHOWN], f"{note}, the first {SHOWN} are here"
    return {"note": note, "lines": lines}


def _lines(op: str, text: Sequence[str], since: int, until: int) -> list[Doc]:
    """`n`: o número da linha no arquivo. Uma linha muito comprida continua embaixo: código empurrado para a direita ninguém leria."""
    found = []
    for number, line in enumerate(text[since:until], since + 1):
        line = words.visible(line)
        found += [{"op": op, "n": number, "text": ("… " if at else "") + line[at:at + WIDE]} for at in range(0, max(len(line), 1), WIDE)]
    return found


def _node_of(pipeline: Pipeline, file: str) -> str:
    """O nó deste arquivo; "" quando é de mais de um ou de nenhum."""
    path = shown(file).split("/")
    found = [node.id for node in pipeline.nodes if node.code and node.code == "/".join(path) or path[0] == "connectors" and len(path) > 2 and node.connector == path[1]]
    return found[0] if len(found) == 1 else ""


def _only_node(base: Files, content: Files, pipeline: Pipeline) -> str:
    found = {_node_of(pipeline, file) for file in {*base, *content} if theirs(file) and base.get(file) != content.get(file)}
    return found.pop() if len(found) == 1 else ""


def _new_hosts(old: Pipeline, new: Pipeline) -> tuple[Doc, ...]:
    """Por conector: um endereço que já é de outro app também é novo, porque é o login DESTE que passa a ir para lá."""
    before = {(app, host) for app, _, host, _ in _goes(old)}
    found = {host: text for app, title, host, text in _goes(new) if (app, host) not in before}
    return tuple({"host": words.visible(host), "text": text} for host, text in found.items())


def _goes(pipeline: Pipeline) -> Iterator[tuple[str, str, str, str]]:
    """(app, título, endereço, o que passa a acontecer)"""
    for node in pipeline.nodes:
        if node.connector:
            connector = pipeline.connectors[node.connector]
            for host in connector.hosts:
                with contextlib.suppress(ValueError):  # o que falta a pessoa digita ao entrar
                    host = http.fill_host(host, {} if node.connection else node.config)
                yield connector.app, connector.title, host, f"{connector.title} will be able to send data there."
            for host in sorted(set(re.findall(r"https?://([^/\"\s?#]+)", json.dumps(connector.auth)))):
                yield connector.app, connector.title, host, f"Your {connector.title} sign-in will go there."


# Ajustes ---------------------------------------------------------------------------------------------------------------------------------
def edited(text: str, node: str, values: Mapping[str, Any]) -> str:
    """Um pipeline.json com estes valores, e o resto igual letra por letra: o que a pessoa lê é só o que mudou. `Problem` para campo que não é daqui."""
    data = json.loads(text)
    if node == "start":
        text, values = _timed(text, ("schedule",), values, data), {}
    elif node == "pipeline":
        if strange := next((field for field in values if field not in _WHOLE), None):
            raise Problem(f"{words.short(strange, 60)} cannot be changed here.")
        at: tuple[str | int, ...] = ()
    else:
        at = node_at(data, node)
        if strange := next((field for field in values if field.partition(".")[0] not in _FIELDS), None):
            raise Problem(f"{words.short(strange, 60)} cannot be changed here.")
        timing = {field.removeprefix("start."): value for field, value in values.items() if field.startswith("start.")}
        text = _timed(text, (*at, "start"), timing, data) if timing else text
        values = {field: value for field, value in values.items() if not field.startswith("start.")}
    for field, value in values.items():
        number = field in _NUMBERS and isinstance(value, str) and value.strip().isdecimal()
        text = put(text, (*at, *field.split(".", 1)), int(value) if number else value)
    return text


def _timed(text: str, at: tuple[str | int, ...], values: Mapping[str, Any], data: Mapping[str, Any]) -> str:
    """O horário: de quanto em quanto tempo ou a que horas, nunca os dois. Escolher um tira o outro."""
    if strange := next((field for field in values if field not in ("webhook", "every", "at", "days", "zone")), None):
        raise Problem(f"{words.short(strange, 60)} cannot be changed here.")
    values = dict(values)
    if values.get("every"):
        values |= {"at": None, "days": None, "zone": None}
    elif values.get("at"):
        values["every"] = None
    if values.get("days"):
        days = [model.DAYS[int(day)] if str(day) in "0123456" else day for day in values["days"]] if isinstance(values["days"], list) else values["days"]
        values["days"] = None if isinstance(days, list) and len(set(days)) == 7 else days
    if values.get("zone") == data.get("zone"):
        values["zone"] = None
    for field, value in values.items():
        text = put(text, (*at, field), value)
    return text


def _shape(pipeline: Pipeline) -> tuple[Any, ...]:
    """O que uma nuvem transforma em recurso."""
    return (pipeline.mode, pipeline.region, pipeline.zone, pipeline.schedule, dict(pipeline.limits), bool(pipeline.alerts),
            [(node.id, node.kind, node.connector, node.connection, node.webhook, node.timing, node.runs, node.timeout) for node in pipeline.nodes])


def _reads(content: Files, pipeline: Pipeline, node: Node) -> tuple[Any, ...]:
    """Tudo que decide o que esta fonte pede ao app."""
    mine = next((one for one in pipeline.nodes if one.id == node.id), None)
    code = {file: data for file, data in content.items() if file.startswith((f"{OURS}connectors/{node.connector}/", f"{LIBRARY}{node.connector}/"))}
    return code, mine and (mine.connector, mine.connection, dict(mine.config), mine.tables, dict(mine.add))


def _told(values: Mapping[str, Any]) -> str:
    """every: 6h, zone: America/Sao_Paulo"""
    return words.short(", ".join(f"{field.rpartition('.')[2].replace('_', ' ')}: {'none' if value in (None, '') else json.dumps(value, ensure_ascii=False).strip(chr(34))}" for field, value in values.items()), 200)


def _line(title: str, why: str) -> str:
    """Fix for hotels.example: prices moved to an API"""
    why = why.strip().rstrip(".")
    same = not why[1:2].islower() or why.split(maxsplit=1)[0] in title.split()       # o nome do app continua como é
    return f"{title}: {why if same else why[0].lower() + why[1:]}" if why else title


__all__ = ["Changes", "edited", "undoing", "undone"]
