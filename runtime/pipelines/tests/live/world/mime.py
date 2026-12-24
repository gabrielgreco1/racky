"""Uma mensagem guardada na caixa, e os pedaços dela que o IMAP sabe pedir: `BODY[1.2]`, cabeçalhos, envelope e estrutura.

Os bytes são sempre os que chegaram: remontar pela biblioteca do Python muda tamanho e quebra de linha, e cliente sério confere os dois.
"""

from __future__ import annotations

import datetime as dt
import email
import re
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.message import Message
from email.utils import getaddresses
from functools import cached_property

from tests.live.world.business import ZONE

MONTHS = ("", *"Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())


class Bad(ValueError):
    """O que o cliente pediu não faz sentido. O texto é para ele."""


@dataclass
class Letter:
    uid: int
    raw: bytes
    at: int
    flags: set[str] = field(default_factory=set)

    @cached_property
    def part(self) -> Part:
        return Part(self.raw)

    def header(self, name: str) -> str:
        """O cabeçalho como a pessoa lê, em minúsculas: é assim que a busca compara."""
        return " ".join(str(make_header(decode_header(value))) for value in self.part.info.get_all(name, [])).lower()

    @cached_property
    def words(self) -> str:
        texts = (part for part in email.message_from_bytes(self.raw).walk() if part.get_content_maintype() == "text")
        return "\n".join(_decoded(part) for part in texts).lower()


class Part:
    """Um pedaço da mensagem, com os cabeçalhos dele e os pedaços que ele tem dentro."""

    def __init__(self, raw: bytes):
        head, gap, self.body = raw.partition(b"\r\n\r\n")
        self.raw, self.head = raw, head + gap
        self.info: Message = email.message_from_bytes(self.head)
        self.main, _, self.sub = self.info.get_content_type().partition("/")
        self.parts: list[Part] = []
        if self.main == "multipart":
            mark = b"--" + (self.info.get_boundary() or "").encode()
            pieces = re.split(rb"(?:^|\r\n)" + re.escape(mark) + rb"(?:--)?[ \t]*(?=\r\n|$)", self.body)
            self.parts = [Part(piece[2:]) for piece in pieces[1:-1]]
        elif self.main == "message":
            self.parts = [Part(self.body)]

    def find(self, numbers: list[int]) -> Part | None:
        """O pedaço `1.2`. Dentro de uma mensagem anexada a conta recomeça; numa mensagem sem partes, a 1 é o próprio texto."""
        here, whole = self, True  # `whole`: estamos numa mensagem inteira, e não num pedaço
        for number in numbers:
            if here.main == "message":
                here, whole = here.parts[0], True
            if here.main == "multipart":
                if not 1 <= number <= len(here.parts):
                    return None
                here, whole = here.parts[number - 1], False
            elif number == 1 and whole:
                whole = False
            else:
                return None
        return here


def reads(name: str) -> bool:
    """Ler o corpo sem `PEEK` marca a carta como lida."""
    return bool(re.match(r"BODY\[|RFC822$|RFC822\.TEXT$", name, re.I))


def item(letter: Letter, name: str) -> bytes:
    upper = name.upper()
    if upper == "UID":
        return b"UID %d" % letter.uid
    if upper == "FLAGS":
        return f"FLAGS ({' '.join(sorted(letter.flags))})".encode()
    if upper == "INTERNALDATE":
        at = dt.datetime.fromtimestamp(letter.at, ZONE)
        return f'INTERNALDATE "{at.day:2d}-{MONTHS[at.month]}-{at:%Y %H:%M:%S %z}"'.encode()
    if upper == "RFC822.SIZE":
        return b"RFC822.SIZE %d" % len(letter.raw)
    if upper == "ENVELOPE":
        return b"ENVELOPE " + _envelope(letter.part.info)
    if upper in ("BODY", "BODYSTRUCTURE"):
        return upper.encode() + b" " + _structure(letter.part, upper == "BODYSTRUCTURE")
    old = {"RFC822": "", "RFC822.HEADER": "HEADER", "RFC822.TEXT": "TEXT"}
    if upper in old:
        return upper.encode() + b" " + _literal(_section(letter.part, old[upper]))
    found = re.fullmatch(r"BODY(?:\.PEEK)?\[(.*)\](?:<(\d+)\.(\d+)>)?", name, re.I | re.S)
    if not found:
        raise Bad(f"Unknown item {name[:30]}.")
    data, start = _section(letter.part, found[1]), ""
    if found[2]:
        start = f"<{found[2]}>"
        data = None if data is None else data[int(found[2]):int(found[2]) + int(found[3])]
    return f"BODY[{found[1]}]{start} ".encode() + _literal(data)


def _section(message: Part, section: str) -> bytes | None:
    """Os bytes de `BODY[section]`, ou None quando a mensagem não tem esse pedaço."""
    found = re.fullmatch(r"((?:\d+\.)*\d+)?\.?(HEADER\.FIELDS\.NOT|HEADER\.FIELDS|HEADER|TEXT|MIME)?(?: \((.*)\))?", section, re.I | re.S)
    if not found:
        raise Bad("Unknown section.")
    numbers, what = [int(one) for one in found[1].split(".")] if found[1] else [], (found[2] or "").upper()
    part = message.find(numbers)
    if part is None:
        return None
    if not what:
        return part.body if numbers else part.raw
    if what == "MIME":
        return part.head if numbers else None
    if numbers:  # HEADER e TEXT de um pedaço só existem quando ele é outra mensagem
        if part.main != "message":
            return None
        part = part.parts[0]
    if what == "TEXT":
        return part.body
    if what == "HEADER":
        return part.head
    asked = {name.strip('"').lower() for name in (found[3] or "").split()}
    lines = re.findall(rb"[^\r\n:]+:.*?\r\n(?![ \t])", part.head, re.S)
    return b"".join(line for line in lines if (line.partition(b":")[0].decode().lower() in asked) is (what == "HEADER.FIELDS")) + b"\r\n"


def _literal(data: bytes | None) -> bytes:
    return b"NIL" if data is None else b"{%d}\r\n%s" % (len(data), data)


def _text(value: str | None) -> bytes:
    """Um texto entre aspas; com acento ou quebra de linha só cabe num literal."""
    if value is None:
        return b"NIL"
    value = re.sub(r"\r?\n(?=[ \t])", "", value)
    return b'"' + re.sub(r'(["\\])', r"\\\1", value).encode() + b'"' if value.isascii() and "\n" not in value else _literal(value.encode())


def _envelope(info: Message) -> bytes:
    def people(name: str) -> bytes:
        found = [(_text(real or None), *map(_text, address.rpartition("@")[::2])) for real, address in getaddresses(info.get_all(name, []))]
        return b"(%s)" % b"".join(b"(%s NIL %s %s)" % one for one in found) if found else b"NIL"
    sender = people("from")
    return b"(%s)" % b" ".join((_text(info["date"]), _text(info["subject"]), sender, people("sender") if info["sender"] else sender,
                                people("reply-to") if info["reply-to"] else sender, people("to"), people("cc"), people("bcc"),
                                _text(info["in-reply-to"]), _text(info["message-id"])))


def _structure(part: Part, more: bool) -> bytes:
    """`BODYSTRUCTURE`: a árvore da mensagem sem o conteúdo. `more` acrescenta o nome do anexo, que `BODY` não tem."""
    kind, details = _fields(part.info.get("content-type", "text/plain; charset=us-ascii"))
    shape = b"NIL"
    if part.info["content-disposition"]:
        shape = b"(%s %s)" % _fields(part.info["content-disposition"])
    if part.main == "multipart":
        end = b" %s %s NIL NIL" % (details, shape) if more else b""
        return b"(%s %s%s)" % (b"".join(_structure(one, more) for one in part.parts), _text(part.sub), end)
    coding = part.info.get("content-transfer-encoding", "7bit")
    items = [_text(part.main), _text(part.sub), details, _text(part.info["content-id"]), b"NIL", _text(coding), b"%d" % len(part.body)]
    if part.main == "message":
        items += [_envelope(part.parts[0].info), _structure(part.parts[0], more)]
    if part.main in ("text", "message"):
        items.append(b"%d" % part.body.count(b"\n"))
    return b"(%s)" % b" ".join(items + [b"NIL", shape, b"NIL", b"NIL"] * more)


def _fields(value: str) -> tuple[bytes, bytes]:
    """`attachment; filename="a.csv"` → o tipo e os pares, como a mensagem os escreveu."""
    pairs = re.findall(r';\s*([^\s=;]+)\s*=\s*("(?:[^"\\]|\\.)*"|[^\s;]+)', value)
    flat = [_text(text.strip('"')) for pair in pairs for text in pair]
    return _text(value.partition(";")[0].strip()), b"(%s)" % b" ".join(flat) if flat else b"NIL"


def _decoded(part: Message) -> str:
    data = part.get_payload(decode=True)
    return data.decode(part.get_content_charset("utf-8"), "replace") if isinstance(data, bytes) else ""
