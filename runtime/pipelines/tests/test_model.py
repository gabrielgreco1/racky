import json
import tempfile
import unittest
from pathlib import Path

from racky import model

SHOP = {"racky": 1, "app": "shop", "title": "Shop", "logo": "shopify", "hosts": ["{shop}.example.com"],
        "receives": {"signature": {"scheme": "shopify"}, "id": "header:x-id"}, "asks": {"every": "15m"},
        "gives": {"orders": {"key": ["order_id"], "fields": {"order_id": {"from": "id", "type": "id"}}}}}
TABLE = {"racky": 1, "app": "table", "title": "Table", "logo": "sqlite", "kind": "database", "writes": {"how": ["merge", "append"]}}


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        for one in (SHOP, TABLE):
            self.write(f"connectors/{one['app']}/connector.json", json.dumps(one))
        self.write("steps/clean.py", "def clean(row, ctx): return row")

    def write(self, name, text):
        file = self.folder / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def draft(self, **changes):
        return {"racky": 1, "name": "customer-360", "place": "aws", "region": "us-east-1", "mode": "live", "nodes": [
            {"id": "shop", "kind": "source", "connector": "shop", "start": {"webhook": True, "every": "6h"}},
            {"id": "clean", "kind": "step", "after": ["shop"], "code": "steps/clean.py"},
            {"id": "customers", "kind": "destination", "after": ["clean"], "connector": "table", "key": ["order_id"]}], **changes}

    def problems(self, data):
        with self.assertRaises(model.Invalid) as caught:
            model.parse(data, self.folder)
        return {p.path: p for p in caught.exception.problems}

    def test_good(self):
        self.write("pipeline.json", json.dumps(self.draft()))
        got = model.load(self.folder)
        self.assertEqual([n.id for n in got.order()], ["shop", "clean", "customers"])
        self.assertEqual(got.node("shop").timing.every, 6 * 3600)
        self.assertEqual((got.node("shop").title, got.node("clean").title), ("Shop", "Clean"))
        self.assertEqual(got.upstream("customers"), {"shop", "clean"})
        self.assertFalse(got.connectors["shop"].ours)

    def test_every_problem_at_once(self):
        draft = self.draft(name="Bad Name", place="moon", extra=1)
        draft["nodes"][1]["after"] = ["nobody"]
        draft["nodes"][1]["code"] = "../../etc/passwd"
        draft["nodes"][2]["how"] = "replace"
        found = self.problems(draft)
        for path in ("name", "place", "extra", "nodes[1].after", "nodes[1].code", "nodes[2].how"):
            self.assertIn(path, found)

    def test_no_webhook_on_the_mac(self):
        draft = self.draft(place="mac")
        del draft["region"]
        self.assertIn("no app can reach it", self.problems(draft)["nodes[0].start.webhook"].message)

    def test_a_circle(self):
        draft = self.draft()
        draft["nodes"][1]["after"] = ["shop", "again"]
        draft["nodes"].append({"id": "again", "kind": "step", "after": ["clean"], "code": "steps/clean.py"})
        self.assertIn("circle", self.problems(draft)["nodes"].message)

    def test_runs_need_a_start(self):
        draft = self.draft(mode="runs")
        del draft["nodes"][0]["start"]
        self.assertIn("schedule", self.problems(draft))
        draft["schedule"] = {"at": "06:00", "zone": "America/Sao_Paulo"}
        self.assertEqual(model.parse(draft, self.folder).schedule.words(), "Every day, 06:00")

    def test_a_broken_connector_says_where(self):
        self.write("connectors/shop/connector.json", json.dumps({**SHOP, "receives": {}, "app": "other"}))
        found = self.problems(self.draft())
        self.assertIn("connectors/shop: receives.signature", found)
        self.assertIn("connectors/shop: app", found)

    def test_not_even_an_object(self):
        for junk in (None, [], "x", 3):
            self.assertTrue(self.problems(junk))
        self.assertTrue(self.problems(self.draft(nodes=[1, None, "x"])))


class TimingTests(unittest.TestCase):
    def timing(self, data):
        problems = []
        got = model.timing(data, "schedule", problems)
        return got, [str(p) for p in problems]

    def test_words_and_back(self):
        for data, words in (({"every": "5m"}, "Every 5 minutes"), ({"every": "60m"}, "Every hour"), ({"every": "1d"}, "Every day"),
                            ({"at": "03:00", "days": ["mon"], "zone": "UTC"}, "Mondays, 03:00"), ({"at": "07:30", "days": "weekdays", "zone": "UTC"}, "Weekdays, 07:30"),
                            ({"at": "07:30", "days": ["thu", "mon"], "zone": "UTC"}, "Mon, Thu, 07:30")):
            got, problems = self.timing(data)
            self.assertEqual((got.words(), problems), (words, []))
            self.assertEqual(self.timing(got.json())[0], got)

    def test_wrong(self):
        for data in ({}, {"every": "5s"}, {"every": 5}, {"every": "5m", "at": "06:00"}, {"at": "6:00", "zone": "UTC"}, {"at": "06:00"},
                     {"at": "06:00", "zone": "Mars/Base"}, {"at": "06:00", "zone": "../etc"}, {"at": "06:00", "zone": "UTC", "days": ["monday"]}):
            self.assertTrue(self.timing(data)[1], data)

    def test_daylight_saving(self):
        ny = model.Timing(at="02:30", zone="America/New_York")
        day = 1772949600  # 2026-03-08 06:00 UTC, a madrugada em que 02:30 não existe
        self.assertEqual(len(ny.slots(day, day + 6 * 3600)), 1)
        back = model.Timing(at="01:30", zone="America/New_York")
        day = 1793505600  # 2026-11-01 04:00 UTC, a madrugada em que 01:30 acontece duas vezes
        self.assertEqual(len(back.slots(day, day + 6 * 3600)), 1)

    def test_slots(self):
        five = model.Timing(every=300)
        self.assertEqual(five.slots(0, 900), [300, 600, 900])
        self.assertEqual(five.slots(300, 300), [])
        self.assertEqual(len(five.slots(0, 1e9, limit=10)), 10)
        self.assertEqual(five.slots(0, 1e9, limit=2)[-1], 999999900)
        monday = model.Timing(at="03:00", days=(0,), zone="America/Sao_Paulo")
        now = 1798027200  # quarta, 2026-12-23 12:00 UTC
        self.assertEqual(monday.next(now), 1798437600)
        self.assertEqual(monday.slots(now, now + 8 * 86400), [1798437600])


if __name__ == "__main__":
    unittest.main()
