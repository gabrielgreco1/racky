"""Os logins da pessoa, no Keychain do Racky. Quem o abre é o app, pela ponte; aqui fica a cópia que vale até o serviço fechar.

O macOS pode perguntar cada vez que alguém lê o Keychain, então cada nome é lido uma vez só, e quem chega no meio espera a mesma resposta. Só
`unlock`, depois de um clique, pode abrir a pergunta: fora dele um cofre trancado é um estado, com a frase dele, e a corrida espera.

O texto guardado nunca entra numa frase, num erro ou no registro.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

from racky.control import words
from racky.control.parts import Parts
from racky.control.server import Problem
from racky.control.store import save
from racky.ports import PlaceError, Unavailable

MOST = 64 * 1024     # bytes
AGAIN = 5.0          # segundos que vale um "não": uma tela aberta pergunta por todos os logins quatro vezes por segundo
GLANCE = 2.0         # segundos que uma tela espera pelo app


@dataclass(frozen=True, slots=True)
class _Found:
    state: str       # ok, missing, locked, denied ou "" (o app não respondeu)
    text: str = ""   # o que estava guardado, ou a frase do que houve

    def __repr__(self) -> str:
        return f"_Found({self.state!r})"


class Vault:
    def __init__(self, parts: Parts):
        self._parts = parts
        self._lock = threading.Lock()
        self._values: dict[str, str] = {}
        self._noes: dict[str, tuple[str, float]] = {}      # nome → missing, locked ou denied, e quando
        self._quiet = float("-inf")                        # quando o app deixou de responder pela última vez
        self._asking: dict[str, Future[_Found]] = {}
        self._changing: dict[str, Future[None]] = {}       # nome → a última gravação que entrou na fila
        self._file = threading.Lock()

    def read(self, name: str) -> str | None:
        found = self._find(name)
        if found.state in ("ok", "missing"):
            return found.text if found.state == "ok" else None
        raise PlaceError(found.text)

    def state(self, name: str) -> str:
        now = self._parts.now()
        with self._lock:
            if name in self._values:
                return "ok"
            said, at = self._noes.get(name, ("locked", float("-inf")))
            if 0 <= now - max(at, self._quiet) < AGAIN:    # negativo: o relógio do Mac voltou
                return said
        if not self._parts.bridge.on and not self._parts.dev.control:
            return said
        return self._find(name, GLANCE).state or said

    def write(self, name: str, text: str) -> None:
        data = text.encode("utf-8", "replace")             # como a ponte manda: o que fica na memória é o que fica no Keychain
        if len(data) > MOST:
            raise PlaceError(f"The sign-in {name} is over {MOST // 1024} KB, too big for the Keychain.")
        self._change(name, data.decode())

    def delete(self, name: str) -> None:
        self._change(name, None)

    def unlock(self) -> str:
        state = "ok" if self._in_file() else self._parts.bridge.ask("vault.unlock")["state"]
        with self._lock:
            self._noes.clear()
            self._quiet = float("-inf")
        self._parts.watch.changed()
        return state

    # Perguntar ------------------------------------------------------------------------------------------------------------------------------
    def _find(self, name: str, wait: float | None = None) -> _Found:
        mine: Future[_Found] = Future()
        with self._lock:
            if name in self._values:
                return _Found("ok", self._values[name])
            asking = self._asking.setdefault(name, mine)
        if asking is not mine:
            try:
                return asking.result(wait)
            except TimeoutError:                           # uma tela não espera a pergunta de uma corrida inteira
                return _Found("")
        found = _Found("", words.OPEN_RACKY)
        try:
            found = self._get(name, wait)
        finally:
            with self._lock:
                if self._asking.get(name) is mine:         # senão alguém gravou ou apagou no meio, e esta resposta pode ser a de antes
                    del self._asking[name]
                    self._learn(name, found)
            mine.set_result(found)
        return found

    def _get(self, name: str, wait: float | None) -> _Found:
        try:
            if self._in_file():
                text = self._read_file().get(name)
                return _Found("missing") if text is None else _Found("ok", text)
            answer = self._parts.bridge.ask("vault.get", {"name": f"pipeline:{name}"}, wait=wait)
        except (Problem, PlaceError) as no:
            return _Found("", str(no))
        return _Found("ok", answer["value"]) if "value" in answer else _Found(answer["state"], words.KEYCHAIN.get(answer["state"], ""))

    def _learn(self, name: str, found: _Found) -> None:
        if found.state == "ok":
            self._values[name] = found.text
        elif found.state:
            self._noes[name] = found.state, self._parts.now()
        else:
            self._quiet = self._parts.now()

    # Mudar ----------------------------------------------------------------------------------------------------------------------------------
    def _change(self, name: str, text: str | None) -> None:
        mine: Future[None] = Future()
        with self._lock:
            before, self._changing[name] = self._changing.get(name), mine
            self._asking.pop(name, None)
        if before:                                         # uma de cada vez: a última que chegou é a que fica
            before.result()
        done = False
        try:
            self._put(name, text)
            done = True
        finally:
            with self._lock:
                self._asking.pop(name, None)
                self._noes.pop(name, None)
                self._values.pop(name, None)               # não deu: pode ter ficado gravado ou não, e a próxima leitura pergunta
                if done and text is not None:
                    self._values[name] = text
                if self._changing[name] is mine:
                    del self._changing[name]
            mine.set_result(None)

    def _put(self, name: str, text: str | None) -> None:
        if self._in_file():
            return self._write_file(name, text)
        args = {"name": f"pipeline:{name}"} | ({} if text is None else {"value": text, "label": f"{name}, used by pipelines"})
        try:
            state = self._parts.bridge.ask("vault.delete" if text is None else "vault.put", args)["state"]
        except Problem as no:
            raise Unavailable(no.text) from None
        if state != "ok":
            raise PlaceError(words.KEYCHAIN[state])

    # Em desenvolvimento, sem app ------------------------------------------------------------------------------------------------------------
    def _in_file(self) -> bool:
        return self._parts.dev.control and not self._parts.bridge.on

    def _read_file(self) -> dict[str, Any]:
        try:
            return json.loads((self._parts.home / "vault.json").read_text("utf-8"))
        except FileNotFoundError:
            return {}
        except (ValueError, OSError):                      # o erro do JSON carrega o arquivo inteiro
            raise PlaceError("vault.json cannot be read. Delete it and sign in again.") from None

    def _write_file(self, name: str, text: str | None) -> None:
        with self._file:
            held = {**self._read_file(), name: text}
            save(self._parts.home / "vault.json", json.dumps({one: value for one, value in held.items() if value is not None}).encode())
