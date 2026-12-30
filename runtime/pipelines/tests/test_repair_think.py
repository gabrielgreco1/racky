"""O pensador sozinho (`racky/repair/think.py`): o que o modelo pode pedir, e o que acontece quando ele para, é cortado ou responde pela metade."""

from __future__ import annotations

import json
import unittest
from typing import Any

from racky.places import package
from racky.places.repair import THINK, Drawer
from racky.repair import box, case, think
from tests.memory_place import memory_place
from tests.test_repair_model import Model, refused, tool

STEP = "pipeline/steps/clean.py"
PACKAGE = {"pipeline/pipeline.json": b"{}", STEP: b"def clean(row, ctx):\n    return row\n", "pipeline/long.txt": b"line of text\n" * 5000, "racky/engine/core.py": b"x"}


class Thinks(unittest.TestCase):
    def setUp(self) -> None:
        self.place = memory_place("aws")
        about = case.Case({"node": "clean", "title": "It broke", "text": "x"}, usd=2.0)
        whole = {**PACKAGE, box.GUIDE: b"Repair it.", box.PAST: json.dumps(case._plain(about)).encode(), "evidence/error.md": b"It broke."}
        self.place.files.put(box.key("in", "r1"), package.pack(whole))
        self.verdicts: list[dict[str, Any]] = []

    def think(self, script: Any, **job: Any) -> tuple[dict[str, Any], Model]:
        """Roda até o fim. Cada tentativa recebe o próximo de `verdicts` enquanto ele dorme."""
        model = Model(self, "vertex", script)

        def sleep(seconds: float) -> None:
            self.place.clock.at += seconds
            for number in range(1, 7):
                if self.verdicts and self.place.files.get(box.key("tried", "r1", number)) and self.place.files.get(box.key("verdict", "r1", number)) is None:
                    self.place.files.put(box.key("verdict", "r1", number), json.dumps(self.verdicts.pop(0)).encode())
        think.run(Drawer(self.place.files, THINK), model.endpoint, {"repair": "r1", "round": 1, "usd": 2.0, **job}, clock=self.place.clock, sleep=sleep)
        return json.loads(self.place.files.get(box.key("done", "r1")) or b"null"), model

    def heard(self, model: Model) -> list[Any]:
        return [block.get("content", block.get("text")) for asked in model.asked[1:] for block in asked["messages"][-1]["content"]]

    def test_only_what_changed_goes_out(self):
        self.verdicts = [{"ok": False, "says": "No.", "report": "Look at the word."}, {"ok": True}]
        done, model = self.think([tool("replace", path=STEP, old="return row", new="return {**row}"), tool("test", says="First."),
                                  tool("write", path="pipeline/steps/more.py", content="X = 1\n"), tool("test", says="It works now.")])
        self.assertEqual((done["state"], done["says"], done["rounds"]), ("tried", "It works now.", 2))
        self.assertEqual(done["tokens"], {"in": 400, "out": 800, "cache_write": 4000, "cache_read": 12000})
        changed, says = box.tried(self.place.files.get(box.key("tried", "r1", 2)) or b"")
        self.assertEqual((changed, says), ({STEP: b"def clean(row, ctx):\n    return {**row}\n", "pipeline/steps/more.py": b"X = 1\n"}, "It works now."))
        self.assertIn("Look at the word.\n\nThis was test 1 of 6.", self.heard(model))

    def test_the_tools(self):
        done, model = self.think([[tool("read", path="pipeline/long.txt"), tool("read", path="pipeline/long.txt", line=4999), tool("search", text="RETURN"), tool("search", text="line"),
                                   tool("search", text=" "), tool("list", folder="racky"), tool("read", path="pipeline/none.py"), tool("read", path="racky/engine/core.py"),
                                   tool("replace", path=STEP, old="row", new="x"), tool("replace", path=STEP, old="", new="x"), tool("read"), tool("read", path=3),
                                   tool("read", path=STEP, line=True), tool("read", path=STEP, more=1), tool("_text", path=STEP), tool("write", path=STEP, content="x" * 210_000),
                                   tool("test", says="x")], tool("give_up", why="Enough.")])
        said = self.heard(model)
        self.assertLess(len(said[0]), think.PAGE + 100)
        self.assertRegex(said[0], r"35,000 more characters. Go on with line 2308")
        self.assertEqual(said[1], "line of text\n" * 2)
        self.assertEqual(said[2], f"{STEP}:2: return row")
        self.assertIn("There is more", said[3])
        for text, why in zip(said[4:], ("Say what to find", "The folders here are", "There is no", "Only files in", "is there 2 times", "Say which text", "needs path", "needs path",
                                        "needs path", "needs path", "The tools here are", "larger than 200 KB", "Nothing changed")):
            self.assertIn(why, text)
        self.assertEqual((done["state"], done["says"]), ("gave_up", "Enough."))
        self.assertIsNone(self.place.files.get(box.key("tried", "r1", 1)))

    def test_a_cut_answer_does_nothing(self):
        done, model = self.think([[tool("write", path=STEP, content="def cl"), {"stop": "max_tokens"}], tool("test", says="x"), tool("give_up", why="No.")])
        self.assertIn("cut in the middle, so this was not done", self.heard(model)[0])
        self.assertIn("Nothing changed", self.heard(model)[1])

    def test_it_stops_by_itself(self):
        for script, says in ((["Hm."] * 5, "Claude stopped before the repair was ready."), ([[{"type": "text", "text": "No."}, {"stop": "refusal"}]], "Claude did not want to work on this one."),
                             ([[{"type": "text", "text": "x"}, {"stop": "model_context_window_exceeded"}]], "This repair is too big for Claude to read at once."),
                             ([refused(401, "authentication_error", "bad")], "Your cloud did not let the repair use Claude (401). bad")):
            with self.subTest(says):
                self.setUp()
                self.assertEqual(self.think(script)[0]["says"], says)

    def test_six_tests_and_no_more(self):
        self.verdicts = [{"ok": False, "says": "Still wrong.", "report": "Still wrong."}] * 9
        change = [[tool("write", path=STEP, content=f"X = {n}\n"), tool("test", says="x")] for n in range(9)]
        done, model = self.think(change)
        self.assertEqual((done["state"], done["rounds"], len(model.asked)), ("gave_up", 6, 6))
        self.assertEqual(done["says"], "Claude stopped after 6 tries. The last problem: Still wrong.")

    def test_no_other_code_would_pass(self):
        self.verdicts = [{"ok": False, "over": True, "says": "Racky has no answer to try it with.", "report": "x"}]
        done, model = self.think([[tool("write", path=STEP, content="X = 1\n"), tool("test", says="x")], tool("read", path=STEP)])
        self.assertEqual((done["says"], len(model.asked)), ("Racky has no answer to try it with.", 1))

    def test_a_verdict_that_never_comes(self):
        done, _ = self.think([[tool("write", path=STEP, content="X = 1\n"), tool("test", says="x")]], seconds=300)
        self.assertEqual((done["state"], done["says"]), ("gave_up", "The repair was not ready in time."))

    def test_the_same_job_twice_pays_once(self):
        first, _ = self.think([tool("give_up", why="No.")])
        again, model = self.think([tool("give_up", why="Again.")])
        self.assertEqual((again, model.asked), (first, []))

    def test_a_case_that_cannot_be_read(self):
        self.place.files.put(box.key("in", "r1"), b"not a zip")
        done, model = self.think([])
        self.assertEqual((done["state"], done["usd"], model.asked), ("gave_up", 0, []))
