"""A conversa IMAP4rev1 de uma conexão: o bastante para o `imaplib` e para um cliente escrito à mão, com os erros de um servidor de verdade.

Só lê e marca (`STORE`): não há comando que apague, copie ou envie.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import secrets
import socket
from collections.abc import Callable, Iterator
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any

from tests.live.world.business import ZONE
from tests.live.world.mime import MONTHS, Bad, Letter, item, reads
from tests.live.world.tls import HOST

if TYPE_CHECKING:
    from tests.live.world.mail import Folder, Mail

CAPABILITY = "IMAP4rev1 LITERAL+ SASL-IR ID IDLE NAMESPACE UNSELECT SPECIAL-USE AUTH=PLAIN AUTH=XOAUTH2"
LARGEST = 1024 * 1024  # literal que o cliente pode mandar
# O que cada comando aceita: s é uma palavra, l uma lista de palavras, n uma lista com outras dentro. Os que não estão aqui, nada.
_SHAPES = {"ID": "[sl]", "LOGIN": "ss", "AUTHENTICATE": "ss?", "LIST": "l?ss", "LSUB": "ss", "STATUS": "sl", "SELECT": "sl?",
           "EXAMINE": "sl?", "SEARCH": "[sln]+", "FETCH": "s[sl]", "STORE": "ss(l|s+)"}
_MARKS = ("\\Answered", "\\Flagged", "\\Deleted", "\\Seen", "\\Draft")
_FIRST = {"CAPABILITY", "NOOP", "LOGOUT", "ID", "LOGIN", "AUTHENTICATE"}
_OPEN = {"SEARCH", "FETCH", "STORE", "CLOSE", "UNSELECT", "CHECK"}
_MACROS = {"FAST": ["FLAGS", "INTERNALDATE", "RFC822.SIZE"], "ALL": ["FLAGS", "INTERNALDATE", "RFC822.SIZE", "ENVELOPE"],
           "FULL": ["FLAGS", "INTERNALDATE", "RFC822.SIZE", "ENVELOPE", "BODY"]}
_TOKEN = re.compile(
    rb'\s*(?:(?P<open>\()|(?P<close>\))|"(?P<text>(?:[^"\\]|\\.)*)"|(?P<literal>\0)|(?P<atom>(?:[^\s()"\0\[]|\[[^\]]*\])+))')


class _No(Exception):
    """O comando faz sentido, e a resposta é não."""


class Talk:
    """Uma conexão. `known` é quantas cartas da pasta aberta o cliente já sabe que existem."""

    def __init__(self, mail: Mail, client: socket.socket):
        self.mail, self.client, self.buffer = mail, client, b""
        self.signed_in = self.over = self.read_only = False
        self.folder: Folder | None = None
        self.known = 0

    def run(self) -> None:
        self._say(f"* OK [CAPABILITY {CAPABILITY}] {HOST} ready")
        while not self.over:
            text, literals = self._command()
            tag, _, rest = text.decode("latin-1").partition(" ")
            try:
                self._say(f"{tag} OK {self._do(_words(rest.encode('latin-1'), literals))}")
            except _No as why:
                self._say(f"{tag} NO {why}")
            except (ValueError, IndexError) as why:  # argumento que falta, sobra ou não é número
                self._say(f"{tag or '*'} BAD {why if isinstance(why, Bad) else 'Wrong arguments.'}")

    def _do(self, words: list[Any]) -> str:
        name = str(words.pop(0)).upper()
        by_uid = name == "UID"
        if by_uid:
            name = str(words.pop(0)).upper()
        work = getattr(self, f"do_{name.lower()}", None)
        if work is None or (by_uid and name not in ("SEARCH", "FETCH", "STORE")):
            raise Bad("Unknown command.")
        if not self.signed_in and name not in _FIRST:
            raise _No("Sign in first.")
        if name in _OPEN and self.folder is None:
            raise Bad("Select a mailbox first.")
        shape = "".join("s" if isinstance(one, str) else "l" if all(isinstance(word, str) for word in one) else "n" for one in words)
        if not re.fullmatch(_SHAPES.get(name, ""), shape):
            raise Bad("Wrong arguments.")
        self._news()
        return work(words, by_uid) if name in ("SEARCH", "FETCH", "STORE") else work(words)

    def _news(self) -> bool:
        if self.folder is None or len(self.folder.letters) == self.known:
            return False
        self.known = len(self.folder.letters)
        self._say(f"* {self.known} EXISTS")
        return True

    # Bytes
    def _say(self, line: str | bytes) -> None:
        self.client.sendall((line.encode() if isinstance(line, str) else line) + b"\r\n")

    def _more(self) -> None:
        got = self.client.recv(65536)
        if not got or len(self.buffer) > LARGEST + 65536:
            raise ConnectionError("gone")
        self.buffer += got

    def _line(self) -> bytes:
        while b"\n" not in self.buffer:
            self._more()
        line, _, self.buffer = self.buffer.partition(b"\n")
        return line.rstrip(b"\r")

    def _command(self) -> tuple[bytes, list[bytes]]:
        """Um comando inteiro. Literal (`{12}`, e 12 bytes na linha de baixo) vira um byte zero, que não existe em comando nenhum."""
        text, literals = b"", []
        while True:
            line = self._line()
            found = re.search(rb"\{(\d+)(\+?)\}$", line)
            if not found:
                return text + line, literals
            size = int(found[1])
            if size > LARGEST:
                raise ConnectionError("too large")
            if not found[2]:
                self._say("+ Ready")
            while len(self.buffer) < size:
                self._more()
            literals.append(self.buffer[:size])
            text, self.buffer = text + line[:found.start()] + b"\0", self.buffer[size:]

    # Entrar e sair
    def do_capability(self, words: list[Any]) -> str:
        self._say(f"* CAPABILITY {CAPABILITY}")
        return "Done."

    def do_noop(self, words: list[Any]) -> str:
        return "Done."

    do_check = do_noop

    def do_id(self, words: list[Any]) -> str:
        self._say("* ID NIL")
        return "Done."

    def do_logout(self, words: list[Any]) -> str:
        self.over = True
        self._say("* BYE See you soon.")
        return "Done."

    def do_login(self, words: list[Any]) -> str:
        user, password = words
        return self._enter(user, password, self.mail.password)

    def do_authenticate(self, words: list[Any]) -> str:
        kind = words.pop(0).upper()
        if kind not in ("PLAIN", "XOAUTH2"):
            raise _No("Use PLAIN or XOAUTH2.")
        if not words:
            self._say("+ ")
            words = [self._line().decode("latin-1")]
        if words[0] == "*":
            raise Bad("Cancelled.")
        try:
            said = base64.b64decode("" if words[0] == "=" else words[0], validate=True).decode()
        except ValueError:
            raise Bad("That is not base64.") from None
        if kind == "PLAIN":
            _, user, password = said.split("\0")
            return self._enter(user, password, self.mail.password)
        found = re.fullmatch("user=([^\1]*)\1auth=Bearer ([^\1]*)\1\1", said)
        if found and found[2] == self.mail.token:
            return self._enter(found[1], found[2], self.mail.token)
        self._say(b"+ " + base64.b64encode(json.dumps({"status": "401", "schemes": "bearer", "scope": "mail"}).encode()))
        self._line()  # o cliente responde uma linha vazia, e só então vem o NO
        raise _No("[AUTHENTICATIONFAILED] The access token is wrong or expired.")

    def _enter(self, user: str, said: str, right: str) -> str:
        if self.signed_in:
            raise Bad("Already signed in.")
        if user.lower() != self.mail.user or not secrets.compare_digest(said.encode(), right.encode()):
            raise _No("[AUTHENTICATIONFAILED] Wrong user or password.")
        self.signed_in = True
        return f"[CAPABILITY {CAPABILITY}] Signed in."

    # Pastas
    def do_namespace(self, words: list[Any]) -> str:
        self._say('* NAMESPACE (("" "/")) NIL NIL')
        return "Done."

    def do_list(self, words: list[Any], kind: str = "LIST") -> str:
        start, pattern = words[-2:]
        if not pattern:
            self._say(f'* {kind} (\\Noselect) "/" ""')
        right = re.compile(re.escape(start + pattern).replace(r"\*", ".*").replace("%", "[^/]*"), re.I)
        for folder in self.mail.folders.values():
            if right.fullmatch(folder.name):
                marks = " ".join(filter(None, ("\\HasNoChildren", folder.use)))
                self._say(f'* {kind} ({marks}) "/" "{folder.name}"')
        return "Done."

    def do_lsub(self, words: list[Any]) -> str:
        return self.do_list(words, "LSUB")

    def do_status(self, words: list[Any]) -> str:
        name, asked = words
        box = self._box(name)
        have = {"MESSAGES": len(box.letters), "RECENT": 0, "UIDNEXT": box.next, "UIDVALIDITY": box.validity,
                "UNSEEN": sum("\\Seen" not in one.flags for one in box.letters)}
        self._say(f'* STATUS "{box.name}" ({" ".join(f"{one.upper()} {have[one.upper()]}" for one in asked if one.upper() in have)})')
        return "Done."

    def do_select(self, words: list[Any], read_only: bool = False) -> str:
        self.folder = None  # mesmo quando a pasta nova não existe, a velha fecha
        box = self._box(words[0])
        unseen = next((place for place, one in enumerate(box.letters, 1) if "\\Seen" not in one.flags), None)
        self._say(f"* FLAGS ({' '.join(_MARKS)})")
        self._say(f"* OK [PERMANENTFLAGS ({'' if read_only else ' '.join(_MARKS)})] Flags.")
        self._say(f"* {len(box.letters)} EXISTS")
        self._say("* 0 RECENT")
        if unseen:
            self._say(f"* OK [UNSEEN {unseen}] First unseen.")
        self._say(f"* OK [UIDVALIDITY {box.validity}] UIDs valid.")
        self._say(f"* OK [UIDNEXT {box.next}] Next UID.")
        self.folder, self.read_only, self.known = box, read_only, len(box.letters)
        return f"[READ-{'ONLY' if read_only else 'WRITE'}] {box.name} selected."

    def do_examine(self, words: list[Any]) -> str:
        return self.do_select(words, read_only=True)

    def do_close(self, words: list[Any]) -> str:
        self.folder = None
        return "Done."

    do_unselect = do_close

    def _box(self, name: str) -> Folder:
        found = self.mail.folders.get("INBOX" if name.upper() == "INBOX" else name)
        if found is None:
            raise _No("[NONEXISTENT] There is no mailbox with this name.")
        return found

    def do_idle(self, words: list[Any]) -> str:
        """Fica quieto e avisa quando chega carta, até o cliente dizer DONE."""
        self._say("+ idling")
        before = self.client.gettimeout()
        self.client.settimeout(0.2)
        try:
            while b"\n" not in self.buffer:
                try:
                    self._more()
                except TimeoutError:
                    self._news()
        finally:
            self.client.settimeout(before)
        if self._line().strip().upper() != b"DONE":
            raise Bad("Say DONE.")
        return "Done."

    # Cartas
    def do_search(self, words: list[Any], by_uid: bool) -> str:
        if str(words[0]).upper() == "CHARSET":
            if str(words[1]).upper() not in ("UTF-8", "US-ASCII"):
                raise _No("[BADCHARSET (UTF-8)] Use UTF-8.")
            words = words[2:]
        right = self._all(words)
        self._say(" ".join(["* SEARCH", *(str(one.uid if by_uid else place) for place, one in self._letters() if right(place, one))]))
        return "Done."

    def do_fetch(self, words: list[Any], by_uid: bool) -> str:
        which, asked = words
        names = [asked] if isinstance(asked, str) else asked
        names = _MACROS.get(names[0].upper(), names)
        if by_uid and "UID" not in (name.upper() for name in names):
            names = ["UID", *names]
        for place, letter in self._chosen(which, by_uid):
            items = [item(letter, name) for name in names]
            if not self.read_only and "\\Seen" not in letter.flags and any(map(reads, names)):
                letter.flags.add("\\Seen")
                items.append(b"FLAGS (\\Seen)")
            self._say(b"* %d FETCH (%s)" % (place, b" ".join(items)))
        return "Done."

    def do_store(self, words: list[Any], by_uid: bool) -> str:
        which, how, flags = words[0], words[1].upper(), words[2:]
        if self.read_only:
            raise _No("This mailbox is open to read only.")
        marks = {mark for mark in _MARKS for flag in (flags[0] if isinstance(flags[0], list) else flags) if mark.lower() == flag.lower()}
        for place, letter in self._chosen(which, by_uid):
            letter.flags = letter.flags | marks if how[0] == "+" else letter.flags - marks if how[0] == "-" else marks
            if not how.endswith(".SILENT"):
                self._say(f"* {place} FETCH ({f'UID {letter.uid} ' if by_uid else ''}FLAGS ({' '.join(sorted(letter.flags))}))")
        return "Done."

    def _letters(self) -> list[tuple[int, Letter]]:
        assert self.folder
        return list(enumerate(self.folder.letters[:self.known], 1))

    def _chosen(self, which: str, by_uid: bool) -> Iterator[tuple[int, Letter]]:
        right = self._in(which, by_uid)
        return (pair for pair in self._letters() if right(*pair))

    def _in(self, which: str, by_uid: bool) -> Callable[[int, Letter], bool]:
        """`1:5,9,20:*`. O asterisco é a última carta, e `900:*` a inclui mesmo quando ela é a 850: está na norma e surpreende clientes."""
        if not re.fullmatch(r"(?:\d+|\*)(?::(?:\d+|\*))?(?:,(?:\d+|\*)(?::(?:\d+|\*))?)*", which):
            raise Bad("Wrong message set.")
        have = self._letters()
        last = (have[-1][1].uid if by_uid else len(have)) if have else 0
        ends = [[last if end == "*" else int(end) for end in part.split(":")] for part in which.split(",")]
        return lambda place, one: any(min(pair) <= (one.uid if by_uid else place) <= max(pair) for pair in ends)

    def _all(self, words: list[Any]) -> Callable[[int, Letter], bool]:
        tests = []
        while words:
            tests.append(self._test(words))
        return lambda place, one: all(test(place, one) for test in tests)

    def _test(self, words: list[Any]) -> Callable[[int, Letter], bool]:
        """A próxima condição de uma busca, tirada do começo de `words`."""
        word = words.pop(0)
        if isinstance(word, list):
            return self._all(word)
        name = word.upper()
        mark = f"\\{name.removeprefix('UN').title()}"
        if mark in _MARKS:
            return lambda _, one: (mark in one.flags) is not name.startswith("UN")
        if name in ("ALL", "OLD"):
            return lambda *_: True
        if name in ("NEW", "RECENT"):
            return lambda *_: False
        if name == "NOT":
            test = self._test(words)
            return lambda place, one: not test(place, one)
        if name == "OR":
            left, right = self._test(words), self._test(words)
            return lambda place, one: left(place, one) or right(place, one)
        if re.fullmatch(r"[\d*][\d*:,]*", name):
            return self._in(name, False)
        value = _text(words)
        if name in ("KEYWORD", "UNKEYWORD"):  # marca que a pessoa inventa: esta caixa não guarda nenhuma
            return lambda *_: name == "UNKEYWORD"
        if name == "UID":
            return self._in(value, True)
        if found := re.fullmatch("(SENT)?(SINCE|BEFORE|ON)", name):
            return _dated(bool(found[1]), found[2], value)
        if name in ("LARGER", "SMALLER"):
            size = int(value)
            return lambda _, one: len(one.raw) > size if name == "LARGER" else len(one.raw) < size
        if name == "HEADER":
            name, value = value, _text(words)
        elif name not in ("FROM", "TO", "CC", "BCC", "SUBJECT", "TEXT", "BODY"):
            raise Bad(f"Unknown search key {name[:20]}.")
        value = value.lower()
        if name in ("TEXT", "BODY"):
            return lambda _, one: value in one.words or (name == "TEXT" and any(value in one.header(key) for key in one.part.info.keys()))
        return lambda _, one: value in one.header(name) and name.lower() in map(str.lower, one.part.info.keys())


def _text(words: list[Any]) -> str:
    """O próximo valor de uma busca, que não pode ser uma lista."""
    if isinstance(words[0], list):
        raise Bad("Wrong arguments.")
    return words.pop(0)


def _words(text: bytes, literals: list[bytes]) -> list[Any]:
    """Um comando em pedaços; parênteses viram listas."""
    if text.count(b"\0") != len(literals):  # alguém falando TLS na porta sem TLS, por exemplo
        raise Bad("This line is not a command.")
    stack: list[list[Any]] = [[]]
    place, waiting = 0, iter(literals)
    text = text.rstrip()
    while place < len(text):
        found = _TOKEN.match(text, place)
        if not found:
            raise Bad("This line is not a command.")
        place, kind = found.end(), found.lastgroup
        if kind == "open":
            stack.append([])
        elif kind == "close":
            if len(stack) == 1:
                raise Bad("Unbalanced parentheses.")
            stack[-2].append(stack.pop())
        else:
            value = next(waiting) if kind == "literal" else found[kind or "atom"]
            if kind == "text":
                value = re.sub(rb"\\(.)", rb"\1", value)
            stack[-1].append(value.decode("utf-8", "replace"))
    if len(stack) > 1:
        raise Bad("Unbalanced parentheses.")
    return stack[0]


def _dated(sent: bool, how: str, text: str) -> Callable[[int, Letter], bool]:
    day, month, year = text.split("-")
    date = dt.date(int(year), MONTHS.index(month.title()), int(day))

    def test(_: int, one: Letter) -> bool:
        have = parsedate_to_datetime(one.part.info["date"]).date() if sent else dt.datetime.fromtimestamp(one.at, ZONE).date()
        return have >= date if how == "SINCE" else have < date if how == "BEFORE" else have == date
    return test
