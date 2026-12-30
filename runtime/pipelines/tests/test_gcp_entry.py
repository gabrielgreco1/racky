"""O que roda nos contêineres do Google Cloud, com os pedidos no formato exato que o Google manda. O motor aqui é um pequeno de mentira."""

import http.client
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import warnings
from pathlib import Path
from unittest import mock

from racky import model
from racky.places import package
from racky.places.base import Command, CommandFailed
from racky.places.gcp import boot, entry, packages, serve
from racky.places.gcp.names import names
from racky.ports import PlaceError, Unavailable
from tests.fakes.gcp import shop
from tests.fakes.gcp.server import NUMBER, PROJECT, REGION, FakeGoogle
from tests.fakes.gcp.wire import Wrong

BASE = "racky-hotel-prices"
KEY = "k" * 32
MINI = '''
import json, types

class Engine:
    """Um motor pequeno: faz com cada mensagem o que ela pede."""
    def __init__(self, place, pipeline, code):
        self.place, self.pipeline = place, pipeline
    def receive(self, request):
        self.place.queue.send([{"t": "event", "path": request.path, "body": request.body.decode()}])
        return types.SimpleNamespace(status=200, headers={"content-type": "text/plain"}, body=self.pipeline.name.encode())
    def work(self, messages, deadline):
        for message in messages:
            self.place.files.put("raw/seen", json.dumps(message.body).encode())
            self.place.queue.ack(message)
    def tick(self):
        self.place.files.put("raw/tick", b"")
    def job(self, payload):
        self.place.files.put("raw/job", json.dumps(payload).encode())
'''


class Engine:
    """Faz com as mensagens o que o de verdade promete: cada uma termina em `ack` ou `retry`."""

    def __init__(self, place, pipeline):
        self.place, self.pipeline, self.swap = place, pipeline, self
        self.version = "abc123"
        self.asked, self.worked, self.jobs = [], [], []
        self.ticks = 0
        self.trouble = None
        self.wait = None

    def look(self, *, now):
        """O `swap` dele: o código que vale acabou de mudar."""
        self.version = "def456"

    def _maybe(self):
        if self.trouble:
            raise self.trouble

    def receive(self, request):
        self.asked.append(request)
        self._maybe()
        return types.SimpleNamespace(status=202, headers={"content-type": "text/plain", "x-hello": "1"}, body=b"hello")

    def work(self, messages, deadline):
        (message,) = messages
        self.worked.append((message.body, message.deliveries))
        self.deadline = deadline
        self._maybe()
        if self.wait is None:
            self.place.queue.ack(message)
        elif self.wait:
            self.place.queue.retry(message, self.wait)

    def tick(self):
        self.ticks += 1
        self._maybe()

    def job(self, payload):
        self.jobs.append(payload)
        self._maybe()


class Case(unittest.TestCase):
    role = "work"

    def setUp(self):
        self.enterContext(warnings.catch_warnings(action="ignore", category=ResourceWarning))  # as threads do servidor ficam com a conexão delas
        self.cloud = self.enterContext(FakeGoogle())
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pipeline = model.load(shop.folder(self.root / "pipeline"))
        self.names = names(self.pipeline, PROJECT, NUMBER, REGION)
        self.env = {"RACKY_PLACE": "gcp", "RACKY_PIPELINE": "hotel-prices", "RACKY_VERSION": "abc123", "RACKY_NAMES": json.dumps(self.names),
                    "RACKY_ADDRESSES": json.dumps(self.cloud.addresses())}
        self.place = entry.place(self.role, self.env)
        self.addCleanup(self.place.files._google.close)
        self.place.state._now = self.place.queue._now = self.cloud.now
        self.engine = Engine(self.place, self.pipeline)
        self.log = io.StringIO()
        handler = entry._lines()
        handler.setStream(self.log)
        self.enterContext(mock.patch.object(logging.getLogger(), "handlers", [handler]))
        self.url = self.listen()

    def listen(self):
        doors = entry.Doors(self.engine, self.place, self.cloud.now)
        answer, threads = (self.engine.receive, 4) if self.role == "receive" else (doors.answer, 1)
        server = self.enterContext(serve.Server(0, answer, threads, "127.0.0.1"))
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]
        return f"http://127.0.0.1:{self.port}"

    def logged(self):
        return [json.loads(line) for line in self.log.getvalue().splitlines()]

    def push(self, name=BASE, door="/work", **options):
        return self.cloud.push(name, self.url + door, **options)


class Receive(Case):
    role = "receive"

    def ask(self, method, path, body=None, headers=None, **options):
        line = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(line.close)
        line.request(method, path, body, headers or {}, **options)
        answer = line.getresponse()
        return answer.status, dict(answer.getheaders()), answer.read()

    def test_a_webhook_reaches_the_engine_exactly_as_it_was_sent(self):
        body = b'{"id": 1, "name": "Jos\xc3\xa9", "x": 1.0}'
        status, headers, said = self.ask("POST", f"/in/store/{KEY}?hub.mode=a%20b&empty=&hub.mode=c", body, {
            "Content-Type": "application/json", "X-Store-Token": "s3cret", "X-Forwarded-Proto": "https"})
        self.assertEqual((status, headers["x-hello"], headers["content-length"], said), (202, "1", "5", b"hello"))
        (asked,) = self.engine.asked
        self.assertEqual((asked.method, asked.path, asked.query, asked.body), ("POST", f"/in/store/{KEY}", {"hub.mode": "c", "empty": ""}, body))
        self.assertEqual((asked.headers["x-store-token"], asked.headers["content-type"]), ("s3cret", "application/json"))

    def test_every_way_to_send_a_body(self):
        pieces = [b"a" * 70_000, b"b", b"c" * 200_000]
        self.assertEqual(self.ask("POST", "/x", iter(pieces), {"Transfer-Encoding": "chunked"}, encode_chunked=True)[0], 202)
        self.assertEqual(self.ask("PUT", "/x", b"put")[0], 202)
        self.assertEqual(self.ask("GET", "/x?challenge=1")[2], b"hello")
        self.assertEqual(self.ask("HEAD", "/x")[1:], (mock.ANY, b""))
        self.assertEqual([one.body for one in self.engine.asked], [b"".join(pieces), b"put", b"", b""])

    def test_a_body_too_large_is_refused_before_the_engine(self):
        with mock.patch.object(serve, "MAX_BODY", 100_000):
            self.assertEqual(self.ask("POST", "/x", b"x" * 3_000_000)[0], 413)
            self.assertEqual(self.ask("POST", "/x", iter([b"x" * 60_000] * 9), {"Transfer-Encoding": "chunked"}, encode_chunked=True)[0], 413)
            self.assertEqual(self.ask("POST", "/x", b"x" * 100_000)[0], 202)
        self.assertEqual(len(self.engine.asked), 1)

    def test_trouble_makes_the_app_send_again_and_the_log_never_has_the_address(self):
        self.engine.trouble = Unavailable("Pub/Sub did not answer: timed out.")
        status, headers, _ = self.ask("POST", f"/in/store/{KEY}", b"{}")
        self.assertEqual((status, headers["retry-after"]), (503, "60"))
        self.engine.trouble = KeyError("oops")
        self.assertEqual(self.ask("POST", f"/in/store/{KEY}", b"{}")[0], 500)
        first, second = self.logged()
        self.assertEqual(first, {"severity": "WARNING", "message": "Pub/Sub did not answer: timed out."})
        self.assertEqual(second["severity"], "ERROR")
        self.assertIn("KeyError: 'oops'", second["message"])
        self.assertNotIn(KEY, self.log.getvalue())

    def test_many_at_the_same_time(self):
        statuses = []
        threads = [threading.Thread(target=lambda: statuses.append(self.ask("POST", "/x", b"1")[0])) for _ in range(30)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(statuses, [202] * 30)

    def test_a_secret_stays_in_memory_and_the_patience_is_short(self):
        self.cloud.secrets[self.names["secret:store-main"]] = [{"data": "e30=", "state": "ENABLED"}]
        self.place.secrets.get("store-main")
        self.place.secrets.get("store-main")
        self.assertEqual(sum(name == "access" for name, _ in self.cloud.seen), 1)
        self.assertEqual((self.place.files._google.timeout, self.place.files._google.tries), (4.0, 3))


class Work(Case):
    def test_a_message_is_worked_and_confirmed(self):
        self.place.queue.send([{"t": "event", "n": 1}])
        self.assertEqual(self.push(), [204])
        self.assertEqual(self.engine.worked, [({"t": "event", "n": 1}, 1)])
        self.assertAlmostEqual(self.engine.deadline, self.cloud.now() + 540, delta=5)
        self.assertEqual(self.push(), [])

    def test_what_the_engine_gives_back_waits_for_the_clock(self):
        self.place.queue.send([{"n": 1}])
        self.engine.wait = 90
        self.assertEqual(self.push(), [204])
        self.cloud.pass_time(60)
        self.assertEqual(self.cloud.tick(self.url + "/tick"), 204)
        self.assertEqual(self.push(), [])
        self.cloud.pass_time(31)
        self.assertEqual(self.cloud.tick(self.url + "/tick"), 204)
        self.engine.wait = None
        self.assertEqual(self.push(), [204])
        self.assertEqual((self.engine.worked, self.engine.ticks), ([({"n": 1}, 1), ({"n": 1}, 2)], 2))

    def test_trouble_makes_google_deliver_again(self):
        self.place.queue.send([{"n": 1}])
        self.engine.trouble = Unavailable("Firestore did not answer: timed out.")
        self.assertEqual(self.push(), [503])
        self.assertEqual(self.push(), [])  # espera crescente
        self.cloud.pass_time(11)
        self.engine.trouble = ZeroDivisionError()
        self.assertEqual(self.push(), [500])
        self.cloud.pass_time(21)
        self.engine.trouble = None
        self.assertEqual(self.push(), [204])
        self.assertEqual([times for _, times in self.engine.worked], [1, 2, 3])

    def test_a_message_the_engine_forgot_is_not_lost(self):
        self.place.queue.send([{"n": 1}])
        self.engine.wait = 0  # nem confirma nem devolve
        self.assertEqual(self.push(), [500])
        self.assertIn("without an answer", self.logged()[-1]["message"])

    def test_what_google_gives_up_on_is_kept_and_can_go_back(self):
        self.place.queue.send([{"n": 7}])
        self.engine.trouble = ZeroDivisionError()
        for _ in range(5):
            self.push()
            self.cloud.pass_time(601)
        self.assertEqual(self.push(f"{BASE}_dead", "/dead"), [204])
        (dead,) = self.place.queue.dead(10)
        self.assertEqual((dead.body, dead.deliveries), ({"n": 7}, 5))
        self.engine.trouble = None
        self.place.queue.redrive(10)
        self.assertEqual((self.push(), self.engine.worked[-1]), ([204], ({"n": 7}, 1)))

    def test_what_somebody_published_by_hand_is_dropped_once(self):
        for data in ("aGVsbG8=", "WzFd", "e30=", "eyJib2R5IjogMX0="):
            self.cloud._publish(BASE, {"messages": [{"data": data}]}, 0)
        self.assertEqual(self.push(), [204] * 4)
        self.assertEqual(self.engine.worked, [])
        self.assertEqual({(line["severity"], "was not written by Racky" in line["message"]) for line in self.logged()}, {("ERROR", True)})

    def test_other_addresses_do_not_exist(self):
        self.assertEqual(self.cloud.tick(self.url + "/"), 404)
        line = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(line.close)
        line.request("GET", "/tick")
        self.assertEqual(line.getresponse().status, 404)
        self.assertEqual(self.engine.ticks, 0)

    def test_the_check_opens_the_code_that_counts_now_and_reads_with_the_account_of_the_pipeline(self):
        self.cloud.secrets[self.names["secret:store-main"]] = [{"data": "e30=", "state": "ENABLED"}]
        self.place.queue.send([{"racky": "check-1"}])
        self.assertEqual(self.push(), [204])
        self.assertEqual(self.place.state.get("check", "check-1").data, {"version": "def456", "missing": ["google-acme"]})
        self.assertEqual(self.engine.worked, [])


class Job(Case):
    def test_the_order_comes_in_a_file_and_the_file_leaves_at_the_end(self):
        self.place.files.put("jobs/1.json", b'{"run": 7, "node": "maps"}')
        entry.job(self.engine, self.place, "jobs/1.json")
        self.assertEqual((self.engine.jobs, self.place.files.get("jobs/1.json")), ([{"run": 7, "node": "maps"}], None))
        with self.assertRaisesRegex(RuntimeError, "The order for this job is gone"):
            entry.job(self.engine, self.place, "jobs/1.json")


class Boot(Case):
    """O contêiner inteiro, num processo de verdade: o texto de `boot.py` vai em `python3 -c`, como na definição do serviço."""

    def setUp(self):
        super().setUp()
        content = {**package.files(self.pipeline, "gcp"), "racky/engine/core.py": MINI.encode()}
        self.env |= {"RACKY_VERSION": package.version(content), "RACKY_CODE_SHA256": package.digest(content)}
        self.place.files.put(f"boot/{self.env['RACKY_VERSION']}.zip", package.pack(content))

    def start(self, role, **env):
        with serve.socketserver.TCPServer(("127.0.0.1", 0), None) as free:
            port = free.server_address[1]
        run = subprocess.Popen([sys.executable, "-c", Path(boot.__file__).read_text(), role], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, cwd=self.root, env={"PATH": os.environ["PATH"], "TMPDIR": str(self.root), "PORT": str(port), **self.env, **env})
        self.addCleanup(run.stdout.close)
        self.addCleanup(run.wait)
        self.addCleanup(run.kill)
        return run, port

    def until(self, port, method, path, body=b""):
        for _ in range(100):
            line = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                line.request(method, path, body)
                return line.getresponse().read()
            except ConnectionRefusedError:
                threading.Event().wait(0.05)
            finally:
                line.close()
        self.fail("the container never opened its door")

    def test_the_two_services_and_a_job(self):
        _, port = self.start("receive")
        self.assertEqual(self.until(port, "POST", f"/in/store/{KEY}", b"{}"), b"hotel-prices")
        _, port = self.start("work")
        self.until(port, "GET", "/")
        self.assertEqual(self.cloud.push(BASE, f"http://127.0.0.1:{port}/work"), [204])
        self.assertEqual(json.loads(self.place.files.get("raw/seen")), {"t": "event", "path": f"/in/store/{KEY}", "body": "{}"})
        self.assertEqual(self.cloud.tick(f"http://127.0.0.1:{port}/tick"), 204)
        self.place.files.put("jobs/1.json", b'{"node": "maps"}')
        run, _ = self.start("job", RACKY_JOB="jobs/1.json")
        self.assertEqual((run.wait(20), run.stdout.read()), (0, ""))
        self.assertEqual(self.place.files.get("raw/job"), b'{"node": "maps"}')

    def test_code_that_was_not_approved_does_not_run(self):
        self.place.files.put(f"boot/{self.env['RACKY_VERSION']}.zip", package.pack({"racky/__init__.py": b"something else"}))
        run, _ = self.start("work")
        self.assertEqual(run.wait(20), 1)
        line = json.loads(run.stdout.read())
        self.assertEqual(line["severity"], "ERROR")
        self.assertIn("not the code that was approved", line["message"])

    def test_it_waits_for_a_permission_that_is_on_its_way(self):
        waits = []
        self.cloud.refuse["download"] = [Wrong(403, "403", "does not have storage.objects.get access")] * 3
        with mock.patch.dict(os.environ, self.env), mock.patch.object(boot, "ADDRESSES", self.cloud.addresses()), \
                mock.patch.object(boot.time, "sleep", waits.append):
            self.assertTrue(boot.download(f"boot/{self.env['RACKY_VERSION']}.zip"))
            self.assertEqual(waits, [0.5, 1, 2])
            with self.assertRaisesRegex(RuntimeError, "did not give this container what it needs to start: HTTP Error 404"):
                boot.download("boot/never.zip")


class Packages(unittest.TestCase):
    """O que `requirements.txt` pede, preparado aqui para o Linux do Google. O `uv` é de mentira: anota o pedido e escreve o que o de verdade traria."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.asked, self.size = [], 1
        self.enterContext(mock.patch.object(Command, "run", self.uv))

    def uv(self, *arguments, **_):
        said = dict(zip(arguments, arguments[1:], strict=False))
        self.asked.append((said["--python-version"], Path(said["--requirement"]).read_text(), Path(said["--constraint"]).read_text()))
        self.assertEqual((said["--only-binary"], said["--python-platform"]), (":all:", "x86_64-manylinux_2_28"))
        for name in ("tiny/__init__.py", f"tiny/fast.cp{said['--python-version'].replace('.', '')}.so", "tiny-1.0.dist-info/METADATA", "bin/tiny", ".lock"):
            path = Path(said["--target"], name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name * self.size)
        return ""

    def content(self, **changes):
        return packages.content(model.load(shop.folder(self.root / "pipeline", **changes)), Command("uv"))

    def inside(self, content):
        return sorted(name.removeprefix("pipeline/packages/") for name in content if name.startswith("pipeline/packages/"))

    def test_without_a_list_nothing_is_prepared(self):
        self.assertEqual((self.inside(self.content()), self.asked), ([], []))
        self.assertEqual((self.inside(self.content(files={"requirements.txt": "# later\n"})), self.asked), ([], []))

    def test_they_go_inside_the_package_without_what_only_works_on_this_mac(self):
        content = self.content(files={"requirements.txt": "tiny\n"})
        self.assertEqual(self.inside(content), ["gcp.txt", "tiny-1.0.dist-info/METADATA", "tiny/__init__.py", "tiny/fast.cp314.so"])
        self.assertTrue(packages.code(content).packages)
        self.assertEqual(self.asked, [("3.14", "tiny\n", "")])

    def test_a_browser_step_runs_in_another_python_with_the_same_versions(self):
        maps = {"maps": {"kind": "step", "after": ["store"], "runs": "browser", "code": "steps/tidy.py", "text": "x"}}
        content = self.content(files={"requirements.txt": "tiny\n"}, nodes=maps)
        self.assertLessEqual({"tiny/fast.cp314.so", "tiny/fast.cp312.so"}, set(self.inside(content)))
        self.assertEqual(self.asked, [("3.14", "tiny\n", ""), ("3.12", "tiny\n", "tiny==1.0\n")])

    def test_the_frozen_copy_of_a_plan_is_not_prepared_again(self):
        first = self.content(files={"requirements.txt": "tiny\n"})
        for name, data in first.items():
            if name.startswith("pipeline/"):
                path = self.root / "frozen" / name.removeprefix("pipeline/")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        frozen = packages.content(model.load(self.root / "frozen"), Command("uv"))
        self.assertEqual((frozen, len(self.asked)), (first, 1))
        (self.root / "frozen/requirements.txt").write_text("tiny>=2\n")
        packages.content(model.load(self.root / "frozen"), Command("uv"))
        self.assertEqual(len(self.asked), 2)

    def test_what_uv_says_is_said(self):
        with mock.patch.object(Command, "run", side_effect=CommandFailed("uv", 1, "  × No solution found:\n  ╰─▶ Because tiny has no usable wheels")), \
                self.assertRaisesRegex(PlaceError, "could not be prepared for Linux: No solution found: Because tiny has no usable wheels"):
            self.content(files={"requirements.txt": "tiny\n"})

    def test_too_much_is_refused_here_and_not_there(self):
        room = sum(map(len, self.content().values())) + 1000
        self.size = room
        with mock.patch.object(package, "MAX", room), self.assertRaisesRegex(PlaceError, "larger than 200 MB. Remove the ones no step uses"):
            self.content(files={"requirements.txt": "tiny\n"})


if __name__ == "__main__":
    unittest.main()
