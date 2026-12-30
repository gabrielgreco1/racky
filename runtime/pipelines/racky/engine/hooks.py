"""Põe e tira o endereço de cada fonte no app, pela fila: é lá dentro que a credencial está.

Mensagem: {"t": "hook", "source", "on", "base"?, "was"?}. `base` é o endereço público do lugar; sem ele vale o que já estava no app. `was` é a versão do
código que ainda tinha uma fonte que saiu do pipeline: só o conector daquela época sabe tirar o cadastro dela.

`source/hook:<fonte>` = {"code", "events", "until", "asked"}: o que está cadastrado, para o relógio ver que a fonte saiu, que os eventos pedidos mudaram ou que
o cadastro vai vencer. O endereço não fica no State, porque ele leva a chave.
"""

from __future__ import annotations

import contextlib
import math
from typing import TYPE_CHECKING, Any

from racky import model
from racky.engine import hold
from racky.engine.books import Tally
from racky.engine.door import events
from racky.engine.hands import Trouble
from racky.engine.kit import DAY, GRACE
from racky.engine.live import WAITS
from racky.engine.swap import Gone
from racky.ports import Conflict, Doc, Message, safe_key

if TYPE_CHECKING:
    from racky.engine.core import Engine

BUSY = 30        # segundos até tentar de novo quando a mesma fonte já está sendo cadastrada
ASKED = 3600     # segundos entre um pedido do relógio e outro
PART, NAME = "source", "hook:"


class Hooks:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit

    def work(self, message: Message, deadline: float) -> None:
        body, engine, node = message.body, self._engine, self._node(message.body["source"])
        if "was" not in body and node is None:
            return engine.stray(message)
        if "was" in body and node:  # a fonte voltou ao pipeline enquanto isto esperava
            return self._kit.queue.ack(message)
        turn = engine.turns.begin(f"hook:{body['source']}", lambda _: [body["source"]], deadline + GRACE)
        if turn is None:
            return self._kit.later(message, BUSY)
        with engine.turns.care(turn):
            try:
                with engine.swap.under(body.get("was")):
                    self._do(self._node(body["source"]), message, deadline)
            except Gone as gone:
                engine.hands.log("", f"The webhook of {body['source']} was left in the app. {gone}", "warn")
                self._kit.state.delete(PART, NAME + body["source"])
                self._kit.queue.ack(message)
        engine.turns.end(turn)

    def mind(self, health: dict[str, Any]) -> float | None:
        """O relógio: a fonte que saiu do pipeline tira o endereço do app, e a que pede outros eventos, ou cujo cadastro vai vencer, cadastra de novo."""
        version, now = self._engine.swap.version, self._kit.now()
        nodes = {node.id: node for node in self._engine.pipeline.of("source") if node.webhook}
        if not nodes and health.get("hooks") == version:
            return None
        docs = self._kit.state.list(PART, after=NAME, until=NAME + "z" * 40, limit=1000)
        soon = [self._check(nodes.get(doc.key.removeprefix(NAME)), doc, version, now) for doc in docs]
        health["hooks"] = version
        return min(soon, default=None)

    def _check(self, node: model.Node | None, doc: Doc, version: str, now: float) -> float:
        data = doc.data
        until = data["until"] - DAY if data.get("until") else math.inf
        fine = node and data["events"] == self._events(node) and now < until
        if not fine and now < data["asked"] + ASKED:
            return data["asked"] + ASKED
        if fine and data["code"] == version:
            return until
        if not fine:
            body = {"t": "hook", "source": doc.key.removeprefix(NAME), "on": bool(node), **({} if node else {"was": data["code"]})}
            self._kit.queue.send([body])
        with contextlib.suppress(Conflict):  # acabou de ser cadastrada de novo
            self._kit.state.put(PART, doc.key, {**data, "code": version if node else data["code"], "asked": data["asked"] if fine else now}, expect=doc.version)
        return until if fine else now + ASKED

    def _node(self, id: str) -> model.Node | None:
        return next((node for node in self._engine.pipeline.of("source") if node.id == id and node.webhook), None)

    def _events(self, node: model.Node) -> list[str]:
        return events(self._engine.pipeline.connectors[node.connector or ""], node)

    def _do(self, node: model.Node | None, message: Message, deadline: float) -> None:
        """Cadastra ou tira, conta como foi e responde à fila."""
        engine, body, tally = self._engine, message.body, Tally(self._kit.day())
        if node is None:
            self._kit.state.delete(PART, NAME + body["source"])
            return self._kit.queue.ack(message)
        held = body.get("held")
        try:
            if body["on"]:
                engine.door.register(node, body.get("base") or engine.door.hook(node).get("address", "").partition("/in/")[0], deadline)
                until = (engine.door.hook(node).get("registered") or {}).get("expires_at")
                self._kit.state.put(PART, NAME + node.id, {"code": engine.swap.version, "events": self._events(node), "until": until, "asked": 0})
                tally.node(node.id, self._kit.now(), calls=0, hook=self._kit.now(), door="", **({"state": "ok", "text": "", "incident": None} if held else {}))
            else:
                engine.door.unregister(node, deadline)
                self._kit.state.delete(PART, NAME + node.id)
                tally.node(node.id, self._kit.now(), calls=0, hook=None)
        except Trouble as trouble:
            engine.hands.log(node.id, trouble.text, "error")
            if trouble.kind == "retry" and message.deliveries <= len(WAITS):
                return self._kit.queue.retry(message, round(max(trouble.after or 0, WAITS[message.deliveries - 1])))
            self._hold(node, body, trouble, tally)
        else:
            if held:
                tally.freed(held[0], 1)
        engine.desk.note(tally.data, once=safe_key(f"hook:{message.id}"))
        self._kit.queue.ack(message)

    def _hold(self, node: model.Node, body: dict[str, Any], trouble: Trouble, tally: Tally) -> None:
        now, before, key = self._kit.now(), (body.get("held") or [""])[0], f"hook:{node.id}"
        if trouble.kind != "sign_in":
            trouble.more["title"] = f"{node.title} did not take the address for events" if body["on"] else f"The address for events is still in {node.title}"
        incident, about = hold.about(node, trouble)
        self._kit.state.put(f"held:{incident}", key, {"message": {**body, "held": [incident, key]}, "rows": 1, "at": now, "why": trouble.text[:500]})
        tally.incident(incident, now, about, held=int(before != incident))
        if before and before != incident:
            tally.freed(before, 1)
        if trouble.kind == "sign_in":
            hold.needs_sign_in(self._kit, node)
        tally.node(node.id, now, calls=0, state="needs_sign_in" if trouble.kind == "sign_in" else "problem", text=about["title"], incident=incident,
                   hook=now, door=about["title"])  # uma pergunta que dá certo depois disto não deixa a fonte verde: os avisos continuam sem chegar
