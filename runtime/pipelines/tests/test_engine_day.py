"""O dia de uma corrida e o de um evento, no fuso do pipeline: refazer na semana que vem a coleta de hoje corrige a de hoje."""

from __future__ import annotations

import unittest

from tests.test_engine_limit import ZONE, at
from tests.test_engine_world import World, box, source, step

DATED = {"steps.py": "def dated(row, ctx):\n    return {**row, 'collected_on': str(ctx.day)}\n"}
RUNS = [source("sheet", start={}), step("dated", "sheet"), box("prices", "dated", key=["email", "collected_on"])]


class Runs(unittest.TestCase):
    def world(self) -> World:
        world = World(self, RUNS, mode="runs", zone=ZONE, files=DATED, schedule={"at": "23:59"})
        world.clock.at = at(23, 23, 50)
        world.fill([{"email": "ana@x.com", "plan": "old"}])
        return world

    def days(self, world: World, run: int) -> set[str]:
        """O dia que cada pedido desta corrida levou."""
        return {job["day"] for job in world.code.jobs if job.get("run") == run}

    def table(self, world: World) -> dict[str, str]:
        return {row["collected_on"]: row["plan"] for row in world.box.rows("prices")}

    def test_it_is_the_day_of_the_schedule_even_after_midnight(self):
        world = self.world()
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "fetch" and world.clock.at < at(24, 0) else None
        world.minutes(30)
        self.assertEqual((self.table(world), self.days(world, 1)), ({"2033-05-23": "old"}, {"2033-05-23"}))
        self.assertEqual(sorted({job["do"] for job in world.code.jobs if job.get("run") == 1}), ["count", "fetch", "prepare", "step", "write"])

    def test_a_missed_schedule_is_of_its_own_day(self):
        world = self.world()
        world.minutes()
        world.clock.at = at(24, 9)  # o Mac ficou fechado a noite inteira
        world.minutes(3)
        self.assertEqual(self.table(world), {"2033-05-23": "old"})

    def test_repaired_or_replayed_a_week_later_it_corrects_the_same_day(self):
        world = self.world()
        good = DATED["steps.py"]
        (world.folder / "steps.py").write_text("def dated(row, ctx):\n    return row['nope']\n")
        world.minutes(12)
        run = next(iter(world.state.dump("run").values()))
        self.assertEqual((run["state"], run["day"]), ("failed", "2033-05-23"))
        world.clock.at = at(30, 10)
        (world.folder / "steps.py").write_text(good)
        world.engine.resume(1)
        world.settle(60)
        self.assertEqual((self.table(world)["2033-05-23"], self.days(world, 1)), ("old", {"2033-05-23"}))
        (world.folder / "steps.py").write_text(good.replace("**row,", "**row, 'plan': 'new',"))
        number = world.engine.replay(1)
        world.settle(60)
        self.assertEqual((self.table(world)["2033-05-23"], self.days(world, number)), ("new", {"2033-05-23"}))

    def test_one_that_a_person_starts_is_of_today(self):
        world = self.world()
        world.clock.at = at(24, 0, 1)  # três da manhã em UTC, e já é outro dia em São Paulo
        number = world.engine.start_run("person")
        world.settle(60)
        self.assertEqual(self.days(world, number), {"2033-05-24"})

    def test_what_arrived_before_midnight_is_of_that_day(self):
        world = World(self, [source("shop", tables=["orders"]), step("dated", "shop"), box("orders", "dated", key=["order_id"])], mode="runs", zone=ZONE,
                      files=DATED)
        world.clock.at = at(23, 23, 59) + 30
        world.send("shop", {"id": 1}, type="orders/create")
        world.settle(600)
        self.assertEqual([row["collected_on"] for row in world.box.rows("orders")], ["2033-05-23"])

    def test_what_arrived_on_two_days_is_of_two_runs(self):
        """Um pedido chega antes da meia-noite e outro logo depois, antes de a corrida do primeiro abrir. E o que esperou uma pausa é do dia em que chegou."""
        world = World(self, [source("shop", tables=["orders"]), step("dated", "shop"), box("orders", "dated", key=["order_id"])], mode="runs", zone=ZONE,
                      files=DATED)
        world.clock.at = at(23, 23, 59) + 30
        for id in (1, 2):
            world.send("shop", {"id": id}, type="orders/create")
            world.clock.pass_time(31)
        world.place.queue.waiting.reverse()  # a fila não promete ordem
        world.settle(600)
        world.engine.pause(True)
        for id in (3, 4):
            world.clock.at = at(22 + id, 10)
            world.send("shop", {"id": id}, type="orders/create")
            world.minutes()
        world.clock.at = at(28, 9)
        world.engine.pause(False)
        world.settle(600)
        self.assertEqual({row["order_id"]: row["collected_on"] for row in world.box.rows("orders")},
                         {"1": "2033-05-23", "2": "2033-05-24", "3": "2033-05-25", "4": "2033-05-26"})


class Live(unittest.TestCase):
    def test_each_event_has_its_own_day(self):
        """Dois avisos no mesmo lote, um de cada lado da meia-noite; o dia é o de quando aconteceu, não o de quando chegou aqui."""
        nodes = [source("shop", tables=["orders"]), step("dated", "shop"), box("orders", "dated", key=["order_id"]), box("log", "dated", how="append")]
        world = World(self, nodes, zone=ZONE, files=DATED)
        world.clock.at = at(24, 0, 5)
        world.send("shop", {"id": 1}, type="orders/create", at=at(23, 23, 59))
        world.send("shop", {"id": 2}, type="orders/create", at=at(24, 0, 1))
        world.minutes()
        self.assertEqual({row["order_id"]: row["collected_on"] for row in world.box.rows("orders")}, {"1": "2033-05-23", "2": "2033-05-24"})
        # Um arquivo com {date} no nome recebe só as linhas do dia dele
        self.assertEqual({job["day"]: [row["order_id"] for row in job["batch"]["rows"]] for job in world.code.did("write", "log")},
                         {"2033-05-23": ["1"], "2033-05-24": ["2"]})

    def test_the_numbers_of_the_day_turn_at_the_same_midnight(self):
        world = World(self, [source("shop", tables=["orders"]), box("orders", "shop", key=["order_id"])], zone=ZONE)
        for hour, id in ((22, 1), (24, 2)):
            world.clock.at = at(23, 0) + hour * 3600
            world.send("shop", {"id": id}, type="orders/create")
            world.minutes()
        self.assertEqual([world.count(f"day:2033-05-{day}")["events"] for day in (23, 24)], [1, 1])


if __name__ == "__main__":
    unittest.main()
