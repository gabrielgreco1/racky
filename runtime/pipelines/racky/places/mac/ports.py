"""Os contratos de `racky.ports` neste Mac: uma pasta de arquivos e um arquivo SQLite por pipeline.

Tudo mora em `$RACKY_HOME/pipelines/<name>/`, nunca no git nem em pasta sincronizada: o WAL do SQLite precisa de memória compartilhada da
mesma máquina. Só o serviço local escreve; o app abre o SQLite só para leitura.
"""

from __future__ import annotations

import collections
import contextlib
import fcntl
import hashlib
import itertools
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, TypeVar

from racky.ports import ABSENT, ANY, Conflict, Depth, Doc, FileInfo, Message, PlaceError, Unavailable

Clock = Callable[[], float]
One = TypeVar("One")


@contextlib.contextmanager
def _explained() -> Iterator[None]:
    """Erro do disco ou do SQLite vira o erro do contrato, com o motivo que o macOS deu."""
    try:
        yield
    except sqlite3.DatabaseError as error:
        if getattr(error, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise Unavailable("Another program is using the data of this pipeline.", 1) from error
        raise PlaceError(f"This Mac could not use the data of this pipeline: {error}.") from error
    except OSError as error:
        raise PlaceError(f"This Mac could not use the files of this pipeline: {error.strerror or error}.") from error


# Arquivos ------------------------------------------------------------------------------------------------------------------------
_FOLDER = re.compile(r"[a-z0-9_=+@:-]+")
_FILE = re.compile(r"[a-z0-9_=+@: -]+\.[a-z0-9_=+@: .-]*")
_TEMP = "%temp"


def _on_disk(part: str, folder: bool) -> str:
    """Um pedaço da chave como nome no disco.

    O disco do Mac não separa `Ab` de `aB`, e nele `a` não pode ser arquivo e pasta ao mesmo tempo. Quem fugir do simples (pasta sem ponto,
    arquivo com ponto, tudo minúsculo) leva um resumo na frente. O nome continua inteiro depois dele: dá para ler e para voltar à chave.
    """
    if (_FOLDER if folder else _FILE).fullmatch(part):
        return part
    return f"%{hashlib.sha256(f'{folder}/{part}'.encode()).hexdigest()[:12]}.{part}"


def _in_key(name: str) -> str:
    return name[14:] if name.startswith("%") else name


class Files:
    """Uma pasta. Cada arquivo aparece inteiro ou não aparece."""

    def __init__(self, folder: Path):
        self._folder = folder
        self._temp = folder / _TEMP
        self._temp.mkdir(mode=0o700, parents=True, exist_ok=True)

    def put(self, key: str, data: bytes, *, if_absent: bool = False, type: str = "application/octet-stream") -> bool:
        path, temp = self._path(key), self._temp / secrets.token_hex(8)
        with _explained():
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with temp.open("xb") as file:
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())  # basta chegar ao disco: a próxima gravação do SQLite manda esvaziar a memória dele
                if if_absent:
                    os.link(temp, path)      # ao contrário de `replace`, falha quando já existe, sem brecha entre olhar e gravar
                else:
                    os.replace(temp, path)
            except FileExistsError:
                return False
            finally:
                temp.unlink(missing_ok=True)
            _sync(path.parent)
        return True

    def get(self, key: str) -> bytes | None:
        with _explained():
            try:
                return self._path(key).read_bytes()
            except FileNotFoundError:
                return None

    def list(self, prefix: str, *, after: str = "", limit: int = 1000) -> list[FileInfo]:
        with _explained():
            return list(itertools.islice(self._walk(self._folder, "", prefix, after), limit))

    def delete(self, keys: Iterable[str]) -> None:
        with _explained():
            for key in keys:
                self._path(key).unlink(missing_ok=True)

    def clear_leftovers(self) -> None:
        """O que uma morte no meio de `put` deixou, e as pastas que `delete` esvaziou.

        Só quem tem certeza de que ninguém mais grava aqui pode chamar: uma pasta vazia pode ser a de um arquivo que está chegando.
        """
        with _explained():
            shutil.rmtree(self._temp)
            for folder, _, _ in os.walk(self._folder, topdown=False):
                with contextlib.suppress(OSError):  # tem alguma coisa dentro
                    os.rmdir(folder)
            self._temp.mkdir(mode=0o700, parents=True)

    def _path(self, key: str) -> Path:
        *folders, name = key.split("/")
        return self._folder.joinpath(*(_on_disk(part, True) for part in folders), _on_disk(name, False))

    def _walk(self, folder: str | Path, base: str, prefix: str, after: str) -> Iterator[FileInfo]:
        """Em ordem de chave, sem abrir pasta que não pode ter nada do pedido."""
        found = []
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name != _TEMP and not entry.name.startswith("."):  # com ponto na frente é do Finder, não nosso
                    inside = entry.is_dir(follow_symlinks=False)
                    found.append((base + _in_key(entry.name) + ("/" if inside else ""), inside, entry))
        for key, inside, entry in sorted(found, key=lambda one: one[0]):
            if inside:
                if (key.startswith(prefix) or prefix.startswith(key)) and (key > after or after.startswith(key)):
                    yield from self._walk(entry.path, key, prefix, after)
            elif key.startswith(prefix) and key > after:
                with contextlib.suppress(FileNotFoundError):  # apagado enquanto a lista era feita
                    stat = entry.stat(follow_symlinks=False)
                    yield FileInfo(key, stat.st_size, stat.st_mtime)


def _sync(folder: Path) -> None:
    """O nome do arquivo novo também precisa chegar ao disco."""
    handle = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


# SQLite --------------------------------------------------------------------------------------------------------------------------
_TABLES = (
    """CREATE TABLE IF NOT EXISTS docs(
        part TEXT NOT NULL, key TEXT NOT NULL, version TEXT NOT NULL, expires REAL, data TEXT NOT NULL, PRIMARY KEY(part, key)) STRICT""",
    "CREATE INDEX IF NOT EXISTS docs_expires ON docs(expires) WHERE expires IS NOT NULL",
    # AUTOINCREMENT: o id de uma mensagem apagada nunca volta em outra
    """CREATE TABLE IF NOT EXISTS messages(
        id INTEGER PRIMARY KEY AUTOINCREMENT, due REAL NOT NULL, lease TEXT, until REAL, deliveries INTEGER NOT NULL DEFAULT 0,
        lost INTEGER NOT NULL DEFAULT 0, dead INTEGER NOT NULL DEFAULT 0, body TEXT NOT NULL) STRICT""",
    "CREATE INDEX IF NOT EXISTS messages_ready ON messages(due, id) WHERE lease IS NULL AND dead=0",
    "CREATE INDEX IF NOT EXISTS messages_leased ON messages(until) WHERE lease IS NOT NULL",
)


class Database:
    """O arquivo SQLite do pipeline: uma conexão, e uma gravação por vez no Mac inteiro.

    Até a versão 3.51.2, duas conexões que gravam no mesmo instante em WAL podem estragar o arquivo (sqlite.org/wal.html, seção 11), e o
    SQLite do macOS e o de vários Pythons ainda são dessas. A trava em `<arquivo>.turn` tira a chance em qualquer versão, e o macOS a solta
    se o processo morre.
    """

    def __init__(self, path: Path):
        self._thread = threading.Lock()
        self._waiting: collections.deque[_Change] = collections.deque()
        with _explained(), contextlib.ExitStack() as undo:
            self._turn = undo.enter_context(path.with_name(path.name + ".turn").open("ab"))
            connection = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
            self._db = undo.enter_context(contextlib.closing(connection))
            with self._alone():
                self._db.execute("PRAGMA journal_mode=WAL")
                self._db.execute("PRAGMA synchronous=FULL")
                self._db.execute("PRAGMA fullfsync=ON")  # o fsync do macOS não esvazia a memória do disco: a queda de luz levaria o fim
            self.write(lambda db: [db.execute(table) for table in _TABLES])
            undo.pop_all()

    def read(self, sql: str, values: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        with _explained(), self._thread:
            return self._db.execute(sql, values).fetchall()

    def write(self, do: Callable[[sqlite3.Connection], One]) -> One:
        """Faz `do` numa transação. Quando isto volta, o que ele gravou está no disco; se ele lança, nada dele ficou.

        Esvaziar a memória do disco custa 5 ms. Quem chega enquanto outra gravação faz isso entra junto na próxima: trinta linhas ao mesmo
        tempo custam o mesmo que uma. `do` pode rodar de novo se a transação falhar, então só mexe no banco.
        """
        change = _Change(do)
        self._waiting.append(change)
        with _explained():
            with self._thread:
                if not change.done:  # ninguém a levou junto enquanto eu esperava a vez
                    self._commit(change)
            if change.error:
                raise change.error
        return change.result

    def close(self) -> None:
        with _explained(), self._thread:
            if not self._turn.closed:
                with self._turn, self._alone():  # fechar também grava: passa o WAL para o arquivo
                    self._db.close()

    def _commit(self, mine: _Change) -> None:
        changes = {mine: None}  # a minha pode já ter saído da espera, com alguém que falhou
        while self._waiting:
            changes[self._waiting.popleft()] = None
        try:
            self._transaction(changes)
        except sqlite3.Error:
            if len(changes) == 1:
                raise
            self._transaction([mine])  # quem estragou pode ser outra: cada dono tenta a sua e recebe o próprio erro

    def _transaction(self, changes: Iterable[_Change]) -> None:
        with self._alone():
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for change in changes:
                    change.run(self._db)
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
        for change in changes:
            change.done = True

    @contextlib.contextmanager
    def _alone(self) -> Iterator[None]:
        fcntl.flock(self._turn, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(self._turn, fcntl.LOCK_UN)


class _Change:
    """Uma gravação à espera da vez. Se ela lança (um `Conflict`), desfaz só o que é dela."""

    def __init__(self, do: Callable[[sqlite3.Connection], Any]):
        self._do = do
        self.done = False
        self.result: Any = None
        self.error: Exception | None = None

    def run(self, db: sqlite3.Connection) -> None:
        self.error = None
        db.execute("SAVEPOINT mine")
        try:
            self.result = self._do(db)
        except Exception as error:
            if not db.in_transaction:  # o SQLite já desfez tudo, das outras também (o disco encheu, por exemplo)
                raise
            db.execute("ROLLBACK TO mine")
            self.error = error
        db.execute("RELEASE mine")


_LAST_KEY = "\x7f"  # depois de qualquer caractere que uma chave pode ter
_ONE = "SELECT {} FROM docs WHERE part=? AND key=? AND (expires IS NULL OR expires>?)"


class State:
    def __init__(self, database: Database, now: Clock = time.time):
        self.database = database
        self._now = now

    def get(self, part: str, key: str) -> Doc | None:
        found = self.database.read(_ONE.format("data, version"), (part, key, self._now()))
        return Doc(key, json.loads(found[0][0]), found[0][1]) if found else None

    def put(self, part: str, key: str, data: Mapping[str, Any], *, expect: Any = ANY, ttl: int | None = None) -> str:
        text = _json(data)

        def save(db: sqlite3.Connection) -> str:
            self._check(db, part, key, expect)
            return _save(db, part, key, text, None if ttl is None else self._now() + ttl)
        return self.database.write(save)

    def add(self, part: str, key: str, amounts: Mapping[str, int], *, ttl: int | None = None) -> dict[str, Any]:
        def save(db: sqlite3.Connection) -> dict[str, Any]:
            found = self._find(db, "data, expires", part, key)
            data, expires = (json.loads(found[0]), found[1]) if found else ({}, None)
            for name, amount in amounts.items():
                data[name] = data.get(name, 0) + amount
            _save(db, part, key, _json(data), expires if ttl is None else self._now() + ttl)
            return data
        return self.database.write(save)

    def delete(self, part: str, key: str, *, expect: Any = ANY) -> None:
        def erase(db: sqlite3.Connection) -> None:
            self._check(db, part, key, expect)
            db.execute("DELETE FROM docs WHERE part=? AND key=?", (part, key))
        self.database.write(erase)

    def list(self, part: str, *, after: str = "", until: str | None = None, limit: int = 100) -> list[Doc]:
        found = self.database.read(
            "SELECT key, data, version FROM docs WHERE part=? AND key>? AND key<=? AND (expires IS NULL OR expires>?) ORDER BY key LIMIT ?",
            (part, after, _LAST_KEY if until is None else until, self._now(), limit))
        return [Doc(key, json.loads(data), version) for key, data, version in found]

    def tidy(self, now: float) -> int:
        return self.database.write(lambda db: db.execute("DELETE FROM docs WHERE expires<=?", (now,)).rowcount)

    def _find(self, db: sqlite3.Connection, what: str, part: str, key: str) -> tuple[Any, ...] | None:
        return db.execute(_ONE.format(what), (part, key, self._now())).fetchone()

    def _check(self, db: sqlite3.Connection, part: str, key: str, expect: Any) -> None:
        if expect is ANY:
            return
        found = self._find(db, "version", part, key)
        if (found[0] if found else ABSENT) != expect:
            raise Conflict(f"{part}/{key} changed since it was read.")


def _save(db: sqlite3.Connection, part: str, key: str, text: str, expires: float | None) -> str:
    version = secrets.token_hex(8)  # sorteada: um documento apagado e criado de novo nunca repete a versão antiga
    db.execute("INSERT INTO docs(part, key, version, expires, data) VALUES(?,?,?,?,?) ON CONFLICT(part, key) DO UPDATE "
               "SET version=excluded.version, expires=excluded.expires, data=excluded.data", (part, key, version, expires, text))
    return version


FAR = 86400  # segundos: ninguém marca para tão longe, então foi com a data do Mac adiantada
DEATHS = 20  # o motor separa bem antes o trabalho que derruba o processo; isto é para quando nem ele chega a rodar


class Queue:
    """A fila. Uma mensagem entregue fica com quem a pegou até `ack`, `retry` ou o prazo; a senha do prazo prova quem é o dono.

    `news` acorda quem espera (`send` e `retry` ligam). Depois de `DEATHS` mortes no meio do trabalho a mensagem para e espera alguém.
    """

    def __init__(self, database: Database, now: Clock = time.time):
        self._database = database
        self._now = now
        self.news = threading.Event()

    def send(self, bodies: Sequence[Mapping[str, Any]], *, delay: int = 0) -> None:
        due, texts = self._now() + delay, [_json(body) for body in bodies]
        self._database.write(lambda db: db.executemany("INSERT INTO messages(due, body) VALUES(?,?)", [(due, text) for text in texts]))
        self.news.set()

    def receive(self, limit: int, lease: int, keep: Iterable[Message] = ()) -> list[Message]:
        """`keep`: as que quem chama ainda está trabalhando. O prazo delas é renovado na mesma transação, antes de olhar as vencidas: um Mac
        que dormiu com a mensagem na mão não a entrega de novo ao acordar."""
        kept = [message.handle for message in keep]

        def take(db: sqlite3.Connection) -> list[tuple[Any, ...]]:
            now = self._now()
            db.executemany("UPDATE messages SET until=? WHERE id=? AND lease=? AND until<?",
                           [(now + lease, *handle, now + lease / 2) for handle in kept])
            self._give_back(db, "until<=?", now)
            db.execute("UPDATE messages SET due=? WHERE lease IS NULL AND dead=0 AND due>?", (now, now + FAR))
            return db.execute(
                "UPDATE messages SET lease=?, until=?, deliveries=deliveries+1 WHERE id IN "
                "(SELECT id FROM messages WHERE lease IS NULL AND dead=0 AND due<=? ORDER BY due, id LIMIT ?) "
                "RETURNING due, id, lease, body, deliveries",
                (secrets.token_hex(8), now + lease, now, limit)).fetchall()
        taken = sorted(self._database.write(take))
        return [Message(str(id), json.loads(body), (id, token), deliveries) for _, id, token, body, deliveries in taken]

    def ack(self, message: Message) -> None:
        if message.handle:  # o pedido de um job não saiu da fila, e o motor o confirma como os outros
            self._database.write(lambda db: db.execute("DELETE FROM messages WHERE id=? AND lease=?", message.handle))

    def retry(self, message: Message, delay: int) -> None:
        if message.handle:
            values = (self._now() + delay, *message.handle)
            self._database.write(lambda db: db.execute("UPDATE messages SET lease=NULL, until=NULL, due=? WHERE id=? AND lease=?", values))
            self.news.set()

    def depth(self) -> Depth:
        (waiting, working, dead), = self._database.read(
            "SELECT count(*) FILTER (WHERE dead=0 AND (lease IS NULL OR until<=?1)), "
            "count(*) FILTER (WHERE lease IS NOT NULL AND until>?1), count(*) FILTER (WHERE dead=1) FROM messages", (self._now(),))
        return Depth(waiting, working, dead)

    def dead(self, limit: int) -> list[Message]:
        found = self._database.read("SELECT id, body, deliveries FROM messages WHERE dead=1 ORDER BY id LIMIT ?", (limit,))
        return [Message(str(id), json.loads(body), deliveries=deliveries) for id, body, deliveries in found]

    def redrive(self, limit: int) -> int:
        now = self._now()
        count = self._database.write(lambda db: db.execute(
            "UPDATE messages SET dead=0, lost=0, deliveries=0, due=? "
            "WHERE id IN (SELECT id FROM messages WHERE dead=1 ORDER BY id LIMIT ?)", (now, limit)).rowcount)
        self.news.set()
        return count

    def recover(self) -> int:
        """As mensagens de quem morreu voltam já, sem esperar o prazo. Só quem tem certeza de que está sozinho pode chamar."""
        return self._database.write(lambda db: self._give_back(db, "TRUE"))

    def pause(self, most: float) -> float:
        """Quantos segundos dá para dormir até a próxima mensagem com hora marcada; no máximo `most`."""
        (due,), = self._database.read("SELECT min(due) FROM messages WHERE lease IS NULL AND dead=0")
        return most if due is None else max(0.0, min(most, due - self._now()))

    def _give_back(self, db: sqlite3.Connection, which: str, *values: Any) -> int:
        """Quem tinha a mensagem não respondeu: conta a morte e devolve, ou desiste dela."""
        return db.execute(f"UPDATE messages SET lease=NULL, until=NULL, lost=lost+1, dead=lost+1>=? WHERE lease IS NOT NULL AND {which}",
                          (DEATHS, *values)).rowcount


def _json(value: Mapping[str, Any]) -> str:
    return json.dumps(dict(value), separators=(",", ":"))  # só ASCII: até meio emoji que um app mandou volta idêntico


# Cofre ---------------------------------------------------------------------------------------------------------------------------
class Vault(Protocol):
    """O cofre do Racky visto daqui: um texto por nome. No app quem responde é o cofre de verdade; o motor nunca abre as Chaves do macOS."""

    def read(self, name: str) -> str | None: ...

    def write(self, name: str, text: str) -> None: ...


class Secrets:
    """O cofre é um só para todos os pipelines deste Mac. `locks`: a pasta das travas de `turn`, também uma só."""

    def __init__(self, vault: Vault, locks: Path):
        self._vault, self._locks = vault, locks

    def get(self, name: str) -> dict[str, Any] | None:
        text = self._vault.read(name)
        return None if text is None else json.loads(text)

    def put(self, name: str, value: Mapping[str, Any]) -> None:
        self._vault.write(name, _json(value))

    @contextlib.contextmanager
    def turn(self, name: str) -> Iterator[bool]:
        """A vez de renovar esta conexão: True para um só no Mac inteiro. Se quem a tem morre, o macOS solta sozinho."""
        with _explained():
            self._locks.mkdir(mode=0o700, parents=True, exist_ok=True)
            file = (self._locks / name).open("ab")
        with file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                mine = True
            except BlockingIOError:
                mine = False
            yield mine


class FileVault:
    """Um arquivo 0600, SEM cifra: só para teste e desenvolvimento, com credencial de mentira."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()

    def read(self, name: str) -> str | None:
        return self._all().get(name)

    def write(self, name: str, text: str) -> None:
        with self._lock:
            temp = self._path.with_name(f"{self._path.name}.{secrets.token_hex(4)}")
            with open(os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as file:
                json.dump({**self._all(), name: text}, file)
            os.replace(temp, self._path)

    def _all(self) -> dict[str, str]:
        return json.loads(self._path.read_text("utf-8")) if self._path.exists() else {}
