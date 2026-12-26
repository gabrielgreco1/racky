"""Os avisos: uma vez por linha, na hora em que passam a valer, sem varrer a tabela."""

from __future__ import annotations

import contextlib
import datetime as dt
import unittest
from typing import Any

from racky.ports import Unavailable
from tests.memory_place import Crash
from tests.test_engine_once import TALK, Said, talk
from tests.test_engine_runs import Base
from tests.test_engine_world import AT, ORDERS, World, box, source

# `note` é a data prometida; `status` diz se ainda está aberto
LATE = [{"rule": "passed", "field": "note"}, {"rule": "one_of", "field": "status", "values": ["open"]}]


def alert(when: Any = LATE, to: Any = "notice", text: str = "Order {order_id} is late", **more: Any) -> dict[str, Any]:
    return {"late": {"from": "orders", "when": when, "text": text, "to": to, "every": "15m", **more}}


def after(minutes: float) -> str:
    return dt.datetime.fromtimestamp(AT + minutes * 60, dt.UTC).isoformat()


class Alerting(unittest.TestCase):
    def world(self, *more: dict[str, Any], **about: Any) -> World:
        return World(self, [*ORDERS, *more], files=TALK, zone="UTC", **{"alerts": alert(), **about})

    def order(self, world: World, number: int, promised: str, status: str = "open", **more: Any) -> None:
        world.send("shop", {"id": number, "status": status, "note": promised, **more}, type="orders/create")

    def notices(self, world: World) -> list[str]:
        return [one["text"] for one in world.state.dump("notice").values()]


class Late(Alerting):
    def test_it_warns_when_the_time_comes_and_only_once(self):
        world = self.world()
        self.order(world, 1042, after(10))
        world.minutes(8)
        self.assertEqual(self.notices(world), [])
        world.minutes(4)
        [notice] = world.state.dump("notice").values()
        self.assertEqual({**notice, "at": 0}, {"alert": "late", "node": "orders", "text": "Order 1042 is late", "count": 1, "at": 0, "since": AT + 600})
        world.minutes(60)
        self.assertEqual((len(self.notices(world)), world.state.dump("due:late")), (1, {}))

    def test_a_row_that_was_solved_in_time_says_nothing(self):
        world = self.world()
        self.order(world, 1, after(10))
        world.minutes(2)
        self.order(world, 1, after(10), "delivered")
        world.minutes(30)
        self.assertEqual((self.notices(world), world.state.dump("due:late"), list(world.state.dump("alert"))), ([], {}, ["late"]))

    def test_it_can_warn_again_after_it_stopped_being_true(self):
        world = self.world()
        self.order(world, 1, after(2))
        world.minutes(20)
        self.order(world, 1, after(500))
        world.minutes(20)
        self.assertEqual(len(self.notices(world)), 1)
        self.order(world, 1, after(45))
        world.minutes(30)
        self.assertEqual(self.notices(world), ["Order 1 is late"] * 2)

    def test_a_row_that_changes_while_late_is_not_told_again(self):
        world = self.world()
        self.order(world, 1, after(2))
        world.minutes(20)
        self.order(world, 1, after(1))
        world.minutes(40)
        self.assertEqual(self.notices(world), ["Order 1 is late"])

    def test_a_deleted_row_says_nothing(self):
        world = self.world()
        self.order(world, 1, after(10))
        world.minutes(2)
        world.send("shop", {"id": 1}, type="orders/delete")
        world.minutes(30)
        self.assertEqual((world.box.rows("orders"), self.notices(world), world.state.dump("due:late")), ([], [], {}))

    def test_many_at_once_become_one_message_with_the_count(self):
        world = self.world(alerts=alert(text="Order {order_id} is late."))
        self.order(world, 99, after(1))
        world.minutes(3)
        for number in range(8):
            self.order(world, number, after(30))
        world.minutes(40)
        told = sorted(self.notices(world), key=len)
        self.assertEqual((len(told), told[0]), (2, "Order 99 is late."))
        self.assertRegex(told[1], r"^8 rows in .+: Order \d is late; Order \d is late; Order \d is late; and 5 more$")
        self.assertEqual({one["count"] for one in world.state.dump("notice").values()}, {1, 8})

    def test_a_new_alert_reads_what_was_there_once_and_says_it_in_one_message(self):
        world = self.world(alerts={})
        for number in range(3):
            self.order(world, number, after(number + 1))
        world.minutes(10)
        world._more["alerts"] = alert()
        world.restart()
        world.minutes(12)  # aqui o código não troca de versão: quem vê o aviso novo é a olhada inteira de cada 10 minutos
        self.assertEqual(self.notices(world), ["3 rows in Box: Order 0 is late; Order 1 is late; Order 2 is late"])
        reads = world.faults.names["state.list"]
        world.minutes(5)
        self.assertLess(world.faults.names["state.list"] - reads, 60)

    def test_a_column_without_a_date_is_an_incident_and_stops_nothing(self):
        world = self.world()
        self.order(world, 1, "soon")
        self.order(world, 2, after(1))
        world.minutes(5)
        self.assertEqual((self.notices(world), len(world.box.rows("orders"))), (["Order 2 is late"], 2))
        incident = world.incidents()['The alert "late" needs a date']
        self.assertEqual((incident["text"], incident["node"]), ('note is "soon", not a date.', "orders"))
        self.order(world, 1, after(500))
        world.minutes(3)
        self.assertEqual(world.incidents(), {})

    def test_an_alert_that_left_takes_everything_with_it(self):
        world = self.world()
        self.order(world, 1, after(50))
        world.minutes(2)
        self.assertEqual(len(world.state.dump("due:late")), 1)
        world._more["alerts"] = {}
        world.restart()
        world.minutes(12)
        self.assertEqual((world.state.dump("due:late"), world.state.dump("alert")), ({}, {}))

    def test_to_a_destination_that_exists_only_for_it(self):
        said = Said(self)
        world = self.world(talk("say", path=str(said.path), config={"link": "https://x.test/{order_id}"}), alerts=alert(to=["notice", "say"]))
        self.order(world, 7, after(3))
        world.minutes(6)
        self.assertEqual((said.all(), self.notices(world), world.left()), (["Order 7 is late"], ["Order 7 is late"], []))

    def test_the_same_destination_tells_rows_and_alerts(self):
        said = Said(self)
        world = self.world(talk("say", "orders", path=str(said.path), text="new {order_id}"), alerts=alert(to="say"))
        self.order(world, 7, after(3))
        world.minutes(6)
        self.assertEqual(said.all(), ["new 7", "Order 7 is late"])


class Rough(Alerting):
    """As mesmas promessas com o lugar falhando ou o processo morrendo em cada chamada da volta que avisa."""

    def test_each_call_of_the_turn_that_warns(self):
        def ready() -> tuple[World, Said]:
            said = Said(self)
            world = self.world(talk("say", path=str(said.path)), alerts=alert(to=["notice", "say"]))
            self.order(world, 7, after(3))
            self.order(world, 8, after(3))
            world.settle()
            world.engine.tick()
            world.clock.pass_time(300)
            world.faults.restart()
            return world, said
        world, said = ready()
        world.engine.tick()
        world.settle()
        world.engine.tick()
        calls, told = world.faults.calls, ["2 rows in Box: Order 7 is late; Order 8 is late"]
        self.assertEqual((self.notices(world), said.all()), (told, told))
        for how in ("fail", "lost", "crash", "crash_after"):
            for call in range(1, calls + 1):
                with self.subTest(how=how, call=call):
                    world, said = ready()
                    world.rough = True
                    world.faults.plan = lambda n, name, write: how if n == call and name != "code.write" else None
                    for _ in range(8):
                        try:
                            world.engine.tick()
                            world.settle(60)
                        except Crash:
                            world.restart()
                            world.clock.pass_time(120)
                        except Unavailable:
                            world.clock.pass_time(60)
                    with contextlib.suppress(Unavailable):
                        world.minutes(12)
                    self.assertEqual(self.notices(world), told)
                    doubt = [one for one in world.feed() if one["text"].startswith("May not have been sent")]
                    # saiu e a ficha não pôde ser gravada: na dúvida a faixa diz, e ninguém ouve duas vezes. Não sair, só se o processo morreu
                    self.assertIn((said.all(), len(doubt)), [(told, 0), (told, 1), *([([], 1)] if how.startswith("crash") else [])])


class InRuns(Base):
    def runs(self, how: str) -> World:
        when = [{"rule": "passed", "field": "plan"}]
        return self.world([source("sheet", start={}), box("orders", "sheet", key=["email"], how=how)], [], alerts=alert(when, text="{email} is late"), zone="UTC")

    def go(self, world: World, *rows: dict[str, Any]) -> None:
        world.fill(rows)
        world.engine.start_run("person")
        world.settle()
        world.minutes(20)

    def test_the_same_row_every_day_is_told_once(self):
        for how in ("merge", "replace"):
            with self.subTest(how):
                world = self.runs(how)
                late, fine = {"email": "ana@x.com", "plan": after(-60)}, {"email": "bia@x.com", "plan": after(9000)}
                self.go(world, late, fine)
                self.go(world, late, fine)
                self.assertEqual([one["text"] for one in world.state.dump("notice").values()], ["ana@x.com is late"])
                self.assertEqual(len(world.state.dump("due:late")), 1)

    def test_a_row_that_left_a_replaced_table_can_warn_when_it_is_back(self):
        world, late = self.runs("replace"), {"email": "ana@x.com", "plan": after(-60)}
        self.go(world, late)
        self.go(world, {"email": "bia@x.com"})
        self.go(world, late)
        self.assertEqual([one["text"] for one in world.state.dump("notice").values()], ["ana@x.com is late"] * 2)


if __name__ == "__main__":
    unittest.main()
