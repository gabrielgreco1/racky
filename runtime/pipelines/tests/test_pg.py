"""Um banco que mente depois do login: tamanhos errados e respostas sem fim. O login em si está em `test_library_postgres.py`."""

from __future__ import annotations

import contextlib
import struct
import time
import unittest
from typing import Any

from racky import http
from racky.connect import pg
from tests.fake_imap import OPENSSL, certificate
from tests.test_library_postgres import READY, Liar, message

ID = message(b"T", struct.pack("!H", 1) + b"id\0" + struct.pack("!IhIhih", 0, 0, 25, -1, -1, 0))
DONE = message(b"C", b"SELECT 1\0") + message(b"Z", b"I")


class HostileServer(unittest.TestCase):
    def ask(self, answer: bytes) -> pg.Result:
        def talk(sock: Any) -> None:
            sock.sendall(READY)
            sock.recv(65536)
            sock.sendall(answer)

        with Liar(talk) as liar:
            self.db = pg.connect(lambda _, port, seconds: http.dial("127.0.0.1", port, seconds), "127.0.0.1", liar.port, user="racky", until=time.time() + 10)
            with self.db:
                return self.db.run("select id from orders")

    def test_a_row_that_does_not_match_what_was_promised(self) -> None:
        good = struct.pack("!Hi", 1, 1) + b"7"
        self.assertEqual(self.ask(ID + message(b"D", good) + DONE).rows, [("7",)])
        for what, answer in {
            "a value longer than the row": ID + message(b"D", struct.pack("!Hi", 1, 99) + b"7"),
            "a row that ends too soon": ID + message(b"D", struct.pack("!H", 1)),
            "a size below nothing": ID + message(b"D", struct.pack("!Hi", 1, -5)),
            "more values than columns": ID + message(b"D", struct.pack("!HiBi", 2, 1, 55, 0)),
            "something left over": ID + message(b"D", good + b"8"),
            "a row before the columns": message(b"D", good),
            "65,535 columns that are not there": message(b"T", b"\xff\xffid\0"),
            "a column without its type": message(b"T", b"\0\1id\0\0"),
        }.items():
            with self.subTest(what), self.assertRaises(pg.Refused) as caught:
                self.ask(answer + DONE)
            self.assertEqual((caught.exception.why, str(caught.exception)), ("server", "The database sent an answer Racky does not understand."))
            self.assertTrue(self.db.closed)  # no meio de uma resposta, não serve para a próxima pergunta

    @unittest.skipIf(OPENSSL is None, "needs the openssl program to make a certificate")
    def test_a_certificate_pasted_in_a_field_of_one_line(self) -> None:
        whole = certificate()[0].read_text()
        for name, text in {"whole": whole, "with spaces": whole.replace("\n", " "), "without anything": whole.replace("\n", ""), "two": whole.replace("\n", " ") * 2}.items():
            with self.subTest(name):
                self.assertEqual(len(pg._trust(text, name=True, checked=True).get_ca_certs()), 1)
        with self.assertRaises(pg.Refused):
            pg._trust("not a certificate", name=True, checked=True)

    def test_a_sign_in_that_never_ends(self) -> None:
        def talk(sock: Any) -> None:
            with contextlib.suppress(OSError):
                for at in range(200):
                    sock.sendall(message(b"S", f"name{at}\0".encode() + b"x" * 60_000 + b"\0"))

        with Liar(talk) as liar, self.assertRaises(pg.Refused):
            pg.connect(lambda _, port, seconds: http.dial("127.0.0.1", port, seconds), "127.0.0.1", liar.port, user="racky", until=time.time() + 10)

    def test_numbers_and_texts_nobody_writes_in_a_sign_in(self) -> None:
        for salt, rounds in (("QUJD", "²"), ("QUJD", "9" * 5000), ("QUJD", ""), ("é", "4096"), ("A", "4096")):
            with self.subTest(salt=salt, rounds=rounds[:5]), self.assertRaises(pg.Refused):
                scram = pg._Scram("password", ["SCRAM-SHA-256"], None, True)
                scram.answer(f"r={scram._nonce}x,s={salt},i={rounds}")


if __name__ == "__main__":
    unittest.main()
