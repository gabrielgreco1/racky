"""Um lugar inteiro na memória, com relógio de mentira e defeitos sob encomenda.

    place = memory_place()
    place.clock.pass_time(60)
    place.faults.crash_after(write=7)        # o processo morre logo depois da sétima gravação
    place.faults.restart()                   # um processo novo, com o mesmo estado guardado

É mais chato que um lugar de verdade de propósito: recusa chave inválida, documento grande demais e misturar `put` com `add`.
"""

from __future__ import annotations

import collections
import json
import random
import re
import secrets as tokens
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from racky.ports import ABSENT, ANY, Conflict, Depth, Doc, FileInfo, Message, Place, PlaceError, Unavailable

_KEY = re.compile(r"[A-Za-z0-9._:/@=+-]{1,512}")
MAX_DOC = 300 * 1024


class Crash(BaseException):
    """O processo morreu aqui. Não é `Exception`: nenhum `except` do motor pode segurar isto, igual a um kill -9."""


class Clock:
    def __init__(self, at: float | None = None):
        self.at = time.time() if at is None else at

    def __call__(self) -> float:
        return self.at

    def pass_time(self, seconds: float) -> None:
        self.at += seconds


class Faults:
    """Decide o que dá errado em cada chamada. `plan(call, name, write)` devolve None ou um destes:

    fail         nem chega a fazer: `Unavailable`
    lost         fez, mas a resposta se perdeu: `Unavailable`
    crash        o processo morre antes de fazer
    crash_after  o processo morre logo depois de fazer
    """

    def __init__(self) -> None:
        self.plan: Callable[[int, str, int], str | None] | None = None
        self.calls = 0
        self.writes = 0
        self.names: collections.Counter[str] = collections.Counter()
        self.dead = False
        self._lock = threading.Lock()

    def fail_call(self, call: int) -> None:
        self.plan = lambda n, name, write: "fail" if n == call else None

    def lose_answer(self, write: int) -> None:
        self.plan = lambda n, name, w: "lost" if w == write else None

    def crash_after(self, write: int) -> None:
        self.plan = lambda n, name, w: "crash_after" if w == write else None

    def crash_before(self, write: int) -> None:
        self.plan = lambda n, name, w: "crash" if w == write else None

    def restart(self) -> None:
        """Outro processo assume: a contagem recomeça e nada mais dá errado até alguém pedir."""
        self.plan, self.dead, self.calls, self.writes = None, False, 0, 0
        self.names.clear()

    def run(self, name: str, do: Callable[[], Any], *, write: bool) -> Any:
        with self._lock:
            if self.dead:  # um `finally` ou outra thread do processo morto não grava mais nada
                raise Crash(f"{name} after the process died")
            self.calls += 1
            self.writes += write
            self.names[name] += 1
            fault = self.plan(self.calls, name, self.writes if write else 0) if self.plan else None
            self.dead = fault == "crash"
        if fault == "fail":
            raise Unavailable(f"{name} failed on purpose")
        if fault == "crash":
            raise Crash(name)
        value = do()
        if fault == "lost":
            raise Unavailable(f"the answer of {name} was lost on purpose")
        if fault == "crash_after":
            self.dead = True
            raise Crash(name)
        return value


def _known(key: str) -> str:
    if not _KEY.fullmatch(key):
        raise PlaceError(f"invalid key: {key!r}")
    return key


class MemoryFiles:
    def __init__(self, clock: Clock, faults: Faults):
        self.all: dict[str, tuple[bytes, float]] = {}
        self._clock, self._faults, self._lock = clock, faults, threading.Lock()

    def put(self, key: str, data: bytes, *, if_absent: bool = False, type: str = "application/octet-stream") -> bool:
        if " " not in key:
            _known(key)

        def do() -> bool:
            with self._lock:
                if if_absent and key in self.all:
                    return False
                self.all[key] = (bytes(data), self._clock())
                return True
        return self._faults.run("files.put", do, write=True)

    def get(self, key: str) -> bytes | None:
        return self._faults.run("files.get", lambda: self.all.get(key, (None,))[0], write=False)

    def list(self, prefix: str, *, after: str = "", limit: int = 1000) -> list[FileInfo]:
        def do() -> list[FileInfo]:
            with self._lock:
                names = sorted(k for k in self.all if k.startswith(prefix) and k > after)[:limit]
                return [FileInfo(k, len(self.all[k][0]), self.all[k][1]) for k in names]
        return self._faults.run("files.list", do, write=False)

    def delete(self, keys: Iterable[str]) -> None:
        def do() -> None:
            with self._lock:
                for key in keys:
                    self.all.pop(key, None)
        self._faults.run("files.delete", do, write=True)


@dataclass
class _Row:
    text: str
    version: int
    expires: float | None
    how: str  # put ou add


class MemoryState:
    def __init__(self, clock: Clock, faults: Faults):
        self.all: dict[tuple[str, str], _Row] = {}
        self._clock, self._faults, self._lock = clock, faults, threading.Lock()
        self._versions = 0

    def _live(self, part: str, key: str) -> _Row | None:
        row = self.all.get((part, key))
        return row if row and (row.expires is None or row.expires > self._clock()) else None

    def _save(self, part: str, key: str, data: Mapping[str, Any], ttl: int | None, how: str) -> str:
        text = json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":"))  # como os lugares de verdade gravam e contam
        if len(text.encode()) > MAX_DOC:
            raise PlaceError(f"{part}/{key} has {len(text.encode())} bytes")
        self._versions += 1
        self.all[part, key] = _Row(text, self._versions, None if ttl is None else self._clock() + ttl, how)
        return str(self._versions)

    def get(self, part: str, key: str) -> Doc | None:
        _known(part), _known(key)

        def do() -> Doc | None:
            with self._lock:
                row = self._live(part, key)
                return Doc(key, json.loads(row.text), str(row.version)) if row else None
        return self._faults.run("state.get", do, write=False)

    def put(self, part: str, key: str, data: Mapping[str, Any], *, expect: Any = ANY, ttl: int | None = None) -> str:
        _known(part), _known(key)

        def do() -> str:
            with self._lock:
                self._check(part, key, expect)
                row = self._live(part, key)
                if row and row.how == "add":
                    raise PlaceError(f"{part}/{key} was written with add")
                return self._save(part, key, data, ttl, "put")
        return self._faults.run("state.put", do, write=True)

    def add(self, part: str, key: str, amounts: Mapping[str, int], *, ttl: int | None = None) -> dict[str, Any]:
        _known(part), _known(key)

        def do() -> dict[str, Any]:
            with self._lock:
                row = self._live(part, key)
                if row and row.how == "put":
                    raise PlaceError(f"{part}/{key} was written with put")
                data = json.loads(row.text) if row else {}
                for name, amount in amounts.items():
                    data[name] = data.get(name, 0) + amount
                self._save(part, key, data, ttl, "add")
                return data
        return self._faults.run("state.add", do, write=True)

    def delete(self, part: str, key: str, *, expect: Any = ANY) -> None:
        _known(part), _known(key)

        def do() -> None:
            with self._lock:
                if expect is not ANY:
                    self._check(part, key, expect)
                self.all.pop((part, key), None)
        self._faults.run("state.delete", do, write=True)

    def list(self, part: str, *, after: str = "", until: str | None = None, limit: int = 100) -> list[Doc]:
        def do() -> list[Doc]:
            with self._lock:
                keys = sorted(k for p, k in self.all if p == part and k > after and (until is None or k <= until) and self._live(p, k))
                return [Doc(k, json.loads(self.all[part, k].text), str(self.all[part, k].version)) for k in keys[:limit]]
        return self._faults.run("state.list", do, write=False)

    def tidy(self, now: float) -> int:
        def do() -> int:
            with self._lock:
                old = [k for k, row in self.all.items() if row.expires is not None and row.expires <= min(now, self._clock())]
                for key in old:
                    del self.all[key]
                return len(old)
        return self._faults.run("state.tidy", do, write=True)

    def _check(self, part: str, key: str, expect: Any) -> None:
        row = self._live(part, key)
        if (expect is ABSENT and row) or (expect not in (ANY, ABSENT) and (row is None or str(row.version) != expect)):
            raise Conflict(f"{part}/{key} changed")

    def dump(self, part: str) -> dict[str, dict[str, Any]]:
        """Tudo de uma parte, sem passar pelos defeitos: é para o teste conferir."""
        return {key: json.loads(row.text) for (p, key), row in sorted(self.all.items()) if p == part and self._live(p, key)}


@dataclass
class _Sent:
    id: str
    text: str
    due: float
    deliveries: int = 0
    lease: str = ""
    until: float = 0.0


class MemoryQueue:
    """`repeat()`: verdadeiro = entrega esta mensagem e deixa outra entrega igual pronta. `mix`: tira a fila da ordem."""

    def __init__(self, clock: Clock, faults: Faults, limit: int | None = 20):
        self.waiting: list[_Sent] = []
        self.lost: list[_Sent] = []
        self.limit = limit  # entregas antes de desistir, como a fila morta das nuvens
        self.repeat: Callable[[], bool] = lambda: False
        self.mix: random.Random | None = None
        self._clock, self._faults, self._lock = clock, faults, threading.Lock()

    def send(self, bodies: Sequence[Mapping[str, Any]], *, delay: int = 0) -> None:
        texts = [json.dumps(body, allow_nan=False, ensure_ascii=False) for body in bodies]

        def do() -> None:
            with self._lock:
                self.waiting += [_Sent(tokens.token_hex(8), text, self._clock() + delay) for text in texts]
        self._faults.run("queue.send", do, write=True)

    def receive(self, limit: int, lease: int) -> list[Message]:
        def do() -> list[Message]:
            with self._lock:
                now, got = self._clock(), []
                ready = [m for m in self.waiting if m.due <= now and m.until <= now]
                if self.mix:
                    self.mix.shuffle(ready)
                for one in ready[:limit]:
                    if self.limit and one.deliveries >= self.limit:
                        self.waiting.remove(one)
                        self.lost.append(one)
                        continue
                    one.deliveries += 1
                    one.lease = tokens.token_hex(8)
                    one.until = now if self.repeat() else now + lease
                    got.append(Message(one.id, json.loads(one.text), (one.id, one.lease), one.deliveries))
                return got
        return self._faults.run("queue.receive", do, write=False)

    def _held(self, message: Message) -> _Sent | None:
        """A mensagem, se quem fala ainda é quem está com ela: depois que o prazo passa e outro pega, o recibo antigo não vale."""
        id, lease = message.handle
        return next((m for m in self.waiting if m.id == id and m.lease == lease), None)

    def ack(self, message: Message) -> None:
        def do() -> None:
            with self._lock:
                held = self._held(message)
                if held:
                    self.waiting.remove(held)
        self._faults.run("queue.ack", do, write=True)

    def retry(self, message: Message, delay: int) -> None:
        def do() -> None:
            with self._lock:
                held = self._held(message)
                if held:
                    held.due, held.until = self._clock() + delay, 0.0
        self._faults.run("queue.retry", do, write=True)

    def depth(self) -> Depth:
        def do() -> Depth:
            with self._lock:
                working = sum(m.until > self._clock() for m in self.waiting)
                return Depth(len(self.waiting) - working, working, len(self.lost))
        return self._faults.run("queue.depth", do, write=False)

    def dead(self, limit: int) -> list[Message]:
        return self._faults.run("queue.dead", lambda: [Message(m.id, json.loads(m.text), None, m.deliveries) for m in self.lost[:limit]], write=False)

    def redrive(self, limit: int) -> int:
        def do() -> int:
            with self._lock:
                back, self.lost = self.lost[:limit], self.lost[limit:]
                self.waiting += [_Sent(m.id, m.text, self._clock()) for m in back]
                return len(back)
        return self._faults.run("queue.redrive", do, write=True)

    def next_due(self) -> float | None:
        """Quando a próxima mensagem fica pronta: o teste pula o relógio até lá."""
        return min((max(m.due, m.until) for m in self.waiting), default=None)


class MemorySecrets:
    def __init__(self, faults: Faults):
        self.all: dict[str, str] = {}
        self._faults = faults

    def get(self, name: str) -> dict[str, Any] | None:
        return self._faults.run("secrets.get", lambda: json.loads(self.all[name]) if name in self.all else None, write=False)

    def put(self, name: str, value: Mapping[str, Any]) -> None:
        self._faults.run("secrets.put", lambda: self.all.__setitem__(name, json.dumps(value)), write=True)


class MemoryJobs:
    """Um contêiner de mentira: `start` só anota. O teste chama `engine.job(...)` com o que ficou em `started`."""

    def __init__(self, faults: Faults):
        self.started: dict[str, tuple[str, dict[str, Any]]] = {}
        self.states: dict[str, str] = {}
        self._faults = faults

    def start(self, node: str, payload: Mapping[str, Any]) -> str:
        def do() -> str:
            job = f"job-{len(self.started) + 1}"
            self.started[job] = (node, json.loads(json.dumps(payload)))
            self.states[job] = "running"
            return job
        return self._faults.run("jobs.start", do, write=True)

    def state(self, job: str) -> str:
        return self._faults.run("jobs.state", lambda: self.states.get(job, "gone"), write=False)

    def stop(self, job: str) -> None:
        self._faults.run("jobs.stop", lambda: self.states.__setitem__(job, "gone"), write=True)


@dataclass(slots=True)
class MemoryPlace(Place):
    clock: Clock = field(default_factory=Clock)
    faults: Faults = field(default_factory=Faults)


def memory_place(name: str = "aws", pipeline: str = "test", at: float | None = None, *, parallel: int = 1, jobs: bool = False) -> MemoryPlace:
    clock, faults = Clock(at), Faults()
    return MemoryPlace(name, pipeline, MemoryFiles(clock, faults), MemoryState(clock, faults), MemoryQueue(clock, faults), MemorySecrets(faults),
                       MemoryJobs(faults) if jobs else None, {"parallel": parallel}, clock, faults)
