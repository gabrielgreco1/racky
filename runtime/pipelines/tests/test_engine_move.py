"""Mudar de lugar: o que chega depois acha tudo como estava, e ninguém aparece duas vezes nem ouve a mesma coisa de novo."""

from __future__ import annotations

import unittest
from typing import Any
from unittest import mock

from racky.engine import move, swap
from racky.engine.core import Engine
from racky.places import package
from racky.ports import PlaceError, Unavailable
from tests.memory_place import Crash, memory_place
from tests.test_engine_alerts import after, alert
from tests.test_engine_once import TALK, Said, talk
from tests.test_engine_runs import Base
from tests.test_engine_world import World, box, source, step, without

ODD = {"price.py": "def price(row):\n    if row.get('status') == 'broken':\n        raise ZeroDivisionError('no price')\n    return row\n"}


class Moving(unittest.TestCase):
    def begin(self, world: World) -> World:
        """Na vida real o código está em `code/`, como quem publica o deixa."""
        swap.publish(world.place, package.files(world.pipeline(), "aws"), by="Gabriel", why="published", now=world.clock.at)
        return world

    def there(self, world: World) -> Any:
        """O lugar novo, criado, com o mesmo código e parado."""
        place = memory_place("gcp", at=world.clock.at)
        place.secrets.all.update(world.place.secrets.all)
        content = package.files(world.pipeline(), "aws")
        swap.publish(place, content, by="Gabriel", why="published", now=world.clock.at)
        engine = Engine(place, world.pipeline(), world.code, place.clock)
        world._engines.append(engine)
        engine.pause(True)
        engine.tick()
        return place, engine

    def stop(self, world: World) -> None:
        world.engine.pause(True)
        world.minutes(1)

    def go(self, world: World, place: Any, engine: Engine) -> None:
        """Dali em diante o mundo é o lugar novo."""
        place.clock.at = world.clock.at
        world.place, world.clock, world.state, world.faults, world.engine = place, place.clock, place.state, place.faults, engine
        engine.pause(False)


class Live(Moving):
    def nodes(self, said: Said) -> list[dict[str, Any]]:
        return [source("shop"), source("chat"), source("sheet", start={"every": "5m"}, keep=True), step("clean", "shop", "chat", "sheet"),
                step("match", "clean", match={"by": ["email", "phone"], "into": "customer_id"}), box("people", "match", key=["customer_id"]),
                talk("say", "people", path=str(said.path), text="{name} is {plan}"), step("price", "shop", code="price.py"),
                box("orders", "price", key=["order_id"])]

    def story(self, moved: bool) -> tuple[World, Said]:
        said = Said(self)
        world = self.begin(World(self, self.nodes(said), files={**TALK, **ODD}, zone="UTC", alerts=alert()))
        world.fill([{"email": "ana@x.com", "plan": "gold"}])
        world.send("shop", {"id": 1, "email": "ana@x.com", "name": "Ana"}, id="c1")
        world.send("chat", {"phone": "+5511987654321", "text": "hi"}, id="m1")
        world.send("shop", {"id": 7, "status": "open", "note": after(40)}, type="orders/create", id="o7")
        world.send("shop", {"id": 8, "status": "broken"}, type="orders/create", id="o8")
        world.minutes(6)
        if moved:
            place, engine = self.there(world)
            self.stop(world)
            world.send("shop", {"id": 2, "email": "bia@x.com", "name": "Bia"}, id="c2")  # chegou no antigo, já parado
            world.settle()
            counts = move.copy(world.place, place, lambda _: None, now=world.clock)
            self.assertEqual((counts["row:people"], counts["held:paused"] > 0), (2, True))
            self.go(world, place, engine)
        else:
            world.minutes(1)
            world.send("shop", {"id": 2, "email": "bia@x.com", "name": "Bia"}, id="c2")
        world.send("shop", {"id": 1, "email": "ana@x.com", "name": "Ana"}, id="c1")  # o app repete um aviso de antes da mudança
        world.send("shop", {"id": 1, "email": "ana@x.com", "phone": "+5511987654321", "name": "Ana"}, id="c3")  # as duas pessoas são uma
        world.minutes(3)
        (world.folder / "price.py").write_text("def price(row):\n    return row\n")
        world.restart() if not moved else None
        world.engine.release(next(one["id"] for one in world.incidents().values() if one["node"] == "price"))
        world.minutes(60)
        return world, said

    def test_it_ends_the_same_as_if_it_had_never_moved(self):
        (stayed, first), (moved, second) = self.story(False), self.story(True)
        for table in ("people", "orders"):
            self.assertEqual(without(moved.box.rows(table), "customer_id"), without(stayed.box.rows(table), "customer_id"), table)
        self.assertEqual(sorted(second.all()), sorted(first.all()))
        self.assertEqual([one["text"] for one in moved.state.dump("notice").values()], ["Order 7 is late"])
        self.assertEqual((moved.held(), moved.left(), set(moved.incidents()), moved.count()), (stayed.held(), [], set(stayed.incidents()), stayed.count()))
        self.assertEqual({id: moved.count(f"dest:{id}")["rows"] for id in ("people", "orders")}, {id: stayed.count(f"dest:{id}")["rows"] for id in ("people", "orders")})

    def small(self) -> tuple[World, Any, Engine]:
        world = self.begin(World(self, [source("shop"), box("orders", "shop", key=["order_id"])]))
        for id in range(4):
            world.send("shop", {"id": id, "status": "paid"}, type="orders/create", id=f"o{id}")
        world.minutes(2)
        place, engine = self.there(world)
        self.stop(world)
        return world, place, engine

    @mock.patch("racky.engine.kit.AGAIN", (0, 0, 0))  # sem dormir de verdade
    def test_dying_or_failing_at_any_moment_and_copying_again(self):
        world, place, _ = self.small()
        place.faults.restart()
        said: list[str] = []
        self.assertEqual(move.copy(world.place, place, said.append, now=world.clock)["row:orders"], 4)
        self.assertEqual(said, ["Copying the rows of orders", "Copying what already came from shop", "Copying what each row of shop looked like", "Checking the copy"])
        calls = place.faults.calls
        for how in ("fail", "crash", "crash_after"):
            for call in range(1, calls + 1, 5):  # "fail": e continua sem responder, porque uma leitura só que falhou é repetida ali mesmo
                with self.subTest(how=how, call=call):
                    place, engine = self.there(world)
                    place.faults.restart()
                    place.faults.plan = lambda n, name, write: how if n == call or how == "fail" and n > call else None
                    with self.assertRaises((Crash, Unavailable)):
                        move.copy(world.place, place, lambda _: None, now=world.clock)
                    place.faults.restart()
                    move.copy(world.place, place, lambda _: None, now=world.clock)
                    for part in ("row:orders", "seen:shop", "columns:orders"):
                        self.assertEqual(place.state.dump(part), world.state.dump(part))

    def test_a_second_copy_forgets_what_the_old_place_already_solved(self):
        """A pessoa desistiu no meio, ligou o antigo de novo, resolveu o que estava segurado, e só depois mudou."""
        world = self.begin(World(self, [source("shop"), step("price", "shop", code="price.py"), box("orders", "price", key=["order_id"])], files=ODD))
        world.send("shop", {"id": 1, "status": "broken"}, type="orders/create")
        world.minutes(2)
        place, _ = self.there(world)
        self.stop(world)
        move.copy(world.place, place, lambda _: None, now=world.clock)
        [incident] = world.incidents().values()
        self.assertEqual(len(place.state.dump(f"held:{incident['id']}")), 1)
        world.engine.pause(False)
        world.engine.discard(incident["id"])
        world.minutes(2)
        self.stop(world)
        move.copy(world.place, place, lambda _: None, now=world.clock)
        self.assertEqual((place.state.dump(f"held:{incident['id']}"), place.state.dump("incident")[incident["id"]]["state"]), ({}, "closed"))

    def test_it_says_why_it_cannot_copy_yet(self):
        def why(world: World, place: Any) -> str:
            with self.assertRaises(PlaceError) as refused:
                move.copy(world.place, place, lambda _: None, now=world.clock)
            return str(refused.exception)
        world, place, engine = self.small()
        move.copy(world.place, place, lambda _: None, now=world.clock)
        engine.pause(False)
        self.assertEqual(why(world, place), "Pause it in both places first.")
        engine.pause(True)
        self.assertEqual(why(world, place), "The new place already has data of its own.")
        world, place, _ = self.small()
        world.state.put("batch", "0000000000001-dead", {"void": True})  # quem morreu no meio, e já foi refeito por outro
        self.assertEqual(move.copy(world.place, place, lambda _: None, now=world.clock)["row:orders"], 4)
        world.engine.pause(False)
        world.send("shop", {"id": 9}, type="orders/create")
        world.settle()
        world.engine.pause(True)
        self.assertTrue(world.state.dump("batch"), "ninguém somou o último lote ainda, e isso não segura a mudança")
        self.assertEqual(move.copy(world.place, place, lambda _: None, now=world.clock)["row:orders"], 5)
        self.assertEqual(place.state.dump("count")["total"]["events"], 5)
        world.send("shop", {"id": 10}, type="orders/create")
        self.assertEqual(why(world, place), "Some work is still finishing in the old place. Try again in a minute.")

    def test_what_still_came_to_the_old_address_after_the_change(self):
        world, place, engine = self.small()
        move.copy(world.place, place, lambda _: None, now=world.clock)
        old, before = world.place, world.engine
        self.go(world, place, engine)
        for id in (3, 50):  # um deles o app já tinha mandado
            world.engine = before
            world.send("shop", {"id": id, "status": "paid"}, type="orders/create", id=f"o{id}")
        for message in old.queue.receive(10, 60):
            before.work([message], old.clock.at + 60)
        self.assertEqual((move.late(old, place), move.late(old, place)), (2, 0))
        world.engine = engine
        world.minutes(2)
        self.assertEqual((len(world.box.rows("orders")), world.count()["events"], world.count()["repeated"]), (5, 5, 1))


class Told(Moving):
    def test_a_message_that_went_out_just_before_the_old_place_died_is_not_sent_again(self):
        said = Said(self)
        world = self.begin(World(self, [source("shop"), box("orders", "shop", key=["order_id"]), talk("say", "orders", path=str(said.path))], files=TALK))
        world.faults.plan = lambda n, name, write: "crash_after" if name == "code.write" and world.code.did("write", "say") else None
        world.send("shop", {"id": 7, "status": "paid"}, type="orders/create")
        with self.assertRaises(Crash):
            world.settle()
        world.restart()
        world.engine.pause(True)
        world.clock.pass_time(400)
        place, engine = self.there(world)
        self.stop(world)
        self.assertGreater(move.copy(world.place, place, lambda _: None, now=world.clock).get("sent:say", 0), 0)
        self.go(world, place, engine)
        world.minutes(5)
        self.assertEqual((said.all(), world.left()), (["7 is paid"], []))
        self.assertEqual([one["text"] for one in world.feed() if one["source"] == "say"], ["May not have been sent: 7 is paid"])


class InRuns(Base, Moving):
    def test_the_runs_go_on_counting_and_nothing_is_told_twice(self):
        said = Said(self)
        world = self.begin(self.world([source("sheet", start={}), talk("say", "sheet", path=str(said.path), text="{email} has {plan}")], files=TALK))
        for _ in range(2):
            world.engine.start_run("person")
            world.settle()
        world.minutes(1)
        place, engine = self.there(world)
        self.stop(world)
        move.copy(world.place, place, lambda _: None, now=world.clock)
        self.go(world, place, engine)
        self.assertEqual(world.engine.start_run("person"), 3)
        world.settle()
        self.assertEqual((self.states(world, 3)["say"], len(said.all())), ("done", 6))

    def test_a_run_in_the_middle_is_finished_or_stopped_first(self):
        world = self.begin(self.world([source("sheet", start={}), box("plans", "sheet", key=["email"])]))
        world.engine.start_run("person")
        place, _ = self.there(world)
        self.stop(world)
        with self.assertRaisesRegex(PlaceError, "^Run 1 is not finished"):
            move.copy(world.place, place, lambda _: None, now=world.clock)


if __name__ == "__main__":
    unittest.main()
