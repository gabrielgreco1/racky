"""O sim da pessoa. É o único lugar do Racky onde nasce um `Approval`, e só para o que ela teve na tela.

O que se aprova é `<id>/<hash>`: serve uma vez, só para a sessão que o recebeu, e só depois de um segundo. O clique que já vinha andando quando a tela
trocou não aprova o que ela não leu. Da página, o Mac confirma: uma aba aberta não prova que a pessoa está aqui.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence

from racky.control import words
from racky.control.gate import Who
from racky.control.parts import Parts
from racky.control.server import Problem
from racky.places.base import Approval

READ = 1.0       # segundos entre a tela mostrar e o sim valer
MOST = 2_000     # documentos lembrados; depois, os que chegaram há mais tempo saem
LINES = 40       # linhas que cabem no aviso do Mac
AUTOMATED = "Approvals are off while Racky is being automated. Approve it in a normal Racky window."
UNREAD = "Read it first, then approve it."


class Approvals:
    def __init__(self, parts: Parts):
        self._parts = parts
        self._shown: dict[tuple[Who, str], float] = {}      # (sessão, o quê) → quando chegou à tela dela pela primeira vez
        self._lock = threading.Lock()

    def offered(self, who: Who, what: str) -> None:
        if who.person:
            with self._lock:
                self._shown.setdefault((who, what), self._parts.now())
                while len(self._shown) > MOST:
                    del self._shown[next(iter(self._shown))]

    def take(self, who: Who, what: str, title: str, lines: Sequence[str]) -> Approval:
        self._allowed(who)
        with self._lock:
            now = self._parts.now()
            since = self._shown.get((who, what), now)
            if now - since <= READ:
                if since > now:
                    self._shown[who, what] = now   # o relógio do Mac voltou: sem isto o botão só valeria quando ele chegasse lá de novo
                raise Problem(UNREAD, 409)
            self._shown = {(one, shown): at for (one, shown), at in self._shown.items() if shown != what}
        try:
            self.confirm(who, title, lines)
        except Exception:
            self.offered(who, what)      # o documento continua na tela dela: pode tentar de novo
            raise
        return Approval(what.rpartition("/")[2], who.level, self._parts.now())

    def confirm(self, who: Who, title: str, lines: Sequence[str]) -> None:
        self._allowed(who)
        if who.level != "app":
            told = [words.short(line, 200) for line in lines]
            told = told if len(told) <= LINES else [*told[:LINES - 1], f"And {len(told) - LINES + 1} more. The page shows all of them."]
            if not self._parts.bridge.ask("person.confirm", {"title": words.short(title, 120), "lines": told})["ok"]:
                raise Problem("This was not confirmed on this Mac, so nothing changed.", 409)

    def _allowed(self, who: Who) -> None:
        who.must_be_person()
        if self._parts.dev.automation and not self._parts.dev.control:
            raise Problem(AUTOMATED, 403)
