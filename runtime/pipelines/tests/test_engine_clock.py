"""O relógio: o que tem hora acontece uma vez só, com um relógio, com dois ou com o Mac fechado, e o que ficou parado anda de novo."""

from __future__ import annotations

import collections
import datetime as dt
import unittest

from racky.engine.clock import DEAD, DEAD_LETTERS
from racky.ports import Unavailable
from tests.test_engine_world import AT, ORDERS, World, box, source, step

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
        self.assertEqual([key for key in world.state.dump("slot") if key.startswith("sheet")], [f"sheet@{AT}"])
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


class AheadAndBack(unittest.TestCase):
    """A pessoa pôs a data do Mac um ano para a frente, para testar outra coisa, e voltou: o que foi marcado naquela hora não espera um ano."""

    def travel(self, world: World) -> None:
        world.minutes(2)
        world.clock.at += 365 * 86400
        world.minutes(2)
        world.clock.at -= 365 * 86400

    def test_it_goes_on_asking_and_the_newest_wins(self):
        world = World(self, asking(every="5m"))
        world.fill(ROWS)
        self.travel(world)
        asked = len(world.code.did("fetch", "sheet"))
        world.fill([{"email": "ana@x.com", "plan": "silver"}])
        world.minutes(6)
        self.assertEqual(len(world.code.did("fetch", "sheet")), asked + 2)
        self.assertEqual([row["plan"] for row in world.box.rows("plans")], ["silver"])

    def test_the_run_of_the_next_day_is_there(self):
        sheet = {name: value for name, value in source("sheet").items() if name != "start"}
        world = World(self, [sheet, box("plans", "sheet", key=["email"])], mode="runs", schedule={"at": "08:00", "zone": "America/Sao_Paulo"})
        world.fill(ROWS)
        self.travel(world)
        before = len(world.code.did("fetch", "sheet"))
        for _ in range(3):
            world.minutes(2)
            world.clock.at += 86400
        self.assertEqual(len(world.code.did("fetch", "sheet")), before + 2)

    def test_a_destination_that_was_resting(self):
        world = World(self, ORDERS)
        world.minutes(2)
        world.clock.at += 365 * 86400
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "write" else None
        world.send("shop", {"id": 1, "order_id": 1}, type="orders/create")
        world.settle()
        world.code.wrong = lambda job: None
        world.clock.at -= 365 * 86400
        world.minutes(3)
        self.assertEqual(len(world.box.rows("orders")), 1)


class Nothing(unittest.TestCase):
    """Um relógio de minuto em minuto que lê e lista a cada batida vira uma conta no fim do mês."""

    def test_nothing_to_do_is_three_reads(self):
        live = [source("shop"), source("sheet", start={"every": "15m"}), box("orders", "shop", key=["order_id"]), box("plans", "sheet", key=["email"])]
        runs = [source("sheet", start={}), box("plans", "sheet", key=["email"])]
        for place in ("aws", "gcp", "azure", "mac"):
            for mode, nodes, more in (("live", live, {}), ("runs", runs, {"schedule": {"every": "15m"}})):
                world = World(self, nodes, mode=mode, name=place, **more)
                world.fill(ROWS)
                if mode == "live":
                    world.send("shop", {"id": 1}, type="orders/create")
                world.minutes(5)
                for _ in range(4):
                    world.clock.pass_time(60)
                    world.faults.restart()
                    asked = len(world.code.jobs)
                    self.assertEqual(world.engine.tick(), {"idle": True})
                    self.assertEqual((dict(world.faults.names), len(world.code.jobs) - asked), ({"state.get": 3}, 0), (place, mode))
                world.minutes(7)
                self.assertEqual(len(world.code.did("fetch", "sheet")), 2, (place, mode))  # e na hora marcada ele está lá

    def test_a_whole_quiet_day(self):
        world = World(self, ORDERS)
        world.minutes(5)
        world.faults.restart()
        for _ in range(24 * 60):
            world.clock.pass_time(60)
            world.engine.tick()
        reads = sum(many for name, many in world.faults.names.items() if name in ("state.get", "state.list"))
        self.assertLess(reads, 24 * 60 * 3 + 24 * 6 * 15)  # uma olhada inteira a cada dez minutos, para o que ninguém avisa
        self.assertEqual(world.faults.names["files.list"], 1)  # a faxina do dia

    def test_what_changes_is_seen_in_the_next_minute(self):
        world = World(self, ORDERS)
        world.minutes(5)
        self.assertEqual(world.engine.tick(), {"idle": True})
        world.send("shop", {"id": 1}, type="orders/create")
        world.settle()
        self.assertEqual(world.engine.tick(), {"paused": False})
        self.assertEqual(world.count(), {"events": 1, "rows": 1})


class Changed(unittest.TestCase):
    """`meta/now` é a única ficha que as telas olham: anda quando alguma coisa mudou, e só então."""

    def now(self, world: World) -> int:
        return world.state.dump("meta").get("now", {}).get("n", 0)

    def test_one_more_for_each_work_and_each_tick_that_changed_something(self):
        world = World(self, [*ORDERS, *asking(every="15m")])
        world.fill(ROWS)
        world.minutes(5)
        before = self.now(world)
        for _ in range(5):
            world.clock.pass_time(60)
            world.engine.tick()
        self.assertEqual(self.now(world), before)
        for id in range(3):
            world.send("shop", {"id": id}, type="orders/create")
        world.work(10)
        self.assertEqual(self.now(world), before + 1)  # três avisos num trabalho só
        for _ in range(3):
            world.clock.pass_time(60)
            world.engine.tick()
        self.assertEqual(self.now(world), before + 1)
        world.settle(5 * 60)
        world.engine.tick()
        self.assertEqual(self.now(world), before + 2)  # mandou perguntar à planilha
        for do in (lambda: world.engine.pause(True), lambda: world.engine.pause(False)):
            before = self.now(world)
            do()
            self.assertEqual(self.now(world), before + 1)

    def test_the_whole_look_every_ten_minutes_is_not_a_change(self):
        world = World(self, ORDERS)
        world.minutes(5)
        before = self.now(world)
        for _ in range(60):
            world.clock.pass_time(60)
            world.engine.tick()
        self.assertEqual(self.now(world), before)


class GivenUp(unittest.TestCase):
    def test_messages_the_place_gave_up_come_back_after_the_repair(self):
        world = World(self, ORDERS)
        queue = world.place.queue
        for id in (1, 2):
            world.send("shop", {"id": id, "status": "paid"}, type="orders/create")
        queue.lost, queue.waiting = queue.waiting, []
        world.minutes(11)
        [incident] = world.incidents().values()
        self.assertEqual((incident["id"], incident["waiting"], incident["title"], len(incident["examples"])),
                         (DEAD_LETTERS, 2, "Some messages were given up", 2))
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
        self.assertEqual(world.state.dump("meta")["health"]["version"], "abc")
        world.minutes(60)  # nada para fazer: a batida não se repete a cada minuto, mas nunca fica velha
        self.assertLessEqual(world.clock.at - world.state.dump("meta")["health"]["at"], DEAD)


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

    def test_a_year_of_work_does_not_pile_up(self):
        """Um pedido e uma lista que muda a cada quatro dias. Do primeiro ano para o segundo só cresce o que conta cada dia, que fica 400."""
        for mode in ("live", "runs"):
            world = World(self, [source("shop"), source("sheet", start={"every": "6h"}), step("clean", "shop"), box("orders", "clean", key=["order_id"]),
                                 box("log", "clean", "sheet", how="append")], mode=mode, files={"steps.py": "def clean(row):\n    return row\n"}, name="mac")
            sizes = []
            for turn in range(200):
                world.fill([{**ROWS[0], "plan": str(turn)}])
                world.send("shop", {"id": turn % 5, "status": str(turn)}, type="orders/create")
                world.minutes(3)
                world.clock.pass_time(4 * 86400)
                if turn in (99, 199):
                    sizes.append(collections.Counter(part for part, _ in world.state.all))
            self.assertEqual({part: (sizes[0][part], many) for part, many in sizes[1].items() if many > sizes[0][part] and part != "count"}, {}, mode)
            self.assertGreater(sizes[1]["feed"], 0)
            world.close()

    def test_what_waits_stays_on_screen_until_it_leaves(self):
        """Ninguém consertou em 200 dias. O problema não some da tela enquanto segura um pedido, e quem solta fica sabendo que a cópia já não existe."""
        world = World(self, [source("shop"), step("clean", "shop"), box("orders", "clean", key=["order_id"])], name="mac",
                      files={"steps.py": "def clean(row):\n    return row['nope']\n"})
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create")
        world.minutes()
        for _ in range(3):
            world.clock.pass_time(70 * 86400)
            world.minutes()
        [(title, wrong)] = world.incidents().items()
        self.assertEqual((title, wrong["waiting"], world.held()), ("Clean stopped on an error", 1, 1))
        (world.folder / "steps.py").write_text("def clean(row):\n    return row\n")
        world.restart().release(wrong["id"])
        world.minutes(2)
        self.assertEqual([(one["text"], one["waiting"]) for one in world.incidents().values()], [("The saved copy of this is gone.", 1)])


if __name__ == "__main__":
    unittest.main()
