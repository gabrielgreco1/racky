"""O cliente (`racky/connect/pg.py`) e o conector `postgres` contra um PostgreSQL de verdade, criado só para isto e apagado no fim.

Nada do computador da pessoa é usado: pasta temporária, porta sorteada em 127.0.0.1, usuários, senhas e certificados feitos aqui.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import random
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from racky import http, values
from racky.connect import pg
from racky.engine import worker
from tests.library_case import LibraryCase

LINUX = sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True)
PLACES = ["/opt/homebrew/bin", "/usr/local/bin", *map(str, LINUX), os.environ.get("PATH", "")]
INITDB = shutil.which("initdb", path=os.pathsep.join(PLACES))
OPENSSL = shutil.which("openssl", path=os.pathsep.join(PLACES))
QUIET = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "check": True, "timeout": 60}
HARD = "back \\ slash\ttab\nline\r \\. \\N 'quote' \"double\" ç€😀"
UTC = dt.timezone.utc


class Server:
    """Um PostgreSQL temporário, com senha em SCRAM e, para os usuários `old` e `open`, dos jeitos antigos."""

    def __init__(self):
        self.folder = Path(tempfile.mkdtemp(prefix="racky-pg-"))
        self.password, self.data = secrets.token_hex(12), self.folder / "data"
        try:
            with socket.create_server(("127.0.0.1", 0)) as free:
                self.port = free.getsockname()[1]
            secret = self.folder / "password"
            secret.touch(mode=0o600)
            secret.write_text(self.password)
            self.program("initdb", "-D", self.data, "-U", "admin", "--auth=scram-sha-256", f"--pwfile={secret}", "--no-sync",
                         "--encoding=UTF8", "--locale=C")
            with (self.data / "postgresql.conf").open("a") as conf:
                conf.write(f"port={self.port}\nlisten_addresses='127.0.0.1'\nunix_socket_directories=''\nfsync=off\nautovacuum=off\n"
                           "max_prepared_transactions=4\nshared_buffers=32MB\nlog_min_messages=panic\n")
            (self.data / "pg_hba.conf").write_text("".join(f"host all {who} 127.0.0.1/32 {how}\n" for who, how in (
                ("old", "md5"), ("open", "password"), ("all", "scram-sha-256"))))
            self.program("pg_ctl", "-D", self.data, "-w", "-l", self.folder / "log", "start")
            with self.open() as db:
                for role, kept in (("old", "md5"), ("open", "scram-sha-256"), ("plain", "scram-sha-256")):
                    db.run(f"SET password_encryption = '{kept}'; CREATE ROLE {role} LOGIN PASSWORD '{self.password}'")
        except BaseException:
            self.close()
            raise

    def program(self, name, *arguments):
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "TZ": "UTC"}  # sem LC_ALL o servidor não abre num Mac
        subprocess.run([Path(INITDB).parent / name, *map(str, arguments)], env=env, **QUIET)

    def close(self):
        if (self.data / "postmaster.pid").exists():
            self.program("pg_ctl", "-D", self.data, "-m", "immediate", "-w", "stop")
        shutil.rmtree(self.folder, ignore_errors=True)

    def open(self, user="admin", password=None, host="127.0.0.1", dial=http.dial, database="postgres", **more):
        password = self.password if password is None else password
        return pg.connect(dial, host, self.port, user=user, password=password, database=database, **more)


server: Server


def setUpModule():
    global server
    if INITDB is None:
        raise unittest.SkipTest("needs PostgreSQL (initdb) on this computer")
    server = Server()
    unittest.addModuleCleanup(server.close)


def elsewhere(host, port, timeout=20.0):
    """O servidor do teste com nome de quem está na internet."""
    return http.dial("127.0.0.1", port, timeout)


class Protocol(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(server.open())

    def test_every_type_goes_and_comes_back(self):
        moment, day = dt.datetime(2026, 12, 24, 3, 8, 27, 685851, UTC), dt.date(2026, 2, 28)
        given = {"text": HARD, "bigint": 2 ** 63 - 1, "numeric": Decimal("249.90"), "boolean": True, "bytea": b"\0\xff\\x", "date": day,
                 "timestamptz": moment, "jsonb": {"a": [1, None, HARD], "b": {}}, "json": "loose text"}
        for type, value in given.items():
            for one in (value, None):
                sent = values.dumps(one) if type == "json" and one is not None else one
                with self.subTest(type=type, value=one):
                    self.assertEqual(self.db.query(f"SELECT $1::{type}", [sent]).rows, [(one,)])

    def test_what_has_no_pair_here(self):
        found = self.db.query("""SELECT 'infinity'::timestamptz, '0044-03-15 BC'::date, 'NaN'::numeric, '1e400'::numeric, 'ab '::char(5),
            interval '1 day', '{1,NULL}'::int[], timestamp '2026-01-01 10:00', 1.5::float8""").rows[0]
        self.assertEqual(found[:2] + found[3:], (None, None, Decimal("1e400"), "ab", "1 day", "{1,NULL}",
                                                 dt.datetime(2026, 1, 1, 10, tzinfo=UTC), Decimal("1.5")))
        self.assertTrue(found[2].is_nan())
        for odd in ("[" * 5000 + "]" * 5000, "9" * 5000):  # o Python não lê, então fica como texto e a leitura continua
            self.assertTrue(self.db.query("SELECT $1::json, 7", [odd]).rows == [(odd, 7)])

    def test_a_list_is_a_list_in_sql(self):
        given = ["a", None, HARD, "{x}", ""]
        self.assertEqual(self.db.query("SELECT to_jsonb($1::text[])", [given]).rows, [(given,)])
        self.assertEqual(self.db.query("SELECT 5 = ANY($1::int[]), 6 = ANY($1::int[])", [[4, 5]]).rows, [(True, False)])

    def test_a_value_is_never_part_of_the_command(self):
        for hostile in ("'; DROP TABLE x; --", "$1", "\\'", HARD):
            self.assertEqual(self.db.query("SELECT $1::text", [hostile]).rows, [(hostile,)])

    def test_the_bulk_load(self):
        rows = [(1, HARD, None, {"a": HARD}, b"\0\1"), (2, "", Decimal("-1.50"), [], b""), (3, "\\N", None, None, None)]
        with self.db.transaction():
            self.db.run("CREATE TEMP TABLE bulk (id int, name text, total numeric, more jsonb, raw bytea) ON COMMIT DROP")
            self.assertEqual(self.db.copy("bulk", ["id", "name", "total", "more", "raw"], rows), 3)
            self.assertEqual(self.db.query("SELECT * FROM bulk ORDER BY id").rows, rows)
            self.assertEqual(self.db.copy("bulk", ["id"], []), 0)

    def test_a_bad_row_in_the_bulk_load(self):
        self.db.run("CREATE TEMP TABLE bulk (id int)")
        with self.assertRaises(pg.Error) as caught:
            self.db.copy("bulk", ["id"], [[number] for number in range(100_000)] + [["seven"]])
        self.assertEqual((caught.exception.code, caught.exception.where), ("22P02", 'COPY bulk, line 100001, column id: "seven"'))
        self.assertEqual(self.db.query("SELECT count(*) FROM bulk").rows, [(0,)])  # nada entrou, e a conexão ainda serve
        with self.assertRaises(pg.Error):
            self.db.copy("nothing_here", ["id"], [[1]])
        self.assertEqual(self.db.copy("bulk", ["id"], [[1]]), 1)

    def test_pages_of_a_big_result(self):
        with self.db.transaction():
            pages = list(self.db.pages("SELECT i, repeat('x', $1::int) FROM generate_series(1, 20000) i", [600]))
        self.assertEqual([row[0] for page in pages for row in page.rows], list(range(1, 20_001)))
        self.assertEqual([page.more for page in pages], [True] * (len(pages) - 1) + [False])
        self.assertLessEqual(max(sum(len(row[1]) for row in page.rows) for page in pages), pg.PAGE)
        with self.db.transaction():
            wide = list(self.db.pages("SELECT i, repeat('x', 200000) FROM generate_series(1, 150) i"))
            self.assertLess(len(wide[1].rows), 50)  # a primeira página mostrou que as linhas são largas

    def test_an_error_in_the_middle_of_the_pages(self):
        with self.assertRaises(pg.Error) as caught, self.db.transaction():
            for page in self.db.pages("SELECT 1 / (5000 - i) FROM generate_series(1, 9000) i"):
                self.assertTrue(page.rows)
        self.assertEqual((caught.exception.code, self.db.state), ("22012", "I"))
        self.assertEqual(self.db.query("SELECT 1").rows, [(1,)])

    def test_a_transaction_happens_whole_or_not_at_all(self):
        self.db.run("CREATE TEMP TABLE one (id int UNIQUE)")
        with self.assertRaises(ZeroDivisionError), self.db.transaction():
            self.db.query("INSERT INTO one VALUES (1)")
            raise ZeroDivisionError
        with self.assertRaisesRegex(pg.Broken, "undid the transaction"), self.db.transaction():
            self.db.query("INSERT INTO one VALUES (2)")
            with contextlib.suppress(pg.Error):  # quem engole o erro ainda acha que gravou
                self.db.query("SELECT 1/0")
        self.assertEqual(self.db.query("SELECT * FROM one").rows, [])
        with self.db.transaction():
            self.assertEqual(self.db.query("INSERT INTO one VALUES (3), (4)").count, 2)
        with self.assertRaises(pg.Error) as caught:
            self.db.query("INSERT INTO one VALUES (3)")
        error = caught.exception
        self.assertEqual((error.code, error.constraint, error.detail), ("23505", "one_id_key", "Key (id)=(3) already exists."))

    def test_settings_end_with_the_transaction(self):
        with self.db.transaction():
            self.assertEqual(self.db.query("SELECT current_setting('lock_timeout')").rows, [("30s",)])
        self.assertEqual(self.db.query("SELECT current_setting('lock_timeout')").rows, [("0",)])

    def test_notices_and_the_version(self):
        self.db.run("DO $$ BEGIN RAISE NOTICE 'almost full'; END $$")
        self.assertEqual(self.db.notices, ["almost full"])
        self.assertGreaterEqual(self.db.version, 14)

    def test_when_time_is_over_nothing_keeps_running_there(self):
        slow = self.enterContext(server.open(until=time.time() + 0.5))
        started = time.monotonic()
        with self.assertRaises(pg.TimedOut):
            slow.query("SELECT pg_sleep(20)")
        self.assertLess(time.monotonic() - started, 4)
        self.assertTrue(slow.closed)
        for _ in range(100):
            if not self.db.query("SELECT 1 FROM pg_stat_activity WHERE query LIKE 'SELECT pg_sleep%'").rows:
                break
            time.sleep(0.02)
        else:
            self.fail("the command is still running in the database")

    def test_the_server_hangs_up(self):
        other = self.enterContext(server.open())
        self.db.query("SELECT pg_terminate_backend($1)", [other.query("SELECT pg_backend_pid()").rows[0][0]])
        with self.assertRaises((pg.Error, pg.Broken)):
            other.query("SELECT 1")
        with self.assertRaises(pg.Broken):
            other.query("SELECT 1")
        self.assertTrue(other.closed)

    def test_who_does_not_get_in(self):
        for options, code in (({"password": "wrong"}, "28P01"), ({"user": "nobody"}, "28P01"), ({"database": "nothing"}, "3D000")):
            with self.subTest(options), self.assertRaises(pg.Error) as caught:
                server.open(**options)
            self.assertEqual(caught.exception.code, code)
        with self.assertRaises(pg.Refused) as caught:
            server.open(password="")
        self.assertEqual(caught.exception.why, "password")

    def test_a_password_that_is_not_ascii(self):
        for password in ("senha ção", "\u2168 \u00a0x", "pass\u00adword", "بسم", "a\u0007b"):  # IX, espaço, hífen mole, árabe, sino
            with self.subTest(password):
                self.db.run(f"ALTER ROLE plain PASSWORD '{password}'")
                server.open("plain", password).close()
        self.db.run(f"ALTER ROLE plain PASSWORD '{server.password}'")

    def test_old_kinds_of_password_need_encryption(self):
        for user in ("old", "open"):
            with self.subTest(user), self.assertRaises(pg.Refused) as caught:
                server.open(user)
            self.assertEqual(caught.exception.why, "tls")

    def test_nobody_answers_there(self):
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        with self.assertRaisesRegex(pg.Broken, f"127.0.0.1:{port} is not reachable \\(Connection refused\\)"):
            pg.connect(http.dial, "127.0.0.1", port, user="x")


@unittest.skipUnless(OPENSSL and b"OpenSSL" in subprocess.run([OPENSSL, "version"], capture_output=True).stdout, "needs OpenSSL")
class Encrypted(unittest.TestCase):
    """TLS com certificados feitos aqui. `elsewhere` dá ao mesmo servidor o nome de um banco na internet."""

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="racky-pg-tls-")))
        cls.addClassCleanup(cls.turn, "off")
        cls.ca = cls.certificate("ca", "/CN=Racky test authority", "-addext", "basicConstraints=critical,CA:TRUE")
        cls.other = cls.certificate("other", "/CN=Another authority")
        cls.signed = ["-CA", str(cls.folder / "ca.crt"), "-CAkey", str(cls.folder / "ca.key"),
                      "-addext", "basicConstraints=critical,CA:FALSE"]

    @classmethod
    def certificate(cls, name, subject, *more, key=("rsa:2048",)):
        subprocess.run([OPENSSL, "req", "-x509", "-nodes", "-days", "2", "-subj", subject, "-newkey", *key, *more,
                        "-keyout", cls.folder / f"{name}.key", "-out", cls.folder / f"{name}.crt"], **QUIET)
        return (cls.folder / f"{name}.crt").read_text()

    @classmethod
    def turn(cls, ssl, name=""):
        """Liga ou troca o certificado do servidor, e espera ele passar a mostrar o novo."""
        with server.open() as db:
            files = {"ssl_cert_file": f"{cls.folder}/{name}.crt", "ssl_key_file": f"{cls.folder}/{name}.key"} if name else {}
            for setting, value in {"ssl": ssl, **files}.items():
                db.run(f"ALTER SYSTEM SET {setting} = '{value}'")
            db.run("SELECT pg_reload_conf()")
        for _ in range(200):
            with server.open() as db:
                now = db.query("SELECT current_setting('ssl_cert_file'), current_setting('ssl')").rows[0]
                if now[1] == ssl and (not name or now[0] == f"{cls.folder}/{name}.crt"):
                    return
            time.sleep(0.01)
        raise AssertionError("the server did not take the new certificate")

    def encrypted(self, db):
        return db.query("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()").rows == [(True,)]

    def refused(self, why, **options):
        with self.assertRaises(pg.Refused) as caught:
            server.open(**{"host": "db.example.com", "dial": elsewhere, **options}).close()
        self.assertEqual(caught.exception.why, why, caught.exception)
        return str(caught.exception)

    def test_a_named_certificate(self):
        self.certificate("named", "/CN=anything", *self.signed, "-addext", "subjectAltName=DNS:db.example.com")
        self.turn("on", "named")
        with server.open(host="db.example.com", dial=elsewhere, ca=self.ca) as db:
            self.assertTrue(self.encrypted(db))
        self.assertIn("could not be checked", self.refused("certificate"))                      # ninguém conhece esta autoridade
        self.assertIn("could not be checked", self.refused("certificate", ca=self.other))       # é de outra
        self.assertIn("is for db.example.com, not for db.other.com", self.refused("certificate", ca=self.ca, host="db.other.com"))
        self.assertIn("cannot be read", self.refused("certificate", ca="-----BEGIN CERTIFICATE-----\nnope\n-----END CERTIFICATE-----"))
        with server.open() as db:                                                               # neste computador ninguém fica no meio
            self.assertTrue(self.encrypted(db))
        with self.assertRaises(pg.Refused):  # mas quem colou um certificado quer que confira
            server.open(ca=self.other)
        for user in ("old", "open"):
            with server.open(user) as db:
                self.assertEqual(db.query("SELECT current_user").rows, [(user,)])

    def test_a_certificate_without_an_address(self):
        self.certificate("nameless", "/CN=project:instance", *self.signed)
        self.turn("on", "nameless")
        with server.open(host="10.20.30.40", dial=elsewhere, ca=self.ca) as db:
            self.assertTrue(self.encrypted(db))
        self.refused("certificate", ca=self.other, host="10.20.30.40")

    def test_the_password_is_tied_to_the_certificate(self):
        """O servidor confere o resumo do certificado que NÓS vimos: por isso um intermediário com outro certificado não passa."""
        kinds = {"sha256": (), "sha512": ("-sha512",),
                 "pss": ("-sha384", "-sigopt", "rsa_padding_mode:pss", "-sigopt", "rsa_pss_saltlen:-1")}
        for name, more in kinds.items():
            self.certificate(name, "/CN=db.example.com", *more)
        self.certificate("curve", "/CN=db.example.com", "-pkeyopt", "ec_paramgen_curve:P-384", "-sha384", key=("ec",))
        self.certificate("edwards", "/CN=db.example.com", key=("ed25519",))
        chosen = []
        real = pg._Scram.first
        self.enterContext(mock.patch.object(pg._Scram, "first", lambda scram: (chosen.append(scram.method), real(scram))[1]))
        for name in (*kinds, "curve", "edwards"):
            with self.subTest(name):
                self.turn("on", name)
                chosen.clear()
                server.open(host="db.example.com", dial=elsewhere, ca=(self.folder / f"{name}.crt").read_text()).close()
                self.assertEqual(chosen, ["SCRAM-SHA-256" if name == "edwards" else "SCRAM-SHA-256-PLUS"])  # Ed25519 não tem resumo próprio
        self.turn("on", "curve")
        with mock.patch.object(pg, "_binding", lambda sock: b"x" * 48), self.assertRaisesRegex(pg.Error, "channel binding check failed"):
            server.open()

    def test_a_server_without_encryption(self):
        self.turn("off")
        self.assertIn("did not send the password", self.refused("tls"))
        with server.open() as db:
            self.assertFalse(self.encrypted(db))


# O conector ----------------------------------------------------------------------------------------------------------------------
class PostgresCase(LibraryCase):
    app = "postgres"

    def setUp(self):
        self.db = self.enterContext(server.open())
        self.db.run("DROP SCHEMA public CASCADE; CREATE SCHEMA public; GRANT USAGE ON SCHEMA public TO PUBLIC; "
                    "DROP SCHEMA IF EXISTS sales CASCADE")
        self.code = worker._module(str(self.folder), "connector.py")

    def another(self, **options):
        return self.enterContext(server.open(**options))

    def ask(self, do, *, port=None, **job):
        given = {"host": "127.0.0.1", "port": str(port or server.port), "database": "postgres", "user": "admin",
                 "password": server.password} | job.pop("values", {})
        now = time.time()
        return self.call(do, access={"values": given}, **{"now": now, "deadline": now + 60, **job})

    def said(self, do, **job):
        got = self.ask(do, **job)
        self.assertIsNotNone(got.error, "nobody complained")
        return got.error["kind"], got.error["text"]

    def without_slack(self, **more):
        """Tira as folgas de relógio, que esconderiam um erro na conta de quem está com transação aberta."""
        kinds = {type: kind._replace(slack=kind.slack * 0) for type, kind in self.code.CURSORS.items()}
        self.enterContext(mock.patch.multiple(self.code, CURSORS=kinds, **more))


class Reader:
    """Lê como o motor: guarda a posição de uma vez para a outra."""

    def __init__(self, case, config, **always):
        self.case, self.config, self.always, self.kept, self.seen, self.log = case, config, always, None, {}, []

    def new(self, *, hurried=False, **more):
        """Os `id` que vieram. `hurried`: o tempo já está no fim, então a chamada entrega um pedaço e para."""
        hurry = {"deadline": time.time() + 9} if hurried else {}
        got = self.case.good(self.case.ask("fetch", config=self.config, cursor=self.kept, **{**self.always, **hurry, **more}))
        self.kept, self.log = got.cursor if got.pages else self.kept, got.log
        rows = got.raw("rows")
        self.seen.update((row["id"], row) for row in rows)
        return sorted(row["id"] for row in rows)


TABLE, QUERY = {"table": "t", "cursor": "at"}, {"query": "SELECT * FROM t;", "cursor": "at"}
# Tabela, tabela grande com índice, consulta: cada uma descobre o que mudou do seu jeito.
WAYS = ((TABLE, {}), (TABLE, {"BIG": 0}), (QUERY, {}))
# A posição nunca passa do segundo atual do banco. Como um teste cabe inteiro num segundo, linhas de agora esconderiam qualquer erro na
# conta de quem está com transação aberta. Longe do relógio ele aparece.
AN_HOUR_AGO = "now() - interval '1 hour'"


class Reading(PostgresCase):
    def setUp(self):
        super().setUp()
        self.db.run(f"CREATE TABLE t (id bigserial PRIMARY KEY, note text, at timestamptz DEFAULT {AN_HOUR_AGO})")

    def add(self, count=1, note="x", db=None):
        """Os `id` novos. `at` é a hora em que a transação começou, como em quase todo programa."""
        added = (db or self.db).query("INSERT INTO t(note) SELECT $1 FROM generate_series(1, $2::int) RETURNING id", [note, count])
        return [id for id, in added.rows]

    def test_rows_come_with_their_types(self):
        self.db.run("""CREATE TYPE mood AS ENUM ('fine'); CREATE TYPE place AS (city text, floor int);
            CREATE TABLE every (id uuid, n int, total numeric(10,2), price money, ratio float8, ok bool, day date, at timestamptz,
                                wall timestamp, more jsonb, tags text[], home place, raw bytea, feels mood, "Odd ""Name" text, _v bigint);
            INSERT INTO every VALUES ('6f1f9c2e-8d3b-4c55-9a0e-1c2d3e4f5a6b', 7, 249.90, '$1,249.90', 0.1, true, '2026-02-28',
                                      '2026-01-01 10:00+03', '2026-01-01 10:00', '{"a": [1]}', '{a,NULL}', ROW('Lisboa', 3), '\\x00ff',
                                      'fine', 'x', 9)""")
        got = self.good(self.ask("fetch", config={"table": "every", "cursor": "at"}))
        self.assertEqual(got.raw("rows"), [{
            "id": "6f1f9c2e-8d3b-4c55-9a0e-1c2d3e4f5a6b", "n": 7, "total": "249.90", "price": "1249.90", "ratio": "0.1", "ok": True,
            "day": "2026-02-28", "at": "2026-01-01T07:00:00Z", "wall": "2026-01-01T10:00:00Z", "more": {"a": [1]}, "tags": ["a", None],
            "home": {"city": "Lisboa", "floor": 3}, "raw": "AP8=", "feels": "fine", 'Odd "Name': "x"}])

    def test_only_what_changed_comes_again(self):
        table, query = Reader(self, TABLE), Reader(self, QUERY)
        first = self.add(300)
        self.assertEqual((table.new(), query.new()), (first, first))
        self.assertEqual((table.new(), query.new()), ([], []))
        self.db.run("UPDATE t SET note = 'changed' WHERE id = 5; DELETE FROM t WHERE id = 6")  # o programa esqueceu de mudar `at`
        self.assertEqual(table.new(), [5])
        self.assertIn(5, query.new())  # ainda dentro da folga
        added = self.add(2)
        self.assertEqual(table.new(), added)
        self.assertLessEqual(set(added), set(query.new()))
        self.assertEqual((table.new(), query.new()), ([], []))
        self.assertEqual(table.seen[5]["note"], "changed")

    def test_a_transaction_that_ends_late(self):
        self.db.run("CREATE INDEX ON t (at)")
        for config, more in WAYS:
            for early in (False, True):  # ela já estava aberta quando lemos pela primeira vez
                with self.subTest(config, **more, early=early):
                    self.without_slack(**more)
                    reader, late = Reader(self, config), self.another()
                    self.add(20)
                    if not early:
                        reader.new()
                    late.run("BEGIN")
                    missing = self.add(db=late)
                    for _ in range(4):  # o mundo segue, com horas maiores que a da linha que ainda não apareceu
                        self.assertLessEqual(set(self.add()), set(reader.new()))
                    late.run("COMMIT")
                    self.assertLessEqual(set(missing), set(reader.new()))

    def test_it_ends_between_our_two_looks(self):
        """A linha não estava no instante lido, e um momento depois ninguém a segurava: por isso perguntamos ANTES quem está aberto."""
        self.db.run("CREATE INDEX ON t (at)")
        for config, look, more in ((QUERY, "_now", {}), (TABLE, "_hold", {"BIG": 0})):
            with self.subTest(config):
                self.without_slack(**more)
                reader, late = Reader(self, config), self.another()
                self.add(5)
                reader.new()
                late.run("BEGIN")
                missing = self.add(db=late)
                self.add()
                reader.new()
                real = getattr(self.code, look)

                def and_then_it_ends(*given):
                    found = real(*given)
                    if late.state != "I":
                        late.run("COMMIT")
                    return found
                with mock.patch.object(self.code, look, and_then_it_ends):
                    self.assertNotIn(missing[0], reader.new())
                reader.new()
                self.assertIn(missing[0], reader.seen)

    def test_a_savepoint_and_a_prepared_transaction(self):
        self.db.run("CREATE INDEX ON t (at)")
        for config, more in WAYS:
            with self.subTest(config, **more):
                self.without_slack(**more)
                reader, late, twice = Reader(self, config), self.another(), self.another()
                self.add(3)
                reader.new()
                late.run("BEGIN; SAVEPOINT s")
                missing = self.add(db=late)
                late.run("RELEASE s; SAVEPOINT s2")
                twice.run("BEGIN")
                missing += self.add(db=twice)
                twice.run("PREPARE TRANSACTION 'two steps'")
                for step in ("SELECT 1", "COMMIT", "SELECT 1", "SELECT 1"):  # a preparada continua à espera quando a outra já acabou
                    self.assertLessEqual(set(self.add()), set(reader.new()))
                    late.run(step)
                self.db.run("COMMIT PREPARED 'two steps'")
                reader.new()
                self.assertLessEqual(set(missing), set(reader.seen))

    def test_many_rows_with_the_same_time(self):
        self.db.run("INSERT INTO t(note, at) SELECT i, '2026-12-01' FROM generate_series(1, 6000) i")
        reader, got = Reader(self, QUERY), []
        while not got or "then" in reader.kept:
            got += reader.new(hurried=True)  # para no meio das horas iguais
        self.assertEqual(sorted(got), list(range(1, 6001)))
        self.assertEqual(reader.new(), [])
        self.db.run("INSERT INTO t(note, at) VALUES ('new', '2026-12-01')")
        again = reader.new()
        self.assertIn(6001, again)
        self.assertLess(len(again), 200)  # só a parte que mudou, não os seis mil
        self.assertEqual(reader.new(), [])

    def test_a_first_load_in_pieces_while_everything_moves(self):
        self.enterContext(mock.patch.object(self.code, "RANGE", 1))
        self.add(3000)
        reader, calls = Reader(self, TABLE), 0
        while not reader.kept or "pass" in reader.kept:
            reader.new(hurried=True)
            calls += 1
            if calls == 3:  # as linhas do fim passam para o começo, que já foi lido
                self.db.run("DELETE FROM t WHERE id <= 100")
                self.db.run("VACUUM t")
                self.db.run("UPDATE t SET note = 'moved' WHERE id > 2950")
            elif calls == 6:
                self.db.run("UPDATE t SET note = 'again' WHERE id = 200")
                self.db.run("VACUUM FULL t")
        reader.new()
        self.assertGreater(calls, 10)
        self.assertLessEqual({*range(101, 3001)}, set(reader.seen))
        self.assertEqual({id for id, row in reader.seen.items() if row["note"] == "moved"}, set(range(2951, 3001)))
        self.assertEqual(reader.seen[200]["note"], "again")

    def test_partitions_seen_only_through_the_parent(self):
        self.db.run("""CREATE TABLE sales (id int, at timestamptz) PARTITION BY RANGE (id);
            CREATE TABLE s1 PARTITION OF sales FOR VALUES FROM (0) TO (10);
            CREATE TABLE s2 (id int, at timestamptz); INSERT INTO sales SELECT i, now() FROM generate_series(1, 9) i;
            INSERT INTO s2 SELECT i, now() FROM generate_series(10, 19) i; GRANT SELECT ON sales TO plain""")
        reader = Reader(self, {"table": "sales", "cursor": "at"}, values={"user": "plain"})
        self.assertEqual(reader.new(), list(range(1, 10)))
        self.assertEqual(reader.new(), [])
        self.db.run("ALTER TABLE sales ATTACH PARTITION s2 FOR VALUES FROM (10) TO (20)")  # chega cheia, com linhas gravadas há tempos
        self.assertEqual(reader.new(), list(range(10, 20)))
        self.db.run("ALTER TABLE sales DETACH PARTITION s1; INSERT INTO sales VALUES (15, now())")
        self.assertEqual(reader.new(), [15])

    def test_a_big_table_with_an_index(self):
        """Só olha da coluna para cima: uma linha velha mudada sem mudar a coluna fica de fora, e é isso que a tela explica."""
        self.db.run("INSERT INTO t(note, at) SELECT 'old', now() - interval '9 days' FROM generate_series(1, 50)")
        self.db.run("CREATE INDEX ON t (at)")
        self.enterContext(mock.patch.object(self.code, "BIG", 0))
        reader, fresh = Reader(self, TABLE), self.add(5)
        self.assertEqual(reader.new(), [*range(1, 51), *fresh])
        self.db.run("UPDATE t SET note = 'touched' WHERE id IN (1, 2)")
        self.db.run("UPDATE t SET note = 'touched', at = now() WHERE id = 3")
        reader.new()
        self.db.run("UPDATE t SET note = 'later', at = now() WHERE id = 4; UPDATE t SET note = 'unseen' WHERE id = 5")
        self.assertEqual(reader.new(), [4])
        self.assertEqual((reader.seen[3]["note"], reader.seen[5]["note"]), ("touched", "old"))

    def test_a_big_table_without_an_index(self):
        self.enterContext(mock.patch.object(self.code, "BIG", 1024))
        reader, first = Reader(self, TABLE), self.add(200)
        self.assertEqual(reader.new(), first)
        added = self.add()
        self.assertEqual(reader.new(run=1), added)
        self.assertIn('CREATE INDEX CONCURRENTLY ON "public"."t" ("at");', reader.log[0])
        added = self.add()
        self.assertEqual(reader.new(), [])          # ler tudo de novo já não seria leve: espera a vez
        self.assertEqual(reader.new(run=2), added)  # uma corrida quer o que há agora

    def test_a_row_from_the_future_does_not_hide_the_others(self):
        self.without_slack()
        self.db.run("INSERT INTO t(note, at) VALUES ('typo', '2030-01-01'); ALTER TABLE t ALTER at SET DEFAULT now(); "
                    "CREATE INDEX ON t (at)")
        naive = {"query": "SELECT id, note, at AT TIME ZONE 'UTC' AS at FROM t", "cursor": "at"}
        for config, more in ((TABLE, {"BIG": 0}), (QUERY, {}), (naive, {})):
            with self.subTest(config, **more):
                self.without_slack(**more)
                reader = Reader(self, config)
                self.assertIn(1, reader.new())
                for _ in range(3):
                    self.assertEqual(set(self.add()), set(reader.new()) - {1})

    def test_numbers_that_are_dates(self):
        """Uma data em milissegundos é um número grande: a folga é de tempo, não de mil números."""
        self.db.run("CREATE TABLE ms (id serial, at bigint); INSERT INTO ms(at) VALUES (1798027200000)")
        reader = Reader(self, {"query": "SELECT * FROM ms", "cursor": "at"})
        self.assertEqual(reader.new(), [1])
        self.db.run("INSERT INTO ms(at) VALUES (1798027200000 - 300000)")
        self.assertEqual(reader.new(), [2])

    def test_the_clock_goes_back_one_hour(self):
        """Fim do horário de verão numa coluna sem fuso: 1h05 vem depois de 1h59."""
        self.db.run("CREATE TABLE wall (id serial, at timestamp); INSERT INTO wall(at) VALUES ('2026-10-25 01:59')")
        reader = Reader(self, {"query": "SELECT * FROM wall", "cursor": "at"})
        self.assertEqual(reader.new(), [1])
        self.db.run("INSERT INTO wall(at) VALUES ('2026-10-25 01:05')")
        self.assertEqual(reader.new(), [2])

    def test_an_older_copy_comes_back(self):
        """Um backup, ou a tabela refeita: os números voltam para trás, e o que vem dali em diante não pode ficar escondido."""
        for config, more in ((TABLE, {}), ({"table": "t", "cursor": "id"}, {"BIG": 0}), ({"query": "SELECT * FROM t", "cursor": "id"}, {})):
            with self.subTest(config, **more):
                self.without_slack(**more)
                reader = Reader(self, config)
                self.db.run("TRUNCATE t RESTART IDENTITY")
                self.add(30)
                self.assertEqual(len(reader.new()), 30)
                self.db.run("TRUNCATE t RESTART IDENTITY")
                self.assertEqual(reader.new(), [])
                self.assertEqual((self.add(5), reader.new()), ([1, 2, 3, 4, 5],) * 2)
                self.db.run("TRUNCATE t RESTART IDENTITY")
                self.assertEqual((self.add(2), reader.new()), ([1, 2],) * 2)
                self.assertLessEqual(set(self.add()), set(reader.new()))

    def test_a_table_that_becomes_big(self):
        self.db.run("CREATE INDEX ON t (at)")
        reader, first = Reader(self, TABLE), self.add(4)
        self.assertEqual(reader.new(), first)
        self.without_slack(BIG=0)
        for _ in range(4):
            self.assertEqual(self.add(2), reader.new())

    def test_a_row_without_a_time(self):
        self.db.run("INSERT INTO t(note, at) VALUES ('no time', NULL), ('fine', now())")
        self.assertEqual(Reader(self, TABLE).new(), [1, 2])
        kind, text = self.said("fetch", config=QUERY)
        self.assertEqual((kind, text), ("stop", '"at" is empty in 1 rows, so Racky cannot tell when they changed. In the query, write '
                                                "something like coalesce(at, created_at) as at."))

    def test_a_position_of_something_else_is_not_used(self):
        self.add(4)
        reader = Reader(self, TABLE)
        reader.new()
        self.db.run("CREATE TABLE u AS SELECT id + 10 AS id, at FROM t")
        reader.config = {"table": "u", "cursor": "at"}
        self.assertEqual(reader.new(), [11, 12, 13, 14])
        reader.kept["about"][2] = "1/1"  # um backup voltou noutro servidor: os números de transação de lá são outros
        self.assertEqual(reader.new(), [11, 12, 13, 14])
        reader.config = {"query": "SELECT * FROM u WHERE id > 12", "cursor": "id"}
        self.assertEqual(reader.new(), [13, 14])
        reader.config = {"query": "SELECT * FROM u", "cursor": "id"}
        self.assertEqual(reader.new(), [11, 12, 13, 14])

    def test_too_many_finished_transactions_to_remember(self):
        self.enterContext(mock.patch.object(self.code, "MOST", 3))
        reader, late = Reader(self, TABLE), self.another()
        self.add(2)
        reader.new()
        late.run("BEGIN")
        missing = self.add(db=late)
        added = [id for _ in range(6) for id in self.add()]
        self.assertEqual(reader.new(), added)
        self.assertIn("A transaction is open", reader.log[0])
        self.assertEqual(reader.new(), added[:3])  # repete as que não couberam, mas não perde
        late.run("COMMIT")
        self.assertLessEqual(set(missing), set(reader.new()))

    def test_everything_each_time(self):
        self.add(150)
        for config in ({"table": "t"}, {"query": "SELECT id, note FROM t"}):
            reader = Reader(self, config)
            self.assertEqual((len(reader.new()), len(reader.new())), (150, 150))
        kind, text = self.said("fetch", config={"table": "t"}, deadline=time.time() + 9)
        self.assertEqual((kind, text[:47]), ("stop", "This does not fit in the time of one run. Fill "))

    def test_a_query_cannot_change_anything(self):
        self.add()
        for query in ("WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x", "SELECT 1 AS id, now() AS at) AS t; DROP TABLE t; --",
                      "SELECT nextval('t_id_seq') AS id, now() AS at"):
            for cursor in ("at", ""):
                with self.subTest(query, cursor=cursor):
                    self.assertEqual(self.said("fetch", config={"query": query, "cursor": cursor})[0], "stop")
        self.assertEqual(self.db.query("SELECT count(*), max(id), (SELECT last_value FROM t_id_seq) FROM t").rows, [(1, 1, 1)])

    def test_what_people_get_wrong(self):
        self.add()
        for config, text in (({}, "Choose a table or write a query"), ({**TABLE, **QUERY}, "Choose a table or write a query"),
                             ({"table": "nope"}, 'There is no table "nope" in this database'),
                             ({"table": "a.b.c"}, "is not the name of a table"),
                             ({"table": "t", "cursor": "when"}, 'no column "when" here. The columns are: id, note, at.'),
                             ({**QUERY, "cursor": "note"}, '"note" is not a date, a time or a number')):
            with self.subTest(config):
                kind, said = self.said("fetch", config=config)
                self.assertEqual(kind, "stop")
                self.assertIn(text, said)
        self.assertEqual(self.said("fetch", config=TABLE, values={"user": "plain"}),
                         ("stop", "The database answered: permission denied for table t."))
        self.assertEqual(self.said("test", values={"password": "wrong"})[0], "sign_in")
        self.assertEqual(self.said("test", values={"port": "https"})[0], "sign_in")
        self.assertEqual(self.said("test", port=1), ("retry", "127.0.0.1:1 is not reachable (Connection refused)."))
        self.assertEqual(self.good(self.ask("test")).value, {"account": "admin in postgres"})

    def test_a_query_that_never_ends(self):
        kind, text = self.said("fetch", config={"query": "SELECT 1 AS id, pg_sleep(30)", "cursor": "id"}, deadline=time.time() + 2.8)
        self.assertEqual((kind, text[:61]), ("retry", "The database took too long, so Racky cancelled the command. I"))


class Replica(PostgresCase):
    """Uma cópia de verdade, que só lê: ela não sabe quem abriu uma transação no principal e ainda não gravou."""

    @classmethod
    def setUpClass(cls):
        cls.copy, pass_file = server.folder / "copy", server.folder / "pass"
        pass_file.touch(mode=0o600)
        pass_file.write_text(f"127.0.0.1:{server.port}:*:admin:{server.password}\n")
        with (server.data / "pg_hba.conf").open("a") as rules:
            rules.write("host replication admin 127.0.0.1/32 scram-sha-256\n")
        with server.open() as db:
            db.run("SELECT pg_reload_conf()")
        with socket.create_server(("127.0.0.1", 0)) as free:
            cls.port = free.getsockname()[1]
        server.program("pg_basebackup", "-d", f"host=127.0.0.1 port={server.port} user=admin passfile={pass_file}", "-D", cls.copy,
                       "-R", "-X", "stream", "-c", "fast", "--no-sync")
        with (cls.copy / "postgresql.conf").open("a") as conf:
            conf.write(f"port={cls.port}\n")
        cls.addClassCleanup(server.program, "pg_ctl", "-D", cls.copy, "-m", "immediate", "-w", "stop")
        server.program("pg_ctl", "-D", cls.copy, "-w", "-l", server.folder / "copy.log", "start")

    def caught_up(self):
        at = self.db.query("SELECT pg_current_wal_flush_lsn()::text").rows[0][0]
        with pg.connect(http.dial, "127.0.0.1", self.port, user="admin", password=server.password, database="postgres") as copy:
            for _ in range(500):
                if copy.query("SELECT pg_last_wal_replay_lsn() >= $1::pg_lsn", [at]).rows[0][0]:
                    return
                time.sleep(0.01)
        self.fail("the replica is late")

    def test_a_transaction_that_ends_late_in_the_main_one(self):
        self.without_slack()
        self.db.run(f"CREATE TABLE t (id serial, at timestamptz DEFAULT {AN_HOUR_AGO}); INSERT INTO t SELECT FROM generate_series(1, 50)")
        for config in (TABLE, QUERY):
            with self.subTest(config):
                reader, late = Reader(self, config, port=self.port), self.another()
                self.caught_up()
                reader.new()
                late.run("BEGIN; SELECT now()")
                for _ in range(3):
                    added = self.db.query("INSERT INTO t DEFAULT VALUES RETURNING id").rows[0][0]
                    self.caught_up()
                    self.assertIn(added, reader.new())
                missing = late.query("INSERT INTO t DEFAULT VALUES RETURNING id").rows[0][0]
                late.run("COMMIT")
                self.caught_up()
                self.assertIn(missing, reader.new())
        table = {"name": "x", "key": ["id"], "how": "merge", "columns": {"id": "integer"}}
        self.assertEqual(self.said("prepare", port=self.port, table=table),
                         ("retry", "This is a read-only copy of the database. Racky needs the address of the main one to write."))


class Writers:
    """Vários programas gravando ao mesmo tempo, com transações que se cruzam, demoram, desistem e usam SAVEPOINT."""

    def __init__(self, dice, connections, updates):
        self.dice, self.all, self.updates = dice, list(enumerate(connections)), updates

    def step(self):
        number, db = self.dice.choice(self.all)
        if db.state == "I":
            db.run("BEGIN")
        for _ in range(self.dice.randint(1, 3)):
            inside = self.dice.random() < 0.4
            if inside:
                db.run("SAVEPOINT s")
            if self.dice.random() < 0.6 or not self.updates:
                db.run(f"INSERT INTO t(who, note) SELECT {number}, repeat('new ', 50) FROM generate_series(1, {self.dice.randint(1, 4)})")
            else:
                db.run("UPDATE t SET note = note || '!', at = DEFAULT WHERE id IN "
                       f"(SELECT id FROM t WHERE who = {number} ORDER BY random() LIMIT 3)")
            if inside:
                db.run(self.dice.choice(["RELEASE s", "ROLLBACK TO s"]))
        if self.dice.random() < 0.35:
            db.run(self.dice.choices(["COMMIT", "ROLLBACK"], [5, 1])[0])

    def finish(self):
        for _, db in self.all:
            if db.state != "I":
                db.run("COMMIT")


class NothingIsLost(PostgresCase):
    """Sorteia lances e leituras. No fim, a última versão entregue de cada linha tem que ser a que está na tabela."""

    MOVES = ("VACUUM t", "VACUUM FULL t", "CLUSTER t USING t_pkey")

    def play(self, seed, config, *, steps=100, moves=(), updates=True):
        self.db.run("DROP TABLE IF EXISTS t; CREATE TABLE t (id bigserial PRIMARY KEY, who int, note text, "
                    f"at timestamptz DEFAULT {AN_HOUR_AGO}); CREATE INDEX by_time ON t (at)")
        dice, reader = random.Random(seed), Reader(self, config)
        writers = Writers(dice, [self.another() for _ in range(5)], updates)
        for _ in range(steps):
            writers.step()
            if dice.random() < 0.3:
                reader.new(hurried=dice.random() < 0.4)
            if moves and dice.random() < 0.1:
                with contextlib.suppress(pg.Error):  # quem está gravando segura a tabela: fica para outra vez
                    self.db.run(f"SET lock_timeout = 20; {dice.choice(moves)}")
        writers.finish()
        for _ in range(3):
            reader.new(run=1)  # uma corrida não espera o ritmo de uma tabela grande
        rows = self.db.query("SELECT id, note, at FROM t").rows
        came = {id: (row["note"], row["at"]) for id, row in reader.seen.items()}
        lost = [id for id, note, at in rows if came.get(id) != (note, values.plain(at))]
        self.assertEqual(lost, [], f"seed {seed}: {len(lost)} of {len(rows)} rows are missing or old")
        self.assertGreater(len(rows), 50)

    def test_a_table(self):
        self.without_slack(RANGE=1)
        self.play(1, TABLE, moves=self.MOVES)

    def test_a_big_table_with_an_index(self):
        self.without_slack(BIG=0, RANGE=1)
        self.play(2, TABLE, moves=self.MOVES)

    def test_a_big_table_without_an_index(self):
        self.without_slack(BIG=1, RANGE=1)
        self.enterContext(mock.patch.object(self.code, "_indexed", lambda *_: False))
        self.enterContext(mock.patch.object(self.code, "_due", lambda *_: True))
        self.play(3, TABLE, moves=self.MOVES)

    def test_a_query_by_time(self):
        self.without_slack()
        self.play(4, QUERY)

    def test_a_query_by_number(self):
        self.without_slack()
        self.play(5, {"query": "SELECT * FROM t", "cursor": "id"}, updates=False)


class Writing(PostgresCase):
    def table(self, columns, name="sales.people", key=("id",), how="merge", ids=None):
        return {"name": name, "key": list(key), "how": how, "columns": columns, **({"ids": ids} if ids else {})}

    def save(self, table, *rows, **more):
        """Como o motor: `prepare` e `write`. Devolve o erro, se houve."""
        batch = values.encode(rows) | {"types": {**table["columns"], "_v": "integer"}}
        for got in (self.ask("prepare", table=table, **more), self.ask("write", table=table, batch=batch, **more)):
            if got.error:
                return got.error["kind"], got.error["text"]
        return None

    def there(self, name="sales.people", columns="*"):
        return self.db.query(f"SELECT {columns} FROM {name} ORDER BY 1").rows

    def test_every_type_and_the_newest_first(self):
        columns = {"id": "integer", "name": "text", "total": "decimal", "ok": "boolean", "day": "date", "at": "time", "more": "json",
                   "raw": "bytes"}
        table, moment = self.table(columns), dt.datetime(2026, 1, 1, 10, tzinfo=UTC)
        full = {"id": 1, "name": HARD, "total": Decimal("249.90"), "ok": True, "day": dt.date(2026, 2, 28), "at": moment,
                "more": {"a": [HARD]}, "raw": b"\0\xff"}
        self.assertIsNone(self.save(table, {**full, "_v": 5}, {"id": 2, "more": "loose", "_v": 7}))
        self.assertEqual(self.there(), [(*full.values(), 5), (2, None, None, None, None, None, "loose", None, 7)])
        self.assertEqual(self.good(self.ask("count", table=table)).value, 2)
        found = values.decode(self.good(self.ask("read", table=table, limit=1)).value)
        self.assertEqual(found, [{name: {"id": 2, "more": "loose"}.get(name) for name in columns}])
        self.assertEqual(values.decode(self.ask("read", table=table, limit=9).value)[1], full)

    def test_the_same_thing_twice_and_out_of_order(self):
        table = self.table({"id": "integer", "name": "text", "total": "integer"})
        self.assertIsNone(self.save(table, {"id": 1, "name": "a", "total": 9, "_v": 10}, {"id": 2, "name": "b", "_v": 10}))
        for late in ({"id": 1, "name": "older", "_v": 9}, {"id": 1, "name": "same", "_v": 10}, {"id": 1, "_v": 9, "_deleted": True}):
            self.assertIsNone(self.save(table, late))
            self.assertEqual(self.there(), [(1, "a", 9, 10), (2, "b", None, 10)])
        self.assertIsNone(self.save(table, *({"id": 1, "name": name, "_v": v} for name, v in (("first", 11), ("last", 13), ("middle", 12)))))
        self.assertEqual(self.there()[0], (1, "last", None, 13))  # a linha vem inteira: `total` que não veio está vazio
        gone = ({"id": 1, "_v": 14, "_deleted": True}, {"id": 2, "_v": 11, "_deleted": True})
        self.assertIsNone(self.save(table, *gone, {"id": 2, "name": "back", "_v": 12}))
        self.assertEqual(self.there(), [(2, "back", None, 12)])
        self.assertEqual(self.save(table, {"id": None, "_v": 1}),
                         ("stop", '"id" is empty in a row, and it is what tells one row from another.'))

    def test_of_the_same_version_the_last_one_wins(self):
        table = self.table({"id": "integer", "name": "text"})
        self.assertIsNone(self.save(table, *({"id": number % 50, "name": str(number), "_v": 1} for number in range(2000))))
        self.assertEqual({int(name) for name, in self.there(columns="name")}, {*range(1950, 2000)})

    def test_the_key_of_the_pipeline_changed(self):
        columns = {"id": "integer", "name": "text"}
        self.assertIsNone(self.save(self.table(columns), {"id": 1, "name": "a", "_v": 1}))
        for other in (self.table(columns, key=("id", "name")), self.table(columns, key=(), how="append", ids=["x"])):
            kind, text = self.save(other, {"id": 1, "name": "b", "_v": 2})
            self.assertEqual(kind, "stop")
            self.assertIn('was made with another "key" or "how". Choose another table name', text)
        self.assertEqual(self.there(), [(1, "a", 1)])

    def test_a_copy_of_our_table_with_rows_of_the_person(self):
        self.db.run("CREATE TABLE own (id int PRIMARY KEY, name text, _v bigint); INSERT INTO own VALUES (1, 'old', NULL), (2, 'gone', NULL)")
        table = self.table({"id": "integer", "name": "text"}, "own")
        self.assertIsNone(self.save(table, {"id": 1, "name": "new", "_v": 5}, {"id": 2, "_v": 5, "_deleted": True}))
        self.assertEqual(self.there("own"), [(1, "new", 5)])

    def test_the_connection_falls_in_the_middle_of_a_write(self):
        """Antes do fim nada ficou; depois do fim, quando só a resposta se perdeu, mandar de novo não repete."""
        table = self.table({"text": "text"}, "log", (), "append", ["a", "b"])
        self.good(self.ask("prepare", table=table))
        rows, real = values.encode([{"text": "x", "_v": 1}, {"text": "y", "_v": 1}]), pg.Connection.run
        for when, there in (("INSERT", 0), ("COMMIT", 2)):
            def cut(db, sql):
                if sql.startswith(when) and when == "COMMIT":
                    real(db, sql)
                if sql.startswith(when):
                    db.query("SELECT pg_terminate_backend(pg_backend_pid())")
                return real(db, sql)
            with self.subTest(when):
                with mock.patch.object(pg.Connection, "run", cut):
                    self.assertEqual(self.ask("write", table=table, batch=rows).error["kind"], "retry")
                self.assertEqual(len(self.there("log")), there)
        self.good(self.ask("write", table=table, batch=rows))
        self.assertEqual(self.there("log", "text"), [("x",), ("y",)])

    def test_columns_that_come_later_or_get_wider(self):
        narrow = self.table({"id": "integer", "total": "integer", "at": "time", "raw": "bytes", "note": "text"})
        wide = self.table({"id": "text", "total": "decimal", "at": "text", "raw": "text", "note": "json", "new": "date"})
        self.assertIsNone(self.save(narrow, {"id": 1, "total": 5, "at": dt.datetime(2026, 1, 1, tzinfo=UTC), "raw": b"\0" * 60,
                                             "note": "x", "_v": 1}))
        self.assertIsNone(self.save(wide, {"id": "2", "total": Decimal("0.5"), "at": "soon", "_v": 1}))
        self.assertEqual(self.there(), [("1", Decimal(5), "2026-01-01T00:00:00Z", values.plain(b"\0" * 60), "x", 1, None),
                                        ("2", Decimal("0.5"), "soon", None, None, 1, None)])
        self.assertIsNone(self.save(self.table({"id": "text", "total": "integer"}), {"id": "1", "total": 6, "_v": 2}))  # nunca estreita
        self.assertEqual(self.there(columns="id, total, new"), [("1", Decimal(6), None), ("2", Decimal("0.5"), None)])

    def test_a_table_that_only_grows(self):
        table = self.table({"text": "text"}, "log", (), "append", ["a", "b"])
        for _ in range(2):  # a resposta se perdeu e o motor mandou de novo
            self.assertIsNone(self.save(table, {"text": "same", "_v": 1}, {"text": "same", "_v": 1}))
        self.assertEqual(self.there("log", "text, _row"), [("same", "a"), ("same", "b")])
        alone = self.table({"text": "text"}, "log", (), "append")
        for _ in range(2):  # sem `ids`, duas linhas iguais do mesmo lote ainda são duas
            self.assertIsNone(self.save(alone, {"text": "z", "_v": 1}, {"text": "z", "_v": 1}, run=7))
        self.assertIsNone(self.save(alone, {"text": "z", "_v": 1}, run=8))
        self.assertEqual(len(self.there("log")), 5)

    def test_names(self):
        odd = {"id": "integer", 'a"b': "text", "select": "text", "Ç ã": "text", 'x" int); DROP TABLE sales.people; --': "text"}
        self.assertIsNone(self.save(self.table({"id": "integer"}), {"id": 1, "_v": 1}))
        self.assertIsNone(self.save(self.table(odd, "Sales.Mixed"), {"id": 1, "select": "s", "_v": 1}))
        self.assertIsNone(self.save(self.table({"id": "integer"}, 'sales."Mixed Case"'), {"id": 1, "_v": 1}))
        self.assertIsNone(self.save(self.table({"id": "integer"}, "Order Items; DROP TABLE x"), {"id": 1, "_v": 1}))
        made = self.db.query("SELECT relname FROM pg_class WHERE relkind = 'r' "
                             "AND relnamespace::regnamespace::text IN ('sales', 'public') ORDER BY 1").rows
        self.assertEqual(made, [("Mixed Case",), ("mixed",), ("order items; drop table x",), ("people",)])
        self.assertIsNone(self.save(self.table({"id": "integer"}, "sales.MIXED"), {"id": 2, "_v": 1}))  # acha a que já existe
        self.assertEqual(len(self.there("sales.mixed")), 2)
        for name in ("t" * 64, "a.b.c", ""):
            self.assertIn("is not the name of a table", self.save(self.table({"id": "integer"}, name), {"id": 1, "_v": 1})[1])
        self.assertIn("takes 1 to 63 bytes. Give this column a shorter name in the pipeline.",
                      self.save(self.table({"id": "integer", "c" * 200: "text"}), {"id": 1, "_v": 1})[1])

    def test_somebody_dropped_it_in_the_middle(self):
        table = self.table({"id": "integer", "name": "text"})
        self.assertIsNone(self.save(table, {"id": 1, "name": "a", "_v": 1}))
        batch = values.encode([{"id": 2, "name": "b", "_v": 2}]) | {"types": {**table["columns"], "_v": "integer"}}
        for change in ("DROP TABLE sales.people", "DROP SCHEMA sales CASCADE", "ALTER TABLE sales.people DROP COLUMN name",
                       "ALTER TABLE sales.people DROP CONSTRAINT people_pkey"):
            with self.subTest(change):
                self.db.run(change)
                self.good(self.ask("write", table=table, batch=batch))
                self.assertIn((2, "b"), self.there(columns="id, name"))
                self.db.run("DELETE FROM sales.people")

    def test_a_table_of_the_person(self):
        """Colunas que não são nossas ficam como estavam, os tipos também, e a chave que ela não tem é criada."""
        self.db.run("""CREATE TABLE own (id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name varchar(5), total bigint,
                                         mine text DEFAULT 'mine');
            INSERT INTO own (name, mine) VALUES ('old', 'keep');
            CREATE TABLE bare (id int, code text);
            INSERT INTO bare VALUES (1, 'a'), (1, 'b')""")
        own = self.table({"id": "integer", "name": "text", "total": "decimal"}, "own")
        self.assertIsNone(self.save(own, {"id": 1, "name": "new", "total": Decimal(5), "_v": 1}, {"id": 2, "name": "two", "_v": 1}))
        self.assertEqual(self.there("own", "id, name, total, mine, pg_typeof(total)::text"),
                         [(1, "new", 5, "keep", "bigint"), (2, "two", None, "mine", "bigint")])
        self.assertEqual(self.save(own, {"id": 3, "name": "too long", "_v": 1}),
                         ("stop", "The database answered: name: value too long for type character varying(5)."))
        self.assertIn("Key (id)=(1) is duplicated", self.save(self.table({"id": "integer"}, "bare"), {"id": 2, "_v": 1})[1])
        both = {"id": "integer", "code": "text"}
        self.assertIsNone(self.save(self.table(both, "bare", ("code", "id")), {"id": 1, "code": "b", "_v": 1}))
        self.assertEqual(self.there("bare", "id, code"), [(1, "a"), (1, "b")])
        with mock.patch.object(self.code, "SMALL", 0):  # tabela grande: criar o índice travaria quem grava nela
            self.assertEqual(self.save(self.table(both, "bare", ("code",)), {"id": 1, "code": "b", "_v": 1}), (
                "stop", '"public"."bare" needs a unique index, so the same row is never written twice. Run this once and try again: '
                        'CREATE UNIQUE INDEX CONCURRENTLY ON "public"."bare" ("code");'))
        self.db.run("CREATE VIEW look AS SELECT 1 AS id")
        self.assertIn("is a view", self.save(self.table({"id": "integer"}, "look"), {"id": 1, "_v": 1})[1])

    def test_a_partitioned_table_of_the_person(self):
        self.db.run("CREATE TABLE parts (id int, day date, note text, PRIMARY KEY (id, day)) PARTITION BY RANGE (day); "
                    "CREATE TABLE p26 PARTITION OF parts FOR VALUES FROM ('2026-01-01') TO ('2027-01-01')")
        table = self.table({"id": "integer", "day": "date", "note": "text"}, "parts", ("id", "day"))
        for note in ("a", "b"):
            self.assertIsNone(self.save(table, {"id": 1, "day": dt.date(2026, 5, 1), "note": note, "_v": ord(note)}))
        self.assertEqual(self.there("p26", "id, note"), [(1, "b")])

    def test_a_user_without_permission(self):
        table = self.table({"id": "integer"}, "people")
        self.assertEqual(self.save(table, {"id": 1, "_v": 1}, values={"user": "plain"}), (
            "stop", "The database answered: permission denied for schema public. "
                    "This user needs permission to create and change tables here."))
        self.db.run("ALTER ROLE plain SET default_transaction_read_only = on; GRANT ALL ON SCHEMA public TO plain")
        self.addCleanup(self.db.run, "ALTER ROLE plain RESET ALL")
        self.assertEqual(self.save(table, {"id": 1, "_v": 1}, values={"user": "plain"})[0], "retry")

    def test_two_at_the_same_time(self):
        """O segundo espera o primeiro terminar de criar a tabela, e uma tabela que alguém prende não segura a fila de todos."""
        table, got = self.table({"id": "integer"}, "people"), []
        self.db.run("BEGIN; SELECT pg_advisory_xact_lock(hashtextextended('racky:people', 0)); CREATE TABLE people (id int PRIMARY KEY)")
        second = threading.Thread(target=lambda: got.append(self.ask("prepare", table=table).error))
        second.start()
        for _ in range(500):
            if self.db.query("SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted").rows:
                break
            time.sleep(0.01)
        self.db.run("COMMIT")
        second.join(20)
        self.assertEqual(got, [None])
        self.assertIsNone(self.save(table, {"id": 1, "_v": 1}))
        real = pg.Connection.transaction
        self.db.run("BEGIN; LOCK TABLE people")
        with mock.patch.object(pg.Connection, "transaction", lambda db, kind="", lock_seconds=30: real(db, kind, 0.05)):
            self.assertEqual(self.ask("write", table=table, batch=values.encode([{"id": 2, "_v": 1}])).error["kind"], "retry")
        self.db.run("ROLLBACK")

    def test_five_thousand_rows_at_once(self):
        table = self.table({"id": "integer", "name": "text", "total": "decimal"})
        started = time.monotonic()
        rows = ({"id": number, "name": f"name {number}", "total": Decimal(number) / 7, "_v": 1} for number in range(5000))
        self.assertIsNone(self.save(table, *rows))
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(self.good(self.ask("count", table=table)).value, 5000)
        with mock.patch.object(self.code, "BIG", 0):
            self.db.run("ANALYZE sales.people")
            self.assertEqual(self.ask("count", table=table).value, 5000)  # a estimativa do próprio banco
        with mock.patch.multiple(self.code, SMALL=0, RANGE=1):
            self.assertEqual(self.ask("read", table=table, limit=2).value["rows"][0]["id"], 4999)  # só as últimas páginas
        self.assertEqual(self.ask("count", table=self.table({}, "nothing.here")).value, 0)
        self.assertEqual(self.ask("read", table=self.table({}, "nothing.here"), limit=5).value["rows"], [])


class Tunnel:
    """O intermediário do Mac em miniatura: só abre túneis (`CONNECT`)."""

    def __init__(self, answer=b"HTTP/1.1 200 OK\r\n\r\n"):
        self.asked, self._answer, self._door = [], answer, socket.create_server(("127.0.0.1", 0))
        self.address = "http://127.0.0.1:%d" % self._door.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self._door.close()

    def _serve(self):
        with contextlib.suppress(OSError):
            while True:
                inside, _ = self._door.accept()
                self.asked.append(inside.recv(4096).split(b"\r\n")[0].decode())
                inside.sendall(self._answer)
                if b" 200 " not in self._answer:
                    inside.close()
                    continue
                outside = socket.create_connection(("127.0.0.1", server.port))
                for one, other in ((inside, outside), (outside, inside)):
                    threading.Thread(target=self._carry, args=(one, other), daemon=True).start()

    def _carry(self, one, other):
        with contextlib.suppress(OSError):
            while data := one.recv(65536):
                other.sendall(data)
        for sock in (one, other):
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        one.close()


class ThroughTheProxy(PostgresCase):
    def test_everything_goes_by_the_tunnel(self):
        with contextlib.closing(Tunnel()) as tunnel, mock.patch.dict(os.environ, {"https_proxy": tunnel.address}):
            self.assertEqual(self.good(self.ask("test")).value, {"account": "admin in postgres"})
            slow = server.open(until=time.time() + 0.3)
            with self.assertRaises(pg.TimedOut):
                slow.query("SELECT pg_sleep(9)")
        asked = [line.rpartition(" ")[0] for line in tunnel.asked]  # a versão do HTTP muda com a do Python
        self.assertEqual(asked, [f"CONNECT 127.0.0.1:{server.port}"] * 3)  # o cancelamento também

    def test_the_proxy_says_no(self):
        with (contextlib.closing(Tunnel(b"HTTP/1.1 403 Not in the list\r\n\r\n")) as tunnel,
              mock.patch.dict(os.environ, {"https_proxy": tunnel.address})):
            kind, text = self.said("test")
        self.assertEqual(kind, "retry")
        self.assertIn(f"127.0.0.1:{server.port} is not reachable", text)
