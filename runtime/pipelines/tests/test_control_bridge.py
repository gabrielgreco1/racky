"""A linha com o app: o que se pede, o que ele empurra, e tudo que dá errado no meio."""
import json
import logging
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

from fixtures.serve import Examples
from racky.control import bridge
from racky.control.bridge import LATE, LOST, NOBODY, OPS, PERSON, PUSHES, UPDATE, Bridge
from racky.control.server import Problem, Server
from tests.fake_app import DIE, SILENCE, FakeApp, Refuse, Twice
from tests.helpers_control import house

ROW = {"id": "s-1", "mark": {"logo": "claude"}, "title": "customer-360", "text": "Claude Code", "state": {"text": "Working", "tone": "ai"}}
STATUS = {"computers": 1, "agents": [{"id": "claude", "title": "Claude Code", "text": "Your Claude plan", "state": "in", "cloud": True}], "rows": []}
CHAT = {"id": "s-1", "title": "customer-360", "mark": {"logo": "claude"}, "state": {"text": "Working", "tone": "ai"}, "older": None, "asks": None,
        "ask": {"placeholder": "Write to Claude Code", "off": None}, "messages": [{"id": "m1", "role": "user", "text": "Hi", "tool": None, "at": 1_798_120_800.0}]}
SESSION = {"state": "working", "text": "Running Bash", "said": "I will split this."}


def until(done, seconds=5.0):
    """Espera uma thread de verdade chegar lá."""
    ends = time.monotonic() + seconds
    while not done():
        if time.monotonic() > ends:
            raise AssertionError("it never happened")
        time.sleep(0.002)


class Later:
    """Uma pergunta em outra thread, como as peças do serviço fazem."""

    def __init__(self, work):
        self.value = self.error = None

        def run():
            try:
                self.value = work()
            except Exception as error:
                self.error = error
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def end(self):
        self.thread.join(5)
        assert not self.thread.is_alive(), "still waiting"
        return self.error or self.value


def serve(test, bridge):
    """Um servidor de verdade com esta ponte, e um app já ligado nela."""
    test.enterContext(unittest.mock.patch.object(Server, "poll", 0.02))
    test.enterContext(unittest.mock.patch.object(Bridge, "ping", 0.05))      # é no ping que o serviço nota que o app morreu
    examples = Examples()
    examples.bridge = bridge
    server = Server(examples, Path("/nowhere")).start()
    test.addCleanup(server.stop)
    test.addCleanup(bridge.close)
    return test.enterContext(FakeApp(server.port, server.gate.app_key))


class BridgeCase(unittest.TestCase):
    def setUp(self):
        self.parts = house(self, bridge=Bridge)
        self.bridge = self.parts.bridge

    def app(self):
        """O app ligado, sem HTTP: `next` dá a próxima linha."""
        line = self.bridge.attach()
        self.addCleanup(line.close)
        self.assertIn("ping", next(line))
        return line

    def ask(self, *args, **more):
        return Later(lambda: self.bridge.ask(*args, **more))


class AskTests(BridgeCase):
    def test_a_question_reaches_the_app_once_and_its_answer_comes_back(self):
        line = self.app()
        asked = self.ask("session.tell", {"session": "s-1", "text": "Racky: Stripe is signed in."})
        said = next(line)
        self.assertEqual((said["op"], said["args"]), ("session.tell", {"session": "s-1", "text": "Racky: Stripe is signed in."}))
        self.bridge.answer(said["id"], {"ok": True, "value": {"how": "typed"}})
        self.assertEqual(asked.end(), {"how": "typed"})

    def test_without_an_app_nobody_waits(self):
        with self.assertRaises(Problem) as no:
            self.bridge.ask("open", {"url": "https://a.example"})
        self.assertEqual(no.exception.text, "Open Racky to use this.")
        self.assertFalse(self.bridge.on)

    def test_the_no_of_the_app_keeps_its_button(self):
        line = self.app()
        button = {"id": "ui.open", "label": "Open", "style": "primary", "args": {"topic": "chat/s-1"}}
        for error, text, action in ((("Claude is asking something.", "Claude is asking something.", None)), ({"text": "Claude is asking something.", "action": button}, "Claude is asking something.", button)):
            asked = self.ask("chat.send", {"session": "s-1", "text": "Go on"})
            self.bridge.answer(next(line)["id"], {"ok": False, "error": error})
            no = asked.end()
            self.assertEqual((no.text, no.action, no.status), (text, action, 409))

    def test_an_answer_of_another_shape_says_to_update_and_tells_nothing_of_it(self):
        line = self.app()
        with self.assertLogs("racky.control", logging.WARNING) as log:
            for body in ({"ok": True, "value": {"valeu": "sk_live_123"}}, {"ok": True, "value": "sk_live_123"}, {"ok": True, "value": {"value": ["sk_live_123"]}}, {"ok": True},
                         {"ok": False}, {"ok": "yes", "value": {"value": "sk_live_123"}}, {}, {"ok": False, "error": ["sk_live_123"]}, {"ok": True, "value": {"state": "sk_live_123"}}):
                with self.subTest(body):
                    asked = self.ask("vault.get", {"name": "pipeline:stripe"})
                    self.bridge.answer(next(line)["id"], body)
                    self.assertEqual(asked.end().text, UPDATE)
        self.assertNotIn("sk_live_123", "\n".join(log.output))
        self.assertIn("vault.get", log.output[0])

    def test_what_is_not_in_the_table_cannot_be_asked(self):
        self.app()
        for op, args in (("vault.list", {}), ("open", {}), ("open", {"url": "file:///etc/passwd"}), ("open", {"url": "http://evil.example"}), ("terminal.open", {"title": "x", "program": "rm", "args": []}),
                         ("vault.put", {"name": "pipeline:x", "value": 7, "label": "x"}), ("chat.read", {"session": "s-1", "before": "a b"}), ("session.show", {"session": "s-1", "more": 1})):
            with self.subTest(op, args=args), self.assertRaises(ValueError):
                self.bridge.ask(op, args)
        with self.assertRaises(ValueError) as wrong:
            self.bridge.ask("vault.put", {"name": "pipeline:x", "value": "sk_live_123", "label": "x", "for": "sk_live_123"})
        self.assertNotIn("sk_live_123", str(wrong.exception))

    def test_our_own_page_can_be_opened(self):
        line = self.app()
        for url in ("https://slack.com/oauth?x=1", "http://localhost:51234/hotel-prices#code=x", "http://127.0.0.1:51234/", "http://shop.localhost:9000/login",
                    "http://portal.shop.localhost:9000/login"):
            asked = self.ask("open", {"url": url})
            self.bridge.answer(next(line)["id"], {"ok": True})
            self.assertIsNone(asked.end())

    def test_a_person_has_five_minutes_and_the_rest_twenty_seconds(self):
        self.assertEqual({op for op, about in OPS.items() if about.wait != 20}, {"person.confirm", "window.sign_in", "vault.unlock"})
        self.assertEqual(PERSON, 300)
        self.app()
        with unittest.mock.patch.dict(OPS, {"open": bridge.Op(OPS["open"].args, OPS["open"].value, 0.02)}):
            self.assertEqual(self.ask("open", {"url": "https://a.example"}).end().text, LATE)
        with unittest.mock.patch.object(bridge, "PERSON", 0.02), unittest.mock.patch.dict(OPS, {"person.confirm": bridge.Op(OPS["person.confirm"].args, OPS["person.confirm"].value, 0.02)}):
            self.assertEqual(self.ask("person.confirm", {"title": "Create", "lines": []}).end().text, NOBODY)

    def test_late_double_and_unknown_answers_are_normal_life(self):
        line = self.app()
        self.bridge.answer("b-never", {"ok": True})
        late = self.ask("chat.stop", {"session": "s-1"}, wait=0.05)
        first = next(line)
        self.assertEqual(late.end().status, 504)
        self.bridge.answer(first["id"], {"ok": True})
        asked = self.ask("session.tell", {"session": "s-1", "text": "x"})
        second = next(line)
        self.bridge.answer(first["id"], {"ok": True, "value": {"how": "resumed"}})
        self.bridge.answer(second["id"], {"ok": True, "value": {"how": "typed"}})
        self.bridge.answer(second["id"], {"ok": False, "error": "again"})
        self.assertEqual(asked.end(), {"how": "typed"})

    def test_who_gave_up_does_not_open_a_window_later(self):
        """O app demorou a ler a linha: o que já ninguém espera não chega mais nele."""
        line = self.app()
        self.assertEqual(self.ask("session.start", {"pipeline": "x", "mode": "build", "folder": "/x", "title": "x", "provider": "claude", "prompt": "x"}, wait=0.02).end().status, 504)
        asked = self.ask("chat.stop", {"session": "s-1"})
        self.assertEqual(next(line)["op"], "chat.stop")
        self.bridge.close()
        self.assertEqual(asked.end().text, LOST)

    def test_half_a_letter_does_not_break_the_line(self):
        line = self.app()
        asked = self.ask("chat.send", {"session": "s-1", "text": "caf\u00e9 \ud83d"})
        said = next(line)
        json.dumps(said, ensure_ascii=False).encode("utf-8")
        self.assertEqual(said["args"]["text"], "café ?")
        self.bridge.answer(said["id"], {"ok": True, "value": {"sent": True}})
        self.assertEqual(asked.end(), {"sent": True})
        with self.assertRaises(Problem) as no:
            self.bridge.ask("chat.send", {"session": "s-1", "text": "x" * 1_000_001})
        self.assertEqual(no.exception.status, 413)

    def test_many_ask_at_the_same_time_and_each_gets_its_own_answer(self):
        line = self.app()
        asked = [self.ask("vault.get", {"name": f"pipeline:{n}"}) for n in range(40)]
        said = [next(line) for _ in asked]
        for one in reversed(said):
            self.bridge.answer(one["id"], {"ok": True, "value": {"value": one["args"]["name"]}})
        self.assertEqual([one.end()["value"] for one in asked], [f"pipeline:{n}" for n in range(40)])

    def test_nothing_else_stops_while_someone_waits(self):
        line = self.app()
        slow = self.ask("person.confirm", {"title": "Create", "lines": ["A queue"]})
        confirm = next(line)
        self.bridge.push("status", STATUS)
        self.assertEqual(self.bridge.pushed("status"), STATUS)
        quick = self.ask("chat.stop", {"session": "s-1"})
        self.bridge.answer(next(line)["id"], {"ok": True})
        self.assertIsNone(quick.end())
        self.bridge.answer(confirm["id"], {"ok": True, "value": {"ok": False}})
        self.assertEqual(slow.end(), {"ok": False})


class LineTests(BridgeCase):
    def test_a_new_bridge_takes_over_and_nothing_is_sent_twice(self):
        old = self.app()
        air, waiting = self.ask("session.show", {"session": "s-1"}), None
        next(old)
        waiting = self.ask("session.show", {"session": "s-2"})
        until(lambda: len(self.bridge._line.air) == 2)
        new = self.app()
        self.assertEqual([air.end().text, waiting.end().text], [LOST, LOST])
        self.assertEqual(list(old), [], "the old one is told to leave")
        self.assertTrue(self.bridge.on)
        asked = self.ask("session.show", {"session": "s-3"})
        said = next(new)
        self.assertEqual(said["args"], {"session": "s-3"})
        self.bridge.answer(said["id"], {"ok": True})
        self.assertIsNone(asked.end())

    def test_when_the_app_leaves_who_waits_knows_at_once(self):
        line = self.app()
        asked = self.ask("session.show", {"session": "s-1"})
        next(line)
        line.close()
        self.assertEqual(asked.end().text, LOST)
        self.assertFalse(self.bridge.on)

    def test_a_quiet_line_pings(self):
        self.assertEqual(Bridge.ping, 15)
        line = self.app()
        self.bridge.ping = 0.01
        self.assertEqual([next(line), next(line)], [{"ping": 1_798_120_800}] * 2)

    def test_the_service_stops_and_lets_everyone_go(self):
        line = self.app()
        asked = self.ask("person.confirm", {"title": "Create", "lines": []})
        next(line)
        self.bridge.close()
        self.assertEqual((asked.end().text, list(line), list(self.bridge.attach()), self.bridge.on), (LOST, [], [], False))

    def test_the_screens_that_say_open_racky_are_drawn_again(self):
        listener = self.parts.hub.listen(["home", "sessions", "chat/s-1"])
        self.addCleanup(self.parts.hub.leave, listener)
        line = self.app()
        until(lambda: self.parts.watch.changed.call_count == 1)
        self.assertEqual({call.args[0] for call in self.parts.chat.heard.call_args_list}, {"sessions", "chat/s-1"})
        line.close()
        until(lambda: self.parts.watch.changed.call_count == 2)
        self.assertEqual(self.parts.chat.heard.call_count, 4)


class PushTests(BridgeCase):
    def test_each_change_wakes_who_cares_and_only_a_change_does(self):
        for _ in range(2):
            self.bridge.push("status", STATUS)
            self.bridge.push("sessions", {"rows": [ROW]})
            self.bridge.push("computers", {"items": []})
            self.bridge.push("chat/s-1", CHAT)
            self.bridge.push("session/s-1", SESSION)
        self.parts.watch.changed.assert_called_once_with()
        self.assertEqual([call.args[0] for call in self.parts.chat.heard.call_args_list], ["sessions", "computers", "chat/s-1"])
        self.parts.fix.heard.assert_called_once_with("s-1", SESSION)
        self.parts.agents.heard.assert_called_once_with("s-1", SESSION)
        self.assertEqual((self.bridge.pushed("sessions"), self.bridge.pushed("chat/s-1"), self.bridge.pushed("chat/s-2")), ({"rows": [ROW]}, CHAT, None))

    def test_the_session_of_a_fix_is_not_told_to_the_agents(self):
        self.parts.fix.heard.return_value = True
        self.bridge.push("session/s-9", SESSION)
        self.parts.agents.heard.assert_not_called()

    def test_who_only_knows_the_terminal_finds_the_session(self):
        """`racky pipeline new` no terminal da pessoa só sabe o terminal; o app fala pelo id da sessão."""
        self.bridge.push("session/s-1", SESSION | {"terminal": "t-7"})
        self.assertEqual([call.args[0] for call in self.parts.agents.heard.call_args_list], ["s-1", "t-7"])
        self.bridge.push("chat/s-1", CHAT)
        self.assertEqual([call.args[0] for call in self.parts.chat.heard.call_args_list], ["chat/s-1", "chat/t-7"])
        self.assertEqual((self.bridge.pushed("chat/t-7"), self.bridge.pushed("session/t-7")["state"]), (CHAT, "working"))

    def test_what_is_not_in_the_table_is_refused_and_not_kept(self):
        self.bridge.push("status", STATUS)
        with self.assertLogs("racky.control", logging.WARNING):
            for topic, doc in (("status", {}), ("status", STATUS | {"computers": "1"}), ("sessions", {"rows": [ROW | {"state": "Working"}]}), ("chat/s-1", CHAT | {"messages": [{"id": "m1"}]}),
                               ("session/s-1", SESSION | {"state": "thinking"}), ("home", {}), ("vault/stripe", {}), ("chat/", CHAT), ("chat/../x", CHAT), ("session/a/b", SESSION)):
                with self.subTest(topic), self.assertRaises(Problem) as no:
                    self.bridge.push(topic, doc)
                self.assertIn(UPDATE, no.exception.text)
        self.assertEqual((self.bridge.pushed("status"), self.bridge.pushed("chat/s-1"), self.bridge.pushed("home")), (STATUS, None, None))

    def test_what_nobody_would_see_is_written_out_and_a_huge_text_is_cut(self):
        self.bridge.push("session/s-1", SESSION | {"said": "paid \u202e100\u202c \x1b[32mok\x1b[0m \u26a0\ufe0f", "text": "x" * 50_000})
        kept = self.bridge.pushed("session/s-1")
        self.assertEqual((kept["said"], len(kept["text"])), ("paid \\u202e100\\u202c ok \u26a0\ufe0f", bridge.MOST_TEXT + 1))

    def test_the_memory_has_an_end(self):
        with unittest.mock.patch.object(bridge, "MOST_KEPT", 3):
            self.bridge.push("status", STATUS)
            for n in range(4):
                self.bridge.push("status", STATUS | {"computers": n})
                self.bridge.push(f"session/s-{n}", SESSION)
        self.assertEqual([self.bridge.pushed(topic) is None for topic in ("session/s-0", "session/s-1", "session/s-2", "session/s-3", "status")], [True, True, False, False, False])


class TableTests(unittest.TestCase):
    def test_every_shape_can_be_checked(self):
        """Uma forma que não sabe dizer não a nada, ou que quebra ao dizer, só apareceria com o app na mão."""
        for name, shape in [(op, one) for op, about in OPS.items() for one in (about.args, about.value)] + list(PUSHES.items()):
            for value in ({"nothing": 1}, [], "x", 1):
                self.assertTrue(shape is bridge.nothing or bridge._wrong(shape, value, name), name)


class RealTests(unittest.TestCase):
    """Com o servidor de verdade e um app por HTTP."""

    def setUp(self):
        self.bridge = house(self, bridge=Bridge).bridge

    def test_ask_answer_and_push(self):
        app = serve(self, self.bridge)
        app.on |= {"person.confirm": lambda args: {"ok": args["title"] == "Create"}, "chat.send": Refuse("Claude is asking something.")}
        self.assertEqual(self.bridge.ask("person.confirm", {"title": "Create", "lines": ["Fila \u2028 1"]}), {"ok": True})
        self.assertEqual(app.wait("person.confirm"), [{"title": "Create", "lines": ["Fila \u2028 1"]}])
        self.assertRaisesRegex(Problem, "Claude is asking", self.bridge.ask, "chat.send", {"session": "s-1", "text": "x"})
        self.assertRaisesRegex(Problem, "does not know what to answer to chat.list", self.bridge.ask, "chat.list")
        app.push("sessions", {"rows": [ROW]})
        self.assertEqual(self.bridge.pushed("sessions"), {"rows": [ROW]})
        self.assertRaises(AssertionError, app.push, "sessions", {"rows": 1})

    def test_a_slow_app_a_silent_one_and_one_that_says_it_twice(self):
        app, free = serve(self, self.bridge), threading.Event()
        app.on |= {"window.sign_in": lambda args: free.wait(5) and {"state": "closed"}, "chat.stop": SILENCE, "session.tell": Twice({"how": "typed"})}
        slow = Later(lambda: self.bridge.ask("window.sign_in", {"title": "Sign in", "address": "https://portal.example", "hosts": ["portal.example"]}))
        app.wait("window.sign_in")
        self.assertEqual([self.bridge.ask("session.tell", {"session": "s-1", "text": str(n)}) for n in range(5)], [{"how": "typed"}] * 5)
        self.assertRaisesRegex(Problem, LATE, self.bridge.ask, "chat.stop", {"session": "s-1"}, wait=0.1)
        free.set()
        self.assertEqual(slow.end(), {"state": "closed"})

    def test_the_app_dies_in_the_middle_and_comes_back(self):
        app = serve(self, self.bridge)
        app.on["session.show"] = DIE
        self.assertRaisesRegex(Problem, LOST, self.bridge.ask, "session.show", {"session": "s-1"})
        until(lambda: not self.bridge.on)
        del app.on["session.show"]
        app.start()
        self.assertIsNone(self.bridge.ask("session.show", {"session": "s-2"}))
        self.assertEqual(app.wait("session.show", 2), [{"session": "s-1"}, {"session": "s-2"}])

    def test_a_second_app_takes_the_line(self):
        first = serve(self, self.bridge)
        second = self.enterContext(FakeApp(first.port, first.app_key))
        self.bridge.ask("notify", {"title": "Fix ready", "text": "hotel-prices"})
        self.assertEqual((first.asked, second.wait("notify")), ([], [{"title": "Fix ready", "text": "hotel-prices"}]))


if __name__ == "__main__":
    unittest.main()
