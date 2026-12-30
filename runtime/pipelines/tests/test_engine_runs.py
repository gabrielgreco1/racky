"""As corridas: cada nó guarda o que fez, e uma corrida que para continua do nó que parou."""

from __future__ import annotations

import datetime as dt
import json
import random
import re
import unittest
from typing import Any
from unittest import mock

from racky.connect import auth
from racky.engine import swap
from racky.engine.books import Tally
from racky.engine.kit import AGAIN, SOON, Kit, day
from racky.engine.runs import PATIENCE, REFUSED, SLIPS, _key
from racky.places import package
from racky.ports import PlaceError, Unavailable
from tests.memory_place import Crash, memory_place
from tests.test_engine_chaos import Life
from tests.test_engine_world import AT, World, box, check, source, step, without

STEPS = '''
def clean(row):
    return {**row, "plan": row["plan"].upper()}

def rank(rows, ctx):
    return [{**row, "place": place} for place, row in enumerate(sorted(rows, key=lambda row: row["email"]), 1)]

def twice(row):
    return [row, row]

def both(rows, ctx):
    names = {row["email"]: row["plan"] for row in ctx.rows("names")}
    return [{**row, "name": names.get(row["email"])} for row in ctx.rows("sheet")]
'''
ROWS = [{"email": "ana@x.com", "plan": "gold"}, {"email": "bia@x.com", "plan": "free"}]
YEARLY = {"every": "24h"}
GROWING = [{"rule": "present", "field": "email"}, {"rule": "rows_at_least", "value": 2}]


def line(*, how: str = "merge", **sheet: Any) -> list[dict]:
    """planilha → limpeza → conferência → tabela"""
    return [source("sheet", start={}, **sheet), step("clean", "sheet"), check("good", "clean", title="Enough rows", rules=GROWING),
            box("plans", "good", key=["email"], how=how)]


ODD = """import json

def clean(row):
    if row["status"] == "odd":
        raise ValueError("an odd order")
    return row
"""


class Base(unittest.TestCase):
    def world(self, nodes: list[dict], rows: Any = ROWS, **more: Any) -> World:
        alone = any(node.get("start") for node in nodes)  # uma fonte que abre corridas dispensa o horário
        world = World(self, nodes, mode="runs", files={"steps.py": STEPS, **more.pop("files", {})}, **{**({} if alone else {"schedule": YEARLY}), **more})
        world.fill(rows)
        return world

    def run_of(self, world: World, number: int) -> dict[str, Any]:
        return world.state.dump("run")[_key(number)]

    def states(self, world: World, number: int) -> dict[str, str]:
        return {id: node["state"] for id, node in self.run_of(world, number)["nodes"].items()}

    def texts(self, world: World) -> list[str]:
        return [one["text"] for one in sorted(world.log(), key=lambda one: one["at"]) if "run" in one]


class Running(Base):
    def test_from_the_app_to_the_table(self):
        world = self.world(line())
        number = world.engine.start_run("person", by="Gabriel")
        world.settle()
        run = self.run_of(world, number)
        self.assertEqual((number, run["state"], run["why"], run["by"], run["ended"] is not None), (1, "done", "person", "Gabriel", True))
        self.assertEqual({id: (node["state"], node["rows"], node["tries"]) for id, node in run["nodes"].items()}, dict.fromkeys(("sheet", "clean", "good", "plans"), ("done", 2, 0)))
        self.assertEqual([one["state"] for one in run["nodes"]["good"]["checks"]], ["ok", "ok"])
        self.assertEqual(without(world.box.rows("plans")), without([{"email": "ana@x.com", "plan": "GOLD"}, {"email": "bia@x.com", "plan": "FREE"}]))
        self.assertEqual(self.texts(world), ["run 1 started", "sheet ok, 2 rows", "clean ok, 2 rows", "good ok, 2 rows", "plans ok, 2 rows", "run 1 finished"])
        world.minutes()
        self.assertEqual((world.count()["rows"], world.count("dest:plans")["rows"], world.state.dump("node")["clean"]["rows"]), (2, 2, 2))
        self.assertEqual((world.state.dump("active"), world.place.queue.waiting), ({}, []))

    def test_the_rows_say_where_they_came_from(self):
        world = self.world(line())
        world.engine.start_run("person")
        world.settle()
        saved = [json.loads(one) for one in world.place.files.all["runs/1/clean/1-0001.jsonl"][0].splitlines()]
        self.assertEqual(saved[0]["types"]["email"], "text")
        [mark] = saved[1]["_trace"]
        self.assertEqual((saved[1]["_source"], world.state.dump("trace")[mark]["source"]), ("sheet", "sheet"))

    def test_a_step_that_sees_everything_and_one_that_joins(self):
        world = self.world([source("sheet", start={}), source("names", "sheet", start={}, config={"sheet": "names"}), step("both", "sheet", "names"), step("rank", "both"),
                            box("plans", "rank", key=["email"])])
        (world.folder / "names.json").write_text(json.dumps([{"email": "ana@x.com", "plan": "Ana Lima"}]))
        world.nodes[1]["config"]["sheet"] = str(world.folder / "names.json")
        world.restart().start_run("person")
        world.settle()
        self.assertEqual(without(world.box.rows("plans")), without([
            {"email": "ana@x.com", "plan": "gold", "name": "Ana Lima", "place": 1}, {"email": "bia@x.com", "plan": "free", "name": None, "place": 2}]))

    def test_the_numbers_do_not_wait_for_the_clock(self):
        world = self.world(line(), [*ROWS, {"plan": "gold"}])
        world.engine.start_run("person")
        world.settle()
        self.assertEqual(world.count(), {"rows": 2})
        self.assertEqual({id: (one["state"], one["rows"]) for id, one in world.state.dump("node").items()}, {id: ("ok", 2) for id in ("sheet", "clean", "good", "plans")})
        self.assertEqual(list(world.incidents()), ["Sheet sent rows without email"])

    def test_when_chooses_the_way(self):
        world = self.world([source("sheet", start={}), box("gold", "sheet", key=["email"], when=[{"rule": "one_of", "field": "plan", "values": ["gold"]}]),
                            box("all", "sheet", how="append")])
        world.engine.start_run("person")
        world.settle()
        self.assertEqual((len(world.box.rows("gold")), len(world.box.rows("all"))), (1, 2))

    def test_an_append_table_gets_each_row_of_each_run_once(self):
        world = self.world([source("sheet", start={}), step("twice", "sheet"), box("log", "twice", how="append")])
        for _ in range(2):
            world.engine.start_run("person")
            world.settle(60)
        self.assertEqual(len(world.box.rows("log")), 8)  # duas linhas iguais que um passo fez de propósito são duas

    def test_replace_leaves_only_what_the_last_run_brought(self):
        world = self.world(line(how="replace"))
        world.engine.start_run("person")
        world.settle(5)
        world.fill([ROWS[1], {"email": "cid@x.com", "plan": "gold"}])
        world.engine.start_run("person")
        world.settle(5)
        self.assertEqual({row["email"] for row in world.box.rows("plans")}, {"bia@x.com", "cid@x.com"})
        world.engine.replay(1)  # os dados são de antes: não passam por cima da tabela nova
        world.settle(5)
        self.assertEqual({row["email"] for row in world.box.rows("plans")}, {"bia@x.com", "cid@x.com"})
        self.assertEqual(self.run_of(world, 3)["nodes"]["plans"]["note"], "A newer run already filled this table.")

    def test_replace_with_nothing_empties_the_table(self):
        world = self.world([source("sheet", start={}), box("plans", "sheet", how="replace")])
        world.engine.start_run("person")
        world.settle(5)
        world.fill([])
        world.engine.start_run("person")
        world.settle(5)
        self.assertEqual(world.box.rows("plans"), [])

    def test_a_first_day_with_nothing_to_write(self):
        """A tabela só está pronta depois que alguém a preparou, e não quando uma corrida sem linhas passou por ela."""
        nodes = [source("shop"), source("sheet", start={}), step("nobody", "shop", "sheet", code="nobody.py"), box("orders", "nobody", key=["order_id"])]
        world = self.world(nodes, [], files={"nobody.py": "def nobody(rows):\n    return [row for row in rows if row.get('status') == 'paid']\n"})
        for id, status in ((1, "open"), (2, "paid")):
            world.engine.landing.learn("orders", {"order_id": "text", "status": "text"})  # outra corrida, ao mesmo tempo, já viu as colunas
            world.send("shop", {"id": id, "status": status}, type="orders/create")
            world.settle(120)
        self.assertEqual(([row["order_id"] for row in world.box.rows("orders")], world.incidents()), (["2"], {}))

    def test_a_row_that_changed_page_while_the_list_was_read_is_one(self):
        """Alguém vendeu enquanto a lista era lida, e o último da primeira página apareceu de novo na segunda, já com outro plano. Uma linha sem chave é ela mesma."""
        pages = {"pages": [[ROWS[0], ROWS[1]], [{**ROWS[1], "plan": "gold"}, {"email": "cid@x.com", "plan": "x"}]]}
        for how in ("replace", "append"):
            world = self.world(line(how=how), pages)
            world.engine.start_run("person")
            world.settle()
            self.assertEqual([(row["email"], row["plan"]) for row in without(world.box.rows("plans"))], [("ana@x.com", "GOLD"), ("bia@x.com", "GOLD"), ("cid@x.com", "X")])
            self.assertEqual((self.run_of(world, 1)["nodes"]["sheet"]["rows"], world.count()["rows"]), (3, 3))
            world.close()

    def test_thirty_five_apps_in_one_run(self):
        """Cada um com três tabelas de trinta colunas: a ficha da corrida tem de caber no lugar."""
        fields = {f"column_{n}": {"type": "text", "from": f"attributes.details.column_{n}"} for n in range(30)}
        gives = {f"table_{n}": {"key": ["code"], "fields": {"code": {"type": "id", "needed": True}, **fields}} for n in range(3)}
        app = {"racky": 1, "title": "App", "logo": "app", "asks": {"every": "5m"}, "gives": gives}
        read = ("def fetch(ctx):\n    details = {f'column_{n}': 'x' for n in range(30)}\n"
                "    yield {f'table_{t}': [{'code': f'{ctx.config}.{t}.{n}', 'attributes': {'details': details}} for n in range(20)] for t in range(3)}\n")
        files = {f"connectors/app{n}/connector.{kind}": json.dumps({**app, "app": f"app{n}"}) if kind == "json" else read for n in range(35) for kind in ("json", "py")}
        world = self.world([*(source(f"app-{n}", f"app{n}", start={}, tables=list(gives)) for n in range(35)),
                            box("all", *(f"app-{n}" for n in range(35)), how="append")], files=files)
        world.engine.start_run("person")
        world.settle()
        run = self.run_of(world, 1)
        self.assertEqual((run["state"], len(world.box.rows("all")), world.count()["rows"]), ("done", 35 * 60, 35 * 60))
        self.assertLess(len(json.dumps(run)), 60_000)  # ela é gravada umas cem vezes por corrida, e a nuvem cobra pelo tamanho

    def test_a_big_table_goes_in_pieces(self):
        world = self.world([source("sheet", start={}), step("rank", "sheet"), box("plans", "rank", key=["email"])], [{"email": f"p{n:05d}@x.com", "plan": "x" * 900} for n in range(12_000)])
        world.engine.start_run("person")
        world.settle()
        self.assertEqual(len(world.box.rows("plans")), 12_000)
        self.assertEqual([len(job["batch"]["rows"]) for job in world.code.did("write", "plans")], [5000, 5000, 2000])
        files = [name for name in world.place.files.all if name.startswith("runs/1/sheet/")]
        self.assertEqual((len(files), max(len(world.place.files.all[name][0]) for name in files) < 5.1 * 1024 ** 2), (3, True))

    def test_people_become_one_in_a_run_too(self):
        world = self.world([source("sheet", start={}), step("match", "sheet", match={"by": ["email", "phone"], "into": "customer_id"}), box("people", "match", key=["customer_id"])], [
            {"email": "ana@x.com", "plan": "gold"}, {"email": "bia@x.com", "phone": "+5511987654321"}])
        world.engine.start_run("person")
        world.settle(5)
        self.assertEqual(len(world.box.rows("people")), 2)
        world.fill([{"email": "ana@x.com", "phone": "+5511987654321"}])
        world.engine.start_run("person")
        world.settle(5)
        self.assertEqual(without(world.box.rows("people"), "customer_id"), [{"email": "ana@x.com", "phone": "+5511987654321", "plan": "gold"}])


class Failing(Base):
    def test_a_failed_run_resumes_from_the_failed_node(self):
        world = self.world(line(), files={"steps.py": STEPS.replace('row["plan"].upper()', 'row["price"]')})
        number = world.engine.start_run("schedule")
        world.settle()
        self.assertEqual(self.states(world, number), {"sheet": "done", "clean": "failed", "good": "wait", "plans": "wait"})
        error = self.run_of(world, number)["nodes"]["clean"]["error"]
        self.assertEqual((error["kind"], error["file"], error["code"], self.run_of(world, number)["state"]), ("bug", "steps.py", 'return {**row, "plan": row["price"]}', "failed"))
        self.assertEqual(self.texts(world)[-2:], ["clean try 1 failed: KeyError: 'price'", "run paused, finished steps kept"])
        world.minutes()
        self.assertEqual({title: one["run"] for title, one in world.incidents().items()}, {"Clean stopped on an error": number})
        self.assertEqual(world.box.rows("plans"), [])

        world.fill([])  # a fonte já respondeu: continuar não pergunta de novo
        (world.folder / "steps.py").write_text(STEPS + "\n")
        world.engine.resume(number)
        world.settle()
        self.assertEqual((self.run_of(world, number)["state"], len(world.code.did("fetch", "sheet")), len(world.box.rows("plans"))), ("done", 1, 2))
        world.minutes()
        self.assertEqual((world.incidents(), world.state.dump("node")["clean"]["state"]), ({}, "ok"))

    def test_a_node_only_has_the_problem_it_has_now(self):
        world = self.world(line(), files={"steps.py": STEPS.replace('row["plan"].upper()', 'row["price"]')})
        number = world.engine.start_run("person")
        world.minutes(2)
        first = world.incidents()
        (world.folder / "steps.py").write_text(STEPS.replace('row["plan"].upper()', 'int(row["plan"])'))
        world.engine.resume(number)
        world.minutes(2)
        second = world.incidents()
        self.assertEqual([one["text"].partition(":")[0] for one in (*first.values(), *second.values())], ["KeyError", "ValueError"])
        (world.folder / "steps.py").write_text(STEPS + "\n")
        world.engine.resume(number)
        world.minutes(2)
        self.assertEqual(world.incidents(), {})

    def test_what_happened_last_decides_even_when_it_is_counted_first(self):
        for apart in (False, True):
            world = self.world(line())
            engine, at = world.engine, world.clock.at
            bad, good = Tally(day(at)), Tally(day(at))
            bad.incident("broke", at, {"node": "clean", "kind": "bug", "title": "Clean stopped on an error", "text": "x"})
            bad.node("clean", at, calls=0, state="problem", incident="broke")
            good.node("clean", at + 5, state="ok", incident=None)
            engine.desk.note(good.data, once="a")
            if apart:
                engine.books.fold(now=True)
            engine.desk.note(bad.data, once="b")
            engine.books.fold(now=True)
            self.assertEqual((world.incidents(), world.state.dump("node")["clean"]["state"], world.incidents("closed")["Clean stopped on an error"]["count"]), ({}, "ok", 1))

    def test_a_bad_check_stops_before_the_table(self):
        world = self.world(line(), ROWS[:1])
        number = world.engine.start_run("person")
        world.settle()
        node = self.run_of(world, number)["nodes"]["good"]
        self.assertEqual(([one["state"] for one in node["checks"]], node["state"], world.box.rows("plans")), (["ok", "bad"], "failed", []))
        world.minutes()
        self.assertEqual([one["kind"] for one in world.incidents().values()], ["check"])

    def test_an_app_that_does_not_answer_is_asked_again(self):
        world = self.world(line())
        world.code.wrong = lambda job: {"kind": "retry", "text": "price not found"} if job["do"] == "fetch" and job["attempt"] < 3 else None
        number = world.engine.start_run("person")
        world.settle(300)
        self.assertEqual(self.run_of(world, number)["state"], "done")
        self.assertEqual(self.texts(world)[1:4], ["sheet try 1 failed: price not found", "sheet try 2 failed after a 25 s wait: price not found", "sheet ok, 2 rows"])
        self.assertEqual(self.run_of(world, number)["nodes"]["sheet"]["tries"], 2)
        world.minutes()
        self.assertEqual(world.incidents(), {})

    def test_after_the_last_try_the_run_waits_for_a_person(self):
        world = self.world(line(tries=2))
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "fetch" else None
        number = world.engine.start_run("person")
        world.settle(3600)
        self.assertEqual((self.run_of(world, number)["state"], len(world.code.did("fetch", "sheet"))), ("failed", 2))
        world.code.wrong = lambda job: None
        world.engine.resume(number)
        world.settle()
        self.assertEqual(self.run_of(world, number)["state"], "done")

    def test_a_destination_that_is_down_is_tried_for_an_hour(self):
        world = self.world(line())
        until = world.clock.at + 2400
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "write" and world.clock.at < until else None
        number = world.engine.start_run("person")
        world.settle(3600)
        self.assertEqual((self.run_of(world, number)["state"], len(world.box.rows("plans"))), ("done", 2))

    def test_a_row_without_what_it_needs_is_left_out(self):
        world = self.world(line(), [*ROWS, {"plan": "gold"}])
        number = world.engine.start_run("person")
        world.settle()
        self.assertEqual((self.run_of(world, number)["state"], len(world.box.rows("plans"))), ("done", 2))
        self.assertEqual(self.run_of(world, number)["nodes"]["sheet"]["note"], "1 row left out. email is missing.")
        world.minutes()
        incident = world.incidents()["Sheet sent rows without email"]
        self.assertEqual((incident["run"], incident["count"], incident["examples"][0]["row"]), (number, 1, {"plan": "gold"}))
        world.fill(ROWS)
        world.engine.start_run("person")
        world.minutes(2)
        self.assertEqual(world.incidents(), {})

    def stopped(self) -> tuple[World, dict[str, Any]]:
        """Três pedidos, três corridas, e o mesmo erro parou as três. O quarto passou, e isso não quer dizer que os outros chegaram."""
        world = self.world([source("shop"), step("clean", "shop"), box("orders", "clean", key=["order_id"])], files={"steps.py": ODD})
        for id, status in ((1, "odd"), (2, "odd"), (3, "odd"), (4, "paid")):
            world.send("shop", {"id": id, "status": status}, type="orders/create")
            world.minutes(3)
        [incident] = world.incidents().values()
        self.assertEqual([run["state"] for run in world.state.dump("run").values()], ["done", "failed", "failed", "failed"])
        self.assertEqual((incident["waiting"], world.held(), world.count().get("held", 0)), (3, 3, 3))
        return world, incident

    def test_every_run_that_stopped_goes_on_after_the_repair(self):
        world, incident = self.stopped()
        (world.folder / "steps.py").write_text("def clean(row):\n    return row\n")
        self.assertEqual(world.restart().release(incident["id"]), 3)
        world.engine.release(incident["id"])  # apertou duas vezes
        world.minutes(3)
        self.assertEqual([row["order_id"] for row in world.box.rows("orders")], ["1", "2", "3", "4"])
        self.assertEqual({run["state"] for run in world.state.dump("run").values()}, {"done"})
        self.assertEqual((world.incidents(), world.held(), world.count().get("held", 0)), ({}, 0, 0))

    def test_a_repair_that_was_not_one(self):
        """Pararam de novo pelo mesmo erro: continuam os mesmos três, e não seis. Um deles a pessoa consertou sozinha, e outro erro parou os outros."""
        world, incident = self.stopped()
        world.engine.release(incident["id"])
        world.minutes(3)
        [again] = world.incidents().values()
        self.assertEqual((again["id"], again["waiting"], world.held(), world.count().get("held", 0)), (incident["id"], 3, 3, 3))
        (world.folder / "steps.py").write_text(ODD.replace("an odd order", "another problem").replace("import", "\nimport"))
        world.restart().release(incident["id"])
        world.minutes(3)
        [other] = world.incidents().values()
        self.assertNotEqual(other["id"], incident["id"])
        self.assertEqual((other["waiting"], world.held(), world.count().get("held", 0)), (3, 3, 3))

    def test_the_person_gives_up_on_them(self):
        world, incident = self.stopped()
        self.assertEqual(world.engine.discard(incident["id"], by="Ana"), 3)
        world.minutes(3)
        self.assertEqual((world.incidents(), world.held(), world.count().get("held", 0)), ({}, 0, 0))
        self.assertEqual([row["order_id"] for row in world.box.rows("orders")], ["4"])

    def branches(self):
        """Um passo erra na hora, o outro tenta de novo por uns minutos e desiste. `wrong`: o que ainda dá errado."""
        ends = [box(name, step_, key=["order_id"]) for name, step_ in (("one", "first"), ("two", "second"))]
        world = self.world([source("shop", tables=["orders"]), step("first", "shop"), step("second", "shop"), *ends],
                           files={"steps.py": "def first(row):\n    return row\n\n\nsecond = first\n"})
        wrong = {"first": {"kind": "bug", "text": "first is odd"}, "second": {"kind": "retry", "text": "second is away"}}
        world.code.wrong = lambda job: wrong.get(job["node"]["id"])
        world.send("shop", {"id": 1}, type="orders/create")
        world.minutes(2)
        return world, wrong, lambda: ({one["node"]: one["waiting"] for one in world.incidents().values()}, world.held(), world.count().get("held", 0))

    def test_a_branch_repaired_while_the_other_still_goes(self):
        world, wrong, waiting = self.branches()
        del wrong["first"]
        world.engine.release(next(iter(world.incidents().values()))["id"])
        world.minutes(1)
        self.assertEqual((self.run_of(world, 1)["state"], len(world.box.rows("one"))), ("running", 1))
        del wrong["second"]
        world.minutes(10)
        self.assertEqual((self.run_of(world, 1)["state"], len(world.box.rows("two")), waiting()), ("done", 1, ({}, 0, 0)))

    def test_two_branches_that_stop_hold_the_order_once(self):
        """É um pedido só que espera, do começo ao fim."""
        world, wrong, waiting = self.branches()
        self.assertEqual((self.run_of(world, 1)["state"], waiting()), ("running", ({"first": 1}, 1, 1)))
        world.minutes(10)
        self.assertEqual((self.run_of(world, 1)["state"], waiting()), ("failed", ({"first": 1, "second": 0}, 1, 1)))
        del wrong["first"]
        self.assertEqual(world.engine.release(next(one["id"] for one in world.incidents().values() if one["node"] == "first")), 1)
        world.minutes(10)
        self.assertEqual((len(world.box.rows("one")), waiting()), (1, ({"second": 1}, 1, 1)))
        del wrong["second"]
        world.engine.release(next(one["id"] for one in world.incidents().values()))
        world.minutes(3)
        self.assertEqual((len(world.box.rows("two")), self.run_of(world, 1)["state"], waiting()), (1, "done", ({}, 0, 0)))

    def test_nobody_looked_at_them_for_too_long(self):
        world, incident = self.stopped()
        world.clock.pass_time(100 * 86400)
        world.engine.release(incident["id"])
        world.minutes(3)
        self.assertEqual((world.incidents(), world.held(), world.count().get("held", 0)), ({}, 0, 0))
        self.assertIn("Run 1 is not kept any more. What it held did not arrive.", [line["text"] for line in world.log()])

    def test_one_branch_failing_does_not_stop_the_other(self):
        world = self.world([source("sheet", start={}), step("clean", "sheet"), box("plans", "clean", key=["email"]), box("raw", "sheet", key=["email"])],
                           files={"steps.py": "def clean(row):\n    return row['x']\n"})
        number = world.engine.start_run("person")
        world.settle()
        self.assertEqual(self.states(world, number), {"sheet": "done", "clean": "failed", "raw": "done", "plans": "wait"})
        self.assertEqual((self.run_of(world, number)["state"], len(world.box.rows("raw"))), ("failed", 2))

    def test_a_process_that_dies_on_the_same_node_three_times(self):
        world = self.world(line())
        number = world.engine.start_run("person")
        died = 0
        for _ in range(20):
            world.faults.plan = lambda n, name, write: "crash" if name == "code.step" else None
            try:
                world.minutes()
            except BaseException as crash:
                self.assertEqual(type(crash).__name__, "Crash")
                died += 1
                world.restart()
                world.clock.pass_time(200)
        self.assertEqual((died, self.run_of(world, number)["state"]), (3, "failed"))
        self.assertEqual(self.run_of(world, number)["nodes"]["clean"]["error"]["text"], "The program stopped in the middle of this, more than once.")

    def test_a_run_whose_message_was_lost_goes_on_after_ten_minutes(self):
        world = self.world(line())
        number = world.engine.start_run("person")
        world.place.queue.waiting.clear()
        world.minutes(9)
        self.assertEqual(self.run_of(world, number)["state"], "running")
        world.minutes(3)
        self.assertEqual(self.run_of(world, number)["state"], "done")


class Continuing(Base):
    PAGES = [[{"email": f"p{page}.{n}@x.com", "plan": "free"} for n in range(3)] for page in range(4)]

    def test_reading_again_is_not_undone_by_the_runs_of_the_same_second(self):
        """Várias corridas abertas de uma vez têm a hora dos dados alguns segundos à frente. As que já iam andando não levam o cursor de volta ao fim."""
        world = self.world([source("sheet", start={}), box("plans", "sheet", key=["email"])], {"pages": [[ROWS[0]], [ROWS[1]]]})
        world.engine.start_run("person")
        world.settle(5)
        world.fill({"pages": [[ROWS[0]], [ROWS[1]], [{"email": "cid@x.com", "plan": "gold"}]]})
        for _ in range(3):
            world.engine.start_run("person")
        world.work()  # as três perguntam, e a página nova vem
        world.engine.runs.again({"sheet": 0.0})
        world.place.queue.waiting[-1].due += 60  # a que vai ler de novo só começa depois que as outras acabaram
        world.settle(300)
        self.assertEqual([self.run_of(world, n)["nodes"]["sheet"]["rows"] for n in (2, 4, 5)], [1, 1, 3])

    def test_the_cursor_only_moves_when_everything_arrived(self):
        world = self.world([source("sheet", start={}), box("plans", "sheet", key=["email"])], {"pages": self.PAGES[:2]})
        world.code.wrong = lambda job: {"kind": "stop"} if job["do"] == "write" else None
        world.engine.start_run("person")
        world.settle()
        world.code.wrong = lambda job: None
        world.fill({"pages": self.PAGES})
        world.engine.start_run("person")
        world.settle()
        world.engine.start_run("person")
        world.settle()
        self.assertEqual([job.get("cursor") for job in world.code.did("fetch", "sheet")], [None, None, 4])
        self.assertEqual(len(world.box.rows("plans")), 12)

    def test_an_old_run_that_finishes_later_does_not_move_the_cursor_back(self):
        world = self.world([source("sheet", start={}), box("plans", "sheet", key=["email"])], {"pages": self.PAGES[:2]})
        world.code.wrong = lambda job: {"kind": "stop"} if job["do"] == "write" else None
        first = world.engine.start_run("person")
        world.settle(5)
        world.code.wrong = lambda job: None
        world.fill({"pages": self.PAGES})
        world.engine.start_run("person")
        world.settle(5)
        world.engine.resume(first)
        world.settle(5)
        self.assertEqual((self.run_of(world, first)["state"], world.state.dump("cursor")["sheet"]["cursor"]), ("done", 4))

    def test_pages_that_come_again_after_a_crash_count_once(self):
        """Um app sem cursor recomeça do começo; um com cursor, da última página em que ele andou."""
        plain = '''
def fetch(ctx):
    for page in range(ctx.cursor or 0, 4):
        yield {"rows": [{"email": f"p{page}@x.com", "plan": "free"}]}
'''
        for code in (plain, plain.replace("        yield", "        if page == 1:\n            ctx.cursor = 2\n        yield")):
            world = self.world([source("sheet", start={}), box("log", "sheet", how="append")], files={"connectors/sheet/connector.py": code})
            world.faults.plan = lambda n, name, write: "crash_after" if name == "files.put" and world.faults.names[name] == 4 else None
            world.engine.start_run("person")
            with self.assertRaises(Crash):
                world.settle()
            world.restart()
            world.settle(200)
            self.assertEqual(sorted(row["email"] for row in world.box.rows("log")), [f"p{page}@x.com" for page in range(4)])

    def test_a_long_read_is_done_in_parts(self):
        world = self.world([source("sheet", start={}), box("plans", "sheet", key=["email"])], {"pages": self.PAGES})
        world.code.wrong = lambda job: world.clock.pass_time(1) if job["do"] == "fetch" else None
        real = world.state.put
        def slowly(part, key, data, **more):
            if part == "cursor" and "@" in key:
                world.clock.pass_time(30)
            return real(part, key, data, **more)
        world.state.put = slowly
        path = world.folder / "connectors/sheet/connector.py"
        path.write_text(path.read_text() + "\n        if number % 2 == 0:\n            return\n")
        number = world.engine.start_run("person")
        world.settle(600)
        self.assertEqual((self.run_of(world, number)["state"], self.run_of(world, number)["nodes"]["sheet"]["tries"], len(world.box.rows("plans"))), ("done", 0, 12))

    def test_replaying_uses_the_same_files_and_does_not_overwrite_newer_data(self):
        world = self.world(line())
        world.engine.start_run("person")
        world.settle(5)
        world.fill([{"email": "ana@x.com", "plan": "free"}, ROWS[1]])
        world.engine.start_run("person")
        world.settle(5)
        (world.folder / "steps.py").write_text(STEPS.replace(".upper()", " + '!'"))
        number = world.engine.replay(1)
        world.settle(5)
        run = self.run_of(world, number)
        self.assertEqual((run["state"], run["note"], run["why"], len(world.code.did("fetch", "sheet"))), ("done", "Same files as run 1", "replay", 2))
        self.assertEqual({row["email"]: row["plan"] for row in world.box.rows("plans")}, {"ana@x.com": "FREE", "bia@x.com": "FREE"})

    def test_replaying_the_last_run_with_new_code_does_write(self):
        world = self.world(line())
        world.engine.start_run("person")
        world.settle(5)
        (world.folder / "steps.py").write_text(STEPS.replace(".upper()", " + '!'"))
        for number in (1, 2):
            world.engine.replay(number)
            world.settle(5)
        self.assertEqual({row["plan"] for row in world.box.rows("plans")}, {"gold!", "free!"})

    def test_what_cannot_be_replayed_says_why(self):
        world = self.world(line(tries=1))
        world.code.wrong = lambda job: {"kind": "stop"} if job["do"] == "fetch" else None
        world.engine.start_run("person")
        world.settle()
        with self.assertRaisesRegex(ValueError, "Run 1 stopped before everything was read. Start a new run instead."):
            world.engine.replay(1)
        world.code.wrong = lambda job: None
        world.engine.start_run("person")
        world.settle()
        for name in [name for name in world.place.files.all if name.startswith("raw/")]:
            del world.place.files.all[name]
        with self.assertRaisesRegex(ValueError, "The files of run 2 are not kept any more."):
            world.engine.replay(2)
        with self.assertRaisesRegex(ValueError, "There is no run 9."):
            world.engine.replay(9)
        with self.assertRaisesRegex(ValueError, "Run 2 already finished."):
            world.engine.resume(2)

    def test_stopping(self):
        world = self.world(line())
        number = world.engine.start_run("person")
        world.work()
        world.engine.stop(number)
        world.settle(3600)
        self.assertEqual((self.run_of(world, number)["state"], self.states(world, number)["plans"], world.box.rows("plans")), ("stopped", "skipped", []))
        with self.assertRaisesRegex(ValueError, "Run 1 is not running."):
            world.engine.stop(number)
        world.engine.resume(number)
        world.settle()
        self.assertEqual((self.run_of(world, number)["state"], len(world.box.rows("plans"))), ("done", 2))

    def test_a_node_added_while_the_run_was_stopped(self):
        world = self.world(line(), files={"steps.py": STEPS.replace('row["plan"].upper()', 'row["price"]')})
        number = world.engine.start_run("person")
        world.settle()
        (world.folder / "steps.py").write_text(STEPS)
        world.nodes = [world.nodes[0], step("first", "sheet", code="steps.py", function="rank"), step("clean", "first"), *world.nodes[2:]]
        world.restart().resume(number)
        world.settle()
        self.assertEqual((self.run_of(world, number)["state"], self.states(world, number)), ("done", dict.fromkeys(("sheet", "first", "clean", "good", "plans"), "done")))
        self.assertEqual(sorted(row["place"] for row in world.box.rows("plans")), [1, 2])


class Arriving(Base):
    def test_each_arrival_opens_a_run_with_what_came(self):
        world = self.world([source("shop"), source("sheet", start={}), box("orders", "shop", key=["order_id"]), box("plans", "sheet", key=["email"])])
        for id in (1, 2):
            world.send("shop", {"id": id, "status": "paid"}, type="orders/create")
        world.settle(30)
        self.assertEqual(world.state.dump("run"), {})  # espera o minuto acabar: o que chega junto anda junto
        world.settle(60)
        world.send("shop", {"id": 3, "status": "paid"}, type="orders/create")
        world.settle(120)
        runs = list(world.state.dump("run").values())
        self.assertEqual([(run["why"], run["by"], run["state"], run["nodes"]["shop"]["rows"]) for run in runs], [("arrival", "Shop", "done", 1), ("arrival", "Shop", "done", 2)])
        self.assertEqual((len(world.box.rows("orders")), len(world.box.rows("plans"))), (3, 2))
        world.minutes()
        self.assertEqual((world.count()["events"], world.count()["rows"]), (3, 7))
        self.assertEqual(world.state.dump("inbox:shop"), {})

    def test_the_one_who_was_opening_the_run_dies(self):
        world = self.world([source("shop"), box("log", "shop", how="append")])
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create")
        world.settle(30)
        real, alive = world.state.put, [True]
        def dies(part, key, data, **more):
            done = real(part, key, data, **more)
            if part == "lock" and key == "arrive:shop" and alive:
                alive.clear()
                raise Crash
            return done
        world.state.put, world.place.queue.repeat = dies, lambda: bool(alive)  # e a fila entrega a mesma mensagem de novo na mesma hora
        with self.assertRaises(Crash):
            world.settle(60)
        world.restart()
        world.settle(300)  # sem relógio nenhum: nas nuvens ele só passa na hora marcada
        self.assertEqual((len(world.box.rows("log")), world.state.dump("inbox:shop")), (1, {}))

    def test_an_older_one_in_the_same_second_does_not_win(self):
        world = self.world([source("shop"), step("match", "shop", match={"by": ["email"], "into": "customer_id"}), box("people", "match", key=["customer_id"])])
        world.clock.pass_time(1)  # a porta não aceita uma hora que ainda não chegou
        for late, total in ((0.9, "2.00"), (0.1, "1.00")):
            world.send("shop", {"id": 1, "email": "ana@x.com", "total_spent": total}, at=AT + late)
            world.settle(120)
        self.assertEqual([row["total"] for row in world.box.rows("people")], ["2.00"])

    def test_a_late_one_does_not_undo_what_the_app_said_after_it(self):
        """"Pago" chega antes de "criado", e "apagado" antes de "criado": cada aviso abre a corrida dele, e a tabela fica com a última notícia de cada pedido."""
        world = self.world([source("shop"), source("sheet", start={}), box("orders", "shop", key=["order_id"]), box("plans", "sheet", key=["email"])])
        world.clock.pass_time(100)
        for id, type, said, late in ((7, "orders/updated", {"status": "paid"}, 10), (7, "orders/create", {"status": "new"}, 50),
                                     (8, "orders/delete", {}, 10), (8, "orders/create", {"status": "new"}, 50)):
            world.send("shop", {"id": id, **said}, type=type, at=AT + 100 - late)
            world.settle(120)
        self.assertEqual([(row["order_id"], row["status"]) for row in world.box.rows("orders")], [("7", "paid")])
        self.assertNotIn("row:plans", {part for part, _ in world.state.all})  # quem só pergunta traz sempre o de agora: não há o que lembrar

    def test_replaying_what_arrived(self):
        world = self.world([source("shop"), box("log", "shop", how="append")])
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create")
        world.settle(120)
        world.box.clear()
        world.engine.replay(1)
        world.settle(5)
        self.assertEqual(len(world.box.rows("log")), 1)

    def test_a_list_too_long_for_one_run(self):
        """Quarenta mil linhas de uma vez: o que abre uma corrida tem de caber no documento dela, e nada fica para trás."""
        world = self.world([source("sheet", start={"every": "5m"}), box("plans", "sheet", key=["email"])], [{"email": f"p{n}@x.com"} for n in range(40_000)])
        world.minutes(10)
        self.assertEqual((len(world.box.rows("plans")), {run["state"] for run in world.state.dump("run").values()}, world.incidents()), (40_000, {"done"}, {}))

    def test_a_source_that_is_asked_opens_a_run_only_when_there_is_something(self):
        world = self.world([source("sheet", start={"every": "5m"}), box("plans", "sheet", key=["email"])])
        world.minutes(12)
        self.assertEqual(len(world.state.dump("run")), 1)
        world.fill([*ROWS, {"email": "cid@x.com", "plan": "x"}])
        world.minutes(12)
        self.assertEqual([run["nodes"]["sheet"]["rows"] for run in world.state.dump("run").values()], [1, 2])


class Schedule(Base):
    DAILY = {"at": "06:00", "zone": "America/Sao_Paulo"}

    def at(self, world: World, hour: int, minute: int = 0, day: int = 18) -> None:
        world.clock.at = dt.datetime(2033, 5, day, hour, minute, tzinfo=dt.timezone(dt.timedelta(hours=-3))).timestamp()

    def notes(self, world: World) -> list[tuple[str, str]]:
        return [(run["why"], run["note"]) for run in world.state.dump("run").values()]

    def test_a_missed_schedule_runs_once(self):
        world = self.world(line(), schedule=self.DAILY)
        world.minutes(30)
        self.assertEqual(self.notes(world), [])
        self.at(world, 6, 1)
        world.minutes(3)
        self.assertEqual(self.notes(world), [("schedule", "")])
        self.at(world, 14, day=21)  # o Mac ficou fechado três dias
        world.minutes(3)
        self.assertEqual(self.notes(world), [("schedule", "Missed 3 times"), ("schedule", "")])
        self.at(world, 6, 0, day=22)
        world.minutes(3)
        self.assertEqual(self.notes(world)[0], ("schedule", ""))

    def test_two_clocks_never_start_two_runs(self):
        world = self.world(line(), schedule=self.DAILY)
        self.at(world, 5, 59)
        world.engine.tick()
        self.at(world, 6)
        other, real, once = world.another(), world.state.put, [True]
        def meanwhile(part, key, data, **more):
            if part == "slot" and once.pop() if once else False:
                other.tick()  # o outro relógio passa inteiro no meio deste
            return real(part, key, data, **more)
        world.state.put = meanwhile
        world.engine.tick()
        world.engine.tick()
        other.tick()
        world.settle()
        self.assertEqual((self.notes(world), len(world.code.did("fetch", "sheet"))), ([("schedule", "")], 1))

    def test_a_mac_that_was_off_for_four_months(self):
        """A ficha da última corrida já venceu, e a próxima começa do mesmo jeito."""
        world = self.world(line())
        for days in (1, 120):
            world.minutes(2)
            world.clock.pass_time(days * 86400)
        world.minutes(3)
        self.assertEqual([(run["id"], run["state"]) for run in world.state.dump("run").values()], [(2, "done")])

    def test_a_clock_of_the_cloud_that_only_runs_at_the_hour(self):
        world = self.world(line(), schedule=self.DAILY)
        self.at(world, 6)
        world.engine.tick()
        world.settle()
        self.assertEqual(self.notes(world), [("schedule", "")])

    def test_the_next_run_waits_for_the_one_that_did_not_finish(self):
        world = self.world(line(), schedule={"every": "30m"})
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "write" and world.clock.at < AT + 2700 else None
        world.minutes(55)
        self.assertEqual(len(world.state.dump("run")), 1)
        world.minutes(4)
        world.settle(45)  # a primeira conseguiu, e a que esperava sai na hora
        self.assertEqual(self.notes(world), [("schedule", "Missed 1 time"), ("schedule", "")])
        world.minutes(2)
        self.assertEqual([run["state"] for run in world.state.dump("run").values()], ["done", "done", "done"])


class LongWork(Base):
    """Nós que rodam num contêiner: a mensagem só toma conta."""

    def contain(self, world: World, *, die: int = 0) -> None:
        """Os contêineres andam: cada um faz o que lhe deram. Os primeiros `die` morrem sem fazer nada."""
        jobs = world.place.jobs
        for job, (_, payload) in list(jobs.started.items()):
            if jobs.states[job] == "running":
                if job in [f"job-{n + 1}" for n in range(die)]:
                    jobs.states[job] = "failed"
                    continue
                world.another().job(payload)
                jobs.states[job] = "done"

    def long(self, **more: Any) -> World:
        nodes = line()
        nodes[1] |= {"runs": "job", "timeout": 3600}
        return self.world(nodes, jobs=True, **more)

    def test_a_long_step_runs_in_a_container(self):
        world = self.long()
        number = world.engine.start_run("person")
        world.settle()
        self.assertEqual(([node for node, _ in world.place.jobs.started.values()], self.states(world, number)["clean"]), (["clean"], "ready"))
        self.contain(world)
        world.settle()  # quem trabalhou lá dentro já chamou os próximos
        self.assertEqual((self.run_of(world, number)["state"], len(world.box.rows("plans"))), ("done", 2))
        world.settle(300)
        self.assertEqual((len(world.place.jobs.started), world.place.queue.waiting, world.state.dump("job")), (1, [], {}))

    def test_a_container_that_dies_is_started_again(self):
        world = self.long()
        number = world.engine.start_run("person")
        for _ in range(8):
            world.settle(70)
            self.contain(world, die=2)
        world.settle(120)
        self.assertEqual((self.run_of(world, number)["state"], len(world.place.jobs.started)), ("done", 3))

    def test_one_that_dies_in_the_middle_counts_as_a_try(self):
        world = self.long()
        number = world.engine.start_run("person")
        world.settle()
        for _ in range(12):
            world.settle(70)
            for job, (_, payload) in list(world.place.jobs.started.items()):
                if world.place.jobs.states[job] == "running":
                    world.faults.plan = lambda n, name, write: "crash" if name == "code.step" else None
                    try:
                        world.another().job(payload)
                    except BaseException as crash:
                        self.assertEqual(type(crash).__name__, "Crash")
                    world.faults.restart()
                    world.place.jobs.states[job] = "failed"
        self.assertEqual((self.run_of(world, number)["state"], len(world.place.jobs.started)), ("failed", 4))

    def test_stopping_a_run_stops_its_containers(self):
        world = self.long()
        number = world.engine.start_run("person")
        world.settle()
        world.engine.stop(number)
        self.assertEqual(world.place.jobs.states, {"job-1": "gone"})
        world.settle(300)
        self.assertEqual((self.run_of(world, number)["state"], world.place.queue.waiting), ("stopped", []))


class SigningIn(Base):
    def test_a_run_waits_for_the_person_and_goes_on_alone(self):
        key = lambda token: auth.typed("key", "test", {"access_token": token}, AT)
        world = self.world(line(connection="google-1"), secrets={"google-1": key("old")})
        world.code.wrong = lambda job: {"kind": "sign_in"} if job["do"] == "fetch" and "old" in job["access"]["headers"]["Authorization"] else None
        number = world.engine.start_run("person")
        world.minutes(60)
        self.assertEqual((self.run_of(world, number)["state"], len(world.code.did("fetch", "sheet"))), ("waiting", 1))
        self.assertEqual([one["kind"] for one in world.incidents().values()], ["sign_in"])
        last = swap.publish(world.place, {**package.files(world.pipeline(), "aws"), "pipeline/more.py": b""}, by="Ana", why="fix", now=world.clock.at)
        world.sign_in("google-1", key("new"))
        world.minutes(2)
        run = self.run_of(world, number)
        self.assertEqual((run["state"], world.incidents()), ("done", {}))
        self.assertEqual((run["code"], world.engine.swap.version), ("", last["version"]))  # entrar de novo não troca o código dela no meio

class RoughPlace(Base):
    """Um lugar que falha aqui e ali não pode prender uma corrida: ou ela termina, ou para e diz por quê. E nada some nem vem duas vezes."""

    def rough(self, nodes: list[dict], many: int, plan: Any) -> tuple[World, Life]:
        world = World(self, nodes, mode="runs")
        world.rough = True
        for n in range(many):
            world.send("shop", {"id": n, "email": f"p{n}@x.com"}, id=f"e{n}")
        world.settle()
        return world, Life(world, plan)

    def go(self, world: World, life: Life, turns: int = 600) -> dict[str, Any]:
        """Até a corrida acabar, de um jeito ou de outro."""
        for _ in range(turns):
            life.turn()
            runs = list(world.state.dump("run").values())
            if runs and all(run["state"] in ("done", "failed") for run in runs) and not world.state.dump("inbox:shop") and not world.place.queue.waiting:
                return runs[0]
            due = world.place.queue.next_due()
            if due is None or due > world.clock.at:
                world.clock.at = min(at for at in (due, life.tick) if at is not None and at > world.clock.at)
        raise AssertionError(f"it never ended: {world.state.dump('run')}")

    def test_three_in_a_hundred_fail_and_every_row_is_there_once(self):
        person = step("match", "shop", match={"by": ["email"], "into": "customer_id"})
        for how, nodes in (("append", [source("shop"), box("people", "shop", how="append")]),
                           ("merge", [source("shop"), person, box("people", "match", key=["customer_id"])])):
            for seed in range(3):
                with self.subTest(how=how, seed=seed):
                    chance = random.Random(seed)

                    def plan(call: int, name: str, write: bool, chance: random.Random = chance) -> str | None:
                        if not name.startswith("state.") or chance.random() >= 0.03:
                            return None
                        return chance.choice(("fail", "lost")) if write else "fail"
                    world, life = self.rough(nodes, 300, plan)
                    started = world.clock.at
                    self.assertEqual(self.go(world, life)["state"], "done")
                    world.faults.plan = None
                    self.assertEqual(sorted(row["email"] for row in world.box.rows("people")), sorted(f"p{n}@x.com" for n in range(300)))
                    self.assertLess(world.clock.at - started, 6 * 3600)
                    self.assertEqual((world.state.dump("inbox:shop"), world.incidents()), ({}, {}))
                    world.close()

    def test_a_place_that_keeps_failing_stops_the_run_with_the_reason_and_it_can_go_on(self):
        """As fichas das linhas não gravam de jeito nenhum: a corrida para, diz por quê, e o que chegou continua guardado."""
        for how, most, least in (("fail", SLIPS, PATIENCE), ("refuse", REFUSED, 0)):
            with self.subTest(how=how):
                world, life = self.rough([source("shop"), box("people", "shop", key=["email"])], 20, None)
                real, down = world.state.put, [True]

                def put(part: str, key: str, data: Any, **more: Any) -> str:
                    if down and part == "row:people":
                        raise Unavailable("no answer") if how == "fail" else PlaceError("not allowed")
                    return real(part, key, data, **more)
                world.state.put, began = put, world.clock.at
                run = self.go(world, life)
                error = run["nodes"]["people"]["error"]
                self.assertEqual((run["state"], error["title"]), ("failed", "Box could not save its work"))
                self.assertGreaterEqual(int(re.search(r"(\d+) times", error["text"])[1]), most)
                self.assertGreaterEqual(world.clock.at - began, least)
                self.assertEqual((world.box.rows("people"), [one["waiting"] for one in world.incidents().values()]), ([], [20]))
                down.clear()
                world.engine.resume(1)
                self.assertEqual(self.go(world, life)["state"], "done")
                world.minutes(2)
                self.assertEqual((len(world.box.rows("people")), world.incidents()), (20, {}))
                world.close()


class Asking(unittest.TestCase):
    """O que se repete aqui mesmo quando o lugar não responde."""

    def kit(self, plan: Any) -> tuple[Any, Kit, list[float]]:
        place, slept = memory_place(), []
        kit = Kit(place, place.clock)
        self.addCleanup(kit.close)
        kit.state.put("meta", "one", {"n": 1})
        kit.state.sleep = slept.append
        place.faults.restart()
        place.faults.plan, asked = plan, []
        real = place.faults.plan
        place.faults.plan = lambda call, name, write: asked.append(name) or real(call, name, write)
        self.asked = asked
        return place, kit, slept

    def test_a_read_is_asked_again_and_a_write_never(self):
        _, kit, slept = self.kit(lambda call, name, write: "fail" if len(self.asked) <= 3 else None)
        self.assertEqual(kit.state.get("meta", "one").data, {"n": 1})
        self.assertEqual((self.asked, slept), (["state.get"] * 4, list(AGAIN)))
        self.asked.clear()
        self.assertEqual([doc.key for doc in kit.state.list("meta")], ["one"])
        self.assertEqual(self.asked, ["state.list"] * 4)
        for name, write in (("put", lambda: kit.state.put("meta", "one", {"n": 2})), ("delete", lambda: kit.state.delete("meta", "one")),
                            ("add", lambda: kit.state.add("count", "x", {"n": 1}))):
            self.asked.clear()
            with self.subTest(name), self.assertRaises(Unavailable):
                write()
            self.assertEqual(self.asked, [f"state.{name}"])

    def test_a_place_that_is_down_is_not_asked_for_long(self):
        _, kit, slept = self.kit(lambda call, name, write: "fail")
        for _ in range(100):  # cem linhas de um lote: só a primeira insiste
            with self.assertRaises(Unavailable):
                kit.state.get("meta", "one")
        self.assertEqual((len(self.asked), sum(slept)), (100 + len(AGAIN), sum(AGAIN)))

    def test_it_does_not_wait_past_the_time_of_the_work_nor_after_a_slow_silence(self):
        place, kit, slept = self.kit(lambda call, name, write: "fail")
        with kit.within(place.clock.at + AGAIN[0] / 2), self.assertRaises(Unavailable):
            kit.state.get("meta", "one")
        with mock.patch("racky.engine.kit.time.monotonic", side_effect=[0, SOON + 1]), self.assertRaises(Unavailable):  # vinte segundos de silêncio
            kit.state.get("meta", "one")
        self.assertEqual((len(self.asked), slept), (2, []))


if __name__ == "__main__":
    unittest.main()
