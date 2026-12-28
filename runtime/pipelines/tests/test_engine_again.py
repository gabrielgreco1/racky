"""`ctx.again(when)`: uma coluna que muda com o relógio muda sozinha, no dia certo, sem nada chegar do app."""

from __future__ import annotations

import datetime as dt
import unittest
import zoneinfo
from typing import Any

from racky.engine import move
from tests import test_engine_move
from tests.memory_place import Crash
from tests.test_engine_world import AT, World, box, check, source, step

DAY = 86_400
FILES = {"steps.py": '''
def late(row, ctx):
    """Para uma linha por vez: o prometido está em `note`."""
    ctx.again(row.get("note"))
    late = bool(row.get("note")) and row["note"] < ctx.day.isoformat() and row.get("status") != "delivered"
    return {**row, "is_late": late, "word": "a late one" if late else "still on time"}

def same(row, ctx):
    return row

def open_only(row, ctx):
    if row.get("status") != "delivered":
        ctx.again(row.get("note"))
    return {**row, "is_late": bool(row.get("note")) and row["note"] < ctx.day.isoformat() and row.get("status") != "delivered"}

def table(rows, ctx):
    """Montada do zero, com as linhas guardadas."""
    people = ctx.rows("people")
    made = []
    for order in ctx.rows("shop"):
        ctx.again(order.get("note"), order)
        made.append({"order_id": order["order_id"], "status": order.get("status"), "people": len(people), "is_late": (order.get("note") or "9") < ctx.day.isoformat()})
    return made

def each(rows, ctx):
    for row in rows:
        ctx.again(row.get("note"), row)
    return [{**row, "is_late": (row.get("note") or "9") < ctx.day.isoformat()} for row in rows]

def two(rows, ctx):
    for row in [*ctx.rows("shop"), *ctx.rows("other")]:
        ctx.again(row.get("note"), row)
    return [{**row, "is_late": (row.get("note") or "9") < ctx.day.isoformat()} for row in rows]

def soon(row, ctx):
    ctx.again(ctx.now + 1)
    return {**row, "seen_at": int(ctx.now)}

def twice(row, ctx):
    ctx.again(row["note"])
    ctx.again(row["status"])
    return {**row, "today": ctx.day.isoformat()}

def odd(row, ctx):
    ctx.again(row["note"])
    return row

def lost(rows, ctx):
    ctx.again("2033-05-20")
    return rows

def made_up(rows, ctx):
    ctx.again("2033-05-20", {"order_id": "1"})
    return rows

def quiet(row, ctx):
    return {**row, "is_late": False}

def all_of_them(rows, ctx):
    return [{**row, "is_late": ctx.day.isoformat() > "2033-05-18"} for row in ctx.rows("sheet")]

def dies(row, ctx):
    ctx.again(row.get("note"))
    if row.get("note") and row["note"] < ctx.day.isoformat():
        raise ValueError("the day passed")
    return row
'''}
LATE = [{"rule": "one_of", "field": "is_late", "values": [True]}]
KEPT = [source("shop", tables=["orders"], keep=True), step("late", "shop"), box("orders", "late", key=["order_id"])]
COPY = [source("shop", tables=["orders"]), *KEPT[1:]]
BOTH = {"kept": KEPT, "copy": COPY, "far": [KEPT[0], step("first", "shop", function="same"), {**KEPT[1], "after": ["first"]}, KEPT[2]]}


def uses(name: str, nodes: list[dict[str, Any]] = KEPT) -> list[dict[str, Any]]:
    """O mesmo pipeline com outra função no passo."""
    return [{**node, "function": name} if node["id"] == "late" else node for node in nodes]


class Case(unittest.TestCase):
    def world(self, nodes=KEPT, **more) -> World:
        return World(self, nodes, files=FILES, **more)

    def order(self, world: World, id: int = 1, note: str | None = "2033-05-18", status: str = "paid", *, at: float | None = None, source: str = "shop",
              settle: bool = True, **more: Any) -> None:
        world.send(source, {"id": id, "status": status, "note": note, **more}, type="orders/updated", at=at)
        if settle:
            world.settle()

    def gone(self, world: World, id: int = 1, at: float | None = None) -> None:
        world.send("shop", {"id": id}, type="orders/delete", at=at)
        world.settle()

    def pass_time(self, world: World, at: float) -> None:
        """O relógio anda até lá, e o do lugar bate enquanto há o que fazer."""
        world.clock.at = max(world.clock.at, at)
        world.minutes(3)

    def late(self, world: World, table: str = "orders") -> dict[str, Any]:
        return {row["order_id"]: row.get("is_late") for row in world.box.rows(table)}

    def tickets(self, world: World, step: str = "late") -> list[str]:
        return sorted(world.state.dump(f"when:{step}"))

    def due(self, world: World, step: str = "late") -> list[float]:
        return [int(key[:13]) / 1000 for key in self.tickets(world, step)]


class Changes(Case):
    def test_a_day_passes_at_the_start_of_the_next_one_in_the_zone(self):
        for name, nodes in BOTH.items():
            for zone in ("UTC", "America/Sao_Paulo"):
                with self.subTest(name, zone=zone):
                    world = self.world(nodes, zone=zone)
                    midnight = dt.datetime(2033, 5, 19, tzinfo=zoneinfo.ZoneInfo(zone)).timestamp()
                    self.order(world)
                    self.assertEqual((self.late(world), self.due(world)), ({"1": False}, [midnight]))
                    self.pass_time(world, midnight - 300)
                    self.assertEqual(self.late(world), {"1": False})
                    self.pass_time(world, midnight)
                    self.assertEqual((self.late(world), self.tickets(world), world.held()), ({"1": True}, [], 0))
                    self.assertEqual((world.count()["rows"], world.box.rows("orders")[0]["word"]), (1, "a late one"))  # nada novo chegou
                    world.close()

    def test_the_newest_run_replaces_and_a_run_that_does_not_call_cancels(self):
        for name, nodes in BOTH.items():
            with self.subTest(name):
                world = self.world(uses("open_only", nodes))
                self.order(world, note="2033-05-18")
                self.order(world, note="2033-05-20")
                self.assertEqual(self.due(world), [AT - 4 * 3600 + 3 * DAY])
                self.order(world, 2, note="2033-05-18")
                self.order(world, 2, note="2033-05-18", status="delivered")
                self.assertEqual(len(self.tickets(world)), 1)
                self.pass_time(world, AT + DAY)
                self.assertEqual(self.late(world), {"1": False, "2": False})
                self.pass_time(world, AT + 3 * DAY)
                self.assertEqual(self.late(world), {"1": True, "2": False})
                world.close()

    def test_a_late_version_does_not_bring_an_old_date_back(self):
        for name, nodes in BOTH.items():
            with self.subTest(name):
                world = self.world(uses("open_only", nodes))
                self.order(world, status="delivered", at=AT - 10)
                self.order(world, status="paid", at=AT - 20)
                self.assertEqual(self.tickets(world), [])
                self.pass_time(world, AT + DAY)
                self.assertEqual([(row["status"], row["is_late"]) for row in world.box.rows("orders")], [("delivered", False)])
                world.close()

    def test_the_past_does_nothing_and_the_nearest_is_a_minute_away(self):
        world = self.world()
        self.order(world, note="2033-05-01")
        self.order(world, 2, note=None)
        self.assertEqual((self.late(world), self.tickets(world)), ({"1": True, "2": False}, []))
        world = self.world(uses("soon"))
        self.order(world)
        self.assertEqual(self.due(world), [world.clock.at + 60])
        world.minutes(5)
        self.assertLessEqual(len(world.code.did("step", "late")), 6)

    def test_of_two_dates_in_one_run_the_first_counts(self):
        world = self.world(uses("twice"))
        self.order(world, note="2033-05-20", status="2033-05-18")
        self.pass_time(world, AT + DAY)
        self.assertEqual((world.box.rows("orders")[0]["today"], self.due(world)), ("2033-05-19", [AT - 4 * 3600 + 3 * DAY]))

    def test_an_event_of_yesterday_that_compares_with_its_own_day_is_looked_at_again(self):
        world = self.world()
        self.order(world, note="2033-05-17", at=AT - 5 * 3600)  # 17 de maio; hoje é 18
        self.assertEqual(self.late(world), {"1": False})
        world.minutes(3)
        self.assertEqual((self.late(world), self.tickets(world)), ({"1": True}, []))


class Rows(Case):
    MADE = [KEPT[0], source("people", "shop", tables=["customers"], keep=True), step("late", "shop", "people", function="table"), KEPT[2]]

    def test_a_step_over_kept_rows_says_which_row(self):
        world = self.world(self.MADE)
        self.order(world)
        self.order(world, 2, note="2033-05-20")
        world.send("people", {"id": 7, "name": "Ana"}, type="customers/update")
        world.settle()
        self.assertEqual(len(self.tickets(world)), 2)
        self.pass_time(world, AT + DAY)
        self.assertEqual((self.late(world), len(self.tickets(world))), ({"1": True, "2": False}, 1))
        self.assertEqual({row["people"] for row in world.box.rows("orders")}, {1})
        self.gone(world, 2)
        self.pass_time(world, AT + 3 * DAY)
        self.assertEqual((self.late(world), self.tickets(world), world.held()), ({"1": True}, [], 0))

    def test_a_step_that_gets_rows(self):
        for name, nodes in BOTH.items():
            with self.subTest(name):
                world = self.world(uses("each", nodes))
                world.send("shop", [{"id": id, "status": "paid", "note": f"2033-05-{17 + id}"} for id in (1, 2)], type="orders/updated")
                world.settle()
                self.pass_time(world, AT + DAY)
                self.assertEqual(self.late(world), {"1": True, "2": False})
                self.pass_time(world, AT + 2 * DAY)
                self.assertEqual((self.late(world), self.tickets(world)), ({"1": True, "2": True}, []))
                world.close()

    def test_two_sources_that_are_not_kept(self):
        nodes = [source("shop", tables=["orders"]), source("other", "shop", tables=["orders"]), step("late", "shop", "other", function="two"), KEPT[2]]
        world = self.world(nodes)
        self.order(world)
        self.order(world, 2, source="other")
        self.pass_time(world, AT + DAY)
        self.assertEqual(self.late(world), {"1": True, "2": True})

    def test_a_step_after_a_table(self):
        nodes = [source("shop", tables=["orders"]), box("raw", "shop", key=["order_id"]), step("late", "raw"), KEPT[2]]
        world = self.world(nodes)
        self.order(world)
        self.order(world, 2)
        self.gone(world, 2)
        self.pass_time(world, AT + DAY)
        self.assertEqual((self.late(world)["1"], self.tickets(world), world.held()), (True, [], 0))


class Words(Case):
    def test_a_deleted_row_does_not_come_back(self):
        for name, nodes in BOTH.items():
            with self.subTest(name):
                world = self.world(nodes)
                self.order(world)
                self.gone(world)
                self.pass_time(world, AT + DAY)
                self.assertEqual((world.box.rows("orders"), self.tickets(world)), ([], []))
                world.close()

    def test_it_is_not_a_new_word_of_the_app(self):
        """O outro app corrigiu o estado do pedido depois; a volta do primeiro não desfaz, e a conta do passo muda."""
        for keep in (True, False):
            with self.subTest(keep=keep):
                nodes = [source("shop", tables=["orders"], keep=keep), source("other", "shop", tables=["orders"], keep=keep), step("late", "shop", "other"), KEPT[2]]
                world = self.world(nodes)
                self.order(world, status="paid", at=AT - 20)
                self.order(world, status="packed", source="other", at=AT - 10)
                self.pass_time(world, AT + DAY)
                self.assertEqual([(row["status"], row["is_late"]) for row in world.box.rows("orders")], [("packed", True)])
                world.close()

    def test_the_same_version_sent_again_does_not_undo_it(self):
        """O app manda outra vez, com outro id, o que já tinha dito. No dia daquele aviso o pedido ainda não estava atrasado."""
        for name, nodes in BOTH.items():
            with self.subTest(name):
                world = self.world(nodes)
                self.order(world, at=AT)
                self.pass_time(world, AT + DAY)
                self.order(world, at=AT)
                self.assertEqual((self.late(world), self.tickets(world)), ({"1": True}, []))
                world.close()

    def test_a_count_from_before_midnight_that_lands_after_does_not_win(self):
        """Um segundo antes, uma pessoa nova refez todos os pedidos. Quem fazia isso demorou, e gravou depois que a volta já tinha gravado."""
        world = self.world(Rows.MADE)
        self.order(world)
        midnight = self.due(world)[0]
        world.clock.at = midnight - 1
        other, real = world.another(), world.engine.landing.deliver

        def slow(*given: Any) -> Any:
            world.engine.landing.deliver = real
            world.clock.at = midnight + 1
            other.tick()
            while messages := world.place.queue.receive(10, 90):
                other.work(messages, world.clock.at + 60)
            self.assertEqual(world.state.dump("row:orders")["1"]["row"]["is_late"], True)
            return real(*given)
        world.engine.landing.deliver = slow
        world.send("people", {"id": 7, "name": "Ana"}, type="customers/update")
        world.settle()
        self.assertEqual((self.late(world), world.box.rows("orders")[0]["people"]), ({"1": True}, 1))
        world.minutes(3)
        self.assertEqual(self.late(world), {"1": True})

    def test_a_channel_hears_each_version_once(self):
        nodes = {name: [*some, box("all", "late", how="append"), box("bad", "late", how="append", when=LATE)] for name, some in BOTH.items()}
        for name, some in nodes.items():
            for function in ("late", "each"):
                with self.subTest(name, function=function):
                    world = self.world(uses(function, some))
                    self.order(world)
                    self.assertEqual((len(world.box.rows("all")), world.box.rows("bad")), (1, []))
                    self.pass_time(world, AT + DAY)
                    self.assertEqual((len(world.box.rows("all")), len(world.box.rows("bad"))), (1, 1))
                    self.order(world, status="packed")
                    self.assertEqual((len(world.box.rows("all")), len(world.box.rows("bad"))), (2, 2))
                    world.close()


    def test_a_newer_version_on_its_way_is_the_one_that_tells_the_channel(self):
        """A versão nova já está guardada, e quem a trouxe morreu antes de o passo a ver. A volta conta a coluna, e a mensagem espera por ela."""
        world = self.world([*KEPT, box("bad", "late", how="append", when=LATE)])
        world.rough = True
        self.order(world)
        world.clock.at = AT + DAY
        world.engine.tick()
        wake = world.place.queue.receive(10, 1000)
        self.order(world, status="packed", settle=False)
        world.faults.plan = lambda call, name, write: "crash" if name == "code.step" else None
        with self.assertRaises(Crash):
            world.work()
        world.faults.plan = None
        world.restart().work(wake, world.clock.at + 60)
        world.minutes(1)
        self.assertEqual((self.late(world), world.box.rows("bad")), ({"1": True}, []))
        self.pass_time(world, world.clock.at + 1000)
        self.assertEqual([row["status"] for row in world.box.rows("bad")], ["packed"])


class Wrong(Case):
    def why(self, world: World) -> str:
        return next(iter(world.incidents().values()))["why"] if world.incidents() else ""

    def test_the_sentences(self):
        self.assertIn("got 'soon'", self.said("odd", note="soon"))
        self.assertIn("ctx.again(when, row)", self.said("lost"))
        self.assertIn("came from a source", self.said("made_up"))

    def said(self, function: str, note: str = "2033-05-18") -> str:
        world = self.world(uses(function))
        self.order(world, note=note)
        self.assertEqual((world.held(), self.tickets(world)), (1, []))
        return next(iter(next(doc for part, _ in list(world.state.all) if part.startswith("held:") for doc in world.state.dump(part).values()) for _ in (0,)))["why"]

    def test_runs_refuse_it(self):
        world = self.world([source("sheet", start={}), step("late", "sheet", function="soon"), box("orders", "late", key=["email"])],
                           mode="runs", schedule={"every": "1h"})
        world.fill([{"email": "a@x.com", "plan": "x"}])
        run = world.engine.start_run("person")
        world.settle(600)
        errors = [node["error"] for doc in world.state.dump("run").values() if doc["id"] == run for node in doc["nodes"].values() if node.get("error")]
        self.assertIn('only for "mode": "live"', str(errors))

    def test_in_runs_every_run_can_look_at_every_kept_row(self):
        """O que a frase de cima manda fazer, com nada novo na segunda corrida."""
        world = self.world([source("sheet", start={}, keep=True), step("late", "sheet", function="all_of_them"), box("orders", "late", key=["email"])],
                           mode="runs", schedule={"every": "1h"})
        world.fill([{"email": "a@x.com", "plan": "x"}])
        for late in (False, True):
            world.engine.start_run("person")
            world.settle(600)
            self.assertEqual([row["is_late"] for row in world.box.rows("orders")], [late])
            world.clock.at += DAY

    def test_what_breaks_on_the_day_is_held_and_comes_back(self):
        for name, nodes in BOTH.items():
            with self.subTest(name):
                world = self.world(uses("dies", nodes))
                self.order(world)
                self.pass_time(world, AT + DAY)
                self.assertEqual((world.held(), len(world.incidents())), (1, 1))
                world.nodes = nodes
                world.restart()
                world.engine.release(next(iter(world.state.dump("incident"))))
                world.settle()
                world.minutes(2)
                self.assertEqual((self.late(world), world.held(), self.tickets(world)), ({"1": True}, 0, []))
                self.assertEqual(world.count().get("held", 0), 0)
                world.close()

    def test_one_bad_row_does_not_hold_the_others(self):
        for function in ("late", "each"):
            with self.subTest(function):
                world = self.world([*uses(function)[:2], check("good", "late", rules=[{"rule": "not_one_of", "field": "status", "values": ["broken"]}]),
                                    box("orders", "good", key=["order_id"])])
                for id in range(1, 6):
                    self.order(world, id)
                self.order(world, 3, status="broken")
                self.assertEqual(world.held(), 1)
                self.pass_time(world, AT + DAY)
                self.assertEqual(self.late(world), {str(id): id != 3 for id in range(1, 6)})
                world.close()


class Once(Case):
    CHANNELS = [box("all", "late", how="append"), box("bad", "late", how="append", when=LATE)]

    def end(self, world: World) -> tuple[Any, ...]:
        return self.late(world), len(world.box.rows("all")), len(world.box.rows("bad")), self.tickets(world), world.held(), world.count().get("rows")

    def test_death_after_every_write(self):
        """Morre em cada gravação, uma de cada vez, do aviso até o dia seguinte."""
        good = ({"1": True}, 1, 1, [], 0, 1)
        for name, nodes in BOTH.items():
            at = 0
            while True:
                world, seen, died = self.world([*nodes, *self.CHANNELS]), [], []
                world.rough = True

                def plan(call: int, name: str, write: int, at: int = at, seen: list = seen, died: list = died) -> str | None:
                    seen.extend([name] if write else [])
                    if len(seen) > at and not died:
                        died.append(name)
                        return "crash_after"
                    return None
                world.faults.plan = plan
                self.live(world)
                if not died:
                    world.close()
                    break
                with self.subTest(name, at=at, died=died):
                    self.assertEqual(self.end(world), good)
                world.close()
                at += 1
            self.assertGreater(at, 40)

    def live(self, world: World) -> None:
        def alive(do: Any) -> None:
            for _ in range(5):
                try:
                    return do()
                except Crash:
                    world.restart()
        alive(lambda: self.order(world, settle=False, id=1))
        for moment in (AT + 400, AT + DAY, AT + DAY + 1200):
            world.clock.at = max(world.clock.at, moment)
            alive(lambda: world.minutes(3))

    def dying(self, world: World, where: Any, name: str, do: Any) -> None:
        """O processo morre quando chega a `where.name`."""
        def die(*_: Any, **__: Any) -> None:
            raise Crash
        setattr(where, name, die)
        with self.assertRaises(Crash):
            do()
        world.restart()

    def test_the_last_count_wins_even_when_two_tries_died(self):
        """O aviso contou no dia 18 e morreu depois de marcar; a volta contou no 19 e morreu antes de marcar. No 21 o aviso volta primeiro: vale a conta dele."""
        for name, nodes in BOTH.items():
            with self.subTest(name):
                world = self.world(uses("twice", nodes))
                world.rough = True
                self.order(world, note="2033-05-20", status="2033-05-18", settle=False)
                self.dying(world, world.engine.desk, "close", world.work)
                world.clock.at += 200
                event = world.place.queue.receive(10, 10 ** 7)
                world.clock.at = self.due(world)[0] + 10
                world.engine.tick()
                self.dying(world, world.engine.dates, "note", lambda: [world.work() for _ in range(5)])
                world.clock.at = AT + 3 * DAY
                world.engine.work(event, world.clock.at + 60)
                self.pass_time(world, world.clock.at + 2000)
                self.assertEqual(([row["today"] for row in world.box.rows("orders")], self.tickets(world)), (["2033-05-21"], []))
                world.close()

    def test_a_wake_of_an_older_version_does_not_count_over_the_newer_one(self):
        """A volta da versão 1 achou a versão 2 já guardada, e contou antes da data dela. O aviso da 2, que tinha morrido, volta depois da data."""
        world = self.world()
        world.rough = True
        self.order(world, note="2033-05-18")
        world.clock.at = AT + DAY
        world.engine.tick()
        wake = world.place.queue.receive(10, 10 ** 7)
        self.order(world, note="2033-05-20", settle=False)
        self.dying(world, world.engine.desk, "close", world.work)
        world.engine.work(wake, world.clock.at + 60)
        self.assertEqual(self.late(world), {"1": False})
        world.clock.at = AT + 3 * DAY
        world.settle()                       # o aviso, antes de o relógio bater
        self.pass_time(world, world.clock.at + 2000)
        self.assertEqual((self.late(world), self.tickets(world)), ({"1": True}, []))

    def test_the_same_message_twice(self):
        for name, nodes in BOTH.items():
            with self.subTest(name):
                world = self.world([*nodes, *self.CHANNELS])
                self.order(world)
                self.order(world, 2)
                world.clock.at = AT + DAY
                real = world.place.queue.send
                world.place.queue.send = lambda bodies, **more: [real(bodies, **more) for _ in range(2)][0]
                world.minutes(3)
                self.assertEqual(self.end(world), ({"1": True, "2": True}, 2, 2, [], 0, 2))
                world.close()


class Place(Case, test_engine_move.Moving):
    def test_paused_waits_and_goes_on(self):
        world = self.world()
        self.order(world)
        world.engine.pause(True)
        self.pass_time(world, AT + DAY)
        self.assertEqual(self.late(world), {"1": False})
        world.engine.pause(False)
        world.minutes(3)
        self.assertEqual(self.late(world), {"1": True})

    def test_the_daily_limit_holds_it_until_tomorrow(self):
        world = self.world(limits={"events_per_day": 2})
        self.order(world, 1, note="2033-05-18")
        self.pass_time(world, AT + DAY - 4 * 3600 - 600)
        world.clock.at = AT + DAY - 4 * 3600 + 5
        self.order(world, 2, note="2033-06-30")
        self.order(world, 3, note="2033-06-30")
        world.minutes(3)
        self.assertEqual(self.late(world)["1"], False)
        self.pass_time(world, AT + 2 * DAY)
        self.assertEqual(self.late(world), {"1": True, "2": False, "3": False})

    def test_a_step_that_leaves_takes_its_dates(self):
        world = self.world()
        self.order(world)
        world.minutes(1)
        world.nodes = [KEPT[0], box("orders", "shop", key=["order_id"])]
        world.restart()
        self.pass_time(world, AT + DAY)
        self.assertEqual((self.tickets(world), world.state.dump("again:late"), world.incidents()), ([], {}, {}))

    def test_new_code_that_no_longer_asks_ends_by_itself(self):
        world = self.world()
        self.order(world)
        world.minutes(1)
        (world.folder / "steps.py").write_text("def late(row, ctx):\n    return {**row, 'is_late': None}\n")
        world.restart()
        self.pass_time(world, AT + DAY)
        self.assertEqual((self.tickets(world), self.late(world)), ([], {"1": None}))
        world.minutes(2)
        self.assertEqual(world.state.dump("meta")["health"].get("again"), [])

    def test_a_pipeline_that_never_asks_pays_nothing(self):
        world = World(self, KEPT, files={"steps.py": "def late(row, ctx):\n    return row\n"})
        self.order(world)
        world.minutes(2)
        self.assertEqual([part for part, _ in world.state.all if part.startswith(("again:", "when:"))], [])
        self.assertNotIn("again", world.state.dump("meta")["health"])

    def test_it_moves_with_the_pipeline(self):
        for name, nodes in BOTH.items():
            with self.subTest(name):
                world = self.begin(self.world([*nodes, box("all", "late", how="append")]))
                self.order(world)
                self.order(world, 2, note="2033-05-20")
                self.order(world, 3, note="2033-05-01")
                place, engine = self.there(world)
                self.stop(world)
                counts = move.copy(world.place, place, lambda _: None, now=world.clock)
                self.assertEqual((counts["when:late"], counts["again:late"]), (2, 2 if name == "kept" else 3))
                self.go(world, place, engine)
                self.pass_time(world, AT + DAY)
                self.assertEqual((self.late(world), len(world.box.rows("all")), len(self.tickets(world))), ({"1": True, "2": False, "3": True}, 3, 1))
                world.close()

    def test_thousands_at_midnight_leave_room_for_the_others(self):
        world = self.world()
        world.send("shop", [{"id": id, "status": "paid", "note": "2033-05-18"} for id in range(1, 3001)], type="orders/updated")
        world.settle()
        self.assertEqual(len(self.tickets(world)), 3000)
        world.clock.at = AT + DAY
        world.engine.tick()
        self.assertGreaterEqual(len(self.tickets(world)), 1000)   # não foi tudo de uma vez
        self.order(world, 9999, note="2033-05-30", settle=False)
        for _ in range(4):
            world.work()
        self.assertLessEqual(max(len(job["batch"]["rows"]) for job in world.code.did("step", "late")), 100)
        world.minutes(5)
        late = self.late(world)
        self.assertEqual((sum(late.values()), len(late), self.tickets(world)[1:]), (3000, 3001, []))


if __name__ == "__main__":
    unittest.main()
