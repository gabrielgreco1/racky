"""As fontes com `keep`: a linha de agora de cada chave, ao alcance de qualquer passo, sem custar uma leitura por linha."""

from __future__ import annotations

import unittest
from unittest import mock

from tests.test_engine_world import _HOOK, World, _app, box, source, step

STEPS = {"steps.py": '''
def priced(row, ctx):
    plans = {one["email"]: one for one in ctx.rows("sheet")}
    return {**row, "plan": plans.get(row["status"], {}).get("plan", "nobody"), "known": len(plans)}

def called(row, ctx):
    return {**row, "names": ",".join(sorted(one["name"] for one in ctx.rows("people")))}
'''}
SHEET = [source("shop", tables=["orders"]), source("sheet", start={"every": "5m"}, keep=True), step("priced", "shop"),
         box("orders", "priced", key=["order_id"])]
PEOPLE = [source("shop", tables=["orders"]), source("people", "shop", tables=["customers"], keep=True), step("called", "shop"),
          box("orders", "called", key=["order_id"])]


def rows(many: int, plan: str = "gold") -> list[dict]:
    return [{"email": f"p{number}@x.com", "plan": plan} for number in range(many)]


class Kept(unittest.TestCase):
    def world(self, nodes=SHEET, **more) -> World:
        return World(self, nodes, files=STEPS, **more)

    def ask(self, world: World, id: int, email: str = "") -> dict:
        """Um pedido chega e olha as linhas guardadas."""
        world.send("shop", {"id": id, "status": email}, type="orders/create")
        world.settle()
        return next(row for row in world.box.rows("orders") if row["order_id"] == str(id))

    def names(self, world: World) -> str:
        self.number = getattr(self, "number", 0) + 1
        return self.ask(world, self.number)["names"]

    def person(self, world: World, id: int, name: str, at: float, type: str = "customers/update") -> None:
        world.send("people", {"id": id, "name": name}, type=type, at=at)
        world.settle()

    def test_a_step_sees_the_rows_of_now(self):
        world = self.world()
        self.assertEqual(self.ask(world, 1, "p1@x.com")["plan"], "nobody")
        world.fill(rows(3))
        world.minutes()
        self.assertEqual((self.ask(world, 2, "p1@x.com")["plan"], self.ask(world, 3)["known"]), ("gold", 3))
        world.fill([{"email": "p1@x.com", "plan": "free"}])
        world.minutes(6)
        self.assertEqual((self.ask(world, 4, "p1@x.com")["plan"], self.ask(world, 5, "p2@x.com")["plan"]), ("free", "gold"))
        self.assertEqual({name: one["rows"] for name, one in world.state.dump("keep").items()}, {"sheet": 3})
        self.assertEqual(len([name for name in world.place.files.all if name.startswith("keep/")]), 1)

    def test_the_newest_by_the_time_of_the_event_wins_and_the_deleted_leave(self):
        world = self.world(PEOPLE)
        now = world.clock.at
        self.person(world, 1, "Ana", now - 10)
        self.person(world, 2, "Bia", now - 10)
        self.person(world, 1, "Old Ana", now - 20)  # atrasado
        self.assertEqual(self.names(world), "Ana,Bia")
        self.person(world, 2, "", now - 5, "customers/delete")
        self.person(world, 2, "Late Bia", now - 7)  # de antes de ser apagada
        self.assertEqual(self.names(world), "Ana")
        self.person(world, 2, "New Bia", now - 1)
        self.assertEqual(self.names(world), "Ana,New Bia")

    def test_a_row_that_does_not_pass_the_filter_of_the_source_leaves(self):
        nodes = [PEOPLE[0], {**PEOPLE[1], "when": [{"rule": "not_one_of", "field": "name", "values": ["Gone"]}]}, *PEOPLE[2:]]
        world = self.world(nodes)
        self.person(world, 1, "Ana", world.clock.at - 9)
        self.person(world, 2, "Bia", world.clock.at - 9)
        self.person(world, 1, "Gone", world.clock.at - 5)
        self.assertEqual(self.names(world), "Bia")

    def test_events_of_another_source_do_not_read_the_file_again(self):
        world = self.world()
        world.fill(rows(10_000))
        world.minutes(2)
        self.assertEqual(self.ask(world, 0)["known"], 10_000)
        read, real = [], world.place.files.get
        world.place.files.get = lambda key: (read.append(key), real(key))[1]
        world.faults.restart()
        for id in range(1, 101):
            world.send("shop", {"id": id, "status": "p7@x.com"}, type="orders/create")
            if id % 10 == 0:
                world.settle()
        self.assertEqual({(row["plan"], row["known"]) for row in world.box.rows("orders") if row["order_id"] != "0"}, {("gold", 10_000)})
        self.assertEqual([name for name in read if name.startswith("keep/")], [])
        world.minutes(6)  # perguntou à planilha outra vez, e ela não mudou
        self.assertEqual([name for name in read if name.startswith("keep/")], [])
        world.fill(rows(1, "free"))
        world.minutes(6)
        self.assertEqual({one["rows"] for one in world.state.dump("keep").values()}, {10_000})
        self.assertEqual([name for name in read if name.startswith("keep/")], [])  # e quem gravou junta a mudança com o que tem na memória
        world.restart()
        self.ask(world, 200)
        self.assertEqual(len([name for name in read if name.startswith("keep/")]), 1)  # um processo novo lê uma vez

    def test_two_arrivals_at_the_same_time_lose_nothing(self):
        world = self.world(PEOPLE)
        self.person(world, 1, "Ana", world.clock.at - 9)
        other, real, inside = world.another(), world.state.put, []

        def meanwhile(part, key, data, **more):
            if part == "keep" and not inside:
                inside.append(1)
                world.send("people", {"id": 3, "name": "Cid"}, type="customers/update")
                other.work(world.place.queue.receive(1, 90), world.clock.at + 60)
            return real(part, key, data, **more)
        world.state.put = meanwhile
        self.person(world, 2, "Bia", world.clock.at - 5)
        self.assertEqual((self.names(world), inside), ("Ana,Bia,Cid", [1]))
        self.assertEqual(len([name for name in world.place.files.all if name.startswith("keep/")]), 1)

    def test_too_many_rows_say_what_to_do(self):
        world = self.world()
        with mock.patch("racky.engine.keep.ROWS", 5):
            world.fill(rows(5))
            world.minutes()
            world.fill(rows(9))
            world.minutes(6)
            [incident] = world.incidents().values()
            self.assertEqual((incident["title"], incident["waiting"]), ("Sheet has too many rows to keep", 4))
            self.assertIn("Join them in the database instead", incident["text"])
            self.assertEqual(self.ask(world, 1)["known"], 5)  # o que já cabia continua valendo
        world.engine.release(incident["id"])
        world.minutes()
        self.assertEqual((self.ask(world, 2)["known"], world.incidents()), (9, {}))

    def test_what_a_dead_process_left_behind_is_cleaned(self):
        world = self.world(PEOPLE)
        world.rough = True
        self.person(world, 1, "Ana", world.clock.at - 9)
        world.place.files.put("keep/people/left.json.gz", b"half of the way")
        world.minutes()
        for _ in range(3):
            world.clock.pass_time(86400)
            world.minutes()
        self.assertNotIn("keep/people/left.json.gz", world.place.files.all)
        self.assertEqual(self.names(world), "Ana")

    def test_a_column_that_becomes_text(self):
        """Um conector que entrega o que vier: hoje o código é um número, amanhã é "x"."""
        free = _app("free", receives=_HOOK, gives={"things": {"key": ["id"]}})
        world = World(self, [source("shop", tables=["orders"]), source("free", keep=True), step("codes", "shop", code="codes.py"),
                             box("orders", "codes", key=["order_id"])], files={
            "connectors/free/connector.json": free, "connectors/free/connector.py": "",
            "codes.py": "def codes(row, ctx):\n    return {**row, 'note': str(sorted(one['code'] for one in ctx.rows('free')))}\n"})
        for id, code in ((1, 5), (2, "x")):
            world.send("free", {"id": id, "code": code})
            world.settle()
        self.assertEqual(self.ask(world, 1)["note"], "['5', 'x']")

    def test_in_a_run_too(self):
        nodes = [source("sheet", start={}), source("people", "sheet", start={}, keep=True), step("seen", "sheet", code="seen.py"),
                 box("plans", "seen", "people", key=["email"])]
        world = World(self, nodes, mode="runs", schedule={"every": "24h"}, files={
            "seen.py": "def seen(row, ctx):\n    return {**row, 'known': len(ctx.rows('people'))}\n"})
        world.fill(rows(3))
        world.engine.start_run("person")
        world.settle()
        world.fill(rows(1, "free"))
        world.engine.start_run("person")
        world.settle()
        self.assertEqual({row["email"]: row["known"] for row in world.box.rows("plans")}, {"p0@x.com": 3, "p1@x.com": 3, "p2@x.com": 3})


if __name__ == "__main__":
    unittest.main()
