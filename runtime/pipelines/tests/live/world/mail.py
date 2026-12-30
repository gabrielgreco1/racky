"""A caixa de e-mail da dona da loja: as pastas, as duas portas (com TLS e sem) e a entrega de mensagens. Quem fala IMAP é `imap.py`."""

from __future__ import annotations

import datetime as dt
import re
import secrets
import socket
import ssl
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from tests.live.world import letters
from tests.live.world.business import DAY, DAYS, Business, Dice, midnight
from tests.live.world.imap import Talk
from tests.live.world.mime import Letter
from tests.live.world.site import Service, resolved
from tests.live.world.tls import HOST

_FOLDERS = {"INBOX": "", "Sent": "\\Sent", "Archive": "\\Archive", "Trash": "\\Trash"}


@dataclass
class Folder:
    name: str
    use: str
    validity: int
    letters: list[Letter] = field(default_factory=list)
    next: int = 1


class Mail:
    def __init__(self, business: Business, ports: tuple[int, int] = (0, 0), certificate: Path | None = None):
        self.host, self.user, self.password = resolved(HOST), "marina@northwindbikes.example", secrets.token_urlsafe(12)
        self.token = f"nwm_{secrets.token_urlsafe(32)}"
        self.business, self.lock = business, threading.RLock()
        born = midnight(business.today) - DAYS * DAY
        self.folders = {name: Folder(name, use, born + place) for place, (name, use) in enumerate(_FOLDERS.items())}
        self.folders["INBOX"].next = 8201  # caixa de quem já tem uns anos de e-mail
        self.doors = [_Door(self, "mail", ports[0])]
        if certificate:
            self.doors.append(_Door(self, "mail-tls", ports[1], certificate))
        self._places = 0
        for _ in range(DAYS):
            self.new_day()
        for letter in self.folders["INBOX"].letters:
            if letter.at < midnight(business.today) - 2 * DAY:
                letter.flags.add("\\Seen")

    def up(self) -> None:
        for door in self.doors:
            door.up()

    def down(self) -> None:
        for door in self.doors:
            door.down()

    def new_day(self, known: int = 0) -> None:
        """Entrega o que chega no próximo dia. `known`: a hora de verdade; carta nenhuma chega com data de antes da última leitura."""
        date = self.business.today - dt.timedelta(days=max(1, DAYS - self._places))
        for at, write in sorted(letters.of_day(self.business, date, self._places), key=lambda one: one[0]):
            self.deliver(write(at := self.after(max(at, known))), at=at)
        self._places += 1

    def after(self, at: int, folder: str = "INBOX") -> int:
        """`at`, ou um segundo depois da última carta: a ordem de chegada e a ordem das datas são a mesma."""
        box = self.folders[folder].letters
        return max(at, box[-1].at + 1) if box else at

    def deliver(self, raw: bytes | None = None, *, sender: str = "", subject: str = "", text: str = "", html: str = "",
                files: Iterable[tuple[str, bytes]] = (), folder: str = "INBOX", at: int | None = None) -> int:
        """Põe uma mensagem na caixa e devolve o UID. `raw` é a mensagem pronta; sem ela, é montada com o resto."""
        with self.lock:
            box, at = self.folders[folder], at or self.after(int(time.time()), folder)
            raw = raw or letters.compose(sender, subject, at, text, html=html, files=tuple(files))
            letter = Letter(box.next, re.sub(rb"(?<!\r)\n", b"\r\n", raw), at)
            box.letters.append(letter)
            box.next += 1 + Dice(self.business.seed, "uid", box.next).between(0, 2)  # caixa de verdade tem buracos: UID não é posição
            return letter.uid


class _Door(Service):
    patience = 1800.0  # a norma pede pelo menos meia hora de silêncio (RFC 3501, 5.4), e programa de e-mail conta com ela

    def __init__(self, mail: Mail, name: str, port: int, certificate: Path | None = None):
        super().__init__(port)
        self.mail, self.name, self._context = mail, name, None
        if certificate:
            self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self._context.load_cert_chain(certificate)

    def wrap(self, client: socket.socket) -> socket.socket:
        return self._context.wrap_socket(client, server_side=True, do_handshake_on_connect=False) if self._context else client

    def serve(self, client: socket.socket) -> None:
        if isinstance(client, ssl.SSLSocket):
            client.do_handshake()
        Talk(self.mail, client).run()
