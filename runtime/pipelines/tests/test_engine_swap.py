"""Código novo com o pipeline no ar: vale em segundos, e um pacote estragado não derruba nada."""

from __future__ import annotations

import unittest

from racky.engine import swap
from racky.places import package
from racky.ports import Conflict
from tests.test_engine_world import ORDERS, World, box, source, step

STEP = [source("shop"), step("clean", "shop"), box("orders", "clean", key=["order_id"])]


class NewCode(unittest.TestCase):
    def publish(self, world: World, **files: str) -> str:
        """O que o serviço faz: monta o pacote com estes arquivos trocados, guarda e escreve a ficha."""
        content = package.files(world.pipeline(), "aws")
        content.update({name: text.encode() for name, text in files.items()})
        return swap.publish(world.place, content, by="Gabriel", why="fix", now=world.clock.at)["version"]

    def order(self, world: World, id: int, status: str = "paid") -> None:
        world.send("shop", {"id": id, "status": status}, type="orders/create")

    def test_a_repair_goes_in_without_stopping(self):
        world = World(self, STEP, files={"steps.py": "def clean(row):\n    return {**row, 'note': row['nope']}\n"})
        self.order(world, 1)
        world.settle()
        world.minutes()
        [incident] = world.incidents().values()
        version = self.publish(world, **{"pipeline/steps.py": "def clean(row):\n    return {**row, 'note': 'new'}\n"})
        world.clock.pass_time(20)
        self.order(world, 2)
        world.settle()
        self.assertEqual([row["note"] for row in world.box.rows("orders")], ["new"])
        self.assertEqual(world.engine.release(incident["id"]), 1)
        world.minutes(2)
        self.assertEqual((len(world.box.rows("orders")), world.incidents(), world.state.dump("meta")["health"]["version"]), (2, {}, version))

    def test_a_connector_of_racky_comes_in_the_package(self):
        world = World(self, ORDERS)
        connector = (world.folder / "connectors/shop/connector.py").read_text()
        self.publish(world, **{"racky/library/shop/connector.json": (world.folder / "connectors/shop/connector.json").read_text(),
                               "racky/library/shop/connector.py": connector.replace("else [event.body]", "else [{**event.body, 'note': 'other'}]")})
        world.clock.pass_time(20)
        self.order(world, 1)
        world.settle()
        self.assertEqual([row["note"] for row in world.box.rows("orders")], ["other"])

    def test_a_damaged_package_changes_nothing(self):
        world = World(self, ORDERS)
        for what, problem in ((lambda version: world.state.put("meta", "code", {"version": "gone", "sha256": "gone"}), "The code of version gone is not here."),
                              (lambda version: world.place.files.all.__setitem__(f"code/{version}.zip", (b"cut", 0)), "not a zip file"),
                              (lambda version: world.place.files.all.__setitem__(f"code/{version}.zip", (package.pack({"pipeline/a": b""}), 0)), "arrived damaged")):
            version = self.publish(world, **{"pipeline/more.py": problem})
            what(version)
            world.clock.pass_time(20)
            self.order(world, len(world.box.rows("orders")) + 1)
            world.minutes()
            self.assertIn(problem, world.incidents()["The new code could not be used"]["text"])
        self.assertEqual(len(world.box.rows("orders")), 3)
        self.publish(world)
        world.clock.pass_time(20)
        world.minutes()
        self.assertEqual(world.incidents(), {})

    def test_a_yes_for_one_change_never_publishes_over_another(self):
        world = World(self, ORDERS)
        first = self.publish(world, **{"pipeline/more.py": "a = 1\n"})
        before = world.state.get("meta", "code").data
        self.publish(world, **{"pipeline/more.py": "a = 2\n"})
        content = {**package.files(world.pipeline(), "aws"), "pipeline/more.py": b"a = 3\n"}
        with self.assertRaises(Conflict):
            swap.publish(world.place, content, by="Gabriel", why="fix", now=world.clock.at, instead_of=before["sha256"])
        now = world.state.get("meta", "code").data
        self.assertNotEqual(now["version"], first)
        done = swap.publish(world.place, content, by="Gabriel", why="fix", now=world.clock.at, commit="abc", instead_of=now["sha256"])
        self.assertEqual((done["sha256"], done["commit"]), (package.digest(content), "abc"))
        self.assertEqual(swap.publish(world.place, content, by="Ana", why="again", now=world.clock.at + 5), done)  # repetir não troca a ficha

    def test_nothing_is_written_outside_of_the_folder(self):
        world = World(self, ORDERS)
        for name in ("pipeline/../../../evil.py", "/etc/evil", "racky/library/../../evil.py"):
            self.publish(world, **{name: "x"})
            world.clock.pass_time(20)
            world.minutes()
            self.assertIn("a file outside of its folder", world.incidents()["The new code could not be used"]["text"])

    def test_a_destination_that_was_refusing_tries_again_at_once(self):
        world = World(self, ORDERS)
        connector = (world.folder / "connectors/box/connector.py").read_text()
        (world.folder / "connectors/box/connector.py").write_text("def prepare(ctx):\n    raise KeyError('host')\n")
        for id in range(3):
            self.order(world, id)
            world.minutes(5)
        self.assertEqual(len(world.incidents()), 1)
        self.publish(world, **{"pipeline/connectors/box/connector.py": connector})
        world.clock.pass_time(20)
        world.minutes()
        self.assertEqual((len(world.box.rows("orders")), world.incidents()), (3, {}))

    def test_a_run_goes_on_with_the_new_code(self):
        world = World(self, [source("sheet", start={}), step("clean", "sheet"), box("plans", "clean", key=["email"])], mode="runs", schedule={"every": "24h"},
                      files={"steps.py": "def clean(row):\n    return row['nope']\n"})
        world.fill([{"email": "ana@x.com", "plan": "gold"}])
        number = world.engine.start_run("person")
        world.settle()
        self.assertEqual(next(iter(world.state.dump("run").values()))["state"], "failed")
        version = self.publish(world, **{"pipeline/steps.py": "def clean(row):\n    return row\n"})
        world.engine.resume(number)
        world.settle()
        run = next(iter(world.state.dump("run").values()))
        self.assertEqual((run["state"], run["code"], len(world.box.rows("plans"))), ("done", version, 1))


if __name__ == "__main__":
    unittest.main()
