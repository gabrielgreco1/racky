"""Cliente do PostgreSQL: o protocolo de rede versão 3, só com a biblioteca padrão.

    with pg.connect(ctx.dial, "db.example.com", 5432, user="racky", password=secret, database="shop", until=ctx.deadline) as db:
        with db.transaction():
            db.query("update orders set paid = $1 where id = $2", [True, 7])

O que ele garante:
- Fora deste computador a conversa é sempre cifrada e o certificado é conferido. Senha aberta ou em md5 só passa por dentro do TLS.
- Valor nunca entra no texto do SQL: vai separado (`query`, `pages`) ou pelo COPY (`copy`). Nome passa por `quoted`.
- Os ajustes valem só dentro da transação (`SET LOCAL`), porque um PgBouncer troca de servidor entre uma e outra.
- Acabou o tempo: pede o cancelamento e fecha. Nada fica rodando no banco da pessoa sem ninguém ouvindo.

Protocolo: https://www.postgresql.org/docs/current/protocol.html. SCRAM: RFC 5802, RFC 7677 e RFC 5929 (tls-server-end-point).
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import socket
import ssl
import stringprep
import struct
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, NamedTuple

from racky import http, values

Dial = Callable[[str, int, float], socket.socket]

SMALL = 64 * 1024          # bytes de uma mensagem antes do login: até lá não se sabe quem está do outro lado
LARGE = 256 * 1024 * 1024  # depois do login: uma linha com arquivos dentro
CHUNK = 256 * 1024         # bytes de cada pedaço do COPY
PAGE = 4 * 1024 * 1024     # bytes que uma página de `pages` procura ter
GREETING = 1024 * 1024     # bytes do login inteiro: um servidor falso mandaria ajustes sem parar, e todos ficam guardados
PATIENCE = 30.0            # segundos para o login inteiro: quem aceita a conexão e se cala não segura o trabalho todo
MOST_ROUNDS = 1_000_000    # voltas do SCRAM: o padrão é 4.096, e um servidor falso pediria bilhões só para travar quem se liga
MOST_NOTICES = 100
DEEPEST = 100              # níveis de um JSON: com mais que isso ele é tratado como texto, e ninguém daqui para a frente se perde nele
LONGEST_NAME = 63          # bytes: o que passa disso o PostgreSQL corta calado, e dois nomes viram um

_SETTINGS = "; ".join(f"SET LOCAL {name} = {value}" for name, value in {
    "DateStyle": "'ISO'", "TimeZone": "'UTC'", "IntervalStyle": "'iso_8601'", "bytea_output": "'hex'", "extra_float_digits": "1",
    "client_min_messages": "'warning'", "idle_in_transaction_session_timeout": "'10min'"}.items())


class Error(Exception):
    """O servidor recusou. `code` é o SQLSTATE: https://www.postgresql.org/docs/current/errcodes-appendix.html."""

    def __init__(self, fields: Mapping[str, str]):
        self.code = fields.get("C", "")
        self.message = fields.get("M", "")
        self.detail = fields.get("D", "")
        self.hint = fields.get("H", "")
        self.where = fields.get("W", "")
        self.table, self.column, self.constraint = fields.get("t", ""), fields.get("c", ""), fields.get("n", "")
        super().__init__(self.message or "the database gave an error without a text")


class Refused(Exception):
    """Somos nós que não seguimos, e repetir não muda nada. `why`: tls, certificate, password ou server."""

    def __init__(self, why: str, text: str):
        super().__init__(text)
        self.why = why


class Broken(ConnectionError):
    """A conexão não abriu ou caiu no meio."""


class TimedOut(TimeoutError):
    """Passou do tempo. O comando foi cancelado no servidor e a conexão, fechada."""


class Column(NamedTuple):
    name: str
    type: int  # o OID em pg_type


@dataclass(slots=True)
class Result:
    columns: list[Column] = field(default_factory=list)
    rows: list[tuple[Any, ...]] = field(default_factory=list)
    tag: str = ""       # "INSERT 0 3"
    more: bool = False  # ainda há linhas na consulta aberta por `pages`

    @property
    def count(self) -> int:
        """Quantas linhas o comando leu ou mudou."""
        last = self.tag.rpartition(" ")[2]
        return int(last) if last.isdigit() else 0


def quoted(*names: str) -> str:
    """`quoted("public", 'a"b')` → `"public"."a""b"`."""
    for name in names:
        if not name or "\0" in name or len(name.encode("utf-8", "replace")) > LONGEST_NAME:
            raise ValueError(f'"{name[:80]}" cannot be a name in PostgreSQL: it takes 1 to {LONGEST_NAME} bytes')
    return ".".join('"' + name.replace('"', '""') + '"' for name in names)


def connect(dial: Dial, host: str, port: int = 5432, *, user: str, password: str = "", database: str = "", ca: str = "",
            until: float | None = None) -> "Connection":
    """Abre, cifra e entra. `ca`: a autoridade (PEM) de quem não assina com uma que todos conhecem, como RDS, Cloud SQL e Supabase.
    `until`: até quando (segundos desde 1970) esta conexão pode trabalhar; sem ele, um minuto."""
    limit = time.time() + 60 if until is None else until

    def again(seconds: float) -> socket.socket:
        return _open(dial, host, port, ca, seconds)

    db = Connection(again(max(1.0, min(20.0, limit - time.time()))), again, min(limit, time.time() + PATIENCE))
    try:
        db._sign_in(user, password, database or user)
    except BaseException:
        db.close()
        raise
    db.until = limit
    return db


class Connection:
    def __init__(self, sock: socket.socket, again: Callable[[float], socket.socket], until: float):
        self.settings: dict[str, str] = {}  # o que o servidor conta sozinho: server_version, in_hot_standby...
        self.notices: list[str] = []
        self.state = "I"                    # I: parada, T: numa transação, E: numa transação que já falhou
        self.until = until
        self._sock: socket.socket | None = sock
        self._again = again
        self._key = b""                     # quem somos para o cancelamento
        self._largest = SMALL
        self._data = b""
        self._at = 0
        self._got = 0                       # bytes que já chegaram

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    @property
    def version(self) -> int:
        """O número grande: 17."""
        found = re.match(r"\d+", self.settings.get("server_version", ""))
        return int(found[0]) if found else 0

    @property
    def closed(self) -> bool:
        return self._sock is None

    def run(self, sql: str) -> Result:
        """Um ou mais comandos sem valor nenhum: BEGIN, SET, CREATE. Devolve o último resultado."""
        return self._command(_message(b"Q", _string(sql)))

    def query(self, sql: str, params: Sequence[Any] = ()) -> Result:
        """Um comando, com os valores (`$1`, `$2`) indo à parte."""
        return self._command(_asked("", sql, params, 0) + _message(b"S"))

    def pages(self, sql: str, params: Sequence[Any] = ()) -> Iterator[Result]:
        """As linhas aos poucos, sem o resultado inteiro na memória. Só dentro de uma transação, que é onde a consulta fica aberta.
        O protocolo conta linhas, não bytes: o tamanho de cada página diz quantas pedir na próxima."""
        size, before = 100, self._got
        found = self._command(_message(b"C", b"P", _string("racky")) + _asked("racky", sql, params, size) + _message(b"S"))
        columns = found.columns
        while True:
            size = max(1, min(size * 8, 5000, size * PAGE // max(1, self._got - before)))
            yield found
            if not found.more:
                return
            before = self._got
            found = self._command(_execute("racky", size) + _message(b"S"), columns)

    def copy(self, table: str, columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> int:
        """Carga em massa (COPY). `table` já vem com aspas. Devolve quantas linhas entraram."""
        # tudo vira texto ANTES de começar: valor que não serve não deixa o COPY aberto pela metade
        chunks = list(_chunks("\t".join(map(_copied, row)) + "\n" for row in rows))
        asked = _message(b"Q", _string(f"COPY {table} ({', '.join(map(quoted, columns))}) FROM STDIN"))
        with self._watched():
            self._send(asked)
            trouble = self._until_copy()
            if trouble is None:
                for chunk in chunks:
                    self._send(_message(b"d", chunk))
                self._send(_message(b"c"))
            return self._answer((), trouble).count

    @contextlib.contextmanager
    def transaction(self, kind: str = "", lock_seconds: float = 30) -> Iterator[None]:
        """`with db.transaction("ISOLATION LEVEL REPEATABLE READ READ ONLY"):` desfaz tudo se algo falhar dentro."""
        left = max(1, int((self.until - time.time()) * 1000))
        limits = f"SET LOCAL statement_timeout = {min(left, 2**31 - 1)}; SET LOCAL lock_timeout = {int(lock_seconds * 1000)}"
        self.run(f"BEGIN {kind}; {limits}; {_SETTINGS}")
        try:
            yield
        except BaseException:
            if not self.closed:
                with contextlib.suppress(Error, OSError):  # o erro que conta é o de dentro
                    self.run("ROLLBACK")
            raise
        ended = self.run("COMMIT").tag
        if ended != "COMMIT":  # um comando falhou e alguém engoliu o erro: o servidor desfez tudo sem reclamar
            raise Broken("The database undid the transaction because a command inside it had failed.")

    def cancel(self) -> None:
        """Pede ao servidor que pare o que esta conexão está fazendo. No protocolo o pedido vai por uma conexão nova."""
        if self._key:
            with contextlib.suppress(OSError, Refused), self._again(5.0) as sock:
                sock.sendall(struct.pack("!II", 8 + len(self._key), 80877102) + self._key)
                while sock.recv(64):  # o servidor fecha quando já avisou o outro lado
                    pass

    def close(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.settimeout(2.0)
                sock.sendall(_message(b"X"))
            sock.close()

    # Entrar ----------------------------------------------------------------------------------------------------------------------
    def _sign_in(self, user: str, password: str, database: str) -> None:
        asked = {"user": user, "database": database, "client_encoding": "UTF8", "application_name": "racky", "DateStyle": "ISO",
                 "TimeZone": "UTC"}
        body = struct.pack("!I", 3 << 16) + b"".join(_string(name) + _string(value) for name, value in asked.items()) + b"\0"
        scram: _Scram | None = None
        try:
            self._send(struct.pack("!I", len(body) + 4) + body)
            while True:
                kind, body = self._next()
                if kind == b"Z":
                    break
                if kind == b"E":
                    raise Error(_fields(body))
                if kind == b"K":
                    self._key = body
                elif kind == b"R":
                    scram = self._prove(int.from_bytes(body[:4], "big"), body[4:], user, password, scram)
                elif kind != b"v":  # v: ele só conhece uma versão menor do protocolo 3, que serve do mesmo jeito
                    raise Refused("server", "This address answered, but not as a PostgreSQL server.")
        except _Late:
            raise Broken("The database took too long to answer the sign-in.") from None
        self._largest = LARGE

    def _prove(self, method: int, body: bytes, user: str, password: str, scram: "_Scram | None") -> "_Scram | None":
        """Um passo do login. O servidor escolhe o método; nós recusamos o que entregaria a senha."""
        private = isinstance(self._sock, ssl.SSLSocket)
        if method == 0:
            if scram and not scram.proved:
                raise Refused("server", "The database did not prove that it knows the password. Something may be between Racky and it.")
            return scram
        if method in (3, 5, 10) and not password:
            raise Refused("password", "This database asks for a password and none was given.")
        if method in (3, 5):
            if not private:
                raise Refused("tls", "This database asks for the password without encryption, so Racky did not send it. "
                                     "Set password_encryption to scram-sha-256 and set the password again, or turn on SSL.")
            self._send(_message(b"p", _string(password if method == 3 else _md5(user, password, body[:4]))))
            return scram
        if method == 10:
            scram = _Scram(password, _names(body), _binding(self._sock) if isinstance(self._sock, ssl.SSLSocket) else None, private)
            first = scram.first().encode()
            self._send(_message(b"p", _string(scram.method), struct.pack("!I", len(first)), first))
        elif method == 11 and scram:
            self._send(_message(b"p", scram.answer(body.decode("utf-8", "replace")).encode()))
        elif method == 12 and scram:
            scram.check(body.decode("utf-8", "replace"))
        else:
            raise Refused("password", "This database asks for a kind of sign-in Racky does not have. Use a user with a password.")
        return scram

    # Conversar -------------------------------------------------------------------------------------------------------------------
    def _command(self, data: bytes, columns: Sequence[Column] = ()) -> Result:
        with self._watched():
            self._send(data)
            return self._answer(columns)

    @contextlib.contextmanager
    def _watched(self) -> Iterator[None]:
        """Conexão que ficou no meio de uma resposta não serve mais: fecha, e o servidor desfaz a transação."""
        if self._sock is None:
            raise Broken("The connection to the database is closed.")
        try:
            yield
        except _Late:
            self.cancel()
            self.close()
            raise TimedOut("The database took too long, so Racky cancelled the command.") from None
        except (Broken, Refused):
            self.close()
            raise

    def _answer(self, columns: Sequence[Column], trouble: Error | None = None) -> Result:
        """Lê até o servidor dizer que está pronto de novo. Só então um erro sobe: assim a conexão continua servindo."""
        found = Result(list(columns))
        readers = [_READ.get(column.type) for column in columns]
        while True:
            try:
                kind, body = self._next()
            except Broken:
                if trouble:  # o servidor explicou e desligou
                    self.close()
                    raise trouble from None
                raise
            if kind == b"D":
                found.rows.append(_row(body, readers))
            elif kind == b"T":
                found.columns, found.rows = _columns(body), []
                readers = [_READ.get(column.type) for column in found.columns]
            elif kind == b"C":
                found.tag = _until_zero(body)
            elif kind == b"s":
                found.more = True
            elif kind == b"E":
                trouble = trouble or Error(_fields(body))
            elif kind == b"G":
                raise Refused("server", "The database asked for data that nobody was going to send.")
            elif kind == b"Z":
                self.state = body.decode("latin-1")
                if trouble:
                    raise trouble
                return found

    def _until_copy(self) -> Error | None:
        while True:
            kind, body = self._next()
            if kind == b"G":
                return None
            if kind == b"E":
                return Error(_fields(body))

    def _next(self) -> tuple[bytes, bytes]:
        """A próxima mensagem que interessa a quem perguntou. Aviso e troca de ajuste podem chegar a qualquer hora: ficam guardados."""
        while True:
            head = self._take(5)
            size = int.from_bytes(head[1:], "big") - 4
            if not 0 <= size <= self._largest or self._largest == SMALL and self._got > GREETING:
                raise Refused("server", "This address answered, but not as a PostgreSQL server." if self._largest == SMALL else
                              f"The database sent one row larger than {LARGE // 1024**2} MB.")
            kind, body = head[:1], self._take(size)
            if kind == b"S":
                name, value = (_names(body) + ["", ""])[:2]
                self.settings[name] = value
            elif kind == b"N":
                if len(self.notices) < MOST_NOTICES:
                    self.notices.append(_fields(body).get("M", ""))
            elif kind != b"A":
                return kind, body

    def _take(self, size: int) -> bytes:
        end = self._at + size
        if end > len(self._data):
            parts = [self._data[self._at:]]
            have = len(parts[0])
            while have < size:
                parts.append(self._receive(max(65536, size - have)))
                have += len(parts[-1])
            self._data, self._at, end = b"".join(parts), 0, size
        taken = self._data[self._at:end]
        self._at = end
        return taken

    def _receive(self, size: int) -> bytes:
        sock = self._ready()
        try:
            data = sock.recv(min(size, 1024 * 1024))
        except TimeoutError:
            raise _Late from None
        except OSError as error:
            raise Broken(f"The connection to the database was lost ({_reason(error)}).") from error
        if not data:
            raise Broken("The database closed the connection.")
        self._got += len(data)
        return data

    def _send(self, data: bytes) -> None:
        sock = self._ready()
        try:
            sock.sendall(data)
        except TimeoutError:
            raise _Late from None
        except OSError as error:
            raise Broken(f"The connection to the database was lost ({_reason(error)}).") from error

    def _ready(self) -> socket.socket:
        left = self.until - time.time()
        if self._sock is None:
            raise Broken("The connection to the database is closed.")
        if left <= 0:
            raise _Late
        self._sock.settimeout(min(left, 3600.0))
        return self._sock


class _Late(Exception):
    """O tempo acabou. Quem fala com o servidor decide se ainda há o que cancelar."""


# Abrir e cifrar ------------------------------------------------------------------------------------------------------------------
def _here(host: str) -> bool:
    """Este computador: ninguém fica no meio do caminho, e quase todo banco de desenvolvimento não tem certificado."""
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def _open(dial: Dial, host: str, port: int, ca: str, seconds: float) -> socket.socket:
    local = _here(host)
    try:
        return _secure(dial, host, port, _trust(ca, name=not local, checked=bool(ca) or not local), seconds)
    except ssl.SSLCertVerificationError as error:
        if ca and error.verify_code in (62, 64):  # o nome ou o IP não bate
            return _nameless(dial, host, port, ca, seconds)
        text = f"The certificate of {host} could not be checked ({error.verify_message})."
        raise Refused("certificate", text) from error


def _nameless(dial: Dial, host: str, port: int, ca: str, seconds: float) -> socket.socket:
    """O Cloud SQL dá a cada banco uma autoridade só dele e um certificado sem endereço: ali, conferir a autoridade É conferir o banco.
    Certificado que tem endereço tem que ser o certo, porque a mesma autoridade (a da Amazon, por exemplo) assina o banco dos outros."""
    sock = _secure(dial, host, port, _trust(ca, name=False, checked=True), seconds)
    names = [str(value) for _, value in (sock.getpeercert() or {}).get("subjectAltName", ())] if isinstance(sock, ssl.SSLSocket) else [host]
    if names:
        sock.close()
        raise Refused("certificate", f"The certificate is for {', '.join(names[:3])}, not for {host}. Use the address in the certificate.")
    return sock


def _trust(ca: str, *, name: bool, checked: bool) -> ssl.SSLContext:
    if not ca and checked:
        return http.tls()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = name
    context.verify_mode = ssl.CERT_REQUIRED if checked else ssl.CERT_NONE
    if ca:
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN  # aceita colar só o certificado do próprio banco
        try:
            # Um campo de uma linha só troca as quebras do texto colado por espaço, ou as tira: sem elas em volta das marcas, o OpenSSL não acha nada.
            context.load_verify_locations(cadata=re.sub(r"\s*(-----(?:BEGIN|END) [A-Z ]+-----)\s*", r"\n\1\n", ca))
        except (ssl.SSLError, ValueError, UnicodeEncodeError):
            raise Refused("certificate", "The certificate you pasted cannot be read. "
                                         "Paste the whole file, from BEGIN CERTIFICATE to END CERTIFICATE.") from None
    return context


def _secure(dial: Dial, host: str, port: int, context: ssl.SSLContext, seconds: float) -> socket.socket:
    try:
        sock = dial(host, port, seconds)
    except OSError as error:
        if type(error) is ConnectionError:  # `racky.http.dial` já disse tudo
            raise Broken(f"{error}.") from error
        raise Broken(f"{host}:{port} is not reachable ({_reason(error)}).") from error
    try:
        sock.settimeout(seconds)
        sock.sendall(struct.pack("!II", 8, 80877103))
        said = sock.recv(1)  # um byte só: o que viesse colado nele chegou antes do TLS e pode ser de quem está no meio (CVE-2021-23222)
        if said == b"S":
            return context.wrap_socket(sock, server_hostname=host)
        if said == b"N" and _here(host):
            return sock
        if said == b"N":
            raise Refused("tls", f"{host} does not offer an encrypted connection, so Racky did not send the password. "
                                 "Turn on SSL in this database.")
        if said in (b"", b"E"):  # E: sem lugar para mais uma conexão; o texto veio aberto e por isso não é mostrado
            raise Broken(f"{host}:{port} did not accept a new connection.")
        raise Refused("server", f"{host}:{port} answered, but not as a PostgreSQL server.")
    except (ssl.SSLCertVerificationError, Broken, Refused):
        sock.close()
        raise
    except OSError as error:
        sock.close()
        raise Broken(f"{host}:{port} did not complete the encrypted connection ({_reason(error)}).") from error


def _reason(error: OSError) -> str:
    if isinstance(error, TimeoutError):
        return "timed out"
    if isinstance(error, socket.gaierror):
        return "the address was not found"
    if isinstance(error, ssl.SSLError):
        return (error.reason or "TLS error").replace("_", " ").lower()
    return error.strerror or str(error) or type(error).__name__


# Senha ---------------------------------------------------------------------------------------------------------------------------
class _Scram:
    """SCRAM-SHA-256: o servidor confere a senha sem recebê-la, e prova que também a conhece."""

    def __init__(self, password: str, offered: Sequence[str], binding: bytes | None, private: bool):
        self.proved = False
        if binding and "SCRAM-SHA-256-PLUS" in offered:  # prende a senha a ESTE certificado: repassada por outro servidor, não serve
            self.method, self._header, self._bound = "SCRAM-SHA-256-PLUS", "p=tls-server-end-point,,", binding
        elif "SCRAM-SHA-256" in offered:
            # y: "eu sei prender, você não ofereceu". Se ele ofereceu e alguém apagou a oferta no caminho, o servidor percebe e recusa
            self.method, self._header, self._bound = "SCRAM-SHA-256", "y,," if private and binding else "n,,", b""
        else:
            raise Refused("password", "This database asks for a kind of sign-in Racky does not have. Use a user with a password.")
        self._password = _prepared(password)
        self._nonce = base64.b64encode(secrets.token_bytes(24)).decode()
        self.bare = f"n=,r={self._nonce}"  # sem nome: o PostgreSQL usa o que foi no começo da conversa
        self._expected = b""

    def first(self) -> str:
        return self._header + self.bare

    def answer(self, said: str) -> str:
        fields = dict(part.split("=", 1) for part in said.split(",") if "=" in part)
        nonce, salt, rounds = fields.get("r", ""), fields.get("s", ""), fields.get("i", "")
        if not nonce.startswith(self._nonce) or nonce == self._nonce or not re.fullmatch("[0-9]{1,9}", rounds) or not 0 < int(rounds) <= MOST_ROUNDS:
            raise Refused("server", "The database gave an answer to the sign-in that Racky does not accept.")
        try:
            salted = hashlib.pbkdf2_hmac("sha256", self._password, base64.b64decode(salt, validate=True), int(rounds))
        except ValueError:
            raise Refused("server", "The database gave an answer to the sign-in that Racky does not accept.") from None
        final = f"c={base64.b64encode(self._header.encode() + self._bound).decode()},r={nonce}"
        whole = f"{self.bare},{said},{final}".encode()
        client = _hmac(salted, b"Client Key")
        proof = bytes(a ^ b for a, b in zip(client, _hmac(hashlib.sha256(client).digest(), whole), strict=True))
        self._expected = _hmac(_hmac(salted, b"Server Key"), whole)
        return f"{final},p={base64.b64encode(proof).decode()}"

    def check(self, said: str) -> None:
        given = said.split(",")[0]
        if not self._expected or not hmac.compare_digest(given.encode(), b"v=" + base64.b64encode(self._expected)):
            raise Refused("server", "The database did not prove that it knows the password. Something may be between Racky and it.")
        self.proved = True


def _hmac(key: bytes, text: bytes) -> bytes:
    return hmac.digest(key, text, "sha256")


def _md5(user: str, password: str, salt: bytes) -> str:
    inner = hashlib.md5((password + user).encode(), usedforsecurity=False).hexdigest()
    return "md5" + hashlib.md5(inner.encode() + salt, usedforsecurity=False).hexdigest()


def _prepared(password: str) -> bytes:
    """SASLprep (RFC 4013), igual ao servidor quando guardou a senha: a que não passa nas regras vale como foi escrita."""
    raw = password.encode("utf-8", "replace")
    if password.isascii():
        return raw
    mapped = "".join(" " if stringprep.in_table_c12(c) else c for c in password if not stringprep.in_table_b1(c))
    text = unicodedata.normalize("NFKC", mapped)
    barred = (stringprep.in_table_a1, stringprep.in_table_c12, stringprep.in_table_c21_c22, stringprep.in_table_c3, stringprep.in_table_c4,
              stringprep.in_table_c5, stringprep.in_table_c6, stringprep.in_table_c7, stringprep.in_table_c8, stringprep.in_table_c9)
    if not text or any(test(c) for c in text for test in barred):
        return raw
    if any(map(stringprep.in_table_d1, text)):  # escrita da direita para a esquerda: não mistura, e começa e termina nela
        if any(map(stringprep.in_table_d2, text)) or not (stringprep.in_table_d1(text[0]) and stringprep.in_table_d1(text[-1])):
            return raw
    return text.encode()


_DIGESTS = {  # OID da assinatura do certificado, em hexadecimal → resumo do tls-server-end-point. MD5 e SHA-1 viram SHA-256 (RFC 5929)
    "2a864886f70d010104": "sha256", "2a864886f70d010105": "sha256", "2a864886f70d01010b": "sha256", "2a864886f70d01010c": "sha384",
    "2a864886f70d01010d": "sha512", "2a864886f70d01010e": "sha224", "2a8648ce3d0401": "sha256", "2a8648ce3d040301": "sha224",
    "2a8648ce3d040302": "sha256", "2a8648ce3d040303": "sha384", "2a8648ce3d040304": "sha512",
    "2b0e03021a": "sha256", "608648016503040201": "sha256", "608648016503040202": "sha384", "608648016503040203": "sha512",
    "608648016503040204": "sha224"}
_PSS = "2a864886f70d01010a"


def _binding(sock: ssl.SSLSocket) -> bytes | None:
    """O resumo do certificado que o servidor mostrou, que o SCRAM mistura na prova. None: assinatura sem resumo próprio (Ed25519)."""
    certificate = sock.getpeercert(binary_form=True)
    if not certificate:
        return None
    try:
        _, algorithm, _ = _der(_der(certificate)[0][1])
        name, *options = _der(algorithm[1])
        oid = name[1].hex()
        if oid == _PSS:  # RSASSA-PSS diz o resumo nas opções; calado, é SHA-1
            chosen = next((value for tag, value in _der(options[0][1]) if tag == 0xA0), None) if options else None
            oid = _der(_der(chosen)[0][1])[0][1].hex() if chosen else "2b0e03021a"
    except (IndexError, ValueError):
        return None
    return hashlib.new(_DIGESTS[oid], certificate).digest() if oid in _DIGESTS else None


def _der(data: bytes) -> list[tuple[int, bytes]]:
    """Os pedaços de um valor DER: (etiqueta, conteúdo)."""
    found, at = [], 0
    while at < len(data):
        tag, size = data[at], data[at + 1]
        at += 2
        if size & 0x80:
            many = size & 0x7F
            size = int.from_bytes(data[at:at + many], "big")
            at += many
        found.append((tag, data[at:at + size]))
        at += size
    return found


# Mensagens -----------------------------------------------------------------------------------------------------------------------
def _message(kind: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return kind + struct.pack("!I", len(body) + 4) + body


def _string(text: str) -> bytes:
    data = text.encode("utf-8", "replace")
    if b"\0" in data:
        raise ValueError("this text has a zero byte, which PostgreSQL does not take")
    return data + b"\0"


def _asked(portal: str, sql: str, params: Sequence[Any], size: int) -> bytes:
    sent = [_sent(value) for value in params]
    given = b"".join(b"\xff\xff\xff\xff" if value is None else struct.pack("!I", len(value)) + value for value in sent)
    return (_message(b"P", b"\0", _string(sql), b"\0\0")
            + _message(b"B", _string(portal), b"\0", b"\0\0", struct.pack("!H", len(sent)), given, b"\0\0")
            + _message(b"D", b"P", _string(portal)) + _execute(portal, size))


def _execute(portal: str, size: int) -> bytes:
    return _message(b"E", _string(portal), struct.pack("!I", size))


def _until_zero(body: bytes) -> str:
    return body.partition(b"\0")[0].decode("utf-8", "replace")


def _names(body: bytes) -> list[str]:
    return [part.decode("utf-8", "replace") for part in body.split(b"\0") if part]


def _fields(body: bytes) -> dict[str, str]:
    """Erro e aviso: uma letra e um texto por campo."""
    return {part[:1].decode("latin-1"): _said(part[1:]) for part in body.split(b"\0") if part}


def _strange() -> Refused:
    """Um tamanho que não bate. Seguir leria um valor no lugar de outro."""
    return Refused("server", "The database sent an answer Racky does not understand.")


def _columns(body: bytes) -> list[Column]:
    found, at = [], 2
    for _ in range(int.from_bytes(body[:2], "big")):
        end = body.find(b"\0", at)
        if end < 0:
            raise _strange()
        found.append(Column(_said(body[at:end]), int.from_bytes(body[end + 7:end + 11], "big")))
        at = end + 19
    if at != len(body):
        raise _strange()
    return found


def _row(body: bytes, readers: Sequence[Callable[[str], Any] | None]) -> tuple[Any, ...]:
    row, at = [], 2
    for read in readers:
        size = int.from_bytes(body[at:at + 4], "big", signed=True)
        at += 4
        if size == -1:
            row.append(None)
            continue
        text = _said(body[at:at + size])
        at += size
        try:
            row.append(read(text) if read else text)
        except (ValueError, ArithmeticError, RecursionError):  # JSON fundo demais, número de 5 mil dígitos: fica como texto
            row.append(text)
    if at != len(body):
        raise _strange()
    return tuple(row)


# Valores -------------------------------------------------------------------------------------------------------------------------
def _said(data: bytes) -> str:
    try:
        return data.decode()
    except UnicodeDecodeError:  # banco em SQL_ASCII guarda o que mandarem; o que não é UTF-8 é quase sempre Windows-1252
        return data.decode("cp1252", "replace")


def _moment(text: str) -> dt.datetime | None:
    try:
        found = dt.datetime.fromisoformat(text)
        return found.astimezone(dt.timezone.utc) if found.tzinfo else found.replace(tzinfo=dt.timezone.utc)
    except (ValueError, OverflowError):  # infinity, antes de Cristo ou depois de 9999: não há hora para isso
        return None


def _day(text: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        return None


def _bytes(text: str) -> bytes:
    if text.startswith("\\x"):
        return bytes.fromhex(text[2:])
    return re.sub(rb"\\(\\|[0-3][0-7]{2})", lambda m: b"\\" if m[1] == b"\\" else bytes([int(m[1], 8)]), text.encode("latin-1", "replace"))


def _json(text: str) -> Any:
    found = json.loads(text, parse_float=Decimal)
    if text.count("[") + text.count("{") > DEEPEST and _deeper(found, DEEPEST):
        raise ValueError("too deep")
    return found


def _deeper(value: Any, levels: int) -> bool:
    inside = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return any(levels == 0 or _deeper(one, levels - 1) for one in inside)


# Só os tipos que têm um par em `racky.values`; o resto (uuid, inet, enum, interval...) já é texto
_READ: dict[int, Callable[[str], Any]] = {
    16: lambda text: text == "t", 17: _bytes, 20: int, 21: int, 23: int, 26: int, 28: int, 5069: int, 114: _json, 3802: _json,
    700: Decimal, 701: Decimal, 1700: Decimal, 1042: lambda text: text.rstrip(" "), 1082: _day, 1114: _moment, 1184: _moment}


def written(value: Any) -> str | None:
    """Um valor como o PostgreSQL lê. None é NULL."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (bytes, bytearray)):
        return "\\x" + value.hex()
    if isinstance(value, (dict, list, tuple)):
        value = values.dumps(_storable(value))
    found = values.plain(value)
    return found if found is None else _storable(str(found))


def _storable(value: Any) -> Any:
    """Texto sem o que o PostgreSQL não guarda: o byte zero e meia letra (metade de um par UTF-16). Um só faria a carga inteira falhar."""
    if isinstance(value, str):
        clean = value if value.isascii() else value.encode("utf-8", "replace").decode()
        return clean.replace("\0", "")
    if isinstance(value, dict):
        return {_storable(str(name)): _storable(item) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_storable(item) for item in value]
    return value


def _sent(value: Any) -> bytes | None:
    if isinstance(value, (list, tuple)):  # uma lista num parâmetro é uma lista do SQL: `id = any($1)`
        texts = [written(item) for item in value]
        items = ["NULL" if text is None else '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"' for text in texts]
        return ("{" + ",".join(items) + "}").encode()
    text = written(value)
    return None if text is None else text.encode()


def _copied(value: Any) -> str:
    text = written(value)
    if text is None:
        return "\\N"
    return text.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def _chunks(lines: Iterable[str]) -> Iterator[bytes]:
    waiting, size = [], 0
    for line in lines:
        waiting.append(line.encode())
        size += len(waiting[-1])
        if size >= CHUNK:
            yield b"".join(waiting)
            waiting, size = [], 0
    if waiting:
        yield b"".join(waiting)
