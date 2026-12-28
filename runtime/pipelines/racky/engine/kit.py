"""O que todo pedaço do motor usa: o lugar, o relógio, trabalho em paralelo e gravação que confere a versão.

O estado e a fila que o motor usa são os do lugar com uma coisa a mais cada um, feita aqui para ninguém precisar lembrar: toda mensagem sai com a
versão de quem mandou, e toda gravação que a tela mostraria faz `meta/now` subir no fim do trabalho.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import hashlib
import json
import math
import secrets
import string
import threading
import time
import zoneinfo
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

from racky import values
from racky.ports import ABSENT, ANY, Conflict, Depth, Doc, Message, Place, PlaceError, Unavailable

DAY = 86400
KEEP = 30 * DAY          # por quanto tempo ficam `seen`, `feed`, `trace` e o que já foi avisado
GRACE = 30               # segundos depois do prazo de um trabalho até outro poder assumir
PIECE = 5 * 1024 * 1024  # tamanho de um arquivo
USED = "used:"           # `count/used:<dia>`: o que já andou hoje, para o teto
AGAIN = (0.1, 0.3, 0.9)  # segundos antes de repetir uma leitura que o lugar não respondeu
SOON = 5.0               # um lugar que levou mais que isto para dizer que não responde não está só tropeçando
DOWN = 10.0              # segundos sem insistir com um lugar que acabou de falhar todas as vezes

One = TypeVar("One")
Other = TypeVar("Other")


class Kit:
    def __init__(self, place: Place, now: Callable[[], float], *, version: Callable[[], str] = lambda: "", zone: Callable[[], str] = lambda: "UTC"):
        """`version` e `zone`: a do código que vale agora e o fuso do pipeline."""
        self.place, self.now, self._zone = place, now, zone
        self.files, self.secrets, self.jobs = place.files, place.secrets, place.jobs
        self.state, self.queue = _State(place, now), _Queue(place, version)
        self.person: Callable[[], str] = _person  # o id de quem chega pela primeira vez
        self._inside = threading.local()
        width = int(place.info.get("parallel") or 1)
        self._pool = ThreadPoolExecutor(width, "racky", initializer=lambda: setattr(self._inside, "on", True)) if width > 1 else None

    def each(self, do: Callable[[One], Other], items: Iterable[One]) -> list[Other]:
        """`do` em cada item, vários ao mesmo tempo onde o lugar é remoto. 500 linhas não podem virar 500 idas e voltas em fila.

        Só para idas ao lugar, nunca para rodar código de fora: na nuvem ele troca a saída do processo inteiro enquanto roda."""
        items = list(items)
        if self._pool is None or len(items) < 2 or getattr(self._inside, "on", False):  # um `each` dentro de outro travaria o grupo
            return [do(item) for item in items]
        here = [contextvars.copy_context() for _ in items]  # a versão do código e as mudanças anotadas são as de quem chamou
        return list(self._pool.map(lambda context, item: context.run(do, item), here, items))

    def change(self, part: str, key: str, edit: Callable[[dict[str, Any]], dict[str, Any] | None], *,
               ttl: int | Callable[[dict[str, Any]], int | None] | None = None) -> dict[str, Any]:
        """Lê, muda e grava; se alguém gravou no meio, começa de novo. `edit` devolve o documento novo, ou None para não mexer."""
        while True:
            doc = self.state.get(part, key)
            new = edit(dict(doc.data) if doc else {})
            if new is None:
                return doc.data if doc else {}
            try:
                self.state.put(part, key, new, expect=doc.version if doc else ABSENT, ttl=ttl(new) if callable(ttl) else ttl)
                return new
            except Conflict:
                continue

    def day(self, at: float | None = None) -> str:
        """O dia deste instante, ou o de agora, no fuso do pipeline: o de `ctx.day`, dos contadores e do teto."""
        return day(self.now() if at is None else at, self._zone())

    def ahead(self, at: float) -> bool:
        """Esta hora ainda vai chegar. Nada aqui espera mais de um dia: uma hora mais longe foi marcada com a data do Mac adiantada, e esperar por ela
        pararia o pipeline calado."""
        return 0 < at - self.now() <= DAY

    def later(self, message: Message, seconds: float) -> None:
        """Volta daqui a pouco sem que nada tenha dado errado: ainda não era a hora, ou outro está nisso. É uma mensagem nova, porque a fila conta
        as entregas da mesma, e quem só espera acabaria na fila morta."""
        self.queue.send([message.body], delay=max(0, math.ceil(seconds)))
        self.queue.ack(message)

    @contextlib.contextmanager
    def within(self, deadline: float) -> Iterator[None]:
        """O que é lido aqui dentro só espera para tentar de novo se ainda couber antes desta hora."""
        before = _until.set(deadline)
        try:
            yield
        finally:
            _until.reset(before)

    @contextlib.contextmanager
    def telling(self) -> Iterator[Told]:
        """Soma 1 em `meta/now` no fim, se aqui dentro mudou alguma coisa que a tela mostra. É a única ficha que ela olha de tempos em tempos."""
        if _told.get() is not None:  # por dentro de outro: quem conta é ele
            yield Told()
            return
        told = Told()
        before = _told.set(told)
        try:
            yield told
        finally:
            _told.reset(before)
            if told.changed:
                with contextlib.suppress(PlaceError):  # a próxima mudança avisa por esta, e o relógio olha tudo de tempos em tempos
                    told.now = self.place.state.add("meta", "now", {"n": 1})["n"]

    def close(self) -> None:
        if self._pool:
            self._pool.shutdown()


class Told:
    """O que um trabalho mudou: `now` é o número a que `meta/now` chegou por causa dele."""

    def __init__(self) -> None:
        self.changed, self.now = False, None


_told: contextvars.ContextVar[Told | None] = contextvars.ContextVar("racky-told", default=None)
_until: contextvars.ContextVar[float] = contextvars.ContextVar("racky-until", default=math.inf)


class _State:
    """O State do lugar, anotando o que muda. Trava, batida do relógio e contagem do teto não aparecem em tela nenhuma.

    Uma leitura que o lugar não respondeu é repetida aqui mesmo: refazer o trabalho inteiro por causa dela pede centenas de leituras seguidas sem nenhuma
    falha, e isso não acaba nunca. Uma gravação, nunca: a que ficou sem resposta pode ter valido, e quem sabe conferir é quem gravou."""

    def __init__(self, place: Place, now: Callable[[], float]):
        self._place, self._now = place, now
        self.sleep: Callable[[float], None] = time.sleep
        self._down = -math.inf  # quando ele falhou todas as vezes: se está mesmo fora do ar, cada leitura desiste logo

    def get(self, part: str, key: str) -> Doc | None:
        return self.steady(lambda: self._place.state.get(part, key))

    def list(self, part: str, *, after: str = "", until: str | None = None, limit: int = 100) -> list[Doc]:
        return self.steady(lambda: self._place.state.list(part, after=after, until=until, limit=limit))

    def steady(self, do: Callable[[], Other]) -> Other:
        """Insiste um pouco com o que, refeito, dá no mesmo: uma leitura, ou uma gravação de quem confere se a dele já valeu. Só quando o lugar não
        respondeu, e nunca além da hora de `Kit.within`."""
        began = time.monotonic()
        for wait in AGAIN:
            try:
                return do()
            except Unavailable as error:
                now = self._now()
                if 0 <= now - self._down < DOWN or time.monotonic() - began > SOON or (error.retry_after or 0) > wait or now + wait >= _until.get():
                    raise
            self.sleep(wait)
        try:
            return do()
        except Unavailable:
            self._down = self._now()
            raise

    def put(self, part: str, key: str, data: Mapping[str, Any], *, expect: Any = ANY, ttl: int | None = None) -> str:
        version = self._place.state.put(part, key, data, expect=expect, ttl=ttl)
        self._changed(part, key)
        return version

    def add(self, part: str, key: str, amounts: Mapping[str, int], *, ttl: int | None = None) -> dict[str, Any]:
        found = self._place.state.add(part, key, amounts, ttl=ttl)
        self._changed(part, key)
        return found

    def delete(self, part: str, key: str, *, expect: Any = ANY) -> None:
        self._place.state.delete(part, key, expect=expect)
        self._changed(part, key)

    def tidy(self, now: float) -> int:
        return self._place.state.tidy(now)

    def _changed(self, part: str, key: str) -> None:
        told = _told.get()
        if told and part != "lock" and (part, key) != ("meta", "health") and not (part == "count" and key.startswith(USED)):
            told.changed = True


class _Queue:
    """A fila do lugar, com a versão de quem manda em cada mensagem: quem recebe uma de outra versão relê a ficha antes de trabalhar."""

    def __init__(self, place: Place, version: Callable[[], str]):
        self._place, self._version = place, version

    def send(self, bodies: Sequence[Mapping[str, Any]], *, delay: int = 0) -> None:
        code = self._version()
        self._place.queue.send([{**body, "code": code} if code else dict(body) for body in bodies], delay=delay)

    def receive(self, limit: int, lease: int) -> list[Message]:
        return self._place.queue.receive(limit, lease)

    def ack(self, message: Message) -> None:
        self._place.queue.ack(message)

    def retry(self, message: Message, delay: int) -> None:
        self._place.queue.retry(message, delay)

    def depth(self) -> Depth:
        return self._place.queue.depth()

    def dead(self, limit: int) -> list[Message]:
        return self._place.queue.dead(limit)

    def redrive(self, limit: int) -> int:
        return self._place.queue.redrive(limit)


def _person() -> str:
    return "c_" + "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(16))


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


def day(at: float, zone: str = "UTC") -> str:
    """O dia naquele fuso. As pastas de `raw/` e `logs/` são em UTC; o que a pessoa lê é `Kit.day`."""
    return dt.datetime.fromtimestamp(at, dt.timezone.utc if zone == "UTC" else zoneinfo.ZoneInfo(zone)).strftime("%Y-%m-%d")


def midnight(at: float, zone: str) -> float:
    """Quando começa o dia seguinte naquele fuso."""
    there = zoneinfo.ZoneInfo(zone)
    return dt.datetime.combine(dt.datetime.fromtimestamp(at, there).date() + dt.timedelta(days=1), dt.time(), there).timestamp()


def stamp(at: float) -> str:
    """Com a fração do segundo: dois avisos seguidos do mesmo registro têm ordem."""
    return values.plain(dt.datetime.fromtimestamp(at, dt.timezone.utc))
