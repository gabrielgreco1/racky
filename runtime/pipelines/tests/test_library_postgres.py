"""O que se prova do PostgreSQL sem ter um: o login contra servidores que mentem, os textos que vão pela rede e as contas da leitura.

Com um PostgreSQL de verdade: `tests/live/test_postgres_live.py`.
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import hashlib
import hmac
import socket
import struct
import threading
import time
import unittest
from decimal import Decimal
from unittest import mock

from racky import http
from racky.connect import pg, standard
from racky.engine import worker
from tests.library_case import LibraryCase

PASSWORD = "a password only for this test"


def message(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack("!I", len(body) + 4) + body


READY = message(b"R", struct.pack("!I", 0)) + message(b"S", b"server_version\x0017.2\0") + message(b"K", b"12345678") + message(b"Z", b"I")


class Liar:
    """Um servidor de mentira: `talk(sock)` é a conversa depois que o cliente se apresentou. Guarda tudo que chegou em `heard`."""

    def __init__(self, talk, tls=b"N"):
        self.heard, self._talk, self._tls = b"", talk, tls
        self._door = socket.create_server(("127.0.0.1", 0))
        self.port = self._door.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._door.close()
        self._thread.join(5)

    def take(self, sock, size=65536):
        data = sock.recv(size)
        self.heard += data
        return data

    def _serve(self):
        with contextlib.suppress(OSError), self._door.accept()[0] as sock:
            self.take(sock, 8)
            sock.sendall(self._tls)
            if self._tls and self.take(sock):
                self._talk(sock)
            while self._tls and self.take(sock):
                pass


class Scram:
    """O lado do servidor no SCRAM-SHA-256, com um defeito escolhido."""

    def __init__(self, liar_of, fault=""):
        self.server, self.fault, self.salt = liar_of, fault, b"0123456789abcdef"

    def __call__(self, sock):
        sock.sendall(message(b"R", struct.pack("!I", 10) + b"SCRAM-SHA-256\0\0"))
        first = self.server().take(sock).split(b"n,,")[1].decode()
        nonce = first.partition("r=")[2]
        rounds = 2 ** 31 if self.fault == "rounds" else 4096
        shared = {"nonce": "another", "same nonce": nonce}.get(self.fault, nonce + "server")
        reply = f"r={shared},s={base64.b64encode(self.salt).decode()},i={rounds}"
        sock.sendall(message(b"R", struct.pack("!I", 11) + reply.encode()))
        if self.fault == "early":  # diz "pode entrar" sem provar nada
            sock.sendall(READY)
            return
        final = self.server().take(sock)[5:].decode()
        salted = hashlib.pbkdf2_hmac("sha256", PASSWORD.encode(), self.salt, 4096)
        key = hmac.digest(salted, b"Server Key", "sha256")
        said = ",".join([first, reply, final.rpartition(",p=")[0]])
        proof = base64.b64encode(hmac.digest(key, said.encode(), "sha256" if self.fault != "proof" else "sha512")[:32])
        if self.fault != "silent":  # quem não sabe a senha entra sem mandar a assinatura
            sock.sendall(message(b"R", struct.pack("!I", 12) + b"v=" + proof))
        sock.sendall(READY)


class SignIn(unittest.TestCase):
    def enter(self, port, host="127.0.0.1", **more):
        def here(_, port, seconds):
            return http.dial("127.0.0.1", port, seconds)
        return pg.connect(here, host, port, user="racky", **{"password": PASSWORD, "until": time.time() + 10, **more})

    def refused(self, talk, tls=b"N", **more):
        with Liar(talk, tls) as liar:
            with self.assertRaises((pg.Refused, pg.Broken)) as caught:
                self.enter(liar.port, **more).close()
        self.assertNotIn(PASSWORD.encode(), liar.heard)
        return caught.exception, liar.heard

    def scram(self, fault=""):
        made = []
        made.append(Liar(Scram(lambda: made[0], fault)))
        return made[0]

    def test_the_example_of_the_standard(self):
        """RFC 7677, seção 3."""
        scram = pg._Scram("pencil", ["SCRAM-SHA-256"], None, False)
        scram._nonce, scram.bare = "rOprNGfwEbeRWgbNEkqO", "n=user,r=rOprNGfwEbeRWgbNEkqO"
        self.assertEqual(scram.answer("r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096"),
                         "c=biws,r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,p=dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ=")
        scram.check("v=6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4=")
        self.assertTrue(scram.proved)

    def test_a_server_that_knows_the_password(self):
        with self.scram() as liar, self.enter(liar.port) as db:
            self.assertEqual((db.version, db.state), (17, "I"))
        self.assertNotIn(PASSWORD.encode(), liar.heard)

    def test_a_server_that_does_not_know_the_password(self):
        for fault in ("proof", "silent", "early", "nonce", "same nonce", "rounds"):
            with self.subTest(fault):
                started = time.monotonic()
                with self.scram(fault) as liar, self.assertRaises(pg.Refused) as caught:
                    self.enter(liar.port).close()
                self.assertEqual(caught.exception.why, "server")
                self.assertLess(time.monotonic() - started, 3)  # e não passa a tarde fazendo as contas que ele pediu

    def test_the_password_never_goes_in_the_open(self):
        for method, extra in ((3, b""), (5, b"salt")):
            with self.subTest(method):
                error, heard = self.refused(lambda sock: sock.sendall(message(b"R", struct.pack("!I", method) + extra)))
                self.assertEqual(error.why, "tls")
                inner = hashlib.md5((PASSWORD + "racky").encode()).hexdigest()
                self.assertNotIn(hashlib.md5(inner.encode() + b"salt").hexdigest().encode(), heard)

    def test_far_away_only_with_encryption(self):
        error, heard = self.refused(lambda sock: self.fail("nothing goes after the no"), host="db.example.com")
        self.assertEqual((error.why, heard), ("tls", struct.pack("!II", 8, 80877103)))

    def test_bytes_that_came_before_the_encryption(self):
        """CVE-2021-23222: quem está no meio cola uma resposta ao "sim", para ela ser lida como se viesse de dentro do TLS."""
        error, _ = self.refused(lambda sock: None, tls=b"S" + READY)
        self.assertIn("did not complete the encrypted connection", str(error))

    def test_what_is_not_a_database(self):
        for tls in (b"HTTP/1.1 400 Bad Request\r\n\r\n", b"E", b""):
            self.assertRegex(str(self.refused(lambda sock: None, tls=tls)[0]), "not as a PostgreSQL server|did not accept a new connection")
        for said in (message(b"X", b"hello"), b"R\xff\xff\xff\xff", b"R\x10\x00\x00\x00"):  # a última promete 256 MB antes do login
            error, _ = self.refused(lambda sock: sock.sendall(said))
            self.assertEqual(str(error), "This address answered, but not as a PostgreSQL server.")

    def test_kinds_of_sign_in_we_do_not_have(self):
        for method in (2, 6, 7, 9):
            error, _ = self.refused(lambda sock: sock.sendall(message(b"R", struct.pack("!I", method))))
            self.assertEqual(error.why, "password")
        error, _ = self.refused(lambda sock: sock.sendall(message(b"R", struct.pack("!I", 10) + b"SCRAM-SHA-1\0\0")))
        self.assertEqual(error.why, "password")

    def test_somebody_who_says_nothing(self):
        with mock.patch.object(pg, "PATIENCE", 0.2):
            error, _ = self.refused(lambda sock: None)
        self.assertEqual(str(error), "The database took too long to answer the sign-in.")

    def test_the_error_of_the_server_goes_up(self):
        said = b"SFATAL\0C53300\0Msorry, too many clients already\0\0"
        with Liar(lambda sock: sock.sendall(message(b"E", said))) as liar, self.assertRaises(pg.Error) as caught:
            self.enter(liar.port)
        self.assertEqual((caught.exception.code, str(caught.exception)), ("53300", "sorry, too many clients already"))

    def test_the_same_password_written_in_two_ways(self):
        for given, prepared in {"I\u00adX": "IX", "user": "user", "\u00aa": "a", "\u2168": "IX", "a\u00a0b": "a b"}.items():  # RFC 4013
            self.assertEqual(pg._prepared(given), prepared.encode())
        for odd in ("ç\u0007", "\u0627\u0031", "\u00ad"):  # proibidas ou vazias: valem como foram escritas
            self.assertEqual(pg._prepared(odd), odd.encode())


class Texts(unittest.TestCase):
    def test_names(self):
        self.assertEqual(pg.quoted("public", 'a"b; DROP'), '"public"."a""b; DROP"')
        for bad in ("", "a\0b", "x" * 64, "ç" * 32):
            with self.assertRaises(ValueError):
                pg.quoted(bad)

    def test_values(self):
        moment = dt.datetime(2026, 1, 1, 7, tzinfo=dt.timezone(dt.timedelta(hours=-3)))
        for value, text in ((None, None), (True, "true"), (7, "7"), (Decimal("1E+3"), "1000"), (b"\0\xff", "\\x00ff"),
                            (moment, "2026-01-01T10:00:00Z"), ({"a": [1, "x\0"]}, '{"a":[1,"x"]}'), ("half \ud83d", "half ?"),
                            ("a\0b", "ab")):
            with self.subTest(value=value):
                self.assertEqual(pg.written(value), text)
        self.assertEqual(pg._copied("a\\b\tc\nd\re"), "a\\\\b\\tc\\nd\\re")
        self.assertEqual(pg._copied("\\."), "\\\\.")  # sozinho numa linha, encerraria a carga
        self.assertEqual(pg._sent(['a"b\\', None, 1]), b'{"a\\"b\\\\",NULL,"1"}')

    def test_text_in_an_old_encoding(self):
        self.assertEqual(pg._said("não".encode("cp1252")), "não")
        self.assertEqual(pg._bytes("a\\\\b\\001"), b"a\\b\x01")


class Connector(LibraryCase):
    app = "postgres"

    def setUp(self):
        self.code = worker._module(str(self.folder), "connector.py")

    def test_it_follows_the_standard(self):
        self.assertEqual(standard.check(self.folder), [])

    def test_what_is_missing_in_the_sign_in(self):
        good = {"host": "db.example.com", "user": "racky", "port": "5432"}
        for wrong in ({"user": ""}, {"port": "0"}, {"port": "99999"}, {"port": "x"}):
            got = self.call("test", access={"values": {**good, **wrong}})
            self.assertEqual((got.error["kind"], got.error["text"][:19]), ("sign_in", "Fill in the address"))

    def test_the_certificate_each_company_gives(self):
        for host, text in (("x.abc.eu-west-1.rds.amazonaws.com", "global-bundle.pem"), ("db.abc.supabase.co", "Database Settings"),
                           ("db.example.com", "provider")):
            self.assertIn(text, self.code._certificate(host))

    def test_how_an_error_of_the_database_is_told(self):
        def raises(code, writes=False, **more):
            ctx = worker.Context({"folder": str(self.folder)})
            with self.assertRaises((worker.Stop, worker.Retry, worker.SignIn)) as caught:
                self.code._explain(ctx, pg.Error({"C": code, "M": "it failed", **more}), writes)
            return type(caught.exception).__name__, str(caught.exception)
        for kind, codes in (("SignIn", ("28P01", "3D000")), ("Retry", ("40001", "40P01", "53300", "57P03", "08006", "55P03")),
                            ("Stop", ("22P02", "42601", "23505"))):
            for code in codes:
                self.assertEqual(raises(code), (kind, "The database answered: it failed."))
        self.assertEqual(raises("25006", True)[0], "Retry")
        self.assertEqual(raises("22P02", W='COPY _racky, line 7, column total: "secret"'),
                         ("Stop", "The database answered: total: it failed."))

    def test_numbers_that_go_up_are_kept_as_steps(self):
        steps = self.code._steps([700, 701, 705])
        self.assertEqual((steps, list(self.code.itertools.accumulate(steps)), self.code._steps([])), ([700, 1, 4], [700, 701, 705], []))

    def test_rows_without_an_id_get_the_same_one_each_time(self):
        ctx, rows = worker.Context({"run": 7}), [{"a": 1, "b": 2}, {"b": 2, "a": 1}, {"a": 1, "b": 2}]
        ids = list(self.code._ids(ctx, rows))
        self.assertEqual((len(set(ids)), list(self.code._ids(ctx, rows))), (3, ids))
        self.assertNotEqual(ids, list(self.code._ids(worker.Context({"run": 8}), rows)))


if __name__ == "__main__":
    unittest.main()
