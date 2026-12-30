"""Os contratos contra o Azurite, o emulador oficial do Azure Storage. Não toca em conta nenhuma: roda em 127.0.0.1.

    npm install --prefix /tmp/azurite azurite@3.38.0 --ignore-scripts
    AZURITE=/tmp/azurite/node_modules/.bin/azurite python3 -m unittest tests.live.test_azure_azurite

Duas vezes: com a chave pública do Azurite, e por TLS com token, que é como o pipeline entra de verdade (o Azurite confere para quem o token
foi feito e se venceu, mas não a assinatura dele). O Azurite não tem cofre: `test_secrets` fica só com o servidor de mentira.
"""

from __future__ import annotations

import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from racky import http
from racky.places.azure import sign
from racky.places.azure.ports import Blobs, StorageQueue, Tables
from racky.ports import ABSENT, Conflict, Place, PlaceError
from tests.fakes.azure import shared_key
from tests.fakes.azure.cloud import PERSON, token
from tests.ports_contract import PortsContract

AZURITE = os.environ.get("AZURITE") or shutil.which("azurite")
OPENSSL = shutil.which("openssl")


@unittest.skipUnless(AZURITE, "needs Azurite: see the top of this file")
class Azurite(PortsContract, unittest.TestCase):
    scheme = "http"
    options: tuple[str, ...] = ()

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="racky-azurite-")
        cls.addClassCleanup(folder.cleanup)
        cls.folder = folder.name
        cls.prepare()
        ports = dict(zip(("blob", "queue", "table"), _free_ports(3), strict=True))
        listen = [f"--{name}Port={port}" for name, port in ports.items()]
        server = subprocess.Popen([AZURITE, "--silent", "--disableTelemetry", "--location", cls.folder, *listen, *cls.options],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.addClassCleanup(server.wait)
        cls.addClassCleanup(server.terminate)
        cls.at = {name: f"{cls.scheme}://127.0.0.1:{port}/{shared_key.ACCOUNT}" for name, port in ports.items()}
        for port in ports.values():
            _wait_for(port)

    @classmethod
    def prepare(cls):
        """Antes de o Azurite subir."""

    @classmethod
    def sign(cls, service):
        return shared_key.sign(service)

    def setUp(self):
        """Contêiner, filas e tabela novos por teste, criados como o molde cria."""
        name = self.name = f"t{time.time_ns()}"
        self._create("blob", "PUT", f"/{name}", params={"restype": "container"})
        self._create("queue", "PUT", f"/{name}")
        self._create("queue", "PUT", f"/{name}-poison")
        self._create("table", "POST", "/Tables", json={"TableName": name}, headers={"accept": "application/json;odata=nometadata"})
        self.kept = self.new_place()

    def _create(self, service, method, path, **options):
        def stamp(request):
            request.headers |= {"x-ms-version": Tables.VERSION, "x-ms-date": time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime())}
            self.sign(service)(request)
        client = http.Client(self.at[service], auth=stamp)
        client.request(method, path, **options)
        client.close()

    def new_place(self) -> Place:
        files = Blobs(self.at["blob"], self.sign("blob"), self.name)
        place = Place("azure", "shop", files, Tables(self.at["table"], self.sign("table"), self.name),
                      StorageQueue(self.at["queue"], self.sign("queue"), files, self.name), None)
        for part in (place.files, place.state, place.queue):
            self.addCleanup(part._service._client.close)
        return place

    def place(self):
        return self.kept

    test_secrets = None  # o Azurite não imita o Key Vault

    def test_a_document_of_300_kb_comes_back_the_same(self):
        data = {"text": "ação 😀 " * 30_000, "lone": "\ud83d", "nothing": None}
        self.kept.state.put("run", "big", data)
        self.assertEqual(self.kept.state.get("run", "big").data, data)

    def test_two_processes_count_together(self):
        places = [self.new_place() for _ in range(3)]

        def count(place):
            for _ in range(15):
                place.state.add("count", "total", {"events": 1})
        workers = [threading.Thread(target=count, args=(place,)) for place in places]
        [worker.start() for worker in workers]
        [worker.join() for worker in workers]
        self.assertEqual(self.kept.state.get("count", "total").data, {"events": 45})

    def test_every_kind_of_key_keeps_its_place_in_the_list(self):
        keys = sorted(["a", "a+b", "a-b", "a.b", "a/b", "a0", "a:b", "a=b", "a@b", "aB", "a_b", "ab", "A", "0", "z" * 512])
        for key in keys:
            self.kept.state.put("held:x/y", key, {"key": key})
        self.assertEqual([doc.key for doc in self.kept.state.list("held:x/y")], keys)
        self.assertEqual([doc.key for doc in self.kept.state.list("held:x/y", after="a-b", until="a/b")], ["a.b", "a/b"])

    def test_tidy_deletes_what_expired_and_nothing_else(self):
        state = self.kept.state
        for i in range(5):
            state.put("seen:shop", f"old-{i}", {}, ttl=1)
            state.put("seen:shop", f"new-{i}", {}, ttl=600)
            state.put("row:orders", f"kept-{i}", {})
        self.assertEqual(state.tidy(time.time() + 60), 5)
        self.assertEqual(len(state.list("seen:shop")), 5)
        self.assertEqual(len(state.list("row:orders")), 5)

    def test_a_document_that_expired_can_be_taken_by_one_only(self):
        self.kept.state.put("lock", "flush", {"owner": "old"}, ttl=1)
        time.sleep(1.1)
        won, places = [], [self.new_place() for _ in range(5)]

        def grab(place, who):
            try:
                place.state.put("lock", "flush", {"owner": who}, expect=ABSENT, ttl=60)
                won.append(who)
            except Conflict:
                pass
        workers = [threading.Thread(target=grab, args=(place, i)) for i, place in enumerate(places)]
        [worker.start() for worker in workers]
        [worker.join() for worker in workers]
        self.assertEqual(len(won), 1)
        self.assertEqual(self.kept.state.get("lock", "flush").data, {"owner": won[0]})

    def test_files_with_dots_stay_inside_the_container(self):
        files = self.kept.files
        for key in ("raw/shop/../../state/x", "raw/shop/..", "raw/./x", "raw/end.", "raw/a.b/c.json"):
            self.assertTrue(files.put(key, key.encode(), if_absent=True))
            self.assertEqual(files.get(key), key.encode())
        self.assertEqual({f.key for f in files.list("raw/")},
                         {"raw/shop/../../state/x", "raw/shop/..", "raw/./x", "raw/end.", "raw/a.b/c.json"})
        self.assertEqual([f.key for f in files.list("raw/end.")], ["raw/end."])

    def test_list_pages_through_many_files(self):
        for i in range(25):
            self.kept.files.put(f"stage/c/{i:03d}", b"x")
        seen, after = [], ""
        while page := self.kept.files.list("stage/c/", after=after, limit=7):
            seen += [f.key for f in page]
            after = page[-1].key
        self.assertEqual(seen, [f"stage/c/{i:03d}" for i in range(25)])

    def test_a_message_dies_and_comes_back(self):
        queue = self.kept.queue
        queue.LIVES = 5  # as vinte de verdade levariam meio minuto: o relógio do Azurite não pula
        queue.send([{"n": 1, "body": "x" * 60_000}, {"n": 2}])
        for _ in range(queue.LIVES):
            self.drain(queue, 2, lease=1)
            self.wait(1.2)
        self.assertEqual(queue.receive(10, 30), [])
        self.assertEqual(sorted(one.body["n"] for one in queue.dead(10)), [1, 2])
        depth = queue.depth()
        self.assertEqual((depth.waiting, depth.working, depth.dead), (0, 0, 2))
        self.assertEqual(queue.redrive(10), 2)
        again = self.drain(queue, 2, lease=30)
        self.assertEqual(sorted((one.body["n"], one.deliveries) for one in again), [(1, 1), (2, 1)])

    def test_a_function_gives_a_message_back_as_a_copy(self):
        queue = self.kept.queue
        queue.send([{"n": 1}])
        taken = queue._take(self.name, 1, {"visibilitytimeout": 30})[0]
        queue.retry(queue.open(taken.id, taken.data, taken.count), 1)
        self.assertEqual(queue.receive(1, 30), [])
        self.wait(1.2)
        again = self.drain(queue, 1, lease=30)[0]
        self.assertEqual((again.body, again.deliveries), ({"n": 1}, 2))

    def test_only_if_absent_recognises_its_own_mark(self):
        lost = []

        def lose(request, response):
            if request.method == "PUT" and not lost:
                lost.append(request)
                raise http._Lost("the connection was closed")
        client = self.kept.files._service._client
        client.sleep = lambda seconds: None
        with mock.patch.object(client, "_send", side_effect=_answer_lost(client._send, lose)):
            self.assertTrue(self.kept.files.put("raw/a", b"mine", if_absent=True))
            self.assertFalse(self.kept.files.put("raw/a", b"other", if_absent=True))
        self.assertEqual((len(lost), self.kept.files.get("raw/a")), (1, b"mine"))


@unittest.skipUnless(AZURITE and OPENSSL, "needs Azurite and openssl: see the top of this file")
class AzuriteWithTokens(Azurite):
    scheme = "https"

    @classmethod
    def prepare(cls):
        cert, key = f"{cls.folder}/cert.pem", f"{cls.folder}/key.pem"
        subprocess.run([OPENSSL, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                        "-keyout", key, "-out", cert, "-subj", "/CN=127.0.0.1",
                        "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
        cls.options = ("--oauth", "basic", "--cert", cert, "--key", key)
        trust = mock.patch.object(http, "_context", ssl.create_default_context(cafile=cert))
        trust.start()
        cls.addClassCleanup(trust.stop)

    @classmethod
    def sign(cls, service):
        expires = time.time() + 3600
        return sign.Signer(lambda resource: sign.Token(token(resource, PERSON, expires), expires)).bearer(sign.STORAGE)

    def test_a_token_for_another_service_opens_nothing(self):
        other = sign.Signer(lambda resource: sign.Token(token(resource, PERSON, time.time() + 3600), time.time() + 3600))
        files = Blobs(self.at["blob"], other.bearer(sign.VAULT), self.name)
        self.addCleanup(files._service._client.close)
        with self.assertRaisesRegex(PlaceError, "Blob Storage did not give permission"):
            files.get("raw/a")


def _answer_lost(send, lose):
    def run(request, timeout):
        response = send(request, timeout)
        lose(request, response)
        return response
    return run


def _free_ports(count: int) -> list[int]:
    sockets = [socket.create_server(("127.0.0.1", 0)) for _ in range(count)]
    ports = [one.getsockname()[1] for one in sockets]
    [one.close() for one in sockets]
    return ports


def _wait_for(port: int) -> None:
    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError("Azurite did not start")


if __name__ == "__main__":
    unittest.main()
