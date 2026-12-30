"""O teto do dia: quem para é o trabalho, nunca o endereço, e nada do que chegou se perde."""

from __future__ import annotations

import datetime as dt
import unittest
import zoneinfo

from racky.engine.hold import LIMIT
from tests.test_engine_world import ORDERS, World, box, source

ZONE = "America/Sao_Paulo"


def at(day: int, hour: int, minute: int = 0) -> float:
    return dt.datetime(2033, 5, day, hour, minute, tzinfo=zoneinfo.ZoneInfo(ZONE)).timestamp()


class Limit(unittest.TestCase):
    def world(self, limit: int = 5, nodes=ORDERS, **more) -> World:
        world = World(self, nodes, limits={"events_per_day": limit}, zone=ZONE, **more)
        world.clock.at = at(18, 20)
        return world

    def orders(self, world: World, first: int, last: int) -> list[int]:
        return [world.send("shop", {"id": id}, type="orders/create", at=world.clock.at + id / 100).status for id in range(first, last)]

    def test_the_address_answers_and_what_came_waits_for_the_next_day(self):
        for place in ("aws", "gcp", "azure", "mac"):
            world = self.world(name=place)
            self.assertEqual(self.orders(world, 0, 8), [200] * 8)
            world.minutes(2)
            self.assertEqual((len(world.box.rows("orders")), world.place.queue.waiting), (5, []))
            paused = world.state.dump("meta")["paused"]
            self.assertEqual((paused["why"], paused["until"]), (LIMIT, at(19, 0)))
            self.assertEqual((world.count("used:2033-05-18"), world.incidents()), ({"used": 5}, {}))
            self.assertEqual(self.orders(world, 8, 9), [200])  # o endereço continua de pé, e o que chega também espera
            world.clock.at = at(18, 23, 58)
            world.minutes(1)
            self.assertEqual(len(world.box.rows("orders")), 5)
            world.clock.at = at(19, 0)  # a meia-noite de São Paulo, três da manhã em UTC
            world.minutes(2)
            self.assertEqual((len(world.box.rows("orders")), world.count("used:2033-05-19"), world.count()["events"]), (9, {"used": 4}, 9))
            self.assertNotIn("paused", world.state.dump("meta"))
            self.assertEqual(world.state.dump("held:paused"), {})

    def test_the_person_lets_more_go_through_today(self):
        world = self.world()
        self.orders(world, 0, 12)
        world.minutes(2)
        self.assertEqual(len(world.box.rows("orders")), 5)
        world.engine.pause(False)
        world.minutes(2)
        self.assertEqual((len(world.box.rows("orders")), world.state.dump("meta")["paused"]["why"]), (10, LIMIT))
        world.engine.pause(False)
        world.minutes(2)
        self.assertEqual((len(world.box.rows("orders")), "paused" in world.state.dump("meta")), (12, False))

    def test_a_person_who_paused_is_not_turned_on_by_midnight(self):
        world = self.world()
        world.engine.pause(True)
        self.assertEqual(self.orders(world, 0, 8), [200] * 8)
        world.clock.at = at(19, 1)
        world.minutes(2)
        self.assertEqual((world.box.rows("orders"), world.state.dump("meta")["paused"]["why"]), ([], "person"))
        world.engine.pause(False)
        world.minutes(2)
        self.assertEqual((len(world.box.rows("orders")), "used:2033-05-18" in world.state.dump("count")), (5, False))

    def test_nothing_is_asked_and_no_run_starts_until_midnight(self):
        nodes = [source("shop"), source("sheet", start={"every": "5m"}), box("orders", "shop", key=["order_id"]), box("plans", "sheet", key=["email"])]
        world = self.world(2, nodes)
        self.orders(world, 0, 3)
        world.minutes(2)
        asked = len(world.code.did("fetch", "sheet"))
        world.minutes(30)
        self.assertEqual(len(world.code.did("fetch", "sheet")), asked)
        world = self.world(3, [source("sheet", start={}), box("plans", "sheet", key=["email"])], mode="runs", schedule={"every": "1h"})
        world.minutes(200)
        self.assertEqual(len(world.state.dump("run")), 2)  # cada corrida são dois trabalhos: a segunda parou no meio
        world.clock.at = at(19, 0)
        world.minutes(2)
        self.assertEqual({run["id"]: run["state"] for run in world.state.dump("run").values() if run["id"] < 3}, {1: "done", 2: "done"})

    def test_a_busy_day_does_not_write_the_count_for_every_event(self):
        world = self.world(20_000)
        self.orders(world, 0, 100)
        added, real = [], world.state.add
        world.state.add = lambda part, key, amounts, **more: (added.append(key), real(part, key, amounts, **more))[1]
        world.settle()
        self.assertEqual((len(world.box.rows("orders")), sum(key.startswith("used:") for key in added)), (100, 5))


if __name__ == "__main__":
    unittest.main()
