"""Os contratos neste Mac, com SQLite e pasta de verdade: o que todo lugar promete, e o que só este disco complica."""

from __future__ import annotations

import contextlib
import fcntl
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

from racky.places import mac
from racky.places.mac import ports
from racky.ports import ABSENT, Conflict, Files, Message, PlaceError, Queue, Secrets, State, Unavailable
from tests.ports_contract import PortsContract

ROOT = Path(__file__).resolve().parents[1]


class OnDisk(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="Application Support ")).resolve()
        self.addCleanup(shutil.rmtree, self.home)
        self.later = 0.0
        self.here = mac.place("hotel-prices", self.home, ports.FileVault(self.home / "vault"), now=lambda: time.time() + self.later)
        self.addCleanup(mac.close, self.here)
        self.folder = self.home / "pipelines" / "hotel-prices"
        self.files, self.state, self.queue = self.here.files, self.here.state, self.here.queue


class Contract(OnDisk, PortsContract):
    def place(self):
        return self.here

    def wait(self, seconds):
        self.later += seconds

    def test_is_a_place(self):
        for port, kind in ((self.files, Files), (self.state, State), (self.queue, Queue), (self.here.secrets, Secrets)):
            self.assertIsInstance(port, kind)


class Layout(OnDisk):
    def test_only_the_person_opens_the_data(self):
        self.files.put("raw/shopify/1.json", b"{}")
        self.here.secrets.put("shopify-main", {"token": "fake"})
        for name, mode in {"pipelines": 0o700, "pipelines/hotel-prices": 0o700, "vault": 0o600}.items():
            self.assertEqual((self.home / name).stat().st_mode & 0o777, mode, name)
        self.assertLessEqual({"state.sqlite3", "files"}, set(os.listdir(self.folder)))

    def test_a_name_never_leaves_the_folder(self):
        for name in ("", "..", ".hidden", "a/b", "/etc"):
            with self.subTest(name), self.assertRaises(ValueError):
                mac.folder_of(name, self.home)

    def test_what_was_saved_is_there_in_the_next_start(self):
        self.state.put("meta", "code", {"version": "v1"})
        self.queue.send([{"n": 1}])
        mac.close(self.here)
        again = mac.place("hotel-prices", self.home, ports.FileVault(self.home / "vault"))
        self.assertEqual((again.state.get("meta", "code").data, again.queue.receive(5, 30)[0].body), ({"version": "v1"}, {"n": 1}))
        self.here = again
        self.addCleanup(mac.close, again)


class OddKeys(OnDisk):
    KEYS = ("a", "a/b", "a/b.json", "A/b.json", "raw/Shopify/Evt_1.json", "raw/shopify/evt_1.json", "raw/shopify/EVT_1.json",
            "x/../../y", "x/./y", "x//y", "end/", ".hidden", "x/.DS_Store", "%temp", "%temp/x", "https://x.com/a?b=c&d", "a b/and\nline",
            unicodedata.normalize("NFC", "ção.txt"), unicodedata.normalize("NFD", "ção.txt"), "n" * 200 + "/x")

    def test_every_key_comes_back_exactly(self):
        """Para o disco do Mac `Ab` e `aB` são o mesmo nome, e `ç` escrito das duas formas também; nele `a` não pode ser arquivo e pasta."""
        for key in self.KEYS:
            self.files.put(key, key.encode())
        self.assertEqual([one.key for one in self.files.list("")], sorted(self.KEYS))
        for key in self.KEYS:
            with self.subTest(key):
                self.assertEqual(self.files.get(key), key.encode())
                self.assertIn(key, [one.key for one in self.files.list(key)])
        self.assertEqual(sorted(os.listdir(self.home)), ["pipelines"])
        self.assertEqual(sorted(self.home.rglob("y*")), sorted(self.folder.joinpath("files").rglob("y*")))
        self.files.delete(self.KEYS)
        self.assertEqual(self.files.list(""), [])

    def test_pages_of_a_list_follow_the_key(self):
        keys = sorted(self.KEYS)
        for key in keys:
            self.files.put(key, b"")
        got, after = [], ""
        while page := self.files.list("", after=after, limit=3):
            got += [one.key for one in page]
            after = got[-1]
        self.assertEqual(got, keys)

    def test_what_the_finder_leaves_is_not_ours(self):
        self.files.put("raw/1.json", b"{}")
        (self.folder / "files" / "raw" / ".DS_Store").write_bytes(b"x")
        self.assertEqual([one.key for one in self.files.list("raw/")], ["raw/1.json"])


class WhenTheDiskFails(OnDisk):
    def test_a_file_is_whole_or_is_not_there(self):
        self.files.put("raw/1.json", b"old")
        full = OSError(28, "No space left on device")
        with mock.patch.object(ports.os, "fsync", side_effect=full), self.assertRaises(PlaceError) as caught:
            self.files.put("raw/1.json", b"new")
        self.assertEqual(str(caught.exception), "This Mac could not use the files of this pipeline: No space left on device.")
        self.assertEqual((self.files.get("raw/1.json"), os.listdir(self.folder / "files" / "%temp")), (b"old", []))

    def test_what_a_death_in_the_middle_of_a_write_leaves(self):
        (self.folder / "files" / "%temp" / "half").write_bytes(b"x")
        self.assertEqual(self.files.list(""), [])
        self.files.clear_leftovers()
        self.assertEqual(os.listdir(self.folder / "files" / "%temp"), [])

    def test_folders_left_empty_leave_in_the_next_start(self):
        for key in ("runs/1/shop/1-0001.jsonl", "runs/2/shop/1-0001.jsonl", "raw/shop/1.json"):
            self.files.put(key, b"x")
        self.files.delete(["runs/1/shop/1-0001.jsonl", "raw/shop/1.json"])
        self.files.clear_leftovers()
        folders = sorted(str(path.relative_to(self.folder / "files")) for path in (self.folder / "files").rglob("*") if path.is_dir())
        self.assertEqual(folders, ["%temp", "runs", "runs/2", "runs/2/shop"])
        self.files.delete(["runs/2/shop/1-0001.jsonl"])
        self.files.clear_leftovers()
        self.files.put("raw/shop/2.json", b"x")
        self.assertEqual([one.key for one in self.files.list("")], ["raw/shop/2.json"])

    def test_a_full_disk_saves_nothing_by_halves(self):
        self.state.put("a", "1", {"n": 1})
        pages, = self.state.database.read("PRAGMA page_count")[0]
        self.state.database.read(f"PRAGMA max_page_count={pages}")
        with self.assertRaises(PlaceError) as caught:
            self.queue.send([{"n": 1}, {"big": "x" * 100_000}])
        self.assertEqual(str(caught.exception), "This Mac could not use the data of this pipeline: database or disk is full.")
        self.assertEqual((self.queue.depth().waiting, self.state.get("a", "1").data), (0, {"n": 1}))
        self.state.database.read("PRAGMA max_page_count=1000000")
        self.queue.send([{"n": 1}])
        self.assertEqual(self.queue.depth().waiting, 1)

    def test_a_file_that_is_not_a_database(self):
        (self.home / "bad").write_bytes(b"this is not SQLite" * 100)
        with self.assertRaises(PlaceError) as caught:
            ports.Database(self.home / "bad")
        self.assertIn("file is not a database", str(caught.exception))

    def test_another_program_holding_the_file_is_worth_another_try(self):
        other = sqlite3.connect(self.folder / "state.sqlite3", isolation_level=None)
        with contextlib.closing(other):
            other.execute("BEGIN IMMEDIATE")
            self.state.database.read("PRAGMA busy_timeout=20")
            with self.assertRaises(Unavailable):
                self.state.put("a", "1", {})
            other.execute("ROLLBACK")
        self.state.put("a", "1", {})


class WritesThatShareTheDisk(OnDisk):
    def test_a_commit_reaches_the_disk(self):
        database = self.state.database
        self.assertEqual([database.read(f"PRAGMA {name}")[0][0] for name in ("journal_mode", "synchronous", "fullfsync")], ["wal", 2, 1])

    def together(self, *writes) -> list:
        """As gravações entram na mesma transação: esperam a vez enquanto o banco está ocupado."""
        database, results = self.state.database, [None] * len(writes)

        def do(at):
            try:
                results[at] = writes[at]()
            except Exception as error:
                results[at] = error
        with database._thread:
            threads = []
            for at in range(len(writes)):
                threads.append(threading.Thread(target=do, args=(at,)))
                threads[-1].start()
                while len(database._waiting) < at + 1:
                    time.sleep(0.001)
        [thread.join() for thread in threads]
        return results

    def test_one_trip_to_the_disk_and_one_that_loses_does_not_take_the_others(self):
        self.state.put("a", "taken", {"n": 0})
        asked: list[str] = []
        self.state.database._db.set_trace_callback(asked.append)
        first, lost, last = self.together(lambda: self.state.put("a", "1", {"n": 1}, expect=ABSENT),
                                          lambda: self.state.put("a", "taken", {"n": 2}, expect=ABSENT),
                                          lambda: self.state.add("a", "sum", {"n": 3}))
        self.assertEqual(asked.count("COMMIT"), 1)
        self.assertEqual((self.state.get("a", "1").version, type(lost), last), (first, Conflict, {"n": 3}))
        self.assertEqual({doc.key: doc.data["n"] for doc in self.state.list("a")}, {"1": 1, "taken": 0, "sum": 3})

    def test_one_that_fails_in_the_middle_leaves_nothing_of_its_own(self):
        def halfway(db):
            db.execute("INSERT INTO messages(due, body) VALUES(0, '{}')")
            raise ValueError("halfway")
        failed, other = self.together(lambda: self.state.database.write(halfway), lambda: self.state.add("a", "sum", {"n": 3}))
        self.assertEqual((str(failed), other, self.queue.depth().waiting), ("halfway", {"n": 3}, 0))

    def test_one_writer_at_a_time_in_the_whole_mac(self):
        """Com o SQLite do macOS, dois que gravam no mesmo instante podem estragar o arquivo. A trava vale entre programas."""
        done = threading.Event()
        with (self.folder / "state.sqlite3.turn").open("ab") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            writer = threading.Thread(target=lambda: (self.state.put("a", "1", {}), done.set()))
            writer.start()
            self.assertFalse(done.wait(0.1))
        self.assertTrue(done.wait(5))
        writer.join()

    def test_when_the_commit_fails_each_one_hears_about_its_own(self):
        """A que não cabe derruba a transação inteira. As outras tentam de novo, sozinhas, e cabem."""
        self.state.put("a", "1", {"n": 1})
        pages, = self.state.database.read("PRAGMA page_count")[0]
        self.state.database.read(f"PRAGMA max_page_count={pages}")
        small, big, other = self.together(lambda: self.state.put("a", "1", {"n": 2}),
                                          lambda: self.state.put("a", "2", {"n": "x" * 200_000}),
                                          lambda: self.state.add("a", "3", {"n": 1}))
        self.assertIsInstance(big, PlaceError)
        self.assertEqual((self.state.get("a", "1").data, self.state.get("a", "2"), other), ({"n": 2}, None, {"n": 1}))
        self.assertEqual(self.state.get("a", "1").version, small)

    def test_two_programs_at_the_same_time(self):
        program = ("import sys; from pathlib import Path; from racky.places.mac.ports import Database, State\n"
                   "database = Database(Path(sys.argv[1]))\n"
                   "for n in range(60): State(database).add('count', 'total', {'n': 1})\n"
                   "database.close()")
        others = [subprocess.Popen([sys.executable, "-B", "-c", program, str(self.folder / "state.sqlite3")], cwd=ROOT) for _ in range(3)]
        for _ in range(60):
            self.state.add("count", "total", {"n": 1})
        self.assertEqual([other.wait(30) for other in others], [0, 0, 0])
        self.assertEqual(self.state.get("count", "total").data, {"n": 240})
        self.assertEqual(self.state.database.read("PRAGMA integrity_check"), [("ok",)])


class WhoHoldsAMessage(OnDisk):
    def test_a_late_answer_changes_nothing(self):
        self.queue.send([{"n": 1}])
        late, = self.queue.receive(1, 10)
        self.later += 11
        mine, = self.queue.receive(1, 10)
        self.queue.ack(late)
        self.queue.retry(late, 0)
        self.assertEqual((self.queue.receive(1, 10), self.queue.depth().working), ([], 1))
        self.queue.ack(mine)
        self.assertEqual(self.queue.depth().working, 0)

    def test_a_mac_that_slept_does_not_take_its_own_message_again(self):
        self.queue.send([{"n": 1}, {"n": 2}])
        working, = self.queue.receive(1, 10)
        self.later += 8 * 3600
        got = self.queue.receive(5, 10, keep=[working])
        self.assertEqual([message.body["n"] for message in got], [2])
        self.later += 9
        self.assertEqual(self.queue.receive(5, 10), [], "the lease of both began when the Mac woke up")

    def test_the_messages_of_who_died_come_back_at_once(self):
        self.queue.send([{"n": 1}, {"n": 2}])
        self.queue.receive(2, 900)
        self.assertEqual(self.queue.recover(), 2)
        self.assertEqual([(m.body["n"], m.deliveries) for m in self.queue.receive(5, 900)], [(1, 2), (2, 2)])

    def test_a_message_that_always_kills_who_takes_it(self):
        """Só morte conta. `retry` é o motor decidindo esperar, e ele tem a própria conta de tentativas."""
        self.queue.send([{"n": 1}])
        for _ in range(8):
            self.queue.retry(self.queue.receive(1, 900)[0], 0)
        for _ in range(20):
            self.assertEqual(len(self.queue.receive(1, 900)), 1)
            self.queue.recover()
        self.assertEqual((self.queue.receive(1, 900), self.queue.depth().dead), ([], 1))
        self.assertEqual([(m.body, m.deliveries) for m in self.queue.dead(10)], [({"n": 1}, 28)])
        self.assertEqual((self.queue.redrive(10), self.queue.redrive(10)), (1, 0))
        self.assertEqual(self.queue.receive(1, 900)[0].deliveries, 1)

    def test_the_request_of_a_job_never_was_in_the_queue(self):
        self.queue.send([{"n": 1}])
        for answer in (self.queue.ack, lambda message: self.queue.retry(message, 5)):
            answer(Message("", {"n": 1}))
        self.assertEqual((self.queue.depth().waiting, self.queue.pause(60)), (1, 0))

    def test_the_first_due_goes_first(self):
        self.queue.send([{"n": 3}], delay=5)
        self.queue.send([{"n": 1}, {"n": 2}])
        self.later += 10
        self.assertEqual([message.body["n"] for message in self.queue.receive(5, 10)], [1, 2, 3])

    def test_a_mac_whose_date_was_ahead_and_came_back(self):
        self.later += 365 * 86400
        self.queue.send([{"n": 1}], delay=20)
        self.later -= 365 * 86400
        self.queue.send([{"n": 2}], delay=3600)
        self.assertEqual([message.body for message in self.queue.receive(5, 10)], [{"n": 1}])

    def test_who_waits_knows_when_to_look_again(self):
        self.assertEqual(self.queue.pause(60), 60)
        self.queue.news.clear()
        self.queue.send([{"n": 1}], delay=20)
        self.assertTrue(self.queue.news.is_set())
        self.assertAlmostEqual(self.queue.pause(60), 20, delta=1)
        self.assertEqual(self.queue.pause(5), 5)
        self.later += 30
        self.assertEqual(self.queue.pause(60), 0)
        message, = self.queue.receive(1, 10)
        self.queue.news.clear()
        self.queue.retry(message, 7)
        self.assertTrue(self.queue.news.is_set())
        self.assertAlmostEqual(self.queue.pause(60), 7, delta=1)


class WhoRenewsASignIn(OnDisk):
    """Um token que se troca a cada uso: dois que trocam juntos encerram o login da pessoa."""

    def other(self):
        """Outro pipeline deste Mac, com a mesma conexão."""
        place = mac.place("customer-360", self.home, ports.FileVault(self.home / "vault"))
        self.addCleanup(mac.close, place)
        return place.secrets

    def test_one_at_a_time_among_all_the_pipelines(self):
        with self.here.secrets.turn("slack-main") as mine, self.other().turn("slack-main") as late, self.other().turn("stripe") as another:
            self.assertEqual((mine, late, another), (True, False, True))
        with self.other().turn("slack-main") as mine:
            self.assertTrue(mine, "who had the turn gave it back")
        self.assertEqual((self.home / "pipelines" / "locks").stat().st_mode & 0o777, 0o700)

    def test_an_error_gives_the_turn_back(self):
        for error in (ValueError("a bug"), BlockingIOError("the network")):
            with self.assertRaises(type(error)), self.here.secrets.turn("slack-main"):
                raise error
        with self.other().turn("slack-main") as mine:
            self.assertTrue(mine)

    def test_another_program_and_one_that_was_killed(self):
        program = ("import sys, time; from pathlib import Path; from racky.places.mac.ports import Secrets\n"
                   "with Secrets(None, Path(sys.argv[1])).turn('slack-main') as mine: print(mine, flush=True); time.sleep(60)")
        with subprocess.Popen([sys.executable, "-B", "-c", program, str(self.home / "pipelines" / "locks")], cwd=ROOT,
                              stdout=subprocess.PIPE, text=True) as other:
            try:
                self.assertEqual(other.stdout.readline(), "True\n")
                with self.here.secrets.turn("slack-main") as mine:
                    self.assertFalse(mine)
            finally:
                other.kill()
        with self.here.secrets.turn("slack-main") as mine:
            self.assertTrue(mine)


if __name__ == "__main__":
    unittest.main()
