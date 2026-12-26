"""O terminal espelhado como conversa, as sessões e os computadores: o que a pessoa vê, com o app ligado, calado ou fechado."""
import json
import os
import threading
import time
import unittest
from pathlib import Path

from racky.control.bridge import OPS, Bridge, _wrong
from racky.control.chat import LAST, MOST_SAID, MOST_SENT, Chat
from racky.control.server import Problem
from racky.control.views import shapes
from tests.fake_app import Refuse
from tests.helpers_control import house, pipeline
from tests.test_control_bridge import CHAT, ROW, SESSION, serve, until

EXAMPLES = Path(__file__).parent.parent / "fixtures" / "views"
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 40
BUTTON = {"id": "ui.open", "label": "Open", "style": "primary", "args": {"topic": "chat/s-1"}}


def example(name):
    return json.loads((EXAMPLES / f"{name}.json").read_text("utf-8"))


def said(id, role, text, at=1_798_120_800.0, tool=None):
    return {"id": id, "role": role, "text": text, "tool": tool, "at": at}


class ChatCase(unittest.TestCase):
    def setUp(self):
        self.parts = house(self, bridge=Bridge, chat=Chat)
        self.chat, self.bridge = self.parts.chat, self.parts.bridge
        zone = os.environ.get("TZ")
        self.addCleanup(lambda: (os.environ.pop("TZ") if zone is None else os.environ.update(TZ=zone), time.tzset()))
        os.environ["TZ"] = "America/Sao_Paulo"
        time.tzset()

    def right(self, topic, query=()):
        """O documento, conferido com o contrato das telas."""
        doc = self.chat.document(topic, dict(query))
        self.assertEqual(shapes.wrong(topic.partition("/")[0], doc), [])
        return doc


class PageTests(ChatCase):
    def test_the_pages_are_the_ones_of_the_examples(self):
        serve(self, self.bridge)
        for topic, part in (("sessions", "rows"), ("computers", "items")):
            for name in (topic, f"{topic}.empty"):
                with self.subTest(name):
                    want = example(name)
                    self.bridge.push(topic, {part: want[part]})
                    self.assertEqual(self.right(topic) | {"rev": 0}, want | {"rev": 0})

    def test_the_conversation_is_the_one_of_the_example_with_the_time_of_this_mac(self):
        serve(self, self.bridge)
        for name in ("chat", "chat.asks"):
            with self.subTest(name):
                want = example(name)
                self.bridge.push("chat/s-1", want | {"id": "s-1", "messages": [one | {"at": 1_798_120_800.0} for one in want["messages"]]})
                got = self.right("chat/s-1")
                self.assertEqual({one["at"] for one in got["messages"]}, {"11:00"})
                self.assertEqual(got | {"rev": 0, "messages": []}, want | {"id": "s-1", "rev": 0, "messages": []})
        self.bridge.push("chat/s-1", CHAT | {"messages": [said("m0", "user", "Hi", 1_798_120_800.0 - 86400 * 3)]})
        self.assertEqual(self.right("chat/s-1")["messages"][0]["at"], "Dec 21, 11:00")

    def test_with_racky_closed_nothing_is_said_to_be_working(self):
        self.bridge.push("sessions", {"rows": [ROW]})
        self.bridge.push("chat/s-1", CHAT | {"asks": {"text": "Which one?", "options": [{"id": "1", "label": "A"}], "where": "Answer in Racky"}})
        for topic in ("sessions", "computers", "chat/s-1", "chat/never-seen"):
            with self.subTest(topic):
                doc = self.right(topic)
                self.assertEqual(doc["ask"]["off"] if "ask" in doc else doc["off"], "Open Racky to use this.")
                self.assertNotIn("Working", json.dumps(doc))
        self.assertEqual(self.right("sessions")["rows"][0]["title"], "customer-360", "what is known stays")
        self.assertEqual((self.right("chat/s-1")["asks"], len(self.right("chat/s-1")["messages"])), (None, 1))

    def test_what_was_not_pushed_is_asked(self):
        app = serve(self, self.bridge)
        app.on |= {"chat.list": {"rows": [ROW]}, "chat.read": lambda args: CHAT | {"id": args["session"]}, "computers.list": Refuse("Racky is starting. Try again in a moment.")}
        self.assertEqual(self.right("sessions")["rows"], [ROW])
        self.assertEqual(self.right("chat/s-1")["messages"][0]["text"], "Hi")
        doc = self.right("computers")
        self.assertEqual((doc["off"], doc["items"], doc["empty"]), ("Racky is starting. Try again in a moment.", [], None), "it is not known that there are none")

    def test_a_conversation_the_app_does_not_know_says_so_and_does_not_break_the_page(self):
        app = serve(self, self.bridge)
        app.on["chat.read"] = Refuse("This session is over.")
        doc = self.right("chat/s-9")
        self.assertEqual((doc["ask"]["off"], doc["messages"], doc["state"]["text"]), ("This session is over.", [], "Not available"))

    def test_older_messages_come_by_cursor(self):
        app = serve(self, self.bridge)
        app.on["chat.read"] = lambda args: CHAT | {"older": None if args.get("before") == "c-1" else "c-1", "messages": [said("m0", "user", "First \u202e")]}
        self.bridge.push("chat/s-1", CHAT | {"older": "c-1"})
        older = self.right("chat/s-1", {"before": self.right("chat/s-1")["older"]})
        self.assertEqual((older["messages"][0]["text"], older["older"]), ("First \\u202e", None))
        self.assertEqual(app.wait("chat.read"), [{"session": "s-1", "before": "c-1"}])
        app.on["chat.read"] = Refuse("This session is over.")
        self.assertRaisesRegex(Problem, "over", self.chat.document, "chat/s-1", {"before": "c-1"})
        for bad in ("a b", "x" * 201, "\n"):
            self.assertRaises(Problem, self.chat.document, "chat/s-1", {"before": bad})

    def test_an_agent_without_a_readable_conversation_shows_its_terminal(self):
        serve(self, self.bridge)
        self.bridge.push("chat/s-1", CHAT | {"messages": [], "screen": "$ gemini\n\x1b[1mReady\x1b[0m"})
        message, = self.right("chat/s-1")["messages"]
        self.assertEqual((message["role"], message["tool"]["out"]), ("tool", "$ gemini\nReady"))

    def test_the_text_of_an_agent_is_data(self):
        serve(self, self.bridge)
        tool = {"name": "Bash", "title": "Run", "text": "x" * 9_000, "state": "ok", "out": "y" * 9_000}
        self.bridge.push("chat/s-1", CHAT | {"messages": [said("m1", "assistant", "<script>alert(1)</script> pay\u200bpal \u202egnp.exe"), said("m2", "tool", None, tool=tool)]})
        first, second = self.right("chat/s-1")["messages"]
        self.assertEqual(first["text"], "<script>alert(1)</script> pay\\u200bpal \\u202egnp.exe", "neither changed into markup nor decided here")
        self.assertEqual((len(second["tool"]["text"]), len(second["tool"]["out"])), (MOST_SAID + 1, MOST_SAID + 1))


class LiveTests(ChatCase):
    def test_an_open_page_gets_each_change_and_only_changes(self):
        serve(self, self.bridge)
        first = self.right("sessions")["rev"] if self.bridge.push("sessions", {"rows": []}) is None else 0
        listener = self.parts.hub.listen(["sessions"])
        messages = listener.messages()
        self.bridge.push("chat/s-1", CHAT)
        self.bridge.push("sessions", {"rows": [ROW]})
        got = next(messages)
        self.assertEqual((got["topic"], got["doc"]["rows"]), ("sessions", [ROW]))
        self.assertGreater(got["doc"]["rev"], first)
        self.assertEqual(self.right("sessions")["rev"], got["doc"]["rev"], "asking again is not a change")
        self.parts.hub.leave(listener)
        self.assertEqual(list(messages), [], "the conversation nobody has open was not sent")

    def test_the_page_changes_when_racky_opens_and_closes(self):
        listener = self.parts.hub.listen(["sessions"])
        self.addCleanup(self.parts.hub.leave, listener)
        self.bridge.push("sessions", {"rows": [ROW]})
        messages = listener.messages()
        self.assertEqual(next(messages)["doc"]["off"], "Open Racky to use this.")
        app = serve(self, self.bridge)
        self.assertIsNone(next(messages)["doc"]["off"])
        app.die()
        self.assertEqual(next(messages)["doc"]["off"], "Open Racky to use this.")

    def test_many_changes_at_once_end_in_the_last_one(self):
        serve(self, self.bridge)
        listener = self.parts.hub.listen(["sessions"])
        threads = [threading.Thread(target=self.bridge.push, args=("sessions", {"rows": [ROW | {"text": str(n)}]})) for n in range(30)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(next(listener.messages())["doc"]["rows"], self.bridge.pushed("sessions")["rows"])
        self.parts.hub.leave(listener)

    def test_the_pipeline_of_the_conversation_is_drawn_again(self):
        pipeline(self.parts)
        self.bridge.push("chat/s-7", CHAT | {"id": "s-7"})
        self.parts.watch.changed.assert_not_called()
        self.bridge.push("chat/s-1", CHAT)
        self.parts.watch.changed.assert_called_once_with("daily-orders")


class TalkTests(ChatCase):
    FIRST = "/racky-pipelines:racky-pipelines Every order, in BigQuery.\n\nBy noon.\n\nPipeline: daily-orders. Folder: /Users/ana/Racky/pipelines/daily-orders. Place: Google Cloud."

    def test_only_the_words_of_the_person_are_shown_as_theirs(self):
        self.bridge.push("chat/s-1", CHAT | {"messages": [
            said("m1", "user", self.FIRST), said("m2", "assistant", "I will split this."), said("m3", "tool", None, tool={"name": "Bash", "title": "Run", "text": None, "state": "ok", "out": "x"}),
            said("m4", "user", "Racky: Stripe is signed in."), said("m5", "note", "Compacted"), said("m6", "user", "Also refunds. Pipeline: x"), said("m7", "assistant", "")]})
        self.assertEqual([(one["id"], one["who"], one["text"]) for one in self.chat.talk("s-1")],
                         [("m1", "user", "Every order, in BigQuery.\n\nBy noon."), ("m2", "agent", "I will split this."), ("m6", "user", "Also refunds. Pipeline: x")])
        page = self.right("chat/s-1")["messages"]
        self.assertEqual((page[0]["text"], page[3]["role"], page[3]["text"]), ("Every order, in BigQuery.\n\nBy noon.", "note", "Stripe is signed in."))

    def test_in_codex_the_request_comes_without_the_command(self):
        self.bridge.push("chat/s-1", CHAT | {"messages": [said("m1", "user", self.FIRST.partition(" ")[2])]})
        self.assertEqual(self.chat.talk("s-1")[0]["text"], "Every order, in BigQuery.\n\nBy noon.")

    def test_it_never_asks_the_app_and_has_an_end(self):
        self.assertEqual(self.chat.talk("s-1"), [])
        self.bridge.push("chat/s-1", CHAT | {"messages": [said(f"m{n}", "assistant", f"{n} " + "x" * 9_000) for n in range(LAST + 20)]})
        talk = self.chat.talk("s-1")
        self.assertEqual((len(talk), talk[0]["id"], talk[-1]["id"], len(talk[0]["text"])), (LAST, "m20", f"m{LAST + 19}", MOST_SAID + 1))

    def test_who_only_has_the_terminal_finds_the_conversation(self):
        self.bridge.push("session/s-1", SESSION | {"terminal": "t-1"})
        self.bridge.push("chat/s-1", CHAT)
        self.assertEqual(self.chat.talk("t-1")[0]["text"], "Hi")


class SendTests(ChatCase):
    def test_what_the_person_wrote_goes_as_it_is(self):
        app = serve(self, self.bridge)
        app.on["chat.send"] = {"sent": True}
        self.assertEqual((self.chat.send("s-1", " two\nlines "), self.chat.stop("s-1")), ({"ok": True}, {"ok": True}))
        self.assertEqual((app.wait("chat.send"), app.wait("chat.stop")), ([{"session": "s-1", "text": " two\nlines "}], [{"session": "s-1"}]))

    def test_the_refusal_is_the_one_of_the_app_with_its_button(self):
        app = serve(self, self.bridge)
        app.on["chat.send"] = Refuse("Claude is asking something.", BUTTON)
        with self.assertRaises(Problem) as no:
            self.chat.send("s-1", "yes")
        self.assertEqual((no.exception.text, no.exception.action), ("Claude is asking something.", BUTTON))

    def test_nothing_and_too_much_do_not_reach_the_app(self):
        app = serve(self, self.bridge)
        for text in ("", " \n", None, 7, "x" * (MOST_SENT + 1)):
            self.assertRaises(Problem, self.chat.send, "s-1", text)
        self.assertEqual(app.asked, [])

    def test_with_racky_closed(self):
        self.assertRaisesRegex(Problem, "Open Racky to use this.", self.chat.send, "s-1", "yes")
        self.assertRaisesRegex(Problem, "Open Racky to use this.", self.chat.stop, "s-1")


class PictureTests(ChatCase):
    def setUp(self):
        super().setUp()
        self.app = serve(self, self.bridge)
        self.folder = self.parts.home / "tmp"

    def left(self, data):
        def shoot(args):
            (self.folder / f"{args['id']}.png").write_bytes(data)
            return {"file": f"{args['id']}.png"}
        self.app.on["computers.picture"] = shoot

    def test_a_picture_is_read_and_not_left_behind(self):
        for data, kind in ((PNG, "image/png"), (b"\xff\xd8\xff\xe0jpeg", "image/jpeg"), (b"<svg onload=alert(1)>", None), (b"", None)):
            self.left(data)
            self.assertEqual(self.chat.picture("c-1"), (kind, data) if kind else None)
            self.assertEqual(os.listdir(self.folder), [])

    def test_a_file_that_is_not_there_or_points_elsewhere_is_no_picture(self):
        other = self.parts.home / "other.png"
        self.left(PNG)
        self.chat.picture("c-1")
        other.write_bytes(PNG)
        (self.folder / "link.png").symlink_to(other)
        self.app.on["computers.picture"] = {"file": "link.png"}
        self.assertIsNone(self.chat.picture("c-1"))
        self.assertIsNone(self.chat.picture("c-1"))
        self.assertEqual(other.read_bytes(), PNG)
        self.assertTrue(_wrong(OPS["computers.picture"].value, {"file": "../other.png"}, "x"))


class FakeAppTests(ChatCase):
    def test_a_click_in_the_app_and_what_nobody_answers(self):
        app = serve(self, self.bridge)
        status, _ = app.post("/api/pipelines/daily-orders/act", {"id": "nothing"})
        self.assertIsInstance(status, int)
        self.assertRaisesRegex(AssertionError, "for chat.stop", app.wait, "chat.stop", seconds=0.01)
        app.die()
        until(lambda: not self.bridge.on)


if __name__ == "__main__":
    unittest.main()
