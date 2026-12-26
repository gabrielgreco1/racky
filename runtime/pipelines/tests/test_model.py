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

    def test_no_hint_points_to_a_file_the_agent_does_not_have(self):
        self.write("connectors/shop/connector.json", json.dumps({**SHOP, "receives": {}, "gives": {"orders": {"fields": {"id": {}}}}}))
        hints = " ".join(problem.hint for problem in self.problems(self.draft()).values())
        self.assertIn("racky pipeline guide connector", hints)
        self.assertNotRegex(hints, r"docs/|racky\.clean")

    def test_a_webhook_put_by_hand_says_where(self):
        by_hand = {**SHOP["receives"], "register": "hand", "where": "https://shop.example.com/settings/webhooks"}
        self.write("connectors/shop/connector.json", json.dumps({**SHOP, "receives": by_hand}))
        self.assertEqual(model.parse(self.draft(), self.folder).connectors["shop"].receives["where"], by_hand["where"])

    def test_only_the_settings_the_connector_has(self):
        settings = [{"name": "shop", "title": "Store", "needed": True, "on": "connection"}, {"name": "start_from", "title": "Since"},
                    {"name": "size", "title": "Size", "type": "number"}, {"name": "kind", "title": "Kind", "type": "choice", "options": ["a", "b"]}]
        self.write("connectors/shop/connector.json", json.dumps({**SHOP, "auth": {"provider": "shopify"}, "settings": settings}))
        draft = self.draft()
        shop = draft["nodes"][0]
        shop["connection"] = "shop-acme"
        for config, wrong in (({}, None), ({"start_from": "60d"}, None), ({"start_from": "2026-01-31", "size": 2.5, "kind": "a"}, None), ({"shop": "acme"}, "comes from the connection"),
                              ({"colour": "red"}, "not a setting of Shop"), ({"start_from": 60}, "not valid"), ({"start_from": "last week"}, "not valid"),
                              ({"size": "2"}, "a number"), ({"size": True}, "a number"), ({"kind": "c"}, "not valid")):
            shop["config"] = config
            with self.subTest(config=config):
                if wrong is None:
                    model.parse(draft, self.folder)
                else:
                    [(path, problem)] = self.problems(draft).items()
                    self.assertTrue(path.startswith("nodes[0].config.") and wrong in str(problem), problem)
        del shop["connection"]
        self.assertEqual(set(self.problems({**draft, "nodes": [{**shop, "config": {}}, *draft["nodes"][1:]]})), {"nodes[0].connection", "nodes[0].config.shop"})

    def test_a_connection_that_can_be_left_out(self):
        self.write("connectors/shop/connector.json", json.dumps({**SHOP, "auth": {"optional": True, "fields": []}}))
        self.assertIsNone(model.parse(self.draft(), self.folder).node("shop").connection)

    def test_which_tables(self):
        two = {**SHOP, "gives": {**SHOP["gives"], "refunds": {"key": ["refund_id"], "fields": {"refund_id": {"from": "id", "type": "id"}}}}}
        self.assertEqual(model.parse(self.draft(), self.folder).node("shop").tables, ("orders",))
        self.write("connectors/shop/connector.json", json.dumps(two))
        draft = self.draft()
        self.assertIn("orders, refunds", self.problems(draft)["nodes[0].tables"].hint)
        draft["nodes"][0] |= {"tables": ["refunds"], "keep": True, "add": {"refunds": {"why": {"from": "note", "type": "text"}}}}
        self.assertEqual(model.parse(draft, self.folder).node("shop").tables, ("refunds",))
        draft["nodes"][0] |= {"tables": ["orders", "people"], "add": {"orders": {"Why?": {"type": "text"}, "size": {"type": "huge"}}}}
        self.assertEqual(set(self.problems(draft)), {"nodes[0].tables", "nodes[0].add.orders.Why?", "nodes[0].add.orders.size"})
        draft["nodes"][1] |= {"tables": ["orders"], "keep": True}
        self.assertLessEqual({"nodes[1].tables", "nodes[1].keep"}, set(self.problems(draft)))

    def test_a_webhook_also_asks(self):
        draft = self.draft()
        draft["nodes"][0]["start"] = {"webhook": True}
        self.assertIn("a webhook lost", self.problems(draft)["nodes[0].start.every"].hint)

    def test_whose_day_it_is(self):
        draft = self.draft(zone="America/Sao_Paulo")
        draft["nodes"][0]["start"] = {"at": "06:00"}
        got = model.parse(draft, self.folder)
        self.assertEqual((got.zone, got.node("shop").timing.zone), ("America/Sao_Paulo", "America/Sao_Paulo"))
        draft["nodes"][0]["start"]["zone"] = "Europe/Lisbon"
        self.assertEqual(model.parse(draft, self.folder).node("shop").timing.zone, "Europe/Lisbon")
        draft["nodes"][0]["start"] = {"at": "06:00"}
        self.assertEqual(list(self.problems({**draft, "zone": "Mars/Base"})), ["zone"])
        del draft["zone"]
        self.assertEqual(list(self.problems(draft)), ["nodes[0].start.zone"])

    def test_alerts(self):
        chat = {"racky": 1, "app": "chat", "title": "Chat", "logo": "slack", "writes": {"how": ["append"]}, "settings": [{"name": "text", "title": "Message"}]}
        self.write("connectors/chat/connector.json", json.dumps(chat))
        late = {"from": "customers", "when": [{"rule": "passed", "field": "promised"}, {"rule": "empty", "field": "delivered"}], "text": "{order_id} is late"}
        draft = self.draft(zone="America/Sao_Paulo", alerts={"late": {**late, "to": ["notice", "chat"], "every": "2h"}, "again": late})
        draft["nodes"].append({"id": "chat", "kind": "destination", "connector": "chat", "how": "append", "config": {"text": "x"}})
        one, two = model.parse(draft, self.folder).alerts
        self.assertEqual((one.id, one.node, one.to, one.every), ("late", "customers", ("notice", "chat"), 7200))
        self.assertEqual((two.to, two.every), (("notice",), 3600))
        del draft["zone"]
        self.assertEqual(list(self.problems(draft)), ["zone"])
        draft["zone"] = "UTC"
        for change, path in (({"from": "clean"}, "from"), ({"when": []}, "when"), ({"when": [{"rule": "unique", "fields": ["a"]}]}, "when[0].rule"), ({"to": ["customers"]}, "to"),
                             ({"to": ["nobody"]}, "to"), ({"every": "5m"}, "every"), ({"text": None}, "text"), ({"colour": 1}, "colour")):
            with self.subTest(change=change):
                found = self.problems({**draft, "alerts": {"late": {**late, "to": ["chat"], **change}}})
                self.assertEqual([one for one in found if one.startswith("alerts")], [f"alerts.late.{path}"])

    def test_rules_are_read_with_the_pipeline(self):
        draft = self.draft()
        draft["nodes"][2]["when"] = [{"rule": "over", "field": "total", "value": 1}]
        draft["nodes"][1] = {"id": "clean", "kind": "check", "after": ["shop"], "rules": [{"rule": "unique", "fields": ["id"]}]}
        self.assertEqual(set(self.problems(draft)), {"nodes[2].when[0].rule", "nodes[1].rules[0].rule"})

    def test_names_that_are_taken(self):
        for taken in ("sessions", "runtime", "locks", "tmp"):
            self.assertEqual(list(self.problems(self.draft(name=taken))), ["name"])
        draft = self.draft()
        draft["nodes"][2]["id"] = "notice"
        self.assertEqual(list(self.problems(draft)), ["nodes[2].id"])

    def test_a_column_that_starts_with_an_underscore_is_ours(self):
        """O motor tira das linhas tudo que começa com `_`: a coluna sumiria do destino sem ninguém avisar."""
        self.write("connectors/shop/connector.json", json.dumps({**SHOP, "gives": {"orders": {"key": ["_id"], "fields": {"_id": {"type": "id"}}}}}))
        self.assertIn("connectors/shop: gives.orders.fields._id", self.problems(self.draft()))
        self.write("connectors/shop/connector.json", json.dumps(SHOP))
        draft = self.draft()
        draft["nodes"][2]["key"] = ["_id"]
        draft["nodes"][0]["add"] = {"orders": {"_note": {"from": "note", "type": "text"}}}
        self.assertEqual(set(self.problems(draft)), {"nodes[2].key", "nodes[0].add.orders._note"})

    def test_limits(self):
        self.assertEqual(model.parse(self.draft(limits={"events_per_day": 50}), self.folder).limits, {"events_per_day": 50})
        self.assertEqual(set(self.problems(self.draft(limits={"events_per_day": 0, "repair_usd_per_day": 1000, "money": 1}))),
                         {"limits.events_per_day", "limits.repair_usd_per_day", "limits.money"})

    def test_a_draft_can_always_be_drawn(self):
        draft = self.draft()
        draft["nodes"][0] |= {"connector": "acme_erp", "start": {"every": "1h"}}
        draft["nodes"][1]["code"] = "steps/later.py"
        self.write("pipeline.json", json.dumps(draft))
        got, problems = model.draft(self.folder)
        self.assertEqual([(one.node, one.path, one.kind) for one in problems], [("shop", "nodes[0].connector", "build"), ("clean", "nodes[1].code", "build")])
        self.assertEqual([node.id for node in got.order()], ["shop", "clean", "customers"])
        self.assertEqual((got.connectors["acme_erp"].title, got.node("shop").title), ("Acme erp", "Acme erp"))
        draft["nodes"] = [{"id": "one", "kind": "step", "after": ["two"], "code": "steps/clean.py"}, {"id": "two", "kind": "step", "after": ["one", "gone"], "code": "/etc/passwd"},
                          {"id": "two", "kind": "step"}, {"kind": "step"}, None]
        self.write("pipeline.json", json.dumps(draft))
        got, problems = model.draft(self.folder)
        self.assertEqual([node.id for node in got.order()], ["one", "two"])
        self.assertIn(("two", "nodes[1].code", "wrong"), [(one.node, one.path, one.kind) for one in problems])
        for text in ("{", "[]", "null", "", '{"name": 3}'):
            self.write("pipeline.json", text)
            self.assertTrue(model.draft(self.folder)[1], text)
        (self.folder / "pipeline.json").unlink()
        self.assertEqual((model.draft(self.folder)[0].name, len(model.draft(self.folder)[1])), (self.folder.name, 1))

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
