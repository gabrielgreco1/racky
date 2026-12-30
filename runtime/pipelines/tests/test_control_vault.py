"""O cofre: uma pergunta por nome, nenhum diálogo sem clique, e nenhum segredo em lugar que se lê."""
import logging
import os
import stat
import threading
import traceback
import unittest

from racky.control import words
from racky.control.bridge import Bridge
from racky.control.parts import Dev
from racky.control.server import Problem
from racky.control.vault import AGAIN, MOST, Vault
from racky.places.mac.ports import Secrets
from racky.ports import PlaceError, Unavailable
from tests.helpers_control import app, house

SECRET = "sk_live_51-do-not-show"


class VaultCase(unittest.TestCase):
    def setUp(self):
        self.parts = house(self, vault=Vault)
        self.vault, self.parts.bridge.on = self.parts.vault, True

    def answers(self, **ops):
        """O que o Keychain responde: `get`, `put`, `delete`, `unlock`."""
        self.parts.bridge.ask.side_effect = app(**{f"vault.{op}": answer for op, answer in ops.items()})

    def asked(self, op="get"):
        return [call.args[1] for call in self.parts.bridge.ask.call_args_list if call.args[0] == f"vault.{op}"]

    def threads(self, *works):
        """Todas ao mesmo tempo; devolve o que cada uma trouxe, ou o erro."""
        found = [None] * len(works)

        def run(n):
            try:
                found[n] = works[n]()
            except Exception as error:
                found[n] = error
        threads = [threading.Thread(target=run, args=(n,), daemon=True) for n in range(len(works))]
        for thread in threads:
            thread.start()
        return threads, found


class ReadTests(VaultCase):
    def test_each_name_is_read_once_until_the_service_ends(self):
        self.answers(get=lambda args: {"value": f"for {args['name']}"})
        self.assertEqual([self.vault.read("stripe"), self.vault.read("stripe"), self.vault.read("slack")], ["for pipeline:stripe", "for pipeline:stripe", "for pipeline:slack"])
        self.assertEqual(self.asked(), [{"name": "pipeline:stripe"}, {"name": "pipeline:slack"}])
        self.parts.bridge.on = False
        self.answers()
        self.assertEqual((self.vault.read("stripe"), self.vault.state("stripe")), ("for pipeline:stripe", "ok"), "Racky closed its window, and the runs go on")

    def test_many_at_once_ask_one_question(self):
        free = threading.Event()
        self.answers(get=lambda args: free.wait(5) and {"value": SECRET})
        threads, found = self.threads(*[lambda: self.vault.read("stripe")] * 12)
        free.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual((found, len(self.asked())), ([SECRET] * 12, 1))

    def test_locked_and_denied_make_the_run_wait_and_never_count_as_a_failure(self):
        """O motor conta `Unavailable` como tentativa e, na oitava, segura a corrida como um erro. Isto não é um erro."""
        for state in ("locked", "denied"):
            self.answers(get={"state": state})
            with self.subTest(state), self.assertRaises(PlaceError) as no:
                self.vault.read("stripe")
            self.assertNotIsInstance(no.exception, Unavailable)
            self.assertEqual(str(no.exception), words.KEYCHAIN[state])
        self.assertIn("Quit and reopen Racky, then choose Always Allow.", words.KEYCHAIN["denied"])
        self.assertEqual({call.args[0] for call in self.parts.bridge.ask.call_args_list}, {"vault.get"}, "only a click may open a question of macOS")
        self.parts.bridge.on = False
        self.answers()
        with self.assertRaises(PlaceError) as no:
            self.vault.read("stripe")
        self.assertEqual((str(no.exception), isinstance(no.exception, Unavailable)), ("Open Racky to use this.", False))

    def test_missing_is_not_an_error_and_is_asked_again(self):
        self.answers(get={"state": "missing"})
        self.assertIsNone(self.vault.read("stripe"))
        self.answers(get={"value": SECRET})
        self.assertEqual(self.vault.read("stripe"), SECRET)

    def test_the_engine_reads_through_it(self):
        self.answers(get={"value": '{"kind": "key", "secret": "x"}'})
        self.assertEqual(Secrets(self.vault, self.parts.home / "locks").get("stripe"), {"kind": "key", "secret": "x"})


class StateTests(VaultCase):
    def test_a_screen_that_asks_all_the_time_does_not_bother_the_app(self):
        self.answers(get={"state": "locked"})
        self.assertEqual({self.vault.state("stripe") for _ in range(50)}, {"locked"})
        self.assertEqual(len(self.asked()), 1)
        self.answers(get={"state": "missing"})
        self.parts.now.pass_(AGAIN)
        self.assertEqual((self.vault.state("stripe"), self.vault.state("stripe"), len(self.asked())), ("missing", "missing", 2))

    def test_a_clock_that_went_back_does_not_keep_an_old_no(self):
        self.answers(get={"state": "locked"})
        self.vault.state("stripe")
        self.parts.now.pass_(-86400)
        self.answers(get={"state": "missing"})
        self.assertEqual(self.vault.state("stripe"), "missing")

    def test_an_app_that_does_not_answer_holds_one_look_and_not_every_one(self):
        self.answers(get=Problem("Racky did not answer in time. Try again.", 504))
        self.assertEqual([self.vault.state(name) for name in ("stripe", "slack", "stripe")], ["locked"] * 3)
        self.assertEqual(len(self.asked()), 1)
        self.assertLessEqual(self.parts.bridge.ask.call_args.kwargs["wait"], 2)

    def test_without_an_app_it_asks_nobody_and_knows_as_soon_as_one_is_here(self):
        self.parts.bridge.on = False
        self.assertEqual(self.vault.state("stripe"), "locked")
        self.parts.bridge.ask.assert_not_called()
        self.parts.bridge.on = True
        self.answers(get={"value": SECRET})
        self.assertEqual(self.vault.state("stripe"), "ok")

    def test_only_unlock_may_ask_the_person(self):
        self.answers(get={"state": "locked"}, unlock={"state": "ok"})
        self.assertEqual(self.vault.state("stripe"), "locked")
        self.assertEqual(self.vault.unlock(), "ok")
        self.parts.watch.changed.assert_called_once_with()
        self.answers(get={"value": SECRET})
        self.assertEqual(self.vault.state("stripe"), "ok", "what it said before the click does not count any more")
        self.answers(unlock={"state": "denied"})
        self.assertEqual(self.vault.unlock(), "denied")

    def test_unlock_without_an_app_says_what_to_do(self):
        self.parts.bridge.on = False
        self.assertRaisesRegex(Problem, words.OPEN_RACKY, self.vault.unlock)


class WriteTests(VaultCase):
    def test_what_was_written_is_what_is_read(self):
        self.answers(get={"value": "old"}, put={"state": "ok"}, delete={"state": "ok"})
        self.assertEqual(self.vault.read("stripe"), "old")
        self.vault.write("stripe", SECRET)
        self.assertEqual((self.vault.read("stripe"), len(self.asked())), (SECRET, 1))
        put, = self.asked("put")
        self.assertEqual((put["name"], put["value"]), ("pipeline:stripe", SECRET))
        self.assertNotIn(SECRET, put["label"])
        self.vault.delete("stripe")
        self.answers(get={"state": "missing"})
        self.assertIsNone(self.vault.read("stripe"))

    def test_a_write_that_did_not_happen_is_never_taken_for_done(self):
        for answer, kind in (({"state": "locked"}, PlaceError), ({"state": "denied"}, PlaceError), (Problem("Racky lost the connection. Try again.", 503), Unavailable)):
            with self.subTest(answer):
                self.answers(get={"value": "old"}, put=answer)
                self.vault.read("stripe")
                with self.assertRaises(PlaceError) as no:
                    self.vault.write("stripe", SECRET)
                self.assertIs(type(no.exception), kind)
                self.assertEqual(self.vault.read("stripe"), "old")

    def test_a_slow_read_does_not_bring_back_what_was_replaced(self):
        reading, free = threading.Event(), threading.Event()
        self.answers(get=lambda args: (reading.set(), free.wait(5), {"value": "old"})[-1], put={"state": "ok"})
        threads, _ = self.threads(lambda: self.vault.read("stripe"))
        reading.wait(5)
        self.vault.write("stripe", SECRET)
        free.set()
        threads[0].join(5)
        self.assertEqual(self.vault.read("stripe"), SECRET)

    def test_two_writes_go_one_after_the_other_and_the_last_one_stays(self):
        kept, writing, free = [], threading.Event(), threading.Event()

        def put(args):
            if not kept:
                writing.set()
                free.wait(5)
            kept.append(args["value"])
            return {"state": "ok"}
        self.answers(put=put)
        first, _ = self.threads(lambda: self.vault.write("slack", "first"))
        writing.wait(5)
        second, _ = self.threads(lambda: self.vault.write("slack", "second"))
        second[0].join(0.05)
        self.assertEqual(kept, [])
        free.set()
        for thread in first + second:
            thread.join(5)
        self.assertEqual((kept, self.vault.read("slack")), (["first", "second"], "second"))

    def test_the_size_has_a_limit_and_the_text_is_not_told(self):
        self.answers(put={"state": "ok"})
        self.vault.write("big", "x" * MOST)
        with self.assertRaises(PlaceError) as no:
            self.vault.write("stripe", "é" * (MOST // 2) + SECRET)
        self.assertNotIn(SECRET, str(no.exception))
        self.assertEqual(len(self.asked("put")), 1)

    def test_a_secret_is_in_no_error_and_no_log(self):
        with self.assertNoLogs(level=logging.DEBUG):
            self.answers(get={"value": SECRET}, put=Problem("no", 409), delete={"state": "denied"})
            self.vault.read("slack")
            for work in (lambda: self.vault.write("stripe", SECRET), lambda: self.vault.write("stripe", SECRET + "\ud800"), lambda: self.vault.delete("slack")):
                try:
                    work()
                    self.fail("it should refuse")
                except PlaceError:
                    self.assertNotIn(SECRET, traceback.format_exc())
        self.assertNotIn(SECRET, repr(vars(self.vault)["_asking"]))


class FileTests(unittest.TestCase):
    def setUp(self):
        self.parts = house(self, vault=Vault, dev=Dev(control=True))
        self.vault, self.file = self.parts.vault, self.parts.home / "vault.json"

    def test_in_development_without_an_app_it_is_a_file_only_the_person_reads(self):
        self.assertEqual((self.vault.read("stripe"), self.vault.state("stripe"), self.vault.unlock()), (None, "missing", "ok"))
        self.vault.write("stripe", SECRET)
        self.vault.write("slack", "x")
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual([one for one in os.listdir(self.parts.home) if "vault" in one], ["vault.json"])
        self.vault.delete("slack")
        again = Vault(self.parts)
        self.assertEqual((again.read("stripe"), again.read("slack"), again.state("stripe")), (SECRET, None, "ok"))
        self.parts.bridge.ask.assert_not_called()

    def test_many_writers_lose_nothing(self):
        threads = [threading.Thread(target=self.vault.write, args=(f"app-{n}", str(n))) for n in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        again = Vault(self.parts)
        self.assertEqual([again.read(f"app-{n}") for n in range(16)], [str(n) for n in range(16)])

    def test_a_damaged_file_is_said_without_what_is_in_it(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text('{"stripe": "' + SECRET)
        for work in (lambda: self.vault.read("stripe"), lambda: self.vault.write("slack", "x")):
            try:
                work()
                self.fail("it should refuse")
            except PlaceError as no:
                self.assertIn("vault.json cannot be read", str(no))
                self.assertNotIn(SECRET, traceback.format_exc())
        self.assertEqual(self.vault.state("stripe"), "locked")

    def test_with_an_app_the_keychain_is_used(self):
        self.parts.bridge.on = True
        self.parts.bridge.ask.side_effect = app(**{"vault.put": {"state": "ok"}})
        self.vault.write("stripe", SECRET)
        self.assertFalse(self.file.exists())


class RealTests(unittest.TestCase):
    def test_the_whole_way_to_an_app_and_back(self):
        from tests.test_control_bridge import serve
        parts = house(self, bridge=Bridge, vault=Vault)
        app = serve(self, parts.bridge)
        app.keychain, app.vault["pipeline:stripe"] = "locked", SECRET
        self.assertEqual(parts.vault.state("stripe"), "locked")
        with self.assertRaises(PlaceError):
            parts.vault.write("slack", "x")
        self.assertEqual(parts.vault.unlock(), "ok")
        self.assertEqual((parts.vault.read("stripe"), parts.vault.read("slack")), (SECRET, None))
        parts.vault.write("slack", "it's \"quoted\"\n\u2028é")
        self.assertEqual(app.vault["pipeline:slack"], "it's \"quoted\"\n\u2028é")


if __name__ == "__main__":
    unittest.main()
