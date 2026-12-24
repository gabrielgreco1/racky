"""O que é do app e a página espelha: as sessões, os computadores e a conversa de cada agente (`06-servico.md`, "ChatDoc").

O app empurra e responde; aqui só se arruma para a tela. O texto de um agente é dado: a ponte já escreveu por extenso o que não se vê e cortou o
que é grande demais, e quem entende Markdown é o cliente. Nada disto fica no disco.
"""

from __future__ import annotations

import contextlib
import os
import re
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from racky.control import words
from racky.control.parts import Doc, Parts
from racky.control.server import Problem

CLOSED, GONE = {"text": "Racky is closed", "tone": "neutral"}, {"text": "Not available", "tone": "neutral"}
ASKS = {"sessions": "chat.list", "computers": "computers.list"}
LAST = 40                  # falas na coluna do agente
MOST_SAID = 4_000          # letras de cada uma ali, e do que uma ferramenta respondeu
MOST_SENT = 20_000         # letras de uma mensagem da pessoa
MOST_TEXT = 20_000
MOST_PICTURE = 20_000_000  # bytes
MOST_SHOWN = 100           # documentos de que se guarda o `rev`
# O que o serviço põe em volta do pedido da pessoa na primeira mensagem (`07-agentes.md`, "De onde começa")
_SKILL = "/racky-pipelines:racky-pipelines "
_ABOUT = re.compile(r"\n\nPipeline: [a-z0-9-]+\. Folder: [^\n]+\. Place: [^\n]+\.\s*\Z")
_CURSOR = re.compile(r"[!-~]{1,200}")
_OURS = "Racky: "          # um recado do serviço, que o terminal mostra como se a pessoa tivesse escrito


class Chat:
    def __init__(self, parts: Parts):
        self._parts = parts
        self._turn = threading.Lock()
        self._shown: dict[str, tuple[int, Doc]] = {}

    def document(self, topic: str, query: Mapping[str, str]) -> Doc | None:
        if topic.startswith("chat/") and (before := query.get("before")):
            if not _CURSOR.fullmatch(before):
                raise Problem("There is nothing here.", 404)
            session = topic.partition("/")[2]
            return {"rev": 1, **_chat(session, self._asked("chat.read", {"session": session, "before": before}), "", self._parts.now())}
        return self._show(topic, publish=False)

    def heard(self, topic: str, doc: Doc) -> None:
        if topic in self._parts.hub.watched():
            self._show(topic, publish=True)
        if topic.startswith("chat/") and (name := self._pipeline(topic.partition("/")[2])):
            self._parts.watch.changed(name)                 # a coluna do agente mostra as últimas falas

    def talk(self, session: str) -> list[Doc]:
        found: list[Doc] = []
        for message in reversed((self._parts.bridge.pushed(f"chat/{session}") or {"messages": ()})["messages"]):
            role, text = _role(message)
            if text and role in ("user", "assistant"):
                found.append({"id": message["id"], "who": "user" if role == "user" else "agent", "text": _cut(text), "at": message["at"]})
            if len(found) == LAST:
                break
        return found[::-1]

    def send(self, session: str, text: str) -> Doc:
        if not isinstance(text, str) or not text.strip():
            raise Problem("Write something first.")
        if len(text) > MOST_SENT:
            raise Problem(f"That is over {words.count(MOST_SENT)} characters. Save it as a file and tell the agent where it is.", 413)
        self._parts.bridge.ask("chat.send", {"session": session, "text": text})
        return {"ok": True}

    def stop(self, session: str) -> Doc:
        self._parts.bridge.ask("chat.stop", {"session": session})
        return {"ok": True}

    def picture(self, computer: str) -> tuple[str, bytes] | None:
        folder = self._parts.home / "tmp"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = _taken(folder / self._parts.bridge.ask("computers.picture", {"id": computer})["file"])
        kind = "image/png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg" if data.startswith(b"\xff\xd8\xff") else ""
        return (kind, data) if kind else None

    # --------------------------------------------------------------------------------------------------------------------------------------
    def _show(self, topic: str, *, publish: bool) -> Doc:
        doc, off = self._have(topic)                        # pode esperar pelo app: fora da trava
        with self._turn:                                    # quem sai por último leva o mais novo
            doc = self._parts.bridge.pushed(topic) or doc
            page = _sessions(doc, off) if topic == "sessions" else _computers(doc, off) if topic == "computers" else _chat(topic.partition("/")[2], doc, off, self._parts.now())
            rev, last = self._shown.pop(topic, (0, None))
            if last != page:                                # cresce também depois que o serviço liga de novo
                rev = max(rev + 1, int(self._parts.now() * 1000))
            self._shown[topic] = rev, page
            if len(self._shown) > MOST_SHOWN:
                del self._shown[next(iter(self._shown))]
            page = {"rev": rev, **page}
            if publish:
                self._parts.hub.publish(topic, page)
        return page

    def _have(self, topic: str) -> tuple[Doc | None, str]:
        """O documento do app, e por que ele não vale agora. Um fluxo aberto não pode cair por isto: a falta vira frase na tela."""
        doc = self._parts.bridge.pushed(topic)
        if not self._parts.bridge.on:
            return doc, words.OPEN_RACKY
        try:
            return doc or (self._asked(ASKS[topic]) if topic in ASKS else self._asked("chat.read", {"session": topic.partition("/")[2]})), ""
        except Problem as no:
            return None, no.text

    def _asked(self, op: str, args: Mapping[str, Any] | None = None) -> Doc:
        return words.tidy(self._parts.bridge.ask(op, args), MOST_TEXT)

    def _pipeline(self, session: str) -> str:
        for name in self._parts.store.names():
            with contextlib.suppress(Problem):              # apagado neste instante
                if self._parts.store.of(name).link.session == session:
                    return name
        return ""


# As telas, contas puras ---------------------------------------------------------------------------------------------------------------------
def _sessions(doc: Doc | None, off: str) -> Doc:
    rows = _closed(doc["rows"], off) if doc else []
    empty = {"title": "No sessions yet", "text": "Start one in Racky, or create a pipeline.", "action": {"id": "ui.new", "label": "New pipeline", "style": "primary", "icon": "plus"}}
    return _page("Sessions", "Every agent running on this Mac. Write here or in Racky, it is the same conversation.", rows, off, empty) | {"rows": rows}


def _computers(doc: Doc | None, off: str) -> Doc:
    items = _closed(doc["items"], off) if doc else []
    empty = {"title": "No computers yet", "text": "One appears when an agent needs to open a website.", "action": None}
    return _page("Computers", "Each agent that opens a website gets its own computer.", items, off, empty) | {"items": items}


def _page(title: str, text: str, there: list[Doc], off: str, empty: Doc) -> Doc:
    return {"title": title, "text": text if there else "", "off": off or None, "empty": None if there or off else empty}


def _closed(rows: list[Doc], off: str) -> list[Doc]:
    """Sem o app, o que cada um estava fazendo já não se sabe."""
    return [row | {"state": CLOSED} for row in rows] if off else rows


def _chat(session: str, doc: Doc | None, off: str, now: float) -> Doc:
    if doc is None:
        doc = {"title": "Session", "mark": {"icon": "terminal"}, "messages": [], "ask": {"placeholder": ""}}
    messages = [_message(message, now) for message in doc["messages"]]
    if doc.get("screen") and not messages:
        messages = [{"id": "screen", "role": "tool", "text": None, "tool": {"name": "Terminal", "title": "What the terminal shows", "text": None, "state": "ok", "out": doc["screen"]}, "at": ""}]
    state = CLOSED if off == words.OPEN_RACKY else GONE if off else doc["state"]
    return {"id": session, "title": doc["title"], "mark": doc["mark"], "state": state, "messages": messages, "older": doc.get("older"),
            "asks": None if off else doc.get("asks"), "ask": doc["ask"] | {"off": off or doc["ask"].get("off")}}


def _message(message: Doc, now: float) -> Doc:
    role, text = _role(message)
    tool = message.get("tool")
    return {"id": message["id"], "role": role, "text": text, "tool": tool and {**tool, "text": _cut(tool.get("text")), "out": _cut(tool.get("out"))}, "at": _when(message["at"], now)}


def _role(message: Doc) -> tuple[str, str | None]:
    """Quem falou e o que disse. Da mensagem da pessoa sai o que o serviço pôs em volta, e a que é toda do serviço não é dela."""
    role, text = message["role"], message.get("text")
    if role != "user" or text is None:
        return role, text
    if text.startswith(_OURS):
        return "note", text.removeprefix(_OURS)
    return role, _ABOUT.sub("", text.removeprefix(_SKILL))


def _when(at: float, now: float) -> str:
    """14:02, ou "Dec 23, 14:02" quando não foi hoje. Na hora deste Mac."""
    return words.clock(at, "") if words.day(at, now, "") == "today" else words.sentence(words.moment(at, now, ""))


def _cut(text: str | None) -> str | None:
    return text if text is None or len(text) <= MOST_SAID else text[:MOST_SAID] + "…"


def _taken(file: Path) -> bytes:
    """O arquivo que o app deixou, e que só serve uma vez. Um atalho para outro lugar não é dele."""
    try:
        with open(os.open(file, os.O_RDONLY | os.O_NOFOLLOW), "rb") as data:
            return data.read(MOST_PICTURE)
    except OSError:
        return b""
    finally:
        file.unlink(missing_ok=True)
