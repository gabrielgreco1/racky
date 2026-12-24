"""O destino: fora do ar, devagar ou recusando uma linha, ele nunca faz um evento falhar, e nada fica para trás."""

from __future__ import annotations

import json
import unittest

from tests.test_engine_world import FILES, ORDERS, PEOPLE, World, box, source, step


def sent(job: dict) -> list[dict]:
    return job["batch"]["rows"]


class Down(unittest.TestCase):
    def test_a_destination_that_is_down_never_makes_events_fail(self):
        world = World(self, ORDERS)
        world.code.wrong = lambda job: {"kind": "retry", "text": "Connection refused."} if job["do"] in ("write", "prepare") else None
        for status in ("paid", "packed", "shipped"):
            for id in range(5):
                self.assertEqual(world.send("shop", {"id": id, "status": status}, type="orders/updated").status, 200)
            world.minutes()
        self.assertEqual(world.count(), {"events": 15, "rows": 15})
        self.assertEqual((world.held(), world.incidents(), {one["state"] for one in world.feed()}), (0, {}, {"ok"}))
        card = world.state.dump("node")["orders"]
        self.assertEqual((card["state"], card["text"]), ("waiting", "Waiting for Box"))
        world.minutes(60)
        self.assertEqual({title: (one["text"], one["waiting"]) for title, one in world.incidents().items()}, {"Box is not answering": ("Connection refused.", 0)})
        self.assertLess(len(world.code.did("prepare", "orders")), 12)
        world.code.wrong = lambda job: None
        world.minutes(16)
        self.assertEqual({row["status"] for row in world.box.rows("orders")}, {"shipped"})
        self.assertEqual((world.incidents(), world.left(), world.state.dump("node")["orders"]["state"]), ({}, [], "ok"))

    def test_it_waits_longer_each_time_and_as_long_as_it_asks(self):
        world, tried = World(self, ORDERS), []
        def down(job):
            if job["do"] == "prepare":
                tried.append(world.clock.at)
                return {"kind": "retry", "after": 1200 if len(tried) == 7 else None}
        world.code.wrong = down
        world.send("shop", {"id": 1}, type="orders/create")
        world.settle()
        for _ in range(500):
            world.clock.pass_time(15)
            world.engine.tick()
            world.settle()
        self.assertEqual([round(b - a) for a, b in zip(tried, tried[1:])][:8], [30, 60, 120, 240, 480, 900, 1200, 900])

    def test_one_destination_down_does_not_stop_the_other(self):
        world = World(self, [source("shop"), box("first", "shop", key=["order_id"]), box("second", "shop", key=["order_id"])])
        world.code.wrong = lambda job: {"kind": "retry"} if job["node"]["id"] == "first" else None
        world.send("shop", {"id": 1}, type="orders/create")
        world.settle()
        self.assertEqual((world.box.rows("first"), len(world.box.rows("second"))), ([], 1))

    def test_nothing_to_do_costs_nothing(self):
        """Um relógio que lista a pasta de cada destino a cada minuto vira uma conta no fim do mês."""
        world = World(self, ORDERS)
        world.send("shop", {"id": 1}, type="orders/create")
        world.minutes(2)
        world.faults.restart()
        world.engine.tick()
        self.assertEqual(world.faults.names["files.list"], 0)
        self.assertLess(world.faults.calls, 20, world.faults.names)


class Refused(unittest.TestCase):
    def refusing(self, *words: str) -> World:
        world = World(self, ORDERS)
        world.code.wrong = lambda job: {"kind": "stop", "text": "Too long for this column."} if job["do"] == "write" and any(
            row.get("status") in words for row in sent(job)) else None
        world.send("shop", {"id": 0, "status": "paid"}, type="orders/create")
        world.settle()
        return world

    def test_a_refused_row_does_not_stop_the_others(self):
        world = self.refusing("bad")
        for id in range(1, 40):
            world.send("shop", {"id": id, "status": "bad" if id in (7, 23) else "paid"}, type="orders/create")
        world.settle()
        world.minutes()
        self.assertEqual((len(world.box.rows("orders")), world.held(), world.left()), (38, 2, []))
        incident = world.incidents()["Orders stopped on an error" if "Orders stopped on an error" in world.incidents() else "Box stopped on an error"]
        self.assertEqual((incident["waiting"], incident["text"], incident["node"]), (2, "Too long for this column.", "orders"))
        self.assertEqual(world.count()["held"], 2)

        world.send("shop", {"id": 7, "status": "shipped"}, type="orders/updated")  # a linha recusada mudou enquanto esperava
        world.settle()
        world.code.wrong = lambda job: None
        self.assertEqual(world.engine.release(incident["id"]), 2)
        world.minutes(2)
        rows = {row["order_id"]: row["status"] for row in world.box.rows("orders")}
        self.assertEqual((len(rows), rows["7"], rows["23"]), (40, "shipped", "bad"))
        self.assertEqual((world.held(), world.incidents(), world.count()["events"], world.count().get("held")), (0, {}, 41, None))

    def test_when_everything_is_refused_the_problem_is_not_the_rows(self):
        world = World(self, ORDERS)
        world.code.wrong = lambda job: {"kind": "stop", "text": "No permission."} if job["do"] == "write" else None
        for id in range(30):
            world.send("shop", {"id": id}, type="orders/create")
        world.minutes(3)
        self.assertEqual((world.held(), len(world.left()) > 0), (0, True))
        self.assertEqual([one["text"] for one in world.incidents().values()], ["No permission."])
        self.assertLess(len(world.code.did("write", "orders")), 40)
        world.code.wrong = lambda job: None
        world.minutes(5)
        self.assertEqual((len(world.box.rows("orders")), world.incidents()), (30, {}))

    def test_a_destination_that_broke_after_working_gives_the_rows_back(self):
        """Com uma linha só por vez não dá para saber de quem é a culpa: a primeira é separada, a segunda já diz que é o destino."""
        world = self.refusing()
        world.code.wrong = lambda job: {"kind": "stop", "text": "No permission."} if job["do"] == "write" else None
        for id in range(1, 5):
            world.send("shop", {"id": id}, type="orders/create")
            world.settle()
            world.minutes()
        self.assertEqual((world.held(), len(world.incidents())), (1, 1))
        world.code.wrong = lambda job: None
        world.minutes(10)
        self.assertEqual((len(world.box.rows("orders")), world.held(), world.incidents()), (5, 0, {}))


class Rhythm(unittest.TestCase):
    def test_a_destination_with_a_price_per_write_has_a_rhythm(self):
        app = json.loads(FILES["connectors/box/connector.json"])
        app["writes"]["every"] = "2m"
        world = World(self, ORDERS, files={"connectors/box/connector.json": json.dumps(app)})
        for id in range(12):
            world.send("shop", {"id": id}, type="orders/create")
            world.minutes()
        world.minutes(3)
        self.assertEqual(len(world.box.rows("orders")), 12)
        self.assertLessEqual(len(world.code.did("write", "orders")), 8)
        flush = world.engine.flush
        times = [flush._time(world.engine.pipeline.node("orders"), {"last": world.clock.at - ago, "size": size}) for ago, size in (
            (119, 0), (121, 0), (121, 100_000), (241, 100_000), (3599, 10 ** 9), (3601, 10 ** 9))]
        self.assertEqual(times, [False, True, False, True, False, True])


class Columns(unittest.TestCase):
    def test_new_columns_are_prepared_before_the_rows(self):
        world = World(self, PEOPLE)
        world.send("shop", {"id": 1, "email": "ana@x.com", "phone": None})
        world.settle()
        world.send("shop", {"id": 1, "email": "ana@x.com", "name": "Ana"})
        world.send("shop", {"id": 1, "email": "ana@x.com", "name": "Bia"})
        world.settle()
        self.assertEqual([sorted(job["table"]["columns"]) for job in world.code.did("prepare", "people")], [
            ["customer_id", "email", "shop_id"], ["customer_id", "email", "name", "shop_id"]])
        self.assertNotIn("phone", world.box.rows("people")[0])  # só veio vazio: ninguém sabe ainda que tipo ele tem

    def test_a_column_that_changes_type(self):
        world = World(self, [source("shop"), step("loose", "shop", code="loose.py"), box("orders", "loose", key=["order_id"])], files={
            "loose.py": "def loose(row):\n    return {**row, 'note': {'1': 5, '2': 5.5, '3': 'text', '4': 7}[row['order_id']]}\n"})
        seen = []
        for id in range(1, 5):
            world.send("shop", {"id": id}, type="orders/create")
            world.settle()
            seen.append(world.box.columns("orders")["note"])
        self.assertEqual(seen, ["integer", "decimal", "text", "text"])  # só alarga: o que já foi gravado continua cabendo
        self.assertEqual([row["note"] for row in world.box.rows("orders")], [5, "5.5", "text", "7"])

    def test_how_many_rows_the_table_has(self):
        world = World(self, ORDERS)
        for id in (1, 2, 3):
            world.send("shop", {"id": id}, type="orders/create")
        world.minutes()
        world.clock.pass_time(60)
        world.send("shop", {"id": 1}, type="orders/delete")
        world.minutes(2)
        self.assertEqual((world.count("dest:orders")["rows"], world.count("dest:orders")["written"]), (2, 4))

    def test_a_count_that_failed_is_made_again_without_waiting_for_new_rows(self):
        world = World(self, ORDERS)
        world.code.wrong = lambda job: {"kind": "retry", "text": "Too busy."} if job["do"] == "count" else None
        world.send("shop", {"id": 1}, type="orders/create")
        world.minutes(2)
        written = world.count("dest:orders")["at"]
        self.assertEqual(world.count("dest:orders")["rows"], 1)  # sem saber, vale o que foi gravado
        world.box.clear()
        world.code.wrong = lambda job: None
        world.minutes(12)
        self.assertEqual((world.state.dump("count")["dest:orders"]["rows"], world.count("dest:orders")["at"]), (0, written))
        self.assertEqual(len(world.code.did("count", "orders")), 2)


if __name__ == "__main__":
    unittest.main()
