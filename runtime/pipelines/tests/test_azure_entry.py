"""As funções do Azure, com o pedido no formato que o Azure entrega. O motor aqui é um pequeno de mentira; o de verdade está em
`test_azure_engine.py`."""

from __future__ import annotations

import base64
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from racky import model
from racky.places.azure import entry, ports
from racky.ports import Unavailable
from tests.fakes.azure import arm, functions, shop
from tests.fakes.azure.cloud import FakeAzure, close, quiet
from tests.fakes.azure.wire import Answer


class Engine:
    """Faz com as mensagens o que o de verdade promete: cada uma termina em `ack` ou `retry`."""

    made = []

    def __init__(self, place, pipeline, code, now=None):
        self.place, self.pipeline, self.worked, self.ticks, self.jobs = quiet(place), pipeline, [], 0, []
        self.trouble = None
        Engine.made.append(self)

    def receive(self, request):
        self.asked = request
        self.place.queue.send([{"t": "event", "source": request.path.split("/")[2], "body": request.body.decode()}])
        return types.SimpleNamespace(status=200, headers={"content-type": "text/plain"}, body=b"ok")

    def work(self, messages, deadline):
        self.worked.append([(message.body.get("n"), message.deliveries) for message in messages])
        self.deadline = deadline
        if self.trouble:
            raise self.trouble
        for message in messages:
            self.place.queue.ack(message)

    def tick(self):
        self.ticks += 1
        return {}

    def job(self, payload):
        self.jobs.append(payload)


class Case(unittest.TestCase):
    pipeline = {}

    def setUp(self):
        self.cloud = FakeAzure()
        self.enterContext(self.cloud)
        self.enterContext(mock.patch.object(entry, "Engine", Engine))
        self.enterContext(mock.patch.object(ports.Addresses, "of", lambda storage, vault: self.cloud.addresses))
        self.enterContext(mock.patch.object(Engine, "made", []))
        self.addCleanup(lambda: [close(engine.place) for engine in Engine.made])
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.load()

    @property
    def engine(self):
        """O último que abriu."""
        return Engine.made[-1]

    def load(self, **changes):
        shop.folder(self.root / "pipeline", **{**self.pipeline, **changes})
        self.doors = entry.Doors(model.load(self.root / "pipeline"), self.env(), self.cloud.now)

    def env(self):
        return {**self.cloud.identity, "RACKY_PLACE": "azure", "RACKY_PIPELINE": "shop-orders", "RACKY_VERSION": "abc123",
                "RACKY_STORAGE": "racky1", "RACKY_VAULT": "racky-1", "RACKY_JOB": arm.JOB}

    def deliver(self):
        return functions.deliver(self.cloud, self.doors)

    def put(self, *bodies):
        self.doors._open("work").place.queue.send(bodies)

    def left(self):
        return [json.loads(base64.b64decode(one.text)) for one in self.cloud.queue.queues["work"]]


class WhatAzureSees(Case):
    def declared(self):
        with functions.installed(), mock.patch.object(entry, "ROOT", self.root):
            app = entry.app()
        return {function.name: function for function in app.functions}

    def test_a_live_pipeline_has_three_functions(self):
        found = self.declared()
        self.assertEqual({name: one.trigger for name, one in found.items()}, {
            "receive": {"type": "httpTrigger", "route": "in/{source}/{key}", "methods": ["GET", "HEAD", "POST", "PUT"],
                        "authLevel": functions.AuthLevel.ANONYMOUS},
            "work": {"type": "queueTrigger", "name": "message", "queueName": "work", "connection": "AzureWebJobsStorage"},
            "clock": {"type": "timerTrigger", "name": "timer", "schedule": "0 * * * * *", "runOnStartup": None, "useMonitor": False}})

    def test_each_function_calls_the_right_door(self):
        found = self.declared()
        with mock.patch.object(entry.Doors, "receive", return_value=(200, {"a": "b"}, b"ok")) as receive, functions.installed():
            said = found["receive"].run(functions.HttpRequest("POST", "https://x/in/shop/k"))
        self.assertEqual((said.status_code, said.headers, said.body, receive.call_count), (200, {"a": "b"}, b"ok", 1))
        for name, given in (("work", functions.QueueMessage("1", b"{}")), ("clock", functions.TimerRequest())):
            with mock.patch.object(entry.Doors, name) as door:
                found[name].run(given)
            self.assertEqual(door.call_count, 1)

    def test_no_public_function_when_no_app_sends_events(self):
        shop.folder(self.root / "pipeline", source={"start": {"every": "15m"}})
        self.assertEqual(sorted(self.declared()), ["clock", "work"])

    def test_nothing_else_needs_the_azure_package(self):
        """Fora de `app()` ninguém importa `azure.functions`: o contêiner e o Mac não têm esse pacote."""
        for path in Path(entry.__file__).parent.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertEqual("import azure" in text, path.name == "entry.py", path)

    def test_the_clock_rings_every_minute_in_both_modes(self):
        """Quem sabe a hora, o fuso e o horário de verão é o motor."""
        shop.folder(self.root / "pipeline", **shop.SCHEDULED)
        found = self.declared()
        self.assertEqual((sorted(found), found["clock"].trigger["schedule"]), (["clock", "work"], "0 * * * * *"))


class TheCheck(Case):
    """O que o Racky pede depois de publicar, feito com a identidade do pipeline."""

    def ask(self, version="abc123", until=600):
        self.put({"check": {"id": "c1", "version": version, "until": self.cloud.now() + until}})

    def answer(self):
        found = self.doors._open("work").place.state.get("check", "c1")
        return found.data if found else None

    def test_says_what_is_missing(self):
        self.ask()
        self.deliver()
        self.assertEqual((self.answer(), self.left(), self.engine.worked), ({"missing": ["shop-acme"]}, [], []))
        self.assertEqual({asked.service for asked in self.cloud.seen} - {"identity"}, {"queue", "blob", "vault", "arm", "table"})

    def test_nothing_is_missing(self):
        self.doors._open("work").place.secrets.put("shop-acme", {"token": "x"})
        self.ask()
        self.deliver()
        self.assertEqual(self.answer(), {"missing": []})

    def test_a_permission_that_is_not_ready_is_tried_again(self):
        self.ask()
        self.cloud.refuse = lambda asked: Answer(403, {"error": {"code": "Forbidden"}}) if asked.service == "vault" else None
        with self.assertLogs(level="WARNING") as said:
            self.deliver()
        self.assertIn("Key Vault did not give permission", said.output[0])
        self.assertEqual((self.answer(), self.deliver()), (None, False))
        self.cloud.refuse = lambda asked: None
        self.cloud.pass_time(21)
        self.deliver()
        self.assertEqual((self.answer(), self.left()), ({"missing": ["shop-acme"]}, []))

    def test_the_old_code_does_not_answer_for_the_new_one(self):
        self.ask(version="new")
        self.deliver()
        self.assertEqual((self.answer(), len(self.left())), (None, 1))

    def test_does_not_reach_the_engine_with_the_others(self):
        self.put({"n": 1})
        self.ask()
        self.put({"n": 2})
        self.deliver()
        self.assertEqual((self.answer(), self.left(), self.engine.worked), ({"missing": ["shop-acme"]}, [], [[(1, 1), (2, 1)]]))

    def test_waits_a_little_more_each_time_and_gives_up_in_time(self):
        """Os dez minutos da conferência cabem nas vinte entregas que uma mensagem tem."""
        self.ask(version="never")
        start, at = self.cloud.now(), []
        while self.left():
            if self.deliver():
                at.append(round(self.cloud.now() - start))
            self.cloud.pass_time(1)
        self.assertEqual(at[:5], [0, 5, 15, 30, 50])
        self.assertTrue(600 <= at[-1] < 700)
        self.assertEqual((self.answer(), self.cloud.queue.queues["work-poison"]), (None, []))


class Receive(Case):
    def ask(self, body=b'{"id": 1}'):
        return self.doors.receive(functions.HttpRequest(
            "POST", f"https://racky-shop-orders-1a2b3c4d.azurewebsites.net/in/shop/{shop.KEY}?topic=orders%2Fcreate",
            {"Content-Type": "application/json", "X-Shop-Token": "t"}, {"topic": "orders/create"}, body))

    def test_answers_after_the_message_is_in_the_queue(self):
        self.assertEqual(self.ask(), (200, {"content-type": "text/plain"}, b"ok"))
        self.assertEqual(self.left(), [{"body": {"t": "event", "source": "shop", "body": '{"id": 1}'}}])
        asked = self.engine.asked
        self.assertEqual((asked.method, asked.path, asked.query), ("POST", f"/in/shop/{shop.KEY}", {"topic": "orders/create"}))
        self.assertEqual((asked.headers["x-shop-token"], asked.body), ("t", b'{"id": 1}'))

    def test_a_queue_that_fails_makes_the_sender_try_again(self):
        self.cloud.refuse = lambda asked: Answer(503, "", {"x-ms-error-code": "ServerBusy"}) if asked.service == "queue" else None
        with self.assertLogs(level="WARNING") as said:
            self.assertEqual(self.ask(), (503, {"retry-after": "60"}, b""))
        self.assertIn("Storage Queue is not available now", said.output[0])

    def test_a_bug_is_not_hidden(self):
        with mock.patch.object(Engine, "receive", side_effect=ZeroDivisionError), self.assertRaises(ZeroDivisionError):
            self.ask()


class Work(Case):
    def test_takes_the_ones_that_wait_in_the_same_second(self):
        self.put(*({"n": n} for n in range(40)))
        while self.deliver():
            pass
        self.assertEqual([len(some) for some in self.engine.worked], [32, 8])
        self.assertEqual((self.left(), self.cloud.queue.queues["work-poison"]), ([], []))
        self.assertAlmostEqual(self.engine.deadline, self.cloud.now() + 660, delta=30)

    def test_one_at_a_time_in_runs(self):
        self.load(mode="runs", schedule={"at": "06:00", "zone": "UTC"}, source={"start": None})
        self.put({"n": 1}, {"n": 2})
        self.deliver()
        self.assertEqual((self.engine.worked, len(self.left())), ([[(1, 1)]], 1))

    def test_one_that_came_back_goes_alone_and_last(self):
        self.put({"n": 1}, {"n": 2}, {"n": 3})
        self.cloud.queue.queues["work"][0].count = 2
        self.cloud.queue.queues["work"][1].count = 1
        self.deliver()
        self.assertEqual(self.engine.worked, [[(3, 1)], [(1, 3)], [(2, 2)]])

    def test_a_message_that_kills_the_process_ends_among_the_dead(self):
        self.put({"n": 1})
        with mock.patch.object(Engine, "work", side_effect=MemoryError) as work:
            for _ in range(ports.StorageQueue.LIVES):
                with self.assertRaises(MemoryError):
                    self.deliver()
                self.cloud.pass_time(601)
            self.deliver()
        self.assertEqual((work.call_count, self.left()), (20, []))
        queue = self.doors._open("work").place.queue
        self.assertEqual([one.body for one in queue.dead(10)], [{"n": 1}])
        self.cloud.pass_time(30 * 86_400)
        self.assertEqual(queue.redrive(10), 1)
        self.deliver()
        self.assertEqual(self.engine.worked, [[(1, 1)]])

    def test_a_failure_the_engine_did_not_handle_goes_back_to_azure(self):
        """Terminar bem é o que faz o Azure apagar a mensagem."""
        self.put({"n": 1}, {"n": 2})
        self.doors._open("work").trouble = Unavailable("Table Storage is not available now (503 ServerBusy).")
        with self.assertRaises(Unavailable):
            self.deliver()
        self.assertEqual((len(self.left()), self.deliver()), (2, False))
        self.cloud.pass_time(entry.LEASE + 1)
        self.engine.trouble = None
        while self.deliver():
            pass
        self.assertEqual((sorted(n for some in self.engine.worked[1:] for n, _ in some), self.left()), ([1, 2], []))

    def test_a_message_already_done_costs_nothing(self):
        self.put({"body": "x" * 60_000})
        self.cloud.blob.boxes["files"].clear()
        self.deliver()
        self.assertEqual((self.engine.worked, self.left()), ([], []))


class TheJob(Case):
    def test_runs_the_order_that_has_the_name_of_this_execution(self):
        name = self.doors._open("work").place.jobs.start("prices", {"run": 7, "node": "prices"})
        with mock.patch.object(entry, "ROOT", self.root):
            entry.job({**self.env(), "CONTAINER_APP_JOB_EXECUTION_NAME": name}, self.cloud.now)
            self.assertEqual(self.engine.jobs, [{"run": 7, "node": "prices"}])
            with self.assertRaisesRegex(SystemExit, "The order for this job is gone"):
                entry.job({**self.env(), "CONTAINER_APP_JOB_EXECUTION_NAME": "other"})


if __name__ == "__main__":
    unittest.main()
