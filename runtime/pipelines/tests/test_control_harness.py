"""O que `test`, `try` e o conserto provam, com o motor, o processo preso e o macOS de verdade. O app de fora é um servidor deste arquivo."""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest import mock

from racky.connect import standard
from racky.control import codes, harness, story as stage
from racky.control.harness import Harness
from racky.repair import replay
from tests.helpers import FakeServer
from tests.helpers_control import house, pipeline

DEVELOPING = mock.patch.dict(os.environ, {"RACKY_CONTROL_DEV": "1"})
ORDERS = {"key": ["order_id"], "fields": {"order_id": {"from": "id", "type": "id", "needed": True}, "status": {"type": "text"},
                                          "total": {"type": "money", "decimal": ","},
                                          "promised_on": {"type": "date", "day_first": True}}}
SHIPMENTS = {"key": ["order_id"], "fields": {"order_id": {"from": "pedido", "type": "id", "needed": True}, "tracking": {"from": "codigo", "type": "text"}}}
JOIN = '''
def one_table(rows, ctx):
    orders = {row["order_id"]: row for row in ctx.rows("shop")}
    sent = {row["order_id"]: row for row in ctx.rows("carrier")}
    return [{**orders[row["order_id"]], "tracking": sent.get(row["order_id"], {}).get("tracking")} for row in rows if row["order_id"] in orders]
'''
SHOP = [{"order_id": "1", "status": "paid", "total": 10.5, "promised_on": "2026-12-01"}, {"order_id": "2", "status": "sent", "total": "20.00"}]
CARRIER = [{"order_id": "1", "tracking": "AN1"}]
GOOD = {"shop": {"orders": SHOP}, "carrier": {"shipments": CARRIER}}


def app(name: str, gives: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"racky": 1, "app": name, "title": name.capitalize(), "logo": name, "hosts": [f"{name}.example.com"], "asks": {"every": "15m"}, "gives": gives,
            **more}


def source(id: str, connector: str, **more: Any) -> dict[str, Any]:
    return {"id": id, "kind": "source", "connector": connector, "start": {"every": "15m"}, **more}


def table(*after: str, **more: Any) -> dict[str, Any]:
    return {"id": "table", "kind": "destination", "after": list(after), "connector": "sqlite", "config": {"table": "orders"}, "key": ["order_id"], **more}


NODES = [source("shop", "shop", keep=True), source("carrier", "carrier", keep=True),
         {"id": "one-table", "kind": "step", "after": ["shop", "carrier"], "code": "steps/join.py"}, table("one-table")]
APPS = {"connectors/shop/connector.json": app("shop", {"orders": ORDERS}), "connectors/carrier/connector.json": app("carrier", {"shipments": SHIPMENTS}),
        "connectors/shop/connector.py": "def fetch(ctx):\n    return []\n", "connectors/carrier/connector.py": "def fetch(ctx):\n    return []\n"}


@unittest.skipUnless(sys.platform == "darwin", "the sandbox is part of macOS")
class Case(unittest.TestCase):
    maxDiff = 4000

    def setUp(self):
        self.parts = house(self, harness=Harness)
        self.parts.now = time.time   # `ctx.hurry` compara com o relógio de verdade
        self.harness = self.parts.harness

    def bad(self, report) -> list[str]:
        self.assertFalse(report.ok, report.text)
        return [one["text"] for one in report.checks if one["state"] == "bad"]

    def good(self, report) -> list[str]:
        self.assertTrue(report.ok, report.text)
        return [one["text"] for one in report.checks]


class Story(Case):
    def folder(self, *, nodes: list[Any] = NODES, join: str = JOIN, story: Any = GOOD, **more: Any) -> Path:
        files = more.pop("files", {})
        return pipeline(self.parts, files={**APPS, "steps/join.py": join, "samples/story.json": story, **files}, nodes=nodes, **more)

    def test_the_whole_story(self):
        alerts = {"late": {"from": "table", "when": [{"rule": "passed", "field": "promised_on"}], "text": "Order {order_id} is late, {total:money}"},
                  "never": {"from": "table", "when": [{"rule": "one_of", "field": "status", "values": ["lost"]}], "text": "Lost"}}
        report = self.harness.story(self.folder(alerts=alerts, join=JOIN.replace("orders = {", "ctx.log('joining')\n    orders = {", 1)))
        said = self.good(report)
        self.assertIn("3 rows came in: shop 2, carrier 1", said)
        self.assertIn("2 rows went into table", said)
        self.assertIn("1 of 2 rows in table found their pair in another source", said)
        self.assertEqual(report.rows["table"][0], {"order_id": "1", "status": "paid", "total": "10.50", "promised_on": "2026-12-01", "tracking": "AN1"})
        self.assertEqual(report.says, {"notice": ["Order 1 is late, 10.50"]})
        self.assertIn("No row of this story sets off the alert never", report.text)
        self.assertIn("one-table: joining", report.text)
        self.assertTrue(report.text.endswith("This was with invented rows. No app was asked and nothing was sent."))

    def test_runs_and_one_source(self):
        nodes = [{**source("shop", "shop"), "start": None}, table("shop")]
        nodes[0].pop("start")
        report = self.harness.story(self.folder(nodes=nodes, story={"shop": {"orders": SHOP}}, mode="runs", schedule={"at": "06:00"}))
        self.assertIn("2 rows went into table", self.good(report))

    def test_no_pair_is_red_and_shows_the_codes(self):
        story = {**GOOD, "carrier": {"shipments": [{"order_id": "NW-1", "tracking": "AN1"}]}}
        said = " ".join(self.bad(self.harness.story(self.folder(story=story))))
        self.assertIn("No row of table found its pair", said)
        self.assertIn('shop order_id "1"; carrier order_id "NW-1"', said)

    def test_codes_that_are_equal_only_in_the_story(self):
        """A loja diz 5743 e a transportadora NW-005743: com o mesmo código inventado nas duas o teste passava, e no ar nenhuma entrega achava o pedido."""
        same = {"shop": {"orders": [{**SHOP[0], "order_id": "NW-1001"}, SHOP[1]]}, "carrier": {"shipments": [{"order_id": "NW-1001", "tracking": "AN1"}]}}
        real = {"shop": {"orders": [{**SHOP[0], "order_id": "1001"}, SHOP[1]]}, "carrier": {"shipments": [{"order_id": "NW-001001", "tracking": "AN1"}]}}
        folder, shelf = self.folder(story=same), self.parts.store.of("daily-orders")
        self.good(self.harness.story(folder))
        for node, table_, like in (("shop", "orders", "57{:02}"), ("carrier", "shipments", "NW-0057{:02}")):
            shelf.learned(node, codes.of([{"_table": table_, "order_id": like.format(one)} for one in range(9)]))
        [said] = self.bad(self.harness.story(folder))
        self.assertIn('shop sends "5700" and carrier sends "NW-005700"', said)
        (folder / "samples/story.json").write_text(json.dumps(real))
        self.assertIn("No row of table found its pair", " ".join(self.bad(self.harness.story(folder))))
        (folder / "samples/story.json").write_text(json.dumps(same))
        (folder / "tests").mkdir(exist_ok=True)
        (folder / "tests/late.json").write_text(json.dumps(same))
        self.good(self.harness.story(folder, story=folder / "tests/late.json"))   # um caso da própria pessoa prova o que ela quiser

    def test_a_connector_that_gives_nothing_yet(self):
        self.assertFalse(self.harness.story(self.folder(files={"connectors/shop/connector.json": app("shop", {})})).ok)

    def test_a_connector_that_is_being_written_again(self):
        """O Codex apaga o arquivo e cria outro: quem testava nesse instante lia "The engine stopped in the middle of something: KeyError: 'orders'"."""
        folder = self.folder(nodes=[source("shop", "shop", tables=["orders"]), *NODES[1:]])
        (folder / "connectors/shop/connector.json").unlink()
        self.assertIn('shop asks for orders, and connectors/shop/connector.json does not say in "gives"', " ".join(self.bad(self.harness.story(folder))))

    def test_a_join_in_live_that_keeps_nothing_finds_no_pair(self):
        nodes = [source("shop", "shop"), source("carrier", "carrier"), NODES[2], NODES[3]]
        join = ('def one_table(rows, ctx):\n    sent = {row["order_id"]: row for row in rows if "tracking" in row}\n    return [{**row, "tracking": '
                'sent.get(row["order_id"], {}).get("tracking")} for row in rows if "status" in row]\n')
        self.assertIn("found its pair", " ".join(self.bad(self.harness.story(self.folder(nodes=nodes, join=join)))))

    def test_two_halves_of_one_row_that_did_not_meet(self):
        nodes = [source("shop", "shop"), source("carrier", "carrier"), table("shop", "carrier")]
        self.good(self.harness.story(self.folder(nodes=nodes)))   # a mesma chave: o destino junta as duas metades
        story = {**GOOD, "carrier": {"shipments": [{"order_id": "77", "tracking": "AN1"}]}}
        self.assertIn("found its pair", " ".join(self.bad(self.harness.story(self.folder(nodes=nodes, story=story)))))

    def test_two_shops_in_one_table_are_not_a_pair(self):
        nodes = [source("shop", "shop"), source("other", "shop"), table("shop", "other")]
        report = self.harness.story(self.folder(nodes=nodes, story={"shop": {"orders": SHOP}, "other": {"orders": [{**SHOP[0], "order_id": "3"}]}}))
        self.good(report)
        self.assertIn("one under the other", report.text)

    def test_a_column_empty_in_every_row_is_red(self):
        said = self.bad(self.harness.story(self.folder(join=JOIN.replace('get("tracking")', 'get("traking")'))))
        self.assertTrue(any(one.startswith("tracking is empty in every row of table") for one in said), said)

    def test_what_changes_between_two_runs_is_red(self):
        for what in ("__import__('time').time_ns()", "__import__('random').random()", "SEEN.append(1) or len(SEEN)"):
            with self.subTest(what):
                join = "SEEN = []\n" + JOIN.replace('"tracking": sent', f'"odd": {what}, "tracking": sent')
                self.assertIn("another result the second time", " ".join(self.bad(self.harness.story(self.folder(join=join)))))

    def test_what_changes_with_the_order_of_the_sources_is_red(self):
        nodes = [NODES[0], source("carrier", "carrier", keep=True), {**NODES[2], "after": ["shop"]},
                 NODES[3]]   # uma entrega que chega depois não refaz o pedido
        said = " ".join(self.bad(self.harness.story(self.folder(nodes=nodes))))
        self.assertIn("changes with which source comes first", said)

    def test_the_dates_a_step_waits_for(self):
        """`ctx.again`: depois da história o relógio vai a cada data, e o relatório diz o que mudou sozinho."""
        day = lambda ahead: str(dt.datetime.fromtimestamp(time.time() + ahead * 86400, dt.timezone.utc).date())
        join = JOIN.replace("    return [{**orders", """    for order in orders.values():
        ctx.again(order.get("promised_on"), order)
    return [{"is_late": LATE, **orders""", 1)
        late = 'bool(orders[row["order_id"]].get("promised_on")) and orders[row["order_id"]]["promised_on"] < ctx.day'
        story = {**GOOD, "shop": {"orders": [{**SHOP[0], "promised_on": day(3)}, {**SHOP[1], "promised_on": day(5)}]}}
        tell = {"id": "tell", "kind": "destination", "after": ["one-table"], "connector": "slack", "connection": "slack-main", "how": "append",
                "config": {"channel": "#late", "text": "Order {order_id} is late"}, "when": [{"rule": "one_of", "field": "is_late", "values": [True]}]}
        report = self.harness.story(self.folder(join=join.replace("LATE", late), story=story, nodes=[*NODES, tell], zone="UTC"))
        self.assertIn("4 things changed on the dates of ctx.again, with nothing new from the apps", self.good(report))
        self.assertIn(f"Later, on the dates of ctx.again:\n- {day(4)} 00:00, table: order_id 1, is_late false -> true\n"
                      f"- {day(4)} 00:00, tell would get: Order 1 is late\n- {day(6)} 00:00, table: order_id 2, is_late false -> true\n", report.text)
        self.assertEqual({row["is_late"] for row in report.rows["table"]}, {False})   # as linhas do relatório são as de agora
        # Um agente inventa datas longe: a faxina do motor não pode levar, como velho, o que acabou de ser gravado naquele dia.
        far = {**GOOD, "shop": {"orders": [{**SHOP[0], "promised_on": "2099-12-04"}, SHOP[1]]}}
        report = self.harness.story(self.folder(join=join.replace("LATE", late), story=far, zone="UTC"))
        self.good(report)
        self.assertIn("- 2099-12-05 00:00, table: order_id 1, is_late false -> true", report.text)
        past = self.harness.story(self.folder(join=join.replace("LATE", late), zone="UTC"))
        self.assertIn("no row of this story has a date still to come. Put one in", past.text)
        still = self.harness.story(self.folder(join=join.replace("LATE", "False"), story=story, zone="UTC"))
        self.assertIn("nothing changed. Compare the date with ctx.now or ctx.day", still.text)
        broken = join.replace("LATE", f"(1 / 0 if {late} else False)")
        self.assertIn(f"On {day(4)} 00:00, one-table: ", " ".join(self.bad(self.harness.story(self.folder(join=broken, story=story, zone="UTC")))))

    def test_the_same_person_in_two_apps(self):
        people = {"people": {"key": ["email"], "fields": {"email": {"type": "email"}, "phone": {"type": "phone", "country": "BR"}, "name": {"type": "name"}}}}
        chats = {"chats": {"key": ["phone"], "fields": {"phone": {"type": "phone", "country": "BR"}, "last": {"type": "text"}}}}
        nodes = [source("shop", "shop"), source("chat", "chat"),
                 {"id": "same", "kind": "step", "after": ["shop", "chat"], "match": {"by": ["email", "phone"], "into": "person"}},
                 table("same", key=["person"])]
        files = {"connectors/shop/connector.json": app("shop", people), "connectors/chat/connector.json": app("chat", chats),
                 "connectors/chat/connector.py": ""}
        story = {"shop": {"people": [{"email": "ana@example.com", "phone": "11 90000-2718", "name": "Ana"}]},
                 "chat": {"chats": [{"phone": "+5511900002718", "last": "hi"}]}}
        self.assertIn("1 of 1 row in table found their pair in another source",
                      self.good(self.harness.story(self.folder(nodes=nodes, files=files, story=story))))

    def test_a_step_that_breaks_says_where(self):
        said = self.bad(self.harness.story(self.folder(join=JOIN.replace('sent = {', 'sent = {}["x"] or {'))))
        self.assertEqual(len(said), 1, said)
        self.assertRegex(said[0], r"^one-table: .*steps/join.py, line 4: KeyError: 'x'")

    def test_a_check_that_holds_a_row(self):
        check = {"id": "looks", "kind": "check", "title": "Looks right", "after": ["one-table"], "rules": [{"rule": "above", "field": "total", "value": 15}]}
        nodes = [*NODES[:3], check, table("looks")]
        self.assertRegex(self.bad(self.harness.story(self.folder(nodes=nodes)))[0], r"looks: .*total.*Rows stopped there, for example .*10.50")
        own = self.folder(nodes=nodes, files={"tests/cheap.json": GOOD})
        report = self.harness.story(own, story=own / "tests/cheap.json")   # num caso próprio, segurar pode ser o que se quer provar
        self.good(report)
        self.assertIn("To know:\n- looks:", report.text)

    def test_a_story_that_does_not_fit(self):
        for story, said in ((None, "does not exist"), ([1], "must be {"), ({"shop": {"orders": SHOP}}, 'no rows for the source "carrier"'),
                            ({**GOOD, "shop": {"orders": [{"id": 1}]}}, "columns that orders does not give: id"),
                            ({**GOOD, "shop": {"sales": SHOP}}, 'no table "sales"'),
                            ({"shop": {"orders": []}, "carrier": {}}, "no rows")):
            with self.subTest(said):
                folder = self.folder(story=story)
                if story is None:
                    (folder / "samples/story.json").unlink()
                self.assertIn(said, " ".join(self.bad(self.harness.story(folder))))

    def test_a_person_is_never_called(self):
        """O Slack da pessoa: a mensagem que sairia vem no relatório, e nenhum pedido sai."""
        slack = {"id": "tell", "kind": "destination", "after": ["shop"], "connector": "slack", "connection": "slack-main", "how": "append",
                 "config": {"channel": "#sales", "text": "Order {order_id} is {status}"}}
        report = self.harness.story(self.folder(nodes=[*NODES, slack]))
        self.good(report)
        self.assertEqual(report.says, {"tell": ["Order 1 is paid", "Order 2 is sent"]})
        self.assertIn("Would say in tell:\n- Order 1 is paid", report.text)
        self.parts.vault.read.assert_not_called()

    def test_twelve_sources(self):
        names = [f"shop-{number}" for number in range(12)]
        report = self.harness.story(self.folder(nodes=[*(source(name, "shop") for name in names), table(*names)],
                                                story={name: {"orders": [{**SHOP[0], "order_id": name}]} for name in names}))
        self.assertIn("12 rows went into table", self.good(report))

    def test_until_a_step(self):
        report = self.harness.story(self.folder(), until="one-table")
        self.assertIn("2 rows went out of one-table", self.good(report))
        self.assertNotIn("table", report.rows)

    def test_nothing_is_left_behind(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(tempfile, "tempdir", temp):
            folder = self.folder()
            before = sorted(str(one) for one in folder.rglob("*"))
            self.harness.story(folder)
            self.assertEqual(os.listdir(temp), [])
            self.assertEqual(sorted(str(one) for one in folder.rglob("*")), before)


CALLS = [{"method": "GET", "url": "https://shop.example.com/orders?limit=2", "status": 200,
          "body": {"data": [{"id": 1, "status": "paid", "total": "R$ 1.249,90"}], "next": "b"}},
         {"method": "GET", "url": "https://shop.example.com/orders?limit=2&page=b", "status": 200,
          "body": {"data": [{"id": 2, "status": "sent", "total": "R$ 20,00"}], "next": None}}]
FETCH = '''
URL = "https://shop.example.com/orders"

def test(ctx):
    return {"account": ctx.http.get("https://shop.example.com/me").json()["name"]}

def fetch(ctx):
    page = None
    while True:
        answer = ctx.http.get(URL, params={"limit": 2, "page": page}).json()
        yield {"orders": answer["data"]}
        page = answer["next"]
        if not page:
            return
'''


class Try(Case):
    def folder(self, code: str = FETCH, calls: Any = CALLS, **about: Any) -> Path:
        return pipeline(self.parts, files={"connectors/shop/connector.json": {**app("shop", {"orders": ORDERS}), **about}, "connectors/shop/connector.py": code,
                                           "connectors/shop/samples/calls.json": calls},
                        nodes=[source("shop", "shop", **({"connection": "shop-main"} if "auth" in about else {})), table("shop")])

    def run_(self, *given: Any, **more: Any):
        return self.harness.connector(self.folder(*given, **more), "shop")

    def test_the_answers_of_the_docs(self):
        report = self.run_()
        self.assertEqual(self.good(report)[0], "fetch ran twice with samples/calls.json: 2 pages, 2 requests each time")
        self.assertEqual([(row["order_id"], row["total"]) for row in report.rows["shop"]], [("1", Decimal("1249.90")), ("2", Decimal("20.00"))])
        self.assertIn("not with the real app", report.text)
        self.assertRegex(report.text, "To know:\n- test: .*GET https://shop.example.com/me is not in samples/calls.json")   # só `fetch` tem de estar no arquivo

    def test_a_request_that_is_not_there(self):
        said = self.bad(self.run_(FETCH.replace('"limit": 2', '"limit": 5')))[0]
        self.assertRegex(said, r'connectors/shop/connector.py, line 10: GET .* is not in samples/calls.json.*limit is "5" and the file has "2"')
        self.good(self.run_(FETCH.replace('"limit": 2', '"limit": 5'), [{**one, "url": one["url"].replace("limit=2", "limit=*")} for one in CALLS]))

    def test_what_goes_in_the_body(self):
        code = ('def fetch(ctx):\n    return ctx.http.post("https://shop.example.com/graphql", json={"query": "...", "variables": {"after": '
                'ctx.cursor}}).json()["data"]\n')
        call = {"method": "POST", "url": "https://shop.example.com/graphql", "sent": {"variables": {"after": None}}, "status": 200,
                "body": {"data": CALLS[0]["body"]["data"]}}
        self.good(self.run_(code, [call]))
        self.assertIn('the body is not what "sent" says', self.bad(self.run_(code, [{**call, "sent": {"variables": {"after": "x"}}}]))[0])

    def test_equal_requests_answer_in_order(self):
        code = 'def fetch(ctx):\n    for _ in range(2):\n        yield ctx.http.get("https://shop.example.com/orders", params={"limit": 2}).json()["data"]\n'
        report = self.run_(code, [CALLS[0], {**CALLS[0], "body": CALLS[1]["body"]}])
        self.good(report)
        self.assertEqual([row["order_id"] for row in report.rows["shop"]], ["1", "2"])

    def test_a_reading_that_never_ends(self):
        self.assertIn("more than 50 requests", self.bad(self.run_(FETCH, [CALLS[0], {**CALLS[1], "body": {**CALLS[1]["body"], "next": "b"}}]))[0])
        with mock.patch.object(harness, "SECONDS", 0.5):
            self.assertIn("did not finish", self.bad(self.run_("def fetch(ctx):\n    while True:\n        pass\n"))[0])

    def test_the_same_answers_give_the_same_rows(self):
        code = 'import random\n' + FETCH.replace('answer["data"]', '[{**one, "status": str(random.random())} for one in answer["data"]]')
        self.assertIn("other rows the second time", self.bad(self.run_(code))[0])

    def test_no_network_and_nothing_of_this_mac(self):
        with FakeServer(lambda seen: (200, {"data": []})) as server, DEVELOPING:
            around = (f'from racky import http\n\ndef fetch(ctx):\n    return '
                      f'http.Client(tries=1).get("{server.url.replace("127.0.0.1", "shop.localhost")}/x").json()["data"]\n')
            self.assertIn("got no answer", self.bad(self.run_(around, hosts=[server.url.replace("127.0.0.1", "shop.localhost").removeprefix("http://")]))[0])
            self.assertEqual(server.seen, [])
        secret = Path(self.parts.home) / "secret"
        secret.parent.mkdir(parents=True, exist_ok=True)
        secret.write_text("not for a connector")
        self.assertIn("PermissionError", self.bad(self.run_(f'def fetch(ctx):\n    return [{{"id": open("{secret}").read()}}]\n'))[0])

    def test_what_came_against_gives(self):
        calls = [{**CALLS[1], "url": CALLS[0]["url"], "body": {"data": [{"order": 1, "total": "ten"}, {"id": 2, "total": "1,00"}], "next": None}}]
        said = " ".join(self.bad(self.run_(FETCH, calls)))
        self.assertIn('orders.order_id is empty in 1 of 2 rows', said)
        self.assertIn('Its "from" is "id", and a row has: order, total', said)
        self.assertIn("orders.total could not be read in 1 of 2 rows", said)

    def test_events(self):
        code = 'def rows(ctx, event):\n    return {"orders": [event.body["order"]]}\n'
        about = {"asks": None, "receives": {"signature": {"scheme": "token"}, "events": ["orders/paid"]}}
        folder = self.folder(code, **about)
        data = json.loads((folder / "connectors/shop/connector.json").read_text())
        data.pop("asks")
        (folder / "connectors/shop/connector.json").write_text(json.dumps(data))
        (folder / "connectors/shop/samples/orders-paid.json").write_text(json.dumps({"headers": {}, "body": {"order": {"id": 5, "total": "1,00"}}}))
        (folder / "connectors/shop/samples/orders-paid.json").rename(folder / "connectors/shop/samples" / standard.sample_name("orders/paid"))
        self.assertEqual(self.good(self.harness.connector(folder, "shop")), ["The event orders/paid gave 1 row"])

    def test_the_player_reads_values_and_bodies(self):
        self.assertTrue(replay._within({"a": "*", "b": [1]}, {"a": 5, "b": [1], "c": 2}))
        self.assertFalse(replay._within({"b": [1]}, {"b": [1, 2]}))


KEY = "k-0123456789abcdef"
AUTH = {"fields": [{"name": "key", "title": "Key", "secret": True, "where": "https://shop.example.com/keys"}], "send": {"headers": {"X-Key": "{key}"}}}


class Live(Case):
    def setUp(self):
        super().setUp()
        self.enterContext(DEVELOPING)
        self.server = self.enterContext(FakeServer(self.answer))
        self.url = self.server.url.replace("127.0.0.1", "shop.localhost")
        self.pages, self.sheets = 0, False

    def answer(self, seen) -> tuple:
        if seen.headers.get("X-Key", seen.headers.get("x-key")) != KEY:
            return 401, {"error": f"bad key {seen.headers.get('x-key')}"}
        if seen.path == "/me":
            return 200, {"name": "Acme"}
        self.pages += 1
        if self.sheets:
            column = "Código" if self.pages < 6 else "Cód."
            return 200, {"data": [{"id": self.pages * 1000 + one, "status": "", "total": "1", "line": {column: "BK-1"}} for one in range(40)],
                         "next": "more" if self.pages % 9 else None}
        return 200, {"data": [{"id": self.pages * 1000 + one, "status": f"key {KEY}", "total": "1,00"} for one in range(40)], "next": "more"}

    def folder(self, code: str = FETCH, **about: Any) -> Path:
        return pipeline(self.parts, files={"connectors/shop/connector.json": {**app("shop", {"orders": ORDERS}), "hosts": [self.url.removeprefix("http://")],
                                                                              "auth": AUTH, **about},
                                           "connectors/shop/connector.py": code.replace("https://shop.example.com", self.url)},
                        nodes=[source("shop", "shop", connection="shop-main"), table("shop")])

    def doc(self, key: str = KEY) -> dict[str, Any]:
        return {"kind": "key", "provider": "shop", "account": "", "fields": {"key": key}, "scopes": [], "signed_in_at": time.time(), "for": [
            {"pipeline": "daily-orders", "app": "shop", "hosts": [self.url.removeprefix("http://")]}]}

    def test_real_rows_and_never_the_key(self):
        self.parts.vault.read.return_value = json.dumps(self.doc())
        folder = self.folder()
        report = self.harness.connector(folder, "shop", live={"id": "shop-main"})
        self.good(report)
        self.assertEqual(len(report.rows["shop"]), 120)
        self.assertLess(self.pages, 6)   # para quando já viu bastante; uma ou duas podiam já estar a caminho
        self.assertIn("accepted the sign-in of Acme", report.text)
        self.assertNotIn(KEY, repr(report))
        first = self.harness.first_page("daily-orders", "shop")
        self.good(first)
        self.assertEqual({row["_table"] for row in first.rows["shop"]}, {"orders"})
        self.assertEqual(self.parts.store.of("daily-orders").codes["shop"]["orders.order_id"]["forms"], ["9"])

    def test_the_other_models_of_a_spreadsheet_are_known_from_the_start(self):
        """O fornecedor tem três modelos de planilha, e as cem primeiras linhas são de dois: 162 pedaços esperaram um conserto na primeira hora."""
        self.parts.vault.read.return_value = json.dumps(self.doc())
        self.sheets = True
        orders = {**ORDERS, "fields": {**ORDERS["fields"], "line": {"type": "json"}}}
        self.folder(gives={"orders": orders})
        first = self.harness.first_page("daily-orders", "shop")
        self.good(first)
        self.assertEqual(first.inside, {"line": ["Código", "Cód."]})
        self.assertLess(len(first.rows["shop"]), 200, "the screen still counts the first page only")

    def test_the_words_of_the_mail_that_brings_the_sheet_reach_the_agent(self):
        """A planilha repetia três códigos, e só o texto do e-mail dizia qual linha vale: o agente deixou o custo de vinte pedidos vazio."""
        self.parts.vault.read.return_value = json.dumps(self.doc())
        code = """def fetch(ctx):
    for day in (1, 2):
        given = {"files": [{"id": day, "data": {"Código": "BK-1"}}], "emails": [{"id": day, "text": f"List {day}.\\nA code that comes twice: the last line counts."}]}
        yield {table: given[table] for table in ctx.tables}
"""
        fields = lambda **more: {"about": "x", "key": ["id"], "fields": {"id": {"type": "id", "needed": True}, **more}}
        folder = self.folder(code, kind="mail", gives={"files": fields(data={"type": "json"}), "emails": fields(text={"type": "text"})})
        draft = json.loads((folder / "pipeline.json").read_text())
        draft["nodes"][0]["tables"] = ["files"]
        (folder / "pipeline.json").write_text(json.dumps(draft))
        first = self.harness.first_page("daily-orders", "shop")
        self.good(first)
        self.assertEqual(first.letter, "List 2. A code that comes twice: the last line counts.")
        self.assertEqual({row["_table"] for row in first.rows["shop"]}, {"files"})
        self.assertIn("the last line counts", first.text)

    def test_a_login_just_typed(self):
        report = self.harness.connector(self.folder(), "shop", live=self.doc())
        self.assertEqual(self.good(report), ["Shop accepted the sign-in of Acme"])
        self.assertEqual(self.pages, 0)
        wrong = self.harness.connector(self.folder(), "shop", live=self.doc("k-wrong-0123456789"))
        self.assertNotIn("k-wrong", repr(wrong))
        self.assertIn("401", self.bad(wrong)[0])
        self.assertEqual((wrong.refused, report.refused), (True, False))
        self.parts.vault.read.assert_not_called()

    def test_a_login_the_person_gave_to_another_pipeline(self):
        self.parts.vault.read.return_value = json.dumps({**self.doc(), "for": []})
        self.assertIn("Shop wants to use", self.bad(self.harness.connector(self.folder(), "shop", live={"id": "shop-main"}))[0])
        self.assertEqual(self.server.seen, [])

    def test_an_app_without_a_login(self):
        folder = self.folder('def fetch(ctx):\n    return []\n', auth={})
        report = self.harness.connector(folder, "shop", live={})
        self.good(report)
        self.assertIn("with no rows yet", report.text)


class Sheets(Case):
    """Uma planilha que chega por e-mail, com os nomes de coluna que o fornecedor quis."""

    ADD = {"attachments": {"sku": {"from": "data.Código | data.CODIGO", "type": "id", "needed": True},
                           "cost": {"from": "data.Preço de custo | data.CUSTO UNIT. (R$)", "type": "money", "decimal": ","}}}
    ROWS = [{"message_id": "m1", "file": "a.csv", "line": 1, "received_at": "2026-12-01T09:00:00Z", "data": {"Código": "A-1", "Preço de custo": "1.200,50"}},
            {"message_id": "m2", "file": "b.csv", "line": 1, "received_at": "2026-12-02T09:00:00Z", "data": {"CODIGO": "A-2", "CUSTO UNIT. (R$)": "R$ 30,00"}}]
    STEP = 'def costs(row, ctx):\n    return {"sku": row["sku"], "cost": row["cost"]}\n'

    def told(self, step: str = STEP, **more: Any) -> Any:
        prices = {"id": "prices", "kind": "source", "connector": "imap", "connection": "mail", "start": {"every": "1m"}, "tables": ["attachments"], **more}
        nodes = [prices, {"id": "costs", "kind": "step", "after": ["prices"], "code": "steps/costs.py", "function": "costs"}, {**table("costs"), "key": ["sku"]}]
        return self.harness.story(pipeline(self.parts, files={**APPS, "steps/costs.py": step, "samples/story.json": {"prices": {"attachments": self.ROWS}}}, nodes=nodes))

    def test_a_column_of_the_sheet_is_read_from_the_row_as_it_will_be(self):
        report = self.told(add=self.ADD)
        self.good(report)
        self.assertEqual(report.rows["table"], [{"sku": "A-1", "cost": "1200.50"}, {"sku": "A-2", "cost": "30.00"}])

    def test_a_step_that_looks_inside_the_sheet_by_itself_is_red(self):
        step = 'def costs(row, ctx):\n    data = row["data"]\n    return {"sku": data.get("Código") or data.get("CODIGO"), "cost": 1}\n'
        self.assertIn('steps/costs.py looks inside "data" of prices by itself', " ".join(self.bad(self.told(step))))
        self.assertIn('"needed": true', " ".join(self.bad(self.told(step))))

    def test_a_sheet_whose_columns_may_all_be_missing_is_red(self):
        add = {"attachments": {name: {**how, "needed": False} for name, how in self.ADD["attachments"].items()}}
        self.assertIn('No column of prices that comes from "data" is "needed": true', " ".join(self.bad(self.told(add=add))))


class Stories(unittest.TestCase):
    def test_the_stage_knows_no_login(self):
        with self.assertRaises(PermissionError):
            stage._NoVault().write("shop", "{}")


if __name__ == "__main__":
    unittest.main()
