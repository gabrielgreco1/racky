"""A linha com o app. O serviço pede (`OPS`) e o app empurra (`PUSHES`): as duas tabelas são TODA a conversa, e o lado em Swift é escrito delas.

O app fica ligado em `GET /api/bridge` e recebe uma linha por pedido, `{"id", "op", "args"}`, ou `{"ping": <hora>}`: uma já na entrada e depois
sempre que a linha fica 15 s calada. Responde cada pedido uma vez, em `POST /api/bridge/<id>`:

    {"ok": true, "value": ...}                                      `value` como a tabela diz; nada, quando ela não diz nada
    {"ok": false, "error": "Claude is asking something."}           a frase vai para a tela
    {"ok": false, "error": {"text": "...", "action": Action}}       com o botão

e empurra em `POST /api/bridge/push`, `{"topic", "doc"}`, um de cada vez: o que mudou, e tudo de novo logo depois de se ligar.

Cada pedido sai daqui uma vez só. Quem perguntou recebe a resposta, ou uma frase: sem app, prazo, ligação que caiu. Resposta que ninguém espera
mais é vida normal. Nada aqui espera segurando a trava.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
from collections import deque
from collections.abc import Iterator, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any

from racky.control import words
from racky.control.parts import Doc, Parts
from racky.control.server import Problem
from racky.control.views import shapes
from racky.control.views.shapes import Maybe, by, each, either, every, like, mark, number, text, yes_no
from racky.control.views.shapes import words as one_of


@dataclass(frozen=True, slots=True)
class Op:
    args: Any              # o que o serviço manda
    value: Any             # o que o app responde
    wait: float = 20.0     # segundos que o serviço espera


SIGN_IN = 900.0            # e entra num site: senha no gerenciador, código que chega por e-mail e costuma valer 10 minutos
PERSON = 300.0             # quem responde é uma pessoa. Passou disso, o app fecha o que tinha aberto


def nothing(value: Any, at: str) -> list[str]:
    """Só importa que deu certo."""
    return []


def true(value: Any, at: str) -> list[str]:
    return [] if value is True else [f"{at}: should be true"]


session = like(r"@?[A-Za-z0-9][A-Za-z0-9._:-]{0,119}", "the id of a session")    # o `session` que `session.start` deu, ou o `terminal`: o app acha pelos dois
address = shapes.web_page
file = like(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", "the name of a file")            # dentro de $RACKY_HOME/pipelines/tmp/, nunca um caminho
cursor = like(r"[!-~]{1,200}", "a cursor")
kept = {"state": one_of("ok", "locked", "denied")}
born = {"session": session, "terminal": session, "text": Maybe(text)}
cookie = {"name": text, "value": text, "domain": text, "path": text, "expires": number, "httpOnly": yes_no, "secure": yes_no, "sameSite": one_of("Strict", "Lax", "None")}

# Uma conversa. É o `ChatDoc` de `06-servico.md` com três diferenças: `at` é um número (segundos desde 1970; quem escreve "14:02" é o serviço), não
# precisa de `rev`, e um agente sem conversa em arquivo manda em `screen` o que o terminal mostra, com `messages` vazio.
# `messages`: a mais antiga primeiro, até 200 e menos de 2 MB. O texto da pessoa vai como ela o mandou, com o `/comando` na frente.
chat = {"id": session, "title": text, "mark": mark, "state": shapes.badge, "older": Maybe(cursor), "ask": {"placeholder": text, "off": Maybe(text)},
        "messages": each({"id": text, "role": one_of("user", "assistant", "tool", "note"), "text": Maybe(text), "at": number,
                          "tool": Maybe({"name": text, "title": text, "text": Maybe(text), "state": one_of("running", "ok", "bad"), "out": Maybe(text)})}),
        "asks": Maybe({"text": text, "options": each(shapes.choice), "where": text}), "screen": Maybe(text), "rev": Maybe(number)}
sessions = {"rows": shapes.sessions["rows"]}            # [{"id", "mark", "title", "text", "state": {"text", "tone"}}]
computers = {"items": shapes.computers["items"]}        # [{"id", "title", "text", "where", "state": {"text", "tone"}, "session", "picture"}]; `picture` muda a cada foto nova

# O que o serviço pede ao app -------------------------------------------------------------------------------------------------------------
OPS: dict[str, Op] = {
    # O cofre, no Keychain. `name` = pipeline:<conexão>. Só `vault.unlock` pode abrir um diálogo; os outros dizem `locked` e pronto. Um nome de cada vez, na ordem.
    "vault.get": Op({"name": text}, either({"value": text}, {"state": one_of("missing", "locked", "denied")})),
    "vault.put": Op({"name": text, "value": text, "label": text}, kept),                                    # cria ou troca; até 64 KB
    "vault.delete": Op({"name": text}, kept),                                                               # `ok` também quando não existia
    "vault.unlock": Op({}, kept, PERSON),                                                                   # a pessoa clicou em Unlock

    # Sessões de agente (`07-agentes.md`). Uma sessão nasce em segundo plano; sem sinal do agente em 15 s, `asks`
    "session.start": Op({"pipeline": text, "mode": one_of("build", "repair", "worker"), "folder": text, "title": text, "provider": one_of("claude", "codex"), "prompt": text},
                        by("state", {"working": born, "asks": born, "failed": {"text": text}})),
    "session.tell": Op({"session": session, "text": text}, {"how": one_of("typed", "resumed", "waits")}),     # `waits`: terminal ocupado, nada escrito; `session/<id>` diz quando ficar livre
    "session.show": Op({"session": session}, nothing),
    "session.trust": Op({"session": session}, nothing),                                                     # a pessoa disse que o agente pode trabalhar na pasta
    "session.end": Op({"session": session}, nothing),                                                       # só a que o serviço criou

    # O terminal espelhado
    "chat.list": Op({}, sessions),
    "chat.read": Op({"session": session, "before": Maybe(cursor)}, chat),                                   # `before` = o `older` de antes; sem ele, as últimas
    "chat.send": Op({"session": session, "text": text}, {"sent": true}),                                    # recusa com botão quando o agente pergunta, começa ou acabou
    "chat.stop": Op({"session": session}, nothing),

    # Computadores. `folder` entra em /work. `after` = quantos bytes de `out` (UTF-8) já vieram. Segredo só em `secretEnv`, nunca em `argv`
    "computers.start": Op({"pipeline": text, "folder": text, "argv": each(text), "hosts": each(text), "seconds": number, "secretEnv": Maybe(every(text))}, {"run": text}),
    "computers.poll": Op({"run": text, "after": number}, {"state": one_of("starting", "running", "done", "failed", "gone"), "out": text, "code": Maybe(number)}),
    "computers.stop": Op({"run": text}, nothing),
    "computers.list": Op({}, computers),
    "computers.picture": Op({"id": text}, {"file": file}),                                                  # PNG ou JPEG em tmp/; quem apaga é o serviço

    # O Mac da pessoa. `*.localhost` só abre em desenvolvimento: quem confere é o app
    "window.sign_in": Op({"title": text, "address": address, "hosts": each(text)}, either({"cookies": each(cookie), "agent": text, "at": Maybe(text)}, {"state": one_of("closed")}), SIGN_IN),   # `expires` -1 = até fechar
    "terminal.open": Op({"title": text, "program": one_of("aws", "gcloud", "az"), "args": each(text)}, nothing),
    "open": Op(either({"url": address}, {"path": text, "line": Maybe(number)}), nothing),                   # arquivo: só de um pipeline, sempre no editor
    "notify": Op({"title": text, "text": text, "open": Maybe(text)}, nothing),                              # `open` é um tópico
    "person.confirm": Op({"title": text, "lines": each(text)}, {"ok": yes_no}, PERSON),                     # Touch ID ou a senha do Mac
}

# O que o app empurra ---------------------------------------------------------------------------------------------------------------------
PUSHES: dict[str, Any] = {
    "sessions": sessions,
    "computers": computers,
    "status": {"computers": number, "rows": each({"id": session, "mark": mark, "title": text}),             # `rows` = as sessões fora de pipeline
               "agents": each({"id": one_of("claude", "codex"), "title": text, "text": text, "state": one_of("in", "out", "missing")})},
    "session/<id>": {"state": one_of("starting", "working", "idle", "asks", "failed", "ended"), "text": text, "said": text,     # `said` = a última fala do agente
                     "terminal": Maybe(session)},                                                           # quando não é igual ao <id>: quem só conhece o terminal acha
    "chat/<id>": chat,                                                                                      # de toda sessão aberta no app
}

MOST_ASKED = 1_000_000     # letras de um pedido
MOST_TEXT = 20_000         # de cada texto que o app empurra
MOST_KEPT = 300            # tópicos guardados; depois, o que mudou há mais tempo sai
LOST = "Racky lost the connection. Try again."
LATE = "Racky did not answer in time. Try again."
NOBODY = "Nobody answered on this Mac. Try again."
UPDATE = "Racky and its pipelines do not understand each other. Update Racky, then try again."
_TOPIC = re.compile(r"(session|chat)/(@?[A-Za-z0-9][A-Za-z0-9._:-]{0,119})")


@dataclass(eq=False, slots=True)
class _Line:
    """Uma ligação com o app."""

    waiting: deque[Doc] = field(default_factory=deque)              # pedidos que ainda não saíram
    air: dict[str, tuple[str, Future[Any]]] = field(default_factory=dict)    # id → (op, quem espera). Quem tira daqui é quem responde


class Bridge:
    ping = 15.0            # segundos de linha calada; os testes usam menos

    def __init__(self, parts: Parts):
        self._parts = parts
        self._ready = threading.Condition()
        self._line: _Line | None = None
        self._over = False
        self._docs: dict[str, Doc] = {}
        self._ids: dict[str, str] = {}                              # terminal → o id da sessão dele

    @property
    def on(self) -> bool:
        return self._line is not None

    # O lado do app, chamado por `server.py` -----------------------------------------------------------------------------------------------
    def attach(self) -> Iterator[Doc]:
        line = _Line()
        with self._ready:
            if self._over:
                return
            old, self._line = self._line, line
            self._ready.notify_all()
        self._drop(old)
        if old is None:
            self._came_or_went()
        try:
            yield self._ping()
            while True:
                with self._ready:
                    self._ready.wait_for(lambda: line.waiting or self._line is not line, self.ping)
                    if self._line is not line:
                        return
                    message = line.waiting.popleft() if line.waiting else self._ping()
                yield message
        finally:
            with self._ready:
                last = self._line is line
                if last:
                    self._line = None
            self._drop(line)
            if last:
                self._came_or_went()

    def answer(self, id: str, body: Doc) -> None:
        with self._ready:
            op, asked = self._line.air.pop(id, ("", None)) if self._line else ("", None)
        if asked is None:                                           # segunda resposta, atrasada ou de outra vida: ninguém espera
            return
        try:
            asked.set_result(self._value(op, body))
        except Problem as no:
            asked.set_exception(no)

    def push(self, topic: str, doc: Doc) -> None:
        """Guarda e acorda quem se importa, fora da trava. O mesmo documento de novo não acorda ninguém."""
        about = _TOPIC.fullmatch(topic)
        shape = PUSHES.get(f"{about[1]}/<id>" if about else topic)
        if shape is None:
            raise Problem(f"{UPDATE} ({words.short(topic, 40)})")
        if wrong := _wrong(shape, doc, topic):
            self._parts.log.warning("The app pushed another shape: %s", wrong)
            raise Problem(f"{UPDATE} ({wrong})")
        doc = words.tidy(doc, MOST_TEXT)
        with self._ready:
            if self._docs.get(topic) == doc:
                return
            self._docs.pop(topic, None)                             # volta para o fim da fila de quem sai
            self._docs[topic] = doc
            while len(self._docs) > MOST_KEPT:
                del self._docs[next(iter(self._docs))]
            if about and doc.get("terminal"):
                self._ids[doc["terminal"]] = about[2]
            names = [about[2], *(terminal for terminal, id in self._ids.items() if id == about[2] != terminal)] if about else []
        if topic == "status":
            self._parts.watch.changed()
        elif about and about[1] == "session":
            for name in names:
                if not self._parts.fix.heard(name, doc):
                    self._parts.agents.heard(name, doc)
        else:
            for one in [f"chat/{name}" for name in names] or [topic]:
                self._parts.chat.heard(one, doc)

    # O lado de cá ---------------------------------------------------------------------------------------------------------------------------
    def ask(self, op: str, args: Mapping[str, Any] | None = None, *, wait: float | None = None) -> Any:
        if op not in OPS:
            raise ValueError(f"{op} is not in the table of the bridge")
        if wrong := _wrong(OPS[op].args, dict(args or {}), op):     # só os lugares: o que está neles pode ser um segredo
            raise ValueError(f"not what the table of the bridge says: {wrong}")
        # Metade de uma letra (que vem de um texto de fora cortado) não existe em Swift, e a linha inteira se perderia.
        sent = json.dumps(dict(args or {}), ensure_ascii=False, allow_nan=False).encode("utf-8", "replace")
        if len(sent) > MOST_ASKED:
            raise Problem("That is too big for Racky. Send less at a time.", 413)
        id, asked = f"b-{secrets.token_hex(8)}", Future[Any]()
        with self._ready:
            line = self._line
            if line is None:
                raise Problem(words.OPEN_RACKY, 503)
            line.air[id] = op, asked
            line.waiting.append({"id": id, "op": op, "args": json.loads(sent)})
            self._ready.notify_all()
        try:
            return asked.result(OPS[op].wait if wait is None else wait)
        except TimeoutError:
            with self._ready:
                late = line.air.pop(id, None) is not None
                line.waiting = deque(one for one in line.waiting if one["id"] != id)      # quem perguntou desistiu: se ainda não saiu, não sai mais
            if late:
                raise Problem(NOBODY if OPS[op].wait >= PERSON else LATE, 504) from None
        return asked.result()                                       # a resposta chegou junto com o prazo

    def pushed(self, topic: str) -> Doc | None:
        kind, _, name = topic.partition("/")
        with self._ready:
            return self._docs.get(topic) or self._docs.get(f"{kind}/{self._ids.get(name, name)}")

    def close(self) -> None:
        with self._ready:
            line, self._line, self._over = self._line, None, True
            self._ready.notify_all()
        self._drop(line)

    def _value(self, op: str, body: Doc) -> Any:
        """O que o app respondeu, conferido. `Problem` quando ele recusou, com a frase e o botão dele."""
        error = body.get("error")
        if body.get("ok") is False and not _wrong(either(text, {"text": text, "action": Maybe(shapes.action)}), error, op):
            error = error if isinstance(error, dict) else {"text": error}
            raise Problem(words.short(error["text"], 300) or LATE, 409, error.get("action"))
        wrong = _wrong(OPS[op].value, body.get("value"), op) if body.get("ok") is True else f"{op}.ok"
        if wrong:
            self._parts.log.warning("The app answered in another shape: %s", wrong)
            raise Problem(UPDATE, 502)
        return body.get("value")

    def _drop(self, line: _Line | None) -> None:
        """Esta ligação acabou. O que estava no ar pode ter sido feito ou não: ninguém manda de novo por conta própria."""
        with self._ready:
            left = list(line.air.values()) if line else []
            if line:
                line.air.clear()
        for _, asked in left:
            asked.set_exception(Problem(LOST, 503))

    def _came_or_went(self) -> None:
        """As telas que dizem "Open Racky to use this." mudam. Em outra thread: refazer uma delas pode pedir algo ao app, por esta mesma linha."""
        def tell() -> None:
            for topic in self._parts.hub.watched():
                if topic in ("sessions", "computers") or topic.startswith("chat/"):
                    self._parts.chat.heard(topic, self.pushed(topic) or {})
            self._parts.watch.changed()
        if not self._over:
            threading.Thread(target=tell, daemon=True, name="racky-bridge").start()

    def _ping(self) -> Doc:
        return {"ping": int(self._parts.now())}


def _wrong(shape: Any, value: Any, at: str) -> str:
    """Os lugares que não são como a tabela diz, sem o que está neles; "" = tudo certo."""
    return ", ".join(problem.partition(": ")[0][:80] for problem in either(shape)(value, at)[:5])
