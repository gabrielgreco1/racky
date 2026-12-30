"""O endereço no app: entra e sai pela fila, de lá de dentro, e a fonte só fica verde depois do primeiro aviso."""

from __future__ import annotations

import json
import unittest
from typing import Any

from racky.engine import swap
from racky.engine.opening import closing, opening
from racky.places import package
from tests.test_engine_world import FILES, KEY, ORDERS, World, box, source

BASE = "https://x.test"
DAY = 86400
HOOKY = json.loads(FILES["connectors/shop/connector.json"])
HOOKY |= {"app": "hooky", "settings": [{"name": "box", "title": "File"}], "asks": {"every": "5m"}, "receives": {**HOOKY["receives"], "register": "api"}}
CODE = FILES["connectors/shop/connector.py"] + '''
import json
from pathlib import Path

def _app(ctx, change):
    file = Path(ctx.config["box"]).with_name("app.json")
    app = json.loads(file.read_text())
    if app["wrong"]:
        getattr(ctx, app["wrong"])(app["said"])
    found = change(app)
    file.write_text(json.dumps(app))
    return found

def fetch(ctx):
    return {}

def register(ctx, address):
    ctx.log(f"putting {address}")
    def add(app):
        app["made"] += 1
        app["hooks"][str(app["made"])] = {"address": address, "tables": ctx.tables}
        return {"id": str(app["made"]), "secret": f"secret-{app['made']}", "expires_at": app["until"]}
    return _app(ctx, add)

def unregister(ctx, registered):
    _app(ctx, lambda app: app["hooks"].pop(registered["id"], None))
'''
SOURCE = source("shop", "hooky", tables=["orders"], start={"webhook": True, "every": "6h"})
NODES = [SOURCE, box("orders", "shop", key=["order_id"])]


class Hooky(unittest.TestCase):
    """O app de mentira guarda os cadastros num arquivo ao lado do destino."""

    def world(self, nodes: list[dict[str, Any]] = NODES, **app: Any) -> World:
        world = World(self, nodes, files={"connectors/hooky/connector.json": json.dumps(HOOKY), "connectors/hooky/connector.py": CODE,
                                          "app.json": json.dumps({"made": 0, "hooks": {}, "wrong": "", "said": "The app said no.", "until": None, **app})})
        world.place.info["version"] = self.publish(world)
        world.restart()
        return world

    def publish(self, world: World) -> str:
        return swap.publish(world.place, package.files(world.pipeline(), "aws"), by="Ana", why="change", now=world.clock.at)["version"]

    def change(self, world: World, nodes: list[dict[str, Any]]) -> None:
        """A pessoa aprova outro pipeline.json."""
        world.nodes = nodes
        self.publish(world)
        world.clock.pass_time(60)

    def open(self, world: World, base: str = BASE) -> None:
        world.place.queue.send([one for one in opening(world.engine.pipeline, base, world.engine.swap.version) if one["t"] == "hook"])
        world.settle()

    def app(self, world: World, **change: Any) -> dict[str, Any]:
        file = world.folder / "app.json"
        app = json.loads(file.read_text()) | change
        file.write_text(json.dumps(app))
        return app

    def hooks(self, world: World) -> dict[str, list[str]]:
        return {hook["address"].partition("/in/")[0]: hook["tables"] for hook in self.app(world)["hooks"].values()}

    def secret(self, world: World, source: str = "shop") -> dict[str, Any]:
        return json.loads(world.place.secrets.all[f"webhook-{source}"])


class On(Hooky):
    def test_the_address_goes_to_the_app_and_the_card_waits_for_the_first_event(self):
        world = self.world()
        self.open(world)
        self.assertEqual(self.hooks(world), {BASE: ["orders"]})
        kept = self.secret(world)
        self.assertEqual((kept["registered"]["id"], kept["secret"][0], kept["events"]), ("1", "secret-1", ["orders/create", "orders/updated"]))
        world.minutes()
        node = world.state.dump("node")["shop"]
        self.assertEqual((node["state"], node["text"]), ("waiting", "Waiting for the first event"))  # perguntar deu certo, e mesmo assim não basta
        self.assertEqual(len(world.code.did("fetch", "shop")), 1)
        self.assertEqual(world.send("shop", {"id": 1}, type="orders/create", token="secret-1").status, 200)
        world.minutes()
        node = world.state.dump("node")["shop"]
        self.assertEqual((node["state"], node["text"], len(world.box.rows("orders"))), ("ok", "", 1))

    def test_the_address_is_never_in_the_state_nor_in_the_log(self):
        world = self.world()
        world.place.secrets.all["webhook-shop"] = json.dumps({"key": KEY, "address": f"{BASE}/in/shop/{KEY}"})
        self.app(world, wrong="stop", said=f"I do not like {BASE}/in/shop/{KEY}")  # há app que repete o endereço no erro
        self.open(world)
        world.minutes()
        self.assertEqual(len(world.incidents()), 1)
        everything = json.dumps([world.state.dump(part) for part in {part for part, _ in world.state.all}]) + json.dumps(world.log())
        self.assertNotIn(KEY, everything)

    def test_the_same_message_twice_leaves_one(self):
        world = self.world()
        self.open(world)
        self.open(world)
        self.assertEqual(len(self.app(world)["hooks"]), 1)

    def test_a_new_address_or_other_tables_take_the_place_of_the_old_one(self):
        world = self.world()
        self.open(world)
        self.open(world, "https://y.test")
        self.assertEqual(self.hooks(world), {"https://y.test": ["orders"]})
        self.change(world, [{**SOURCE, "tables": ["customers", "orders"]}, *NODES[1:]])
        world.minutes(2)
        self.assertEqual(self.hooks(world), {"https://y.test": ["customers", "orders"]})  # sem ninguém pedir: o relógio viu que mudou
        self.assertEqual(self.secret(world)["events"], ["customers/update", "orders/create", "orders/updated"])

    def test_one_connection_for_two_sources(self):
        world = self.world([SOURCE, {**SOURCE, "id": "other"}, box("orders", "shop", "other", key=["order_id"])])
        self.open(world)
        self.assertEqual([self.secret(world, id)["secret"][0] for id in ("shop", "other")], ["secret-1", "secret-2"])
        for id in ("shop", "other"):
            self.assertEqual(world.send(id, {"id": id}, type="orders/create", token=self.secret(world, id)["secret"][0]).status, 200)
        self.assertEqual(world.send("other", {"id": 3}, type="orders/create", token="secret-1").status, 401)

    def test_it_is_registered_again_before_it_ends(self):
        world = self.world()
        self.app(world, until=world.clock.at + 7 * DAY)
        self.open(world)
        self.app(world, until=world.clock.at + 37 * DAY)
        for days, made in ((5, 1), (1, 2), (20, 2)):
            world.clock.pass_time(days * DAY)
            world.minutes(12)
            self.assertEqual((self.app(world)["made"], len(self.app(world)["hooks"])), (made, 1), days)

    def test_an_app_that_shows_the_address_to_the_person_has_nothing_to_be_called(self):
        world = World(self, ORDERS)
        self.open(world)
        self.assertEqual((world.code.did("register", "shop"), world.incidents()), ([], {}))


class Off(Hooky):
    def test_before_the_place_is_deleted(self):
        world = self.world()
        self.open(world)
        world.engine.pause(True)  # quem apaga um pipeline parado também não pode deixar o endereço no app
        world.place.queue.send(closing(world.engine.pipeline, world.engine.swap.version))
        world.settle()
        self.assertEqual((self.hooks(world), sorted(self.secret(world))), ({}, ["address", "key"]))

    def test_a_source_that_left_the_pipeline(self):
        world = self.world()
        self.open(world)
        self.change(world, [source("chat"), box("contacts", "chat", key=["phone"])])
        world.minutes(2)
        self.assertEqual((self.hooks(world), world.state.dump("source").keys() & {"hook:shop"}, world.incidents()), ({}, set(), {}))

    def test_a_source_that_does_not_want_events_any_more(self):
        world = self.world()
        self.open(world)
        world.minutes()
        self.change(world, [{**SOURCE, "start": {"every": "6h"}}, *NODES[1:]])
        world.minutes(2)
        self.assertEqual(self.hooks(world), {})
        self.assertNotEqual(world.state.dump("node")["shop"]["text"], "Waiting for the first event")

    def test_a_source_that_came_back_in_the_meantime_stays(self):
        world = self.world()
        self.open(world)
        self.app(world, wrong="retry")
        self.change(world, [source("chat"), box("contacts", "chat", key=["phone"])])
        world.engine.tick()
        world.work()  # o app não respondeu, e a pessoa pôs a fonte de volta antes da outra tentativa
        self.app(world, wrong="")
        self.change(world, NODES)
        world.minutes(3)
        self.assertEqual(self.hooks(world), {BASE: ["orders"]})


class Wrong(Hooky):
    def test_the_app_is_down_for_a_while(self):
        world = self.world(wrong="retry")
        self.open(world)
        self.assertEqual((self.hooks(world), world.incidents()), ({}, {}))
        self.app(world, wrong="")
        world.minutes(2)
        self.assertEqual(self.hooks(world), {BASE: ["orders"]})

    def test_the_app_refuses_and_the_repair_puts_it_there(self):
        world = self.world(wrong="stop")
        self.open(world)
        world.minutes()
        [incident] = world.incidents().values()
        self.assertEqual((incident["title"], incident["text"], incident["waiting"]), ("Shop did not take the address for events", "The app said no.", 1))
        node = world.state.dump("node")["shop"]  # a pergunta das 6 horas deu certo, e ainda assim ela não fica verde
        self.assertEqual((node["state"], node["door"]), ("waiting", incident["title"]))
        self.assertEqual(world.engine.release(incident["id"]), 1)
        world.minutes()
        self.assertEqual(world.incidents()[incident["title"]]["waiting"], 1)  # o mesmo problema não conta duas vezes
        self.app(world, wrong="")
        self.assertEqual(world.engine.release(incident["id"]), 1)
        world.minutes()
        self.assertEqual((self.hooks(world), world.incidents(), world.held()), ({BASE: ["orders"]}, {}, 0))
        node = world.state.dump("node")["shop"]
        self.assertEqual((node["state"], node["door"]), ("waiting", ""))

    def test_an_old_address_that_could_not_be_taken_out_is_not_forgotten(self):
        world = self.world()
        self.open(world)
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "unregister" else None
        self.open(world, "https://y.test")
        self.assertEqual(set(self.hooks(world)), {BASE, "https://y.test"})
        world.code.wrong = lambda job: None
        world.minutes(2)
        self.assertEqual(self.hooks(world), {"https://y.test": ["orders"]})


if __name__ == "__main__":
    unittest.main()
