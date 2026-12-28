"""O mesmo registro mais de uma vez numa página só, com a mesma hora: um feed de mudanças traz o criado e o apagado juntos. Vale a posição na página."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from racky.control import story
from racky.engine import trace
from racky.engine.core import Engine
from racky.places import mac
from racky.places.mac.ports import FileVault
from tests.test_engine_world import _HOOK, AT, FILES, World, _app, box, source, step

DAY = 86_400
FEED = {
    "connectors/feed/connector.json": _app("feed", receives=_HOOK, settings=[{"name": "sheet", "title": "File"}], asks={"every": "5m"}, gives={"orders": {
        "key": ["order_id"], "fields": {"order_id": {"type": "id", "needed": True, "from": "id"}, "status": {"type": "text"}, "note": {"type": "text"}}}}),
    "connectors/feed/connector.py": FILES["connectors/sheet/connector.py"].replace('"rows"', '"orders"')
    + "\n\ndef rows(ctx, event):\n    return {'orders': event.body}\n",
    "steps.py": '''
def one(row):
    return {**row, "word": "seen"}

def many(rows):
    return [{**row, "word": "seen"} for row in rows]

def built(rows):
    return [{"order_id": row["order_id"], "status": row.get("status")} for row in rows]

def made(row):
    return {"order_id": row["order_id"], "status": row.get("status")}

def joined(row, ctx):
    """Como um agente escreve: a linha que chegou, ou as guardadas quando foi outra fonte que acordou o passo."""
    orders = [row] if row["_source"] == "feed" else ctx.rows("feed")
    return [{"order_id": one["order_id"], "status": one.get("status"), "people": len(ctx.rows("shop"))} for one in orders]

def whole(rows, ctx):
    return [{"order_id": row["order_id"], "status": row.get("status"), "people": len(ctx.rows("shop"))} for row in ctx.rows("feed")]

def late(row, ctx):
    ctx.again(row.get("note"))
    return {**row, "is_late": bool(row.get("note")) and row["note"] < ctx.day.isoformat()}
''',
}


def new(status: str = "new", id: int = 5743, **more: Any) -> dict[str, Any]:
    return {"id": id, "status": status, **more}


GONE = {"id": 5743, "_deleted": True}
STORIES = {   # o que a página traz deste pedido, em ordem → como ele fica
    "created, deleted": ([new(), GONE], None),
    "deleted, created": ([GONE, new()], "new"),
    "created, deleted, created": ([new(), GONE, new("back")], "back"),
    "deleted, created, deleted": ([GONE, new(), GONE], None),
    "created, changed": ([new(), new("paid")], "paid"),
}


def shape(function: str = "", keep: bool = True, more: bool = False) -> list[dict[str, Any]]:
    """Uma fonte, um passo, uma tabela. `more`: e outra fonte guardada que acorda o passo."""
    other = [source("shop", tables=["customers"], keep=True)] if more else []
    middle = [step(function, "feed", *(["shop"] if more else []))] if function else []
    return [source("feed", start={"every": "5m", "webhook": True}, keep=keep), *other, *middle,
            box("orders", function or "feed", key=["order_id"])]


SHAPES = {"no step": shape(), "no step, not kept": shape(keep=False), **{name: shape(name) for name in ("one", "many", "built", "made")},
          **{f"{name}, not kept": shape(name, keep=False) for name in ("one", "many", "built", "made")},
          **{f"{name}, two sources": shape(name, more=True) for name in ("whole", "joined")}}


class Case(unittest.TestCase):
    maxDiff = 4000

    def world(self, nodes: list[dict[str, Any]], **more: Any) -> World:
        return World(self, nodes, files=FEED, at=AT + 0.4567, **more)   # um relógio de verdade não anda de segundo em segundo

    def ask(self, world: World, pages: list[list[dict[str, Any]]]) -> None:
        """O app é perguntado, e responde com estas páginas."""
        world.sheet.write_text(json.dumps({"pages": pages}))
        world.clock.at += 300
        world.engine.tick()
        world.settle()

    def status(self, world: World, table: str = "orders") -> dict[str, Any]:
        return {row["order_id"]: row["status"] for row in world.box.rows(table)}

    def expected(self, left: str | None) -> dict[str, str]:
        return {"1": "other", **({"5743": left} if left else {})}


class Order(Case):
    def test_in_one_page(self):
        for name, nodes in SHAPES.items():
            for told, (rows, left) in STORIES.items():
                with self.subTest(name, told=told):
                    world = self.world(nodes)
                    self.ask(world, [[new("other", 1), *rows]])
                    self.assertEqual((self.status(world), world.incidents()), (self.expected(left), {}))
                    world.close()

    def test_in_one_notice(self):
        for name, nodes in SHAPES.items():
            for told, (rows, left) in STORIES.items():
                with self.subTest(name, told=told):
                    world = self.world(nodes)
                    world.send("feed", [new("other", 1), *rows])
                    world.settle()
                    self.assertEqual((self.status(world), world.incidents()), (self.expected(left), {}))
                    world.close()

    def test_across_pages_that_came_at_once(self):
        """O relógio não andou entre uma página e outra, e a fila as entrega em qualquer ordem."""
        for name, nodes in SHAPES.items():
            for told, (rows, left) in STORIES.items():
                for backwards in (False, True):
                    with self.subTest(name, told=told, backwards=backwards):
                        world = self.world(nodes)
                        world.sheet.write_text(json.dumps({"pages": [[new("other", 1)], *([row] for row in rows)]}))
                        world.engine.tick()
                        world.work(1)
                        messages = world.place.queue.receive(10, 90)
                        self.assertEqual(len(messages), 1 + len(rows))
                        for message in reversed(messages) if backwards else messages:
                            world.engine.work([message], world.clock.at + 60)
                        world.settle()
                        self.assertEqual((self.status(world), world.incidents()), (self.expected(left), {}))
                        world.close()

    def test_a_page_so_big_that_it_is_kept_in_pieces(self):
        many = [new("other", id) for id in range(10_000, 10_000 + trace.LINES)]
        for name in ("one", "one, not kept"):
            for told, (rows, left) in STORIES.items():
                with self.subTest(name, told=told):
                    world = self.world(SHAPES[name])
                    self.ask(world, [[rows[0], *many, *rows[1:]]])
                    self.assertEqual((self.status(world).get("5743"), len(world.box.rows("orders"))), (left, len(many) + bool(left)))
                    world.close()

    def test_in_runs(self):
        for name in ("no step", "one", "many", "built", "made", "one, not kept", "whole, two sources", "joined, two sources"):
            for told, (rows, left) in STORIES.items():
                for asked in (False, True):
                    with self.subTest(name, told=told, asked=asked):
                        nodes = [{name: value for name, value in node.items() if name != "start" or node["id"] == "shop" or not asked} for node in SHAPES[name]]
                        world = self.world(nodes, mode="runs", **({"schedule": {"every": "24h"}} if asked and len(nodes) < 4 else {}))
                        page = [new("other", 1), *rows]
                        world.fill(page if asked else [])
                        world.engine.start_run("test") if asked else world.send("feed", page)
                        world.settle(200)
                        self.assertEqual((self.status(world), world.incidents()), (self.expected(left), {}))
                        world.close()


class Later(Case):
    def test_another_source_does_not_bring_it_back(self):
        for name in ("whole, two sources", "joined, two sources"):
            for told, (rows, left) in STORIES.items():
                with self.subTest(name, told=told):
                    world = self.world(SHAPES[name])
                    self.ask(world, [[new("other", 1), *rows]])
                    world.send("shop", {"id": 7, "name": "Ana"}, type="customers/update")
                    world.settle()
                    self.assertEqual(self.status(world), self.expected(left))
                    self.assertEqual({row["people"] for row in world.box.rows("orders")}, {1})
                    world.close()

    def test_an_order_that_comes_back_right_after(self):
        """Apagado numa página e criado de novo num aviso logo depois: o apagado não pode valer para sempre."""
        for name in ("made", "made, not kept", "joined, two sources"):
            with self.subTest(name):
                world = self.world(SHAPES[name])
                self.ask(world, [[new("other", 1), new(), GONE]])
                world.clock.at += 0.002
                world.send("feed", [new("back")])
                world.settle()
                self.assertEqual(self.status(world), self.expected("back"))
                world.close()

    def test_the_same_page_read_again_changes_nothing(self):
        """Uma busca repete o que já trouxe, com uma linha a mais. O que já passou não anda de novo, nem para um canal."""
        for keep in (True, False):
            for told, (rows, left) in STORIES.items():
                with self.subTest(told, keep=keep):
                    world = self.world([*shape("one", keep=keep), box("all", "one", how="append")])
                    page = [new("other", 1), *rows]
                    world.fill(page)
                    self.ask_again(world)
                    heard = len(world.box.rows("all"))
                    self.assertEqual(heard, 1 + sum("status" in row for row in rows))
                    for more in (2, 3):
                        page = [*page, new("other", more)]
                        world.fill(page)
                        self.ask_again(world)
                        self.assertEqual(self.status(world), {**self.expected(left), **{str(id): "other" for id in range(2, more + 1)}})
                    self.assertEqual(len(world.box.rows("all")), heard + 2)
                    world.close()

    def ask_again(self, world: World) -> None:
        world.clock.at += 300
        world.engine.tick()
        world.settle()

    def test_a_deleted_row_leaves_no_date(self):
        for keep in (True, False):
            for told, (rows, left) in STORIES.items():
                with self.subTest(told, keep=keep):
                    world = self.world(shape("late", keep=keep))
                    self.ask(world, [[{**row, "note": "2033-05-18"} if "status" in row else row for row in rows]])
                    self.assertEqual(len(world.state.dump("when:late")), bool(left))
                    world.clock.at = AT + 2 * DAY
                    world.minutes(3)
                    self.assertEqual({row["order_id"]: (row["status"], row["is_late"]) for row in world.box.rows("orders")},
                                     {"5743": (left, True)} if left else {})
                    world.close()


class OnThisMac(Case):
    def test_with_the_state_of_the_mac(self):
        for name in ("one", "made", "whole, two sources", "joined, two sources", "one, not kept"):
            for told, (rows, left) in STORIES.items():
                with self.subTest(name, told=told), tempfile.TemporaryDirectory() as home:
                    world = self.world(SHAPES[name])
                    world.sheet.write_text(json.dumps([new("other", 1), *rows]))
                    pipeline = world.pipeline()
                    place = mac.place(pipeline.name, Path(home).resolve(), FileVault(Path(home) / "vault"), world.clock)
                    engine = Engine(place, pipeline, world.code, world.clock)
                    try:
                        place.queue.send([{"t": "poll", "source": "feed", "slot": "1"}])
                        story._drain(engine, place, pipeline, world.clock)
                    finally:
                        engine.close()
                        mac.close(place)
                    self.assertEqual(self.status(world), self.expected(left))
                    world.close()


if __name__ == "__main__":
    unittest.main()
