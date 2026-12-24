"""O app mudou o que manda: o motor nota, diz o que mudou e guarda o que veio torto para passar de novo depois do conserto."""

from __future__ import annotations

import json
import unittest

from racky.engine.shape import similar
from tests.test_engine_world import FILES, ORDERS, World, box, source

SHOP = FILES["connectors/shop/connector.json"]


class AnAppThatChanged(unittest.TestCase):
    def order(self, world: World, id: int, **fields) -> None:
        world.send("shop", {"id": id, "status": "paid", **fields}, type="orders/create")
        world.settle()

    def usual(self) -> World:
        world = World(self, ORDERS)
        for id in range(30):
            self.order(world, id, amount="10.00", customer={"name": "Ana"})
        world.minutes()
        self.assertEqual(world.incidents(), {})
        return world

    def test_a_field_that_changed_its_name(self):
        world = self.usual()
        for id in range(30, 34):
            self.order(world, id, total_amount="20.00", shipped_at="2033-05-18")
        world.minutes()
        self.assertEqual(world.incidents(), {})  # quatro ainda pode ser acaso
        for id in range(34, 37):
            self.order(world, id, total_amount="20.00", shipped_at="2033-05-18")
            world.minutes()
        incident = world.incidents()["Shop stopped sending amount"]
        self.assertEqual((incident["kind"], incident["node"], incident["field"], incident["before"], incident["similar"]), (
            "shape", "shop", "amount", "10.00", [{"field": "total_amount", "value": "20.00"}]))
        # Nada parou: os pedidos estão no banco, só sem o valor, e os que vieram tortos esperam o conserto.
        self.assertEqual((len(world.box.rows("orders")), world.count()["events"], incident["waiting"], world.held(), world.count()["held"]), (37, 37, 7, 7, 7))

        (world.folder / "connectors/shop/connector.json").write_text(SHOP.replace('"amount": {', '"amount": {"from": "amount|total_amount", '))
        world.restart()
        self.assertEqual(world.engine.release(incident["id"]), 7)
        world.minutes(2)
        self.assertEqual([row["amount"] for row in world.box.rows("orders")].count("20.00"), 7)
        self.assertEqual((world.incidents(), world.held(), world.count()), ({}, 0, {"events": 37, "rows": 37}))

    def test_a_field_that_cannot_be_read_any_more(self):
        world = self.usual()
        for id in range(30, 35):
            self.order(world, id, amount={"value": 20, "currency": "BRL"})
        world.minutes()
        [incident] = world.incidents().values()
        self.assertEqual((incident["title"], incident["waiting"]), ("amount from Shop cannot be read", 5))

    def test_a_field_that_comes_and_goes_is_not_a_change(self):
        world = World(self, ORDERS)
        for id in range(60):
            self.order(world, id, **({"amount": "10.00"} if id % 10 else {}))
        for id in range(60, 70):
            self.order(world, id)
        world.minutes()
        self.assertEqual(world.incidents(), {})

    def test_the_field_came_back(self):
        world = self.usual()
        for id in range(30, 36):
            self.order(world, id)
        world.minutes()
        [incident] = world.incidents().values()
        self.order(world, 36, amount="5.00")
        world.minutes()
        self.assertEqual(world.engine.release(incident["id"]), 6)
        world.minutes(2)
        self.assertEqual((world.incidents(), world.count()["events"]), ({}, 37))

    def test_a_page_counts_each_row_and_is_kept_once(self):
        world = World(self, [source("sheet", start={"every": "5m"}), box("plans", "sheet", key=["email"])])
        rows = [{"email": f"p{n}@x.com", "plan": "gold"} for n in range(40)]
        world.fill(rows)
        world.minutes()
        world.fill([*rows, *({"email": f"q{n}@x.com", "level": "gold"} for n in range(8))])
        world.minutes(6)
        [incident] = world.incidents().values()
        self.assertEqual((incident["title"], incident["waiting"], incident["similar"]), ("Sheet stopped sending plan", 1, [{"field": "level", "value": "gold"}]))


class Similar(unittest.TestCase):
    def test_only_what_looks_like_it(self):
        new = {"order.total": "19.90", "total_price_v2": "20.00", "note": "total price", "id": "x", "paid": True, "customer.email": "ana@x.com"}
        self.assertEqual([one["field"] for one in similar("total_price", "10.00", new)], ["total_price_v2", "order.total"])
        self.assertEqual([one["field"] for one in similar("contact_email", "bia@x.com", new)], ["customer.email"])
        self.assertEqual(similar("status", "paid", new), [])
        self.assertEqual([one["field"] for one in similar("status", "total price", new)], ["note"])


if __name__ == "__main__":
    unittest.main()
