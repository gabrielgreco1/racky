"""O que uma fonte que já trabalhava ganha depois: a tabela guardada inteira, no dia em que alguém liga `keep`, e as últimas respostas boas do app, que são
com o que um conserto compara."""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest import mock

from racky.repair import evidence
from tests.helpers import FakeServer
from tests.test_engine_world import World, _app, box, source, step

STEPS = {"steps.py": '''
def look(row, ctx):
    return {**row, "known": ",".join(sorted(one["email"] for one in ctx.rows("sheet")))} if row["_source"] == "shop" else []
'''}
OLD = [{"email": "ana@x.com", "plan": "gold"}, {"email": "bia@x.com", "plan": "free"}]
NEW = {"email": "cid@x.com", "plan": "gold"}


def line(**more: Any) -> list[dict[str, Any]]:
    """A planilha enche uma tabela que só acrescenta, e um passo olha as linhas dela quando um pedido chega."""
    return [source("shop", tables=["orders"]), source("sheet", start={"every": "5m"}, **more), box("log", "sheet", how="append")]


LATER = [*line(keep=True), step("look", "shop", "sheet"), box("orders", "look", key=["order_id"])]


class KeepSwitchedOn(unittest.TestCase):
    def known(self, world: World, id: int) -> str:
        world.send("shop", {"id": id}, type="orders/create")
        world.settle()
        return next(row for row in world.box.rows("orders") if row["order_id"] == str(id))["known"]

    def asked(self, world: World) -> list[Any]:
        return [job.get("cursor") for job in world.code.did("fetch", "sheet")]

    def switch(self, world: World, nodes: list[dict[str, Any]]) -> None:
        world.nodes = nodes
        world.restart()
        world.code.jobs.clear()

    def test_the_old_rows_are_in_the_kept_table_and_nothing_is_written_twice(self) -> None:
        for given in (lambda *pages: [row for page in pages for row in page], lambda *pages: {"pages": pages}):   # sem cursor, e com cursor
            world = World(self, line(), files=STEPS)
            world.fill(given(OLD))
            world.minutes(2)
            self.switch(world, LATER)
            world.minutes(6)
            self.assertEqual(self.known(world, 1), "ana@x.com,bia@x.com")
            self.assertEqual(self.asked(world)[0], None)
            world.fill(given(OLD, [NEW]))
            world.minutes(6)
            self.assertEqual(self.known(world, 2), "ana@x.com,bia@x.com,cid@x.com")
            self.assertEqual(len(world.box.rows("log")), 3)
            self.assertEqual(world.count()["rows"], 5)                             # três da planilha e dois pedidos: reler não conta de novo

    def test_it_starts_again_only_once_even_if_it_dies_in_the_middle(self) -> None:
        world = World(self, line(), files=STEPS)
        world.fill({"pages": [[OLD[0]], [OLD[1]], [NEW]]})
        world.minutes(2)
        self.switch(world, LATER)
        real, seen = world.state.put, []

        def dies(part: str, key: str, data: dict[str, Any], **more: Any) -> Any:
            if (part, key) == ("cursor", "sheet") and data.get("cursor") == 2 and not seen:
                seen.append(1)
                raise RuntimeError("the program ended here")
            return real(part, key, data, **more)
        world.rough = True
        with mock.patch.object(world.state, "put", dies):
            world.minutes(8)
        world.minutes(12)
        self.assertEqual((self.known(world, 1), seen), ("ana@x.com,bia@x.com,cid@x.com", [1]))
        self.assertEqual(self.asked(world).count(None), 1)
        self.assertEqual(len(world.box.rows("log")), 3)

    def test_switched_off_and_on_again_it_reads_what_it_missed(self) -> None:
        world = World(self, LATER, files=STEPS)
        world.fill({"pages": [OLD]})
        world.minutes(2)
        self.assertEqual(self.asked(world).count(None), 1)                         # quem nasce com `keep` não é lido duas vezes
        self.switch(world, line())
        world.fill({"pages": [OLD, [NEW]]})
        world.minutes(6)
        self.switch(world, LATER)
        world.minutes(6)
        self.assertEqual(self.known(world, 1), "ana@x.com,bia@x.com,cid@x.com")

    def test_a_pipeline_of_runs(self) -> None:
        def nodes(**more: Any) -> list[dict[str, Any]]:
            return [source("sheet", start={}, **more), box("plans", "sheet", key=["email"])]
        world = World(self, nodes(), mode="runs", schedule={"at": "06:00", "zone": "UTC"})
        world.fill({"pages": [OLD]})
        for _ in range(2):
            world.engine.start_run("person")
            world.settle(5)
        self.switch(world, nodes(keep=True))
        world.fill({"pages": [OLD, [NEW]]})
        for _ in range(2):
            world.engine.start_run("person")
            world.settle(5)
        self.assertEqual(world.state.dump("keep")["all"]["sources"]["sheet"]["rows"], 3)
        self.assertEqual(self.asked(world), [None, 2])


API = '''def fetch(ctx):
    found = ctx.http.get("@/orders", params={"after": ctx.cursor or "0"}).json()
    ctx.cursor = found["last"]
    yield {"orders": found["data"]}
'''


class GoodAnswers(unittest.TestCase):
    """O app manda pedidos com token no meio da resposta. `rename`: ele troca o nome do que diz o valor."""

    def setUp(self) -> None:
        self.orders, self.name = [{"id": 1, "total": "10.00"}], "total"
        server = self.enterContext(FakeServer(lambda seen: (200, {"last": str(len(self.orders)), "session_token": "a-secret-of-the-app", "data": [
            {"id": one["id"], self.name: one["total"]} for one in self.orders[int(seen.query["after"][0]):]]})))
        url = server.url.replace("127.0.0.1", "shop.localhost")
        gives = {"orders": {"key": ["order_id"], "fields": {"order_id": {"from": "id", "type": "id", "needed": True}, "total": {"type": "money", "decimal": ".", "needed": True}}}}
        files = {"connectors/api/connector.json": _app("api", hosts=[url.removeprefix("http://")], asks={"every": "5m"}, gives=gives),
                 "connectors/api/connector.py": API.replace("@", url)}
        self.world = World(self, [source("api", start={"every": "5m"}), box("orders", "api", key=["order_id"])], files=files)

    def said(self) -> list[Any]:
        return [[one["id"] for one in answer["body"]["data"]] for answer in evidence.answers(self.world.place, "api")]

    def order(self, id: int) -> None:
        self.orders.append({"id": id, "total": "20.00"})
        self.world.minutes(6)

    def test_the_last_good_ones_stay_once_a_day_and_after_new_code(self) -> None:
        self.world.minutes(2)
        [answer] = evidence.answers(self.world.place, "api")
        self.assertEqual((answer["status"], answer["body"]["data"]), (200, [{"id": 1, "total": "10.00"}]))
        self.assertNotIn("a-secret", json.dumps(answer))
        self.order(2)
        self.assertEqual(self.said(), [[1]])
        self.world.clock.at += 86400
        self.world.minutes(6)
        self.assertEqual(self.said(), [[1]])                                        # hoje ainda não veio nada: vale a de ontem
        self.order(3)
        self.assertEqual(self.said(), [[3]])
        self.assertEqual(len([name for name in self.world.place.files.all if name.startswith("answers/")]), 1)
        self.world.place.info["version"] = "f00d"
        self.world.restart()
        self.order(4)
        self.assertEqual(self.said(), [[4]])

    def test_what_came_wrong_does_not_take_their_place(self) -> None:
        self.world.minutes(2)
        self.world.clock.at += 86400
        self.name = "amount"
        self.order(2)
        self.assertEqual(self.said(), [[1]])
        self.assertTrue(self.world.incidents())
        self.name = "total"
        self.order(3)                                                               # ainda há o que consertar
        self.assertEqual(self.said(), [[1]])


if __name__ == "__main__":
    unittest.main()
