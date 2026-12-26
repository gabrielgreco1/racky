"""A vigia: lê o lugar de cada pipeline ligado e guarda o que ele disse por último (`Seen`). Tela nenhuma espera por ela.

Um `_Eye` por pipeline, cada um na própria thread: um lugar lento ou morto não atrasa os outros. Ele lê SÓ a ficha `meta/now`, a cada 2 s com uma tela
do pipeline aberta e a cada 60 s sem; quando o número mudou, lê o resto. No Mac quem o acorda é o `Keeper`. Nada aqui fala com um lugar segurando uma
trava. O que muda vai para quem se importa: as telas, o conserto, o agente, a notificação do Mac.
"""

from __future__ import annotations

import collections
import contextlib
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from racky import model
from racky.control import look, peek, words
from racky.control.look import NO_ANSWER, SIGN_IN, Look, Seen
from racky.control.parts import Doc, Parts, Reader
from racky.control.server import Problem
from racky.control.store import Shelf
from racky.engine.core import Engine
from racky.engine.kit import DAY, day
from racky.places.aws.deploy import AwsDeployer
from racky.places.aws.session import QUIET
from racky.places.azure.deploy import AzureDeployer
from racky.places.azure.sign import AZ
from racky.places.base import Command, Deployer, Deployment, SignInNeeded
from racky.places.gcp.deploy import GcpDeployer
from racky.places.gcp.session import GCLOUD
from racky.places.mac.deploy import MacDeployer
from racky.places.mac.keeper import Keeper
from racky.ports import Place, PlaceError, key_time, newest_first_key

OPEN, SHUT = 2.0, 60.0      # segundos entre uma olhada e outra, com e sem tela
NEAR, FAR = 0.25, 2.0       # o menor espaço entre duas olhadas, quando alguém acorda a vigia
SILENT = 60.0               # segundos sem resposta até a tela dizer
FEED, RUNS, ALL = 50, 30, 1000
LATE = 120.0                # um evento que demorou a andar entra na faixa ATRÁS do mais novo: relê estes segundos
PULSES = 6                  # por segundo; o resto só aparece na contagem
MOVED = 60.0                # segundos: pulso é o que acabou de acontecer
AT_ONCE = 3                 # avisos novos de uma vez; passou disso, uma notificação só com a conta
AGAIN = 60.0                # segundos até tentar de novo trazer um código que não veio
LASTS = 60.0                # segundos parado até chamar a pessoa: quase tudo volta sozinho antes disso


class Watch:
    def __init__(self, parts: Parts):
        self._parts = parts
        self.keeper = Keeper(parts.home.parent, parts.vault, computers=lambda job, wanted: parts.computers.run(job, wanted), changed=self._moved, now=parts.now)
        self._mac = MacDeployer(self.keeper)
        self.places: Mapping[str, Deployer] = {
            "aws": AwsDeployer(self._program("aws", QUIET)), "gcp": GcpDeployer(self._program("gcloud", GCLOUD)),
            "azure": AzureDeployer(self._program("az", AZ)), "mac": self._mac}
        self._eyes: dict[str, _Eye] = {}
        self._engines: dict[tuple[str, str, float], Engine] = {}      # de cada nuvem, por (nome, versão, quando foi criado)
        self._open: frozenset[str] = frozenset()
        self._lock = threading.Lock()

    def _program(self, name: str, env: Mapping[str, str]) -> Command:
        """Em desenvolvimento, só o programa de mentira: sem a pasta deles, nenhum. Assim nenhum teste alcança uma conta de verdade."""
        dev = self._parts.dev
        return Command(str((dev.programs or self._parts.home / "no-programs") / name) if dev.control else name, env=env)

    def open(self) -> None:
        """Volta já. Ligar os pipelines do Mac pode demorar e é por fora; um que não liga não segura os outros."""
        for name in self._parts.store.names():
            try:
                if self._parts.store.of(name).deployment:
                    self.started(name)
            except Problem as error:
                self._parts.log.error("%s is not watched: %s", name, error)
        threading.Thread(target=self._wake, name="racky-wake", daemon=True).start()

    def _wake(self) -> None:
        try:
            for name, why in self._mac.wake().items():
                self._parts.log.error("%s did not turn on: %s", name, why)
        except Exception:
            self._parts.log.exception("The pipelines of this Mac did not turn on")
        for eye in self._all():
            eye.ask()

    def close(self) -> None:
        with self._lock:
            eyes, self._eyes = list(self._eyes.values()), {}
            engines, self._engines = list(self._engines.values()), {}
        for eye in eyes:
            eye.close()
        self._mac.close()
        for engine in engines:
            engine.close()

    # O que se sabe --------------------------------------------------------------------------------------------------------------------------
    def seen(self, name: str) -> Seen | None:
        eye = self._eyes.get(name)
        return eye.seen if eye else None

    def look(self, name: str) -> Look:
        return look.take(self._parts, name)

    def looks(self) -> list[Look]:
        found = []
        for name in self._parts.store.names():
            try:
                found.append(self.look(name))
            except Problem as error:
                if error.status != 404:        # 404: saiu agora mesmo. O resto continua na lista, com o motivo: pode estar rodando e custando
                    found.append(self._broken(name, error))
        return found

    def _broken(self, name: str, error: Problem) -> Look:
        nothing = model.Pipeline(name, "mac", "runs", ())
        return Look(name, self._parts.now(), self._parts.store.of(name).link, nothing, (model.Problem("deployment", error.text),))

    def changed(self, name: str = "", *, now: bool = False) -> None:
        for eye in self._all():
            if eye.name == name and now:
                eye.ask()
            elif not name and eye.seen and eye.seen.problem:   # pode ter sido a pessoa entrando na nuvem
                eye.wake()
        self._parts.screens(name)

    def watching(self, names: frozenset[str]) -> None:
        self._open = names
        for eye in self._all():
            eye.show(eye.name in names)

    def saw(self, name: str, notice: str) -> None:
        if eye := self._eyes.get(name):
            eye.saw(notice)
            self._parts.screens(name)

    # Mexer ----------------------------------------------------------------------------------------------------------------------------------
    def place(self, name: str) -> Place:
        deployment = self._made(name)
        try:
            return self.places[deployment.place].connect(deployment)
        except SignInNeeded as error:
            button = {"id": "sign_in", "label": f"Sign in to {words.PLACES[deployment.place]}", "style": "primary", "args": {"provider": deployment.place}}
            raise Problem(str(error), 409, button) from None
        except PlaceError as error:
            raise Problem(str(error), 502) from error

    def engine(self, name: str) -> Engine:
        deployment = self._made(name)
        if deployment.place == "mac":
            if local := self.keeper.get(name):
                return local.engine
            raise Problem(self._why_not(deployment) or f"{name} is still turning on. Try again in a moment.", 409)
        key = name, deployment.version, deployment.at
        with self._lock:
            if known := self._engines.get(key):
                return known
        place, pipeline = self.place(name), self._parts.changes.live(name)
        if pipeline is None:
            self._parts.changes.running(name)      # traz a cópia daqui
            pipeline = self._parts.changes.live(name)
        if pipeline is None:
            raise Problem(f"Racky could not read what is running in {words.PLACES[deployment.place]}. Try again.", 502)
        engine = Engine(place, pipeline, _Elsewhere(), self._parts.now)
        with self._lock:                           # o de uma versão antiga fica até o pipeline sair: alguém pode estar no meio de um pedido
            kept = self._engines.setdefault(key, engine)
        if kept is not engine:                     # outro clique fez o mesmo ao mesmo tempo
            engine.close()
        return kept

    def reader(self, name: str) -> Reader:
        from racky.control import reader
        return reader.Reader(self._parts, name)

    def _made(self, name: str) -> Deployment:
        deployment = self._parts.store.of(name).deployment
        if deployment is None:
            raise Problem(f"{name} is not running yet. Make a plan first.", 409)
        return deployment

    def started(self, name: str) -> None:
        with self._lock:
            eye = self._eyes.get(name)
            if eye is None:
                eye = self._eyes[name] = _Eye(self._parts, self, name)
                eye.show(name in self._open)
        eye.start()
        self._parts.screens(name)

    def stopped(self, name: str) -> None:
        with self._lock:
            eye, engines = self._eyes.pop(name, None), [self._engines.pop(key) for key in list(self._engines) if key[0] == name]
        if eye:
            eye.close(keep=False)
        for engine in engines:
            engine.close()
        self._parts.screens(name)

    # Por dentro -----------------------------------------------------------------------------------------------------------------------------
    def _all(self) -> list[_Eye]:
        with self._lock:
            return list(self._eyes.values())

    def _moved(self, name: str) -> None:
        """O `Keeper`, de dentro de uma thread dele: só avisa."""
        if eye := self._eyes.get(name):
            eye.wake()

    def _why_not(self, deployment: Deployment) -> str:
        """Por que um pipeline deste Mac não anda agora; "" = anda, ou ainda está ligando."""
        if local := self.keeper.get(deployment.pipeline):
            return local.problem or ""
        return next((crash["text"] for crash in self._mac.crashes(deployment, 0.0)), "")


class _Elsewhere:
    """O `Code` de um motor que mexe daqui num pipeline de nuvem: escreve no estado e na fila de lá, e nunca roda código dele."""

    def run(self, job: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        raise PlaceError("The code of this pipeline only runs in its own cloud.")


class _Eye:
    """Quem olha UM pipeline. `seen` é trocado inteiro: quem lê não espera por nada."""

    def __init__(self, parts: Parts, watch: Watch, name: str):
        self.name, self._parts, self._watch = name, parts, watch
        self.seen: Seen | None = self._kept()
        self._open = self._whole = self._here = False         # há tela aberta; relê tudo na próxima; é do Mac, e o `Keeper` avisa
        self._news, self._over = threading.Event(), threading.Event()
        self._lock = threading.Lock()                         # só para trocar `seen` e `notices.json`: nunca com a rede no meio
        self._thread: threading.Thread | None = None
        self._pool: ThreadPoolExecutor | None = None          # as leituras de uma nuvem vão juntas: em fila seriam segundos
        self._place: tuple[Deployment, Place] | None = None
        self._peeked = -1                                     # o `meta/now` de quando as primeiras linhas foram lidas
        self._day = ""                                        # o dia da última leitura inteira; "" = nenhuma ainda nesta vida
        self._silent = self._app = self._absorb = 0.0         # desde quando não responde; último `meta/app`; quando tentar trazer o código de novo
        self._bring = 0.0                                     # quando buscar de novo o que chega ao endereço de antes de uma mudança
        self._pulses: collections.deque[float] = collections.deque(maxlen=PULSES)
        kept = parts.store.of(name).read("notices.json")
        # `told`: o que o app já notificou, None = nunca foi lido. `seen`: o que a pessoa já abriu. `called`: para o que ela já foi chamada, e continua parado
        self._marks: dict[str, Any] = {"told": None, "seen": [], "called": [], **(kept if isinstance(kept, dict) else {})}
        self._since: dict[str, float] = {}                    # o que está parado e só ela resolve → desde quando
        self._checked = 0.0                                   # a última vez que isso foi olhado

    # A vida dela ----------------------------------------------------------------------------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._live, name=f"racky-watch-{self.name}", daemon=True)
                self._thread.start()
        self.ask()

    def close(self, *, keep: bool = True) -> None:
        """Guarda a última foto de uma nuvem: amanhã o login pode estar vencido, e a tela diz o que viu por último."""
        self._over.set()
        self._news.set()
        if self._thread:
            self._thread.join(0.5)                            # no meio da rede ela não para, e ninguém espera por ela
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)
        if keep and self.seen and self._place:
            with contextlib.suppress(Problem, OSError, TypeError, ValueError):
                self._parts.store.of(self.name).write("seen.json", asdict(self.seen))

    def _kept(self) -> Seen | None:
        shelf = self._parts.store.of(self.name)
        kept, deployment = shelf.read("seen.json"), shelf.deployment
        if not isinstance(kept, dict) or deployment is None or deployment.place == "mac":
            return None
        try:
            return Seen(**{name: tuple(value) if isinstance(value, list) else value for name, value in kept.items()})
        except TypeError:                                     # de outra versão do Racky
            return None

    def wake(self) -> None:
        self._news.set()

    def ask(self) -> None:
        """Relê tudo, mesmo que o número não tenha andado."""
        self._whole = True
        self._news.set()

    def show(self, on: bool) -> None:
        self._open, before = on, self._open
        if on and not before:
            self._news.set()

    def _live(self) -> None:
        while not self._over.is_set():
            began = time.monotonic()
            self._news.clear()
            try:
                self.look()
            except Exception:
                if not self._over.is_set():                   # fechando, o banco pode sumir no meio da leitura
                    self._parts.log.exception("%s could not be read", self.name)
            self._news.wait(self.rest())
            gap = NEAR if self._open or self._whole else FAR
            self._over.wait(max(0.0, began + gap - time.monotonic()))

    def rest(self) -> float:
        """Sem login não adianta insistir: cada tentativa roda o programa da nuvem. Quem entra acorda a vigia."""
        signed_out = self.seen is not None and self.seen.problem == SIGN_IN
        return OPEN if self._open and not self._here and not signed_out else SHUT

    # Uma olhada -----------------------------------------------------------------------------------------------------------------------------
    def look(self) -> None:
        try:
            shelf = self._parts.store.of(self.name)
        except Problem:                                       # saiu da casa agora mesmo
            return
        deployment = shelf.deployment
        if deployment is None or deployment.state == "removing":   # ler agora abriria de novo o que está sendo apagado
            return
        before, first, self._here = self.seen, not self._day, deployment.place == "mac"
        new = self._mac(deployment) if self._here else self._cloud(deployment)
        if new is None or self._over.is_set():
            return
        with self._lock:
            self.seen = new = replace(new, notices=tuple(one for one in new.notices if one["key"] not in self._marks["seen"]))
        if not new.problem:
            self._safely(self._bring_code, shelf, new)
            self._safely(self._notify, shelf, new)
            self._safely(self._call, shelf)
            if shelf.others and self._parts.now() >= self._bring:
                came = self._safely(self._parts.plans.late, self.name)
                self._bring = self._parts.now() + (AGAIN if came else AGAIN * 10)     # sem login no lugar antigo, insistir só roda o programa dele
        if before and not first and replace(before, at=new.at) == new:
            return
        self._parts.screens(self.name)
        if not new.problem:
            if before and not first:
                self._pulse(before, new)
            self._safely(self._first_data, shelf, new)
            self._safely(self._parts.fix.notice, self.name, new)

    def _safely(self, do: Callable[..., object], *args: Any) -> bool:
        """O que uma peça não conseguiu fazer com a notícia não impede as outras de saber. Devolve se deu certo."""
        try:
            do(*args)
            return True
        except (Problem, PlaceError) as error:
            self._parts.log.info("%s: %s", self.name, error)
        except Exception:
            self._parts.log.exception("%s: a change could not be used", self.name)
        return False

    def _mac(self, deployment: Deployment) -> Seen:
        try:
            place = self._watch.places["mac"].connect(deployment)     # a cada vez: o de antes pode ter sido fechado
            return replace(self._read(place), stopped=self._watch._why_not(deployment))
        except PlaceError as error:
            return replace(self.seen or Seen(self._parts.now()), stopped=str(error))

    def _cloud(self, deployment: Deployment) -> Seen | None:
        """None = nada para dizer ainda."""
        now = self._parts.now()
        try:
            if deployment.state == "ready" and (self._place is None or self._place[0] != deployment):
                self._place = deployment, self._watch.places[deployment.place].connect(deployment)
            if self._place is None:                           # ainda sendo criado
                return None
            place = self._place[1]                            # no meio de uma mudança, o que já se lia continua valendo
            if now - self._app >= SHUT:
                self._app = now
                with contextlib.suppress(PlaceError):         # sem isto ele só fica sem saber que o app está aberto; quem fala do lugar é a leitura
                    place.state.put("meta", "app", {"at": now})
            new = self._read(place)
        except PlaceError as error:
            self._place = None                                # a ligação pode ser o problema
            self._silent = self._silent or now
            out = isinstance(error, SignInNeeded)
            if not out and now - self._silent <= SILENT:
                return self.seen
            self._parts.log.info("%s: no answer: %s", self.name, type(error).__name__)
            return replace(self.seen or Seen(deployment.at if out else self._silent), problem=SIGN_IN if out else NO_ANSWER)
        self._silent = 0.0
        return new

    def _read(self, place: Place) -> Seen:
        """A ficha `meta/now` primeiro: o que mudar no meio desta leitura aparece na próxima."""
        state, now, old = place.state, self._parts.now(), self.seen
        whole, self._whole = self._whole, False
        try:
            count, today = (_data(state, "meta", "now") or {}).get("n", 0), day(now, self._zone())
            if old and not whole and count == old.count and today == self._day:
                return self._peek(place, replace(old, at=now, problem="", stopped=""))
            seen = self._peek(place, self._everything(place, count, today, now, old))
        except BaseException:
            self._whole = whole or self._whole
            raise
        self._day = today
        return seen

    def _everything(self, place: Place, count: int, today: str, now: float, old: Seen | None) -> Seen:
        state = place.state
        since = f"{newest_first_key(key_time(old.feed[0]['key']) - LATE, 'z')}" if old and old.feed else None
        code, paused, auto_fix, nodes, day_, total, into, feed, runs, incidents, sign_ins, fixes, notices, waiting = self._together(place, [
            lambda: _data(state, "meta", "code"), lambda: _data(state, "meta", "paused"), lambda: _data(state, "meta", "auto_fix"), lambda: _all(state, "node"),
            lambda: _data(state, "count", f"day:{today}"), lambda: _data(state, "count", "total"),
            lambda: _all(state, "count", after="dest:", until="dest:" + "z" * 40),
            lambda: _list(state, "feed", FEED, since), lambda: _list(state, "run", RUNS),
            lambda: _all(state, "incident"), lambda: _all(state, "sign-in"), lambda: _all(state, "fix"),
            lambda: _list(state, "notice", FEED), lambda: place.queue.depth().waiting])
        if paused:                                            # tudo que chega sai da fila e fica guardado; o que sobra nela são perguntas marcadas
            waiting = sum(one["message"]["t"] in ("event", "rows") for one in _all(state, "held:paused").values())
        if old and incidents != old.incidents and any(one.get("state") == "held" for one in old.feed):
            feed = _list(state, "feed", FEED)                 # o que esperava andou: é o mesmo evento da faixa, que muda de estado
        known = {one["key"]: one for one in (*(old.feed if old else ()), *feed)}
        live = self._parts.changes.live(self.name)
        # O de uma caixa que saiu do pipeline não tem mais quem conserte nem onde aparecer. O que ela segurava fica lá, para o caso de ela voltar
        here = {"", *(node.id for node in live.nodes)} if live else None
        return Seen(now, count=count, code=code or {}, paused=paused, auto_fix=auto_fix, nodes=nodes, today=day_ or {}, total=total or {},
                    into={id.removeprefix("dest:"): one for id, one in into.items()}, feed=tuple(known[key] for key in sorted(known)[:FEED]), runs=tuple(runs),
                    incidents={id: one for id, one in incidents.items()
                               if (here is None or one.get("node", "") in here) and (one.get("state") == "open" or one.get("last", 0) > now - 7 * DAY)},
                    sign_ins=sign_ins, fixes=fixes, notices=tuple(notices), waiting=waiting,
                    peeks=old.peeks if old else {})

    def _peek(self, place: Place, seen: Seen) -> Seen:
        """As primeiras linhas de cada parte: arquivos, e por isso só com uma tela deste pipeline aberta. Uma que não abre não leva a leitura junto."""
        if not self._open or self._peeked == seen.count:
            return seen
        asks = peek.asks(place, self._watch.reader(self.name), seen)

        def one(ask: Callable[[], Doc]) -> Doc | None:
            try:
                return ask()
            except Exception as error:                        # um arquivo que já saiu, ou que veio torto de fora
                self._parts.log.info("%s: a row could not be shown: %s", self.name, type(error).__name__)
                return None
        got = zip(asks, self._together(place, [lambda ask=ask: one(ask) for ask in asks.values()]), strict=True)
        self._peeked = seen.count
        return replace(seen, peeks={**seen.peeks, **{id: found for id, found in got if found}})

    def _together(self, place: Place, asks: Sequence[Callable[[], Any]]) -> list[Any]:
        if place.name == "mac":
            return [ask() for ask in asks]
        self._pool = self._pool or ThreadPoolExecutor(6, "racky-read")
        return list(self._pool.map(lambda ask: ask(), asks))

    def _zone(self) -> str:
        """O dia dos contadores é o do pipeline que está no ar."""
        live = self._parts.changes.live(self.name)
        return live.zone if live else look.folder(Path(self._parts.store.of(self.name).link.folder), self.name)[0].zone

    # O que a mudança causa ------------------------------------------------------------------------------------------------------------------
    def _bring_code(self, shelf: Shelf, new: Seen) -> None:
        """O que roda não é o que está no histórico daqui: um conserto feito na nuvem, ou algo que o serviço não chegou a anotar."""
        versions = shelf.versions
        if not new.code.get("sha256") or versions and versions[-1].sha256 == new.code["sha256"] or self._parts.now() < self._absorb:
            return
        self._absorb = self._parts.now() + AGAIN
        self._parts.changes.absorb(self.name, new.code)

    def _first_data(self, shelf: Shelf, new: Seen) -> None:
        """A parte que recebeu dado de verdade pela primeira vez está pronta. Uma vez cada, também se o Racky fechou no meio."""
        arrived = [id for id, node in new.nodes.items() if node.get("real") or node.get("rows") and node.get("at")]
        if arrived:
            told = {line["node"] for line in shelf.lines("build.jsonl") if line["kind"] == "stage" and line["stage"] == "ready"}
            live = self._parts.changes.live(self.name)
            fresh = [node.id for node in (live.order() if live else ()) if node.id in arrived and node.id not in told]
            for id in fresh:
                self._parts.agents.proved(self.name, id, "ready")
            if fresh:
                self._parts.agents.tell(self.name, f"The first real data went through {words.listed(fresh, 12)}.")

    def _pulse(self, before: Seen, new: Seen) -> None:
        """No máximo 6 por segundo, os mais novos; o resto só entra na conta. Um evento de teste não é um evento que chegou."""
        now, known = self._parts.now(), {one["key"] for one in before.feed}
        fresh = [one for one in new.feed if one["key"] not in known and one["at"] > now - MOVED and not one.get("test")]
        while self._pulses and self._pulses[0] <= now - 1:
            self._pulses.popleft()
        shown = fresh[:PULSES - len(self._pulses)]
        for left, one in reversed(list(enumerate(shown))):
            self._pulses.append(now)
            self._parts.hub.pulse(f"pulse/{self.name}", {"source": one["source"], **words.event(one, max(0, new.today.get("events", 0) - left), self._zone())})

    # Avisos ---------------------------------------------------------------------------------------------------------------------------------
    def saw(self, notice: str) -> None:
        with self._lock:
            if self.seen is None or all(one["key"] != notice for one in self.seen.notices):
                return
            self._marks |= {"seen": [*self._marks["seen"], notice][-ALL:]}
            self._parts.store.of(self.name).write("notices.json", self._marks)
            self.seen = replace(self.seen, notices=tuple(one for one in self.seen.notices if one["key"] != notice))

    def _notify(self, shelf: Shelf, new: Seen) -> None:
        """Uma vez cada, também de uma partida para outra. Sem app, espera por ele. O que já estava lá na primeira leitura de todas é passado."""
        with self._lock:
            told = self._marks["told"]
            fresh = [one for one in new.notices if told is not None and one["key"] not in told]
            if told is not None and (not fresh or not self._parts.bridge.on):
                return
            self._marks |= {"told": [*(told or ()), *(one["key"] for one in fresh or new.notices)][-ALL:]}
            shelf.write("notices.json", self._marks)          # antes de mandar: melhor perder uma notificação que repetir. O aviso segue em Needs You
        said = [(words.short(str(one.get("text") or one.get("title") or ""), 200), f"notice:{one['key']}") for one in fresh]
        for text, about in said[::-1] if len(said) <= AT_ONCE else [(f"{len(said)} new alerts. The last one: {said[0][0]}", said[0][1])]:
            self._tell(text, about)

    def _call(self, shelf: Shelf) -> None:
        """O que parou e só a pessoa resolve: uma notificação, quando já dura. O que se resolveu sai da lista, e se parar de novo ela é chamada de novo."""
        from racky.control.views import home
        now = self._parts.now()
        if now < self._checked + LASTS / 6:                   # com uma tela aberta são quatro olhadas por segundo
            return
        self._checked, calls = now, home.calls(self._watch.look(self.name))
        with self._lock:
            self._since = {id: self._since.get(id, now) for id in calls}
            left = [id for id in self._marks["called"] if id in calls]
            fresh = [id for id in calls if id not in left and now >= self._since[id] + LASTS] if self._parts.bridge.on else []
            if fresh or left != self._marks["called"]:
                self._marks |= {"called": [*left, *fresh]}
                shelf.write("notices.json", self._marks)
        for id in fresh if len(fresh) <= AT_ONCE else ():
            self._tell(calls[id], id)
        if len(fresh) > AT_ONCE:
            self._tell(f"{len(fresh)} things need you. The first one: {calls[fresh[0]]}", fresh[0])

    def _tell(self, text: str, about: str) -> None:
        """`about`: o pedido de Needs You de que se fala. O clique abre a mesma caixa que o botão dele."""
        from racky.control.views import home
        topic = home.topic(self._watch.look(self.name), about)
        self._parts.bridge.ask("notify", {"title": self.name, "text": words.short(text, 300), "open": topic})


def _data(state: Any, part: str, key: str) -> Doc | None:
    doc = state.get(part, key)
    return doc.data if doc else None


def _all(state: Any, part: str, *, after: str = "", until: str | None = None) -> dict[str, Doc]:
    return {doc.key: doc.data for doc in state.list(part, after=after, until=until, limit=ALL)}


def _list(state: Any, part: str, limit: int, until: str | None = None) -> list[Doc]:
    """O mais novo primeiro, cada um com a chave dele."""
    return [{**doc.data, "key": doc.key} for doc in state.list(part, until=until, limit=limit)]
