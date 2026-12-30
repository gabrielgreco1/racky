import contextlib
import gzip
import socket
import threading
import tracemalloc
import unittest
from unittest import mock

from racky.http import Client, HTTPError, Unreachable, dial, retry_after, without_query
from tests.helpers import FakeServer


class HTTPTests(unittest.TestCase):
    def client(self, server, **options):
        self.waits = []
        client = Client(server.url, sleep=self.waits.append, **options)
        self.addCleanup(client.close)
        return client

    def test_json_params_and_base(self):
        with FakeServer(lambda s: (200, {"q": s.query, "got": s.json() if s.body else None})) as server:
            client = self.client(server)
            self.assertEqual(client.get("/a", params={"x": "1 2", "skip": None}).json(), {"q": {"x": "1 2"}, "got": None})
            self.assertEqual(client.post("/a", json={"ação": 1}).json()["got"], {"ação": 1})
            self.assertEqual(server.seen[1].headers["content-type"], "application/json")

    def test_retries_when_the_server_says_so(self):
        answers = [(429, "", {"retry-after": "2"}), (503, ""), (200, "ok")]
        with FakeServer(lambda s: answers.pop(0)) as server:
            self.assertEqual(self.client(server).post("/", json={}).text, "ok")
        self.assertEqual(self.waits[0], 2)
        self.assertEqual(len(self.waits), 2)

    def test_does_not_repeat_a_post_that_may_have_worked(self):
        with FakeServer(lambda s: (500, "no")) as server:
            with self.assertRaises(HTTPError) as caught:
                self.client(server).post("/pay?token=secret", json={})
            self.assertEqual(len(server.seen), 1)
        self.assertEqual(caught.exception.status, 500)
        self.assertNotIn("secret", str(caught.exception))
        with FakeServer(lambda s: (500, "no")) as server:
            with self.assertRaises(HTTPError):
                self.client(server, tries=3).post("/again", json={}, repeat=True)
            self.assertEqual(len(server.seen), 3)

    def test_what_stands_in_front_of_the_server_also_passes(self):
        """A Cloudflare responde 520 a 524 e 530 quando não alcança o servidor do app: é tão passageiro quanto um 502."""
        for status in (520, 521, 522, 523, 524, 530):
            answers = [(status, "<html>"), (200, "ok")]
            with self.subTest(status), FakeServer(lambda s, answers=answers: answers.pop(0)) as server:
                self.assertEqual(self.client(server).get("/").text, "ok")

    def test_gives_up_when_asked_to_wait_too_long(self):
        with FakeServer(lambda s: (429, "", {"retry-after": "3600"})) as server:
            with self.assertRaises(HTTPError) as caught:
                self.client(server).get("/")
        self.assertEqual(caught.exception.retry_after, 3600)
        self.assertEqual(self.waits, [])

    def test_unreachable_says_why(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with self.assertRaises(Unreachable) as caught:
            Client(sleep=lambda _: None, tries=2).get(f"http://127.0.0.1:{port}/x?key=secret")
        self.assertIn("refused", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))

    def test_timeout(self):
        import time
        with FakeServer(lambda s: (time.sleep(0.5), "")[1:] and (200, "late")) as server:
            with self.assertRaises(Unreachable) as caught:
                self.client(server).get("/", timeout=0.05, tries=1)
        self.assertIn("timed out", str(caught.exception))

    def test_signs_every_try_and_reuses_the_connection(self):
        signed = []
        answers = [(503, ""), (200, "a"), (200, "b")]
        with FakeServer(lambda s: answers.pop(0)) as server:
            client = self.client(server, auth=lambda r: (signed.append(r.url), r.headers.__setitem__("x-sig", str(len(signed)))))
            client.get("/1"); client.get("/2")
            self.assertEqual([s.headers["x-sig"] for s in server.seen], ["1", "2", "3"])

    def test_redirect_never_carries_the_credential_elsewhere(self):
        with FakeServer(lambda s: (200, {"auth": s.headers.get("authorization")})) as other:
            with FakeServer(lambda s: (302, "", {"location": other.url + "/x"})) as first:
                got = self.client(first, headers={"Authorization": "Bearer t"}).get("/")
        self.assertEqual(got.json(), {"auth": None})

    def test_gzip_and_status_the_caller_expects(self):
        with FakeServer(lambda s: (404, gzip.compress(b'{"a":1}'), {"content-encoding": "gzip"})) as server:
            got = self.client(server).get("/", ok=(200, 404))
        self.assertEqual((got.status, got.json()), (404, {"a": 1}))

    def test_a_small_answer_that_opens_huge_and_one_that_is_damaged(self):
        whole = gzip.compress(b"a" * 1000)
        huge = gzip.compress(b"\0" * 50_000_000)
        for packed, words in ((huge, "larger than 1 MB"), (gzip.compress(b"\0" * 900_000) * 2, "larger than 1 MB"),
                              (whole[:14] + b"\xff" * 4 + whole[18:], "damaged"), (whole[:-4], "damaged"), (whole + b"rubbish", "damaged")):
            with self.subTest(words), FakeServer(lambda s: (200, packed, {"content-encoding": "gzip"})) as server:
                tracemalloc.start()
                with self.assertRaises(Unreachable) as caught:
                    self.client(server, max_body=1024 * 1024, tries=1).get("/")
                peak = tracemalloc.get_traced_memory()[1]
                tracemalloc.stop()
                self.assertIn(words, caught.exception.reason)
                self.assertLess(peak, 8_000_000)
        with FakeServer(lambda s: (200, whole + whole + b"\0\0", {"content-encoding": "gzip"})) as server:
            self.assertEqual(self.client(server).get("/").body, b"a" * 2000)

    def test_everything_goes_through_the_proxy(self):
        asked = []
        with FakeServer(lambda s: (200, "through")) as server, socket.create_server(("127.0.0.1", 0)) as door:
            def carry():
                side, _ = door.accept()
                asked.append(side.recv(4096).partition(b" HTTP/1.")[0])  # o Python 3.11 diz 1.0; os outros, 1.1
                if b"blocked" in asked[-1]:
                    side.sendall(b"HTTP/1.1 403 Host not approved\r\n\r\n")
                    return side.close()
                side.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                with side, socket.create_connection(("127.0.0.1", int(server.url.rsplit(":", 1)[1]))) as far:
                    far.sendall(side.recv(65536))
                    far.settimeout(0.3)
                    with contextlib.suppress(TimeoutError):
                        while data := far.recv(65536):
                            side.sendall(data)
            with mock.patch.dict("os.environ", {"https_proxy": f"http://127.0.0.1:{door.getsockname()[1]}"}):
                threading.Thread(target=carry, daemon=True).start()
                self.assertEqual(self.client(server).get("http://api.example.com/x").text, "through")
                threading.Thread(target=carry, daemon=True).start()
                with self.assertRaises(Unreachable):
                    self.client(server, tries=1).get("https://blocked.example.com/x")
        self.assertEqual(asked, [b"CONNECT api.example.com:80", b"CONNECT blocked.example.com:443"])

    def test_a_server_that_speaks_first(self):
        """O cumprimento de um servidor de e-mail chega colado na resposta do intermediário, e não se perde."""
        def carry():
            with door.accept()[0] as side:
                side.recv(4096)
                side.sendall(b"HTTP/1.1 200 Connected\r\n\r\n* OK ready\r\n")
        with socket.create_server(("127.0.0.1", 0)) as door:
            threading.Thread(target=carry, daemon=True).start()
            with mock.patch.dict("os.environ", {"https_proxy": f"http://127.0.0.1:{door.getsockname()[1]}"}):
                with dial("mail.example.com", 143, 5) as server:
                    self.assertEqual(server.recv(100), b"* OK ready\r\n")

    def test_helpers(self):
        self.assertEqual(without_query("https://user:pw@h.example:8/a?token=1#x"), "https://h.example:8/a")
        self.assertEqual(retry_after({"retry-after": "Wed, 23 Dec 2026 12:00:10 GMT"}, now=1798027200), 10)
        self.assertIsNone(retry_after({"retry-after": "soon"}))


if __name__ == "__main__":
    unittest.main()
