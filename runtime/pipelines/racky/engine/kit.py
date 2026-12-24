"""O que todo pedaço do motor usa: o lugar, o relógio, trabalho em paralelo e gravação que confere a versão."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import threading
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

from racky import values
from racky.ports import ABSENT, Conflict, Place

DAY = 86400
KEEP = 30 * DAY          # por quanto tempo ficam `seen`, `feed`, `trace` e o que já foi avisado
GRACE = 30               # segundos depois do prazo de um trabalho até outro poder assumir
PIECE = 5 * 1024 * 1024  # tamanho de um arquivo

One = TypeVar("One")
Other = TypeVar("Other")


class Kit:
    def __init__(self, place: Place, now: Callable[[], float]):
        self.place, self.now = place, now
        self.files, self.state, self.queue, self.secrets, self.jobs = place.files, place.state, place.queue, place.secrets, place.jobs
        self._inside = threading.local()
        width = int(place.info.get("parallel") or 1)
        self._pool = ThreadPoolExecutor(width, "racky", initializer=lambda: setattr(self._inside, "on", True)) if width > 1 else None

    def each(self, do: Callable[[One], Other], items: Iterable[One]) -> list[Other]:
        """`do` em cada item, vários ao mesmo tempo onde o lugar é remoto. 500 linhas não podem virar 500 idas e voltas em fila.

        Só para idas ao lugar, nunca para rodar código de fora: na nuvem ele troca a saída do processo inteiro enquanto roda."""
        items = list(items)
        if self._pool is None or len(items) < 2 or getattr(self._inside, "on", False):  # um `each` dentro de outro travaria o grupo
            return [do(item) for item in items]
        return list(self._pool.map(do, items))

    def change(self, part: str, key: str, edit: Callable[[dict[str, Any]], dict[str, Any] | None], *, ttl: int | None = None) -> dict[str, Any]:
        """Lê, muda e grava; se alguém gravou no meio, começa de novo. `edit` devolve o documento novo, ou None para não mexer."""
        while True:
            doc = self.state.get(part, key)
            new = edit(dict(doc.data) if doc else {})
            if new is None:
                return doc.data if doc else {}
            try:
                self.state.put(part, key, new, expect=doc.version if doc else ABSENT, ttl=ttl)
                return new
            except Conflict:
                continue

    def close(self) -> None:
        if self._pool:
            self._pool.shutdown()


def digest(*parts: str, size: int = 16) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogatepass")).hexdigest()[:size]


def pieces(lines: Iterable[Any]) -> Iterator[bytes]:
    """JSON Lines em pedaços de até 5 MB. Meio emoji vira "?" (veja `legible`)."""
    piece, size = [], 0
    for line in lines:
        text = values.dumps(line).encode("utf-8", "replace")
        if piece and size + len(text) > PIECE:
            yield b"\n".join(piece) + b"\n"
            piece, size = [], 0
        piece.append(text)
        size += len(text) + 1
    if piece:
        yield b"\n".join(piece) + b"\n"


def legible(value: Any) -> Any:
    """Troca meio emoji (um texto que o app cortou no lugar errado) por "?": ele não cabe em UTF-8, e nada mais passaria pela fila."""
    return json.loads(json.dumps(value, ensure_ascii=False).encode("utf-8", "replace"))


def day(at: float) -> str:
    """O dia em UTC. É o nome da pasta em `raw/` e do contador em `count/day:<dia>`."""
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%d")


def stamp(at: float) -> str:
    """Com a fração do segundo: dois avisos seguidos do mesmo registro têm ordem."""
    return values.plain(dt.datetime.fromtimestamp(at, dt.timezone.utc))
