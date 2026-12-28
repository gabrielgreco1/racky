"""As travas de um conserto, uma por uma, só com arquivos e linhas na memória."""

from __future__ import annotations

import ast
import datetime as dt
import json
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any

from racky.repair import locks

DESIGN = {"racky": 1, "name": "x", "zone": "UTC", "alerts": {"late": {"from": "table"}}, "nodes": [
    {"id": "shop", "kind": "source", "connector": "shop", "config": {"base": "a"}, "add": {"orders": {"note": {"type": "text"}}}},
    {"id": "clean", "kind": "step", "after": ["shop"], "code": "steps/clean.py"},
    {"id": "looks", "kind": "check", "after": ["clean"], "rules": [{"rule": "above", "field": "total", "value": 0}]},
    {"id": "table", "kind": "destination", "after": ["looks"], "connector": "sqlite", "key": ["id"]}]}
ABOUT = {"app": "shop", "hosts": ["api.example.com"], "auth": {"fields": []}, "gives": {"orders": {"key": ["id"], "fields": {
    "id": {"type": "id", "needed": True}, "total": {"type": "money", "from": "total"}}}}}
CLEAN = '''def clean(row, ctx):
    if not row["id"]:
        raise ValueError("no id")
    return {**row, "total": float(row["total"])}
'''


def files(**changed: Any) -> dict[str, bytes]:
    whole = {"pipeline/pipeline.json": DESIGN, "pipeline/connectors/shop/connector.json": ABOUT,
             "pipeline/connectors/shop/connector.py": "def fetch(ctx):\n    return ctx.http.get('https://api.example.com/v1/orders').json()\n",
             "pipeline/steps/clean.py": CLEAN, "racky/library/sqlite/connector.py": "x = 1\n", "racky/engine/core.py": "y = 1\n", **changed}
    return {file: data if isinstance(data, bytes) else (data if isinstance(data, str) else json.dumps(data)).encode()
            for file, data in whole.items() if data is not None}


def rows(count: int = 10, **columns: Any) -> list[dict[str, Any]]:
    return [{"id": f"order-{n:03}", "total": Decimal(n) + 1, "word": ("a1", "b2", "c3")[n % 3],
             **{name: value(n) if callable(value) else value for name, value in columns.items()}} for n in range(count)]


class Code(unittest.TestCase):
    def found(self, **changed: Any) -> locks.Found:
        """Como o Mac pergunta: o que ninguém conhece espera a pessoa. O lado da nuvem está em `test_repair_uses.py`."""
        return locks.code(files(), files(**changed), "clean", strict=False)

    def step(self, old: str, new: str) -> locks.Found:
        assert old in CLEAN
        return self.found(**{"pipeline/steps/clean.py": CLEAN.replace(old, new)})

    def test_nothing_and_one_file(self):
        self.assertEqual(self.found().bad, ["Nothing changed in code/ yet."])
        self.assertEqual(self.found(**{"racky/engine/core.py": "z = 2\n"}).bad, ["Nothing changed in code/ yet."])
        good = self.step('float(row["total"])', 'float(str(row["total"]).replace(",", "."))')
        self.assertEqual((good.bad, good.waits), ([], []))

    def test_an_error_that_disappears(self):
        for handler in ("except Exception:\n        return {**row, 'total': fix(row)}", "except:\n        pass", "except ValueError:\n        return None",
                        "except ValueError:\n        ctx.log('odd')\n        return row",
                        "except (KeyError, ValueError):\n        row = {}", "except ValueError:\n        return {'total': 0}",
                        "except ValueError:\n        print(row['id'])\n        return row", "except ValueError:\n        note(row)\n        return None",
                        "except ValueError:\n        seen.append(row)"):
            with self.subTest(handler):
                [said] = self.step('    return {**row, "total": float(row["total"])}',
                                   f'    try:\n        return {{**row, "total": float(row["total"])}}\n    {handler}').bad
                self.assertIn("steps/clean.py, line 6: this catches the error and goes on without the data", said)
        for handler in ("except ValueError:\n        return {**row, 'total': float(row['amount'])}",
                        "except ValueError as error:\n        raise RuntimeError('odd') from error"):
            with self.subTest(handler):
                self.assertEqual(self.step('    return {**row, "total": float(row["total"])}',
                                           f'    try:\n        return {{**row, "total": float(row["total"])}}\n    {handler}').bad, [])
        self.assertIn("goes on without the data", self.step("def clean",
                                                            "from contextlib import suppress\n\n\ndef quiet():\n    with suppress(ValueError):\n        "
                                                            "pass\n\n\ndef clean").bad[0])

    def test_a_guard_moved_to_another_file_is_not_gone(self):
        guard = '    if not row["id"]:\n        raise ValueError("no id")\n'
        self.assertIn("the repair took it out", self.step(guard, "").bad[0])
        moved = self.found(**{"pipeline/steps/clean.py": "from steps.guard import guard\n\n\n" + CLEAN.replace(guard, "    guard(row)\n"),
                              "pipeline/steps/guard.py": "def guard(row):\n" + guard})
        self.assertEqual(moved.bad, [])
        self.assertTrue(moved.waits)
        self.assertEqual(self.step('"no id"', '"this order has no id"').waits, ["it changes a line that stops on wrong data"])

    def test_a_comment_that_python_runs(self):
        self.assertIn("steps/clean.py is not written in UTF-8", self.found(**{"pipeline/steps/clean.py": "# coding: utf-7\n" + CLEAN + "# better +AAo-import os\n"}).bad[0])

    def test_what_waits_for_the_person(self):
        for new, why in (("getattr(ctx, 'http')", "getattr"), ("ctx.__class__", "__class__"), ("ctx.values['key']", "ctx.values"), ("ctx.now", "the clock"),
                         ("time.monotonic()", "the clock"),
                         ("ctx.http.put('https://api.example.com/v1/orders')", "ctx.http.put"), ("ctx.dial('db', 1)", "ctx.dial"),
                         ("'https://api.example.com/v2/orders'", "another address: https://api.example.com/v2"),
                         ("row.get('total', 5)", "fills in 5"), ("row['total'] or 5", "fills in 5"), ("row['total'] if row['total'] else 5", "fills in 5")):
            with self.subTest(new):
                found = self.step('float(row["total"])', f"float({new})")
                self.assertEqual(found.bad, [])
                self.assertIn(why, "; ".join(found.waits))
        for new in ("sum(row.values())", "row.get('items', [])", "'%d/%m/%Y' if '/' in row['at'] else '%Y'", "row['total'] or ''"):
            with self.subTest(new):
                self.assertEqual(self.step('float(row["total"])', f"float({new})").waits, [])

    def test_every_way_of_writing_a_value_that_the_app_did_not_send(self):
        body = '    return {**row, "total": float(row["total"])}'
        for new, why in (('    row.setdefault("total", 10)\n' + body, "fills in 10"),
                         ('    total = row.get("total")\n    if total is None:\n        total = 10\n    return {**row, "total": total}', "fills in 10"),
                         ('    row["currency"] = "BRL"\n' + body, "fills in 'BRL'"), ('    return {**row, "total": 1.5}', "fills in 1.5"),
                         ('    return {**row, "total": next(iter(row["totals"]), -1)}', "fills in -1"),
                         ('    return {**row, "total": max(row["totals"], default=3)}', "fills in 3"),
                         ('    from decimal import Decimal\n    return {**row, "total": row["total"] or Decimal("10")}', "fills in Decimal('10')")):
            with self.subTest(new):
                found = self.step(body, new)
                self.assertEqual(found.bad, [])
                self.assertIn(why, "; ".join(found.waits))
        asks = "    ctx.http.get('https://api.example.com/v1/orders', params={'limit': 50}, headers={'Accept': 'text/csv'})\n"
        self.assertNotIn("fills", "; ".join(self.step(body, asks + body).waits), "what goes in a request is not a row")

    def test_a_row_that_is_left_out(self):
        body = '    return {**row, "total": float(row["total"])}'
        for new, why in (('    if row["total"] == "":\n        return None\n' + body, "row['total'] == ''"),
                         ('    for one in row["items"]:\n        if not one:\n            continue\n' + body, "not one"),
                         ('    row["items"] = [one for one in row["items"] if one["price"]]\n' + body, "one['price']")):
            with self.subTest(new):
                found = self.step(body, new)
                self.assertEqual(found.bad, [])
                self.assertIn(f"it leaves something out when {why}", "; ".join(found.waits))

    def test_the_sign_in_is_read_from_inside_racky(self):
        for new, why in (("ctx._headers['Authorization']", "_headers"), ("'{0._headers}'.format(ctx)", "{0._headers}"), ("ctx.http._auth", "_auth")):
            with self.subTest(new):
                self.assertIn(f"it reaches inside Racky with {why}", "; ".join(self.step('float(row["total"])', f"float({new})").waits))
        self.assertEqual(self.step("def clean", "class Page:\n    def __init__(self):\n        self._at = None\n\n\ndef clean").waits, [])

    def test_the_files(self):
        for file, data, why in (("pipeline/pipeline.json", b"{", "not valid JSON"), ("pipeline/pipeline.json", None, "is gone"),
                                ("pipeline/steps/clean.py", None, "is gone"), ("pipeline/steps/clean.py", "def (", "line 1: this is not valid Python"),
                                ("pipeline/samples/story.json", {}, "what tests the code"),
                                ("pipeline/connectors/shop/connector.json", b"[]", "not valid JSON"), ("pipeline/requirements.txt", "x", "need a plan"),
                                ("pipeline/steps/clean.py", "x = " + "(" * 5000, "not valid Python")):
            with self.subTest(file=file, why=why):
                self.assertIn(why, " ".join(self.found(**{file: data}).bad))
        self.assertEqual(self.found(**{"pipeline/connectors/shop/samples/calls.json": []}).bad, [])
        self.assertIn("steps/clean.py", locks.code(files(), files(**{"pipeline/steps/clean.py": CLEAN + "\nx = 1\n"}), "shop").waits[0])
        self.assertIn("it changes connectors/sqlite/connector.py", self.found(**{"racky/library/sqlite/connector.py": "x = 2\n"}).waits[0])

    def test_the_design(self):
        def change(edit) -> locks.Found:
            data = json.loads(json.dumps(DESIGN))
            edit(data)
            return self.found(**{"pipeline/pipeline.json": data})
        for edit, why in ((lambda d: d.update(alerts={}), '"alerts" changed'), (lambda d: d.update(limits={"x": 1}), '"limits" changed'),
                          (lambda d: d["nodes"].reverse(), "not the same"),
                          (lambda d: d["nodes"][1].update(when=[{}]), '"when" changed in clean'),
                          (lambda d: d["nodes"][3].update(connection="mine"), '"connection" changed in table'),
                          (lambda d: d["nodes"][0]["add"]["orders"].pop("note"), "the column note of orders is gone"),
                          (lambda d: d["nodes"][1].update(code="steps/other.py"), '"code" changed')):
            with self.subTest(why):
                self.assertIn(why, " ".join(change(edit).bad))
        tighter = change(lambda d: d["nodes"][2]["rules"].append({"rule": "present", "field": "id"}))   # só aperta, mas segura linhas
        self.assertEqual((tighter.bad, "it adds a check to looks" in tighter.waits), ([], True))
        self.assertIn("it changes what the screens say about clean", change(lambda d: d["nodes"][1].update(title="Approved by Ana")).waits)
        moved = change(lambda d: d["nodes"][0]["config"].update(base="b"))
        self.assertEqual((moved.bad, "it changes the settings of shop" in moved.waits), ([], True))

    def test_the_connector(self):
        def change(edit) -> locks.Found:
            data = json.loads(json.dumps(ABOUT))
            edit(data)
            return locks.code(files(), files(**{"pipeline/connectors/shop/connector.json": data}), "shop")
        fields = lambda d: d["gives"]["orders"]["fields"]   # noqa: E731
        for edit, why in ((lambda d: d.pop("auth"), '"auth" changed'), (lambda d: d["gives"].clear(), "the table orders is gone"),
                          (lambda d: fields(d)["total"].update(type="text"), '"type" of orders.total changed'),
                          (lambda d: fields(d).update(more={"type": "text", "needed": True}), 'cannot have "needed"'),
                          (lambda d: d.update(gives=[1]), '"gives" is not valid'), (lambda d: fields(d).update(total=3), "is gone")):
            with self.subTest(why):
                self.assertIn(why, " ".join(change(edit).bad))
        self.assertEqual(change(lambda d: fields(d)["total"].update({"from": "amount", "decimal": ","})), locks.Found())
        self.assertEqual(change(lambda d: d["hosts"].append("b.example.com")).waits, ["it talks to a new address: b.example.com"])
        self.assertEqual(change(lambda d: d.update(title="Stripe")).waits, ["it changes what the screens say about connectors/shop"])


class Reading(unittest.TestCase):
    def bad(self, *given: Any, **more: Any) -> str:
        return " ".join(locks.reading(*given, **more).bad)

    def test_the_same_thing(self):
        self.assertEqual(locks.reading(rows(), rows(), ["id"]), locks.Found())
        self.assertEqual(locks.reading(rows(), [{**row, "more": 1} for row in rows(12)], ["id"]), locks.Found())
        self.assertIn("No row came", self.bad(rows(), [], ["id"]))
        self.assertEqual(locks.reading([], rows(), ["id"]).waits, ["there is no last good run to compare with"])

    def test_rows_that_are_missing(self):
        self.assertEqual(self.bad(rows(20), rows(18), ["id"]), "")
        self.assertEqual(locks.reading(rows(20), rows(18), ["id"], heard="... order-001 ...").waits, [])
        [said] = locks.reading(rows(20), rows(18), ["id"], heard="... order-018 ...").waits
        self.assertIn("1 of the 20 rows of the last good run did not come, like order-018, and the app still has them", said)
        self.assertIn("3 of the 20 rows", self.bad(rows(20), rows(17), ["id"]))
        self.assertIn("3 of the 20 rows", self.bad(rows(20), rows(17), ["id"], heard="... order-018 ..."))
        self.assertIn("does not list them any more", locks.reading(rows(20), rows(17), ["id"], heard="order-001").waits[0])
        self.assertIn("were not compared", locks.reading(rows(20), rows(5), ["id"], whole=False).waits[0])
        self.assertIn("did not come", self.bad(rows(20), rows(5, id=lambda n: f"z{n}"), ["id"], whole=False))
        turnover = [{**row, "id": row["id"] if n % 2 else f"old-{n}"} for n, row in enumerate(rows(20))]    # metade troca toda vez
        self.assertEqual(self.bad(rows(20), rows(12), ["id"], earlier=turnover), "")
        self.assertIn("repeat the same id", self.bad(rows(10), rows(10) * 2, ["id"]))
        nameless = self.bad(rows(20), [*rows(20), *rows(10, id=None)], ["id"])
        self.assertNotIn("repeat the same id", nameless, "a row with no id repeats nothing")

    def test_columns(self):
        self.assertIn("total is empty in 10 of 10 rows", self.bad(rows(), rows(total=None), ["id"]))
        self.assertIn("total is empty in 2 of 10 rows", self.bad(rows(), rows(total=lambda n: None if n < 2 else Decimal(n) + 1), ["id"]))
        self.assertIn("word is not the same", self.bad(rows(), rows(word=lambda n: f"new {n}"), ["id"]))
        self.assertIn("total is not the same as in the last good run in 10 of 10 rows, like 1 that is now 100",
                      self.bad(rows(), rows(total=lambda n: Decimal(n + 1) * 100), ["id"]))
        half = locks.reading(rows(), rows(total=lambda n: Decimal(n) + (1 if n > 4 else 2)), ["id"])
        self.assertEqual((half.bad, len(half.waits)), ([], 1))
        self.assertIn("total is not the same as in the last good run in 5 of 10 rows, like 1 that is now 2", half.waits[0])
        self.assertEqual(locks.reading(rows(), rows(total=lambda n: Decimal(n) + (1 if n > 4 else 2)), ["id"],
                                       earlier=rows(total=lambda n: Decimal(n) + (1 if n < 5 else 3))), locks.Found(), "it changes that much every day")
        [empty] = locks.reading(rows(20), rows(20, total=lambda n: Decimal(n) + 1 if n else None), ["id"]).waits
        self.assertIn("total is empty in 1 of 20 rows. It was in every one in the last good run", empty)
        self.assertEqual(self.bad(rows(), rows(total=lambda n: Decimal(n) + 5), ["id"], earlier=rows(total=lambda n: Decimal(n) + 3)), "")   # muda todo dia
        self.assertIn("word is a1 in every row", self.bad(rows(word=lambda n: ("a1", "b2", "c3")[max(0, n - 7)]), rows(30, word="a1"), ["id"]))
        self.assertTrue(locks.reading(rows(2), rows(2, word="zz"), ["id"]).waits)

    def test_a_time_that_only_moved_ahead(self):
        at = lambda days: lambda n: dt.datetime(2026, 12, 1 + n + days, tzinfo=dt.timezone.utc)   # noqa: E731
        self.assertEqual(self.bad(rows(at=at(0)), rows(at=at(3)), ["id"]), "")
        self.assertIn("at is not the same", self.bad(rows(at=at(3)), rows(at=at(0)), ["id"]))

    def test_rows_that_the_app_did_not_say(self):
        self.assertEqual(locks.told(rows(), json.dumps([row["id"].upper() for row in rows()])), locks.Found())
        self.assertIn("nothing that the app answered", locks.told(rows(), "<html>We are closed</html>").bad[0])

    def test_the_rows_of_the_last_run_in_the_code(self):
        def memory(text: str) -> list[str]:
            return locks.memory(files(), files(**{"pipeline/steps/data.py": text}), rows(), ["id"]).bad
        self.assertTrue(memory(f"ROWS = {[row['id'] for row in rows()]}"))
        self.assertTrue(memory(f"ROWS = {json.dumps(json.dumps([row['id'] for row in rows()]))}"))
        self.assertEqual(memory("FIRST = 'order-'"), [])
        self.assertEqual(memory("SKIP = 'order-001'"), [])


class Steps(unittest.TestCase):
    def test_good_rows_stay_the_same(self):
        self.assertEqual(locks.step(rows(), list(reversed(rows(extra=1))), "table"), locks.Found())
        self.assertIn("1 of 10 rows that were right are different now", locks.step(rows(), rows(total=lambda n: Decimal(n) + (1 if n else 9)), "table").bad[0])
        self.assertIn("2 rows it did not have before", locks.step(rows(), rows(12), "table").bad[0])
        self.assertIn("are not in table any more", locks.step(rows(), rows(8), "table").bad[0])
        self.assertEqual((locks.step(rows(), rows(9), "table").bad, len(locks.step(rows(), rows(9), "table").waits)), ([], 1))

    def held(self, waited: Any, came: Any, code: str = "") -> str:
        return " ".join(locks.held(waited, came, rows(), 1.0, files(**{"pipeline/steps/clean.py": CLEAN + code}), files(), "clean").bad)

    def test_what_was_waiting(self):
        self.assertEqual(self.held(rows(5), rows(5)), "")
        self.assertIn("5 rows were waiting for this, and only 0 came out of clean", self.held(rows(5), []))
        self.assertIn("only 3 came out", self.held(rows(5), rows(3)))
        almost = locks.held(rows(20), rows(19), rows(), 1.0, files(), files(), "clean")
        self.assertEqual((almost.bad, almost.waits), ([], ["1 of the 20 rows that were waiting did not come out of clean"]))
        self.assertIn("total is empty in every row that was waiting", self.held(rows(5), rows(5, total=None)))
        self.assertIn("total is 777, which is written in the code", self.held(rows(5), rows(5, total=Decimal(777)), "\nX = 777\n"))
        self.assertIn("total had 5 different values", self.held(rows(5), rows(5, total=Decimal(777))))
        self.assertEqual(self.held(rows(5, word="Handed over"), rows(5, word="a1"), "\nWORDS = {'Handed over': 'a1'}\n"),
                         "")   # a palavra nova vira uma já conhecida


class Place(unittest.TestCase):
    def test_locks_are_only_sums(self):
        """Servem ao serviço e às nuvens: nada de disco, rede ou da casa do Mac."""
        tree = ast.parse(Path(locks.__file__).read_text("utf-8"))
        names = {one.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                 for one in node.names} | {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertEqual({name for name in names if name.startswith("racky")}, {"racky", "racky.repair", "racky.repair.uses"})
        self.assertEqual(names & {"os", "io", "socket", "subprocess", "urllib", "tempfile", "shutil"}, set())


if __name__ == "__main__":
    unittest.main()
