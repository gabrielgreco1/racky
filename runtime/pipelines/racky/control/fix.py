"""Os consertos (`06-servico.md`, "Conserto"): decide o que vira um, prepara a pasta, conversa com o agente e só propõe o que passou em `harness.judge`.

A ficha `repairs/<id>.json` diz onde cada um está, e `repairs/<id>.zip` guarda o código de onde ele saiu. As duas ficam fora da pasta em que o agente
escreve. Quem reabre no meio continua dali: o que ficou pela metade anda de novo ou desiste dizendo por quê, nunca some.

O que o agente escreveu é código sob suspeita e texto de outra pessoa: nada é importado, e na tela aparece como dito por ele.
"""

from __future__ import annotations

import contextlib
import dataclasses
import itertools
import shutil
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from racky.control import away, dossier, words
from racky.control.folder import theirs, unzipped
from racky.control.gate import Who
from racky.control.jobs import Job
from racky.control.look import Seen, private, repairing
from racky.control.parts import Doc, Files, Parts, Report
from racky.control.server import Problem
from racky.control.store import Change, Repair, Shelf, save
from racky.engine import asks
from racky.engine.kit import day
from racky.model import Pipeline
from racky.places import package
from racky.ports import PlaceError, safe_key
from racky.repair import box

ROUNDS, LONG = 6, 20 * 60      # voltas e segundos de um conserto com sessão própria
KEPT = 2 * 3600                # segundos de um conserto no terminal da pessoa, sem ninguém mexer
STAYS = 30 * 86400             # segundos que a pasta de um conserto acabado fica: ela tem linhas de verdade da pessoa
IN_CLOUD = "It is being fixed in the cloud now."
A_DAY, IN_A_ROW = 3, 5         # consertos por dia que começam sozinhos, e eventos seguidos com a mesma falta
LOOK = 30.0                    # segundos entre uma olhada e outra em quem passou do tempo
GOING = ("working", "testing")
OPENING = "opening"            # `session` enquanto o app não respondeu
NOT_CODE = ("sign_in", "retry", "engine", "crash")   # nenhum código resolve
GAVE_UP, UNSAID = "cannot fix:", "The agent did not say what it changed."
FIRST = ("Read REPAIR.md in this folder and do what it says. Everything you need is here. Work only with files in this folder, and end your turn when the "
         "change is ready.")
# O terminal do Codex abre só para leitura, de propósito, e ele conclui que não pode escrever nada: uma vez leu tudo, achou o conserto certo e desistiu.
HANDS = {"codex": " Save files with the tools replace_text and write_file of Racky. They work here: the read-only file system of this session is only about its terminal."}


class Fix:
    def __init__(self, parts: Parts):
        self._parts = parts
        self._lock = threading.Lock()
        self._sessions: dict[str, tuple[str, str]] = {}      # sessão → (pipeline, conserto), também dos que acabaram
        self._worked: set[str] = set()                       # sessões que trabalharam desde a última resposta: uma que está nascendo também diz `idle`
        self._untold: dict[str, str] = {}                    # sessão → o recado que espera o terminal dela ficar livre
        self._due: dict[str, bool] = {}                      # conserto com uma vez para julgar → a sessão acabou
        self._judging: set[str] = set()
        self._passed: dict[str, tuple[str, Report]] = {}     # conserto → (resumo do código, o relatório): `propose` logo depois de `attempt`
        self._starting: set[str] = set()                     # pipelines com um conserto nascendo
        self._bringing = threading.Lock()                    # a vigia e o relógio olham ao mesmo tempo: um conserto da nuvem vem uma vez só
        self._refused: set[tuple[str, str]] = set()          # (pipeline, conserto) da nuvem que não serve: o motivo está em service.log
        self._numbers = itertools.count(1)
        self._over = threading.Event()

    # Abrir e fechar ------------------------------------------------------------------------------------------------------------------------
    def open(self) -> None:
        for name in self._parts.store.names():
            shelf = self._parts.store.of(name)
            for repair in shelf.repairs:
                if repair.session and repair.session != OPENING:
                    self._sessions[repair.session] = name, repair.id
                if repair.state not in GOING:
                    continue
                if repair.session == OPENING or not (self._folder(shelf, repair.id) / "REPAIR.md").is_file():
                    self._end(name, repair.id, "gave_up", "Racky closed before this fix started. Choose Fix with Claude to try again.")
                elif repair.session:
                    self._later(name, repair.id) if repair.state == "testing" else self._worked.add(repair.session)
                else:
                    self._set(shelf, repair.id, state="working")
        threading.Thread(target=self._clock, name="racky-fixes", daemon=True).start()

    def close(self) -> None:
        self._over.set()

    def _clock(self) -> None:
        while not self._over.wait(LOOK):
            try:
                self.tick()
            except Exception:
                self._parts.log.exception("the fixes were not looked at")

    def tick(self) -> None:
        """Quem passou do tempo para, e quem não faz mais falta também. O que quebrou com o app fechado, ou durante outro conserto, começa agora."""
        for name in self._parts.store.names():
            try:
                if seen := self._parts.watch.seen(name):
                    self.notice(name, seen)
                self._sweep(name)
            except (Problem, PlaceError) as error:           # um registro estragado não deixa os outros sem ninguém olhando
                self._parts.log.info("the fixes of %s were not looked at: %s", name, error)

    def _sweep(self, name: str) -> None:
        shelf = self._parts.store.of(name)
        for repair in shelf.repairs:
            if repair.state == "working" and repair.session != OPENING:
                self._stale(name, repair)
            elif repair.state not in GOING and (self._parts.now() - repair.at > STAYS or not (shelf.deployment or shelf.others)):
                shelf.pack("repairs", repair.id).unlink(missing_ok=True)
                with contextlib.suppress(Problem):
                    shutil.rmtree(self._folder(shelf, repair.id), ignore_errors=True)

    def _stale(self, name: str, repair: Repair) -> bool:
        age = self._parts.now() - repair.at
        if age > (LONG if repair.session else KEPT):
            text = f"{_who(repair)} did not finish in {LONG // 60} minutes. What it tried is in {self._folder(self._parts.store.of(name), repair.id)}."
            self._end(name, repair.id, *(("gave_up", text) if repair.session else ("stopped", "Nobody finished this fix.")))
            return True
        if self._parts.store.of(name).deployment is None:
            self._end(name, repair.id, "stopped", "The pipeline was removed, so this fix is not needed.")
            return True
        seen = self._parts.watch.seen(name)
        if seen and not seen.problem and seen.healing.get("incident") == repair.incident:     # este Mac dormiu no meio, e ela começou o dela
            self._end(name, repair.id, "stopped", IN_CLOUD)
            return True
        if seen and not seen.problem and repair.incident in seen.incidents and repair.incident not in seen.open:
            self._end(name, repair.id, "stopped", "It works again, so this fix was not needed.")
            return True
        return False

    # O que vira conserto -------------------------------------------------------------------------------------------------------------------
    def notice(self, name: str, seen: Seen) -> None:
        shelf = self._parts.store.of(name)
        live = self._parts.changes.live(name)
        if seen.problem or live is None:
            return
        self._bring(name, seen)
        if not self._parts.bridge.on or any(repair.state in GOING for repair in shelf.repairs):
            return
        zone, now = live.zone, self._parts.now()
        today = [one for one in shelf.repairs if words.day(one.at, now, zone) == "today"]
        if len(today) >= A_DAY or seen.healing:
            return
        ready = {change.node for change in shelf.changes if change.state == "ready"}
        newest = max((version.at for version in shelf.versions), default=0.0)
        for id, one in seen.open.items():
            known = _tried(seen, id, live) or any(repair.incident == id for repair in today) or one.get("node") in ready
            if not known and one.get("last", 0) > newest and solvable(live, seen, id, one):   # o erro de antes da versão que roda já teve a resposta dele
                return self._begin(name, id)

    # O que a nuvem consertou --------------------------------------------------------------------------------------------------------------
    def _bring(self, name: str, seen: Seen) -> None:
        """Um conserto que ficou pronto lá espera a pessoa aqui, como um feito neste Mac. O que ela já decidiu não volta."""
        if not self._bringing.acquire(blocking=False):       # quem já olha traz; uma nuvem que demora não segura a vigia das outras
            return
        try:
            for fix in seen.fixes.values():
                if fix.get("state") != "ready" or fix.get("base") != seen.code.get("sha256") or (name, str(fix.get("repair"))) in self._refused:
                    continue
                if any(_answered(change, fix) for change in self._parts.store.of(name).changes):
                    continue
                try:
                    self._brought(name, fix)
                except box.Bad as error:
                    self._refused.add((name, str(fix.get("repair"))))
                    self._parts.log.warning("A fix made in the cloud for %s was not used: %s", name, error)
                except (Problem, PlaceError) as error:       # a próxima olhada tenta de novo
                    self._parts.log.info("A fix made in the cloud for %s did not come: %s", name, error)
        finally:
            self._bringing.release()

    def _brought(self, name: str, fix: Mapping[str, Any]) -> None:
        shelf, files, base = self._parts.store.of(name), self._parts.watch.place(name).files, dict(self._parts.changes.running(name))
        if package.digest(base) != fix["base"]:              # mudou agora mesmo
            return
        content, node, incident = away.content(files, fix, base), str(fix["node"]), str(fix["incident"])
        title = self._title(name, node)
        self._parts.changes.propose(name, content, kind="fix", title=f"Fix for {title}", why=words.short(str(fix.get("says") or ""), 300) or UNSAID, by="cloud", node=node,
                                    incident=incident, tested=away.tested(files, fix), auto=words.short(str(fix.get("why") or "it was made in the cloud"), 3000))
        for repair in shelf.repairs:
            if repair.state in GOING and repair.incident == incident:
                self._end(name, repair.id, "stopped", "The cloud fixed it first. Its fix is ready for you.")
        self._tell_ready(name, title, node)

    def _tell_ready(self, name: str, title: str, node: str) -> None:
        with contextlib.suppress(Problem):
            self._parts.bridge.ask("notify", {"title": name, "text": f"Fix ready for {title}. Look at it before it is used.", "open": f"panel/{name}/steps/{node}/fix"})

    def _begin(self, name: str, id: str) -> None:
        with self._lock:
            if name in self._starting:
                return
            self._starting.add(name)

        def work(job: Job) -> None:
            try:
                self._open(name, self._new(name, id))
            except (Problem, PlaceError) as error:
                self._parts.log.warning("No fix was started for %s in %s: %s", id, name, error)
            finally:
                with self._lock:
                    self._starting.discard(name)
        self._parts.jobs.do(f"repair:{name}:{next(self._numbers)}", work)

    # Começar -------------------------------------------------------------------------------------------------------------------------------
    def start(self, name: str, incident: str, by: str) -> Repair:
        shelf = self._parts.store.of(name)
        going = next((one for one in shelf.repairs if one.state in GOING), None)
        if going and by != "person" and not going.session and going.incident == incident:
            return going                                     # chamou de novo do mesmo terminal: a pasta é a mesma, com o que já mudou
        with self._lock:
            if going or name in self._starting:
                raise Problem(f"{_who(going) if going else 'Claude'} is already fixing {going.node if going else name}. Wait for it to end.", 409)
            self._starting.add(name)
        try:
            repair = self._new(name, incident, here=by != "person")
            if by != "person":
                self._collect(name, repair)
                return shelf.repair(repair.id)
        finally:
            with self._lock:
                self._starting.discard(name)
        self._parts.jobs.do(f"repair:{name}:{next(self._numbers)}", lambda job: self._open(name, repair))
        return repair

    def _new(self, name: str, incident: str, *, here: bool = False) -> Repair:
        shelf, seen = self._parts.store.of(name), self._parts.watch.seen(name)
        one = seen.incidents.get(incident) if seen else None
        if seen is None or one is None:
            raise Problem("This is not broken any more.", 404)
        if one.get("kind") in ("sign_in", "engine"):
            raise Problem("No change of code solves this one. Sign in again." if one["kind"] == "sign_in" else "This is not about the code of the pipeline.",
                          409)
        there = self._parts.watch.place(name).state.get("fix", safe_key(incident))      # perguntado agora: a foto pode ser de antes de ela começar
        if dataclasses.replace(seen, fixes={incident: there.data} if there else {}).healing:
            raise Problem(f"{IN_CLOUD} Wait for it to end.", 409)
        repair = Repair(shelf.new_id("r"), incident, str(one["node"]), shelf.link.agent, self._parts.now(), text="Collecting what happened", here=here)
        shelf.keep(repair)
        self._parts.watch.changed(name)
        return repair

    def _collect(self, name: str, repair: Repair) -> None:
        """A pasta, com o código que roda agora e o que se sabe do erro. Fala com o lugar e com o app: demora."""
        shelf = self._parts.store.of(name)
        try:
            running = self._parts.changes.running(name)
            save(shelf.pack("repairs", repair.id), package.pack({file: data for file, data in running.items() if theirs(file)}))
            seen = self._parts.watch.seen(name)
            if repair.here:
                private(Path(shelf.link.folder))
            dossier.prepare(self._parts, name, self._folder(shelf, repair.id), running, repair.incident,
                            seen.incidents[repair.incident] if seen else {"node": repair.node})
        except (Problem, PlaceError, OSError, KeyError) as error:
            self._end(name, repair.id, "gave_up", f"The code that is running could not be read, so no fix was started. {words.short(str(error), 200)}")
            raise Problem(f"No fix was started. {words.short(str(error), 200)}") from error
        self._set(shelf, repair.id, text="")

    def _open(self, name: str, repair: Repair) -> None:
        shelf = self._parts.store.of(name)
        with contextlib.suppress(Problem):                  # já está dito na ficha
            self._collect(name, repair)
            self._set(shelf, repair.id, session=OPENING)
            try:
                born = self._parts.bridge.ask("session.start", {"pipeline": name, "mode": "repair", "folder": str(self._folder(shelf, repair.id)),
                                                                "title": f"{name}: fix {self._title(name, repair.node)}", "provider": repair.agent, "prompt": FIRST + HANDS.get(repair.agent, "")})
            except Problem as problem:
                born = {"state": "failed", "text": problem.text}
            if born["state"] == "failed":
                self._set(shelf, repair.id, session="")
                self._end(name, repair.id, "gave_up", f"{_who(repair)} did not start. {born['text']}")
                return
            with self._lock:
                self._sessions[born["session"]] = name, repair.id
            self._set(shelf, repair.id, session=born["session"], text=f"{_who(repair)} is waiting for you" if born["state"] == "asks" else "")
            shelf.log("fact", title=f"{_who(repair)} started to fix {self._title(name, repair.node)}", text="", tone="ai", node=repair.node)
            if early := self._parts.bridge.pushed(f"session/{born['session']}"):
                if early["state"] == "idle" and early.get("said"):
                    self._worked.add(born["session"])        # a primeira vez dela já acabou
                self.heard(born["session"], early)          # o que ela disse antes de a gente saber que era de um conserto

    # A conversa ----------------------------------------------------------------------------------------------------------------------------
    def heard(self, session: str, state: Doc) -> bool:
        with self._lock:
            mine = self._sessions.get(session) or self._sessions.get(state.get("terminal") or "")
        if mine is None:
            return False
        name, id = mine
        try:
            shelf = self._parts.store.of(name)
            repair = shelf.repair(id)
        except Problem:                                      # o pipeline saiu da casa
            return True
        now = state["state"]
        if repair.state not in GOING:
            return True
        if now in ("working", "idle") and (text := self._untold.pop(repair.session, None)):
            self._parts.jobs.do(f"tell:{id}:{next(self._numbers)}", lambda job: self._tell(name, repair, text))
        if now == "working":
            self._worked.add(repair.session)
            if repair.state == "working" and repair.text:
                self._set(shelf, id, text="")
        elif now == "asks" and repair.state == "working":
            self._set(shelf, id, text=f"{_who(repair)} is waiting for you")
        elif now == "idle" and repair.session in self._worked:
            self._worked.discard(repair.session)
            self._later(name, id)
        elif now in ("failed", "ended") and repair.state == "working":
            # A última vez dela pode ter acabado sem a gente ouvir: o que está na pasta ainda conta
            self._later(name, id, last=True)
        return True

    def _later(self, name: str, id: str, *, last: bool = False) -> None:
        """Julgar demora, e quem avisa que a vez acabou não espera. Um de cada vez por conserto, e nenhum aviso se perde."""
        with self._lock:
            self._due[id] = last
            if id in self._judging:
                return
            self._judging.add(id)

        def work(job: Job) -> None:
            while True:
                with self._lock:
                    due = self._due.pop(id, None)
                    if due is None:
                        self._judging.discard(id)
                        return
                try:
                    self._round(name, id, last=due)
                except (Problem, PlaceError) as error:
                    self._end(name, id, "gave_up", f"This fix could not be tested. {words.short(str(error), 200)}")
                except Exception:
                    self._parts.log.exception("the fix %s of %s stopped", id, name)
                    self._end(name, id, "gave_up", "Something in Racky stopped while testing this fix. The details are in service.log.")
        self._parts.jobs.do(f"round:{id}:{next(self._numbers)}", work)

    def _round(self, name: str, id: str, *, last: bool) -> None:
        """A vez do agente acabou: testa o que ele deixou e responde na mesma sessão."""
        shelf = self._parts.store.of(name)
        repair, folder = shelf.repair(id), self._folder(shelf, id)
        if repair.state not in GOING or self._stale(name, repair):
            return
        says = dossier.says(folder)
        if says.lower().startswith(GAVE_UP):
            return self._end(name, id, "gave_up", f"{_who(repair)} says: {words.short(says[len(GAVE_UP):], 240)}")
        repair = self._set(shelf, id, state="testing", round=repair.round + 1, text="Testing the fix with real data")
        try:
            content, report = self._judged(name, repair)
        except Problem as problem:                           # uma pasta que não se lê é culpa de quem escreveu nela: ele conserta
            content, report = {}, Report(False, ({"text": problem.text, "state": "bad"},), f"Not good yet:\n- {problem.text}")
        dossier.tried(folder, repair.round, report.text)
        if shelf.repair(id).state != "testing":              # parou enquanto se testava
            return
        if report.ok:
            self._propose(name, repair, content, report, says)
            return
        wrong = [one["text"] for one in report.checks if one["state"] == "bad"]
        if last or repair.round >= ROUNDS:
            tries = f"after {words.many(repair.round, 'try', 'tries')}" if not last else "before the fix was ready"
            problem = words.short(wrong[0] if wrong else "the tests did not pass", 240)
            return self._end(name, id, "gave_up", f"{_who(repair)} stopped {tries}. The last problem: {problem}")
        self._set(shelf, id, state="working", text="")
        told = (f"Racky: not good yet, {words.many(len(wrong), 'thing')} to fix. Read evidence/try-{repair.round}.md, change code/ and end your turn again. "
                f"This was try {repair.round} of {ROUNDS}.")
        self._tell(name, repair, told)

    def _tell(self, name: str, repair: Repair, text: str) -> None:
        """Um terminal ocupado não é uma falha: o recado espera ele ficar livre, e quem conta o tempo é `_stale`."""
        try:
            if self._parts.bridge.ask("session.tell", {"session": repair.session, "text": text})["how"] == "waits":
                self._untold[repair.session] = text
        except Problem as problem:
            self._end(name, repair.id, "gave_up", f"{_who(repair)} could not be reached. {problem.text}")

    # Testar e propor -----------------------------------------------------------------------------------------------------------------------
    def _judged(self, name: str, repair: Repair) -> tuple[Files, Report]:
        """O código que está na pasta agora e o que se provou dele. É este, e não a pasta lida de novo, que vai para a mudança."""
        shelf = self._parts.store.of(name)
        base = unzipped(shelf.pack("repairs", repair.id).read_bytes())
        content = dossier.merged(base, dossier.code(self._folder(shelf, repair.id), base), self._parts.changes.running(name))
        known = self._passed.get(repair.id)
        if known and known[0] == package.digest(dict(content)):
            return content, known[1]
        report = self._parts.harness.judge(name, repair.node, content, repair.incident)
        if report.ok:
            self._passed[repair.id] = package.digest(dict(content)), report
        return content, report

    def attempt(self, name: str, id: str) -> Report:
        shelf = self._parts.store.of(name)
        repair = self._open_one(shelf, id)
        report = self._judged(name, repair)[1]
        round = repair.round + 1
        dossier.tried(self._folder(shelf, id), round, report.text)
        self._set(shelf, id, round=round, at=self._parts.now())
        return report

    def propose(self, name: str, id: str, says: str) -> Change:
        repair = self._open_one(self._parts.store.of(name), id)
        content, report = self._judged(name, repair)
        if not report.ok:
            wrong = next((one["text"] for one in report.checks if one["state"] == "bad"), "the tests did not pass")
            raise Problem(f"This fix is not ready. {words.short(wrong, 300)}", 409)
        return self._propose(name, repair, content, report, says)

    def _title(self, name: str, node: str) -> str:
        """O nome da caixa na tela, e não o `id` dela."""
        live = self._parts.changes.live(name)
        return next((one.title for one in live.nodes if one.id == node), node) if live else node

    def _open_one(self, shelf: Shelf, id: str) -> Repair:
        repair = shelf.repair(id)
        if repair.session:
            raise Problem(f"{_who(repair)} has its own session for this fix, and Racky tests it there.", 409)
        if repair.state not in GOING:
            raise Problem(f"This fix ended. {repair.text}".strip() + " To start again: racky pipeline fix start " + repair.incident, 409)
        return repair

    def _propose(self, name: str, repair: Repair, content: Files, report: Report, says: str) -> Change:
        shelf = self._parts.store.of(name)
        title = self._title(name, repair.node)
        tested = [{"text": words.short(one["text"], 200), "state": one["state"]} for one in report.checks]
        auto = words.short(report.waits, 3000) or (asks.WENT_BACK if asks.went_back(self._parts.watch.place(name).state, repair.node, repair.incident) else "")
        change = self._parts.changes.propose(name, content, kind="fix", title=f"Fix for {title}",
                                             why=words.short(says, 300) or UNSAID,
                                             by=repair.agent, node=repair.node, incident=repair.incident, tested=tested, auto=auto)
        self._end(name, repair.id, "ready", "The fix is ready", change=change.id)
        place = self._parts.watch.place(name).state.get("meta", "auto_fix")
        if place and place.data.get("on") and not change.auto and not change.hosts and len(change.files) == 1:
            try:
                self._parts.changes.approve(name, change.id, None)
            except (Problem, PlaceError) as error:           # espera a pessoa, como qualquer outro
                self._parts.log.info("The fix %s of %s waits for the person: %s", change.id, name, error)
            change = shelf.change(change.id)
        if change.state == "ready":
            self._tell_ready(name, title, change.node or repair.node)
        return change

    def auto(self, name: str, on: bool, who: Who) -> None:
        who.must_be_person()
        state = self._parts.watch.place(name).state
        if on and (old := state.get("meta", "auto_fix")) and old.data.get("on"):     # já estava: só desligar e ligar esquece o que a pessoa desfez
            return
        state.put("meta", "auto_fix", {"on": on, "by": who.level, "at": self._parts.now()})
        self._parts.watch.changed(name, now=True)

    # A ficha -------------------------------------------------------------------------------------------------------------------------------
    def _folder(self, shelf: Shelf, id: str) -> Path:
        return repairing(shelf, shelf.repair(id))

    def _set(self, shelf: Shelf, id: str, **new: Any) -> Repair:
        with shelf.turn:
            old = shelf.repair(id)
            repair = dataclasses.replace(old, **new)
            if repair != old:
                shelf.keep(repair)
        if repair != old:
            self._parts.watch.changed(shelf.name)
        return repair

    def _end(self, name: str, id: str, state: str, text: str, *, change: str = "") -> None:
        """Acabou, de um jeito ou de outro. A pasta fica: é o que há para ler depois."""
        shelf = self._parts.store.of(name)
        with shelf.turn:
            if shelf.repair(id).state not in GOING:
                return
            repair = self._set(shelf, id, state=state, text=text, change=change)
        self._passed.pop(id, None)
        if state != "ready":
            title = self._title(name, repair.node)
            shelf.log("fact", title=f"{_who(repair)} could not fix {title}" if state == "gave_up" else f"The fix of {title} stopped", text=text, tone="warn",
                      node=repair.node)
        if repair.session and repair.session != OPENING:
            with contextlib.suppress(Problem):
                self._parts.bridge.ask("session.end", {"session": repair.session})


def _answered(change: Change, fix: Mapping[str, Any]) -> bool:
    """Já está aqui, ou a pessoa já decidiu. O que entrou no ar e ela desfez é outra pergunta quando a nuvem o escreve de novo depois."""
    same, at = (change.incident, change.sha256) == (fix.get("incident"), fix.get("new")), fix.get("at")
    return same and change.state != "stale" and (change.state in ("ready", "discarded") or not isinstance(at, int | float) or change.at >= at)


def _tried(seen: Seen, id: str, live: Pipeline) -> bool:
    """A nuvem já tentou hoje, ou tentou neste mesmo código: tentar de novo sozinho daria no mesmo."""
    fix = seen.healed(id)
    return bool(fix) and (fix.get("day") == day(seen.at, live.zone) or fix.get("base") == seen.code.get("sha256"))


def solvable(pipeline: Pipeline, seen: Seen, id: str, one: Mapping[str, Any]) -> bool:
    """Um código novo resolveria isto, e já se repetiu o bastante para não ser só uma linha ruim."""
    kind = one.get("kind")
    if kind in NOT_CODE:
        return False
    if kind == "shape":
        return not one.get("back")  # o campo voltou sozinho: não há código que traga o que não veio
    node = next((each for each in pipeline.nodes if each.id == one.get("node")), None)
    if node is None:
        return False
    if kind == "bug" and one.get("file") and not str(one["file"]).startswith("racky/"):
        return True
    ended = [run for run in seen.runs if run.get("state") in ("done", "failed")][:2]
    if len(ended) == 2 and all(run["state"] == "failed" and any((each.get("error") or {}).get("incident") == id for each in run["nodes"].values())
                               for run in ended):
        return True
    sources = {node.id} if node.kind == "source" else {each for each in pipeline.upstream(node.id) if pipeline.node(each).kind == "source"}
    row = list(itertools.takewhile(lambda each: each.get("state") == "held", (each for each in seen.feed if each.get("source") in sources)))
    return one.get("count", 0) >= IN_A_ROW and (len(row) >= IN_A_ROW or bool(row) and not row[0].get("rows"))


def _who(repair: Repair) -> str:
    return words.AGENTS.get(repair.agent, "Claude").split(",")[0]
