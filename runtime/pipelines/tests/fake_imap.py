"""Um servidor IMAP de mentira em 127.0.0.1, com TLS de verdade. O certificado nasce no teste, feito pelo `openssl` da máquina.
E os e-mails de mentira dos testes de todas as caixas: `letter` e `xlsx`.

    with FakeImap() as server, server.reached():
        server.arrive(raw)                     # chega um e-mail na INBOX
        got = self.call("fetch", access={"values": {"host": "imap.example.com", "user": server.user, "password": server.password}})

`reached()` faz o nome `imap.example.com` trazer para cá e entrega ao motor um contexto de TLS que só confia neste certificado: a
conferência do nome e da validade continua ligada, e o código do conector não tem nenhuma chave para desligá-la.
"""

from __future__ import annotations

import atexit
import base64
import contextlib
import datetime as dt
import io
import os
import re
import shutil
import socket
import socketserver
import ssl
import subprocess
import tempfile
import threading
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

HOST = "imap.example.com"
OPENSSL = shutil.which("openssl")
_REQUEST = f"""[req]
distinguished_name = name
x509_extensions = extra
prompt = no
[name]
CN = {HOST}
[extra]
subjectAltName = DNS:{HOST}
basicConstraints = critical,CA:TRUE
keyUsage = critical,digitalSignature,keyCertSign
subjectKeyIdentifier = hash
"""
_made: list[tempfile.TemporaryDirectory] = []
_OPEN = "http://schemas.openxmlformats.org"
_SHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_TYPES = {"csv": "text/csv", "xlsx": _SHEET, "png": "image/png", "pdf": "application/pdf"}


def letter(*files: tuple[str, bytes], text: str = "The stock of today is attached.", html: str = "", **headers: str | None) -> bytes:
    """Um e-mail como ele viaja. Cada arquivo é `(nome, conteúdo)`; um cabeçalho com None não vai."""
    mail = EmailMessage()
    for name, value in {"From": "Stock Robot <stock@supplier.example>", "To": "ana@example.com", "Subject": "Daily stock",
                        "Message_ID": "<1@supplier.example>", **headers}.items():
        if value is not None:
            mail[name.replace("_", "-")] = value
    if text:
        mail.set_content(text)
    if html:
        (mail.add_alternative if text else mail.set_content)(html, subtype="html")
    for name, data in files:
        main, sub = _TYPES.get(name.rpartition(".")[2], "application/octet-stream").split("/")
        mail.add_attachment(data, maintype=main, subtype=sub, filename=name)
    return bytes(mail)


def xlsx(*rows: tuple) -> bytes:
    """Uma planilha com uma aba: o menor arquivo que o Excel abre."""
    def cell(place: str, value: object) -> str:
        if isinstance(value, (int, float)):
            return f'<c r="{place}"><v>{value}</v></c>'
        return f'<c r="{place}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'

    def relation(kind: str, target: str) -> str:
        return (f'<Relationships xmlns="{_OPEN}/package/2006/relationships"><Relationship Id="rId1" Target="{target}" '
                f'Type="{_OPEN}/officeDocument/2006/relationships/{kind}"/></Relationships>')
    lines = "".join(f'<row r="{y}">' + "".join(cell(f"{chr(65 + x)}{y}", one) for x, one in enumerate(row)) + "</row>"
                    for y, row in enumerate(rows, 1))
    main = f'xmlns="{_OPEN}/spreadsheetml/2006/main"'
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{_OPEN}/package/2006/content-types"><Default Extension="rels" '
                               'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
                               f'ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="{_SHEET}.main+xml"/>'
                               f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{_SHEET[:-5]}worksheet+xml"/></Types>',
        "_rels/.rels": relation("officeDocument", "xl/workbook.xml"),
        "xl/_rels/workbook.xml.rels": relation("worksheet", "worksheets/sheet1.xml"),
        "xl/workbook.xml": f'<workbook {main} xmlns:r="{_OPEN}/officeDocument/2006/relationships"><sheets>'
                           '<sheet name="Stock" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/worksheets/sheet1.xml": f"<worksheet {main}><sheetData>{lines}</sheetData></worksheet>",
    }
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w", zipfile.ZIP_DEFLATED) as book:
        for name, text in parts.items():
            book.writestr(name, '<?xml version="1.0" encoding="UTF-8"?>' + text)
    return made.getvalue()


def certificate() -> tuple[Path, Path]:
    """(certificado, chave) de `imap.example.com`, feitos uma vez por execução dos testes e apagados no fim."""
    if not _made:
        folder = tempfile.TemporaryDirectory()
        place = Path(folder.name)
        (place / "request.cnf").write_text(_REQUEST)
        subprocess.run([OPENSSL, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-config", place / "request.cnf",
                        "-keyout", place / "key.pem", "-out", place / "cert.pem"], check=True, capture_output=True, timeout=30)
        _made.append(folder)
        atexit.register(folder.cleanup)
    place = Path(_made[0].name)
    return place / "cert.pem", place / "key.pem"


@dataclass
class Mail:
    uid: int
    raw: bytes
    at: dt.datetime
    read: bool = False


@dataclass
class Folder:
    validity: int = 3857529045
    next: int = 4391
    mails: list[Mail] = field(default_factory=list)

    def number_again(self) -> None:
        """O que acontece quando a caixa é refeita: UIDVALIDITY novo e todos os UIDs trocados."""
        self.validity += 1
        for uid, one in enumerate(self.mails, 1):
            one.uid = uid
        self.next = len(self.mails) + 1


class FakeImap:
    def __init__(self, folders: tuple[str, ...] = ("INBOX",)):
        self.user, self.password, self.token = "ana@example.com", "app-password-1", "token-1"
        self.folders = {name: Folder() for name in folders}
        self.capabilities = "IMAP4rev1 SASL-IR AUTH=PLAIN AUTH=XOAUTH2"
        self.seen: list[str] = []         # os comandos que chegaram, sem senha
        self.refuse = ""                  # resposta de "NO" para qualquer login
        self.cut_after: int | None = None  # derruba a conexão depois de N e-mails lidos inteiros
        self.uid_last = False             # alguns servidores põem o UID depois do texto
        self.next_known = True            # servidores muito velhos não dizem UIDNEXT
        self.between: str | None = "/"    # o sinal entre uma pasta e a de dentro. None é caixa sem isso: NIL no lugar, e nomes sem aspas
        self.then: dict[str, Callable[[], object]] = {}  # comando → o que acontece na caixa logo depois dele, uma vez

    def arrive(self, raw: bytes, at: str = "2026-12-23T12:05:00+00:00", folder: str = "INBOX") -> int:
        place = self.folders[folder]
        place.mails.append(Mail(place.next, raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"), dt.datetime.fromisoformat(at)))
        place.next += 1
        return place.next - 1

    def __enter__(self) -> "FakeImap":
        outer = self
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*certificate())

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                self.request.settimeout(60)
                with contextlib.suppress(OSError):  # quem recusa o certificado desliga no meio
                    with context.wrap_socket(self.request, server_side=True) as line:
                        _Session(outer, line).run()

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    @contextlib.contextmanager
    def reached(self, trusted: bool = True) -> Iterator[None]:
        real = socket.getaddrinfo

        def find(host: str, port: int, *rest: object, **more: object) -> list[tuple]:
            if host != "127.0.0.1" and (host, port) != (HOST, 993):
                raise AssertionError(f"unexpected call to {host}:{port}")
            return real("127.0.0.1", port if host == "127.0.0.1" else self.port, *rest, **more)
        context = ssl.create_default_context(cafile=certificate()[0]) if trusted else ssl.create_default_context()
        with (mock.patch("socket.getaddrinfo", find), mock.patch("racky.http.tls", lambda: context),
              mock.patch.dict(os.environ, {"https_proxy": "", "HTTPS_PROXY": ""})):
            yield


class _Session:
    """Uma conexão. Fala só o pedaço do RFC 9051 que um leitor de e-mail usa, e recusa o resto como um servidor de verdade."""

    def __init__(self, server: FakeImap, line: ssl.SSLSocket):
        self.server, self.line, self.file = server, line, line.makefile("rb")
        self.folder: Folder | None = None
        self.quiet = True  # aberta com EXAMINE: ler não marca como lido

    def say(self, text: str | bytes) -> None:
        self.line.sendall((text.encode() if isinstance(text, str) else text) + b"\r\n")

    def run(self) -> None:
        self.say("* OK ready")
        with self.file:
            while words := self.file.readline().decode().rstrip("\r\n"):
                tag, _, rest = words.partition(" ")
                name, _, rest = rest.partition(" ")
                if name.upper() == "UID":
                    sub, _, rest = rest.partition(" ")
                    name = f"UID {sub}"
                name = name.upper()
                self.server.seen.append(name if name in ("LOGIN", "AUTHENTICATE") else f"{name} {rest}".strip())
                answer = getattr(self, "do_" + name.lower().replace(" ", "_"), None)
                if answer is None:
                    self.say(f"{tag} BAD unknown command")
                elif answer(tag, rest) == "bye":
                    return
                self.server.then.pop(name, int)()

    # Entrar ----------------------------------------------------------------------------------------------------------------------
    def do_capability(self, tag: str, _: str) -> None:
        self.say(f"* CAPABILITY {self.server.capabilities}")
        self.say(f"{tag} OK done")

    def do_login(self, tag: str, rest: str) -> None:
        user, password = (_unquote(one) for one in re.findall(r'"(?:[^"\\]|\\.)*"|\S+', rest))
        self._enter(tag, user == self.server.user and password == self.server.password)

    def do_authenticate(self, tag: str, rest: str) -> None:
        how, _, first = rest.partition(" ")
        if f"AUTH={how.upper()}" not in self.server.capabilities.split():
            return self.say(f"{tag} NO unsupported mechanism")
        if not first:
            self.say("+ ")
            first = self.file.readline().decode().strip()
        said = base64.b64decode(first).decode()
        if how.upper() == "PLAIN":
            return self._enter(tag, said == f"\0{self.server.user}\0{self.server.password}")
        good = said == f"user={self.server.user}\1auth=Bearer {self.server.token}\1\1"
        if not good:  # o erro vem como um desafio, e só depois da resposta vazia chega o NO
            self.say(b"+ " + base64.b64encode(b'{"status":"401","schemes":"bearer","scope":"https://mail.google.com/"}'))
            self.file.readline()
        return self._enter(tag, good)

    def _enter(self, tag: str, good: bool) -> None:
        if self.server.refuse or not good:
            return self.say(f"{tag} NO {self.server.refuse or '[AUTHENTICATIONFAILED] Invalid credentials'}")
        return self.say(f"{tag} OK signed in")

    def do_logout(self, tag: str, _: str) -> str:
        self.say("* BYE see you")
        self.say(f"{tag} OK done")
        return "bye"

    # Pastas ----------------------------------------------------------------------------------------------------------------------
    def do_list(self, tag: str, _: str) -> None:
        for name in self.server.folders:
            between, quoted = (one.replace("\\", "\\\\") for one in (self.server.between or "", name))
            self.say(f'* LIST (\\HasNoChildren) "{between}" "{quoted}"' if between else f"* LIST (\\HasNoChildren) NIL {name}")
        self.say(f"{tag} OK done")

    def do_examine(self, tag: str, rest: str, quiet: bool = True) -> None:
        name = _unquote(rest)
        self.folder, self.quiet = self.server.folders.get("INBOX" if name.upper() == "INBOX" else name), quiet
        if self.folder is None:
            return self.say(f"{tag} NO [NONEXISTENT] Unknown Mailbox")
        self.say(f"* {len(self.folder.mails)} EXISTS")
        self.say(f"* OK [UIDVALIDITY {self.folder.validity}] UIDs valid")
        if self.server.next_known:
            self.say(f"* OK [UIDNEXT {self.folder.next}] Predicted next UID")
        return self.say(f"{tag} OK [{'READ-ONLY' if quiet else 'READ-WRITE'}] selected")

    def do_select(self, tag: str, rest: str) -> None:
        self.do_examine(tag, rest, quiet=False)

    # Ler -------------------------------------------------------------------------------------------------------------------------
    def do_uid_search(self, tag: str, rest: str) -> None:
        words, found = rest.split(), list(self.folder.mails)
        while words:
            key = words.pop(0).upper()
            if key == "UID":
                inside = self._inside(words.pop(0))
                found = [one for one in found if one.uid in inside]
            elif key == "SINCE":  # só o dia conta, sem olhar o fuso
                day = dt.datetime.strptime(words.pop(0), "%d-%b-%Y").date()
                found = [one for one in found if one.at.date() >= day]
            elif key != "ALL":
                return self.say(f"{tag} BAD unknown search key {key}")
        self.say(" ".join(["* SEARCH", *(str(one.uid) for one in found)]))
        return self.say(f"{tag} OK done")

    def do_fetch(self, tag: str, rest: str) -> None:
        """`FETCH 3,6 (UID)`: pela posição na pasta, que não tem buracos."""
        asked, _, items = rest.partition(" ")
        assert items == "(UID)", items
        for number in map(int, asked.split(",")):
            self.say(f"* {number} FETCH (UID {self.folder.mails[number - 1].uid})")
        self.say(f"{tag} OK done")

    def do_uid_fetch(self, tag: str, rest: str) -> str | None:
        asked, _, items = rest.partition(" ")
        inside = self._inside(asked)
        for number, one in enumerate(self.folder.mails, 1):
            if one.uid not in inside:
                continue
            said, text = [f"UID {one.uid}"], b""
            if "INTERNALDATE" in items:
                said.append(f'INTERNALDATE "{one.at:%d-%b-%Y %H:%M:%S %z}"')
            if "RFC822.SIZE" in items:
                said.append(f"RFC822.SIZE {len(one.raw)}")
            if part := re.search(r"BODY(\.PEEK)?\[(?:HEADER\.FIELDS \(([^)]*)\))?\](?:<0\.(\d+)>)?", items):
                text = _headers(one.raw, part[2].split()) if part[2] else one.raw
                if part[3]:
                    text = text[: int(part[3])]
                one.read = one.read or (not part[1] and not self.quiet)
                said.append(re.sub(r"\.PEEK|\.\d+(?=>$)", "", part[0]) + f" {{{len(text)}}}")
                if not part[2] and self.server.cut_after is not None:
                    if self.server.cut_after == 0:
                        self.line.shutdown(socket.SHUT_RDWR)
                        return "bye"
                    self.server.cut_after -= 1
            if self.server.uid_last:
                said = said[1:]
            self.line.sendall(f"* {number} FETCH ({' '.join(said)}".encode() + (b"\r\n" + text if part else b""))
            self.say(f" UID {one.uid})" if self.server.uid_last else ")")
        self.say(f"{tag} OK done")
        return None

    def _inside(self, asked: str) -> set[int]:
        """Os UIDs de `3,5:7,9:*`. Um intervalo com `*` sempre inclui o último e-mail, mesmo que ele seja mais velho que o começo."""
        every = [one.uid for one in self.folder.mails]
        found: set[int] = set()
        for piece in asked.split(","):
            ends = [max(every, default=0) if end == "*" else int(end) for end in piece.split(":")]
            found |= {uid for uid in every if min(ends) <= uid <= max(ends)}
        return found


def _unquote(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text[1:-1]) if text.startswith('"') else text


def _headers(raw: bytes, names: list[str]) -> bytes:
    """`HEADER.FIELDS (FROM SUBJECT)`: só os cabeçalhos pedidos, com as linhas de continuação, e a linha vazia do fim."""
    block = raw.partition(b"\r\n\r\n")[0] + b"\r\n"
    found = re.findall(rb"(?ms)^([^\s:]+):(.*?\r\n)(?![ \t])", block)
    wanted = {name.lower().encode() for name in names}
    return b"".join(name + b":" + value for name, value in found if name.lower() in wanted) + b"\r\n"
