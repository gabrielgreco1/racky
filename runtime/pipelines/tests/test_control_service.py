"""O serviço inteiro: quem responde cada pedido, o número de cada documento, as telas abertas, e todas as peças juntas."""

import contextlib
import http.client
import importlib
import json
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

from racky.control import service as service_module, views
from racky.control.parts import PIECES, Dev
from racky.control.server import READ, SEND, Problem, Server
from racky.control.service import MODULES, Service, assemble
from racky.control.store import Link
from racky.control.views import shapes
from racky.places.base import Approval
from racky.ports import Unavailable
from tests.fake_app import FakeApp
from tests.helpers_control import AGENT, PAGE, PERSON, house, pipeline
from tests.test_mac_engine import HERE, LIVE, ORDERS, ThisMac, rows
from tests.test_mac_sandbox import until

NAME = "daily-orders"
SCREENS = ("home", "pipeline", "agent", "build", "data", "panel")


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.parts = house(self)
        self.folder = pipeline(self.parts)
        self.views = {}
        for name in SCREENS:                                     # as telas de verdade têm os testes delas
            self.views[name] = unittest.mock.Mock()
            self.views[name].document.side_effect = lambda *args, name=name, **more: {"view": name, "needs": []}
            self.enterContext(unittest.mock.patch.object(views, name, self.views[name], create=True))
        self.parts.watch.changed.side_effect = lambda name="", now=False: self.parts.screens(name)
        self.service = Service(self.parts)
        self.addCleanup(self.service.close)

    def rev(self, topic="home", **query):
        return self.service.document(topic, query, PERSON)["rev"]


class Asking(ServiceCase):
    def test_every_address_of_the_door_has_someone_behind_it(self):
        for name in ("library", "new", "add"):
            getattr(self.parts.apps, name).return_value = {"from": name}
        self.parts.connections.document.return_value = {"from": "connections"}
        self.parts.signin.document.return_value = {"from": "sign-in"}
        self.parts.chat.document.return_value = {"from": "chat", "rev": 7}
        for first, many in READ:
            topics = {"pipeline": [f"pipeline/{NAME}/steps", f"pipeline/{NAME}/where"], "panel": [f"panel/{NAME}/steps/rates/arrives"],
                      "agent": [f"agent/{NAME}"], "sign-in": ["sign-in/s-1"],
                      "chat": ["chat/s-1"], "pipelines": [f"pipelines/{NAME}/build", f"pipelines/{NAME}/add"], "pulse": []}.get(first, [first])
            for topic in topics:
                with self.subTest(topic):
                    self.assertEqual(len(topic.split("/")), many)
                    doc = self.service.document(topic, {}, PERSON)
                    self.assertEqual("rev" in doc, "rev" in shapes.DOCUMENTS[shapes.of_topic(topic)])
        for topic in (f"pipeline/{NAME}/other", "pipeline/nothing-here/steps", f"panel/{NAME}/x/rates/arrives", f"pipelines/{NAME}/other", f"pulse/{NAME}"):
            self.assertIsNone(self.service.document(topic, {}, PERSON), topic)

    def test_every_post_of_the_door_reaches_its_piece(self):
        self.parts.agents.new.return_value = "hotel-prices"
        for answers in (self.parts.connections.do, self.parts.signin.step, self.parts.chat.send, self.parts.chat.stop):
            answers.return_value = {"ok": True}
        said = self.service.post(["pipelines"], {"ask": "Every rate", "place": "mac", "agent": ""}, PAGE)
        self.assertEqual(said, {"ok": True, "name": "hotel-prices"})
        self.parts.agents.new.assert_called_once_with(ask="Every rate", place="mac", who=PAGE, client="", name="", agent="claude")
        calls = (
                (["pipelines", NAME, "actions"], {"id": "run"}, self.parts.actions.do, (NAME, "run", {}, AGENT)),
                (["connections", "actions"], {"id": "sign_in", "args": {"provider": "aws"}}, self.parts.connections.do,
                 ("sign_in", {"provider": "aws"}, AGENT)),
                (["sign-ins", "s-1"], {"id": "next", "values": {}}, self.parts.signin.step, ("s-1", {"id": "next", "values": {}}, AGENT)),
                (["chat", "s-1"], {"text": "Go on"}, self.parts.chat.send, ("s-1", "Go on")), (["chat", "s-1", "stop"], {}, self.parts.chat.stop, ("s-1",)),
                (["cli"], {"args": ["show"], "cwd": "/x", "terminal": "t-1"}, self.parts.cli.run, (["show"], "/x", "t-1", AGENT)))
        for path, body, piece, args in calls:
            with self.subTest(path):
                self.service.post(path, body, AGENT)
                piece.assert_called_once_with(*args)
        self.assertEqual({("pipelines", 1), *((path[0], len(path)) for path, *_ in calls)}, set(SEND))

    def test_a_crooked_body_is_a_sentence(self):
        for path, body in ((["pipelines", NAME, "actions"], {"id": 3}), (["pipelines", NAME, "actions"], {"id": "run", "args": []}),
                           (["cli"], {"args": "show"}), (["cli"], {"args": [1]}),
                           (["chat", "s-1"], {"text": {}}), (["pipelines", NAME, "other"], {}), (["connections", "other"], {}), (["chat", "s-1", "go"], {})):
            with self.subTest((path, body)), self.assertRaises(Problem):
                self.service.post(path, body, PERSON)

    def test_a_place_that_fails_is_a_sentence_and_not_a_fault_of_racky(self):
        self.parts.signin.step.side_effect = Unavailable("AWS did not answer. Try again in a minute.")
        with self.assertRaises(Problem) as no:
            self.service.post(["sign-ins", "s-1"], {}, PERSON)
        self.assertEqual((no.exception.status, no.exception.text), (502, "AWS did not answer. Try again in a minute."))

    def test_the_logo_kept_in_a_pipeline(self):
        self.service.logo("@customer-360/carrier_portal", True)
        self.parts.apps.logo.assert_called_once_with("customer-360/carrier_portal", True)


class Numbers(ServiceCase):
    def test_the_same_document_keeps_its_number_and_another_has_a_higher_one(self):
        first = self.rev()
        self.assertEqual(self.rev(), first)
        self.views["home"].document.side_effect = lambda *_: {"view": "other", "needs": []}
        second = self.rev()
        self.assertGreater(second, first)
        self.views["home"].document.side_effect = lambda *_: {"view": "home", "needs": []}
        self.assertGreater(self.rev(), second)                   # voltou a ser o de antes: para quem olha, mudou de novo

    def test_each_question_has_its_own_number(self):
        topic = f"panel/{NAME}/steps/rates/arrives"
        self.views["panel"].document.side_effect = lambda parts, look, view, node, tab, query: {"row": query.get("row"), "n": count[0]}
        count = [0]
        one, two = self.rev(topic, row="1"), self.rev(topic, row="2")
        count[0] = 1
        self.assertGreater(self.rev(topic, row="1"), one)
        count[0] = 0
        self.assertEqual(self.rev(topic, row="2"), two)

    def test_a_new_start_never_goes_back(self):
        before = self.rev()
        self.parts.now.pass_(1)
        self.assertGreater(Service(self.parts).document("home", {}, PERSON)["rev"], before)

    def test_an_old_picture_never_gets_the_newest_number(self):
        state, reading, go = ["old"], threading.Event(), threading.Event()

        def slow(*_):
            seen = state[0]
            if seen == "old":
                reading.set()
                go.wait(5)
            return {"state": seen, "needs": []}
        self.views["home"].document.side_effect = slow
        found = {}
        first = threading.Thread(target=lambda: found.update(old=self.service.document("home", {}, PERSON)))
        first.start()
        self.assertTrue(reading.wait(5))
        state[0] = "new"
        second = threading.Thread(target=lambda: found.update(new=self.service.document("home", {}, PERSON)))
        second.start()
        time.sleep(0.05)
        go.set()
        first.join(5), second.join(5)
        self.assertEqual((found["old"]["state"], found["new"]["state"], found["new"]["rev"] > found["old"]["rev"]), ("old", "new", True))


class Screens(ServiceCase):
    def setUp(self):
        super().setUp()
        self.shown = 0
        self.views["home"].document.side_effect = lambda *_: {"n": self.shown, "needs": []}
        self.views["pipeline"].document.side_effect = lambda *_: {"n": self.shown}
        self.service.open()

    def listen(self, *topics):
        """Uma tela abre, como em `server.py`."""
        listener = self.service.hub.listen(list(topics))
        self.addCleanup(self.service.hub.leave, listener)
        for topic in topics:
            if (doc := self.service.document(topic, {}, PERSON)) is not None:
                listener.put(topic, doc)
        got = []
        threading.Thread(target=lambda: [got.append(one) for one in listener.messages()], daemon=True).start()
        return listener, got

    def test_a_change_reaches_the_open_screen_and_only_a_difference_is_sent(self):
        _, got = self.listen(f"pipeline/{NAME}/steps")
        self.assertTrue(until(lambda: len(got) == 1, 5))
        self.parts.screens(NAME)
        time.sleep(0.4)
        self.assertEqual(len(got), 1)
        self.shown = 1
        self.parts.screens(NAME)
        self.assertTrue(until(lambda: len(got) == 2, 5))
        self.assertEqual(got[1]["doc"]["n"], 1)

    def test_many_changes_are_a_few_paintings_and_the_last_one_arrives(self):
        _, got = self.listen(f"pipeline/{NAME}/steps")
        began = time.monotonic()
        while time.monotonic() < began + 1:
            self.shown += 1
            self.parts.screens(NAME)
            time.sleep(0.002)
        self.assertTrue(until(lambda: got[-1]["doc"]["n"] == self.shown, 5))
        self.assertLessEqual(len(got), 7)

    def test_nobody_looking_is_nothing_done(self):
        time.sleep(0.4)
        calls = self.views["home"].document.call_count, self.views["pipeline"].document.call_count
        with unittest.mock.patch.object(self.service, "_topics", wraps=self.service._topics) as turns, \
                unittest.mock.patch.object(service_module.look, "fingerprint") as read:
            for _ in range(50):
                self.parts.screens(NAME)
            time.sleep(1.5)
            self.assertEqual((turns.call_count, read.call_count), (0, 0))
        self.assertEqual((self.views["home"].document.call_count, self.views["pipeline"].document.call_count), calls)

    def test_it_sleeps_again_when_the_last_screen_closes(self):
        listener, _ = self.listen(f"pipeline/{NAME}/steps")
        self.assertTrue(until(lambda: unittest.mock.call(frozenset({NAME})) in self.parts.watch.watching.call_args_list, 5))
        self.service.hub.leave(listener)
        self.assertTrue(until(lambda: self.parts.watch.watching.call_args == unittest.mock.call(frozenset()), 5))
        time.sleep(0.4)
        with unittest.mock.patch.object(self.service, "_topics", wraps=self.service._topics) as turns:
            time.sleep(1.5)
            self.assertEqual(turns.call_count, 0)

    def test_a_file_the_agent_wrote_repaints_the_screen_by_itself(self):
        _, got = self.listen(f"pipeline/{NAME}/steps")
        time.sleep(1.4)
        self.shown = 5
        (self.folder / "steps" / "more.py").write_text("x = 1")
        self.assertTrue(until(lambda: got and got[-1]["doc"]["n"] == 5, 5))

    def test_a_panel_that_waits_for_a_place_holds_nobody_and_ends_with_the_last_state(self):
        go, panel = threading.Event(), f"panel/{NAME}/steps/rates/arrives"
        self.addCleanup(go.set)
        self.views["panel"].document.side_effect = lambda *_: {"n": self.shown}
        _, got = self.listen("home", panel)
        self.assertTrue(until(lambda: len(got) == 2, 5))
        self.views["panel"].document.side_effect = lambda *_: (go.wait(10), {"n": self.shown})[1]
        for n in (1, 2):
            self.shown = n
            self.parts.screens(NAME)
            self.assertTrue(until(lambda n=n: any(one["topic"] == "home" and one["doc"]["n"] == n for one in got), 5))
        go.set()
        self.assertTrue(until(lambda: any(one["topic"] == panel and one["doc"]["n"] == 2 for one in got), 5))

    def test_what_was_removed_leaves_the_screen(self):
        _, got = self.listen(f"pipeline/{NAME}/steps")
        self.assertTrue(until(lambda: got, 5))
        self.parts.store.forget(NAME)
        self.parts.screens(NAME)
        self.assertTrue(until(lambda: got[-1] == {"topic": f"pipeline/{NAME}/steps", "gone": True}, 5))

    def test_a_screen_that_breaks_does_not_stop_the_others(self):
        _, got = self.listen(f"agent/{NAME}", "home")
        self.views["agent"].document.side_effect = ZeroDivisionError
        self.shown = 3
        with self.assertLogs("racky.control", "ERROR"):
            self.parts.screens(NAME)
            self.assertTrue(until(lambda: any(one["topic"] == "home" and one["doc"]["n"] == 3 for one in got), 5))


class Opening(ServiceCase):
    def test_a_piece_that_does_not_open_is_said_at_home_and_the_rest_works(self):
        done = []
        for name in PIECES:
            piece = getattr(self.parts, name)
            piece.open, piece.close = (lambda name=name: done.append(f"+{name}")), (lambda name=name: done.append(f"-{name}"))
        self.parts.agents.open = unittest.mock.Mock(side_effect=Problem("This Mac has no space left."))
        self.parts.fix.open = unittest.mock.Mock(side_effect=KeyError("secret detail"))
        self.parts.plans.close = unittest.mock.Mock(side_effect=OSError)
        with self.assertLogs("racky.control", "ERROR"):
            self.service.open()
        needs = self.service.document("home", {}, PERSON)["needs"]
        self.assertEqual([need["text"] for need in needs], ["Something in Racky stopped. The details are in service.log. Quit and reopen Racky.",
                                                            "This Mac has no space left. Quit and reopen Racky."])
        self.assertEqual(shapes.either(shapes.home["needs"])(needs, "needs"), [])
        with self.assertLogs("racky.control", "ERROR"):
            self.service.close()
        names = [name for name in PIECES if name not in ("agents", "fix")]
        self.assertEqual([one for one in done if one[0] == "+"], [f"+{name}" for name in names])
        self.assertEqual([one for one in done if one[0] == "-"], [f"-{name}" for name in reversed(PIECES) if name != "plans"])

    def test_the_table_of_pieces_is_the_one_of_the_contract(self):
        self.assertEqual(list(MODULES), list(PIECES))


class Whole:
    """Tudo que já existe, de verdade: servidor numa porta livre, lugar do Mac numa pasta temporária, app de mentira na ponte, nenhuma nuvem."""

    def whole(self, root):
        self.enterContext(unittest.mock.patch.object(Server, "poll", 0.02))
        self.missing, spare = [], house(self)
        for name in PIECES:
            try:
                importlib.import_module(f"racky.control.{name}")
            except ModuleNotFoundError as error:
                if error.name != f"racky.control.{name}":
                    raise
                self.missing.append(name)
        made = {name: getattr(spare, name) for name in self.missing}
        self.service = assemble(root / "racky" / "pipelines", root / "work", version="0.4.0", dev=Dev(control=True), made=made)
        self.server = Server(self.service, root / "web", log=lambda text: self.said.append(text))
        self.said = []
        self.service.parts.gate = self.server.gate
        self.service.open()
        self.server.start()
        self.addCleanup(self.service.close)
        self.addCleanup(self.server.stop)
        self.app = self.enterContext(FakeApp(self.server.port, self.server.gate.app_key))
        return self.service.parts

    def view(self, name):
        with contextlib.suppress(ModuleNotFoundError):
            return importlib.import_module(f"racky.control.views.{name}")
        self.skipTest(f"views/{name}.py is not written yet")

    def get(self, path):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=30)
        self.addCleanup(connection.close)
        connection.request("GET", path, headers={"Authorization": f"Bearer {self.server.gate.app_key}"})
        answer = connection.getresponse()
        return answer.status, json.loads(answer.read())


class Together(Whole, unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.whole(Path(folder.name).resolve())

    def test_the_pieces_that_exist_open_and_answer(self):
        self.assertEqual(self.service.problems, {})
        pipeline(self.service.parts)
        for path, kind in (("/api/connections", "connections"), ("/api/library", "library"), ("/api/new", "new"), (f"/api/pipelines/{NAME}/add", "add")):
            with self.subTest(path):
                status, doc = self.get(path)
                self.assertEqual((status, shapes.wrong(kind, doc), self.said), (200, [], []))
        if self.missing:
            self.skipTest(f"not written yet: {', '.join(self.missing)}. The rest passed.")

    def test_every_screen_of_a_draft(self):
        parts = self.service.parts
        pipeline(parts)
        for topic in ("home", f"pipeline/{NAME}/steps", f"pipeline/{NAME}/where", f"agent/{NAME}", "data"):
            with self.subTest(topic):
                self.view(topic.split("/")[0])
                status, doc = self.get(f"/api/{topic}")
                self.assertEqual((status, shapes.wrong(shapes.of_topic(topic), doc) if status == 200 else doc, self.said), (200, [], []))


class OnThisMac(Whole, ThisMac):
    """Da pasta que o agente escreveu até as linhas no arquivo, pelo serviço inteiro: planejar, aprovar, ver chegar, fechar, abrir de novo e apagar."""

    def yes(self, parts, planned):
        parts.plans.approve("shop-orders", planned.id, Approval(planned.plan.hash, "app", time.time()))

    def test_a_life(self):
        parts = self.whole(self.home / "racky-1")
        self.pipeline("live", {"shop": LIVE, "table": HERE})
        parts.store.add("shop-orders", Link(str(self.home / "code"), asked="Every order"))
        self.assertIsNone(parts.watch.look("shop-orders").seen)
        listener = parts.hub.listen(["pulse/shop-orders"])
        self.addCleanup(parts.hub.leave, listener)
        self.yes(parts, parts.plans.make("shop-orders", "agent"))
        shelf = parts.store.of("shop-orders")
        seen = lambda: parts.watch.seen("shop-orders")
        local = lambda: parts.watch.keeper.get("shop-orders")
        self.assertTrue(until(lambda: local() and len(rows(local().place)) == ORDERS, 40), (local() and len(rows(local().place)), seen()))

        def counted():
            local().engine.books.settle()                        # o que sobrou de uma rajada só é somado no minuto seguinte: aqui, já
            parts.watch.changed("shop-orders", now=True)
            return seen() and seen().nodes.get("table", {}).get("rows") == ORDERS
        self.assertTrue(until(counted, 20), seen())
        self.assertEqual((seen().problem, seen().stopped, seen().code["sha256"]), ("", "", shelf.versions[-1].sha256))
        ready = lambda: {line["node"] for line in shelf.lines("build.jsonl") if line["kind"] == "stage" and line["stage"] == "ready"}
        self.assertTrue(until(lambda: ready() >= {"shop", "table"}, 5), ready())
        self.assertEqual(parts.watch.engine("shop-orders").pipeline.name, "shop-orders")
        for topic in ("home", "pipeline/shop-orders/steps", "pipeline/shop-orders/where", "agent/shop-orders", "panel/shop-orders/steps/shop/arrives", "data"):
            with self.subTest(topic):
                self.view(topic.split("/")[0])
                status, doc = self.get(f"/api/{topic}")
                self.assertEqual((status, shapes.wrong(shapes.of_topic(topic), doc) if status == 200 else doc, self.said), (200, [], []))

        self.service.close()                                     # a pessoa fecha o Racky, e abre de novo
        again = assemble(parts.home, parts.work, dev=Dev(control=True), made={name: getattr(parts, name) for name in self.missing})
        self.addCleanup(again.close)
        again.open()
        parts = again.parts
        self.assertTrue(until(lambda: seen() and not seen().stopped and local(), 20))
        self.assertEqual(seen().nodes["table"]["rows"], ORDERS)

        self.yes(parts, parts.plans.removal("shop-orders", "app", keep_data=False))
        self.assertTrue(until(lambda: seen() is None and local() is None, 20))
        self.assertTrue(until(lambda: "shop-orders" not in parts.store.names() or parts.store.of("shop-orders").deployment is None, 10))


if __name__ == "__main__":
    unittest.main()
