"""O que ficou segurado: jogar fora de vez, ou mandar de novo só o que falta."""

from __future__ import annotations

import unittest

from tests.memory_place import Crash
from tests.test_engine_flush import sent
from tests.test_engine_world import FILES, ORDERS, World, box, check, source, step

PRICE = {"price.py": "def price(row):\n    if row['status'] == 'broken':\n        raise ZeroDivisionError('no price')\n    return row\n"}


class Discard(unittest.TestCase):
    def broken(self, many: int = 3) -> tuple[World, str]:
        world = World(self, [source("shop"), step("price", "shop", code="price.py"), box("orders", "price", key=["order_id"])], files=PRICE)
        for id in range(many):
            world.send("shop", {"id": id + 1, "status": "broken"}, type="orders/create")
        world.settle()
        world.minutes()
        return world, world.incidents()["Price stopped on an error"]["id"]

    def test_it_is_gone_for_good_and_the_log_says_who_asked(self):
        world, incident = self.broken()
        self.assertEqual((world.held(), world.count()), (3, {"events": 3, "held": 3}))
        self.assertEqual(world.engine.discard(incident, "Gabriel"), 3)
        world.minutes()
        self.assertEqual((world.held(), world.incidents(), world.count(), {one["state"] for one in world.feed()}), (0, {}, {"events": 3}, {"ignored"}))
        self.assertIn("Gabriel discarded 3 rows: Price stopped on an error", [line["text"] for line in world.log()])
        (world.folder / "price.py").write_text("def price(row):\n    return row\n")
        self.assertEqual((world.engine.discard(incident), world.engine.release(incident)), (0, 0))
        world.minutes()
        self.assertEqual(world.box.rows("orders"), [])

    def test_sent_again_and_then_discarded_is_one_of_the_two(self):
        """A pessoa solta, muda de ideia e joga fora enquanto as mensagens ainda estão na fila."""
        world, incident = self.broken()
        (world.folder / "price.py").write_text("def price(row):\n    return row\n")
        self.assertEqual((world.engine.release(incident), world.engine.discard(incident)), (3, 3))
        world.minutes()
        self.assertEqual((world.box.rows("orders"), world.held(), world.incidents(), world.count(), world.place.queue.waiting), ([], 0, {}, {"events": 3}, []))

    def test_dying_at_any_moment_counts_each_row_once(self):
        world, incident = self.broken()
        world.faults.restart()
        world.engine.discard(incident)
        for how in ("crash", "crash_after"):
            for call in range(1, world.faults.calls + 1):
                with self.subTest(how=how, call=call):
                    again, incident = self.broken()
                    again.faults.restart()
                    again.faults.plan = lambda n, name, write: how if n == call else None
                    with self.assertRaises(Crash):
                        again.engine.discard(incident)
                    again.restart()
                    again.clock.pass_time(400)
                    again.engine.discard(incident)
                    again.minutes(12)  # quem morreu não avisou o relógio de que há o que somar: ele vê na olhada inteira de cada 10 minutos
                    self.assertEqual((again.held(), again.incidents(), again.count()), (0, {}, {"events": 3}))

    def test_the_messages_nobody_could_work_on_are_only_sent_again(self):
        with self.assertRaisesRegex(ValueError, "^These can only be sent again.$"):
            World(self, ORDERS).engine.discard("dead-letters")


class SendAgain(unittest.TestCase):
    def test_only_the_rows_the_destination_refused(self):
        world = World(self, ORDERS)
        world.code.wrong = lambda job: {"kind": "stop", "text": "Too long."} if job["do"] == "write" and any(row.get("status") == "bad" for row in sent(job)) else None
        for id in range(8):
            world.send("shop", {"id": id, "status": "bad" if id in (2, 5) else "paid"}, type="orders/create")
        world.settle()
        world.minutes()
        [incident] = world.incidents().values()
        self.assertEqual((len(world.box.rows("orders")), incident["waiting"]), (6, 2))
        world.code.wrong = lambda job: None
        world.code.jobs.clear()
        self.assertEqual(world.engine.release(incident["id"]), 2)
        world.minutes()
        self.assertEqual(sorted(row["order_id"] for job in world.code.did("write", "orders") for row in sent(job)), ["2", "5"])
        self.assertEqual((len(world.box.rows("orders")), world.held(), world.incidents()), (8, 0, {}))

    def test_a_refused_row_can_be_discarded_too(self):
        world = World(self, ORDERS)
        world.code.wrong = lambda job: {"kind": "stop", "text": "Too long."} if job["do"] == "write" and any(row.get("status") == "bad" for row in sent(job)) else None
        for id, status in ((1, "paid"), (2, "bad")):
            world.send("shop", {"id": id, "status": status}, type="orders/create")
        world.settle()
        world.minutes()
        [incident] = world.incidents().values()
        self.assertEqual(world.engine.discard(incident["id"]), 1)
        world.minutes()
        self.assertEqual((world.held(), world.incidents(), world.count().get("held")), (0, {}, None))


class TwoReasons(unittest.TestCase):
    """Duas linhas ruins que chegaram juntas, cada uma por um motivo: são duas esperas, e tirar uma não pode prender a outra."""

    RULE = {"rule": "one_of", "field": "plan", "values": ["gold", "free"]}
    SHEET = FILES["connectors/sheet/connector.json"].replace('"plan": {', '"plan": {"needed": true, ')

    def held(self) -> tuple[World, list[str]]:
        world = World(self, [source("sheet", start={"every": "5m"}), check("real", "sheet", rules=[self.RULE]), box("plans", "real", key=["email"])],
                      files={"connectors/sheet/connector.json": self.SHEET})
        world.fill([{"email": "ana@x.com", "plan": "gold"}, {"email": "bia@x.com"}, {"email": "cid@x.com", "plan": "blue"}])
        world.minutes(2)
        self.assertEqual([one["waiting"] for one in world.incidents().values()], [1, 1])
        return world, [one["id"] for one in world.incidents().values()]

    def test_both_can_be_discarded(self):
        for order in (1, -1):
            world, incidents = self.held()
            for incident in incidents[::order]:
                self.assertEqual(world.engine.discard(incident), 1)
                world.minutes()
            self.assertEqual((world.held(), world.incidents(), world.count()), (0, {}, {"events": 3, "rows": 1}))

    def test_both_can_be_sent_again(self):
        for order in (1, -1):
            world, incidents = self.held()
            (world.folder / "connectors/sheet/connector.json").write_text(FILES["connectors/sheet/connector.json"])
            world.nodes = [{**node, "rules": [{"rule": "present", "field": "email"}]} if node["id"] == "real" else node for node in world.nodes]
            world.restart()
            for incident in incidents[::order]:
                self.assertEqual(world.engine.release(incident), 1)
                world.minutes()
            self.assertEqual((world.held(), world.incidents(), world.count()), (0, {}, {"events": 3, "rows": 3}))
            self.assertEqual(sorted((row["email"], row.get("plan")) for row in world.box.rows("plans")),
                             [("ana@x.com", "gold"), ("bia@x.com", None), ("cid@x.com", "blue")])


if __name__ == "__main__":
    unittest.main()
