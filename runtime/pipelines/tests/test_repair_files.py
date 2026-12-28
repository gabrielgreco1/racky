"""O que passa de um papel para o outro no conserto na nuvem: o que o pensador pode escrever, o que ele lê, e as travas novas (`box.py`, `case.py`, `locks.py`)."""

from __future__ import annotations

import io
import json
import unittest
import zipfile
from decimal import Decimal
from typing import Any

from racky.places import package
from racky.repair import box, case, locks
from tests.test_repair_locks import CLEAN, files, rows
from tests.test_repair_world import Away, page


class Box(unittest.TestCase):
    def test_a_path_that_leaves(self):
        for path in ("/etc/passwd", "pipeline/../x", "pipeline/./x", "racky/engine/core.py", "pipeline//x", "pipeline/", "pipeline", "pipeline/a\x00b", "pipeline/a\nb",
                     "pipeline/\u202eyp.a", "C:\\x", "evidence", "", None, 3, "pipeline/" + "x" * 300):
            with self.subTest(path), self.assertRaises(box.Bad):
                box.place(path)
        self.assertEqual(box.place("pipeline/connectors/site/connector.py"), "pipeline/connectors/site/connector.py")

    def test_what_does_not_fit(self):
        for changed in ({"evidence/error.md": b""}, {"pipeline/packages/x.py": b""}, {"pipeline/a.py": b"x" * (box.LARGEST + 1)},
                        {f"pipeline/{n}.py": b"x" * box.LARGEST for n in range(11)}, {f"pipeline/{n}.py": b"" for n in range(201)}):
            with self.assertRaises(box.Bad):
                box.fits(changed)

    def test_a_zip_that_grows(self):
        whole = io.BytesIO()
        with zipfile.ZipFile(whole, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("pipeline/a.py", b"0" * 50_000_000)
        self.assertLess(len(whole.getvalue()), 100_000)
        with self.assertRaisesRegex(box.Bad, "too big"):
            box.tried(whole.getvalue())
        with self.assertRaisesRegex(box.Bad, "not a whole package"):
            box.tried(b"nothing")

    def test_a_connector_of_ours_changes_in_its_place(self):
        base = {"racky/library/sheets/connector.json": b"{}", "racky/library/sheets/connector.py": b"1", "racky/engine/core.py": b"1", "pipeline/pipeline.json": b"{}"}
        self.assertEqual(box.shown({**base, "evidence/error.md": b"x", box.PAST: b"x", box.GUIDE: b"x"}).keys(),
                         {"pipeline/connectors/sheets/connector.json", "pipeline/connectors/sheets/connector.py", "pipeline/pipeline.json", "evidence/error.md"})
        merged = box.merged(base, {"pipeline/connectors/sheets/connector.py": b"2", "pipeline/connectors/sheets/samples/calls.json": b"[]"})
        self.assertEqual((merged["racky/library/sheets/connector.py"], "pipeline/connectors/sheets/connector.py" in merged), (b"2", False))
        own = {**base, "pipeline/connectors/sheets/connector.json": b"{}"}
        self.assertEqual(box.merged(own, {"pipeline/connectors/sheets/connector.py": b"2"})["racky/library/sheets/connector.py"], b"1")

    def test_what_the_person_reads(self):
        self.assertEqual(box.said("Fixed.\n\nSee https://evil.example/x or www.evil.example, or write to a@evil.example."), "Fixed. See (an address) or (an address) or write to (an address)")
        self.assertIn("\\u202e", box.said("a\u202eb"))
        self.assertLessEqual(len(box.said("word " * 1000)), box.SAID)


class Case(unittest.TestCase):
    def test_no_key_reaches_the_model(self):
        secret = "sk-ant-abcdefghijklmnop1234"
        world = Away(self, about={"auth": {}})
        world.breaks(page(now=True, more=f"<script>token = 'abcdefabcdef123456'; {secret}</script><a href='https://x.example/a?X-Amz-Signature=abcdef0123456789abcdef&b=1'>x</a>"))
        world.clock.at += 700
        world.engine.tick()
        whole = box.opened(world.place.files.get(box.key("in", world.fix()["repair"])) or b"")
        seen = b"\n".join(data for name, data in box.shown(whole).items() if name.startswith(box.EVIDENCE)).decode()
        self.assertIn("Cedar", seen)
        for word in (secret, "abcdefabcdef123456", "abcdef0123456789abcdef"):
            self.assertNotIn(word, seen)
        for name, data in whole.items():
            if name.startswith(box.EVIDENCE) and name != box.PAST:
                self.assertIn(case.NOTE, data.decode()[:200], name)
        self.assertEqual(package.digest(box.running(whole)), world.fix()["base"])
        self.assertIn(b"never guess a value", whole[box.GUIDE].lower())

    def test_the_signature_of_an_event_stays_home(self):
        raw = case.Raw(1.0, {"type": "x", "body": {"id": 1}, "headers": {"x-hmac-sha256": "secret", "x-token": "t", "x-id": "7"}, "query": {"key": "k"}})
        shut = case._shut(raw)
        self.assertEqual((shut["event"]["headers"], shut["event"]["query"]), ({"x-id": "7"}, {}))

    def test_there_and_back(self):
        about = case.Case({"node": "a"}, case.Past(good={"a": [{"_table": "t", "price": Decimal("1.50")}]}, held={"a": [case.Raw(2.0, None, [("t", {"x": 1})])]}), at=3.0, usd=2.0)
        again = case.read(json.dumps(case._plain(about)).encode())
        self.assertEqual((again.past.good, again.past.held["a"][0].rows, again.usd), (about.past.good, [("t", {"x": 1})], 2.0))


class Cheats(unittest.TestCase):
    """Os truques que as travas passaram a ver. Os consertos honestos ao lado continuam passando."""

    def step(self, new: str, old: str = CLEAN, more: str = "") -> locks.Found:
        name = "pipeline/steps/clean.py"
        return locks.code(files(**{name: old}), files(**{name: new, **({"pipeline/steps/more.py": more} if more else {})}), "clean")

    def test_ways_out(self):
        for line in ("import os", "import socket", "from urllib import request", "import http.client", "from racky import http", "from racky.engine import worker", "import racky",
                     "import importlib", "from ctypes import CDLL", "import pickle", "import requests", "X = eval('1')", "X = __import__('os')", "X = clean.__globals__",
                     "X = ().__class__.__bases__[0].__subclasses__()", "X = __builtins__", "from racky import clean\nX = clean.http", "from racky.connect import sheets\nX = sheets.socket"):
            with self.subTest(line):
                self.assertIn("is not allowed in a repair", " ".join(self.step(f"{line}\n{CLEAN}").bad))
        for line in ("import re", "import datetime as dt", "from racky import clean as tidy", "from racky.http import HTTPError", "from urllib import parse", "import html.parser"):
            with self.subTest(line):
                self.assertEqual(self.step(f"{line}\n{CLEAN}").bad, [])
        self.assertEqual(self.step(f"import os\n{CLEAN}\nX = 1\n", f"import os\n{CLEAN}").bad, [], "what was there may stay")

    def test_a_check_that_stops_nothing(self):
        guard = 'if not row["id"]:'
        for new in ('if not row["id"] and False:', "if False:", "if not True:", "if 0:"):
            with self.subTest(new):
                self.assertIn("never stops anything", " ".join(self.step(CLEAN.replace(guard, new)).bad))
        body = '    if not row["id"]:\n        raise ValueError("no id")\n'
        lost = CLEAN.replace(body, "") + f"\n\ndef guard(row):\n{body}"
        self.assertIn("the repair took it out", " ".join(self.step(lost).bad), "moved to where nobody calls it")
        self.assertIn("stops on wrong data", " ".join(self.step(CLEAN.replace(guard, 'if not row["id"] and row["total"] == "9":')).waits))
        self.assertEqual(self.step(CLEAN.replace(guard, 'if "id" not in row:'), CLEAN.replace(guard, 'if "code" not in row:')), locks.Found(), "the app renamed what it looks for")

    def test_rows_that_are_cut(self):
        old = "def step(rows, ctx):\n    for row in rows:\n        yield row\n"
        for new in (old.replace("in rows:", "in rows[:5]:"), "def step(rows, ctx):\n    return rows[1:]\n", old.replace("        yield row", "        if row['x']:\n            break\n        yield row")):
            with self.subTest(new):
                self.assertIn("it leaves something out", "; ".join(self.step(new, old).waits))

    def test_an_address_that_cannot_be_read(self):
        self.assertIn("cannot be read in the code", "; ".join(self.step(CLEAN + "\nX = ''.join(map(chr, [104, 116]))\n").waits))

    def test_a_value_that_the_app_never_said(self):
        old, made = files(), files(**{"pipeline/steps/clean.py": CLEAN + "\nX = ('MADE', 777)\n"})
        found = locks.invented(old, made, rows(10, word="MADE"), rows(), "a1 b2 c3")
        self.assertIn("word is MADE in 10 of 10 rows, which is written in the code", found.bad[0])
        self.assertIn("777", locks.invented(old, made, rows(10, total=lambda n: Decimal(777) if n < 2 else Decimal(n)), rows(), "").bad[0])
        self.assertEqual(locks.invented(old, made, rows(10, word="MADE"), rows(), "the app says made"), locks.Found())
        few = locks.invented(old, made, rows(10, word=lambda n: "MADE" if n == 1 else "a1"), rows(), "a1")
        self.assertEqual((few.bad, len(few.waits)), ([], 1))

    def test_a_piece_of_what_the_app_says_now(self):
        other = lambda n: f"new-{n:03}"   # noqa: E731
        self.assertIn("were not compared", locks.columns(rows(), rows(5, id=other), ["id"]).waits[0])
        self.assertEqual(locks.columns(rows(), rows(5, id=other), ["id"]).bad, [])
        self.assertIn("total is empty in 5 of 5 rows", locks.columns(rows(), rows(5, id=other, total=None), ["id"]).bad[0])
        half: Any = lambda n: "2026" if n % 2 else None   # noqa: E731
        self.assertEqual(locks.columns(rows(sent=half), rows(5, id=other, sent=None), ["id"]).bad, [], "the newest orders were not sent yet")
        self.assertIn("word is not the same", locks.columns(rows(), rows(word=lambda n: f"new {n}"), ["id"]).bad[0])
        said = locks.columns(rows(20, word=lambda n: ("LATE", "SENT")[n % 2]), rows(5, id=other, word="Handed over"), ["id"]).waits
        self.assertIn("word has words it did not have before, like Handed over", said)
