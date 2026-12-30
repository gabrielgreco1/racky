"""Quem faz os pipelines andarem neste Mac: mensagens, relógio, sono do Mac, trabalho longo, navegador e a hora de parar."""

from __future__ import annotations

import contextlib
import json
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from racky.model import Connector, Node, Pipeline
from racky.places import mac
from racky.places.mac import keeper, sandbox
from racky.places.mac.keeper import Keeper
from racky.places.mac.ports import FileVault
from racky.ports import PlaceError
from tests.test_mac_sandbox import until

STEPS = '''
import time

def test(ctx):
    return {"hello": ctx.config["name"]}

def nap(ctx):
    time.sleep(30)

def knock(ctx):
    with ctx.dial("127.0.0.1", ctx.config["port"]) as server:
        return server.recv(5).decode()
'''


class FakeEngine:
    """O bastante do motor para o `Keeper`: a mensagem diz o que acontece com ela."""

    def __init__(self, place, pipeline, code, now):
        self.place, self.pipeline, self.code, self.now = place, pipeline, code, now
        self.done, self.failed, self.deadlines, self.ticks, self.said = [], [], [], [], []
        self.gate = threading.Event()
        self.waiting = 0
        self.books = mock.Mock()

    def work(self, messages, deadline):
        for message in messages:
            body = message.body
            self.deadlines.append(round(deadline - self.now()))
            if body.get("wait"):
                self.waiting += 1
                self.gate.wait(20)
            if body.get("fail") and message.deliveries <= body["fail"]:
                self.failed.append(message.deliveries)
                raise PlaceError(body["text"]) if "text" in body else RuntimeError("a bug in the engine")
            if "node" in body:
                try:
                    self.run(body)
                except PlaceError as error:  # a culpa não é do passo: tenta de novo, como o motor de verdade
                    self.failed.append(str(error))
                    self.place.queue.retry(message, 0)
                    continue
            self.done.append(body["n"])
            self.place.queue.ack(message)

    def job(self, payload):
        if payload.get("wait"):
            self.gate.wait(20)
        if payload.get("fail"):
            raise RuntimeError("a bug in the engine")
        if "node" in payload:
            self.run(payload)
        self.done.append(payload["n"])

    def tick(self):
        self.ticks.append(self.now())
        return {}

    def close(self):
        self.gate.set()  # o que ninguém conseguia interromper termina agora, depois de a mensagem já ter voltado para a fila

    def run(self, body):
        """O código de um nó, como o motor pede."""
        job = {"do": "test", "folder": str(self.pipeline.folder), "file": "steps.py", "function": body.get("function", "test"),
               "node": {"id": body["node"], "config": {"name": body["node"], **body.get("config", {})}}, "app": body.get("app"),
               "hosts": body.get("hosts", []), "deadline": time.time() + 20}
        self.said += self.code.run(job)


@unittest.skipUnless(sys.platform == "darwin", "the keeper reads the clocks of macOS")
class OnThisMac(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="Application Support ")).resolve()
        self.addCleanup(shutil.rmtree, self.home)
        self.code = self.home / "code"
        self.code.mkdir()
        (self.code / "steps.py").write_text(STEPS)
        self.pipeline = Pipeline("hotel-prices", "mac", "live", folder=self.code, nodes=(
            Node("clean", "step", "Clean"), Node("look", "source", "Look", runs="browser"),
            Node("train", "step", "Train", runs="job", timeout=7200)))
        self.moved, self.changes = 0.0, []
        for name, value in {"PAUSE": 0.05, "NETWORK": 0.01, "LOOK": 0.01, "CLOSING": 0.2}.items():
            self.enterContext(mock.patch.object(keeper, name, value))
        self.enterContext(mock.patch.object(keeper.log, "disabled", True))
        self.enterContext(mock.patch.object(sandbox.Sandboxed, "_probe"))  # tem os testes dele em `test_mac_sandbox`
        self.keepers: list[Keeper] = []
        self.addCleanup(self.finish)

    def keeper(self, **options) -> Keeper:
        options = {"engine": FakeEngine, "changed": self.changes.append, "now": lambda: time.time() + self.moved, **options}
        self.keepers.append(Keeper(self.home, FileVault(self.home / "vault"), **options))
        return self.keepers[-1]

    def finish(self) -> None:
        """Nenhuma thread daqui continua viva no próximo teste."""
        for made in self.keepers:
            made.close()
        for thread in threading.enumerate():
            if thread.name.startswith("racky-hotel"):
                thread.join(10)

    def start(self, **options) -> keeper.Local:
        return self.keeper(**options).start(self.pipeline)

    def soon(self, true) -> None:
        self.assertTrue(until(true))

    def waits(self, here: keeper.Local) -> None:
        """Quem espera mensagem já olhou a fila e voltou a dormir."""
        self.soon(lambda: not here.place.queue.news.is_set())
        time.sleep(0.05)


class Messages(OnThisMac):
    @unittest.skipUnless(sys.platform == "darwin", "the sandbox is part of macOS")
    def test_from_the_queue_to_a_caged_step_and_back(self):
        here = self.start()
        here.place.queue.send([{"n": 1, "node": "clean"}])
        self.soon(lambda: here.engine.done == [1])
        self.assertEqual(here.engine.said[0], {"value": {"hello": "clean"}})
        self.assertEqual((here.place.queue.depth().waiting, here.problem), (0, None))
        self.assertIn("hotel-prices", self.changes)

    def test_a_file_of_another_app_is_not_opened(self):
        """O sandbox já não deixaria: aqui a pessoa fica sabendo por quê. As tabelas do próprio pipeline estão em `test_mac_engine`."""
        here = self.start()
        here.place.queue.send([{"n": 1, "node": "clean", "app": "sqlite", "config": {"file": "/Users/ana/shop.db"}}])
        self.soon(lambda: here.engine.done == [1])
        self.assertEqual([message["error"]["text"] for message in here.engine.said], [
            "A pipeline on this Mac only uses its own tables, so it cannot open /Users/ana/shop.db. Leave the file empty to use them."])

    @unittest.skipUnless(sys.platform == "darwin", "the sandbox is part of macOS")
    def test_a_database_of_the_person_opens_only_for_the_sign_in_that_names_it(self):
        """Um agente escreve o conector e o `config`; o endereço de dentro da rede da pessoa só ela escreve, ao entrar."""
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            threading.Thread(target=self.greet, args=(server,), daemon=True).start()
            vault = FileVault(self.home / "vault")
            vault.write("shop-db", json.dumps({"dial": f"127.0.0.1:{port}"}))
            vault.write("other-db", json.dumps({"dial": "127.0.0.1:1", "fields": {"host": "127.0.0.1", "port": str(port)}}))
            connectors = {kind: Connector(kind, kind.title(), "x", kind=kind, hosts=("127.0.0.1",)) for kind in ("database", "mail", "app")}
            self.pipeline = replace(self.pipeline, connectors=connectors, nodes=(
                Node("typed", "source", "Typed", connector="database", connection="shop-db"),
                Node("inbox", "source", "Inbox", connector="mail", connection="shop-db"),
                Node("another", "source", "Another", connector="database", connection="other-db"),
                Node("not-signed-in", "source", "Not signed in", connector="database", connection="new-db"),
                Node("no-connection", "source", "No connection", connector="database"),
                Node("an-app", "source", "An app", connector="app", connection="shop-db"),
                Node("a-step", "step", "A step")))
            here = self.start()
            for node in self.pipeline.nodes:
                with self.subTest(node.id):
                    here.engine.said.clear()
                    here.engine.done.clear()
                    here.place.queue.send([{"n": 1, "node": node.id, "function": "knock", "config": {"port": port}, "hosts": ["127.0.0.1"]}])
                    self.soon(lambda: here.engine.done == [1])
                    if node.id in ("typed", "inbox"):
                        self.assertEqual(here.engine.said[0], {"value": "hello"})
                    else:
                        self.assertIn("error", here.engine.said[-1])
                        self.assertIn("the database or mail server you typed when you signed in", str(here.engine.said))

    def greet(self, server: socket.socket) -> None:
        with contextlib.suppress(OSError):  # o teste acabou
            while True:
                with server.accept()[0] as person:
                    person.sendall(b"hello")

    def test_four_at_a_time_each_with_enough_time_for_the_longest_step(self):
        here = self.start()
        here.place.queue.send([{"n": n, "wait": True} for n in range(6)])
        self.soon(lambda: here.engine.waiting == 4)
        self.assertEqual((here.place.queue.depth().working, here.place.queue.depth().waiting), (4, 2))
        here.engine.gate.set()
        self.soon(lambda: sorted(here.engine.done) == list(range(6)))
        self.assertEqual(set(here.engine.deadlines), {660}, "a job of two hours does not fit in a message")

    def test_a_message_the_engine_could_not_finish_comes_back_later_each_time(self):
        here = self.start()
        here.place.queue.send([{"n": 1, "fail": 2}, {"n": 2}])
        self.soon(lambda: here.engine.failed == [1] and here.engine.done == [2])
        self.assertAlmostEqual(here.place.queue.pause(999), 30, delta=2)
        self.moved += 31
        here.place.queue.news.set()
        self.soon(lambda: here.engine.failed == [1, 2])
        self.soon(lambda: here.place.queue.depth().waiting == 1)
        self.assertAlmostEqual(here.place.queue.pause(999), 60, delta=2)
        self.moved += 61
        here.place.queue.news.set()
        self.soon(lambda: here.engine.done == [2, 1])

    def test_a_problem_is_told_and_then_goes_away(self):
        for text, shown in (("The disk is full.", "The disk is full."), (None, keeper.UNEXPECTED)):
            with self.subTest(shown), mock.patch.object(keeper, "LOOK", 20):
                local = self.start()
                self.soon(lambda: local.engine.ticks)
                local.place.queue.send([{"n": 1, "fail": 1, **({"text": text} if text else {})}])
                self.soon(lambda: local.problem == shown)
                local.place.queue.send([{"n": 2}])
                self.soon(lambda: local.problem is None)
                local.close()

    def test_the_last_message_leaves_nothing_to_add_up(self):
        """A tela diz quantos ainda esperam pela soma: quem trabalha por último a faz, sem esperar o minuto do relógio."""
        here = self.start()
        self.waits(here)
        here.place.queue.send([{"n": 1, "wait": True}, {"n": 2}])
        self.soon(lambda: here.engine.done == [2])
        time.sleep(0.1)
        here.engine.books.settle.assert_not_called()       # ainda há quem trabalhe
        here.engine.gate.set()
        self.soon(lambda: here.engine.books.settle.called)

    def test_nothing_to_do_costs_nothing(self):
        here = self.start()
        self.soon(lambda: here.engine.ticks)
        self.waits(here)
        with mock.patch.object(here.place.queue, "receive", wraps=here.place.queue.receive) as looks:
            time.sleep(0.2)
            self.assertEqual(looks.call_count, 0)
            here.place.queue.send([{"n": 1}])
            self.soon(lambda: here.engine.done == [1])

    def test_what_a_killed_service_had_in_its_hands_starts_right_away(self):
        killed = mac.place("hotel-prices", self.home, FileVault(self.home / "vault"))
        killed.queue.send([{"n": 1}])
        self.assertTrue(killed.queue.receive(1, 900))
        mac.close(killed)
        here = self.start()
        self.soon(lambda: here.engine.done == [1])

    def test_without_the_protection_no_message_leaves_the_queue(self):
        with mock.patch.object(sandbox.Sandboxed, "check", side_effect=sandbox.SandboxFailed("No protection here.")):
            here = self.start()
            here.place.queue.send([{"n": 1}])
            self.soon(lambda: here.problem == "No protection here.")
            time.sleep(0.2)
            depth = here.place.queue.depth()
            self.assertEqual((depth.waiting, depth.working, here.engine.ticks), (1, 0, []))
        self.soon(lambda: here.engine.done == [1] and here.engine.ticks and here.problem is None)

    def test_a_screen_that_fails_does_not_stop_the_pipeline(self):
        here = self.start(changed=mock.Mock(side_effect=RuntimeError("a bug in the screen")))
        here.place.queue.send([{"n": n} for n in range(20)])
        self.soon(lambda: len(here.engine.done) == 20)


class TheClock(OnThisMac):
    def test_it_ticks_at_the_start_and_at_each_minute(self):
        for mode in ("live", "runs"):
            with self.subTest(mode):
                self.pipeline = replace(self.pipeline, mode=mode)
                self.moved = 30 - time.time() % 60  # no meio de um minuto: o relógio de verdade não atravessa um no meio do teste
                here = self.start()
                self.soon(lambda: len(here.engine.ticks) == 1)
                looks = len(self.changes)
                self.soon(lambda: len(self.changes) > looks + 5)
                self.assertEqual(len(here.engine.ticks), 1)
                self.moved += 60
                self.soon(lambda: len(here.engine.ticks) == 2)
                self.keepers[-1].close()

    def test_a_tick_that_fails_is_tried_again_in_the_same_minute(self):
        self.moved = 30 - time.time() % 60
        with mock.patch.object(FakeEngine, "tick", side_effect=[RuntimeError("a bug"), {}]) as tick:
            here = self.start()
            self.soon(lambda: tick.call_count == 2)
            self.soon(lambda: here.problem is None)

    def test_when_the_mac_wakes_up(self):
        """Dormiu com uma mensagem na mão e outra marcada para depois. Ao acordar: um tique, a marcada anda, e a da mão não vem de novo."""
        self.moved, asleep = 30 - time.time() % 60, 100.0
        with mock.patch.object(keeper, "slept", lambda: asleep), mock.patch.object(keeper, "NETWORK", 0.1):
            here = self.start()
            here.place.queue.send([{"n": 1, "wait": True}])
            self.soon(lambda: here.engine.waiting == 1 and len(here.engine.ticks) == 1)
            here.place.queue.send([{"n": 2}], delay=3000)
            self.waits(here)
            asleep, woke = asleep + 8 * 3600, time.time()
            self.moved += 8 * 3600
            self.soon(lambda: here.engine.done == [2] and len(here.engine.ticks) == 2)
            self.assertGreater(here.engine.ticks[1] - self.moved, woke + 0.1, "the network needs a moment to come back")
            here.engine.gate.set()
            self.soon(lambda: here.engine.done == [2, 1])
        self.assertEqual((here.engine.waiting, here.place.queue.depth().waiting), (1, 0))

    def test_the_real_clocks(self):
        self.assertGreaterEqual(keeper.slept(), 0)
        self.assertLess(abs(keeper.slept() - keeper.slept()), 0.1)
        raw = {name: time.clock_gettime(getattr(time, name)) for name in ("CLOCK_UPTIME_RAW", "CLOCK_MONOTONIC_RAW")}
        with unittest.mock.patch.object(keeper.time, "clock_gettime", {getattr(time, name): at for name, at in raw.items()}.__getitem__):
            self.assertAlmostEqual(keeper.slept(), raw["CLOCK_MONOTONIC_RAW"] - raw["CLOCK_UPTIME_RAW"], msg="a clock set by the network drifts")


class LongWork(OnThisMac):
    def test_two_at_a_time_and_the_third_waits(self):
        here = self.start()
        jobs = [here.place.jobs.start("train", {"n": n, "wait": True}) for n in range(3)]
        states = lambda: [here.place.jobs.state(job) for job in jobs]
        self.soon(lambda: states() == ["running", "running", "starting"])
        here.engine.gate.set()
        self.soon(lambda: states() == ["done"] * 3)
        self.assertEqual((sorted(here.engine.done), here.place.jobs.state("another life")), ([0, 1, 2], "gone"))

    def test_a_job_stopped_before_its_turn_never_runs(self):
        here = self.start()
        busy = [here.place.jobs.start("train", {"n": n, "wait": True}) for n in range(2)]
        self.soon(lambda: [here.place.jobs.state(job) for job in busy] == ["running"] * 2)
        waiting = here.place.jobs.start("train", {"n": 9})
        here.place.jobs.stop(waiting)
        here.engine.gate.set()
        self.soon(lambda: here.place.jobs.state(here.place.jobs.start("train", {"n": 3})) == "starting" and 3 in here.engine.done)
        self.assertEqual((here.place.jobs.state(waiting), 9 in here.engine.done), ("failed", False))

    def test_a_job_the_engine_could_not_do(self):
        here = self.start()
        job = here.place.jobs.start("train", {"n": 1, "fail": True})
        self.soon(lambda: here.place.jobs.state(job) == "failed")

    @unittest.skipUnless(sys.platform == "darwin", "the sandbox is part of macOS")
    def test_a_running_job_is_interrupted(self):
        here = self.start()
        job = here.place.jobs.start("train", {"n": 1, "wait": True, "node": "train", "function": "nap"})
        self.soon(lambda: here.place.jobs.state(job) == "running")
        here.place.jobs.stop(job)  # entre um passo e outro: vale para o próximo também
        here.engine.gate.set()
        here.place.queue.send([{"n": 2, "node": "train"}])
        self.soon(lambda: here.place.jobs.state(job) == "done" and len(here.engine.said) == 3)
        self.assertEqual([message for message in here.engine.said if "error" in message],
                         [{"error": {"kind": "stop", "text": "This step was stopped.", "after": None, "requests": []}}])


class Browser(OnThisMac):
    def test_it_goes_to_the_computers_of_the_app(self):
        asked = []

        def run(job, wanted):
            asked.append((job["node"]["id"], job["pipeline"], wanted()))
            yield {"value": "from a computer"}
            self.soon(lambda: started)
            here.place.jobs.stop(started[0])
            asked.append(wanted())                       # parar a corrida chega até o navegador
            yield {"done": {"seconds": 1, "requests": []}}
        here, started = self.start(computers=run), []
        started.append(here.place.jobs.start("look", {"n": 1, "node": "look"}))
        self.soon(lambda: here.engine.done == [1])
        self.assertEqual((asked, here.engine.said[0]), ([("look", here.engine.pipeline.name, True), False], {"value": "from a computer"}))

    def test_without_the_app_the_step_says_what_to_do(self):
        here = self.start()
        here.place.jobs.start("look", {"n": 1, "node": "look"})
        self.soon(lambda: here.engine.done == [1])
        self.assertEqual(here.engine.said, [{"error": {"kind": "stop", "text": "This step needs a Racky computer. Open Racky to run it.",
                                                       "after": None, "requests": []}}])


class StartingAndStopping(OnThisMac):
    @unittest.skipUnless(sys.platform == "darwin", "the sandbox is part of macOS")
    def test_what_was_in_the_middle_continues_in_the_next_start(self):
        first = self.keeper()
        here = first.start(self.pipeline)
        here.place.queue.send([{"n": 1, "node": "clean", "function": "nap"}, {"n": 2, "wait": True}])
        self.soon(lambda: here.engine.waiting == 1 and any(process.busy for process in here._sandbox._alive))
        started = time.monotonic()
        first.close()
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(here.engine.failed, ["Racky closed while this step was running."])
        with contextlib.closing(sqlite3.connect(self.home / "pipelines" / "hotel-prices" / "state.sqlite3")) as db:
            left = db.execute("SELECT lease, lost FROM messages").fetchall()
        self.assertEqual(left, [(None, 0)] * 2, "nobody died: this must not count against them")
        (self.code / "steps.py").write_text(STEPS.replace("time.sleep(30)", "pass"))
        again = self.start()
        again.engine.gate.set()
        self.soon(lambda: sorted(again.engine.done) == [1, 2])
        self.assertEqual(again.place.queue.depth().waiting + again.place.queue.depth().working, 0)

    def test_one_service_per_pipeline(self):
        first = self.keeper()
        first.start(self.pipeline)
        for other in (first, self.keeper()):
            with self.assertRaises(PlaceError) as caught:
                other.start(self.pipeline)
            self.assertEqual(str(caught.exception), "hotel-prices is already running on this Mac.")
        first.stop("hotel-prices")
        self.assertIsNone(first.get("hotel-prices"))
        self.assertIs(first.start(self.pipeline), first.get("hotel-prices"))

    def test_a_pipeline_that_does_not_open_leaves_nothing_behind(self):
        made = self.keeper(engine=mock.Mock(side_effect=ValueError("not a pipeline")))
        with self.assertRaises(ValueError):
            made.start(self.pipeline)
        self.assertIsNone(made.get("hotel-prices"))
        self.assertTrue(self.start())

    def test_many_stop_together(self):
        made = self.keeper()
        for name in ("hotel-1", "hotel-2", "hotel-3", "hotel-4", "hotel-5"):
            here = made.start(Pipeline(name, "mac", "live", nodes=self.pipeline.nodes, folder=self.code))
            here.place.queue.send([{"n": 1, "wait": True}])
            self.soon(lambda: here.engine.waiting == 1)
        started = time.monotonic()
        made.close()
        self.assertLess(time.monotonic() - started, 4, "one after the other they take 6 seconds")

    def test_a_program_opened_by_the_finder_starts_with_room_for_few_files(self):
        with mock.patch.multiple(keeper.resource, getrlimit=lambda which: (256, 10**9), setrlimit=mock.DEFAULT) as fake:
            self.keeper()
        fake["setrlimit"].assert_called_once_with(keeper.resource.RLIMIT_NOFILE, (4096, 10**9))


if __name__ == "__main__":
    unittest.main()
