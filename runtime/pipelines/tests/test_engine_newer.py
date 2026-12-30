"""O que espera conserto sai sozinho quando o app manda uma versão mais nova que diz tudo que a outra dizia."""

from __future__ import annotations

import json
import unittest
from collections.abc import Callable
from typing import Any

from racky.engine.kit import KEEP
from racky.ports import Unavailable
from tests.memory_place import Crash
from tests.test_engine_flush import sent
from tests.test_engine_live import SHEET
from tests.test_engine_world import AT, ORDERS, World, box, check, source, step

BEGAN = AT - 60  # a hora que o app diz é sempre de antes: do futuro ela vira a de agora
TEST = "Real: not a real name"
RULES = [{"rule": "matches", "field": "name", "pattern": "(?!Test).*", "title": "a real name"}]
SHOP = [source("shop"), check("real", "shop", rules=RULES), box("people", "real", key=["shop_id"])]
PLANS = [SHEET[0], check("real", "sheet", rules=[{"rule": "one_of", "field": "plan", "values": ["free", "gold"]}]), box("plans", "real", key=["email"])]


def plan(name: str, plan: str, **more: Any) -> dict[str, Any]:
    return {"email": f"{name}@x.com", "plan": plan, **more}


class Newer(unittest.TestCase):
    def world(self, nodes: list[dict[str, Any]], **more: Any) -> World:
        return World(self, nodes, **more)

    def say(self, world: World, at: float, name: str = "Ana", id: int = 1, **more: Any) -> None:
        """A loja diz como o cliente está. `at`: a hora dela, em segundos desde `BEGAN`."""
        world.send("shop", {"id": id, "email": "ana@x.com", "phone": "+5511987654300", "total_spent": "10.00", "name": name, **more}, at=BEGAN + at)
        world.settle()

    def fill(self, world: World, *rows: dict[str, Any]) -> None:
        world.fill(list(rows))
        world.minutes(6)

    def ends(self, world: World, *, held: int, **count: int) -> None:
        """O que a pessoa vê, as fichas e as anotações contam a mesma história."""
        world.minutes(12)
        waits = [mark for part in {part for part, _ in list(world.state.all)} if part.startswith("waits:") for doc in world.state.dump(part).values() for mark in doc["held"]]
        self.assertEqual((world.held(), sum(one["waiting"] for one in world.incidents().values()), len({tuple(mark[:3]) for mark in waits})), (held, held, held))
        self.assertEqual(world.count(), {**count, **({"held": held} if held else {})})
        self.assertEqual((world.left(), world.place.queue.waiting), ([], []))

    def dying(self, nodes: list[dict[str, Any]], day: list[Callable[[World], None]], after: Callable[[World], None]) -> None:
        """O mesmo dia, e em cada um o processo morre logo depois de uma gravação, ou não ouve a resposta dela."""
        whole = self.world(nodes)
        for step in day:
            step(whole)
        for how in ("crash_after", "lost"):
            for number in range(1, whole.faults.writes + 1):
                world = self.world(nodes)
                world.rough, world.faults.plan = True, lambda n, name, write, how=how, number=number: how if write == number else None
                with self.subTest(how=how, write=number):
                    for step in day:
                        sent = world.sent
                        try:
                            step(world)
                        except (Crash, Unavailable):
                            world.faults.restart()
                            world.restart()
                            world.clock.pass_time(100)
                            if world.sent == sent:  # o app repete o aviso que não teve resposta
                                step(world)
                    world.clock.pass_time(400)
                    world.minutes(30)
                    after(world)
                world.close()


class Events(Newer):
    def test_the_app_sends_it_right(self):
        world = self.world(SHOP)
        self.say(world, 1, "Test")
        world.minutes()
        self.assertEqual((world.held(), world.incidents()[TEST]["waiting"], [one["state"] for one in world.feed()]), (1, 1, ["held"]))
        self.say(world, 2)
        self.ends(world, held=0, events=2, rows=1, ignored=1)
        self.assertEqual((world.incidents(), [row["name"] for row in world.box.rows("people")]), ({}, ["Ana"]))
        self.assertEqual({one["state"] for one in world.feed()}, {"ignored", "ok"})

    def test_a_version_that_says_less_does_not_take_its_place(self):
        """O telefone só veio na que está esperando. Sem ela ninguém mais o saberia."""
        world = self.world(SHOP)
        self.say(world, 1, "Test")
        world.send("shop", {"id": 1, "email": "ana@x.com", "total_spent": "10.00", "name": "Ana"}, at=BEGAN + 2)
        world.settle()
        self.ends(world, held=1, events=2, rows=1)
        self.say(world, 3, phone="not a phone")  # veio, e não deu para ler: também não diz o telefone
        self.ends(world, held=1, events=3, rows=2)
        self.say(world, 4, phone="+5511987654301")
        self.ends(world, held=0, events=4, rows=3, ignored=1)

    def test_a_delete_takes_every_place(self):
        world = self.world(SHOP)
        self.say(world, 1)
        self.say(world, 2, "Test")
        world.send("shop", {"id": 1}, type="customers/delete", at=BEGAN + 3)
        world.settle()
        self.ends(world, held=0, events=3, rows=2, ignored=1)
        self.assertEqual(world.box.rows("people"), [])

    def test_the_same_second_is_a_doubt(self):
        world = self.world(SHOP)
        self.say(world, 1, "Test")
        self.say(world, 1, "Test two")
        self.say(world, 1)
        self.ends(world, held=2, events=3, rows=1)
        self.say(world, 2)
        self.ends(world, held=0, events=4, rows=2, ignored=2)

    def test_only_the_newest_waits(self):
        world = self.world(SHOP)
        for at in (3, 5, 4):  # a última chega atrasada
            self.say(world, at, f"Test {at}")
        self.ends(world, held=1, events=3, ignored=2)
        self.assertEqual([doc["at"] for doc in world.state.dump(f"held:{world.incidents()[TEST]['id']}").values()], [AT])
        [note] = world.state.dump("waits:shop").values()
        self.assertEqual([int(mark[3]) for mark in note["held"]], [BEGAN + 5])

    def test_another_reason_is_another_place(self):
        """Duas versões erradas por motivos diferentes esperam as duas: a pessoa pode consertar só um."""
        nodes = [source("shop"), check("real", "shop", rules=[*RULES, {"rule": "above", "field": "total", "value": 0}]), box("people", "real", key=["shop_id"])]
        world = self.world(nodes)
        self.say(world, 1, "Test")
        self.say(world, 2, total_spent="0.00")
        self.ends(world, held=2, events=2)
        self.say(world, 3)
        self.ends(world, held=0, events=3, rows=1, ignored=2)

    def test_one_that_arrives_after_the_newer_passed(self):
        world = self.world(SHOP)
        self.say(world, 5)
        self.say(world, 2, "Test")
        self.ends(world, held=0, events=2, rows=1, ignored=1)
        self.assertEqual(([row["name"] for row in world.box.rows("people")], world.state.dump("node")["shop"]["rows"]), (["Ana"], 1))

    def test_the_newer_one_that_also_waits_does_not_free_it(self):
        """O registro mais novo que se conhece também parou: não é ele que diz como a tabela está."""
        world = self.world(SHOP)
        self.say(world, 5, "Test")
        world.send("shop", {"id": 1, "name": "Test", "email": "bia@x.com"}, at=BEGAN + 9)
        world.settle()
        self.ends(world, held=2, events=2)

    def test_an_event_waits_while_one_of_its_records_does(self):
        world = self.world(SHOP)
        both = [{"id": id, "email": f"p{id}@x.com", "phone": "+5511987654300", "total_spent": "1.00", "name": "Test"} for id in (1, 2)]
        world.send("shop", both, at=BEGAN + 1)
        world.settle()
        self.say(world, 2, id=2)
        self.ends(world, held=1, events=2, rows=1)
        self.say(world, 3, id=1)
        self.ends(world, held=0, events=3, rows=2, ignored=1)

    def test_what_waits_for_the_code_never_leaves(self):
        world = self.world([source("shop"), step("price", "shop", code="price.py"), box("people", "price", key=["shop_id"])], files={
            "price.py": "def price(row):\n    if row['name'] == 'Test':\n        raise ZeroDivisionError('no price')\n    return row\n"})
        self.say(world, 1, "Test")
        self.say(world, 2)
        self.say(world, 3, "Test")
        self.ends(world, held=2, events=3, rows=1)

    def test_a_table_that_only_grows_wants_every_version(self):
        world = self.world([*SHOP, box("history", "real", how="append")])
        self.say(world, 1, "Test")
        self.say(world, 2)
        world.minutes(12)
        self.assertEqual((world.held(), world.state.dump("waits:shop")), (1, {}))

    def test_a_version_that_does_not_reach_every_table(self):
        nodes = [*SHOP, {"id": "rich", "kind": "step", "after": ["real"], "when": [{"rule": "above", "field": "total", "value": 100}]}, box("vip", "rich", key=["shop_id"])]
        world = self.world(nodes)
        self.say(world, 1, "Test", total_spent="500.00")
        self.say(world, 2)
        self.ends(world, held=1, events=2, rows=1)
        self.say(world, 3, total_spent="900.00")
        self.ends(world, held=0, events=3, rows=2, ignored=1)

    def test_sent_again_or_thrown_away_while_the_message_is_on_its_way(self):
        for what in ("release", "discard"):
            for first in (True, False):
                with self.subTest(what=what, first=first):
                    world = self.world(SHOP)
                    self.say(world, 1, "Test")
                    world.minutes()
                    incident = world.incidents()[TEST]["id"]
                    if first:
                        getattr(world.engine, what)(incident)
                    world.send("shop", {"id": 1, "email": "ana@x.com", "phone": "+5511987654300", "total_spent": "10.00", "name": "Ana"}, at=BEGAN + 2)
                    while not any('"t": "newer"' in message.text for message in world.place.queue.waiting) and world.work():
                        pass
                    if not first:
                        getattr(world.engine, what)(incident)
                    count = {"events": 2, "rows": 1, "ignored": 1}
                    if what == "discard":
                        del count["ignored"]
                    self.ends(world, held=0, **count)
                    self.assertEqual([row["name"] for row in world.box.rows("people")], ["Ana"])

    def test_released_and_wrong_again(self):
        world = self.world(SHOP)
        self.say(world, 1, "Test")
        world.minutes()
        for _ in range(3):
            world.engine.release(world.incidents()[TEST]["id"])
            world.minutes(2)
        self.ends(world, held=1, events=1)
        self.say(world, 2)
        self.ends(world, held=0, events=2, rows=1, ignored=1)

    def test_who_was_keeping_it_died_and_nobody_came_back(self):
        """O lote valeu, a ficha não chegou a existir, e a versão certa chega antes de alguém assumir: quem vem tirar a linha termina o trabalho primeiro."""
        world = self.world(SHOP)
        world.rough, world.faults.plan = True, lambda n, name, write: "crash" if write and world.state.dump("batch") else None
        self.assertRaises(Crash, self.say, world, 1, "Test")
        self.assertEqual((world.held(), len(world.state.dump("waits:shop"))), (0, 1))
        world.restart()
        self.say(world, 2)
        self.assertEqual((world.held(), world.state.dump("waits:shop")), (0, {}))
        self.ends(world, held=0, events=2, rows=1, ignored=1)

    def test_dying_at_any_moment(self):
        """A versão errada, a certa, e a errada de antes, que chega por último."""
        def after(world: World) -> None:
            count = {name: many for name, many in world.count().items() if name != "repeated"}
            self.assertEqual((world.held(), world.incidents(), count), (0, {}, {"events": 3, "rows": 1, "ignored": 2}))
            self.assertEqual([row["name"] for row in world.box.rows("people")], ["Ana"])
        self.dying(SHOP, [lambda world, at=at, name=name: self.say(world, at, name) for at, name in ((2, "Test"), (3, "Ana"), (1, "Test"))], after)


class Pages(Newer):
    def test_only_the_row_that_was_fixed(self):
        world = self.world(PLANS)
        self.fill(world, plan("ana", "gold"), plan("bia", "?"), plan("caio", "?"), plan("davi", "?"), plan("eva", "?"))
        [doc] = world.state.dump(f"held:{next(iter(world.incidents().values()))['id']}").values()
        self.assertEqual((doc["only"], doc["title"]), ([1, 2, 3, 4], "Row bia@x.com, Row caio@x.com, Row davi@x.com and 1 more"))
        self.fill(world, plan("ana", "gold"), plan("bia", "?"), plan("caio", "free"), plan("davi", "?"), plan("eva", "?"))
        [doc] = world.state.dump(f"held:{next(iter(world.incidents().values()))['id']}").values()
        self.assertEqual((doc["only"], doc["rows"], doc["title"]), ([1, 3, 4], 3, "Row bia@x.com, Row davi@x.com, Row eva@x.com"))
        self.ends(world, held=3, events=6, rows=2, ignored=1)
        world.fill([plan("bia", "gold"), plan("davi", "gold"), plan("eva", "gold")])
        self.ends(world, held=0, events=9, rows=5, ignored=4)
        self.assertEqual((world.incidents(), len(world.box.rows("plans"))), ({}, 5))

    def test_put_back_as_it_was(self):
        """A pessoa estragou a célula, viu, e desfez: o conteúdo é o que já estava aqui, e mesmo assim é ele que diz como a linha está hoje."""
        for wrong in ({"plan": "?"}, {"plan": "gold", "phone": "not a phone"}):
            with self.subTest(wrong):
                nodes = PLANS
                files = {}
                if "phone" in wrong:  # recusada já na entrada, antes de o motor anotar que a viu
                    told = json.loads(World(self, PLANS).folder.joinpath("connectors/sheet/connector.json").read_text())
                    told["gives"]["rows"]["fields"]["phone"]["needed"] = True
                    files = {"connectors/sheet/connector.json": json.dumps(told)}
                world = self.world(nodes, files=files)
                good = plan("ana", "gold", phone="+5511987654300")
                self.fill(world, good)
                for turn in range(1, 4):  # e estraga de novo do mesmo jeito: volta a esperar
                    self.fill(world, {**good, **wrong})
                    self.assertEqual((world.held(), len(world.incidents())), (1, 1))
                    world.minutes(12)
                    self.assertEqual(world.count(), {"events": 2 * turn, "rows": turn, **({"ignored": turn - 1} if turn > 1 else {}), "held": 1})
                    self.fill(world, good)
                    self.ends(world, held=0, events=2 * turn + 1, rows=turn + 1, ignored=turn)
                self.assertEqual([row["plan"] for row in world.box.rows("plans")], ["gold"])

    def test_a_cell_that_says_which_row_it_is_waits_for_the_person(self):
        """Com o e-mail torto ninguém sabe de quem é a linha."""
        world = self.world(PLANS)
        self.fill(world, {"email": "ana at x.com", "plan": "gold"})
        self.fill(world, plan("ana", "gold"))
        world.minutes(12)
        self.assertEqual((world.held(), world.count(), world.state.dump("waits:sheet")), (1, {"events": 2, "rows": 1, "held": 1}, {}))

    def test_twice_in_the_same_page(self):
        """A mesma chave em duas linhas, uma certa e uma errada: a cada leitura as duas estão lá, e nada pode ficar indo e voltando."""
        world = self.world(PLANS)
        self.fill(world, plan("ana", "gold"), plan("ana", "?"))
        count = world.count()
        world.minutes(30)
        self.assertEqual((world.held(), world.count()), (1, count))


class Refused(Newer):
    def world(self, nodes: list[dict[str, Any]] = ORDERS, **more: Any) -> World:
        world = super().world(nodes, **more)
        world.code.wrong = lambda job: {"kind": "stop", "text": "Too long."} if job["do"] == "write" and any(row.get("status") == "bad" for row in sent(job)) else None
        return world

    def order(self, world: World, at: float, status: str, id: int = 1) -> None:
        world.send("shop", {"id": id, "status": status}, type="orders/updated", at=BEGAN + at)
        world.settle()
        world.minutes()

    def test_the_destination_takes_the_next_version(self):
        world = self.world()
        self.order(world, 1, "paid", id=2)
        self.order(world, 2, "bad")
        self.assertEqual((world.held(), len(world.incidents())), (1, 1))
        self.order(world, 3, "bad")
        self.assertEqual(world.held(), 1)
        self.order(world, 4, "paid")
        self.ends(world, held=0, events=4, rows=4)
        self.assertEqual((world.incidents(), [row["status"] for row in world.box.rows("orders")]), ({}, ["paid", "paid"]))

    def test_dying_at_any_moment(self):
        def after(world: World) -> None:
            self.assertEqual((world.held(), world.incidents(), world.count().get("held")), (0, {}, None))
            self.assertEqual([row["status"] for row in world.box.rows("orders")], ["paid", "paid"])
        self.dying(ORDERS, [lambda world, one=one: self.order(world, *one) for one in ((1, "paid", 2), (2, "bad", 1), (3, "paid", 1))], after)


class Forgetting(Newer):
    def test_a_note_lives_longer_than_what_the_queue_can_repeat(self):
        world = self.world(SHOP)
        self.say(world, 1, "Test")
        [note] = [row for (part, _), row in world.state.all.items() if part == "waits:shop"]
        self.assertGreater(note.expires, world.clock.at + KEEP)


if __name__ == "__main__":
    unittest.main()
