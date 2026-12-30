"""O que um clique, o comando ou um agente podem fazer com um pipeline: a tabela de `06-servico.md`, "Ações".

Quem pode é conferido AQUI, mesmo que a porta já tenha conferido: o comando `racky pipeline` e as outras peças também chamam. Nada aqui sabe fazer o
trabalho; cada linha confere o que veio, chama a peça certa e responde com uma frase curta. Quem fez o quê fica em `who.jsonl`.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from racky import model
from racky.control import words
from racky.control.gate import Refused, Who
from racky.control.jobs import PATIENCE
from racky.control.look import within
from racky.control.parts import Doc, Parts
from racky.control.server import Problem
from racky.control.store import Change, Planned
from racky.control.views.panel import also
from racky.engine import hold
from racky.engine.core import Engine
from racky.model import Node
from racky.ports import PlaceError

BY_AGENT = "agent"                       # `why` em `meta/paused`: só esta pausa um agente desfaz
CONFIRM = "Confirm on this Mac."
CHANGED = "This changed while it was open. Read it again."
_APP = re.compile(r"[a-z0-9][a-z0-9_-]{0,59}")
_DOES = {"create": "Create", "update": "Change", "replace": "Delete and create again", "delete": "Delete", "keep": "Keep"}
_WHERE = {"mac": "on this Mac"}


@dataclass(frozen=True, slots=True)
class _Act:
    do: Callable[[Actions, str, Doc, Who], Doc | None]
    agent: bool = False                  # aceita também a chave de agente
    keeps: tuple[str, ...] | None = ()   # o que de `args` vai para `who.jsonl`; None = não é coisa de guardar, ou quem faz é que anota


class Actions:
    def __init__(self, parts: Parts):
        self._parts = parts

    def do(self, name: str, id: str, args: Doc, who: Who) -> Doc:
        shelf, act = self._parts.store.of(name), TABLE.get(id)
        if act is None:
            raise Problem("Racky does not know this button. Update Racky and try again.", 404)
        if not (act.agent and who.level == "agent"):
            who.must_be_person()
        try:
            said = act.do(self, name, args if isinstance(args, dict) else {}, who)
        except PlaceError as error:
            raise Problem(str(error), 502) from error
        if act.keeps is not None:
            shelf.who(who.level, id, **self._session(who), **{one: args[one] for one in act.keeps if args.get(one) is not None})
        self._parts.watch.changed(name)
        return {"ok": True, **(said or {})}

    # Corridas -----------------------------------------------------------------------------------------------------------------------------
    def _run(self, name: str, args: Doc, who: Who) -> Doc:
        with self._engine(name) as engine:
            return {"say": f"Run {engine.start_run('person', by=who.level)} started."}

    def _replay(self, name: str, args: Doc, who: Who) -> Doc:
        with self._engine(name) as engine:
            return {"say": f"Run {engine.replay(_whole(args, 'run'))} started, with the same files as run {args['run']}."}

    def _resume(self, name: str, args: Doc, who: Who) -> Doc:
        with self._engine(name) as engine:
            engine.resume(_whole(args, "run"))
        return {"say": f"Run {args['run']} goes on from where it stopped."}

    def _stop(self, name: str, args: Doc, who: Who) -> Doc:
        with self._engine(name) as engine:
            engine.stop(_whole(args, "run"))
        return {"say": f"Run {args['run']} stopped."}

    # Pausa --------------------------------------------------------------------------------------------------------------------------------
    def _pause(self, name: str, args: Doc, who: Who) -> Doc:
        with self._engine(name) as engine:
            if who.person:
                engine.pause(True)
            elif not hold.paused(engine.kit):  # senão a pausa da pessoa viraria uma que o agente desfaz
                hold.pause(engine.kit, BY_AGENT)
        return {"say": "Paused. What arrives waits until you resume."}

    def _unpause(self, name: str, args: Doc, who: Who) -> Doc:
        with self._engine(name) as engine:
            if not who.person and self._why(engine) not in ("", BY_AGENT):
                raise Refused(403, "Only the person can resume this pipeline, in Racky.", "an agent tried to undo a pause that is not its own")
            engine.pause(False)
        return {"say": "Running again."}

    def _allow_today(self, name: str, args: Doc, who: Who) -> Doc:
        with self._engine(name) as engine:
            if self._why(engine) != hold.LIMIT:
                raise Problem("The daily limit is not what stopped this pipeline.", 409)
            engine.pause(False)
        return {"say": "It can use one more daily limit until midnight."}

    # O que espera -------------------------------------------------------------------------------------------------------------------------
    def _release(self, name: str, args: Doc, who: Who) -> Doc:
        with self._engine(name) as engine:
            many = engine.release(_text(args, "incident"))
        return {"say": f"{words.many(many, 'row')} sent again. It can take a minute." if many else "Nothing is waiting here any more."}

    def _discard(self, name: str, args: Doc, who: Who) -> Doc:
        """Jogar fora o que espera; ou, de um campo que o app parou de mandar, dizer que ele pode faltar. `all`: de todos os que sumiram nesta caixa."""
        incident, shelf, seen = _text(args, "incident"), self._parts.store.of(name), self._parts.watch.seen(name)
        about = seen.open.get(incident, {}) if seen else {}
        if about.get("kind") != "shape":
            def throw() -> Doc:
                self._parts.approvals.confirm(who, f"Discard what is waiting in {name}", [
                    f"{words.many(about.get('waiting') or 0, 'row')} {'is' if about.get('waiting') == 1 else 'are'} deleted forever."])
                with self._engine(name) as engine:
                    many = engine.discard(incident, by="The person")
                shelf.who(who.level, "discard", **self._session(who), incident=incident)
                return {"say": f"{words.many(many, 'row')} discarded." if many else "Nothing is waiting here any more."}
            return self._confirmed(name, who, f"discard:{name}:{incident}", throw)
        lost = {id: one for id, one in seen.open.items() if id == incident or args.get("all") is True and one.get("kind") == "shape" and one["node"] == about["node"]}
        names = [words.short(str(one.get("field") or "This field"), 60) for one in lost.values()]
        said = f"{words.listed(names)} can be empty from now on."

        def leave() -> Doc:
            if not about.get("back"):
                self._parts.approvals.confirm(who, f"Change what {name} accepts", [said])
            with self._engine(name) as engine:
                for id in lost:
                    engine.discard(id, by="The person")
            if about.get("back"):
                return {"say": "It stays as it is." if about.get("waiting") == 1 else "They stay as they are."}
            shelf.who(who.level, "empty", **self._session(who), node=about["node"], names=names)
            return {"say": said}
        return self._confirmed(name, who, f"empty:{name}:{incident}:{args.get('all') is True}", leave)

    def _test_event(self, name: str, args: Doc, who: Who) -> Doc:
        look = self._parts.watch.look(name)
        node = _node(look.live, _text(args, "node"))
        if look.place != "mac":  # o código de uma nuvem só roda aqui no arnês: preso, com as amostras, sem rede e sem credencial
            report = self._job(f"test:{name}", who, lambda: self._parts.harness.story(look.live.folder))
            if report is None:
                return {"say": "Still testing. Ask again in a minute."}
            wrong = next((check["text"] for check in report.checks if check["state"] == "bad"), "")
            return {"say": "The example went through every step, on this Mac. Nothing was written." if report.ok else f"The example stopped. {wrong}".strip()}
        folder = look.live.connectors[node.connector or ""].folder
        try:
            sample = {table: json.loads((folder / f"samples/{table}.json").read_text("utf-8")) for table in node.tables}
        except (OSError, ValueError):
            raise Problem(f"There is no example of {node.title} to send.", 409) from None
        with self._engine(name) as engine:
            done = engine.test_event(node.id, sample)
        if done["trouble"]:
            return {"say": words.short(f"The test event stopped. {done['trouble']['title']}", 200)}
        made = sum(len(done["rows"].get(end.id, ())) for end in look.live.of("destination"))
        return {"say": f"The test event made {words.many(made, 'row')}. Nothing was written."}

    # Onde roda, plano e mudança -----------------------------------------------------------------------------------------------------------
    def _choose_place(self, name: str, args: Doc, who: Who) -> None:
        if args.get("place") not in words.PLACES:
            raise Problem("Choose AWS, Google Cloud, Azure or this Mac.")
        self._parts.plans.choose(name, place=args["place"])

    def _choose_account(self, name: str, args: Doc, who: Who) -> None:
        self._parts.plans.choose(name, account=_text(args, "account"), region=_text(args, "region", needed=False))

    def _use_choice(self, name: str, args: Doc, who: Who) -> None:
        if args.get("choice") not in ("today", "claude", "mine"):
            raise Problem("Choose how it runs today, what the agent chose or what you chose.")
        self._parts.plans.use(name, args["choice"])

    def _step(self, name: str, args: Doc, who: Who) -> None:
        self._parts.plans.step(name, _text(args, "node"), _text(args, "runs"), _text(args, "why", 300, needed=not who.person), who)

    def _plan(self, name: str, args: Doc, who: Who) -> Doc:
        return self._planned(name, who, f"plan:{name}:{self._parts.agents.digest(name)}", lambda by: self._parts.plans.make(name, by))

    def _keep_fix(self, name: str, args: Doc, who: Who) -> Doc:
        """O plano desfaria um conserto: o conserto entra na pasta, e o plano é feito de novo com ele."""
        if self._parts.store.of(name).plan(_text(args, "plan")).state != "open":
            raise Problem(CHANGED, 409)
        self._parts.changes.keep(name)
        return self._plan(name, args, who)

    def _remove(self, name: str, args: Doc, who: Who) -> Doc:
        keep, place = args.get("keep_data") is not False, _text(args, "place", needed=False)
        if place and place not in words.PLACES:
            raise Problem("Choose AWS, Google Cloud, Azure or this Mac.")
        shelf = self._parts.store.of(name)
        if who.person and not place and shelf.deployment is None and not shelf.others:
            said = f"Its folder is still in {shelf.link.folder}."

            def forget() -> Doc:
                self._parts.approvals.confirm(who, f"Take {name} off the list", ["It runs nowhere.", said])
                self._parts.plans.forget(name)
                return {"say": f"{name} is off the list. {said}"}
            return self._confirmed(name, who, f"forget:{name}", forget)
        done = self._planned(name, who, f"removal:{name}:{place}:{keep}", lambda by: self._parts.plans.removal(name, by, keep_data=keep, place=place))
        shelf.who(who.level, "remove", **self._session(who), **({"place": place} if place else {}))
        return done

    def _planned(self, name: str, who: Who, key: str, make: Callable[[str], Planned | Change]) -> Doc:
        made = self._job(key, who, lambda: make("person" if who.person else "agent"))
        if made is None:
            return {"say": "Still making the plan. It opens here when it is ready."}
        view, node, tab = ("steps", made.node, "fix") if isinstance(made, Change) else ("where", "", "plan")
        node = node or self._parts.watch.look(name).nodes[0].id
        return {"open": f"panel/{name}/{view}/{node}/{tab}"}

    def _approve_plan(self, name: str, args: Doc, who: Who) -> Doc | None:
        shelf, id, hash = self._parts.store.of(name), _text(args, "plan"), _text(args, "hash")
        planned = shelf.plan(id)
        if planned.plan.hash != hash or planned.state != "open" or shelf.plans[0].id != id:
            raise Problem(CHANGED, 409)
        return self._approved(name, who, {"plan": id}, hash, _of_plan(planned), lambda approval: self._parts.plans.approve(name, id, approval))

    def _approve_change(self, name: str, args: Doc, who: Who) -> Doc | None:
        id, hash = _text(args, "fix"), _text(args, "hash")
        change = self._parts.store.of(name).change(id)
        if change.sha256 != hash or change.state != "ready":
            raise Problem(CHANGED, 409)
        return self._approved(name, who, {"fix": id}, hash, _of_change(name, change), lambda approval: self._parts.changes.approve(name, id, approval))

    def _approved(self, name: str, who: Who, what: Doc, hash: str, told: tuple[str, list[str]], use: Callable[[Any], None]) -> Doc | None:
        """O sim entra no registro antes de valer: apagar um pipeline leva a pasta em que ele seria anotado."""
        read = f"{next(iter(what.values()))}/{hash}"

        def do() -> None:
            approval = self._parts.approvals.take(who, read, *told)
            self._parts.store.of(name).who(who.level, f"{next(iter(what))}.approve", **self._session(who), **what, hash=hash)
            try:
                use(approval)
            except Exception:
                self._parts.approvals.offered(who, read)  # nada começou, e o que ela leu continua na tela
                raise
        return self._confirmed(name, who, f"approve:{name}:{read}", do)

    def _discard_plan(self, name: str, args: Doc, who: Who) -> None:
        self._parts.plans.discard(name, _text(args, "plan"))

    def _discard_change(self, name: str, args: Doc, who: Who) -> None:
        self._parts.changes.discard(name, _text(args, "fix"))

    def _auto_fix(self, name: str, args: Doc, who: Who) -> Doc | None:
        on = args.get("on")
        if not isinstance(on, bool):
            raise Problem("Say if it is on or off.")

        def do() -> None:
            if on:
                self._parts.approvals.confirm(who, f"Let Claude fix {name} without asking", ["Its code will go live before you see it.", "Only when every check passes."])
            self._parts.fix.auto(name, on, who)
            self._parts.store.of(name).who(who.level, "auto_fix", **self._session(who), on=on)
        return self._confirmed(name, who, f"auto_fix:{name}", do)

    def _rollback(self, name: str, args: Doc, who: Who) -> Doc | None:
        number = _whole(args, "version")
        version = next((one for one in self._parts.store.of(name).versions if one.number == number), None)
        if version is None:
            raise Problem(f"There is no version {number}.", 404)

        def do() -> None:
            self._parts.approvals.confirm(who, f"Go back to version {number} of {name}", [version.why])
            self._parts.changes.rollback(name, number, who)
            self._parts.store.of(name).who(who.level, "rollback", **self._session(who), version=number)
        return self._confirmed(name, who, f"rollback:{name}:{number}", do)

    def _confirmed(self, name: str, who: Who, key: str, do: Callable[[], Doc | None]) -> Doc | None:
        """No app o clique basta. Da página, o Mac pergunta e a pessoa tem cinco minutos: o pedido não espera tudo isso, e o resto aparece na tela."""
        if who.level != "web":
            return do()

        def work() -> Doc:
            said = do() or {}
            self._parts.watch.changed(name)
            return said
        said = self._job(key, who, work)
        return {"say": CONFIRM} if said is None else said or None

    # O desenho e os ajustes ---------------------------------------------------------------------------------------------------------------
    def _move(self, name: str, args: Doc, who: Who) -> None:
        x, y = (round(args[one]) if isinstance(args.get(one), (int, float)) and abs(args[one]) < 100_000 else None for one in ("x", "y"))
        node = _node(self._parts.watch.look(name), _text(args, "node"))
        if x is None or y is None:
            raise Problem("Say where it goes.")
        self._parts.store.of(name).move(node.id, x, y)

    def _settings(self, name: str, args: Doc, who: Who) -> Doc:
        node, values = _text(args, "node"), args.get("values")
        if not isinstance(values, dict) or not values:
            raise Problem("Nothing changed.")
        look = self._parts.watch.look(name)
        title = next((words.visible(one.title) for one in look.nodes if one.id == node), "")
        told = [f"{words.sentence(field.rpartition('.')[2].replace('_', ' '))}: "
                f"{value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}" for field, value in values.items()]

        def sure() -> None:
            self._parts.approvals.confirm(who, f"Change the settings of {title + ' in ' if title else ''}{name}", told)

        def do() -> Doc:
            said = self._parts.changes.settings(name, node, values, who, sure) or {}
            self._parts.store.of(name).who(who.level, "settings.save", **self._session(who), node=node, names=sorted(values))
            return {one: said[one] for one in ("say", "open") if one in said}
        asked = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:16]
        return self._confirmed(name, who, f"settings:{name}:{node}:{asked}", do) or {}

    # Com o agente -------------------------------------------------------------------------------------------------------------------------
    def _add(self, name: str, args: Doc, who: Who) -> None:
        look, after = self._parts.watch.look(name), _text(args, "after", needed=False)
        if args.get("idea"):
            idea = _text(args, "idea")
            title = next((one["title"] for one in self._parts.apps.add(name, "step", after, "")["items"] if one["id"] == idea), "")
        else:
            app = _text(args, "app")
            found = model.find_connector(app, look.draft.folder) if _APP.fullmatch(app) else None
            title = found.title if found else ""
        if not title:
            raise Problem("This is not in the list any more. Open it again.", 404)
        self._parts.agents.say(name, f"Add {title}" + (f" after {_node(look, after).title}." if after else "."))

    def _build_connector(self, name: str, args: Doc, who: Who) -> None:
        self._parts.agents.say(name, f"Build a connector for {words.short(_text(args, 'name'), 80)}.")

    def _ask(self, name: str, args: Doc, who: Who) -> None:
        self._parts.agents.say(name, _text(args, "text", 20_000))

    def _trust(self, name: str, args: Doc, who: Who) -> None:
        """O sim da pessoa à pergunta do agente sobre a pasta. Só para uma sessão deste pipeline, que é a que está na tela."""
        session = _text(args, "session")
        now = self._parts.agents.state(name)
        if not now or now["session"] != session or now["state"] != "asks":
            raise Problem("Nobody is asking this any more.", 409)
        self._parts.bridge.ask("session.trust", {"session": session})

    def _question(self, name: str, args: Doc, who: Who) -> None:
        options = args.get("options") or []
        if not isinstance(options, list) or len(options) > 6 or not all(isinstance(one, str) and 0 < len(one) <= 200 for one in options):
            raise Problem("Give up to 6 options, each a short text.")
        self._parts.agents.ask(name, _text(args, "text", 1000), options, _text(args, "node", needed=False))

    def _answer(self, name: str, args: Doc, who: Who) -> None:
        self._parts.agents.answer(name, _text(args, "question"), _text(args, "text", 20_000))

    def _fix(self, name: str, args: Doc, who: Who) -> Doc:
        self._parts.fix.start(name, _text(args, "incident"), "person")
        return {"say": f"{words.AGENTS[self._parts.store.of(name).link.agent]} is on it. You approve the change before it is used."}

    def _open_file(self, name: str, args: Doc, who: Who) -> None:
        """O arquivo da pasta do pipeline, no editor da pessoa. Quem abre é o app: a página e o Swift só dizem qual."""
        path, line = _text(args, "path", 400), args.get("line")
        file = within(Path(self._parts.store.of(name).link.folder), path)
        if file is None or not file.is_file():
            raise Problem(f"{words.middle(path, 80)} is not in the folder of this pipeline any more.", 404)
        self._parts.bridge.ask("open", {"path": str(file), **({"line": line} if isinstance(line, int) and not isinstance(line, bool) and line > 0 else {})})

    def _sign_in(self, name: str, args: Doc, who: Who) -> Doc:
        asked = {one: _text(args, one, needed=False) for one in ("node", "connection", "provider", "place")}
        return {"open": f"sign-in/{self._parts.signin.begin(who, pipeline=name, **asked)}"}

    def _seen(self, name: str, args: Doc, who: Who) -> Doc:
        self._parts.watch.saw(name, _text(args, "id"))
        return {"open": f"panel/{name}/steps/{_text(args, 'node')}/{_text(args, 'tab')}"}

    # Por dentro ---------------------------------------------------------------------------------------------------------------------------
    @contextlib.contextmanager
    def _engine(self, name: str) -> Iterator[Engine]:
        """O motor diz com `ValueError` o que não dá para fazer, numa frase para a pessoa. Depois a tela relê o lugar."""
        try:
            yield self._parts.watch.engine(name)
        except ValueError as error:
            raise Problem(str(error), 409) from None
        self._parts.watch.changed(name, now=True)

    def _why(self, engine: Engine) -> str:
        """Por que está pausado, perguntado ao lugar agora; "" = não está."""
        doc = engine.kit.state.get("meta", "paused")
        return doc.data["why"] if doc and not hold.over(doc.data, engine.now()) else ""

    def _job(self, key: str, who: Who, work: Callable[[], Any]) -> Any:
        """O que `work` devolveu, ou None se ainda não acabou. Um clique novo não recebe o resultado velho de outro; o comando de novo recebe."""
        jobs, old = self._parts.jobs, self._parts.jobs.get(key)
        if who.person and old and old.ended:
            with contextlib.suppress(Exception):
                jobs.take(old)
        job = jobs.do(key, lambda job: work())
        return jobs.take(job) if job.wait(PATIENCE) else None

    def _session(self, who: Who) -> Mapping[str, str]:
        return {"session": who.session} if who.session else {}


TABLE: dict[str, _Act] = {
    "run": _Act(Actions._run, True), "replay": _Act(Actions._replay, True, ("run",)), "resume": _Act(Actions._resume, True, ("run",)), "stop": _Act(Actions._stop, True, ("run",)),
    "pause": _Act(Actions._pause, True), "unpause": _Act(Actions._unpause, True), "allow.today": _Act(Actions._allow_today),
    "test_event": _Act(Actions._test_event, True, ("node",)), "release": _Act(Actions._release, True, ("incident",)), "discard": _Act(Actions._discard, keeps=None),
    "place.choose": _Act(Actions._choose_place, False, ("place",)), "place.account": _Act(Actions._choose_account, False, ("account", "region")),
    "place.use": _Act(Actions._use_choice, False, ("choice",)), "place.step": _Act(Actions._step, True, ("node", "runs")),
    "plan.make": _Act(Actions._plan, True), "remove": _Act(Actions._remove, True, None),
    "plan.approve": _Act(Actions._approve_plan, keeps=None), "plan.discard": _Act(Actions._discard_plan, False, ("plan",)),
    "fix.approve": _Act(Actions._approve_change, keeps=None), "fix.discard": _Act(Actions._discard_change, False, ("fix",)), "fix.keep": _Act(Actions._keep_fix, False, ("plan",)),
    "auto_fix": _Act(Actions._auto_fix, keeps=None), "rollback": _Act(Actions._rollback, keeps=None),
    "move": _Act(Actions._move, keeps=None), "settings.save": _Act(Actions._settings, True, None),
    "add": _Act(Actions._add, False, ("app", "idea", "after")), "connector.build": _Act(Actions._build_connector), "ask": _Act(Actions._ask, keeps=None),
    "session.trust": _Act(Actions._trust),
    "question": _Act(Actions._question, True, ("node",)), "answer": _Act(Actions._answer, False, ("question",)), "fix.start": _Act(Actions._fix, False, ("incident",)),
    "ui.open_file": _Act(Actions._open_file, keeps=None),
    "sign_in": _Act(Actions._sign_in, True, ("provider", "connection", "node")), "notice.seen": _Act(Actions._seen, keeps=None)}


def _text(args: Doc, name: str, most: int = 200, *, needed: bool = True) -> str:
    value = args.get(name)
    if value is None or value == "":
        if needed:
            raise Problem(f'This needs "{name}".')
        return ""
    if not isinstance(value, str) or len(value) > most or not value.strip():
        raise Problem(f'"{name}" has to be a text of up to {words.count(most)} letters.')
    return value


def _whole(args: Doc, name: str) -> int:
    value = args.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise Problem(f"This needs the number of the {name}.")
    return value


def _node(where: Any, id: str) -> Node:
    node = next((node for node in (where.nodes if where else ()) if node.id == id), None)
    if node is None:
        raise Problem("This step is not in the pipeline any more.", 404)
    return node


def _of_plan(planned: Planned) -> tuple[str, list[str]]:
    """O que o Mac mostra antes de um sim que veio da página: tudo que o plano faz, uma linha cada."""
    plan = planned.plan
    where = _WHERE.get(plan.place, f"in {words.PLACES[plan.place]}")
    title = {"create": f"Create {plan.pipeline} {where}", "code": f"Use new code in {plan.pipeline}", "remove": f"Delete {plan.pipeline} {where}"}[plan.does]
    account = [f"Account: {plan.account.name}" + (f", {plan.region}" if plan.region else "")] if plan.place != "mac" else []
    items = sorted(plan.items, key=lambda item: ("replace", "delete").index(item.change) if item.change in ("replace", "delete") else 2)
    return title, [*account, plan.cost, *also(planned), *plan.warnings, *(one["text"] for one in plan.steps), *(f"{_DOES[item.change]} {item.service}: {item.name}" + (", open to the internet" if item.public else "") for item in items)]


def _of_change(name: str, change: Change) -> tuple[str, list[str]]:
    lines = [change.undoes, *(f"New address: {one['host']}" for one in change.hosts), *(f"Changes {one['file']}" for one in change.files),
             *(words.sentence(one) for one in change.auto.split("; ")), change.title, change.why]     # o que o Racky conferiu antes do que o agente escreveu
    return f"Use new code in {name}", [line for line in lines if line]
