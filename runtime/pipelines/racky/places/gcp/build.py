"""Cria ou atualiza, um comando de cada vez.

Antes do primeiro, refaz o rascunho e confere que ele ainda cabe no que a pessoa aprovou. O que já está certo não roda de novo, e cada coisa
criada é anotada antes e depois: quem para no meio diz o que ficou, e um plano novo continua dali. Nada é desfeito: parado, o que ficou não custa
nada, e é o começo da próxima tentativa. No fim, só diz que deu certo depois que o próprio pipeline respondeu.
"""

from __future__ import annotations

import functools
import re
import secrets
from collections.abc import Mapping
from typing import Any

from racky.engine import swap
from racky.engine.opening import GOODBYE, opening
from racky.http import Client, Unreachable
from racky.model import Pipeline
from racky.places import package, repair
from racky.places.base import CommandFailed, Deployment, NotApproved, Plan, Save, Say, Unfinished
from racky.places.gcp import listing, look, planner, record
from racky.places.gcp.containers import NONCE
from racky.places.gcp.crashes import crashes
from racky.places.gcp.look import KINDS, SHARED, Thing, World
from racky.places.gcp.names import webhook
from racky.places.gcp.planner import Draft
from racky.places.gcp.recipe import APIS, CLOCK, HOME, IMAGES, LAST, RIGHTS, RUN, Act
from racky.places.gcp.session import PATIENCE, Order, Session, reason
from racky.ports import Place, PlaceError, Unavailable

_THERE = re.compile(r"already exists|ALREADY_EXISTS|already own it")
_DOWN = re.compile(r"cannot serve traffic|failed to start")
_NO_FILES = "did not give this container what it needs to start"  # `boot.py`: a permissão ainda não chegou a ele


class Build:
    def __init__(self, session: Session, pipeline: Pipeline, content: dict[str, bytes], plan: Plan, by: str, say: Say, save: Save):
        self._session, self._pipeline, self._content, self._plan, self._by = session, pipeline, content, plan, by
        self._say, self._save = say, save
        self._google = session.google(plan.account)
        self._names: Mapping[str, str] = plan.facts["names"]
        self._at, self._running = session.now(), ""  # o segundo é o SHA-256 do código que trabalha agora
        self._things: dict[Thing, str] = {(one["kind"], one["name"]): one["state"] for one in plan.facts["things"]}
        self._state = "ready" if plan.does == "code" else "creating"  # uma troca de código que falha deixa o pipeline inteiro

    def run(self, sign_ins: Mapping[str, Mapping[str, Any]]) -> Deployment:
        plan = self._plan
        if package.digest(self._content) != plan.code or self._pipeline.name != plan.pipeline:
            raise NotApproved("The code changed after this plan was made. Review it again.")
        draft = planner.again(self._google, self._pipeline, self._content, plan)
        self._session.check(draft.commands())
        self._running = draft.live.code
        self._things |= {thing: "made" for thing in listing.lines(draft.recipe)
                         if thing[0] not in SHARED and draft.world.get(*thing) is not None}
        try:
            self._everything(draft, sign_ins)
        except PlaceError as error:
            raise Unfinished(self._left(draft, error), self._made()) from error
        return self._made()

    def _everything(self, draft: Draft, sign_ins: Mapping[str, Mapping[str, Any]]) -> None:
        recipe, tick, place = draft.recipe, draft.live.tick, self._session.connect(self._made())
        self._save(self._made())
        if draft.off:
            self._say(f"Turning on {listing.words([recipe.apis[name] for name in draft.off], most=len(draft.off))}")
            self._change(recipe.turn_on(draft.off))
            self._patiently(lambda: planner.runs_here(self._google, self._plan.account.id, self._plan.region, draft.off))
        if draft.agent:
            self._say("Asking Google for the account that Pub/Sub uses")
            self._change(recipe.make_agent())
        self._stage(draft, HOME)
        if any(act.stage == RUN and not act.grant for act, _ in draft.acts):
            self._save_boot(place)
        self._save_sign_ins(place, sign_ins)
        self._stage(draft, RIGHTS)
        self._stage(draft, RUN)
        self._publish(place)
        if any(act.stage == CLOCK for act, _ in draft.acts):
            tick = self._tick(place)
            self._stage(draft, CLOCK)
        if not draft.live.paused:
            self._say("Waiting for the clock to wake the pipeline. This takes up to a minute")
            self._wait_for_clock(place, tick)
        self._stage(draft, LAST)
        self._clean(place, draft)
        self._state = "ready"
        self._patiently(lambda: record.write(place.files, self._made()))
        self._patiently(lambda: place.queue.send(opening(self._pipeline, self._names.get("address", ""), self._plan.version)))
        self._save(self._made())

    def _note(self, thing: Thing, state: str) -> None:
        """Antes e depois de cada coisa: se o app fechar no meio, o registro já sabe dela."""
        self._things[thing] = state
        self._save(self._made())

    # Os comandos -------------------------------------------------------------------------------------------------------------------
    def _stage(self, draft: Draft, stage: str) -> None:
        for act, order in draft.acts:
            if act.stage == stage:
                self._say(_doing(act, order))
                if act.grant:
                    self._change(order)
                    continue
                self._note(act.thing, "making")
                (self._start if act.kind == "service" else self._change)(order)
                self._note(act.thing, "made")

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
    def _save_boot(self, place: Place) -> None:
        """O pacote inteiro, por onde os contêineres publicados agora começam sempre. Fica fora de `code/`, onde só as últimas versões ficam."""
        name, data = f"boot/{self._plan.version}.zip", package.pack(self._content)
        self._say("Saving the code")
        self._patiently(lambda: place.files.put(name, data, type="application/zip"))

    def _save_sign_ins(self, place: Place, sign_ins: Mapping[str, Mapping[str, Any]]) -> None:
        """O pipeline troca o token sozinho: publicar de novo não pode pôr o antigo, que ficou no Mac, por cima do dele."""
        for name, value in sign_ins.items():
            if f"secret:{name}" not in self._names:
                continue
            kept = self._patiently(functools.partial(place.secrets.get, name))
            if kept is None or kept != value and _moment(value) >= _moment(kept):
                self._say(f"Saving the sign-in {name}")
                self._patiently(functools.partial(place.secrets.put, name, value))

    def _publish(self, place: Place) -> None:
        """Diz qual código vale e espera o pipeline responder com ele. Se não responde, volta o de antes."""
        before = self._running
        self._point(place, self._content, "published", before or None)
        self._say("Waiting for the pipeline to answer")
        try:
            self._check(place)
        except PlaceError as error:
            if before and before != self._running:
                self._say(f"{reason(error)} Putting the code from before back")
                self._point(place, self._patiently(lambda: record.published(place.files, before)), "The new code did not work", self._running)
            raise

    def _point(self, place: Place, content: dict[str, bytes], why: str, instead_of: str | None) -> None:
        now = self._session.now()
        self._running = self._patiently(lambda: swap.publish(place, content, by=self._by, why=why, now=now, instead_of=instead_of))["sha256"]
        self._things["documents", self._names["base"]] = "made"

    def _clean(self, place: Place, draft: Draft) -> None:
        """O que nenhuma parte usa mais. Uma fonte que saiu ainda tem o endereço no app dela: o motor tira pelo relógio, com o segredo que sairia aqui."""
        until, mark = self._session.now() + 2 * GOODBYE, f"{self._names['base']}_{webhook('')}"
        gone = [name.removeprefix(mark) for kind, name in draft.stale if kind == "secret" and name.startswith(mark)]
        for source in gone if not draft.live.paused else ():
            while "registered" in (self._patiently(functools.partial(place.secrets.get, webhook(source))) or {}) and self._session.now() < until:
                self._session.sleep(5)
            if self._session.now() >= until:
                self._say(f"The app behind {source} may still have the old address. Take it out there.")
        if any(kind == "job" for kind, _ in draft.stale) and f"job:{repair.THINK}" not in self._names:
            self._drop_repairs(place)
        for thing, orders in draft.stale.items():
            self._say(f"Removing the {KINDS[thing[0]].title} {thing[1]}")
            for order in orders:
                self._change(order)
            self._things.pop(thing, None)
            self._save(self._made())

    def _drop_repairs(self, place: Place) -> None:
        """Desligado o conserto, saiu também a regra que apagava estes arquivos. Vem antes dos comandos: quem parar no meio volta aqui."""
        for folder in repair.KEEP_DAYS:
            while some := self._patiently(functools.partial(place.files.list, folder)):
                self._patiently(functools.partial(place.files.delete, [one.key for one in some]))

    # A conferência -----------------------------------------------------------------------------------------------------------------
    def _check(self, place: Place) -> None:
        """Pede uma resposta ao próprio pipeline, pela fila: prova que o código novo abriu lá e que a conta dele alcança tudo o que precisa."""
        began, asked = self._session.now(), list[str]()

        def answer() -> dict[str, Any] | None:
            return next((doc.data for one in asked if (doc := place.state.get("check", one))), None)
        while self._session.now() <= began + PATIENCE:
            # Uma mensagem recusada espera cada vez mais para voltar: outra nova chega antes dela.
            asked.append(secrets.token_hex(8))
            self._patiently(lambda: place.queue.send([{"racky": asked[-1]}]))
            for _ in range(6):
                self._session.sleep(5)
                if said := self._patiently(answer):
                    if said["version"] != self._plan.version:
                        incident = self._patiently(lambda: place.state.get("incident", swap.INCIDENT))
                        raise PlaceError(f"The new code could not be used. {incident.data.get('text', '') if incident else ''}".strip())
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

    def _tick(self, place: Place) -> str:
        """Muda a cada batida do relógio: `meta/health` é o motor que grava."""
        health = place.state.get("meta", "health")
        return health.version if health else ""

    def _wait_for_clock(self, place: Place, before: str) -> None:
        """O relógio pode existir e não conseguir entrar."""
        until = self._session.now() + PATIENCE
        while self._tick(place) == before:
            if self._session.now() > until:
                clock = World(self._google, self._names, {"cloudscheduler"}).get("clock", self._names["clock"]) or {}
                why = (clock.get("status") or {}).get("message", "")
                raise PlaceError(f"The clock did not wake the pipeline in {PATIENCE // 60} minutes.{f' Google wrote: {why}' if why else ''}")
            self._session.sleep(5)

    # Por dentro --------------------------------------------------------------------------------------------------------------------
    def _patiently(self, step: Any) -> Any:
        return self._session.patiently(step, self._say)

    def _made(self) -> Deployment:
        plan = self._plan
        things = tuple({"kind": kind, "name": name, "id": look.path((kind, name), self._names), "state": state}
                       for (kind, name), state in self._things.items())
        return Deployment("gcp", plan.pipeline, plan.account, plan.region, self._running[:12], self._at, self._names.get("address", ""),
                          dict(self._names), self._state, things, self._running)

    def _left(self, draft: Draft, error: PlaceError) -> str:
        """O motivo, o que existe agora e o que dá para fazer."""
        why, before = reason(error), draft.live.code
        try:
            world = World(self._google, self._names, look.turned_on(self._google, self._names["number"], APIS | IMAGES))
            world.look(self._things)
            there = [thing for thing in self._things if world.get(*thing) is not None and not (before and draft.world.get(*thing) is not None)]
        except PlaceError as problem:
            return f"{why} Racky could not see what is in your account now: {problem}"
        found = [f"{listing.PARTS[kind].service} {name.partition('@')[0]}" for kind, name in there]
        if before:
            still = "The code from before is still running." if self._running != self._plan.code else "The new code is already running."
            added = f" Added so far: {', '.join(found)}." if found else ""
            return f"{why} {still}{added} Plan again to go on from here."
        if not found:
            free = " The Google services that were turned on stay on, and they are free." if draft.off else ""
            return f"{why} Nothing was created.{free}"
        return f"{why} In your account now: {', '.join(found)}. Plan again to go on from here, or remove the pipeline."


def _doing(act: Act, order: Order) -> str:
    title = f"{KINDS[act.kind].title} {act.name}"
    if act.grant:
        return f"{'Taking back' if act.leaves else 'Giving'} a permission on the {title}"
    if act.kind == "documents":
        return "Telling Firestore to delete what expired"
    if act.stage == RUN:
        return f"Publishing {act.name}. This can take a minute or two"
    return f"{'Creating' if order == act.make else 'Changing'} the {title}"


def _moment(sign_in: Mapping[str, Any]) -> tuple[float, float]:
    return sign_in.get("signed_in_at") or 0, sign_in.get("renewed_at") or 0
