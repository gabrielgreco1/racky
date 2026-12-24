"""O que o serviço guarda: volta igual, sobrevive a uma queda no meio, e nome nenhum sai da pasta."""
import json
import os
import stat
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

from racky.control.server import Problem
from racky.control.store import Change, Link, Planned, Repair, Store, Version, save
from racky.places.base import Account, Deployment, Item, Plan

ACCOUNT = Account("aws", "123456789012", "acme-data", "ana", "us-east-1", "acme")
PLAN = Plan("aws", "daily-orders", ACCOUNT, "us-east-1", "abc123abc123", (Item("aws_lambda", "Lambda", "racky-run", "Runs the 4 steps", public=True), Item("aws_s3", "S3", "racky-files", "Rows", "keep", keeps=True)),
            "Under US$ 1 a month", ("One warning",), files={"pipeline.yaml": "a: 1"}, facts={"stack": "racky"}, code="f" * 64)


class StoreCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clock = [1000.0]
        self.store = Store(Path(folder.name) / "pipelines", now=lambda: self.clock[0])
        self.shelf = self.store.add("daily-orders", Link("/work/daily-orders", asked="Every order from the shop"))


class KeptTests(StoreCase):
    def test_everything_comes_back_equal(self):
        again = Store(self.store.root).of("daily-orders")
        self.assertEqual((again.link.asked, again.link.created, again.link.agent), ("Every order from the shop", 1000.0, "claude"))
        self.assertIsNone(again.deployment)
        made = Deployment("aws", "daily-orders", ACCOUNT, "us-east-1", "abc", 5.0, "https://x.example", {"bucket": "b"}, "creating", ({"kind": "aws_s3", "name": "b", "state": "made"},), "f" * 64)
        self.shelf.deployment = made
        self.assertEqual(again.deployment, made)
        self.shelf.deployment = None
        self.assertIsNone(again.deployment)
        planned = Planned(self.shelf.new_id("p"), PLAN, 5.0, "agent", rows={"racky-run": "doing"}, undoes=("Undoes the fix of Dec 23",), keep_data=True, missing=("shop",))
        change = Change(self.shelf.new_id("c"), "fix", "Fix", "Prices moved", "claude", 5.0, "a" * 64, "b" * 64, "hotels", tested=({"text": "ok", "state": "ok"},), files=({"file": "a.py", "note": "", "lines": []},))
        repair = Repair(self.shelf.new_id("r"), "i-1", "hotels", "codex", 5.0, round=2)
        for thing, read in ((planned, again.plan), (change, again.change), (repair, again.repair)):
            self.shelf.keep(thing)
            self.assertEqual(read(thing.id), thing)
        self.assertEqual(again.plan(planned.id).plan.hash, PLAN.hash, "the hash the person approves must survive the disk")
        self.assertEqual(([p.id for p in again.plans], [c.id for c in again.changes], [r.id for r in again.repairs]), ([planned.id], [change.id], [repair.id]))

    def test_the_newest_comes_first(self):
        ids = []
        for at in (10.0, 9999.0, 1_798_000_000.0):
            self.clock[0] = at
            ids.append(self.shelf.new_id("c"))
            self.shelf.keep(Change(ids[-1], "change", "", "", "claude", at, "", ""))
        self.assertEqual([change.id for change in self.shelf.changes], ids[::-1])

    def test_versions_get_their_number_even_from_many_threads(self):
        threads = [threading.Thread(target=self.shelf.add_version, args=(Version(0, "v", "s", 1.0, "app", "x"),)) for _ in range(20)]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        self.assertEqual([version.number for version in self.shelf.versions], list(range(1, 21)))

    def test_positions_and_choices_add_up(self):
        self.shelf.move("a", 1, 2)
        self.shelf.move("b", 3, 4)
        self.shelf.choose(claude={"a": {"runs": "function", "why": "short"}})
        self.shelf.choose(mine={"a": {"runs": "job", "why": ""}})
        self.assertEqual(self.shelf.positions, {"a": [1, 2], "b": [3, 4]})
        self.assertEqual((self.shelf.choice["claude"]["a"]["runs"], self.shelf.choice["mine"]["a"]["runs"], self.shelf.choice["account"]), ("function", "job", None))


class CrashTests(StoreCase):
    def test_a_line_cut_in_the_middle_loses_only_itself(self):
        self.shelf.log("note", title="one")
        with (self.shelf.folder / "build.jsonl").open("ab") as file:
            file.write(b'{"id": "m-2", "title": "cu')
        self.shelf.log("note", title="three")
        self.assertEqual([line["title"] for line in self.shelf.lines("build.jsonl")], ["one", "three"])

    def test_a_line_break_inside_a_text_is_not_a_new_line(self):
        self.shelf.log("note", title="a\nb\u2028c")
        self.assertEqual([line["title"] for line in self.shelf.lines("build.jsonl")], ["a\nb\u2028c"])

    def test_a_failed_write_keeps_the_old_file_and_no_leftover(self):
        file = self.shelf.folder / "x.json"
        save(file, b"old")
        with unittest.mock.patch("os.replace", side_effect=OSError("disk full")):
            self.assertRaises(OSError, save, file, b"new")
        self.assertEqual((file.read_bytes(), [f.name for f in self.shelf.folder.iterdir() if f.name.startswith(".")]), (b"old", []))

    def test_a_broken_document_counts_as_missing(self):
        (self.shelf.folder / "choice.json").write_text("{")
        self.assertEqual(self.shelf.choice, {"claude": {}, "mine": {}, "account": None})


class SafeTests(StoreCase):
    def test_only_the_person_can_open(self):
        self.shelf.log("note", title="x")
        self.shelf.choose(account={"id": "1"})
        for file in self.shelf.folder.rglob("*"):
            self.assertEqual(stat.S_IMODE(os.stat(file).st_mode) & 0o077, 0, file)
        self.assertEqual(stat.S_IMODE(os.stat(self.shelf.folder).st_mode), 0o700)

    def test_no_name_leaves_the_folder(self):
        for name in ("..", "../x", "a/b", "", "A", "daily-orders/", "daily-orders\n", ".hidden", "x" * 60):
            with self.subTest(name):
                self.assertRaises(Problem, self.store.of, name)
                self.assertRaises(Problem, self.store.add, name, Link("/x"))
        for id in ("../link", "p-../../x", "p-1", "", "p-abc123/..", "p-ABCDEF123"):
            for read in (self.shelf.plan, self.shelf.change, self.shelf.repair):
                self.assertRaises(Problem, read, id)
            self.assertRaises(Problem, self.shelf.pack, "plans", id)

    def test_one_name_one_pipeline(self):
        self.assertRaises(Problem, self.store.add, "daily-orders", Link("/other"))
        self.assertEqual(self.store.names(), ["daily-orders"])
        self.store.forget("daily-orders")
        self.assertEqual((self.store.names(), self.shelf.folder.exists()), ([], False))
        self.assertRaises(Problem, self.store.of, "daily-orders")

    def test_the_file_says_nothing_strange(self):
        self.assertEqual(json.loads((self.shelf.folder / "link.json").read_text())["folder"], "/work/daily-orders")


if __name__ == "__main__":
    unittest.main()
