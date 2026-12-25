"""O serviço inteiro: monta as peças, sabe quem responde cada pedido e refaz as telas abertas.

`assemble` junta as peças de verdade; `Service` é o que `server.py` chama. Uma peça que não abre não derruba as outras: a pessoa sempre consegue abrir
o app e ler por quê.

As telas: uma thread só, que dorme quando não há nenhuma aberta. Quem muda algo marca (`parts.screens`, pela vigia); ela refaz só os documentos que
alguém está olhando e manda só os que ficaram diferentes. O que pode esperar um lugar (painel, dados) é refeito por fora, para não segurar os outros.
"""

from __future__ import annotations

import collections
import hashlib
import importlib
import json
import logging
import threading
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from racky.control import look, words
from racky.control.gate import Who
from racky.control.jobs import Jobs
from racky.control.parts import PIECES, Dev, Doc, Parts
from racky.control.server import Problem
from racky.control.store import Store
from racky.control.views import shapes
from racky.ports import PlaceError

GAP = 0.25          # segundos entre uma volta e outra: 4 por segundo, e a última mudança sempre sai
FOLDER = 1.0        # segundos entre uma olhada e outra na pasta de quem está na tela
MINUTE = 60.0       # "3 min ago" anda sozinho
PAGES = 1000        # documentos de que se lembra o `rev`
MIRRORED = ("pulse", "chat", "sessions", "computers")   # quem publica estes é outro, e já com `rev`
SLOW = ("panel", "data")                                 # podem perguntar a um lugar
OF_A_PIPELINE = ("pipeline", "agent", "panel", "pulse", "pipelines")
MODULES = {"bridge": "Bridge", "vault": "Vault", "watch": "Watch", "approvals": "Approvals", "plans": "Plans", "changes": "Changes", "harness": "Harness",
           "computers": "Computers", "fix": "Fix", "agents": "Agents", "signin": "SignIns", "connections": "Connections", "chat": "Chat", "apps": "Apps",
           "actions": "Actions", "cli": "Cli"}
BROKE = "Something in Racky stopped. The details are in service.log."


def assemble(home: Path, work: Path, *, version: str = "", dev: Dev = Dev(), log: logging.Logger | None = None,
             made: Mapping[str, Any] | None = None) -> Service:
    """`home` = $RACKY_HOME/pipelines. `made`: peças já prontas, no lugar das de verdade; só os testes usam."""
    parts = Parts(home, Store(home), work, jobs=Jobs(done=lambda job: parts.watch.changed()), dev=dev, version=version,
                  log=log or logging.getLogger("racky.control"))
    for name, kind in MODULES.items():
        setattr(parts, name, made[name] if made and name in made else getattr(importlib.import_module(f"racky.control.{name}"), kind)(parts))
    return Service(parts)


class _Page:
    """Um documento com a pergunta dele. `turn`: montar e numerar é um de cada vez, senão um retrato antigo sairia com o número mais novo."""

    def __init__(self) -> None:
        self.turn = threading.Lock()
        self.rev, self.print, self.sent = 0, "", 0


class Service:
    def __init__(self, parts: Parts):
        self.parts, self.hub, self.version = parts, parts.hub, parts.version
        self.problems: dict[str, str] = {}                    # peça que não abriu → a frase dela
        self._pages: collections.OrderedDict[tuple[str, str], _Page] = collections.OrderedDict()
        self._marks: set[str] = set()                         # pipelines que mudaram; "" = tudo
        self._busy: dict[str, bool] = {}                      # tópico lento sendo refeito → mudou de novo no meio
        self._lock = threading.Lock()
        self._news, self._over = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._live, name="racky-screens", daemon=True)
        parts.screens = self._mark

    @property
    def bridge(self) -> Any:
        return self.parts.bridge

    # Abrir e fechar -------------------------------------------------------------------------------------------------------------------------
    def open(self) -> None:
        for name in PIECES:
            opens = getattr(getattr(self.parts, name), "open", None)
            if opens:
                try:
                    opens()
                except Exception as error:
                    self.parts.log.exception("%s did not open", name)
                    self.problems[name] = words.short(str(error), 200) if isinstance(error, (Problem, PlaceError)) else BROKE
        self._thread.start()

    def close(self) -> None:
        """Na ordem contrária: quem abriu por último ainda usa os de antes."""
        self._over.set()
        self._news.set()
        for name in reversed(PIECES):
            closes = getattr(getattr(self.parts, name), "close", None)
            if closes:
                try:
                    closes()
                except Exception:
                    self.parts.log.exception("%s did not close", name)

    # O que `server.py` chama ----------------------------------------------------------------------------------------------------------------
    def document(self, topic: str, query: Mapping[str, str], who: Who) -> Doc | None:
        self._news.set()                                      # uma tela pode ter acabado de abrir
        try:
            return self._numbered(topic, query)[0]
        except Problem as error:
            if error.status == 404:
                return None
            raise
        except PlaceError as error:
            raise Problem(str(error), 502) from error

    def post(self, path: list[str], body: Doc, who: Who) -> Doc:
        try:
            return self._post(path, body, who)
        except PlaceError as error:
            raise Problem(str(error), 502) from error

    def _post(self, path: list[str], body: Doc, who: Who) -> Doc:
        """`06-servico.md`, "Pedidos". Quem pode já foi conferido na porta, e cada peça confere de novo o que é só da pessoa."""
        parts = self.parts
        match path:
            case ["pipelines"]:
                asked = {one: _text(body, one) for one in ("ask", "place", "client", "name", "agent")}
                return {"ok": True, "name": parts.agents.new(**{**asked, "agent": asked["agent"] or "claude"}, who=who)}
            case ["pipelines", name, "actions"]:
                return parts.actions.do(name, _text(body, "id"), _object(body, "args"), who)
            case ["connections", "actions"]:
                return parts.connections.do(_text(body, "id"), _object(body, "args"), who)
            case ["sign-ins", id]:
                return parts.signin.step(id, body, who)
            case ["chat", id]:
                return parts.chat.send(id, _text(body, "text"))
            case ["chat", id, "stop"]:
                return parts.chat.stop(id)
            case ["cli"]:
                args = body.get("args")
                if not isinstance(args, list) or not all(isinstance(one, str) for one in args):
                    raise Problem("Send the arguments as a list of texts.")
                return parts.cli.run(args, _text(body, "cwd"), _text(body, "terminal"), who)
        raise Problem("There is nothing here.", 404)

    def logo(self, name: str, dark: bool) -> bytes | None:
        return self.parts.apps.logo(name.removeprefix("@"), dark)

    def picture(self, computer: str) -> tuple[str, bytes] | None:
        return self.parts.chat.picture(computer)

    def offered(self, who: Who, hash: str) -> None:
        self.parts.approvals.offered(who, hash)

    # Documentos -----------------------------------------------------------------------------------------------------------------------------
    def _numbered(self, topic: str, query: Mapping[str, str]) -> tuple[Doc | None, _Page]:
        """O documento de agora com o `rev` dele: igual ao de antes, o mesmo número; diferente, um maior. O número é a hora: nem uma partida nova volta."""
        key = topic, json.dumps(sorted(query.items()))
        with self._lock:
            page = self._pages.setdefault(key, _Page())
            self._pages.move_to_end(key)
            while len(self._pages) > PAGES:
                self._pages.popitem(last=False)
        with page.turn:
            doc = self._answer(topic, query)
            if doc is None or topic.split("/")[0] in MIRRORED or "rev" not in shapes.DOCUMENTS[shapes.of_topic(topic)]:
                return doc, page
            print_ = hashlib.sha256(json.dumps(doc, sort_keys=True, default=str).encode("utf-8", "replace")).hexdigest()
            if print_ != page.print:
                page.rev, page.print = max(page.rev + 1, int(self.parts.now() * 1000)), print_
            return {**doc, "rev": page.rev}, page

    def _answer(self, topic: str, query: Mapping[str, str]) -> Doc | None:
        """De um tópico para quem o responde. A tela é uma conta pura sobre a foto; o resto é de uma peça."""
        parts = self.parts
        match topic.split("/"):
            case ["home"]:
                from racky.control.views import home
                doc = home.document(parts.watch.looks(), parts.bridge.pushed("status"))
                return {**doc, "needs": [*self._broken(), *doc["needs"]]}
            case ["pipeline", name, ("steps" | "where") as view]:
                from racky.control.views import pipeline
                return pipeline.document(parts.watch.look(name), view)
            case ["agent", name]:
                from racky.control.views import agent
                return agent.document(parts.watch.look(name))
            case ["panel", name, ("steps" | "where") as view, node, tab]:
                from racky.control.views import panel
                return panel.document(parts, parts.watch.look(name), view, node, tab, query)
            case ["pipelines", name, "build"]:
                from racky.control.views import build
                return build.document(parts.watch.look(name))
            case ["pipelines", name, "add"]:
                return parts.apps.add(name, query.get("kind") or "source", query.get("after", ""), query.get("q", ""))
            case ["data"]:
                from racky.control.views import data
                return data.document(parts, parts.watch.looks(), query)
            case ["library"]:
                return parts.apps.library()
            case ["new"]:
                return parts.apps.new()
            case ["connections"]:
                return parts.connections.document()
            case ["sign-in", id]:
                return parts.signin.document(id)
            case ["sessions"] | ["computers"] | ["chat", _]:
                return parts.chat.document(topic, query)
        return None

    def _broken(self) -> Iterator[Doc]:
        """As partes do Racky que não abriram, no lugar em que a pessoa olha primeiro."""
        for name, text in self.problems.items():
            yield {"id": f"racky:{name}", "pipeline": None, "title": "Part of Racky did not start", "text": f"{text} Quit and reopen Racky.", "tone": "bad",
                   "action": {"id": "ui.open", "label": "Connections", "style": "outline", "args": {"topic": "connections"}}}

    # As telas abertas -----------------------------------------------------------------------------------------------------------------------
    def _mark(self, name: str) -> None:
        """Sem tela aberta não acorda ninguém: a que abrir depois já nasce certa."""
        if self.hub.watched():
            with self._lock:
                self._marks.add(name)
            self._news.set()

    def _topics(self) -> tuple[list[str], frozenset[str]]:
        watched = self.hub.watched()
        return sorted(topic for topic in watched if topic.split("/")[0] not in MIRRORED), frozenset(filter(None, map(_pipeline, watched)))

    def _live(self) -> None:
        names: frozenset[str] = frozenset()
        folders: dict[str, str] = {}
        looked = minute = time.monotonic()
        while not self._over.is_set():
            topics, now_open = self._topics()
            if now_open != names:
                names = now_open
                self.parts.watch.watching(names)
            self._news.wait(FOLDER if topics or names else None)
            self._news.clear()
            if self._over.is_set():
                return
            now = time.monotonic()
            try:
                if now - looked >= FOLDER:
                    looked = now
                    seen = {name: self._folder(name) for name in names}
                    for name in [name for name, print_ in seen.items() if folders.get(name, print_) != print_]:
                        self.parts.watch.changed(name)
                    folders = seen
                if now - minute >= MINUTE:
                    minute = now
                    self._mark("")
                self._repaint()
            except Exception:
                self.parts.log.exception("The open screens were not refreshed")
            self._over.wait(GAP)

    def _folder(self, name: str) -> str:
        try:
            return look.fingerprint(Path(self.parts.store.of(name).link.folder))
        except Problem:                                       # a tela ficou aberta e o pipeline já saiu
            return ""

    def _repaint(self) -> None:
        with self._lock:
            marks, self._marks = self._marks, set()
        if not marks:
            return
        for topic in self._topics()[0]:
            if "" in marks or _pipeline(topic) in marks or not _pipeline(topic):
                self._aside(topic) if topic.split("/")[0] in SLOW else self._publish(topic)

    def _aside(self, topic: str) -> None:
        """Uma thread por painel que está sendo refeito. Mudou no meio: refaz de novo quando acabar."""
        with self._lock:
            running = topic in self._busy
            self._busy[topic] = running
        if not running:
            threading.Thread(target=self._slowly, args=(topic,), name="racky-panel", daemon=True).start()

    def _slowly(self, topic: str) -> None:
        while True:
            self._publish(topic)
            self._over.wait(GAP)
            with self._lock:
                if not self._busy[topic] or self._over.is_set():
                    del self._busy[topic]
                    return
                self._busy[topic] = False

    def _publish(self, topic: str) -> None:
        """O que não deu para refazer agora fica como está na tela: quem mostra que um lugar calou é o próprio documento."""
        try:
            doc, page = self._numbered(topic, {})
        except (Problem, PlaceError) as error:
            if isinstance(error, Problem) and error.status == 404:
                return self.hub.gone(topic)
            return self.parts.log.info("%s was not refreshed: %s", topic, error)
        except Exception:
            return self.parts.log.exception("%s was not refreshed", topic)
        if doc is None:
            self.hub.gone(topic)
        elif page.sent != page.rev:
            page.sent = page.rev
            self.hub.publish(topic, doc)


def _pipeline(topic: str) -> str:
    """De que pipeline é este tópico; "" = de todos."""
    first, *rest = topic.split("/")
    return rest[0] if first in OF_A_PIPELINE and rest else ""


def _text(body: Doc, name: str) -> str:
    value = body.get(name)
    if value is not None and not isinstance(value, str):
        raise Problem(f'"{name}" has to be a text.')
    return value or ""


def _object(body: Doc, name: str) -> Doc:
    value = body.get(name)
    if value is not None and not isinstance(value, dict):
        raise Problem(f'"{name}" has to be an object.')
    return value or {}
