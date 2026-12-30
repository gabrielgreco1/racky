"""Quem constrói: a pasta de cada pipeline, a sessão do agente, o que já ficou provado, as perguntas e os recados (`06`, "Falar com o agente"; `07`).

Tudo que uma tela mostra de uma construção está no disco: o app pode fechar em qualquer ponto e reabrir como estava. `build.jsonl` guarda, uma linha por
vez, o que aconteceu; quem escreve nele usa estes campos, além de `id`, `at` e `kind`:

    note      title, text, node, by          um recado do agente para a pessoa
    idea      title, text, node, by          o que ele acrescentaria depois de `node`: aparece em "Add a step"
    stage     stage, node, print, text, by   docs ou failed (o agente disse), made (o Racky criou a pasta), sample test ou real test (o serviço provou)
    question  text, options, node            a primeira opção é a do agente
    answer    question, text
    fact      title, text, tone, node        o que o serviço viu
    test      ok, print, text                o último `racky pipeline test` inteiro, da pasta com este resumo

`agent.json` guarda o que é da sessão: como ela está, os recados que faltam mandar, a hora do último comando e até onde ele já sabe o que a pessoa fez.

Uma prova vale para o que foi provado: `print` é o SHA-256 da pasta do conector ou dos passos. Mexeu ali, volta para `code`, diga o agente o que disser.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import re
import subprocess
import threading
import unicodedata
import zoneinfo
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from racky import model
from racky.control import look, named, store, words
from racky.control.gate import Who
from racky.control.jobs import Job
from racky.control.parts import Doc, Parts, Stage
from racky.control.server import Problem
from racky.control.store import NAME, Link, Shelf
from racky.model import Node, Pipeline
from racky.places.package import digest

SKILL = "/racky-pipelines:racky-pipelines"
TEXTS = Path(__file__).parents[2] / "agents"
AGENTS = ("claude", "codex")
TITLES = {"claude": "Claude Code", "codex": "Codex"}
QUIET = 600.0             # segundos sem sinal de vida, com parte por fazer: parou
MOST_ASKED = 20_000       # letras do pedido da pessoa
MOST_BRIEF = 12_000       # letras do que um agente pede a outro
MOST_OPEN = 5             # perguntas esperando ao mesmo tempo (`07`, "O caminho", 2)
MOST_TOLD = 5            # perguntas abertas já respondidas sem nada mudar na pasta: daqui em diante é o agente que decide
MOST_WORKERS = 6
PROGRESS = {"docs": 0.15, "sign-in": 0.5, "code": 0.65, "sample test": 0.75, "real test": 1.0, "ready": 1.0}
COLORS = ("#5b5fd6", "#2f8f6b", "#b4632f", "#a8457a", "#3d7fb0", "#7a6a2f")
IGNORE = "packages/\n.env*\n"
# O que a pessoa fez, com o id da ação em `who.jsonl`, dito para o agente
DID = {"run": "started a run", "replay": "ran it again", "resume": "resumed a run", "stop": "stopped a run", "pause": "paused the pipeline",
       "unpause": "resumed the pipeline",
       "allow.today": "allowed more events today", "discard": "discarded rows that were waiting", "empty": "said that a field can be empty", "release": "sent the waiting rows again",
       "place.choose": "chose where the pipeline runs",
       "place.account": "chose the account", "place.step": "chose where a step runs", "plan.approve": "approved the plan",
       "plan.discard": "discarded the plan", "fix.approve": "approved the change",
       "fix.discard": "discarded the change", "auto_fix": "changed if fixes go live without asking", "rollback": "went back to an older version",
       "settings.save": "changed settings",
       "fix.start": "asked for a fix", "remove": "asked to remove the pipeline", "sign_in": "opened a sign-in"}
_TOLD = ("node", "place", "account", "region", "runs", "names", "run", "version", "on")
_STOPPED = "Stopped. Ask {} to continue."
_EMPTY = {"a", "an", "the", "of", "from", "in", "into", "to", "for", "and", "or", "with", "on", "at", "by", "my", "our", "me", "we", "i", "it", "its", "is",
          "are", "be", "that", "this", "every", "each", "all",
          "any", "one", "clean", "table", "data", "get", "want", "need", "please", "make", "build", "create", "connect", "send", "tell", "when", "use", "uses",
          "new", "pipeline", "app", "apps", "some",
          "o", "os", "as", "um", "uma", "de", "do", "da", "dos", "das", "em", "no", "na", "nos", "nas", "para", "pra", "por", "com", "e", "ou", "que", "meu",
          "minha", "meus", "minhas", "todo", "toda",
          "todos", "todas", "cada", "quero", "preciso", "tabela", "limpa", "dados", "quando", "me", "avise", "crie", "el", "la", "los", "las", "un", "una",
          "y", "del", "con", "mi", "mis", "cuando"}


class Agents:
    JOIN = 5.0            # segundos: o que acontecer nesse tempo vira um recado só
    LEFT = 90.0           # segundos parado, com subagentes escrevendo e algo por fazer: o Racky lembra
    NOBODY = 25.0         # o mesmo, quando nenhum começou ainda, ou quando está tudo escrito
    NUDGES = 3            # lembretes da mesma coisa, com a pasta igual; depois quem fica sabendo é a pessoa

    def __init__(self, parts: Parts):
        self.parts = parts
        self._timers: dict[str, threading.Timer] = {}
        self._reminds: dict[str, threading.Timer] = {}
        self._prints: dict[Path, tuple[str, dict[str, str]]] = {}
        self._lock = threading.RLock()        # `agent.json` e os relógios
        self._naming = threading.Lock()
        self._committing = threading.Lock()   # um commit por vez no repositório

    def open(self) -> None:
        """O serviço abriu: o que faltou mandar da outra vez segue agora."""
        for name in self.parts.store.names():
            if self._about(self.parts.store.of(name))["waiting"]:
                self._later(name)

    def close(self) -> None:
        with self._lock:
            for timer in (*self._timers.values(), *self._reminds.values()):
                timer.cancel()
            self._timers.clear()
            self._reminds.clear()

    # A pasta ----------------------------------------------------------------------------------------------------------------------------
    def new(self, *, ask: str, place: str, who: Who, client: str = "", name: str = "", agent: str = "claude") -> str:
        who.must_be_person()
        if not ask.strip():
            raise Problem("Write what you need first.")
        if len(ask) > MOST_ASKED:
            raise Problem(f"That is over {words.count(MOST_ASKED)} letters. Say it shorter: you can add the details later.")
        if agent not in AGENTS:
            raise Problem("Choose Claude Code or Codex.")
        if not self.parts.bridge.on:
            raise Problem(words.OPEN_RACKY, 409)
        with self._naming:
            name = self._named(name) if name.strip() else self._name(ask)
            self._make(name, place, "", client, self.parts.work / name, Link(str(self.parts.work / name), asked=ask, agent=agent))
        self._keep(name, state="starting", text=f"Opening {TITLES[agent]}")
        self.parts.apps.found(name, named.find(ask))
        self._start(name, ask)
        return name

    def create(self, name: str, *, place: str, region: str = "", client: str = "", folder: str = "", session: str = "") -> str:
        path = Path(folder) if folder else self.parts.work / name
        with self._naming:
            if (path / "pipeline.json").is_file():
                self._adopt(name, path, session)
            else:
                self._make(name, place, region, client, path, Link(str(path), session=session, ours=not folder))
        self.parts.watch.changed(name)
        return name

    def _make(self, name: str, place: str, region: str, client: str, folder: Path, link: Link) -> None:
        if place not in words.PLACES:
            raise Problem(f"Choose where it runs: {', '.join(words.PLACES)}.")
        if name in model.TAKEN:
            raise Problem(f"{name} is a name Racky uses. Choose another one.")
        client = words.short(client, 60)
        known = {one.pipeline.client: one.link.color for one in self.parts.watch.looks() if one.pipeline.client}
        self.parts.store.add(name, dataclasses.replace(link, color=known.get(client, COLORS[len(known) % len(COLORS)])))
        drawing = {"racky": 1, "name": name, **({"client": client} if client else {}), "place": place, **({"region": region} if region else {}),
                   "zone": _zone(), "mode": "live", "nodes": []}
        try:
            folder.mkdir(parents=True, exist_ok=True)
            store.save(folder / "pipeline.json", json.dumps(drawing, ensure_ascii=False, indent=1).encode())
        except (OSError, Problem) as error:
            self.parts.store.forget(name)
            raise error if isinstance(error, Problem) else Problem(f"Racky cannot write in {folder}. Choose another folder.") from error
        self.commit(name, "New pipeline")

    def _adopt(self, name: str, folder: Path, session: str) -> None:
        """A pasta já tem um pipeline: ele entra na casa como está."""
        try:
            written = str(json.loads((folder / "pipeline.json").read_text("utf-8")).get("name"))
        except (ValueError, AttributeError, OSError):
            raise Problem(f"{folder.name}/pipeline.json is not valid. Fix it first.") from None
        if written != name:
            raise Problem(f"This folder already has a pipeline called {words.short(written, 40)}. Use that name, or another folder.", 409)
        self.parts.store.add(name, Link(str(folder), session=session, ours=folder == self.parts.work / name))

    def _named(self, typed: str) -> str:
        name = _slug(typed)
        if not NAME.fullmatch(name):
            raise Problem("Use 3 to 40 letters and numbers for the name, like daily-orders.")
        if name in self.parts.store.names() or (self.parts.work / name).exists():
            raise Problem(f"There is already a pipeline called {name}. Choose another name.", 409)
        return name

    def _name(self, ask: str) -> str:
        """Da frase: as três primeiras palavras que dizem alguma coisa. Quem não gostar põe outro nome na folha."""
        said = [word for word in _slug(ask[:500], most=500).split("-") if word not in _EMPTY and not word.isdigit() and len(word) > 1]
        base = "-".join(said[:3])[:34].strip("-")
        base = base if NAME.fullmatch(base) else "my-pipeline"
        taken = {*self.parts.store.names(), *model.TAKEN}
        return next(name for name in (base, *(f"{base}-{n}" for n in range(2, 10_000))) if name not in taken and not (self.parts.work / name).exists())

    def commit(self, name: str, why: str) -> None:
        """Guarda a pasta no repositório que o Racky criou. Num repositório da pessoa nunca.
        Sem git neste Mac, o pipeline funciona igual, só sem história."""
        link, git = self.parts.store.of(name).link, os.environ.get("RACKY_GIT")
        folder = self.parts.work / name
        if not git or not link.ours or Path(link.folder) != folder:
            return
        if any(folder.rglob(".git")):   # um repositório dentro do nosso traria a configuração dele, que pode mandar rodar programas
            self.parts.log.warning("%s has a git repository inside: nothing was saved in the history", name)
            return
        with self._committing:
            try:
                if not (self.parts.work / ".git").is_dir():
                    _git(git, self.parts.work, "init", "--quiet")
                    store.save(self.parts.work / ".gitignore", IGNORE.encode())
                    _git(git, self.parts.work, "add", "--", ".gitignore")
                    _git(git, self.parts.work, "commit", "--quiet", "--no-verify", "-m", "Racky pipelines", "--", ".gitignore")
                _git(git, self.parts.work, "add", "--all", "--", name)
                if _git(git, self.parts.work, "status", "--porcelain", "--untracked-files=no", "--", name).strip():
                    _git(git, self.parts.work, "commit", "--quiet", "--no-verify", "-m", f"{name}: {why}", "--", name)
            except (OSError, subprocess.SubprocessError) as error:
                self.parts.log.warning("git did not save %s: %s", name, error)

    # A sessão ---------------------------------------------------------------------------------------------------------------------------
    def say(self, name: str, text: str) -> None:
        text = text.strip()
        if not text:
            raise Problem("Write something first.")
        opening = self.parts.jobs.get(f"session:{name}")
        if opening and not opening.wait(30):
            raise Problem(f"{words.AGENTS[self.parts.store.of(name).link.agent]} is still opening. Try again in a moment.", 409)
        link, about = self.parts.store.of(name).link, self._about(self.parts.store.of(name))
        if link.session:
            if self.parts.bridge.ask("session.tell", {"session": link.session, "text": text})["how"] == "waits":
                self._hold(name, f"The person wrote: {text}")
            else:
                self._keep(name, state="working", text="")
            return
        if not self.parts.bridge.on:
            raise Problem(words.OPEN_RACKY, 409)
        self._keep(name, state="starting", text=f"Opening {TITLES[link.agent]}")
        # A primeira sessão nem abriu: o pedido de antes ainda não chegou a ninguém
        self._start(name, f"{link.asked}\n\n{text}" if link.asked and about["state"] == "failed" and text != link.asked else text)

    def _start(self, name: str, text: str) -> None:
        """Em segundo plano: abrir um agente leva até 20 s, e as telas do pipeline já existem."""
        def work(job: Job) -> None:
            shelf = self.parts.store.of(name)
            link = shelf.link
            try:
                born = self.parts.bridge.ask("session.start", {"pipeline": name, "mode": "build", "folder": link.folder, "title": name, "provider": link.agent,
                                                               "prompt": first(shelf, text)})
            except Problem as problem:
                born = {"state": "failed", "text": problem.text}
            if born["state"] != "failed":
                with shelf.turn:
                    shelf.link = dataclasses.replace(shelf.link, session=born["session"])
            now = self.parts.bridge.pushed(f"session/{born['session']}") if "session" in born else None   # o que ela disse antes de a gente saber que era dela
            self._keep(name, **_state(now or born))
        key = f"session:{name}"
        old = self.parts.jobs.get(key)
        if old and old.ended:
            self.parts.jobs.take(old)
        self.parts.jobs.do(key, work)

    def tell(self, name: str, text: str) -> None:
        shelf = self.parts.store.of(name)
        if not shelf.link.session:
            return   # quem não tem sessão lê isto no começo da resposta do próximo comando
        text = words.visible(text.strip()).replace("\n", "\n  ")      # o que um app respondeu vem citado aqui, e não passa por outro recado da lista
        with self._lock:
            about = self._about(shelf)
            if text and text not in about["waiting"]:
                shelf.write("agent.json", about | {"waiting": [*about["waiting"], text]})
        self._later(name)

    def _later(self, name: str) -> None:
        with self._lock:
            if name not in self._timers:
                timer = self._timers[name] = threading.Timer(self.JOIN, self._send, (name,))
                timer.daemon = True
                timer.start()

    def _send(self, name: str) -> None:
        """Um recado só. O que o app não levou continua guardado, e vai junto com o próximo."""
        with self._lock:
            self._timers.pop(name, None)
        if name not in self.parts.store.names():
            return
        if not self.parts.bridge.on:
            return self._later(name)
        shelf = self.parts.store.of(name)
        lines = self._about(shelf)["waiting"]
        if not lines or not shelf.link.session:
            return
        text = "Racky: " + (lines[0] if len(lines) == 1 else f"{len(lines)} things happened.\n" + "\n".join(f"- {line}" for line in lines))
        try:
            how = self.parts.bridge.ask("session.tell", {"session": shelf.link.session, "text": text})["how"]
        except Problem as problem:
            self.parts.log.warning("%s was not told: %s", name, problem)
            self._keep(name, state="failed", text=problem.text)
            return
        if how == "waits":
            return self._hold(name)
        with self._lock:
            about = self._about(shelf)
            shelf.write("agent.json", about | {"waiting": about["waiting"][len(lines):], "held": False, "state": "working", "text": "", "stalled": False, "at": self.parts.now()})
        self.parts.watch.changed(name)

    def _hold(self, name: str, *more: str) -> None:
        """O terminal está ocupado. O app diz por quê, e quando ele ficar livre `heard` manda o que espera."""
        with self._lock:
            self._keep(name, waiting=[*self._about(self.parts.store.of(name))["waiting"], *more], held=True)

    def heard(self, session: str, state: Doc) -> None:
        known = {session, state.get("terminal") or session}
        for name in self.parts.store.names():
            shelf = self.parts.store.of(name)
            if shelf.link.session in known:
                self._keep(name, **_state(state), **({} if state["state"] == "idle" else {"stalled": False}))
                if state["state"] == "idle":
                    self._remind(name, self._patience(shelf))
                if state["state"] not in ("asks", "starting") and self._about(shelf)["held"]:
                    self._later(name)
            elif worker := next((one for one in self._about(shelf)["workers"] if one["session"] in known), None):
                self._worked(name, worker, state)

    def _remind(self, name: str, after: float) -> None:
        with self._lock:
            if name not in self._reminds:
                timer = self._reminds[name] = threading.Timer(after, self._unattended, (name,))
                timer.daemon = True
                timer.start()

    def _unattended(self, name: str) -> None:
        """A vez acabou, e o que falta não espera a pessoa. O Codex não acorda quando um subagente termina, e às vezes para no meio. Ele
        pode responder ao recado sem mexer na pasta (mandou alguém conferir), e parar de novo: por isso até três vezes pela mesma coisa."""
        with self._lock:
            self._reminds.pop(name, None)
        if name not in self.parts.store.names():
            return
        shelf = self.parts.store.of(name)
        about, root = self._about(shelf), Path(shelf.link.folder)
        if about["state"] != "idle" or shelf.deployment is not None:
            return
        quiet = self.parts.now() - max(about["at"], about["command"], _touched(root))
        if quiet < (most := self._patience(shelf)) - 1:              # um subagente está mexendo
            return self._remind(name, most - quiet)
        due = self.parts.cli.due(name)
        seen = f"{look.fingerprint(root)} {due}"
        times = about["nudges"] if about["reminded"] == seen else 0
        if due and times >= self.NUDGES:
            self._keep(name, stalled=True)
        elif due:
            self._keep(name, reminded=seen, nudges=times + 1)
            self.tell(name, f"Nothing has moved for a while, and this is not finished. Next: {due}. If a subagent of yours is still working, end your turn: it comes first.")

    def _patience(self, shelf: Shelf) -> float:
        writing = any(stage.name in ("docs", "code") for stage in self.stages(shelf.name).values())
        return self.LEFT if writing else self.NOBODY

    def state(self, name: str) -> Doc | None:
        """A da sessão que constrói; se quem está esperando a pessoa é um trabalhador, a dele, com a sessão certa para o botão abrir."""
        shelf = self.parts.store.of(name)
        about, session = self._about(shelf), shelf.link.session
        asks = next((one for one in about["workers"] if one["state"] == "asks"), None)
        if asks and about["state"] != "asks":
            return {"state": "asks", "text": f"{words.AGENTS[asks['agent']]} is waiting for you", "said": "", "session": asks["session"]}
        return {"state": about["state"] or "idle", "text": about["text"], "said": about["said"], "session": session, "stalled": about["stalled"]} if session or about["state"] else None

    # Um trabalhador de outro agente --------------------------------------------------------------------------------------------------------
    def worker(self, name: str, app: str, *, agent: str, brief: str) -> None:
        shelf = self.parts.store.of(name)
        folder = Path(shelf.link.folder)
        draft, _ = look.folder(folder, name)
        if agent not in AGENTS:
            raise Problem("Say who does it: --with claude or --with codex.")
        if not (folder / "connectors" / app / "connector.json").is_file():
            raise Problem(f"There is no connectors/{words.short(app, 40)}/ yet. Create it first: racky pipeline connector new {words.short(app, 40)}")
        if not brief.strip() or len(brief) > MOST_BRIEF:
            raise Problem(f"The brief is empty or over {words.count(MOST_BRIEF)} letters. Say what to build, what is known and when it is done.")
        going = [one for one in self._about(shelf)["workers"] if one["state"] not in OVER]
        if any(one["app"] == app for one in going):
            raise Problem(f"{words.AGENTS[agent]} is already working on {app}. Racky writes to you when it is done.", 409)
        if len(going) >= MOST_WORKERS:
            raise Problem(f"There are already {len(going)} agents at work here. Start this one when Racky says that another is done.", 409)
        kind = "scraper" if (one := draft.connectors.get(app)) and one.kind == "site" else "connector"
        rules = (TEXTS / "types" / f"racky-pipeline-{kind}.md").read_text("utf-8").split("---", 2)[2].strip()
        born = self.parts.bridge.ask("session.start", {"pipeline": name, "mode": "worker", "folder": shelf.link.folder, "title": f"{name}: {app}",
                                                       "provider": agent,
                                                       "prompt": f"{rules}\n\n{brief.strip()}\n\n{_where(shelf, draft.place)}"})
        if born["state"] == "failed":
            raise Problem(f"{TITLES[agent]} did not start. {born['text']}")
        with self._lock:
            about = self._about(shelf)
            shelf.write("agent.json",
                        about | {"workers": [*(one for one in about["workers"] if one["app"] != app), {"session": born["session"], "app": app, "agent": agent,
                            "state": born["state"], "at": self.parts.now()}]})
        shelf.log("fact", title=f"{TITLES[agent]} is building {app}", text="", tone="ai", node=_user(draft, app))
        self.parts.watch.changed(name)
        early = self.parts.bridge.pushed(f"session/{born['session']}")
        if early and (early["state"] != "idle" or early.get("said")):     # o que ele disse antes de a gente saber que era daqui
            self.heard(born["session"], early)

    def _worked(self, name: str, worker: Doc, state: Doc) -> None:
        """Acabou quando a vez dele termina depois de ele ter trabalhado: uma sessão que está nascendo também diz `idle`."""
        over = state["state"] in ("ended", "failed") or state["state"] == "idle" and worker["state"] not in ("starting", *OVER)
        now = "done" if over and state["state"] == "idle" else state["state"]
        if now == worker["state"] or worker["state"] == "done" and now in ("idle", "ended"):
            return
        shelf = self.parts.store.of(name)
        with self._lock:
            about = self._about(shelf)
            shelf.write("agent.json", about | {"workers": [one | {"state": now, "at": self.parts.now()} if one["session"] == worker["session"] else one
                                                           for one in about["workers"]]})
        if over:
            app, folder = worker["app"], Path(shelf.link.folder)
            proved = any(line["kind"] == "stage" and line["stage"] == "sample test" and line["node"] == app
                         and line["print"] == _print(folder / "connectors" / app) for line in shelf.lines("build.jsonl"))
            result = f"connector try passes for connectors/{app}/ as it is now." if proved else (f"connector try has not passed for connectors/{app}/ as it "
                                                                                                 f"is now.")
            last = f' It said: "{words.short(state["said"], 600)}"' if state.get("said") else ""
            self.tell(name, f"{TITLES[worker['agent']]} {'stopped' if now == 'failed' else 'ended its turn'} on {app}. {result}{last}")
        self.parts.watch.changed(name)

    # Perguntas --------------------------------------------------------------------------------------------------------------------------
    def ask(self, name: str, text: str, options: Sequence[str], node: str) -> str:
        shelf, text = self.parts.store.of(name), words.short(text, 500)
        options = [words.short(one, 120) for one in options if one.strip()]
        if not text:
            raise Problem('Write the question: racky pipeline ask "Which shop is it?"')
        if len(options) == 1 or len(options) > 6 or len(set(options)) < len(options):
            raise Problem('Give 2 to 6 different options with | between them, or none when only the person knows: --options "Yes|No"')
        draft, _ = look.folder(Path(shelf.link.folder), name)
        if node and node not in {one.id for one in draft.nodes}:
            raise Problem(f"There is no node {words.short(node, 40)}. Nodes: {', '.join(one.id for one in draft.nodes) or 'none yet'}.")
        with shelf.turn:
            asked = list(look.questions(shelf.lines("build.jsonl")))
            if same := next((line for line, _ in asked if line["text"] == text), None):   # já respondida também: ninguém pergunta duas vezes
                return same["id"]
            waiting = [line for line, answer in asked if answer is None]
            if len(waiting) >= MOST_OPEN:
                raise Problem(f"{MOST_OPEN} questions are already waiting for the person. Go on with what does not depend on them, or end your turn.", 409)
            files = self.digest(name)
            told = [answer for line, answer in asked if answer is not None and not line["options"] and line.get("files") == files]
            if not options and (len(told) >= MOST_TOLD or len(set(told)) < len(told)):   # a mesma resposta duas vezes: a pessoa não sabe mais que isto
                raise Problem("The person already told you what they know, and nothing in the files changed since. Decide from the data you can read, say what "
                              'you assumed with racky pipeline note "...", and go on. A choice they can make goes with --options.', 409)
            made = shelf.log("question", text=text, options=options, node=node, files=files)["id"]
        self.parts.watch.changed(name)
        return made

    def answer(self, name: str, question: str, text: str) -> None:
        shelf, text = self.parts.store.of(name), words.visible(text).strip()
        if not text:
            raise Problem("Write an answer first.")
        with shelf.turn:
            asked = next(((line, answer) for line, answer in look.questions(shelf.lines("build.jsonl")) if line["id"] == question), None)
            if asked is None:
                raise Problem("This question is not here any more.", 404)
            if asked[1] == text:
                return
            shelf.log("answer", question=question, text=text)
        self.tell(name, _answered(asked[0], text, again=asked[1] is not None))
        self.parts.watch.changed(name)

    # Etapas -----------------------------------------------------------------------------------------------------------------------------
    def proved(self, name: str, node: str, stage: str, text: str = "") -> None:
        """`node`: o id de um nó, ou o nome de um conector, e aí vale para todos que o usam."""
        shelf = self.parts.store.of(name)
        draft, _ = look.folder(Path(shelf.link.folder), name)
        one = next((one for one in draft.nodes if one.id == node), None)
        print_ = self._part(draft, one, stage) if one else _print(Path(shelf.link.folder) / "connectors" / node)
        shelf.log("stage", stage=stage, node=node, print=print_, text=words.short(text, 300), by="")
        self.parts.watch.changed(name)

    def claim(self, name: str, node: str, stage: str, text: str) -> None:
        """O que só o agente sabe: está lendo a documentação, ou não consegue seguir."""
        if stage not in ("docs", "failed"):
            raise Problem(f"Racky sees by itself when a part is {words.short(stage, 30)}. You can only say --stage docs or --stage failed.")
        shelf = self.parts.store.of(name)
        draft, _ = look.folder(Path(shelf.link.folder), name)
        one = next((one for one in draft.nodes if node in (one.id, one.connector)), None)
        if one is None:
            raise Problem(f"Say which part with --app <node>. Nodes: {', '.join(one.id for one in draft.nodes) or 'none yet'}.")
        shelf.log("stage", stage=stage, node=one.id, print=self._part(draft, one, stage), text=words.short(text, 300), by=shelf.link.agent)
        self.parts.watch.changed(name)

    def made(self, name: str, app: str) -> None:
        """O Racky acabou de criar esta pasta: enquanto só mudar o `connector.json`, ninguém começou a escrever o código."""
        shelf = self.parts.store.of(name)
        shelf.log("stage", stage="made", node=app, print=_print(Path(shelf.link.folder) / "connectors" / app, without="connector.json"), text="", by="")
        self.commit(name, f"connectors/{app}")
        self.parts.watch.changed(name)

    def stages(self, name: str) -> dict[str, Stage]:
        shelf = self.parts.store.of(name)
        draft, _ = look.folder(Path(shelf.link.folder), name)
        live = self.parts.changes.live(name) if shelf.deployment else None
        seen, lines = self.parts.watch.seen(name), [line for line in shelf.lines("build.jsonl") if line["kind"] == "stage"]
        missing = {node: one for one in self.parts.signin.missing(name) if one.why not in ("locked", "denied") for node in one.nodes}
        about = self._about(shelf)
        workers = {one["app"]: one["agent"] for one in about["workers"]}
        found = {}
        for node in draft.order():
            stage = self._stage(draft, node, [line for line in lines if line["node"] in (node.id, node.connector)], live, seen.nodes.get(node.id, {}) if seen
                                else {})
            if stage is None and node.id in missing:
                stage = Stage("sign-in", PROGRESS["sign-in"], text=missing[node.id].text)
            elif stage and stage.name in ("docs", "code", "stopped"):
                stage = dataclasses.replace(stage, by=workers.get(node.connector or "", shelf.link.agent))
            if stage:
                found[node.id] = stage
        if any(stage.name in ("docs", "code") for stage in found.values()) and self._stopped(about, Path(shelf.link.folder)):
            stopped = _STOPPED.format(words.AGENTS[shelf.link.agent])
            found = {id: dataclasses.replace(stage, name="stopped", text=stopped) if stage.name in ("docs", "code") else stage for id, stage in found.items()}
        return found

    def _stage(self, draft: Pipeline, node: Node, lines: list[Doc], live: Pipeline | None, seen: Mapping[str, Any]) -> Stage | None:
        """Do mais provado para o menos. None: ninguém começou, ou não há o que construir."""
        def last(stage: str) -> Doc | None:
            return next((line for line in reversed(lines) if line["stage"] == stage and line["print"] == self._part(draft, node, stage)), None)

        running = next((one for one in live.nodes if one.id == node.id), None) if live else None
        arrived = seen.get("real") or seen.get("rows") and seen.get("at")
        comes = (one := draft.connectors.get(node.connector or "")) is not None and one.ours   # a versão no ar guarda uma cópia do que veio com o Racky
        if live and running and arrived and self._part(live, running, "real test", bare=comes) == self._part(draft, node, "real test", bare=comes):
            return Stage("ready", PROGRESS["ready"], at=arrived, done=True)
        for stage in ("real test", "sample test"):
            if line := last(stage):
                # Um passo e um destino só têm o teste com exemplos, e um webhook só recebe dado de verdade depois do sim
                done = stage == "real test" or node.kind != "source" or node.webhook
                return Stage(stage, 1.0 if done else PROGRESS[stage], text=line["text"], at=line["at"], done=done)
        said = max(filter(None, (last("docs"), last("failed"))), key=lambda line: line["at"], default=None)
        if said and said["stage"] == "failed":
            return Stage("stopped", PROGRESS["code"], text=said["text"], at=said["at"])
        if said:
            return Stage("docs", PROGRESS["docs"], text=said["text"], at=said["at"])
        mine = self._part(draft, node, "sample test")
        return Stage("code", PROGRESS["code"]) if mine and not last("made") else None

    def _part(self, pipeline: Pipeline, node: Node, stage: str, *, bare: bool = False) -> str:
        """O resumo do que faz este nó funcionar: a pasta do conector dele, ou a dos passos. "" = nada escrito ainda. O teste de verdade também depende do
        que o nó pede; e o que o Racky criou, só do código. `bare`: só o que o nó pede."""
        connector = pipeline.connectors.get(node.connector or "")
        root = pipeline.folder or Path()
        if node.code:
            file = model.inside(root, node.code)
            folder = file.parent if file and file.is_file() else None
        else:
            folder = connector.folder if connector and connector.folder and not connector.ours and not bare else None
        known = self._known(root)
        key = f"{folder}\0{'made' if stage == 'made' else ''}"
        if folder and key not in known:
            known[key] = _print(folder, without="connector.json" if stage == "made" else "")
        mine = known[key] if folder else ""
        if stage != "real test":
            return mine
        asked = json.dumps([node.connector, node.connection, dict(node.config), sorted(node.tables), {table: dict(one) for table, one in node.add.items()}],
                           sort_keys=True, default=str)
        return hashlib.sha256(f"{mine}\0{asked}".encode()).hexdigest()

    def _known(self, root: Path) -> dict[str, str]:
        """Os resumos desta pasta, até um arquivo dela mudar: a tela pergunta quatro vezes por segundo."""
        print_ = look.fingerprint(root)
        with self._lock:
            known = self._prints.get(root)
            if known is None or known[0] != print_:
                known = self._prints[root] = (print_, {})
            return known[1]

    def _stopped(self, about: Doc, folder: Path) -> bool:
        """Falhou, acabou, ou nem comando, nem arquivo novo, nem notícia dela há dez minutos. Quem espera uma resposta da pessoa não parou."""
        if about["state"] in ("failed", "ended"):
            return True
        if about["state"] == "asks" or any(one["state"] == "asks" for one in about["workers"]):
            return False
        life = max(about["at"], about["command"], _touched(folder))
        return self.parts.now() - life > QUIET

    # O comando --------------------------------------------------------------------------------------------------------------------------
    def news(self, name: str, *, all: bool = False) -> list[str]:
        shelf, since = self.parts.store.of(name), 0.0
        if not all:
            with self._lock:
                about, now = self._about(shelf), self.parts.now()
                since = about["known"]
                shelf.write("agent.json", about | {"command": now, "known": now})
        found = [(line["at"], text) for line in shelf.lines("who.jsonl") if line["at"] > since and line["who"] in ("app", "web") and (text := _did(line))]
        built = [] if all else shelf.lines("build.jsonl")
        asked = {line["id"]: line for line in built if line["kind"] == "question"}
        found += [(line["at"], _answered(asked[line["question"]], line["text"])) for line in built if line["kind"] == "answer" and line["at"] > since
                  and line["question"] in asked]
        return [text for _, text in sorted(found)]

    def digest(self, name: str) -> str:
        return _print(Path(self.parts.store.of(name).link.folder), without="tests")

    # Por dentro -------------------------------------------------------------------------------------------------------------------------
    def _about(self, shelf: Shelf) -> Doc:
        return {"state": "", "text": "", "said": "", "at": 0.0, "command": 0.0, "known": 0.0, "waiting": [], "held": False, "reminded": "", "nudges": 0, "stalled": False, "workers": [], **(shelf.read("agent.json") or {})}

    def _keep(self, name: str, **new: Any) -> None:
        shelf = self.parts.store.of(name)
        with self._lock:
            about = self._about(shelf)
            if all(about[what] == value for what, value in new.items()):
                return
            shelf.write("agent.json", about | new | {"at": self.parts.now()})
        self.parts.watch.changed(name)


OVER = ("done", "failed", "ended")


def first(shelf: Shelf, text: str) -> str:
    """A primeira mensagem, sempre nesta forma (`07`, "De onde começa"). O Codex recebe a habilidade por outro caminho: lá ela começa direto no pedido."""
    draft, _ = look.folder(Path(shelf.link.folder), shelf.name)
    return f"{SKILL + ' ' if shelf.link.agent == 'claude' else ''}{text}\n\n{_where(shelf, draft.place)}"


def _where(shelf: Shelf, place: str) -> str:
    return f"Pipeline: {shelf.name}. Folder: {shelf.link.folder}. Place: {place}."


def _state(doc: Mapping[str, Any]) -> Doc:
    return {"state": doc["state"], "text": doc.get("text") or "", "said": doc.get("said") or ""}


def _answered(question: Doc, text: str, again: bool = False) -> str:
    first_ = " (your first option)" if question["options"] and text == question["options"][0] else ""
    return f'The person {"changed the answer to" if again else "answered"} "{question["text"]}": {text}{first_}'


def _did(line: Doc) -> str:
    """Mexer uma caixa de lugar não interessa ao agente; o resto que ele não conhece também não vira frase nossa."""
    if line["did"] not in DID:
        return ""
    more = [", ".join(value) if isinstance(value, list) else ("on" if value else "off") if isinstance(value, bool) else str(value) for name in _TOLD
            if (value := line.get(name)) not in (None, "")]
    about = f" ({words.short(', '.join(more), 160)})" if more else ""
    return f"The person {DID[line['did']]}{about}."


def _user(draft: Pipeline, app: str) -> str:
    return next((node.id for node in draft.nodes if node.connector == app), "")


def _slug(text: str, most: int = 40) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-").lstrip("0123456789-")[:most].strip("-")


def _files(folder: Path) -> list[Path]:
    """Arquivos de verdade: um link simbólico apontaria para fora."""
    return [file for file in sorted(folder.rglob("*")) if file.is_file() and not file.is_symlink()
            and not any(part.startswith(".") or part == "__pycache__" for part in file.relative_to(folder).parts)]


def _print(folder: Path, without: str = "") -> str:
    found = {}
    for file in _files(folder):
        relative = file.relative_to(folder)
        if relative.parts[0] != without:
            with contextlib.suppress(FileNotFoundError):   # o agente está mexendo na pasta agora
                found[relative.as_posix()] = file.read_bytes()
    return digest(found) if found else ""


def _touched(folder: Path) -> float:
    """A última vez que um arquivo da pasta mudou."""
    latest = 0.0
    for file in _files(folder):
        with contextlib.suppress(FileNotFoundError):
            latest = max(latest, file.stat().st_mtime)
    return latest


def _zone() -> str:
    """O fuso deste Mac, no nome que o `pipeline.json` usa."""
    name = os.path.realpath("/etc/localtime").partition("zoneinfo/")[2]
    return name if name in zoneinfo.available_timezones() else "UTC"


def _git(program: str, work: Path, *args: str) -> str:
    """Sem a configuração, os ganchos nem as chaves de ninguém: o que um agente escreveu na pasta não vira programa."""
    environ = {"PATH": "/usr/bin:/bin", "HOME": str(work), "GIT_DIR": str(work / ".git"), "GIT_WORK_TREE": str(work), "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
               "GIT_OPTIONAL_LOCKS": "0"}
    settings = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "commit.gpgsign=false", "-c", "user.name=Racky", "-c",
                "user.email=racky@localhost")
    return subprocess.run([program, *settings, *args], cwd=work, env=environ, check=True, capture_output=True, text=True, timeout=20,
                          stdin=subprocess.DEVNULL).stdout
