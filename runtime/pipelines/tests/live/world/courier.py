"""Quem leva os avisos da loja (webhooks): assina, entrega na ordem e tenta de novo quando ninguém atende.

Cada endereço tem a sua vez: um que demora a responder segura só os avisos dele, como em qualquer serviço que tem mais de um cliente.
"""

from __future__ import annotations

import bisect
import hashlib
import hmac
import http.client
import itertools
import json
import os
import ssl
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class Hook:
    id: str
    url: str
    events: tuple[str, ...]
    secret: str
    created: int
    dead: bool = False


@dataclass(slots=True)
class _Parcel:
    hook: Hook
    event: dict[str, Any]
    tries: int = 0


class Courier:
    waits: tuple[float, ...] = (5, 30, 120, 600, 3600)  # segundos até cada nova tentativa: a documentação da loja promete estes
    patience = 5.0
    hands = 4  # quantos endereços ao mesmo tempo

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []  # uma linha por tentativa
        self._queue: list[tuple[float, int, _Parcel]] = []  # por hora de sair
        self._busy: set[str] = set()  # avisos com uma entrega no meio: um de cada vez, senão eles chegam fora de ordem
        self._turn = itertools.count()
        self._change = threading.Condition()
        self._team: list[threading.Thread] = []

    def up(self) -> None:
        self._team = [threading.Thread(target=self._work, name="world-courier", daemon=True) for _ in range(self.hands)]
        for one in self._team:
            one.start()

    def down(self) -> None:
        """Para de entregar e guarda o que falta: a loja que volta continua de onde parou."""
        with self._change:
            team, self._team = self._team, []
            self._change.notify_all()
        for one in team:
            one.join(self.patience + 1)

    def send(self, hook: Hook, event: dict[str, Any]) -> None:
        self._later(_Parcel(hook, event), 0)

    def _later(self, parcel: _Parcel, seconds: float) -> None:
        with self._change:
            bisect.insort(self._queue, (time.monotonic() + seconds, next(self._turn), parcel))
            self._change.notify_all()

    def _work(self) -> None:
        while parcel := self._take():
            if not parcel.hook.dead:
                self._deliver(parcel)
            with self._change:
                self._busy.discard(parcel.hook.id)
                self._change.notify_all()

    def _take(self) -> _Parcel | None:
        """Espera e devolve o próximo aviso que pode sair, ou None quando mandaram parar."""
        me = threading.current_thread()
        with self._change:
            while me in self._team:
                now = time.monotonic()
                ready = (place for place, (at, _, parcel) in enumerate(self._queue) if at <= now and parcel.hook.id not in self._busy)
                if (place := next(ready, None)) is not None:
                    parcel = self._queue.pop(place)[2]
                    self._busy.add(parcel.hook.id)
                    return parcel
                self._change.wait(next((at - now for at, *_ in self._queue if at > now), None))  # os outros esperam a vez do endereço
        return None

    def _deliver(self, parcel: _Parcel) -> None:
        status = self._post(parcel.hook, parcel.event)
        parcel.tries += 1
        self.sent.append({"at": time.time(), "event": parcel.event["id"], "type": parcel.event["type"],
                          "order": parcel.event["data"]["id"], "url": parcel.hook.url, "try": parcel.tries, "status": status})
        if not (isinstance(status, int) and 200 <= status < 300) and parcel.tries <= len(self.waits):
            self._later(parcel, self.waits[parcel.tries - 1])

    def _post(self, hook: Hook, event: dict[str, Any]) -> int | str:
        """O status que voltou, ou o motivo de não ter voltado nenhum."""
        body, stamp = json.dumps(event, ensure_ascii=False).encode(), str(int(time.time()))
        parts = urllib.parse.urlsplit(hook.url)
        try:
            if parts.scheme == "https":
                line = http.client.HTTPSConnection(parts.hostname or "", parts.port, timeout=self.patience, context=_trust())
            else:
                line = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=self.patience)
            try:
                line.request("POST", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""), body, {
                    "Content-Type": "application/json", "User-Agent": "Northwind-Webhooks/1.0", "X-Northwind-Topic": event["type"],
                    "X-Northwind-Event-Id": event["id"], "X-Northwind-Timestamp": stamp,
                    "X-Northwind-Signature": f"sha256={sign(hook.secret, stamp, body)}"})
                return line.getresponse().status
            finally:
                line.close()
        except (OSError, http.client.HTTPException, ValueError) as error:  # ValueError: endereço que não dá para ligar
            return type(error).__name__


def sign(secret: str, stamp: str, body: bytes) -> str:
    return hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def _trust() -> ssl.SSLContext:
    context = ssl.create_default_context()
    if not context.cert_store_stats().get("x509_ca") and os.path.exists("/etc/ssl/cert.pem"):  # o Python do python.org vem sem certificados
        context.load_verify_locations("/etc/ssl/cert.pem")
    return context
