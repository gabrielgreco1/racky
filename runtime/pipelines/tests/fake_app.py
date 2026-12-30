"""O Racky de mentira: o outro lado da ponte, por HTTP de verdade, como o app em Swift.

    with FakeApp(server.port, server.gate.app_key) as app:                   # já ligado quando volta
        app.on["person.confirm"] = {"ok": True}                              # o que responder: um valor
        app.on["session.start"] = lambda args: {"state": "working", "session": "s-1", "terminal": "t-1"}     # ou uma função
        app.on["chat.send"] = Refuse("Claude is asking something.", action)  # ou um não, com botão (uma função também pode lançar)
        app.push("sessions", {"rows": []})                                   # o que ele empurra
        app.wait("open")                                                     # espera o serviço pedir; devolve os argumentos de cada vez que pediu
        app.asked                                                            # tudo que foi pedido: [("open", {"url": ...}), ...]
        app.post("/api/pipelines", {"ask": "..."})                           # um clique da pessoa no app: (status, resposta)

Sem dizer nada, `vault.*` é um cofre na memória (`app.vault`; `app.keychain = "locked"` o tranca até `vault.unlock`), e o que não tem resposta na
tabela (`open`, `notify`, `session.show`) dá certo. O resto é recusado com o nome do que faltou dizer.

O que dá errado na vida: uma função que demora é um app lento, e não atrasa os outros pedidos; `SILENCE` nunca responde; `Twice(valor)` responde
duas vezes; `DIE` corta a ligação no meio do pedido, sem responder; `app.die()` corta agora, e `app.start()` liga de novo. O serviço nota a morte no
próximo ping: no teste, `mock.patch.object(Bridge, "ping", 0.05)`.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from racky.control.bridge import OPS, nothing

SILENCE, DIE = object(), object()


class Refuse(Exception):
    def __init__(self, text: str, action: Mapping[str, Any] | None = None):
        super().__init__(text)
        self.error = {"text": text, "action": dict(action)} if action else text


@dataclass
class Twice:
    value: Any


class FakeApp:
    def __init__(self, port: int, app_key: str):
        self.port, self.app_key = port, app_key
        self.on: dict[str, Any] = {}
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.pings: list[int] = []
        self.vault: dict[str, str] = {}
        self.keychain = "ok"                       # ok, locked ou denied
        self._news = threading.Condition()
        self._socket: socket.socket | None = None
        self._threads: list[threading.Thread] = []

    def __enter__(self) -> FakeApp:
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.die()
        for thread in self._threads:
            thread.join(5)

    # Ligar ----------------------------------------------------------------------------------------------------------------------------------
    def start(self) -> FakeApp:
        """Liga na ponte. A outra ligação deste app, ou de outro, o serviço derruba."""
        before = len(self.pings)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        connection.request("GET", "/api/bridge", headers={"Authorization": f"Bearer {self.app_key}"})
        self._socket = connection.sock
        answer = connection.getresponse()
        if answer.status != 200:
            said = answer.read().decode()
            connection.close()
            raise AssertionError(f"the bridge refused: {answer.status} {said}")
        self._go(self._listen, connection, answer, self._socket)
        self._until(lambda: len(self.pings) > before, "the bridge to open")
        return self

    def die(self) -> None:
        self._cut(self._socket)

    # A pessoa e o app -----------------------------------------------------------------------------------------------------------------------
    def post(self, path: str, body: Mapping[str, Any]) -> tuple[int, Any]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            connection.request("POST", path, json.dumps(body).encode(), {"Authorization": f"Bearer {self.app_key}", "Content-Type": "application/json"})
            answer = connection.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            connection.close()

    def push(self, topic: str, doc: Mapping[str, Any]) -> None:
        status, said = self.post("/api/bridge/push", {"topic": topic, "doc": doc})
        if status != 200:
            raise AssertionError(f"{topic} was refused: {said}")

    def wait(self, op: str, times: int = 1, seconds: float = 5) -> list[dict[str, Any]]:
        self._until(lambda: sum(name == op for name, _ in self.asked) >= times, f"{op} ({times} times)", seconds)
        return [args for name, args in self.asked if name == op]

    # Por dentro -----------------------------------------------------------------------------------------------------------------------------
    def _listen(self, connection: http.client.HTTPConnection, answer: http.client.HTTPResponse, wire: socket.socket) -> None:
        try:
            while line := answer.readline():
                message = json.loads(line)
                with self._news:
                    if "ping" in message:
                        self.pings.append(message["ping"])
                    else:
                        self.asked.append((message["op"], message["args"]))
                    self._news.notify_all()
                if "op" in message:
                    self._go(self._answer, message, wire)
        except (OSError, http.client.HTTPException, ValueError):
            pass                                   # a ligação caiu
        finally:
            answer.close()
            connection.close()

    def _answer(self, message: dict[str, Any], wire: socket.socket) -> None:
        try:
            value = self._value(message["op"], message["args"])
        except Refuse as no:
            value, body = None, {"ok": False, "error": no.error}
        else:
            body = {"ok": True, "value": value.value if isinstance(value, Twice) else value}
        if value is DIE:
            return self._cut(wire)
        if value is not SILENCE:
            for _ in range(1 + isinstance(value, Twice)):
                try:
                    self.post(f"/api/bridge/{message['id']}", body)
                except OSError:
                    return                         # o serviço já foi embora

    def _value(self, op: str, args: dict[str, Any]) -> Any:
        if op in self.on:
            answer = self.on[op]
            if isinstance(answer, Exception):
                raise answer
            return answer(args) if callable(answer) else answer
        if op.startswith("vault."):
            return self._safe(op, args)
        if OPS[op].value is nothing:
            return None
        raise Refuse(f"This fake app does not know what to answer to {op}.")

    def _safe(self, op: str, args: dict[str, Any]) -> dict[str, str]:
        if op == "vault.unlock":
            self.keychain = "ok" if self.keychain == "locked" else self.keychain
        elif op == "vault.delete":
            self.vault.pop(args["name"], None)
            return {"state": "ok"}
        elif op == "vault.get" and args["name"] not in self.vault:
            return {"state": "missing"}                    # trancado ou não: isto o app sabe sem abrir o Keychain
        elif self.keychain == "ok" and op == "vault.get":
            return {"value": self.vault[args["name"]]}
        elif self.keychain == "ok":
            self.vault[args["name"]] = args["value"]
        return {"state": self.keychain}

    def _go(self, work: Any, *args: Any) -> None:
        thread = threading.Thread(target=work, args=args, daemon=True, name="fake-app")
        self._threads.append(thread)
        thread.start()

    def _until(self, done: Any, what: str, seconds: float = 5) -> None:
        with self._news:
            if not self._news.wait_for(done, seconds):
                raise AssertionError(f"waited {seconds:g} s for {what}; asked so far: {[op for op, _ in self.asked]}")

    @staticmethod
    def _cut(wire: socket.socket | None) -> None:
        try:
            if wire:
                wire.shutdown(socket.SHUT_RDWR)    # `close` não acorda quem está lendo
        except OSError:
            pass


__all__ = ["DIE", "SILENCE", "FakeApp", "Refuse", "Twice"]
