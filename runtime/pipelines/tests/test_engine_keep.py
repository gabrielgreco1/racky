"""As fontes com `keep`: a linha de agora de cada chave, ao alcance de qualquer passo, sem custar uma leitura por linha."""

from __future__ import annotations

import unittest
from collections.abc import Callable
from unittest import mock

from tests.test_engine_world import _HOOK, World, _app, box, source, step

STEPS = {"steps.py": '''
def priced(row, ctx):
    plans = {one["email"]: one for one in ctx.rows("sheet")}
    return {**row, "plan": plans.get(row["status"], {}).get("plan", "nobody"), "known": len(plans)}

def called(row, ctx):
    return {**row, "names": ",".join(sorted(one["name"] for one in ctx.rows("people")))}

def _names(ctx):
    return ",".join(sorted(one["name"] for one in ctx.rows("people"))) or None

def marked(rows, ctx):
    return [{**order, "names": _names(ctx)} for order in ctx.rows("shop")]

def fresh(rows, ctx):
    return [{"order_id": order["order_id"], "amount": order.get("amount"), "names": _names(ctx)} for order in ctx.rows("shop")]

def arrived(rows, ctx):
    return [{"order_id": row["order_id"], "amount": row.get("amount")} for row in rows if row["_source"] == "shop"]
'''}
SHEET = [source("shop", tables=["orders"]), source("sheet", start={"every": "5m"}, keep=True), step("priced", "shop"),
         box("orders", "priced", key=["order_id"])]
PEOPLE = [source("shop", tables=["orders"]), source("people", "shop", tables=["customers"], keep=True), step("called", "shop"),
          box("orders", "called", key=["order_id"])]


# As duas direções: o pedido novo procura as pessoas, e a pessoa nova refaz os pedidos. Um passo leva as marcas da linha guardada, o outro monta uma do zero.
BOTH = [[source("shop", tables=["orders"], keep=True), source("people", "shop", tables=["customers"], keep=True), step(name, "shop", "people"),
         box("orders", name, key=["order_id"])] for name in ("marked", "fresh", "arrived")]


def rows(many: int, plan: str = "gold") -> list[dict]:
    return [{"email": f"p{number}@x.com", "plan": plan} for number in range(many)]


class Kept(unittest.TestCase):
    def world(self, nodes=SHEET, **more) -> World:
        return World(self, nodes, files=STEPS, **more)

    def held(self, world: World) -> dict[str, int]:
        return {source: one["rows"] for source, one in world.state.dump("keep")["all"]["sources"].items()}

    def ask(self, world: World, id: int, email: str = "") -> dict:
        """Um pedido chega e olha as linhas guardadas."""
        world.send("shop", {"id": id, "status": email}, type="orders/create")
        world.settle()
        return next(row for row in world.box.rows("orders") if row["order_id"] == str(id))

    def names(self, world: World) -> str:
        self.number = getattr(self, "number", 0) + 1
        return self.ask(world, self.number)["names"]

    def person(self, world: World, id: int, name: str, at: float, type: str = "customers/update") -> None:
        self.person_only(world, id, name, at, type)
        world.settle()

    def person_only(self, world: World, id: int, name: str, at: float, type: str = "customers/update") -> None:
        world.send("people", {"id": id, "name": name}, type=type, at=at)

    def test_a_step_sees_the_rows_of_now(self):
        world = self.world()
        self.assertEqual(self.ask(world, 1, "p1@x.com")["plan"], "nobody")
        world.fill(rows(3))
        world.minutes()
        self.assertEqual((self.ask(world, 2, "p1@x.com")["plan"], self.ask(world, 3)["known"]), ("gold", 3))
        world.fill([{"email": "p1@x.com", "plan": "free"}])
        world.minutes(6)
        self.assertEqual((self.ask(world, 4, "p1@x.com")["plan"], self.ask(world, 5, "p2@x.com")["plan"]), ("free", "gold"))
        self.assertEqual(self.held(world), {"sheet": 3})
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
        self.assertEqual(self.held(world), {"sheet": 10_000})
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

    def during(self, world: World, first: Callable[[], None], other: Callable[[], None]) -> None:
        """`first` chega; quando a conta dela já viu as linhas guardadas e ainda não gravou, chega `other`, que outro processo faz inteiro."""
        there, real, inside = world.another(), world.engine.hands.step, []

        def step(*given, **more):
            made = real(*given, **more)
            if not inside:
                inside.append(1)
                other()
                while messages := world.place.queue.receive(10, 90):
                    there.work(messages, world.clock.at + 60)
            return made
        first()
        with mock.patch.object(world.engine.hands, "step", step):
            world.settle()
        self.assertEqual(inside, [1])

    def test_of_two_that_arrive_together_the_one_that_saw_both_counts(self):
        """O pedido olhou antes de a pessoa chegar, e grava depois dela. O aviso da pessoa é até mais antigo que o do pedido."""
        for nodes in BOTH[:2]:
            with self.subTest(nodes[2]["id"]):
                world = self.world(nodes)
                self.during(world, lambda: world.send("shop", {"id": 1, "amount": "5.00"}, type="orders/create"),
                            lambda: world.send("people", {"id": 1, "name": "Ana"}, type="customers/update", at=world.clock.at - 3))
                self.assertEqual([row["names"] for row in world.box.rows("orders")], ["Ana"])
                self.during(world, lambda: world.send("people", {"id": 1, "name": "Ana Prado"}, type="customers/update"),
                            lambda: world.send("shop", {"id": 1, "amount": "7.00"}, type="orders/updated"))
                self.assertEqual([(row["names"], row["amount"]) for row in world.box.rows("orders")], [("Ana Prado", "7.00")])

    def test_an_order_that_was_deleted_does_not_come_back(self):
        """A pessoa chegou, e a conta dela ainda tem o pedido que foi apagado no meio."""
        world = self.world(BOTH[0])
        world.send("shop", {"id": 1, "amount": "5.00"}, type="orders/create", at=world.clock.at - 9)
        world.settle()
        self.during(world, lambda: self.person_only(world, 2, "Bia", world.clock.at),
                    lambda: world.send("shop", {"id": 1}, type="orders/delete", at=world.clock.at - 3))
        self.assertEqual(world.box.rows("orders"), [])

    def test_an_order_that_was_deleted_leaves_whatever_the_step_does(self):
        """Muito passo monta a linha de novo, só com as colunas que quer. A linha não diz mais de que registro é, e o apagado tem que sair do mesmo jeito."""
        built = {"steps.py": STEPS["steps.py"] + "def built(rows):\n    return [{'order_id': row['order_id'], 'amount': row['amount']} for row in rows]\n"}
        alone = [source("shop", tables=["orders"]), step("built", "shop"), box("orders", "built", key=["order_id"])]
        for nodes, mode in ((alone, "live"), (alone, "runs"), *((nodes, "live") for nodes in BOTH)):
            with self.subTest(nodes[-2]["id"], mode=mode):
                world = World(self, nodes, files=built, mode=mode)
                for id in (1, 2):
                    world.send("shop", {"id": id, "amount": "5.00"}, type="orders/create")
                    world.settle(120)
                world.send("shop", {"id": 1}, type="orders/delete")
                world.settle(120)
                self.assertEqual([row["order_id"] for row in world.box.rows("orders")], ["2"])

    def test_an_order_that_was_deleted_leaves_when_another_app_has_its_number_too(self):
        """A loja e a transportadora dizem o número do pedido, e o passo monta a linha sem dizer de quem ela é. Quem sabe se ela ainda existe é o próprio
        passo: ele roda de novo com o que sobrou daquele número, e a linha que ele não faz mais sai."""
        code = {"steps.py": '''
def _line(id, ctx, need):
    order = {one["order_id"]: one for one in ctx.rows("shop")}.get(id)
    parcel = {one["order_id"]: one for one in ctx.rows("parcels")}.get(id)
    if order is None and need:
        return None
    return {"order_id": id, "amount": (order or {}).get("amount"), "status": (parcel or {}).get("status")}

def together(rows, ctx):
    return [line for id in dict.fromkeys(row["order_id"] for row in rows) if (line := _line(id, ctx, True))]

def each(row, ctx):
    return _line(row["order_id"], ctx, True)

def every(row, ctx):
    return [line for order in ctx.rows("shop") if (line := _line(order["order_id"], ctx, True))]

def carried(row, ctx):
    return [{**order, **line} for order in ctx.rows("shop") if (line := _line(order["order_id"], ctx, True))]

def either(rows, ctx):
    return [_line(id, ctx, False) for id in dict.fromkeys(row["order_id"] for row in rows)]
'''}
        for name, left in (("together", ["3"]), ("each", ["3"]), ("every", ["3"]), ("carried", ["3"]), ("either", ["2", "3"])):
            for mode in ("live", "runs"):
                with self.subTest(name, mode=mode):
                    nodes = [source("shop", tables=["orders"], keep=True), source("parcels", "shop", tables=["orders"], keep=True),
                             *([source("prices", "shop", tables=["customers"], keep=True)] if name in ("every", "carried") else []),
                             step(name, "shop", "parcels", *(["prices"] if name in ("every", "carried") else [])), box("orders", name, key=["order_id"])]
                    world = World(self, nodes, files=code, mode=mode)
                    for id in (1, 2, 3):
                        world.send("shop", {"id": id, "amount": "5.00"}, type="orders/create")
                        world.settle(120)
                    for id in (2, 3):
                        world.send("parcels", {"id": id, "status": "sent"}, type="orders/create")
                        world.settle(120)
                    self.assertEqual(len(world.box.rows("orders")), 3)
                    if name in ("every", "carried"):   # muitos preços refazem todos os pedidos
                        world.send("prices", [{"id": id, "name": f"BK-{id}"} for id in range(5)], type="customers/update")
                        world.settle(120)
                    for id in (1, 2):
                        world.send("shop", {"id": id}, type="orders/delete")
                        world.settle(120)
                    self.assertEqual((sorted(row["order_id"] for row in world.box.rows("orders")), world.incidents()), (left, {}))
                    world.send("shop", {"id": 2, "amount": "9.00"}, type="orders/create")
                    world.settle(120)
                    self.assertEqual({row["order_id"]: (row["amount"], row["status"]) for row in world.box.rows("orders")}["2"], ("9.00", "sent"))

    def test_the_same_row_twice_is_one_in_a_table_and_two_messages(self):
        """Cem preços refazem o mesmo pedido, e ele segue uma vez. Dois pedidos com o mesmo aviso são dois avisos."""
        code = {"steps.py": "def one(row, ctx):\n    return [{'order_id': o['order_id'], 'names': str(len(ctx.rows('shop')))} for o in ctx.rows('shop')]\n"}
        for how, many in (("merge", 3), ("append", 9)):
            for mode in ("live", "runs"):
                with self.subTest(how, mode=mode):
                    key = {"key": ["order_id"]} if how == "merge" else {"how": "append"}
                    world = World(self, [source("shop", tables=["orders"], keep=True), step("one", "shop"), box("orders", "one", **key)], files=code, mode=mode)
                    world.send("shop", [{"id": id, "amount": "5.00"} for id in (1, 2, 3)], type="orders/create")
                    world.settle(120)
                    self.assertEqual((len(world.box.rows("orders")), world.incidents()), (many, {}))

    def test_deleted_twice_with_a_change_of_the_middle_that_comes_last(self):
        world = self.world(BOTH[1])
        for type, at in (("delete", 30), ("delete", 10), ("updated", 20)):
            world.send("shop", {"id": 1, "amount": "5.00"}, type=f"orders/{type}", at=world.clock.at - at)
            world.settle()
        for type, at in (("delete", 9), ("delete", 5), ("updated", 7)):
            world.send("shop", {"id": 2, "amount": "5.00"}, type=f"orders/{type}", at=world.clock.at - at)
            world.settle()
        self.assertEqual((world.box.rows("orders"), self.held(world)), ([], {"shop": 0}))

    def test_a_person_that_was_deleted_is_not_an_order_without_a_number(self):
        """O destino é de pedidos: não há nada da pessoa para apagar nele, e nada para a pessoa que olha a tela consertar."""
        for nodes, mode in ((BOTH[0], {}), (BOTH[0], {"mode": "runs"})):
            with self.subTest(**mode):
                world = self.world(nodes, **mode)
                world.send("shop", {"id": 1, "amount": "5.00"}, type="orders/create")
                self.person(world, 2, "Bia", world.clock.at)
                world.settle(120)
                self.person(world, 2, "", world.clock.at, "customers/delete")
                world.settle(120)
                self.assertEqual(([row["order_id"] for row in world.box.rows("orders")], world.incidents(), world.held()), (["1"], {}, 0))

    def test_a_late_event_does_not_change_a_table_that_is_already_ahead(self):
        for nodes in BOTH:
            with self.subTest(nodes[2]["id"]):
                world = self.world(nodes)
                for amount, at in (("7.00", world.clock.at - 5), ("5.00", world.clock.at - 9)):
                    world.send("shop", {"id": 1, "amount": amount}, type="orders/updated", at=at)
                    world.settle()
                self.assertEqual([row["amount"] for row in world.box.rows("orders")], ["7.00"])

    def test_what_an_old_row_says_again_is_not_news(self):
        """A lista de preços refaz todos os pedidos. O que a loja disse ontem de uma coluna não passa por cima do que outro app disse hoje."""
        nodes = [*BOTH[0][:3], source("notes", "shop", tables=["orders"]), box("orders", "marked", "notes", key=["order_id"])]
        world = self.world(nodes)
        world.send("shop", {"id": 1, "amount": "5.00", "status": "open"}, type="orders/create", at=world.clock.at - 100)
        world.settle()
        world.send("notes", {"id": 1, "status": "packed"}, type="orders/updated", at=world.clock.at - 50)
        world.settle()
        self.person(world, 1, "Ana", world.clock.at)
        self.assertEqual([(row["status"], row["amount"], row["names"]) for row in world.box.rows("orders")], [("packed", "5.00", "Ana")])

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
