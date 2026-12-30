"""O que um painel lê na hora, de um lugar em que o motor de verdade trabalhou."""

from __future__ import annotations

import json
import unittest
from typing import Any

from racky.control.reader import Reader
from racky.control.server import Problem
from tests.helpers_control import house
from tests.test_engine_keep import BOTH, STEPS
from tests.test_engine_world import ORDERS, PEOPLE, TOKEN, World, box, check, source, step

BROKEN = {"steps.py": "def price(row, ctx):\n    ctx.log('looking at ' + row['order_id'])\n    if row['status'] == 'bad':\n"
          "        raise ZeroDivisionError('no price')\n    return row\n"}
PRICED = [source("shop"), step("price", "shop"), box("orders", "price", key=["order_id"])]
SHEET = [source("sheet", start={}), check("good", "sheet", rules=[{"rule": "rows_at_least", "value": 1}]), box("plans", "good", key=["email"]),
         box("copy", "good", how="replace")]


class ReaderTests(unittest.TestCase):
    def reader(self, world: World) -> Reader:
        parts = house(self)
        parts.now.at = world.clock.at
        parts.watch.place.return_value = world.place
        parts.changes.live.return_value = world.engine.pipeline
        return Reader(parts, "test-pipeline")

    def ran(self, people: int) -> World:
        world = World(self, SHEET, mode="runs", schedule={"every": "24h"})
        world.fill([{"email": f"p{number:03}@x.com", "plan": "gold"} for number in range(people)])
        world.engine.start_run("manual", "person")
        world.settle(300)
        return world

    def pages(self, ask: Any) -> list[Any]:
        found, after = [], ""
        while True:
            page = ask(after)
            found.append(page.rows)
            after = page.more
            if not after:
                return found

    # Linhas
    def test_the_rows_of_a_run_come_in_pages_and_each_one_once(self):
        reader = self.reader(self.ran(7))
        for node in ("sheet", "good", "plans"):
            pages = self.pages(lambda after: reader.rows(node, run=1, after=after, limit=3))
            self.assertEqual([len(page) for page in pages], [3, 3, 1])
            self.assertEqual([row["email"] for page in pages for row in page], [f"p{number:03}@x.com" for number in range(7)])
        first = reader.rows("plans", run=1, limit=3)
        self.assertEqual((first.total, first.types), (7, {"email": "text", "plan": "text"}))
        self.assertEqual({name for name in first.rows[0] if name[0] == "_"}, {"_key"})

    def test_a_run_that_never_was_has_no_rows(self):
        reader = self.reader(self.ran(1))
        self.assertEqual((reader.rows("sheet", run=99).rows, reader.rows("nobody", run=1).rows, reader.logs(run=99).rows, reader.source("sheet", "99~0~1"),
                          reader.source("sheet", "1~x~~")),
                         ((), (), (), [], []))

    def test_the_rows_a_table_has_now_in_pages_without_the_ones_that_left(self):
        world = World(self, ORDERS)
        for number in range(1, 8):
            world.send("shop", {"id": number, "status": "paid"}, type="orders/create")
        world.minutes()
        world.send("shop", {"id": 3}, type="orders/delete")
        world.minutes()
        reader = self.reader(world)
        for limit in (1, 2, 3, 50):
            pages = self.pages(lambda after: reader.rows("orders", after=after, limit=limit))
            self.assertEqual([row["order_id"] for page in pages for row in page], ["1", "2", "4", "5", "6", "7"], limit)
            self.assertTrue(all(pages), "an empty page")
        whole = reader.rows("orders")
        self.assertEqual((whole.total, whole.types["order_id"], whole.rows[0]["_key"]), (6, "text", "1"))

    def test_two_people_that_became_one_are_one_row(self):
        world = World(self, PEOPLE)
        world.send("shop", {"id": 1, "email": "ana@x.com", "phone": "+5511999990000", "name": "ana"})
        world.send("chat", {"phone": "+5511999990000", "text": "hi"})
        world.minutes()
        self.assertEqual(len(self.reader(world).rows("people").rows), len(world.box.rows("people")))

    # De onde veio
    def test_where_a_row_of_a_run_came_from(self):
        reader = self.reader(self.ran(2))
        key = reader.rows("plans", run=1).rows[1]["_key"]
        [came] = reader.source("plans", key)
        self.assertEqual((came["source"], came["by"], came["columns"][:1]), ("sheet", "Sheet", ["email"]))
        self.assertEqual(set(came), {"source", "method", "address", "status", "seconds", "at", "by", "columns"})

    def test_a_row_with_two_origins_says_which_column_came_from_each(self):
        world = World(self, PEOPLE)
        world.send("shop", {"id": 1, "email": "ana@x.com", "phone": "+5511999990000", "name": "ana"})
        world.settle(120)
        world.minutes()
        world.clock.pass_time(60)
        world.send("chat", {"phone": "+5511999990000", "text": "hi"})
        world.minutes()
        reader = self.reader(world)
        [row] = reader.rows("people").rows
        came = {one["source"]: one for one in reader.source("people", row["_key"])}
        self.assertEqual(set(came), {"shop", "chat"})
        self.assertIn("last_message", came["chat"]["columns"])
        self.assertIn("email", came["shop"]["columns"])
        self.assertEqual((came["shop"]["method"], came["shop"]["address"]), ("POST", "/in/shop"))
        self.assertEqual([one["source"] for one in reader.source("people", row["_key"])], ["chat", "shop"])      # a mais nova primeiro

    def test_a_row_rebuilt_by_another_app_still_says_whose_it_is(self):
        """O passo relê o pedido guardado quando a pessoa muda: o último a mexer foi o cadastro, e a linha é da loja."""
        world = World(self, BOTH[0], files=STEPS)
        world.send("shop", {"id": 7, "status": "paid"}, type="orders/create")
        world.minutes(2)
        world.send("people", {"id": 1, "name": "Ana"}, type="customers/create")
        world.minutes(2)
        reader = self.reader(world)
        [row] = reader.rows("orders").rows
        self.assertEqual((row["names"], [(one["source"], one["columns"]) for one in reader.source("orders", row["_key"])]), ("Ana", [("people", []), ("shop", [])]))

    # Log
    def test_the_log_newest_first_by_node_and_by_run(self):
        world = World(self, PRICED, files=BROKEN)
        for number in range(1, 6):
            world.send("shop", {"id": number, "status": "paid"}, type="orders/create")
            world.minutes()
        reader = self.reader(world)
        whole = reader.logs("price")
        self.assertEqual([line["text"] for line in whole.rows], [f"looking at {number}" for number in (5, 4, 3, 2, 1)])
        self.assertEqual(set(whole.rows[0]), {"at", "level", "text", "node", "run"})
        self.assertEqual([line["text"] for page in self.pages(lambda after: reader.logs("price", after=after, limit=2)) for line in page],
                         [line["text"] for line in whole.rows])
        self.assertEqual(reader.logs("shop").rows, ())

    def test_the_log_of_one_run_only(self):
        world = self.ran(1)
        world.clock.pass_time(3 * 86400)
        world.engine.start_run("manual", "person")
        world.settle(300)
        reader = self.reader(world)
        one, two = (reader.logs(run=number).rows for number in (1, 2))
        self.assertEqual(({line["run"] for line in one}, {line["run"] for line in two}), ({1}, {2}))
        self.assertEqual({line["text"] for line in one}, {"run 1 started", "sheet ok, 1 row", "good ok, 1 row", "plans ok, 1 row", "copy ok, 1 row",
                                                          "run 1 finished"})

    # O último aviso
    def test_the_last_event_as_it_arrived_without_a_credential(self):
        world = World(self, ORDERS)
        world.send("shop", {"id": 1, "status": "new"}, type="orders/create")
        world.settle(60)
        world.clock.pass_time(60)
        world.send("shop", {"id": 2, "status": "paid", "verification_token": "s3cr3t", "customer": {"password": "s3cr3t", "name": "Ana"}},
                   type="orders/updated")
        world.minutes()
        sample = self.reader(world).sample("shop")
        self.assertEqual((sample["method"], sample["address"], sample["type"]), ("POST", "/in/shop", "orders/updated"))
        self.assertEqual(sample["body"], {"id": 2, "status": "paid", "verification_token": "(hidden)", "customer": {"password": "(hidden)", "name": "Ana"}})
        self.assertFalse([text for text in ("s3cr3t", TOKEN) if text in json.dumps(sample)])

    def test_a_source_that_racky_asks_shows_a_row_of_the_last_page(self):
        world = World(self, [source("sheet", start={"every": "5m"}), box("plans", "sheet", key=["email"])])
        world.fill([{"email": "ana@x.com", "plan": "gold"}, {"email": "bia@x.com", "plan": "free"}])
        world.minutes(6)
        sample = self.reader(world).sample("sheet")
        self.assertEqual((sample["table"], sample["body"]), ("rows", {"email": "ana@x.com", "plan": "gold"}))

    def test_a_source_that_got_nothing_yet(self):
        self.assertIsNone(self.reader(World(self, ORDERS)).sample("shop"))

    # Segurado
    def test_what_is_held_and_how_many(self):
        world = World(self, PRICED, files=BROKEN)
        for number in range(1, 6):
            world.send("shop", {"id": number, "status": "bad"}, type="orders/create")
        world.settle(600)
        [incident] = world.incidents().values()
        reader = self.reader(world)
        page = reader.held(incident["id"], limit=2)
        self.assertEqual((len(page.rows), page.total, bool(page.more)), (2, 5, True))
        self.assertEqual({(one["source"], one["text"]) for one in page.rows}, {("shop", "ZeroDivisionError: no price")})
        self.assertEqual({one["title"] for one in reader.held(incident["id"]).rows}, {f"Order {number}" for number in range(1, 6)})
        rows = [one["key"] for page in self.pages(lambda after: reader.held(incident["id"], after=after, limit=2)) for one in page]
        self.assertEqual(len(set(rows)), 5)

    def test_what_arrived_while_it_was_paused(self):
        world = World(self, ORDERS)
        world.engine.pause(True)
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create")
        world.settle(60)
        [one] = self.reader(world).held("paused").rows
        self.assertEqual((one["source"], one["title"]), ("shop", "orders/create"))

    def test_what_an_alert_said_newest_first_and_only_its_own(self):
        def when(status: str) -> dict[str, Any]:
            return {"from": "orders", "when": [{"rule": "one_of", "field": "status", "values": [status]}], "text": "Order {order_id} is " + status, "every": "15m"}
        world = World(self, ORDERS, alerts={"late": when("late"), "lost": when("lost")}, zone="UTC")
        for number, status in enumerate(("late", "lost", "late", "late")):
            world.send("shop", {"id": number, "status": status}, type="orders/create")
            world.minutes(16)
        reader = self.reader(world)
        self.assertEqual([one["text"] for one in reader.alerts("late").rows], ["Order 3 is late", "Order 2 is late", "Order 0 is late"])
        for limit in (1, 2, 3):
            said = [one["text"] for page in self.pages(lambda after: reader.alerts("late", after=after, limit=limit)) for one in page]
            self.assertEqual(said, ["Order 3 is late", "Order 2 is late", "Order 0 is late"], limit)

    # Lugar
    def test_a_place_that_does_not_answer_says_so_without_the_words_of_a_machine(self):
        world = World(self, ORDERS)
        world.rough = True
        reader = self.reader(world)
        world.faults.plan = lambda call, name, write: "fail"
        for ask in (lambda: reader.rows("orders"), lambda: reader.logs(), lambda: reader.sample("shop"), lambda: reader.held("x"),
                    lambda: reader.source("orders", "1")):
            with self.assertRaises(Problem) as no:
                ask()
            self.assertEqual((no.exception.text, no.exception.status), ("AWS did not answer. Try again.", 503))


if __name__ == "__main__":
    unittest.main()
