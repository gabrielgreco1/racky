"""Código novo com o pipeline no ar: vale em segundos, e um pacote estragado não derruba nada."""

from __future__ import annotations

import unittest

from racky.engine import swap
from racky.places import package
from racky.ports import Conflict
from tests.test_engine_world import ORDERS, World, box, source, step

STEP = [source("shop"), step("clean", "shop"), box("orders", "clean", key=["order_id"])]


class Publishing(unittest.TestCase):
    def publish(self, world: World, **files: str) -> str:
        """O que o serviço faz: monta o pacote com estes arquivos trocados, guarda e escreve a ficha."""
        content = package.files(world.pipeline(), "aws")
        content.update({name: text.encode() for name, text in files.items()})
        return swap.publish(world.place, content, by="Gabriel", why="fix", now=world.clock.at)["version"]

    def order(self, world: World, id: int, status: str = "paid") -> None:
        world.send("shop", {"id": id, "status": status}, type="orders/create")


class NothingNew(Publishing):
    def test_the_same_code_again_still_wakes_the_clock(self):
        """Uma mudança só do relógio publica o mesmo código, e quem publicou espera ver o relógio bater: ele passaria até 10 minutos quieto."""
        world = World(self, STEP)
        version = self.publish(world)
        world.minutes(3)
        self.assertEqual(world.engine.tick(), {"idle": True})
        before = world.state.get("meta", "health").version
        self.assertEqual(self.publish(world), version)
        world.engine.tick()
        self.assertNotEqual(world.state.get("meta", "health").version, before)
        self.assertEqual(world.engine.tick(), {"idle": True})


class NewCode(Publishing):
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

    def test_every_message_says_which_code_sent_it(self):
        world = World(self, [source("shop"), source("sheet", start={"every": "5m"}), box("orders", "shop", key=["order_id"]),
                             box("plans", "sheet", key=["email"])])
        version = self.publish(world)
        world.fill([{"email": "ana@x.com"}])
        sent, real = [], world.place.queue.send
        world.place.queue.send = lambda bodies, **more: (sent.extend(bodies), real(bodies, **more))
        world.minutes()
        self.order(world, 1)
        world.settle()
        self.assertEqual({(one["t"], one["code"]) for one in sent}, {(name, version) for name in ("event", "poll", "rows", "flush")})

    def test_what_the_repair_lets_go_never_meets_the_old_code(self):
        world = World(self, STEP, files={"steps.py": "def clean(row):\n    return {**row, 'note': row['nope']}\n"})
        self.order(world, 1)
        world.minutes()
        [incident] = world.incidents().values()
        service = world.another()  # quem aprova é outro processo; o que trabalha olhou a ficha agora mesmo e só olharia de novo daqui a 20 segundos
        world.engine.swap.look(now=True)
        self.publish(world, **{"pipeline/steps.py": "def clean(row):\n    return {**row, 'note': 'new'}\n"})
        service.release(incident["id"])
        world.settle()
        self.assertEqual([row["note"] for row in world.box.rows("orders")], ["new"])
        self.assertEqual(world.incidents(), {})

    def test_the_last_ones_to_meet_the_old_code_go_again_with_the_new_one(self):
        """Quem está no meio do trabalho só olha a ficha a cada 20 segundos. O que ele erra depois do conserto não pode voltar a esperar por um conserto já feito."""
        for mode in ("live", "runs"):
            world = World(self, STEP, mode=mode, files={"steps.py": "def clean(row):\n    return {**row, 'note': row['nope']}\n"})
            self.order(world, 1)
            world.minutes(2)
            [incident] = world.incidents().values()
            world.engine.swap.look(now=True)
            real, service = world.code.run, world.another()

            def run(job, real=real, service=service, world=world, incident=incident):
                if job["do"] == "step" and len(world.sent_code) == 1:  # aprovado bem no meio deste passo
                    world.sent_code.append(self.publish(world, **{"pipeline/steps.py": "def clean(row):\n    return {**row, 'note': 'new'}\n"}))
                    service.release(incident["id"])
                return real(job)
            world.sent_code = [""]
            world.code.run = run
            self.order(world, 2)
            world.minutes(5)
            self.assertEqual([row["note"] for row in world.box.rows("orders")], ["new", "new"], mode)
            self.assertEqual((world.incidents(), world.held()), ({}, 0), mode)
            world.close()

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


class Runs(Publishing):
    """Uma corrida termina com o código com que começou."""

    NODES = [source("sheet", start={}), step("one", "sheet"), step("two", "one"), box("plans", "two", key=["email"])]

    def code(self, note: str) -> str:
        """Duas funções e um arquivo auxiliar: o de uma versão nunca pode aparecer na outra."""
        return (f"import helpers\n\ndef one(row):\n    return {{**row, 'one': '{note}'}}\n\n"
                "def two(row):\n    import late\n    return {**row, 'two': helpers.NOTE + late.NOTE}\n")

    def files(self, note: str, where: str = "") -> dict[str, str]:
        return {f"{where}steps.py": self.code(note), f"{where}helpers.py": f"NOTE = '{note}'\n", f"{where}late.py": f"NOTE = '{note}'\n"}

    def world(self) -> World:
        world = World(self, self.NODES, mode="runs", schedule={"every": "24h"}, files=self.files("old"))
        world.place.info["version"] = self.publish(world)
        world.restart()
        world.fill([{"email": "ana@x.com"}])
        return world

    def next(self, world: World) -> str:
        """Outro processo, publicado já com o código novo."""
        for name, text in self.files("new").items():
            (world.folder / name).write_text(text)
        world.place.info["version"] = self.publish(world)
        world.restart()
        return world.place.info["version"]

    def until(self, world: World, node: str) -> dict:
        """Trabalha até este nó terminar."""
        for _ in range(20):
            run = next(iter(world.state.dump("run").values()))
            if run["nodes"][node]["state"] == "done":
                return run
            world.work(1)
        self.fail("it never got there")

    def test_the_code_changes_in_the_middle(self):
        for again in (False, True):  # no mesmo processo, e num outro que nunca viu a versão antiga
            world = self.world()
            world.engine.start_run("person")
            old = self.until(world, "one")["code"]
            new = self.publish(world, **self.files("new", "pipeline/"))
            world.clock.pass_time(30)
            if again:
                self.assertEqual(self.next(world), new)
            world.settle()
            self.assertEqual([(row["one"], row["two"]) for row in world.box.rows("plans")], [("old", "oldold")])
            self.assertEqual((world.engine.swap.version, next(iter(world.state.dump("run").values()))["code"]), (new, old))
            world.engine.start_run("person")
            world.settle()
            self.assertEqual([(row["one"], row["two"]) for row in world.box.rows("plans")], [("new", "newnew")])

    def test_the_code_of_the_run_is_gone(self):
        world = self.world()
        number = world.engine.start_run("person")
        old = self.until(world, "one")["code"]
        self.next(world)
        world.place.files.delete([f"code/{old}.zip"])
        world.settle()
        run = next(iter(world.state.dump("run").values()))
        self.assertEqual(run["state"], "failed")
        self.assertIn("Resume it to go on with the code of now.", run["nodes"]["two"]["error"]["text"])
        world.engine.resume(number)
        world.settle()
        self.assertEqual([(row["one"], row["two"]) for row in world.box.rows("plans")], [("old", "newnew")])  # o que já estava pronto fica


class Packages(Publishing):
    def test_the_ten_newest_stay(self):
        world = World(self, ORDERS)
        versions = []
        for number in range(13):
            world.clock.pass_time(1)
            versions.append(self.publish(world, **{"pipeline/more.py": f"a = {number}\n"}))
        self.assertEqual({name for name in world.place.files.all if name.startswith("code/")}, {f"code/{version}.zip" for version in versions[-10:]})
        back = self.publish(world, **{"pipeline/more.py": "a = 4\n"})  # voltar para uma antiga também a guarda
        self.assertIn(f"code/{back}.zip", world.place.files.all)

    def test_what_requirements_txt_asks_for_can_be_imported(self):
        world = World(self, STEP)
        package = {"pipeline/packages/racky_test_tax/__init__.py": "from racky_test_tax.table import RATE\n",
                   "pipeline/packages/racky_test_tax/table.py": "RATE = '7'\n",
                   "pipeline/packages/racky_test_tax/late.py": "NAME = 'tax'\n"}
        for number, code in enumerate(("import racky_test_tax\n\ndef clean(row):\n    return {**row, 'note': racky_test_tax.RATE}\n",
                                       "def clean(row):\n    from racky_test_tax import RATE, late\n    return {**row, 'note': RATE + late.NAME}\n"), 1):
            self.publish(world, **package, **{"pipeline/steps.py": code})  # a segunda versão usa o mesmo pacote, já aberto pela primeira
            world.clock.pass_time(30)
            self.order(world, number)
            world.settle()
        self.assertEqual([row["note"] for row in world.box.rows("orders")], ["7", "7tax"])


if __name__ == "__main__":
    unittest.main()
