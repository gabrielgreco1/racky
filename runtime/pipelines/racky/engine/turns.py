"""Uma volta por vez, e sempre até o fim.

`lock/<nome>` guarda quem está na volta, até quando, e COM O QUÊ (`items`). Quem encontra uma volta que morreu refaz a mesma, com o mesmo número e os
mesmos itens. Por isso quem soma alguma coisa numa volta grava o número dela junto: na repetição, o que já somou fica como está.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from racky.engine.kit import Kit
from racky.ports import ABSENT, Conflict, PlaceError


@dataclass(slots=True)
class Turn:
    name: str
    number: int
    items: list[Any]
    kept: dict[str, Any]  # o que as voltas anteriores deixaram anotado
    version: str
    again: bool           # alguém já começou esta, e pode ter feito uma parte


class Turns:
    def __init__(self, kit: Kit):
        self._kit = kit

    def begin(self, name: str, find: Callable[[dict[str, Any]], list[Any]], until: float) -> Turn | None:
        """None: outro está na volta, ou não há nada a fazer. `find` recebe as anotações e diz os itens."""
        state = self._kit.state
        doc = state.get("lock", name)
        kept = dict(doc.data) if doc else {}
        if max(kept.pop("until", 0), kept.pop("wait", 0)) > self._kit.now():
            return None
        number, left = kept.pop("turn", 0), kept.pop("items", None)
        items = left or find(kept)
        if not items:
            return None
        number += not left
        try:
            version = state.put("lock", name, {**kept, "turn": number, "until": until, "items": items}, expect=doc.version if doc else ABSENT)
        except Conflict:
            return None
        return Turn(name, number, items, kept, version, bool(left))

    @contextlib.contextmanager
    def care(self, turn: Turn) -> Iterator[None]:
        """O trabalho de uma volta. Se parar com um erro, a mesma volta pode ser refeita já, sem esperar o prazo."""
        try:
            yield
        except Exception:
            with contextlib.suppress(PlaceError):  # o erro que importa é o que está subindo
                self._kit.state.put("lock", turn.name, {**turn.kept, "turn": turn.number, "until": 0, "items": turn.items}, expect=turn.version)
            raise

    def end(self, turn: Turn, **notes: Any) -> None:
        """Solta a trava. Uma anotação com None some."""
        self._leave(turn, notes)

    def rest(self, turn: Turn, until: float, *, same: bool, **notes: Any) -> None:
        """Não deu agora. A partir de `until` vem outra volta, com o que houver então. `same`: alguém já somou esta, e só ela mesma pode terminá-la."""
        self._leave(turn, {**notes, "wait": until, "items": turn.items if same else None})

    def busy(self, name: str) -> float:
        """Quantos segundos até a volta de outro vencer; 0 quando ninguém está nela. Quem sai porque outro está na volta precisa voltar depois
        disso, ou ter quem volte por ele: o outro pode ter morrido."""
        doc = self._kit.state.get("lock", name)
        return max(0.0, doc.data["until"] - self._kit.now()) if doc else 0.0

    def hurry(self, name: str) -> None:
        """O que fazia esta volta esperar já passou."""
        self._kit.change("lock", name, lambda old: {**old, "wait": 0} if old.get("wait") else None)

    def _leave(self, turn: Turn, notes: dict[str, Any]) -> None:
        kept = {name: value for name, value in {**turn.kept, **notes}.items() if value is not None}
        with contextlib.suppress(Conflict):  # o prazo venceu e outro assumiu esta volta: quem termina é ele
            self._kit.state.put("lock", turn.name, {**kept, "turn": turn.number, "until": 0}, expect=turn.version)
