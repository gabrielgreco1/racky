"""O conector `sqlite` contra arquivos de verdade, numa pasta temporária. Aqui não há nada de mentira: o SQLite vem com o Python."""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from racky import values
from racky.engine import worker
from tests.library_case import LibraryCase

ROOT = Path(__file__).resolve().parent.parent
HARD = "back \\ slash\ttab\nline 'quote' \"double\" ç€😀"
UTC = dt.timezone.utc
TABLE, QUERY = {"table": "t", "cursor": "at"}, {"query": "SELECT * FROM t;", "cursor": "at"}


class SqliteCase(LibraryCase):
    app = "sqlite"

    def setUp(self):
        self.place = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="racky-sqlite-")))
        self.file = self.place / "data.sqlite3"
        self.code = worker._module(str(self.folder), "connector.py")

    def open(self, file=None, **more):
        """Outro programa com o mesmo arquivo aberto."""
        return self.enterContext(contextlib.closing(sqlite3.connect(file or self.file, isolation_level=None, **more)))

    def ask(self, do, **job):
        now = time.time()
        config = {"file": str(self.file), **job.pop("config", {})}
        return self.call(do, config=config, **{"now": now, "deadline": now + 60, "scratch": str(self.place), **job})

    def said(self, do, **job):
        got = self.ask(do, **job)
        self.assertIsNotNone(got.error, "nobody complained")
        return got.error["kind"], got.error["text"]

    def good(self, got):
        self.assertIsNone(got.error)
        return got


class Reader:
    """Lê como o motor: guarda a posição de uma vez para a outra."""

    def __init__(self, case, config):
        self.case, self.config, self.kept, self.seen = case, config, None, {}

    def new(self, *, hurried=False, **more):
        """Os `id` que vieram. `hurried`: o tempo já está no fim, então a chamada entrega um pedaço e para."""
        hurry = {"deadline": time.time() + 9} if hurried else {}
        got = self.case.good(self.case.ask("fetch", config=self.config, cursor=self.kept, **{**hurry, **more}))
        self.kept = got.cursor if got.pages else self.kept
        rows = got.raw("rows")
        self.seen.update((row["id"], row) for row in rows)
        return sorted(row["id"] for row in rows)


class Reading(SqliteCase):
    def setUp(self):
        super().setUp()
        self.db = self.open()
        self.db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, note TEXT, at DATETIME)")

    def add(self, *times, note="x"):
        """Os `id` novos, com estas horas."""
        self.db.execute("BEGIN")
        ids = [self.db.execute("INSERT INTO t(note, at) VALUES (?, ?)", [note, at]).lastrowid for at in times]
        self.db.execute("COMMIT")
        return ids

    def test_rows_come_with_their_types(self):
        self.db.execute("""CREATE TABLE every (id BIGINT, name VARCHAR(20), total DECIMAL(10,2), ratio REAL, ok BOOLEAN, day DATE,
            at DATETIME, more JSON, raw BLOB, anything, "Odd ""Name" TEXT, _v INTEGER)""")
        self.db.execute("""INSERT INTO every VALUES (7, 'a', 249.90, 0.1, 1, '2026-02-28', '2026-01-01 10:00:00+03:00', '{"a": [1]}',
            x'00ff', 5, 'x', 9)""")
        config = {"table": "every", "cursor": "id"}
        self.assertEqual(self.good(self.ask("fetch", config=config)).raw("rows"), [
            {"id": 7, "name": "a", "total": "249.9", "ratio": "0.1", "ok": True, "day": "2026-02-28", "at": "2026-01-01T07:00:00Z",
             "more": {"a": [1]}, "raw": "AP8=", "anything": 5, 'Odd "Name': "x"}])
        # O SQLite aceita qualquer coisa em qualquer coluna: o que não combina com o tipo vem como está.
        self.db.execute("DELETE FROM every")
        self.db.execute("""INSERT INTO every VALUES (8, 12, 'n/a', 9e999, 2, 'soon', 1798027200, '{oops', 'text', CAST(x'ff61' AS TEXT),
            NULL, 9)""")
        self.assertEqual(self.good(self.ask("fetch", config=config)).raw("rows"), [
            {"id": 8, "name": "12", "total": "n/a", "ratio": None, "ok": 2, "day": "soon", "at": 1798027200, "more": "{oops", "raw": "text",
             "anything": "\ufffda", 'Odd "Name': None}])

    def test_only_what_changed_comes_again(self):
        table, query = Reader(self, TABLE), Reader(self, QUERY)
        first = self.add(*(f"2026-01-01 10:{minute:02}:00" for minute in range(60)), *["2026-01-01 11:00:00"] * 300)
        self.assertEqual((table.new(), query.new()), (first, first))
        self.assertEqual((table.new(), query.new()), ([], []))
        self.db.execute("UPDATE t SET note = 'changed', at = '2026-01-01 12:00:00' WHERE id = 5")
        self.db.execute("UPDATE t SET note = 'the time did not change' WHERE id = 360")  # ainda dentro da folga: as somas mostram
        for reader in (table, query):
            came = reader.new()
            self.assertLessEqual({5, 360}, set(came))
            self.assertLess(len(came), 20)  # só as partes que mudaram, não as trezentas
            self.assertEqual((reader.new(), reader.seen[5]["note"]), ([], "changed"))

    def test_a_file_that_did_not_change_is_not_read(self):
        reader = Reader(self, TABLE)
        self.add("2026-01-01 10:00:00")
        reader.new()
        self.age()
        self.assertEqual(reader.new(), [])  # guarda o carimbo
        with mock.patch.object(self.code, "_look", side_effect=AssertionError("it was read")):
            self.assertEqual(reader.new(), [])
        self.assertEqual(self.add("2026-01-01 10:00:00"), reader.new())
        self.db.execute("PRAGMA journal_mode = WAL")
        self.age()
        reader.new()
        self.assertEqual(self.add("2026-01-01 10:00:00"), reader.new())  # agora a gravação está só no arquivo do lado

    def test_a_disk_with_a_slow_clock(self):
        """Duas gravações com a mesma hora no disco: a segunda não pode passar despercebida."""
        reader = Reader(self, TABLE)
        for _ in range(3):
            added, when = self.add("2026-01-01 10:00:00"), self.file.stat() if reader.kept else None
            if when:
                os.utime(self.file, ns=(when.st_atime_ns, before.st_mtime_ns))
            before = self.file.stat()
            self.assertEqual(reader.new(), added)

    def test_another_table_starts_over(self):
        self.db.execute("CREATE TABLE u AS SELECT * FROM t")
        first = self.add("2026-01-01 10:00:00", "2026-01-01 10:00:01")
        self.db.execute("INSERT INTO u SELECT * FROM t")
        reader = Reader(self, TABLE)
        self.assertEqual(reader.new(), first)
        for change in ({"table": "u"}, {"cursor": "id"}, {"table": "", "query": "SELECT * FROM t"}):
            reader.config = {**reader.config, **change}
            self.assertEqual((reader.new(), reader.new()), (first, []))

    def age(self):
        """Como se a última gravação já tivesse uns segundos."""
        old = time.time_ns() - 10 ** 10
        for file in self.place.glob("data.sqlite3*"):
            os.utime(file, ns=(old, old))

    def test_a_row_that_shows_up_late(self):
        """O programa guardou uma hora velha e só gravou agora. Numa tabela a linha é achada pelo número; numa consulta, só na folga."""
        table, query = Reader(self, TABLE), Reader(self, QUERY)
        self.add("2026-01-02 10:00:00")
        table.new(), query.new()
        late, very_late = self.add("2026-01-02 08:56:00", "2025-06-01 00:00:00")
        self.assertEqual((table.new(), query.new()), ([late, very_late], [late]))

    def test_many_rows_with_the_same_time(self):
        self.enterContext(mock.patch.multiple(self.code, PAGE=700, SLICE=1500))
        self.db.execute("WITH RECURSIVE i(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM i WHERE n < 6000) "
                        "INSERT INTO t(note, at) SELECT n, '2026-01-01 10:00:00' FROM i")
        self.assertEqual(Reader(self, TABLE).new(), list(range(1, 6001)))
        for config in (TABLE, QUERY):
            with self.subTest(config):
                reader, got = Reader(self, config), []
                while not got or "then" in reader.kept:
                    got += reader.new(hurried=True)  # para no meio das horas iguais
                self.assertEqual(sorted(got), list(range(1, 6001)))
                self.assertEqual(reader.new(), [])
                added = self.add("2026-01-01 10:00:00")
                again = reader.new()
                self.assertLessEqual(set(added), set(again))
                self.assertLess(len(again), 100)
                self.assertEqual(reader.new(), [])
                self.db.execute("DELETE FROM t WHERE id > 6000")

    def test_kinds_of_time(self):
        """Uma hora atrás, em cada jeito de escrever a hora: vem. Dois dias atrás, sem mudar mais nada: já não é da folga."""
        for newest, late, old in (
                ("2026-10-25 01:59:00", "2026-10-25 01:05:00", "2026-10-23 01:05:00"),  # o relógio voltou uma hora
                ("2026-10-25T01:59:00.5Z", "2026-10-25T01:05Z", "2026-10-23T01:05Z"),
                ("2026-10-25T10:00:00+05:30", "2026-10-25T00:00:00-04:00", "2026-10-25T00:00:00+05:30"),  # em UTC: 04:30, 04:00 e 18:30
                ("2026-10-25T10:00:00.000Z", "2026-10-25 09:30:00", "2026-10-25 08:30:00"),  # o programa escreve de dois jeitos
                ("2026-10-25 10:00", "2026-10-25", "2026-10-23"), ("2026-10-25", "2026-10-24", "2026-10-20"),
                (1798027200, 1798027200 - 3400, 1798027200 - 172800), (1798027200.5, 1798023900.25, 1797027200.5),
                (1798027200000, 1798027200000 - 3400000, 1798027200000 - 172800000), (5000, 4100, 3000)):
            with self.subTest(newest):
                self.db.execute("DROP TABLE t")
                self.db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, note TEXT, at)")
                reader = Reader(self, QUERY)
                self.add(newest)
                self.assertEqual(reader.new(), [1])
                self.add(late, old)
                self.assertEqual(reader.new(), [2])

    def test_a_row_from_the_future_does_not_hide_the_others(self):
        for written in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
            for config in (TABLE, QUERY):
                with self.subTest(written, **config):
                    self.db.execute("DELETE FROM t")
                    now = dt.datetime.fromtimestamp(time.time(), UTC)
                    reader, typo = Reader(self, config), self.add(dt.datetime(2030, 1, 1).strftime(written))
                    self.assertEqual(reader.new(), typo)
                    for minutes in range(3):
                        added = self.add((now + dt.timedelta(minutes=minutes)).strftime(written))
                        self.assertLessEqual({*added}, {*reader.new()})      # uma antiga pode vir junto, quando cai na mesma parte (`_sums`)

    def test_an_older_copy_comes_back(self):
        for config in ({"table": "t", "cursor": "id"}, {"query": "SELECT * FROM t", "cursor": "id"}):
            with self.subTest(config):
                self.db.execute("DELETE FROM t")
                reader = Reader(self, config)
                self.assertEqual(len(self.add(*["2026-01-01"] * 3000)), len(reader.new()))
                self.db.execute("DELETE FROM t")
                self.assertEqual(reader.new(), [])
                self.assertEqual((self.add("2026-01-01", "2026-01-01"), reader.new()), ([1, 2],) * 2)

    def test_what_cannot_tell_what_is_new(self):
        empty = '"at" is empty in 1 rows, so Racky cannot tell when they changed. In a query, write something like coalesce(at, created_at)'
        strange = '"at" is not a date, a time or a number in 1 rows, so Racky cannot tell what is new by it. Choose one like updated_at or'
        both = '"at" is text in some rows and a number in others, so Racky cannot tell what is new by it.'
        odd = (b"x", b"2026-01-01", "23/12/2026", "2026-13-01", "2026-01-01 10:00:00 UTC", "now", "2461000.5", "10:30")
        for cell, text in ((None, empty), ("", empty), (5, both), *((one, strange) for one in odd)):
            with self.subTest(cell):
                self.db.execute("DROP TABLE t")
                self.db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, note TEXT, at)")
                self.add("2026-01-01", cell)
                kind, said = self.said("fetch", config=TABLE)
                self.assertEqual((kind, said[:len(text)]), ("stop", text))
        self.db.execute("DELETE FROM t")
        self.assertEqual(Reader(self, TABLE).new(), [])  # tabela vazia não é um problema
        self.add("0001-01-01 00:00:00")  # o "sem data" dos programas em .NET
        self.assertEqual(len(Reader(self, TABLE).new()), 1)

    def test_other_kinds_of_table(self):
        self.db.executescript("""CREATE TABLE pairs (a TEXT, id INT, at TEXT, PRIMARY KEY (a, id)) WITHOUT ROWID;
            CREATE VIEW look AS SELECT * FROM t; CREATE VIRTUAL TABLE words USING fts5(id, at);
            CREATE TABLE named (rowid TEXT, _rowid_ TEXT, id INT, at TEXT);
            CREATE TABLE "Odd ""Name.x" (id INT, at TEXT, double AS (id * 2)); INSERT INTO "Odd ""Name.x" VALUES (3, '2026-01-01');
            INSERT INTO pairs VALUES ('x', 3, '2026-01-01'); INSERT INTO t VALUES (3, 'x', '2026-01-01');
            INSERT INTO named VALUES ('mine', 'mine', 3, '2026-01-01'); INSERT INTO words VALUES (3, '2026-01-01')""")
        for name in ("pairs", "look", "named", "words", '"Odd ""Name.x"', "PAIRS", "odd \"name.x"):
            with self.subTest(name):
                got = self.good(self.ask("fetch", config={"table": name, "cursor": '"AT"'}))
                self.assertEqual([row["id"] for row in got.raw("rows")], [3])
        self.assertEqual(got.raw("rows")[0]["double"], 6)

    def test_a_wide_table(self):
        self.db.execute(f"CREATE TABLE wide (id INTEGER PRIMARY KEY, {', '.join(f'c{number}' for number in range(1500))})")
        self.db.execute("INSERT INTO wide(id, c1499) VALUES (1, 'last')")
        reader = Reader(self, {"table": "wide", "cursor": "id"})
        self.assertEqual((reader.new(), reader.new()), ([1], []))
        self.db.execute("UPDATE wide SET c1499 = 'other'")
        self.assertEqual(reader.new(), [1])

    def test_everything_each_time(self):
        self.add(*["2026-01-01"] * 12)
        self.enterContext(mock.patch.object(self.code, "PAGE", 5))
        for config in ({"table": "t"}, {"query": "SELECT id, note FROM t"}):
            reader = Reader(self, config)
            self.assertEqual((len(reader.new()), len(reader.new())), (12, 12))
        kind, text = self.said("fetch", config={"table": "t"}, deadline=time.time() + 9)
        self.assertEqual((kind, text[:47]), ("stop", "This does not fit in the time of one run. Fill "))
        with mock.patch.object(self.code, "LARGE", 3):  # poucas linhas, mas grandes: a página fecha pelo tamanho
            self.assertEqual(len(self.ask("fetch", config={"table": "t"}).pages), 12)

    def test_nobody_waits_for_the_engine(self):
        """Fora do modo WAL, quem lê não deixa gravar. Entre uma página e outra o arquivo tem que estar livre."""
        self.enterContext(mock.patch.object(self.code, "PAGE", 2))
        self.add(*["2026-01-01"] * 6)
        self.db.execute("PRAGMA busy_timeout = 0")
        for config in (TABLE, QUERY, {"table": "t"}):
            with self.subTest(config):
                node = {"id": "x", "config": {"file": str(self.file), **config}}
                ctx = worker.Context({"node": node, "now": time.time(), "deadline": time.time() + 60})
                pages = self.code.fetch(ctx)
                for _ in range(3):
                    self.assertEqual(len(next(pages)["rows"]), 2)
                    self.db.execute("UPDATE t SET note = note || '!'")  # "database is locked", se alguém estivesse lendo
                pages.close()

    def test_a_query_cannot_change_anything(self):
        self.add("2026-01-01")
        other = self.place / "other.sqlite3"
        self.open(other).execute("CREATE TABLE secret (id)")
        for query in ("SELECT 1 AS id, 2 AS at); DROP TABLE t; --", "DELETE FROM t RETURNING id, at", f"ATTACH '{other}' AS other", "",
                      "PRAGMA user_version = 5", "WITH x AS (SELECT 1) INSERT INTO t(note) SELECT 1",
                      "SELECT load_extension('x') AS id, 1 AS at"):
            for cursor in ("at", ""):
                with self.subTest(query, cursor=cursor):
                    self.assertEqual(self.said("fetch", config={"query": query, "cursor": cursor})[0], "stop")
        self.assertEqual(self.db.execute("SELECT count(*), (SELECT user_version FROM pragma_user_version) FROM t").fetchone(), (1, 0))

    def test_what_people_get_wrong(self):
        self.add("2026-01-01")
        (self.place / "letter.txt").write_text("Dear Ana, " * 200)
        for config, text in (({}, "Choose a table or write a query"), ({**TABLE, **QUERY}, "Choose a table or write a query"),
                             ({"table": "nope"}, 'There is no table "nope" in this file.'),
                             ({"table": "sqlite_schema"}, "is not a name for a table"),
                             ({"table": "t", "cursor": "when"}, 'There is no column "when" here. The columns are: id, note, at.'),
                             ({"query": "SELECT nope FROM t"}, "SQLite answered: no such column: nope."),
                             ({**TABLE, "file": ""}, "There is no file for these tables here. SQLite only works in a pipeline that runs"),
                             ({**TABLE, "file": "shop.sqlite3"}, "with its full path, like /Users/ana/shop.sqlite3"),
                             ({**TABLE, "file": str(self.place)}, "is a folder. Choose the SQLite file itself."),
                             ({**TABLE, "file": "/nowhere/x.db"}, "Racky could not use /nowhere/x.db: No such file or directory."),
                             ({**TABLE, "file": str(self.place / "letter.txt")}, "letter.txt is damaged or is not a SQLite file.")):
            with self.subTest(config):
                kind, said = self.said("fetch", config=config)
                self.assertEqual(kind, "stop")
                self.assertIn(text, said)

    def test_a_query_that_never_ends(self):
        endless = "WITH RECURSIVE i(id) AS (SELECT 1 UNION ALL SELECT id + 1 FROM i) SELECT id FROM i"
        kind, text = self.said("fetch", config={"query": endless, "cursor": "id"}, deadline=time.time() + 2.3)
        self.assertEqual((kind, text[:36]), ("retry", "Reading data.sqlite3 took too long. "))

    def test_somebody_has_the_file_for_himself(self):
        self.db.execute("BEGIN EXCLUSIVE")
        real = sqlite3.connect
        with mock.patch.object(sqlite3, "connect", lambda *given, **more: real(*given, **{**more, "timeout": 0})):
            self.assertEqual(self.said("fetch", config=TABLE), ("retry", "Another program is using data.sqlite3."))

    def test_a_wal_file_where_we_cannot_create_anything(self):
        """É como o sandbox do Mac mostra o arquivo de outro app: só para ler, e o SQLite queria criar dois arquivos ao lado."""
        self.db.execute("PRAGMA journal_mode = WAL")
        self.add("2026-01-01 10:00:00", "2026-01-01 10:00:01")
        self.db.close()
        self.age()
        reader, scratch = Reader(self, TABLE), Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(self.read_only())
        self.assertEqual(reader.new(scratch=str(scratch)), [1, 2])
        self.assertEqual((sorted(file.name for file in self.place.iterdir()), [*scratch.iterdir()]), (["data.sqlite3"], []))

    def test_a_wal_file_that_somebody_left_in_the_middle(self):
        """O outro programa caiu: o que ele gravou por último está só no arquivo do lado. Ler sem isso daria linhas velhas."""
        self.db.execute("PRAGMA journal_mode = WAL")
        self.add("2026-01-01 10:00:00")
        half = self.place / "half"
        half.mkdir()
        for end in ("", "-wal"):
            (half / f"data.sqlite3{end}").write_bytes((self.place / f"data.sqlite3{end}").read_bytes())
        self.file = half / "data.sqlite3"
        with tempfile.TemporaryDirectory() as scratch, self.read_only(half):
            kind, text = self.said("fetch", config=TABLE, scratch=scratch)
        self.assertEqual((kind, text), ("retry", "Another program is in the middle of a change in data.sqlite3. If it goes on, open that "
                                                 "program once so it can finish."))
        self.assertEqual(Reader(self, TABLE).new(), [1])  # onde podemos criar os arquivos, o SQLite termina o que ficou

    def test_macos_says_no(self):
        """O arquivo de outro app pode pedir a permissão da pessoa. O texto diz onde ela dá."""
        with tempfile.TemporaryDirectory() as scratch:
            for refused in (self.file, self.place):
                refused.chmod(0)
                self.addCleanup(refused.chmod, 0o700)
                self.assertEqual(self.said("fetch", config=TABLE, scratch=scratch), (
                    "stop", f"macOS does not let Racky use {self.file}. If it belongs to another app, allow Racky in System Settings, "
                            "Privacy & Security, Full Disk Access."))
                refused.chmod(0o700)

    @contextlib.contextmanager
    def read_only(self, folder=None):
        folder = folder or self.place
        folder.chmod(0o500)
        try:
            yield
        finally:
            folder.chmod(0o700)


class Program:
    """Um programa que grava no mesmo arquivo: olha o relógio, demora até `late`, e só depois consegue a vez. Cada um escreve a hora do seu
    jeito."""

    def __init__(self, dice, db, clock, late):
        self.dice, self.db, self.clock, self.late, self.moment = dice, db, clock, late, None
        self.zone, self.written = dice.choice([(0, "%Y-%m-%d %H:%M:%S"), (0, "%Y-%m-%dT%H:%M:%SZ"), (-3, "%Y-%m-%d %H:%M:%S-03:00")])

    def write(self, moment):
        return (moment + dt.timedelta(hours=self.zone)).strftime(self.written)

    def step(self):
        self.clock[0] += dt.timedelta(seconds=self.dice.choice([0, 0, 1, 40, 900]))
        if self.moment is None or self.dice.random() < 0.5:
            self.moment = self.clock[0]
            return
        at, there = max(self.moment, self.clock[0] - self.late), [id for id, in self.db.execute("SELECT id FROM t ORDER BY id")]
        self.db.execute("BEGIN IMMEDIATE")
        for _ in range(self.dice.choice([1, 2, 3, 4, 60])):
            if self.dice.random() < 0.6 or not there:
                self.db.execute("INSERT INTO t(note, at) VALUES (?, ?)", ["new " * 9, self.write(at)])
            else:
                now = self.write(self.clock[0])
                self.db.execute("UPDATE t SET note = note || '!', at = ? WHERE id = ?", [now, self.dice.choice(there)])
        if self.dice.random() < 0.1 and there:
            self.db.execute("DELETE FROM t WHERE id = ?", [self.dice.choice(there[:-1] or there)])
        self.db.execute(self.dice.choices(["COMMIT", "ROLLBACK"], [5, 1])[0])
        self.moment = None


class NothingIsLost(SqliteCase):
    """Sorteia gravações e leituras. No fim, a última versão entregue de cada linha tem que ser a que está no arquivo."""

    def play(self, seed, config, late, *, steps=250):
        self.enterContext(mock.patch.multiple(self.code, PAGE=7, SLICE=20))
        db, dice, clock = self.open(), random.Random(seed), [dt.datetime(2026, 1, 1)]
        db.execute(dice.choice(["PRAGMA journal_mode = WAL", "PRAGMA journal_mode = DELETE"]))
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, note TEXT, at DATETIME)")
        programs, reader = [Program(dice, self.open(), clock, late) for _ in range(4)], Reader(self, config)
        for _ in range(steps):
            dice.choice(programs).step()
            if dice.random() < 0.25:
                reader.new(hurried=dice.random() < 0.6)
        reader.new(), reader.new()  # termina a leitura que ficou no meio, e faz uma inteira
        self.assertEqual(reader.new(), [])
        rows = db.execute("SELECT id, note, at FROM t").fetchall()
        came = {id: (row["note"], row["at"]) for id, row in reader.seen.items()}
        lost = [id for id, note, at in rows if came.get(id) != (note, values.plain(values.rich(at, "time")))]
        self.assertEqual(lost, [], f"seed {seed}: {len(lost)} of {len(rows)} rows are missing or old")
        self.assertGreater(len(rows), 40)

    def test_a_table(self):
        for seed in range(3):
            with self.subTest(seed=seed):
                self.file = self.place / f"{seed}.sqlite3"
                self.play(seed, TABLE, dt.timedelta(days=9))  # linha nova de uma tabela é achada com qualquer hora

    def test_a_query(self):
        for seed in range(3):
            with self.subTest(seed=seed):
                self.file = self.place / f"{seed}.sqlite3"
                self.play(seed, QUERY, dt.timedelta(minutes=64))


class WritingCase(SqliteCase):
    def table(self, columns, name="people", key=("id",), how="merge", ids=None):
        return {"name": name, "key": list(key), "how": how, "columns": columns, **({"ids": ids} if ids else {})}

    def save(self, table, *rows, **more):
        """Como o motor: `prepare` e `write`. Devolve o erro, se houve."""
        batch = values.encode(rows) | {"types": {**table["columns"], "_v": "integer"}}
        for got in (self.ask("prepare", table=table, **more), self.ask("write", table=table, batch=batch, **more)):
            if got.error:
                return got.error["kind"], got.error["text"]
        return None

    def there(self, name="people", columns="*"):
        with contextlib.closing(sqlite3.connect(self.file)) as db:
            return db.execute(f"SELECT {columns} FROM {name} ORDER BY 1").fetchall()


class Writing(WritingCase):
    def test_every_type_and_the_newest_first(self):
        columns = {"id": "integer", "name": "text", "total": "decimal", "ok": "boolean", "day": "date", "at": "time", "more": "json",
                   "raw": "bytes"}
        table, moment = self.table(columns), dt.datetime(2026, 1, 1, 10, 0, 0, 250000, tzinfo=UTC)
        full = {"id": 1, "name": HARD, "total": Decimal("249.90"), "ok": True, "day": dt.date(2026, 2, 28), "at": moment,
                "more": {"a": [HARD]}, "raw": b"\0\xff"}
        self.assertIsNone(self.save(table, {**full, "_v": 5}, {"id": 2, "more": "loose", "_v": 7}))
        self.assertEqual(self.good(self.ask("count", table=table)).value, 2)
        found = values.decode(self.good(self.ask("read", table=table, limit=1)).value)
        self.assertEqual(found, [{name: {"id": 2, "more": "loose"}.get(name) for name in columns}])
        self.assertEqual(values.decode(self.ask("read", table=table, limit=9).value)[1], full)
        self.assertEqual({file.stat().st_mode & 0o777 for file in self.place.glob("data.sqlite3*")}, {0o600})

    def test_no_digit_is_lost_and_numbers_compare_as_numbers(self):
        hard = ["0.1234567890123456789", "12345678901234567890.5", "9007199254740993", "-0.10", "1E+30", "99.5", "100", "5"]
        table = self.table({"id": "integer", "total": "decimal"})
        self.assertIsNone(self.save(table, *({"id": id, "total": Decimal(text), "_v": 1} for id, text in enumerate(hard))))
        rows = sorted(values.decode(self.ask("read", table=table, limit=99).value), key=lambda row: row["id"])
        self.assertEqual([row["total"] for row in rows], [Decimal(text) for text in hard])
        self.assertEqual(self.there("people WHERE total < 100", "id"), [(3,), (5,), (7,)])  # e não "100" < "99.5"
        self.assertEqual(self.there("people_view WHERE total > 1e15", "id"), [(1,), (2,), (4,)])
        self.assertEqual(self.there("people_view WHERE id = 7", "total / 2, typeof(total)"), [(2.5, "real")])  # 5 / 2 não é 2
        self.assertEqual(self.there("people_view", "*")[7], (7, 5.0))  # sem as colunas do Racky

    def test_the_dates_work_in_sql(self):
        table = self.table({"id": "integer", "at": "time", "day": "date"})
        now = dt.datetime(2026, 12, 24, 3, 8, 27, tzinfo=dt.timezone(dt.timedelta(hours=-3)))
        self.assertIsNone(self.save(table, {"id": 1, "at": now, "day": now.date(), "_v": 1}))
        asked = "at, date(at, '+1 day'), at > datetime('2026-12-24T06:08:26Z'), at > '2026-12-24 06:08:28', day"
        self.assertEqual(self.there("people_view", asked), [("2026-12-24 06:08:27", "2026-12-25", 1, 0, "2026-12-24")])

    def test_the_same_thing_twice_and_out_of_order(self):
        table = self.table({"id": "integer", "name": "text", "total": "integer"})
        self.assertIsNone(self.save(table, {"id": 1, "name": "a", "total": 9, "_v": 10}, {"id": 2, "name": "b", "_v": 10}))
        for late in ({"id": 1, "name": "older", "_v": 9}, {"id": 1, "name": "same", "_v": 10}, {"id": 1, "_v": 9, "_deleted": True}):
            self.assertIsNone(self.save(table, late))
            self.assertEqual(self.there(), [(1, "a", 9, 10), (2, "b", None, 10)])
        three = (("first", 11), ("last", 13), ("middle", 12))
        self.assertIsNone(self.save(table, *({"id": 1, "name": name, "_v": version} for name, version in three)))
        self.assertEqual(self.there()[0], (1, "last", None, 13))  # a linha vem inteira: `total` que não veio está vazio
        gone = ({"id": 1, "_v": 14, "_deleted": True}, {"id": 1, "name": "older than the end", "_v": 13},
                {"id": 2, "_v": 11, "_deleted": True})
        self.assertIsNone(self.save(table, *gone, {"id": 2, "name": "back", "_v": 12}))
        self.assertEqual(self.there(), [(2, "back", None, 12)])
        self.assertEqual(self.save(table, {"id": None, "_v": 1}),
                         ("stop", '"id" is empty in a row, and it is what tells one row from another.'))

    def test_columns_that_come_later_or_get_wider(self):
        narrow = self.table({"id": "integer", "zip": "integer", "at": "time", "ok": "boolean", "raw": "bytes", "note": "text",
                             "price": "decimal"})
        self.assertIsNone(self.save(narrow, {"id": 1, "zip": 1310, "at": dt.datetime(2026, 1, 1, tzinfo=UTC), "ok": True, "raw": b"\0\1",
                                             "note": "x", "price": Decimal("1E+20"), "_v": 1}))
        with contextlib.closing(sqlite3.connect(self.file)) as db:  # a pessoa também mexe nela
            db.executescript("ALTER TABLE people ADD COLUMN mine TEXT DEFAULT 'mine'; CREATE INDEX by_zip ON people (zip); "
                             "CREATE VIEW hers AS SELECT id, zip FROM people")
        wide = self.table({**dict.fromkeys(("id", "zip", "at", "ok", "raw", "price"), "text"), "note": "json", "new": "date"})
        self.assertIsNone(self.save(wide, {"id": "B-2", "zip": "01310", "at": "soon", "note": [1], "new": dt.date(2026, 1, 2), "_v": 1}))
        self.assertEqual(self.there(columns="id, zip, at, ok, raw, note, price, mine, new"), [
            ("1", "1310", "2026-01-01T00:00:00Z", "true", "AAE=", '"x"', "100000000000000000000", "mine", None),
            ("B-2", "01310", "soon", None, None, "[1]", None, "mine", "2026-01-02")])
        self.assertEqual(self.there("sqlite_schema WHERE type = 'index' AND sql IS NOT NULL", "name"), [("by_zip",)])
        self.assertEqual(self.there("hers"), [("1", "1310"), ("B-2", "01310")])
        self.assertEqual(self.there("people_view", "zip, new"), [("01310", "2026-01-02"), ("1310", None)])
        narrow = self.table({"id": "text", "zip": "integer", "ok": "boolean"})
        self.assertIsNone(self.save(narrow, {"id": "1", "zip": 6, "ok": False, "_v": 2}))
        self.assertEqual(self.there(columns="id, zip, ok")[0], ("1", "6", "false"))  # nunca estreita

    def test_a_column_that_the_person_added(self):
        """Ela não foi escrita por nós, então não muda de tipo. E a tabela não pode ser refeita à toa em cada gravação."""
        self.assertIsNone(self.save(self.table({"id": "integer"}), {"id": 1, "_v": 1}))
        with contextlib.closing(sqlite3.connect(self.file)) as db:
            db.executescript("ALTER TABLE people ADD COLUMN zip INTEGER; ALTER TABLE people ADD COLUMN at TIMESTAMP DEFAULT '2026-01-01'")
        with mock.patch.object(self.code, "_view", wraps=self.code._view) as view:
            wide = self.table({"id": "integer", "zip": "text", "at": "text"})
            before = self.there("pragma_schema_version")
            self.assertIsNone(self.save(wide, {"id": 1, "zip": "B-1", "at": "soon", "_v": 2}, {"id": 2, "zip": "01310", "_v": 2}))
            self.assertEqual((self.there(columns="id, zip, at"), view.call_count), ([(1, "B-1", "soon"), (2, 1310, None)], 2))
        self.assertEqual(self.there("pragma_schema_version")[0][0], before[0][0] + 2)  # só a vista, que ganhou as colunas novas

    def test_capital_letters_in_a_column(self):
        """Para o SQLite `Zip` e `zip` são a mesma coluna, mas `ação` e `AÇÃO` não."""
        self.assertIsNone(self.save(self.table({"id": "integer", "Zip": "integer"}), {"id": 1, "Zip": 1310, "_v": 1}))
        self.assertIsNone(self.save(self.table({"id": "integer", "zip": "text"}), {"id": 2, "zip": "01310", "_v": 1}))
        self.assertEqual(self.there(columns="id, zip"), [(1, "1310"), (2, "01310")])
        for number, name in enumerate(("ação", "AÇÃO"), 3):
            self.assertIsNone(self.save(self.table({"id": "integer", name: "text"}), {"id": number, name: "x", "_v": 1}))
        self.assertEqual(self.there(columns='id, "ação", "AÇÃO"')[2:], [(3, "x", None), (4, None, "x")])
        self.assertEqual(self.save(self.table({"id": "integer", "Zip": "text", "zip": "text"}), {"id": 1, "Zip": "a", "zip": "b", "_v": 2}),
                         ("stop", 'SQLite sees "Zip" and "zip" as the same column. Rename one of them in the pipeline.'))

    def test_the_key_of_the_pipeline_changed(self):
        columns = {"id": "integer", "name": "text"}
        said = ("stop", '"people" was made with another "key" or "how". Choose another table name, or delete this table and Racky makes it again.')
        self.assertIsNone(self.save(self.table(columns), {"id": 1, "name": "a", "_v": 1}))
        for other in (self.table(columns, key=("id", "name")), self.table(columns, key=(), how="append", ids=["x"])):
            self.assertEqual(self.save(other, {"id": 1, "name": "b", "_v": 2}), said)
        self.assertEqual(self.there(), [(1, "a", 1)])

    def test_a_copy_of_our_table_with_rows_of_the_person(self):
        with contextlib.closing(sqlite3.connect(self.file)) as db:
            db.executescript("""CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT, _v INTEGER); CREATE INDEX people_by_name ON people (id);
                INSERT INTO people VALUES (1, 'old', NULL), (2, 'gone', NULL)""")
        table = self.table({"id": "integer", "name": "text"})
        self.assertIsNone(self.save(table, {"id": 1, "name": "new", "_v": 5}, {"id": 2, "_v": 5, "_deleted": True}))
        self.assertEqual(self.there(), [(1, "new", 5)])
        self.assertIsNone(self.save(self.table({"id": "integer", "name": "text"}, key=("name",)), {"id": 3, "name": "b", "_v": 5}))

    def test_a_table_that_only_grows(self):
        table = self.table({"text": "text"}, "log", (), "append", ["a", "b"])
        for _ in range(2):  # a resposta se perdeu e o motor mandou de novo
            self.assertIsNone(self.save(table, {"text": "same", "_v": 1}, {"text": "same", "_v": 1}))
        self.assertEqual(self.there("log", "text, _row"), [("same", "a"), ("same", "b")])
        alone = self.table({"text": "text"}, "log", (), "append")
        for _ in range(2):  # sem `ids`, duas linhas iguais do mesmo lote ainda são duas
            self.assertIsNone(self.save(alone, {"text": "z", "_v": 1}, {"text": "z", "_v": 1}, run=7))
        self.assertIsNone(self.save(alone, {"text": "z", "_v": 1}, run=8))
        self.assertEqual((len(self.there("log")), self.there("log_view")[0]), (5, ("same",)))

    def test_names(self):
        odd = {"id": "integer", 'a"b': "text", "select": "text", "Ç ã": "text", 'x" int); DROP TABLE people; --': "text"}
        for name in ("people", "Order Items; DROP TABLE people", '"Quo""ted"', "sales.orders"):
            with self.subTest(name):
                self.assertIsNone(self.save(self.table(odd, name), {"id": 1, "select": "s", 'a"b': HARD, "_v": 1}))
                self.assertEqual(self.ask("read", table=self.table(odd, name), limit=2).value["rows"][0]['a"b'], HARD)
        self.assertIsNone(self.save(self.table({"id": "integer"}, "PEOPLE"), {"id": 2, "_v": 1}))  # acha a que já existe
        self.assertEqual(self.there("sqlite_schema WHERE type = 'table'", "name"),
                         [("Order Items; DROP TABLE people",), ('Quo"ted',), ("people",), ("sales.orders",)])
        for name in ("sqlite_stuff", "", "a\0b"):
            self.assertIn("is not a name for a table", self.save(self.table(odd, name), {"id": 1, "_v": 1})[1])

    def test_a_table_of_the_person(self):
        """Colunas que não são nossas ficam como estavam, os tipos também, e a chave que ela não tem é criada."""
        with contextlib.closing(sqlite3.connect(self.file)) as db:
            db.executescript("""CREATE TABLE own (Id INTEGER PRIMARY KEY, Name VARCHAR(5) NOT NULL, "total" INTEGER, mine DEFAULT 'mine');
                INSERT INTO own (name, mine) VALUES ('old', 'keep'); CREATE TABLE bare (id INT, code TEXT);
                INSERT INTO bare VALUES (1, 'a'), (1, 'b'); CREATE VIEW look AS SELECT 1 AS id;
                CREATE VIRTUAL TABLE words USING fts5(id)""")
        own = self.table({"id": "integer", "name": "text", "total": "decimal"}, "own")
        self.assertIsNone(self.save(own, {"id": 1, "name": "new", "total": Decimal("5.5"), "_v": 1}, {"id": 2, "name": "two", "_v": 1}))
        self.assertEqual(self.there("own", "id, name, total, mine"), [(1, "new", 5.5, "keep"), (2, "two", None, "mine")])
        self.assertEqual(self.there("sqlite_schema WHERE name LIKE 'own%'", "name"), [("own",)])  # nada de vista ao lado da tabela dela
        self.assertIn('"total" INTEGER', self.there("sqlite_schema WHERE name = 'own'", "sql")[0][0])
        self.assertEqual(self.save(own, {"id": 3, "_v": 1}), ("stop", "SQLite answered: NOT NULL constraint failed: own.Name."))
        both = {"id": "integer", "code": "text"}
        self.assertIn("UNIQUE constraint failed", self.save(self.table(both, "bare"), {"id": 2, "_v": 1})[1])
        self.assertEqual(self.there("bare"), [(1, "a"), (1, "b")])  # e a coluna `_v`, que já tinha entrado, também foi desfeita
        self.assertIsNone(self.save(self.table(both, "bare", ("code", "id")), {"id": 1, "code": "b", "_v": 1}))
        self.assertEqual(self.there("bare"), [(1, "a", 0), (1, "b", 1)])
        for name in ("look", "words"):
            self.assertEqual(self.save(self.table({"id": "integer"}, name), {"id": 1, "_v": 1}),
                             ("stop", f'"{name}" is not a plain table, and rows can only be written to one. Choose another name.'))

    def test_a_view_name_that_is_taken(self):
        with contextlib.closing(sqlite3.connect(self.file)) as db:
            db.executescript("CREATE TABLE people_view (a); INSERT INTO people_view VALUES ('hers')")
        self.assertIsNone(self.save(self.table({"id": "integer"}), {"id": 1, "_v": 1}))
        self.assertEqual((self.there(), self.there("people_view")), ([(1, 1)], [("hers",)]))

    def test_somebody_dropped_it_in_the_middle(self):
        table = self.table({"id": "integer", "name": "text"})
        self.assertIsNone(self.save(table, {"id": 1, "name": "a", "_v": 1}))
        less = "DROP VIEW people_view; ALTER TABLE people DROP COLUMN name"
        for turn, change in enumerate(("DROP TABLE people", "DROP VIEW people_view", less)):
            with self.subTest(change):
                with contextlib.closing(sqlite3.connect(self.file)) as db:
                    db.executescript(change)
                batch = values.encode([{"id": 2, "name": "b", "_v": 2 + turn}]) | {"types": {**table["columns"], "_v": "integer"}}
                self.good(self.ask("write", table=table, batch=batch))
                self.assertIn((2, "b"), self.there("people_view", "id, name"))

    def test_a_number_that_does_not_fit(self):
        table = self.table({"id": "integer", "views": "integer"})
        self.assertEqual(self.save(table, {"id": 1, "views": 2 ** 63, "_v": 1}),
                         ("stop", '"views" has a number too big for SQLite. Keep it as text.'))
        self.assertIsNone(self.save(table, {"id": -2 ** 63, "views": 2 ** 63 - 1, "_v": 1}))

    def test_text_that_sqlite_does_not_take(self):
        table = self.table({"id": "text", "name": "text", "more": "json"})
        self.assertIsNone(self.save(table, {"id": "a\0b", "name": "x\ud83d\0", "more": {"k\ud83d": "v\ud83d"}, "_v": 1}))
        self.assertEqual(self.there(columns="id, name, more"), [("ab", "x?", '{"k?":"v?"}')])

    def test_before_the_first_row(self):
        table = self.table({"id": "integer"})
        self.assertEqual((self.ask("count", table=table).value, self.ask("read", table=table, limit=5).value["rows"]), (0, []))
        self.assertFalse(self.file.exists())  # olhar não cria nada
        self.assertIsNone(self.save(table, {"id": 1, "_v": 1}))
        other = self.table({"id": "integer"}, "other")
        self.assertEqual((self.ask("count", table=other).value, self.ask("read", table=other, limit=5).value["rows"]), (0, []))
        self.assertEqual(self.said("prepare", table=table, config={"file": "/nowhere/x.db"}),
                         ("stop", "Racky could not use /nowhere/x.db: No such file or directory."))

    def test_what_sqlite_says(self):
        """Cada erro do SQLite vira a decisão certa do motor: esperar ou parar."""
        ctx = worker.Context({})
        for name, kind, text in (("SQLITE_BUSY_SNAPSHOT", worker.Retry, "Another program is using x."),
                                 ("SQLITE_FULL", worker.Retry, "This Mac has no free space left."),
                                 ("SQLITE_INTERRUPT", worker.Retry, "Too slow."),
                                 ("SQLITE_CORRUPT_INDEX", worker.Stop, "x is damaged or is not a SQLite file."),
                                 ("SQLITE_ERROR", worker.Stop, "SQLite answered: it failed.")):
            error = sqlite3.OperationalError("it failed")
            error.sqlite_errorcode = getattr(sqlite3, name)
            with self.subTest(name), self.assertRaises(kind) as caught, self.code._explained(ctx, Path("/x"), "Too slow."):
                raise error
            self.assertEqual(str(caught.exception), text)

    def test_five_thousand_rows_at_once(self):
        table = self.table({"id": "integer", "name": "text", "total": "decimal"})
        rows = [{"id": number, "name": f"name {number}", "total": Decimal(number) / 7, "_v": 1} for number in range(5000)]
        started = time.monotonic()
        self.assertIsNone(self.save(table, *rows))
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(self.ask("count", table=table).value, 5000)


class ManyProcesses(WritingCase):
    """Vários processos no mesmo arquivo ao mesmo tempo, e um que morre no meio."""

    WRITER = """
import sys, time
sys.path.insert(0, {root!r})
from racky.engine.worker import InProcess
name, first, times = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
print("ready", flush=True)
sys.stdin.readline()
for turn in range(times):
    rows = [{{"id": first + turn * 10 + one, "turn": turn, "_v": 1}} for one in range(10)]
    job = {{"do": "write", "folder": {folder!r}, "file": "connector.py", "node": {{"id": "x", "config": {{"file": {file!r}}}}},
           "table": {{"name": name, "key": ["id"], "how": "merge", "columns": {{"id": "integer", "turn": "integer"}}}},
           "batch": {{"types": {{}}, "rows": rows}}, "now": time.time(), "deadline": time.time() + 60}}
    for message in InProcess().run(job):
        if "error" in message:
            sys.exit(message["error"]["text"])
    print(turn, flush=True)
"""

    def start(self, name, first, times):
        code = self.WRITER.format(root=str(ROOT), folder=str(self.folder), file=str(self.file))
        process = subprocess.Popen([sys.executable, "-B", "-c", code, name, str(first), str(times)], text=True, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline(), "ready\n")
        return process

    def whole(self):
        self.assertEqual(self.there("pragma_integrity_check"), [("ok",)])

    def test_at_the_same_time(self):
        """Ninguém perde linha nem estraga o arquivo, com duas tabelas e a primeira gravação de todos no mesmo instante."""
        writers = [self.start(name, first, 12) for name, first in (("one", 0), ("one", 1000), ("two", 0), ("two", 1000))]
        for process in writers:
            process.stdin.write("go\n")
            process.stdin.flush()
        self.assertEqual([process.wait(40) for process in writers], [0, 0, 0, 0], [process.stderr.read()[-500:] for process in writers])
        self.assertEqual((len(self.there("one")), len(self.there("two"))), (240, 240))
        self.whole()

    def test_one_dies_in_the_middle(self):
        process = self.start("one", 0, 10 ** 6)
        process.stdin.write("go\n")
        process.stdin.flush()
        for _ in range(5):
            said = int(process.stdout.readline())
        time.sleep(random.random() / 50)
        process.kill()
        process.wait(10)
        rows = self.there("(SELECT turn, count(*) FROM one GROUP BY 1)")
        self.assertGreaterEqual(len(rows), said + 1)               # o que ele disse que gravou está lá
        self.assertEqual({count for _, count in rows}, {10})       # e nenhum lote pela metade
        self.whole()
        table = self.table({"id": "integer", "turn": "integer"}, "one")
        self.assertIsNone(self.save(table, {"id": -1, "turn": -1, "_v": 1}))  # a vez não ficou presa

    def test_a_turn_that_never_comes(self):
        self.assertIsNone(self.save(self.table({"id": "integer"}), {"id": 1, "_v": 1}))
        with (self.place / "data.sqlite3.turn").open("ab") as turn:
            self.code.fcntl.flock(turn, self.code.fcntl.LOCK_EX)
            self.assertEqual(self.said("prepare", table=self.table({"id": "integer"}), deadline=time.time() + 5.1),
                             ("retry", "Another step is writing to this file."))


if __name__ == "__main__":
    unittest.main()
