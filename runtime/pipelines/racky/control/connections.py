"""O que já está ligado (`connections.json`, sem nenhum segredo) e a tela Connections.

A tela nunca espera: o que uma nuvem respondeu por último fica aqui, é perguntado de novo num `Job` e chega por `watch.changed`.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from racky import model
from racky.connect import oauth
from racky.control import words
from racky.control.gate import Who
from racky.control.jobs import Job
from racky.control.parts import Doc, Parts
from racky.control.server import Problem
from racky.control.store import save
from racky.control.views import connections as view
from racky.control.views.connections import WAITING, App, Cloud
from racky.places.base import SignInNeeded, Thing
from racky.places.mac.ports import Secrets
from racky.ports import PlaceError

FRESH = 60.0       # segundos que vale o que uma nuvem respondeu
TOOLS = {"aws": ("aws login", "https://aws.amazon.com/cli/"), "gcp": ("gcloud auth login", "https://cloud.google.com/sdk/docs/install"),
         "azure": ("az login", "https://learn.microsoft.com/cli/azure/install-azure-cli")}


class Connections:
    def __init__(self, parts: Parts):
        self.parts = parts
        self._lock = threading.RLock()
        self._known: dict[str, Doc] | None = None
        self._answers: dict[str, tuple[Any, float]] = {}      # o que se perguntou lá fora → (a resposta, quando se perguntou)

    # O arquivo ----------------------------------------------------------------------------------------------------------------------
    def saved(self) -> list[Doc]:
        with self._lock:
            return [{"id": id, **about} for id, about in self._all().items()]

    def save(self, id: str, about: Doc) -> None:
        with self._lock:
            self._write({**self._all(), id: {name: value for name, value in about.items() if name != "id"}})

    def _drop(self, id: str) -> None:
        with self._lock:
            self._write({name: about for name, about in self._all().items() if name != id})

    def _all(self) -> dict[str, Doc]:
        if self._known is None:
            try:
                self._known = json.loads((self.parts.home / "connections.json").read_text("utf-8"))
            except FileNotFoundError:
                self._known = {}
        return self._known

    def _write(self, new: dict[str, Doc]) -> None:
        save(self.parts.home / "connections.json", json.dumps(new, ensure_ascii=False, indent=1).encode())
        self._known = new

    # A tela -------------------------------------------------------------------------------------------------------------------------
    def document(self) -> Doc:
        saved = self.saved()
        apps = library()
        known = {connector.app for connector in apps}
        shown = [one for one in saved if one["kind"] != "new" or one["app"] not in known]     # abriu a folha e desistiu: volta a ser "Add"
        status = self.parts.bridge.pushed("status")
        gate = self.parts.gate
        uses = {one["id"]: self._uses(one["id"]) for one in saved}
        stopped = {connection for name in self.parts.store.names() if (seen := self.parts.watch.seen(name)) for connection in seen.sign_ins}
        agents, pages = status["agents"] if status else None, len(gate.sessions()) if gate else 0
        return view.document(shown, self._clouds(), _to_add(saved, apps), agents, uses, stopped, pages)

    def _uses(self, id: str) -> list[str]:
        """Os pipelines desta casa que a pessoa deixou usar esta conexão: são os que param sem ela."""
        given = {one["pipeline"] for one in self._of(id)["for"]}
        return [name for name in self.parts.store.names() if name in given]

    def _of(self, id: str) -> Doc:
        with self._lock:
            about = self._all().get(id)
        if about is None:
            raise Problem("This account is not connected any more.", 404)
        return about

    # As nuvens ----------------------------------------------------------------------------------------------------------------------
    def fresh(self, place: str) -> None:
        """A pessoa acabou de entrar nesta nuvem."""
        with self._lock:
            for what in (place, f"{place}/found", "running"):
                self._answers[what] = (self._answers.get(what, (None, 0.0))[0], float("-inf"))
        self.parts.watch.changed()

    def _clouds(self) -> list[Cloud]:
        found = []
        for place, (command, link) in TOOLS.items():
            state, text = self._ask(place, lambda place=place: self._signed_in(place), ("asking", ""))
            found.append(Cloud(place, command, link, state, text, things=self._things(place) if state == "in" else ()))
        ready = [one.place for one in found if one.state == "in"]
        busy = [running.place for name in self.parts.store.names() if (running := self.parts.store.of(name).deployment)]
        chosen = max(ready, key=busy.count, default="")       # a que mais roda; empate: a primeira em que a pessoa entrou
        running = self._ask("running", lambda: tuple(self.parts.plans.adoptable()), ()) if ready else ()
        return [replace(one, selected=one.place == chosen, running=tuple(each for each in running if each.place == one.place)) for one in found]

    def _things(self, place: str) -> tuple[Thing, ...]:
        return self._ask(f"{place}/found", lambda: tuple(self.parts.plans.found(place)), ())

    def _signed_in(self, place: str) -> tuple[str, str]:
        try:
            return ("in", "") if self.parts.plans.accounts(place) else ("out", "")
        except SignInNeeded:
            return "out", ""
        except PlaceError as error:
            return ("install", "") if "not installed" in str(error) else ("problem", words.short(str(error), 160))

    def _ask(self, what: str, ask: Callable[[], Any], before: Any) -> Any:
        """O que já se sabe, na hora. Passou do prazo, pergunta de novo por fora; só o que mudou refaz a tela."""
        now = self.parts.now()
        with self._lock:
            known, at = self._answers.get(what, (None, float("-inf")))
            if now - at < FRESH:
                return before if known is None else known
            self._answers[what] = (known, now)

        def run(job: Job) -> None:
            try:
                new = ask()
            except (Problem, PlaceError) as error:     # a conta não deixa listar: a tela fica com o que já tinha
                self.parts.log.info("connections: %s did not answer: %s", what, type(error).__name__)
                return
            with self._lock:
                old, at = self._answers[what]
                self._answers[what] = (new, at)
            if new != old:
                self.parts.watch.changed()

        self.parts.jobs.do(f"connections/{what}/{now}", run)
        return before if known is None else known

    # Os botões ----------------------------------------------------------------------------------------------------------------------
    def do(self, id: str, args: Doc, who: Who) -> Doc:
        given = {name: str(value) for name, value in args.items()}
        if id == "sign_in":
            app = given.get("provider") or given.get("id", "")
            opened = self.parts.signin.begin(who, provider=app, **{name: given.get(name, "") for name in ("pipeline", "node", "connection", "place")})
            return {"ok": True, "open": f"sign-in/{opened}"} if opened else {"ok": True}
        who.must_be_person()
        if id == "connection.use":
            return self._use(given.get("id", ""), who)
        if id == "connection.remove":
            return self._work(f"connection.remove/{given.get('connection', '')}", lambda job: self._leave(given.get("connection", ""), who))
        if id == "pipeline.adopt":
            place, account, name = (given.get(one, "") for one in ("place", "account", "pipeline"))
            return self._work(f"adopt/{place}/{account}/{name}", lambda job: self._adopt(place, account, name)) | {"open": name}
        if id == "pages.close" and self.parts.gate:
            for page in self.parts.gate.sessions():
                self.parts.gate.close(str(page["id"]))
            self.parts.watch.changed()
            return {"ok": True}
        raise Problem("This button is from an older screen. Look again.", 409)

    def _work(self, key: str, work: Callable[[Job], Any]) -> Doc:
        """Fala com a nuvem, então pode passar do tempo de um pedido: aí segue por fora, e a tela muda quando acabar."""
        job = self.parts.jobs.do(key, work)
        if job.wait():
            self.parts.jobs.take(job)
        return {"ok": True}

    def _adopt(self, place: str, account: str, name: str) -> None:
        self.parts.plans.adopt(place, account, name)
        self.fresh(place)

    def _use(self, id: str, who: Who) -> Doc:
        """Uma coisa que a conta da nuvem já tem: o endereço vem sozinho, e só o que é senha a pessoa digita."""
        known = [(place, thing) for place in TOOLS for thing in self._things(place) if thing.connector and view.thing_id(thing) == id]
        if not known:
            raise Problem("Racky does not see this in your account any more. Look again.", 404)
        place, thing = known[0]
        saved = self.saved()
        about = next((one for one in saved if one.get("found") == id), None)
        name = about["id"] if about else _name(thing.title, {one["id"] for one in saved})
        connector = next((one for one in library() if one.app == thing.connector), None)
        if about is None or about["kind"] in WAITING:
            self.save(name, {
                "provider": connector.auth.get("provider", thing.connector) if connector else thing.connector, "title": thing.text,
                "kind": "cloud" if connector and connector.optional else "new", "app": thing.connector,
                "account": next((one.person for one in self.parts.plans.accounts(place)), ""), "scopes": [], "at": self.parts.now(),
                "fields": {key: str(value) for key, value in thing.config.items()}, "copies": True, "for": [], "places": [], "found": id,
                "apps": {thing.connector: {
                    "title": connector.title if connector else thing.text, "mark": {"logo": thing.logo}, "ours": connector is not None}}})
        self.parts.watch.changed()
        if connector and not connector.optional:
            return {"ok": True, "open": f"sign-in/{self.parts.signin.begin(who, connection=name)}"}
        return {"ok": True}

    def _leave(self, id: str, who: Who) -> None:
        """Sai do cofre e de cada nuvem que tem uma cópia. Uma que não responde fica escrita na tela, com o botão de tentar de novo."""
        about = self._of(id)
        account = f" ({about['account']})" if about.get("account") else ""
        self.parts.approvals.confirm(who, f"Sign out of {about['title']}{account}", [view.leaving(self._uses(id))])
        left, why = [], ""
        for one in about["places"]:
            running = self.parts.store.of(one["pipeline"]).deployment if one["pipeline"] in self.parts.store.names() else None
            if running is None or running.place != one["place"]:
                continue     # o pipeline saiu de lá, e as credenciais dele com ele
            try:
                self.parts.watch.place(one["pipeline"]).secrets.put(id, _gone(about, self.parts.now()))
            except (Problem, PlaceError) as error:
                left, why = [*left, one], why or str(error)
        if about["kind"] not in WAITING:
            self._forget(id)
        if left:
            self.save(id, {**about, "places": left, "left": sorted({one["place"] for one in left})})
        else:
            self._drop(id)
        for name in {one["pipeline"] for one in about["for"]}:
            self.parts.watch.changed(name, now=True)
        self.parts.watch.changed()
        if left:
            raise Problem(f"Signed out on this Mac, but {words.listed(sorted({words.PLACES[one['place']] for one in left}))} still has a copy. {why}", 409)

    def _forget(self, id: str) -> None:
        """Com a vez na mão: um token renovado no mesmo instante faria a conexão voltar."""
        with Secrets(self.parts.vault, self.parts.home / "locks").turn(id) as mine:
            if not mine:
                raise Problem("A pipeline is using this sign-in right now. Try again in a minute.", 409)
            self.parts.vault.delete(id)


def library() -> list[model.Connector]:
    """Os conectores do Racky que têm login."""
    found = [model.find_connector(folder.name, None) for folder in sorted(model.LIBRARY.iterdir()) if (folder / "connector.json").is_file()]
    return [one for one in found if one and one.auth]


def _to_add(saved: list[Doc], apps: list[model.Connector]) -> list[App]:
    """Os que ainda não têm conta. Banco tem o botão dele, e um servidor MCP qualquer só faz sentido dentro de um pipeline."""
    have = {app for one in saved if one["kind"] not in WAITING for app in one["apps"]}
    return [App(one.app, one.title, {"logo": one.logo}, oauth.entry(one.auth["provider"])["title"]) for one in apps
            if one.auth.get("provider") not in (None, "mcp", "postgres") and one.app not in have]


def _name(title: str, taken: set[str]) -> str:
    """`shop-prod`, ou `shop-prod-2` se já houver: no formato de `connection` em `pipeline.json`."""
    base = "".join(one if one in "abcdefghijklmnopqrstuvwxyz0123456789._-" else "-" for one in title.lower()).strip("._-")[:50] or "found"
    return next(name for name in (base, *(f"{base}-{n}" for n in range(2, 1000))) if name not in taken)


def _gone(about: Doc, now: float) -> Doc:
    """O que fica no lugar da cópia: `Secrets` só sabe trocar um documento, então o novo não tem nada dentro e não serve a ninguém."""
    empty = dict.fromkeys(("account", "access_token", "refresh_token", "client_id", "client_secret", "webhook_secret"), "")
    return {"provider": about["provider"], "kind": about["kind"], **empty, "scopes": [], "fields": {}, "for": [], "cookies": [], "expires_at": None,
            "signed_in_at": now}
