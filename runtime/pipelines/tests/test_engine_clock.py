"""O relógio: o que tem hora acontece uma vez só, com um relógio, com dois ou com o Mac fechado, e o que ficou parado anda de novo."""

from __future__ import annotations

import datetime as dt
import unittest

from racky.engine.clock import DEAD_LETTERS
from racky.ports import Unavailable
from tests.test_engine_world import AT, ORDERS, World, box, source

ROWS = [{"email": "ana@x.com", "plan": "gold"}]


def asking(**start) -> list[dict]:
    return [source("sheet", start=start), box("plans", "sheet", key=["email"])]


class Asking(unittest.TestCase):
    def world(self, **start) -> World:
        world = World(self, asking(**start))
        world.fill(ROWS)
        return world

    def asked(self, world: World) -> int:
        return len(world.code.did("fetch", "sheet"))

    def test_from_time_to_time(self):
        world = self.world(every="5m")
        world.minutes()
        self.assertEqual(self.asked(world), 1)  # ligou agora: já pergunta agora
        world.minutes(60)
        self.assertEqual(self.asked(world), 13)

    def test_at_an_hour(self):
        world = self.world(at="06:00", zone="America/Sao_Paulo")
        for hour, times in ((5, 0), (6, 1), (7, 1), (23, 1), (30, 2)):
            world.clock.at = dt.datetime(2033, 5, 18, tzinfo=dt.timezone(dt.timedelta(hours=-3))).timestamp() + hour * 3600 + 30
            world.minutes(2)
            self.assertEqual(self.asked(world), times, hour)

    def test_a_missed_schedule_runs_once(self):
        world = self.world(every="5m")
        world.minutes(2)
        world.clock.pass_time(3 * 3600)  # o Mac ficou fechado três horas
        world.minutes(3)
        self.assertEqual(self.asked(world), 2)
        self.assertIn("Missed 35 times, asking once", [line["text"] for line in world.log()])

    def test_two_clocks_never_ask_twice(self):
        world = self.world(every="5m")
        other, real = world.another(), world.state.put
        for name in ("source", "slot"):  # o outro relógio passa inteiro no meio deste, em dois lugares diferentes
            inside = [False]

            def meanwhile(part, key, data, **more):
                if part == name and not inside[0]:
                    inside[0] = True
                    other.tick()
                return real(part, key, data, **more)
            world.state.put = meanwhile
            before = self.asked(world)
            world.engine.tick()
            world.settle(30)
            world.state.put = real
            other.tick()
            world.settle(30)
            self.assertEqual((self.asked(world) - before, inside), (1, [True]))
            world.clock.pass_time(300)
        self.assertEqual(world.count("total").get("repeated"), None)

    def test_the_next_question_waits_for_the_one_before(self):
        world = self.world(every="5m")
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "fetch" else None
        world.minutes(31)
        self.assertEqual({key: doc["state"] for key, doc in world.state.dump("slot").items()}, {f"sheet@{AT}": "open"})
        world.code.wrong = lambda job: None
        world.minutes(20)
        self.assertEqual(len(world.box.rows("plans")), 1)

    def test_the_clock_dies_after_sending_the_question(self):
        world = self.world(every="5m")
        world.faults.crash_after(1)
        with self.assertRaises(BaseException) as died:
            world.engine.tick()
        self.assertEqual(type(died.exception).__name__, "Crash")
        world.restart()
        world.minutes(4)
        self.assertEqual((self.asked(world), len(world.box.rows("plans"))), (1, 1))


class GivenUp(unittest.TestCase):
    def test_messages_the_place_gave_up_come_back_after_the_repair(self):
        world = World(self, ORDERS)
        queue = world.place.queue
        for id in (1, 2):
            world.send("shop", {"id": id, "status": "paid"}, type="orders/create")
        queue.lost, queue.waiting = queue.waiting, []
        world.minutes(11)
        [incident] = world.incidents().values()
        self.assertEqual((incident["id"], incident["waiting"], incident["title"], len(incident["examples"])), (DEAD_LETTERS, 2, "Some messages were given up", 2))
        self.assertEqual(world.engine.release(DEAD_LETTERS), 2)
        world.minutes(11)
        self.assertEqual((len(world.box.rows("orders")), world.incidents()), (2, {}))


class Parts(unittest.TestCase):
    def test_a_part_that_fails_does_not_stop_the_others(self):
        world = World(self, [*ORDERS, *asking(every="5m")])
        world.rough = True
        world.fill(ROWS)
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create")
        world.settle()

        def down():
            raise Unavailable("no answer")
        world.place.queue.depth = down
        with self.assertRaisesRegex(Unavailable, "no answer"):  # o lugar precisa saber que não foi inteiro
            world.engine.tick()
        world.settle(60)
        self.assertEqual((world.count()["events"], len(world.box.rows("plans"))), (1, 1))

    def test_it_says_that_it_is_alive_and_which_code_runs(self):
        world = World(self, ORDERS)
        world.place.info["version"] = "abc"
        world.restart()
        world.minutes(3)
        self.assertEqual({**world.state.dump("meta")["health"], "looked": 0}, {"at": AT + 180, "version": "abc", "looked": 0})


class Tidy(unittest.TestCase):
    def test_old_files_leave_the_mac(self):
        world = World(self, ORDERS, name="mac")
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create", id="old")
        world.minutes()
        for day in range(91):
            world.clock.pass_time(86400)
            if day == 60:
                world.send("shop", {"id": 2, "status": "paid"}, type="orders/create", id="new")
            world.minutes()
        self.assertEqual([name for name in world.place.files.all if name.startswith("raw/")], ["raw/shop/2033-07-18/new.json"])
        self.assertEqual(world.state.dump("seen:shop"), {})  # venceram
        self.assertEqual([part for part, _ in world.state.all if part.startswith("seen:")], [])  # e o Mac apagou
        self.assertEqual(len(world.box.rows("orders")), 2)


if __name__ == "__main__":
    unittest.main()
