"""Cria ou atualiza, um comando de cada vez.

Antes do primeiro, refaz o rascunho e confere que ele ainda cabe no que a pessoa aprovou. O que já está certo não roda de novo: quem para no
meio diz o que ficou, e um plano novo continua dali. No fim, só diz que deu certo depois que o próprio pipeline respondeu.
"""

from __future__ import annotations

import functools
import re
import secrets
from collections.abc import Mapping
from typing import Any

from racky.http import Client, Unreachable
from racky.model import Pipeline
from racky.places import package
from racky.places.base import Command, CommandFailed, Deployment, NotApproved, Plan, Say
from racky.places.gcp import budget, listing, look, packages, planner
from racky.places.gcp.containers import NONCE
from racky.places.gcp.crashes import crashes
from racky.places.gcp.look import KINDS, World
from racky.places.gcp.planner import Draft
from racky.places.gcp.recipe import APIS, CLOCK, HOME, IMAGES, RIGHTS, RUN, Act
from racky.places.gcp.session import PATIENCE, Ask, Order, Session, reason
from racky.ports import Place, PlaceError, Unavailable

_THERE = re.compile(r"already exists|ALREADY_EXISTS|already own it")
_DOWN = re.compile(r"cannot serve traffic|failed to start")
_NO_FILES = "did not give this container what it needs to start"  # `boot.py`: a permissão ainda não chegou a ele


class Unfinished(PlaceError):
    """Parou no meio. `deployment` é o que já existe: com ele dá para planejar de novo e continuar, ou apagar. O motivo está em `__cause__`."""

    def __init__(self, message: str, deployment: Deployment):
        super().__init__(message)
        self.deployment = deployment


class Build:
    def __init__(self, session: Session, uv: Command, pipeline: Pipeline, plan: Plan, by: str, say: Say):
        self._session, self._uv, self._pipeline, self._plan, self._by, self._say = session, uv, pipeline, plan, by, say
        self._google = session.google(plan.account)
        self._names: Mapping[str, str] = plan.facts["names"]
        self._running: str = plan.facts["running"]  # a versão que trabalha agora

    def run(self, sign_ins: Mapping[str, Mapping[str, Any]]) -> Deployment:
        plan, old = self._plan, self._plan.facts["old"]
        draft = planner.make(self._google, self._pipeline, plan.account, plan.region, old)
        if draft.recipe.code.version != plan.version:
            raise NotApproved("The code changed after this plan was made. Review it again.")
        self._session.check(draft.commands())
        try:
            self._everything(draft, sign_ins)
        except PlaceError as error:
            raise Unfinished(self._left(draft, error), self._made({**old, **self._names})) from error
        return self._made(self._names)

    def _everything(self, draft: Draft, sign_ins: Mapping[str, Mapping[str, Any]]) -> None:
        recipe, tick = draft.recipe, draft.live.tick
        if draft.off:
            self._say(f"Turning on {listing.words([recipe.apis[name] for name in draft.off], most=len(draft.off))}")
            self._change(recipe.turn_on(draft.off))
            self._patiently(lambda: planner.runs_here(self._google, self._plan.account.id, self._plan.region, draft.off))
        if draft.agent:
            self._say("Asking Google for the account that Pub/Sub uses")
            self._change(recipe.make_agent())
        self._stage(draft, HOME)
        self._save_code(recipe.code.packages)
        self._save_sign_ins(sign_ins)
        self._stage(draft, RIGHTS)
        self._stage(draft, RUN)
        self._point()
        self._say("Waiting for the pipeline to answer")
        self._check()
        if any(act.stage == CLOCK for act, _ in draft.acts):
            tick = self._tick()
            self._stage(draft, CLOCK)
        if not draft.live.paused:
            self._say("Waiting for the clock to wake the pipeline. This takes up to a minute")
            self._wait_for_clock(tick)
        for key, orders in draft.stale.items():
            self._say(f"Removing {self._plan.facts['old'][key]}")
            for order in orders:
                self._change(order)
        if self._plan.facts["limit"]:
            self._limit(Ask(*self._plan.facts["limit"]))

    # Os comandos -------------------------------------------------------------------------------------------------------------------
    def _stage(self, draft: Draft, stage: str) -> None:
        for act, order in draft.acts:
            if act.stage == stage:
                self._say(_doing(act, order))
                (self._start if act.kind == "service" and not act.grant else self._change)(order)

    def _change(self, order: Order) -> None:
        def once() -> None:
            # O Cloud Run ignora uma definição igual à anterior, mesmo que o contêiner não tenha subido: a marca nova faz ele tentar.
            stdin = self._plan.files[order.stdin].replace(NONCE, secrets.token_hex(8)) if order.stdin else ""
            try:
                self._session.change(order, stdin)
            except CommandFailed as error:
                if not _THERE.search(error.said):  # senão uma tentativa anterior tinha dado certo, e só a resposta se perdeu
                    raise
        self._patiently(once)

    def _start(self, order: Order) -> None:
        """Publica um serviço, e o `gcloud` espera ele subir. Se não subiu, quem diz por quê é o que o contêiner escreveu."""
        until = self._session.now() + PATIENCE
        while True:
            since = self._session.now()
            try:
                return self._change(order)
            except CommandFailed as error:
                if not _DOWN.search(error.said):
                    raise
                wrote = self._wrote(since)
                if _NO_FILES not in wrote or self._session.now() > until:
                    raise PlaceError(f"The code did not start in Google Cloud. {f'It wrote: {wrote}' if wrote else reason(error)}") from error
            self._say("The new permissions did not reach the container yet. This is normal right after creating. Trying again")

    def _wrote(self, since: float) -> str:
        """O fim do último erro do nosso código, ou do Cloud Run sobre ele. O log do Google chega alguns segundos depois."""
        found: list[dict[str, Any]] = []
        for wait in (5, 5, 10, 10):
            self._session.sleep(wait)
            found = crashes(self._google, self._names, since)
            if any(one["kind"] for one in found):
                break
        last = next((one for one in found if one["kind"]), found[0] if found else {"text": ""})
        return " ".join(last["text"].strip().rpartition("\n")[2].split())[:400]

    # O que vai dentro --------------------------------------------------------------------------------------------------------------
    def _save_code(self, wanted: str) -> None:
        """O código inteiro, em `code/`: é de lá que o contêiner baixa, e é por ele que se volta a uma versão."""
        files, content = self._place().files, package.files(self._pipeline, "gcp")
        name, data = f"code/{self._plan.version}.zip", package.pack(content)
        if not self._patiently(lambda: files.holds(name, data)):
            self._say("Saving the code")
            self._patiently(lambda: files.put(name, data, type="application/zip"))
        if wanted and not self._patiently(lambda: files.list(wanted, limit=1)):
            self._say("Getting the packages of requirements.txt ready for Linux")
            made = packages.build(content, self._uv)
            self._patiently(lambda: files.put(wanted, made, type="application/zip"))

    def _save_sign_ins(self, sign_ins: Mapping[str, Mapping[str, Any]]) -> None:
        """O pipeline troca o token sozinho: publicar de novo não pode pôr o antigo, que ficou no Mac, por cima do dele."""
        vault = self._place().secrets
        for name, value in sign_ins.items():
            if f"secret:{name}" not in self._names:
                continue
            kept = self._patiently(functools.partial(vault.get, name))
            if kept is None or kept != value and _moment(value) >= _moment(kept):
                self._say(f"Saving the sign-in {name}")
                self._patiently(functools.partial(vault.put, name, value))

    def _point(self) -> None:
        """`meta/code` diz qual código vale. Um conserto que trocou o código sem publicar deixou lá a versão dele."""
        state, version = self._place().state, self._plan.version
        kept = self._patiently(lambda: state.get("meta", "code"))
        if kept is None or kept.data["version"] != version:
            said = {"version": version, "at": self._session.now(), "by": self._by, "why": "published"}
            self._patiently(lambda: state.put("meta", "code", said))
        self._running = version

    # A conferência -----------------------------------------------------------------------------------------------------------------
    def _check(self) -> None:
        """Pede uma resposta ao próprio pipeline, pela fila: prova que o código novo subiu e que a conta dele alcança tudo o que precisa."""
        place, began = self._place(), self._session.now()
        asked: list[str] = []

        def answer() -> dict[str, Any] | None:
            found = (place.state.get("check", one) for one in asked)
            return next((doc.data for doc in found if doc and doc.data["version"] == self._plan.version), None)
        while self._session.now() <= began + PATIENCE:
            # Uma mensagem recusada espera cada vez mais para voltar: outra nova chega antes dela.
            asked.append(secrets.token_hex(8))
            self._patiently(lambda: place.queue.send([{"racky": asked[-1]}]))
            for _ in range(6):
                self._session.sleep(5)
                if said := self._patiently(answer):
                    if said["missing"]:
                        self._say(f"Still without a sign-in: {', '.join(said['missing'])}. What comes from there waits for it.")
                    return self._knock()
        wrote = self._wrote(began)
        raise PlaceError(f"The code is there, but the pipeline did not answer in {PATIENCE // 60} minutes."
                         f"{f' It wrote: {wrote}' if wrote else ''}")

    def _knock(self) -> None:
        """O endereço dos avisos responde, e quem responde é o nosso código: um 404 vazio. O do Google é uma página."""
        if "address" not in self._names:
            return
        address = self._session.addresses.get("receiver", self._names["address"])

        def once() -> None:
            client = Client(timeout=30, tries=1)
            try:
                answer = client.get(f"{address}/", ok=range(600), redirects=0)
            except Unreachable as error:
                raise Unavailable(f"The address for events did not answer: {error.reason}.") from None
            finally:
                client.close()
            if answer.status != 404 or answer.body:
                raise Unavailable(f"The address for events is not open yet: Google answered {answer.status}.")
        self._patiently(once)

    def _tick(self) -> str:
        """Muda a cada batida do relógio: `meta/health` é o motor que grava."""
        health = self._place().state.get("meta", "health")
        return health.version if health else ""

    def _wait_for_clock(self, before: str) -> None:
        """O relógio pode existir e não conseguir entrar."""
        until = self._session.now() + PATIENCE
        while self._tick() == before:
            if self._session.now() > until:
                clock = World(self._google, self._names, {"cloudscheduler"}).get("clock", self._names["clock"]) or {}
                why = (clock.get("status") or {}).get("message", "")
                raise PlaceError(f"The clock did not wake the pipeline in {PATIENCE // 60} minutes.{f' Google wrote: {why}' if why else ''}")
            self._session.sleep(5)

    def _limit(self, ask: Ask) -> None:
        """Sem ele o pipeline funciona do mesmo jeito, com o nosso freio: uma recusa aqui não desfaz o resto."""
        self._say("Setting the spending limit")
        billing, body = self._plan.facts["billing"], self._plan.files[budget.FILE]
        try:
            self._patiently(lambda: budget.apply(self._session, self._google, self._names, billing, ask, body))
        except PlaceError as error:
            self._say(f"The spending limit was not set. {reason(error)} Everything else is done. Plan again to try once more.")

    # Por dentro --------------------------------------------------------------------------------------------------------------------
    def _patiently(self, step: Any) -> Any:
        return self._session.patiently(step, self._say)

    def _place(self) -> Place:
        return self._session.connect(self._made(self._names))

    def _made(self, names: Mapping[str, str]) -> Deployment:
        plan, address = self._plan, names.get("address", "")
        return Deployment("gcp", plan.pipeline, plan.account, plan.region, self._running, self._session.now(), address, dict(names))

    def _left(self, draft: Draft, error: PlaceError) -> str:
        """O motivo, o que existe agora e o que dá para fazer."""
        why, names = reason(error), {**self._plan.facts["old"], **self._names}
        things = {key: listing.thing(names, key) for key in (*listing.lines(draft.recipe), *draft.stale)}
        try:
            world = World(self._google, names, look.turned_on(self._google, names["number"], APIS | IMAGES))
            world.look(things.values())
            found = [f"{listing.PARTS[key.partition(':')[0]].service} {names[key]}" for key, thing in things.items() if world.get(*thing)]
        except PlaceError as problem:
            return f"{why} Racky could not see what is in your account now: {problem}"
        if not found:
            free = " The Google services that were turned on stay on, and they are free." if draft.off else ""
            return f"{why} Nothing was created.{free}"
        still = " The code from before is still running." if self._running not in ("", self._plan.version) else ""
        return f"{why}{still} In your account now: {', '.join(found)}. Plan again to go on from here, or remove the pipeline."


def _doing(act: Act, order: Order) -> str:
    title = f"{KINDS[act.kind].title} {act.name}"
    if act.grant:
        return f"Giving a permission on the {title}"
    if act.kind == "expiry":
        return "Telling Firestore to delete what expired"
    if act.stage == RUN:
        return f"Publishing {act.name}. This can take a minute or two"
    return f"{'Creating' if order == act.make else 'Changing'} the {title}"


def _moment(sign_in: Mapping[str, Any]) -> tuple[float, float]:
    return sign_in.get("signed_in_at") or 0, sign_in.get("renewed_at") or 0
