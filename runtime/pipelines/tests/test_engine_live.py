"""Eventos e perguntas no modo ao vivo: cada um conta uma vez, um ruim não para os outros, e o que ficou segurado volta depois do conserto."""

from __future__ import annotations

import json
import unittest

from racky.connect import auth
from racky.engine.desk import MINE
from racky.engine.poll import _dated
from racky.ports import Unavailable
from tests.test_engine_world import AT, FILES, ORDERS, PEOPLE, World, box, check, source, step, without

SHEET = [source("sheet", start={"every": "5m"}), box("plans", "sheet", key=["email"])]
ANA, BIA = {"email": "ana@x.com", "plan": "gold"}, {"email": "bia@x.com", "plan": "free"}


class Events(unittest.TestCase):
    def test_a_repeated_event_never_creates_a_second_row(self):
        world = World(self, [source("shop"), box("log", "shop", how="append"), box("orders", "shop", key=["order_id"])])
        for _ in range(3):  # o app manda o mesmo aviso três vezes, uma delas com a fila ainda cheia
            world.send("shop", {"id": 1, "status": "paid"}, type="orders/create", id="e1")
            world.send("shop", {"id": 1, "status": "paid"}, type="orders/create", id="e1")
            world.settle(120)
        world.minutes()
        self.assertEqual((len(world.box.rows("orders")), len(world.box.rows("log"))), (1, 1))
        self.assertEqual(world.count(), {"events": 1, "repeated": 5, "rows": 1})
        self.assertEqual(len(world.feed()), 1)

    def test_the_live_line_ends_well_when_a_value_cannot_be_read(self):
        """A frase do conector termina no valor que não deu para ler: a vírgula dele não fica."""
        name = "connectors/shop/connector.json"
        world = World(self, [source("shop"), box("people", "shop", key=["shop_id"])], files={name: FILES[name].replace("spent {total", "is here, {total")})
        for id, total in ((1, "19.90"), (2, "to be agreed")):
            world.send("shop", {"id": id, "name": "Ana", "total_spent": total})
        world.minutes()
        self.assertEqual({one["text"] for one in world.feed()}, {"Ana is here, 19.90", "Ana is here"})

    def test_the_same_id_with_something_else_to_say(self):
        """Quem escolheu o número do pedido como id do aviso, ou um app que repete o número: a segunda notícia não é a primeira de novo. Mas o app que só
        contou mais uma tentativa no corpo do aviso está dizendo a mesma coisa."""
        for mode in ("live", "runs"):
            world = World(self, [source("shop"), box("log", "shop", how="append"), box("orders", "shop", key=["order_id"])], mode=mode)
            for _ in range(2):
                world.send("shop", {"id": 7, "status": "new", "attempt": 1}, type="orders/create", id="7")
                world.settle(90)
                world.send("shop", {"id": 7, "status": "new", "attempt": 2}, type="orders/create", id="7")
                world.settle(90)
                world.send("shop", {"id": 7, "status": "paid", "attempt": 1}, type="orders/create", id="7")
                world.settle(90)
            world.minutes(2)
            self.assertEqual([row["status"] for row in world.box.rows("orders")], ["paid"], mode)
            self.assertEqual(sorted(row["status"] for row in world.box.rows("log")), ["new", "paid"], mode)
            self.assertEqual((world.count()["events"], world.count()["repeated"], world.held()), (2, 4, 0), mode)
            self.assertEqual({one["body"]["status"] for name, (saved, _) in world.place.files.all.items() if name.startswith("raw/") for one in [json.loads(saved)]},
                             {"new", "paid"}, mode)
            world.close()

    def test_two_that_differ_arrive_together(self):
        """Os dois no mesmo lote, ou o segundo quando quem fazia o primeiro morreu antes de guardar: espera para saber o que o primeiro dizia."""
        world = World(self, [source("shop"), box("log", "shop", how="append")])
        for status in ("new", "paid"):
            world.send("shop", {"id": 7, "status": status}, type="orders/create", id="7")
        world.minutes(3)
        self.assertEqual((sorted(row["status"] for row in world.box.rows("log")), world.count()), (["new", "paid"], {"events": 2, "rows": 2}))

    def test_a_queue_that_delivers_twice(self):
        world = World(self, ORDERS)
        again = [True]
        world.place.queue.repeat = lambda: again[0]
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create", id="e1")
        for _ in range(4):
            world.work()
        again[0] = False
        world.settle(300)
        world.minutes()
        self.assertEqual(world.box.rows("orders"), [{"order_id": "1", "status": "paid"}])
        self.assertEqual(world.count(), {"events": 1, "rows": 1})

    def test_without_an_id_of_the_app_the_content_is_the_id(self):
        world = World(self, ORDERS)
        for note in ("a", "b", "a"):
            world.send("shop", {"id": 1, "note": note}, type="orders/updated", at=AT - 5)
        world.settle(120)
        world.minutes()
        self.assertEqual(world.count(), {"events": 2, "repeated": 1, "rows": 2})
        for type, at in (("orders/updated", AT - 4), ("orders/delete", AT - 5)):  # mesmo corpo, mas outra coisa aconteceu
            world.send("shop", {"id": 1, "note": "a"}, type=type, at=at)
        world.minutes()
        self.assertEqual(world.count(), {"events": 4, "repeated": 1, "rows": 4})

    def test_one_event_with_many_rows_and_one_with_none(self):
        world = World(self, ORDERS)
        world.send("shop", [{"id": 1, "status": "paid"}, {"id": 2, "status": "paid"}], type="orders/create")
        world.send("shop", {"id": 9}, type="themes/publish")
        world.minutes()
        self.assertEqual(len(world.box.rows("orders")), 2)
        self.assertEqual(world.count(), {"events": 2, "rows": 2, "ignored": 1})
        self.assertEqual(sorted(one["state"] for one in world.feed()), ["ignored", "ok"])

    def test_an_event_of_a_source_that_left_the_pipeline_waits(self):
        """O código novo chega a cada processo na hora dele: o que ele ainda não conhece não pode sumir."""
        world = World(self, ORDERS)
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create")
        world.nodes = [source("chat"), box("orders", "chat", key=["phone"])]
        world.restart()
        world.settle(30)
        self.assertEqual(world.place.queue.depth().waiting, 1)
        world.nodes = ORDERS
        world.restart()
        world.settle(60)
        self.assertEqual(len(world.box.rows("orders")), 1)

    def test_what_came_for_a_source_that_was_removed_stays_only_as_it_came(self):
        world = World(self, ORDERS)
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create", id="e1")
        world.nodes = [source("chat"), box("orders", "chat", key=["phone"])]
        world.restart()
        world.minutes(12)
        self.assertEqual((world.place.queue.waiting, world.incidents()), ([], {}))
        self.assertIn(b'"paid"', world.place.files.all["raw/shop/2033-05-18/e1.json"][0])


class OneBadEvent(unittest.TestCase):
    STEPS = '''
def price(row):
    if row["status"] == "broken":
        raise ZeroDivisionError("no price")
    return {**row, "note": f"{row['status']} ok"}
'''

    def world(self) -> World:
        return World(self, [source("shop"), step("price", "shop", code="price.py"),
                            check("good", "price", title="Good orders", rules=[{"rule": "above", "field": "amount", "value": 0}]),
                            box("orders", "good", key=["order_id"])], files={"price.py": self.STEPS})

    def test_each_problem_holds_only_its_own_event(self):
        world = self.world()
        for id, status, amount in ((1, "paid", 10), (2, "broken", 10), (3, "paid", -5), (None, "paid", 10), (5, "paid", "ten"), (6, "paid", 60), (7, "broken", 1)):
            world.send("shop", {"id": id, "status": status, "amount": amount}, type="orders/create", id=f"e{id}")
        world.send("shop", "not an order", type="orders/create", id="text")
        world.settle()
        self.assertEqual(world.box.rows("orders"), [{"order_id": id, "status": "paid", "note": "paid ok", "amount": amount} for id, amount in (("1", "10.00"), ("6", "60.00"))])
        world.minutes()
        waiting = {title: (one["node"], one["kind"], one["waiting"]) for title, one in world.incidents().items()}
        self.assertEqual(waiting, {
            "Price stopped on an error": ("price", "bug", 2), "Good orders: not amount above 0": ("good", "check", 2),
            "Shop sent orders without order_id": ("shop", "needed", 1), "Shop stopped on an error": ("shop", "stop", 1)})
        self.assertEqual((world.held(), world.count()["held"], world.count()["events"], world.count()["rows"]), (6, 6, 8, 2))
        self.assertEqual({one["state"] for one in world.feed()}, {"ok", "held"})
        incident = world.incidents()["Price stopped on an error"]
        self.assertEqual((incident["file"], incident["line"], incident["code"]), ("price.py", 4, 'raise ZeroDivisionError("no price")'))
        self.assertEqual(incident["examples"][0]["row"]["status"], "broken")

    def test_what_was_held_comes_back_after_the_repair(self):
        world = self.world()
        for id in range(6):
            world.send("shop", {"id": id + 1, "status": "broken", "amount": 5}, type="orders/create")
        world.minutes()
        incident = world.incidents()["Price stopped on an error"]["id"]
        self.assertEqual((incident and world.held(), world.box.rows("orders")), (6, []))
        self.assertEqual(world.engine.release(incident), 6)  # ainda quebrado: tudo volta a ser segurado, e nada conta em dobro
        world.minutes()
        self.assertEqual((world.held(), world.count()["held"], world.incidents()["Price stopped on an error"]["waiting"]), (6, 6, 6))
        (world.folder / "price.py").write_text("def price(row):\n    return row\n")
        self.assertEqual(world.engine.release(incident) + world.engine.release(incident), 12)  # dois cliques
        world.minutes(3)
        self.assertEqual((len(world.box.rows("orders")), world.held(), world.incidents(), world.count()), (6, 0, {}, {"events": 6, "rows": 6}))
        self.assertEqual({one["state"] for one in world.feed()}, {"ok"})

    def test_what_was_released_leaves_the_count_at_once_and_the_rest_waits_its_turn(self):
        """A pessoa apertou "Send them again" e olha o número: ele cai quando as linhas acabam, e não quando o relógio passar."""
        world = self.world()
        for id in range(3):
            world.send("shop", {"id": id + 1, "status": "broken", "amount": 5}, type="orders/create")
        world.minutes()
        incident = world.incidents()["Price stopped on an error"]["id"]
        (world.folder / "price.py").write_text("def price(row):\n    return row\n")
        world.send("shop", {"id": 8, "status": "paid", "amount": 5}, type="orders/create")
        world.settle()                                        # uma soma acabou de ser feita: a próxima só depois de PAUSE
        meta = world.state.dump("meta")["now"]["n"]
        world.engine.release(incident)
        world.settle()                                        # sem relógio, e sem um segundo a mais
        said = world.state.dump("incident")[incident]
        self.assertEqual((said["waiting"], said["state"], world.held(), world.count().get("held", 0)), (0, "closed", 0, 0))
        self.assertGreater(world.state.dump("meta")["now"]["n"], meta)  # é por aqui que a tela sabe que há o que ler
        turn = world.state.dump("lock")["count"]["turn"]
        world.send("shop", {"id": 9, "status": "paid", "amount": 5}, type="orders/create")
        world.settle()
        self.assertEqual((world.state.dump("lock")["count"]["turn"], len(world.state.dump("batch")) > 0), (turn, True))  # quem não soltou nada não soma antes da hora

    def test_an_error_in_one_branch_does_not_stop_the_other(self):
        world = World(self, [source("shop"), box("orders", "shop", key=["order_id"]), step("price", "shop", code="price.py"),
                             box("notes", "price", how="append")], files={"price.py": self.STEPS})
        world.send("shop", {"id": 1, "status": "broken"}, type="orders/create")
        world.minutes()
        self.assertEqual((len(world.box.rows("orders")), len(world.box.rows("notes")), world.held()), (1, 0, 1))
        (world.folder / "price.py").write_text("def price(row):\n    return row\n")
        world.engine.release(world.incidents()["Price stopped on an error"]["id"])
        world.minutes()
        self.assertEqual((len(world.box.rows("orders")), len(world.box.rows("notes")), world.held()), (1, 1, 0))

    def test_an_event_that_kills_the_program_is_set_apart(self):
        world = self.world()
        world.send("shop", {"id": 1, "status": "deadly", "amount": 1}, type="orders/create")
        world.send("shop", {"id": 2, "status": "paid", "amount": 1}, type="orders/create")
        deadly = lambda job: any(row.get("status") == "deadly" for row in (job.get("batch") or {}).get("rows", ()))
        for _ in range(8):
            world.faults.plan = lambda n, name, write: "crash" if name == "code.step" and deadly(world.code.jobs[-1]) else None
            try:
                world.settle(200)
            except BaseException as crash:
                self.assertEqual(type(crash).__name__, "Crash")
                world.restart()
        world.settle(200)
        world.minutes()
        self.assertEqual([row["order_id"] for row in world.box.rows("orders")], ["2"])
        self.assertEqual({title: one["waiting"] for title, one in world.incidents().items()}, {"Shop sent something that stops the program": 1})

    def test_retry_waits_longer_each_time_and_then_holds(self):
        world = self.world()
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "step" else None
        world.send("shop", {"id": 1, "status": "paid", "amount": 5}, type="orders/create")
        tried = []
        while len(tried) < 9:
            world.settle()
            tried.append(world.clock.at)
            due = world.place.queue.next_due()
            if due is None:
                break
            world.clock.at = due
        self.assertEqual([round(b - a) for a, b in zip(tried, tried[1:])], [30, 60, 120, 240, 480, 900, 900])
        world.minutes()
        self.assertEqual((world.held(), world.count()["events"]), (1, 1))
        self.assertEqual(world.incidents()["Price is not answering"]["kind"], "retry")

    def test_the_app_says_how_long_to_wait(self):
        world = self.world()
        world.code.wrong = lambda job: {"kind": "retry", "after": 400} if job["do"] == "step" else None
        world.send("shop", {"id": 1, "status": "paid", "amount": 5}, type="orders/create")
        world.settle()
        self.assertEqual(world.place.queue.next_due() - world.clock.at, 400)
        world.code.wrong = lambda job: None
        world.settle(400)
        self.assertEqual(len(world.box.rows("orders")), 1)


class Steps(unittest.TestCase):
    def test_a_step_that_sees_all_the_rows_and_one_that_makes_many(self):
        world = World(self, [source("shop"), step("split", "shop", code="more.py"), step("rank", "split", code="more.py"), box("log", "rank", how="append")], files={"more.py": '''
def split(row):
    return [{**row, "note": word} for word in (row["note"] or "").split()] or None

def rank(rows):
    return [{**row, "status": f"{place} of {len(rows)}"} for place, row in enumerate(sorted(rows, key=lambda row: row["note"]), 1)]
'''})
        world.send("shop", {"id": 1, "note": "c a b"}, type="orders/create")
        world.send("shop", {"id": 2, "note": None}, type="orders/create")
        world.settle()
        self.assertEqual(without(world.box.rows("log")), [{"order_id": "1", "note": note, "status": f"{place} of 3"} for place, note in enumerate("abc", 1)])

    def test_a_step_that_joins_two_sources(self):
        world = World(self, [source("shop"), source("shop-two", "shop"), step("joined", "shop", "shop-two", code="joined.py"), box("log", "joined", how="append")], files={
            "joined.py": "def joined(rows, ctx):\n    return [{'order_id': row['order_id'], 'status': str(len(ctx.rows('shop')))} for row in rows]\n"})
        world.send("shop", {"id": 1}, type="orders/create")
        world.send("shop-two", {"id": 2}, type="orders/create")
        world.settle()
        self.assertEqual(without(world.box.rows("log")), [{"order_id": "1", "status": "1"}, {"order_id": "2", "status": "0"}])

    def test_when_chooses_the_way(self):
        rich = [{"rule": "above", "field": "amount", "value": 1000}]
        world = World(self, [source("shop"), box("orders", "shop", key=["order_id"]), step("rich", "shop", when=rich), box("log", "rich", how="append")])
        for id, amount in ((1, 5), (2, 5000)):
            world.send("shop", {"id": id, "amount": amount}, type="orders/create")
        world.minutes()
        self.assertEqual((len(world.box.rows("orders")), [row["order_id"] for row in world.box.rows("log")]), (2, ["2"]))
        self.assertEqual((world.held(), world.count("dest:log")["rows"]), (0, 1))

    def slow(self, *nodes: dict) -> World:
        """Um passo que leva 25 segundos a cada 100 linhas, e só há 60 por vez."""
        world = World(self, [*nodes, step("slow", nodes[0]["id"], code="slow.py"), box("log", "slow", how="append")], files={"slow.py": "def slow(row):\n    return row\n"})
        world.code.wrong = lambda job: world.clock.pass_time(25) if job["do"] == "step" else None
        return world

    def test_no_time_left_the_rest_waits_for_the_next_turn(self):
        world = self.slow(source("sheet", start={"every": "6h"}))
        world.fill([{"email": f"p{n}@x.com"} for n in range(450)])
        world.minutes(5)
        self.assertEqual((len(world.box.rows("log")), len(world.code.did("step", "slow"))), (450, 5))
        self.assertEqual(world.count(), {"events": 450, "rows": 450})

    def test_an_event_that_never_fits_does_not_go_around_forever(self):
        world = self.slow(source("shop"))
        world.send("shop", [{"id": id} for id in range(1, 401)], type="orders/create")
        world.settle(4 * 3600)
        world.minutes()
        self.assertEqual({title: one["waiting"] for title, one in world.incidents().items()}, {"Slow takes too long": 1})
        world.code.wrong = lambda job: None
        world.engine.release(world.incidents()["Slow takes too long"]["id"])
        world.minutes()
        self.assertEqual((len(world.box.rows("log")), world.held(), world.count()), (400, 0, {"events": 1, "rows": 400}))


class Alerts(unittest.TestCase):
    """O que vem depois de um destino só sai do que foi gravado."""

    NODES = [*PEOPLE, box("alerts", "people", how="append", when=[{"rule": "above", "field": "total", "value": 1000}])]

    def test_one_alert_when_the_value_changes_not_when_the_row_does(self):
        world = World(self, self.NODES)
        world.send("shop", {"id": 1, "email": "ana@x.com", "phone": "+5511987654321", "total_spent": "1500.00"})
        world.settle()
        world.send("chat", {"phone": "+5511987654321", "text": "hi"})  # a mesma linha muda, mas não o que o alerta olha
        world.settle()
        self.assertEqual([row["total"] for row in world.box.rows("alerts")], ["1500.00"])
        world.send("shop", {"id": 1, "email": "ana@x.com", "total_spent": "1900.00"})
        world.settle()
        self.assertEqual(sorted(row["total"] for row in world.box.rows("alerts")), ["1500.00", "1900.00"])
        world.send("shop", {"id": 1, "email": "ana@x.com", "total_spent": "10.00"})
        world.minutes()
        self.assertEqual(len(world.box.rows("alerts")), 2)
        self.assertEqual(world.count()["rows"], 4)  # o que segue adiante não conta como coisa que chegou

    def test_nothing_goes_out_while_the_table_is_down(self):
        world = World(self, self.NODES)
        world.code.wrong = lambda job: {"kind": "retry"} if job["node"]["id"] == "people" and job["do"] == "write" else None
        world.send("shop", {"id": 1, "email": "ana@x.com", "total_spent": "1500.00"})
        world.minutes(2)
        self.assertEqual(world.box.rows("alerts"), [])
        world.code.wrong = lambda job: None
        world.minutes(5)
        self.assertEqual(len(world.box.rows("alerts")), 1)


class Asking(unittest.TestCase):
    """Fontes que o Racky pergunta de tempos em tempos."""

    def test_only_what_changed_becomes_an_event(self):
        world = World(self, SHEET)
        world.fill([ANA, BIA])
        world.minutes(6)
        self.assertEqual(world.count(), {"events": 2, "rows": 2})
        self.assertEqual(world.count("day:2033-05-18"), {"events": 2, "rows": 2})
        world.fill([ANA, {**BIA, "plan": "gold"}])
        world.minutes(6)
        self.assertEqual(world.count(), {"events": 3, "rows": 3})
        self.assertEqual({row["plan"] for row in world.box.rows("plans")}, {"gold"})
        world.fill([{**ANA, "plan": "free"}, {**BIA, "plan": "gold"}])
        world.minutes(6)
        world.fill([ANA, {**BIA, "plan": "gold"}])  # voltou a ser como era: também é uma mudança
        world.minutes(6)
        self.assertEqual({row["plan"] for row in world.box.rows("plans")}, {"gold"})

    def test_a_cell_nobody_can_read_is_held_once(self):
        world = World(self, SHEET)
        world.fill([ANA, {"email": "not an email", "plan": "x"}])
        world.minutes(6)
        world.fill([{**ANA, "plan": "free"}, {"email": "not an email", "plan": "x"}])
        world.minutes(12)
        self.assertEqual((world.held(), world.count()["held"], world.count()["events"]), (1, 1, 3))

    def test_pages_already_read_are_not_lost_when_the_app_fails(self):
        world = World(self, SHEET)
        pages = [[{"email": f"p{page}.{n}@x.com", "plan": "free"} for n in range(3)] for page in range(4)]
        world.fill({"pages": [*pages[:2], [{"email": 5, "bad": {1: 2}}, "boom"]]})  # a terceira página quebra o conector
        world.minutes()
        self.assertEqual(len(world.box.rows("plans")), 6)
        self.assertEqual(world.state.dump("node")["sheet"]["state"], "problem")
        world.fill({"pages": pages})
        world.minutes(6)
        self.assertEqual(len(world.box.rows("plans")), 12)
        self.assertEqual((world.incidents(), world.state.dump("node")["sheet"]["state"]), ({}, "ok"))
        self.assertEqual([job.get("cursor") for job in world.code.did("fetch", "sheet")], [None, 2])

    def test_what_the_wrong_code_read_is_read_again(self):
        """O app mudou no terceiro dia e o código leu errado até o conserto, no quinto: volta-se só até o dia em que o erro começou."""
        nodes = [SHEET[0], check("known", "sheet", rules=[{"rule": "one_of", "field": "plan", "values": ["free", "gold"]}]), box("plans", "known", key=["email"])]
        read = '''
import json
from pathlib import Path

def fetch(ctx):
    for page in json.loads(Path(ctx.config["sheet"]).read_text())[ctx.cursor or 0:]:
        ctx.cursor = (ctx.cursor or 0) + 1
        yield {"rows": [{**row, "plan": row["plan"].lower()} for row in page]}
'''
        world, pages = World(self, nodes, files={"connectors/sheet/connector.py": read}), []
        for day, said in enumerate(("Gold", "Free", "Plan Gold", "Plan Free")):
            pages.append([{"email": f"p{day}.{n}@x.com", "plan": said} for n in range(3)])
            world.fill(pages)
            world.minutes(20)
            world.clock.pass_time(86400)
        world.minutes(12)
        [incident] = world.incidents().values()
        self.assertEqual((world.held(), incident["waiting"], len(world.box.rows("plans"))), (6, 6, 6))
        (world.folder / "connectors/sheet/connector.py").write_text(read.replace('row["plan"].lower()', 'row["plan"].split()[-1].lower()'))
        world.restart()
        asked = len(world.code.did("fetch", "sheet"))
        world.engine.release(incident["id"])  # estão guardadas como foram lidas: andar de novo não basta
        world.settle()
        self.assertEqual((world.held(), world.left()), (6, []))
        world.engine.again(incident["id"], ["sheet"])
        world.settle()
        self.assertEqual([job.get("cursor") for job in world.code.did("fetch", "sheet")[asked:]], [2])
        world.minutes(12)
        self.assertEqual((world.held(), world.incidents(), world.count()), (0, {}, {"events": 18, "rows": 12, "ignored": 6}))
        self.assertEqual([row["plan"] for row in world.box.rows("plans")], [*["gold"] * 3, *["free"] * 3] * 2)

    def test_how_many_old_places_to_go_back_to(self):
        """Um por dia, os últimos trinta, e nunca mais do que cabe num documento."""
        read = "def fetch(ctx):\n    ctx.cursor = (ctx.cursor or 0) + 1\n    yield {'rows': []}\n"
        world = World(self, SHEET, files={"connectors/sheet/connector.py": read})
        for _ in range(40):
            world.minutes(6)
            world.minutes(6)
            world.clock.pass_time(86400)
        past = world.state.dump("cursor")["sheet"]["past"]
        self.assertEqual(len(past), 30)
        self.assertTrue(all(after[0] - before[0] >= 86400 for before, after in zip(past, past[1:])))
        self.assertEqual(len(_dated({"cursor": "y" * 30_000, "past": [[n * 86400, "x" * 30_000] for n in range(9)]}, 99 * 86400)["past"]), 3)
        self.assertEqual(_dated({"pages": ["a"]}, 0), {"pages": ["a"]})

    def test_an_app_that_does_not_answer(self):
        world = World(self, SHEET)
        world.fill([ANA])
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "fetch" else None
        world.minutes(2)
        self.assertEqual((world.state.dump("node")["sheet"]["state"], world.incidents()), ("waiting", {}))
        world.minutes(90)
        self.assertEqual(world.incidents()["Sheet is not answering"]["kind"], "retry")
        world.code.wrong = lambda job: None
        world.minutes(20)
        self.assertEqual((len(world.box.rows("plans")), world.incidents()), (1, {}))

    def test_a_long_read_goes_on_from_the_cursor(self):
        world = World(self, SHEET)
        pages = [[{"email": f"p{page}.{n}@x.com", "plan": "free"} for n in range(2)] for page in range(6)]
        world.fill({"pages": pages})
        real = world.place.state.put
        def slowly(part, key, data, **more):
            if part == "cursor":
                world.clock.pass_time(17)  # cada página demora, e o tempo da função acaba no meio
            return real(part, key, data, **more)
        world.place.state.put = slowly
        (world.folder / "connectors/sheet/connector.py").write_text((world.folder / "connectors/sheet/connector.py").read_text() + '''
        if number % 3 == 0:
            return
''')
        world.minutes()
        self.assertEqual(len(world.box.rows("plans")), 12)
        self.assertEqual([job.get("cursor") for job in world.code.did("fetch", "sheet")][:2], [None, 3])

    def test_a_page_with_many_rows_is_split(self):
        world = World(self, SHEET)
        world.fill([{"email": f"p{n}@x.com", "plan": "free"} for n in range(1200)])
        world.minutes()
        self.assertEqual((len(world.box.rows("plans")), world.count()["events"]), (1200, 1200))
        self.assertEqual(len([name for name in world.place.files.all if name.startswith("raw/sheet/")]), 3)

    def test_two_readers_do_not_mix(self):
        """A mesma fonte com duas perguntas na fila: uma lê, a outra espera a vez."""
        world = World(self, SHEET)
        world.fill([ANA])
        world.engine.tick()
        world.clock.pass_time(301)
        world.engine.tick()
        other = world.another()
        real = world.code.run
        def meanwhile(job):
            world.code.run = real
            other.work(world.place.queue.receive(10, 90), world.clock.at + 60)
            yield from real(job)
        world.code.run = meanwhile
        world.work(1)
        world.settle(120)
        world.minutes()
        self.assertEqual((world.count(), len(world.box.rows("plans"))), ({"events": 1, "rows": 1}, 1))


class SigningIn(unittest.TestCase):
    NODES = [source("shop", connection="shop-1"), source("sheet", start={"every": "5m"}, connection="google-1"),
             box("orders", "shop", key=["order_id"], connection="google-1"), box("plans", "sheet", key=["email"], connection="google-1")]

    def key(self, token: str) -> dict:
        return {**auth.typed("key", "test", {"access_token": token}, AT), "webhook_secret": "s"}

    def test_nothing_is_lost_while_nobody_signs_in(self):
        world = World(self, self.NODES, secrets={"google-1": self.key("old"), "shop-1": self.key("x")})
        world.fill([ANA])
        expired = lambda job: {"kind": "sign_in", "text": "Expired."} if job["access"]["headers"]["Authorization"] == "Bearer old" else None
        world.code.wrong = lambda job: expired(job) if job["do"] in ("fetch", "write") else None
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create")
        world.minutes(3)
        asked = len(world.code.jobs)
        for id in range(2, 5):
            self.assertEqual(world.send("shop", {"id": id, "status": "paid"}, type="orders/create").status, 200)
        world.minutes(60)
        self.assertEqual(world.state.dump("node")["sheet"]["state"], "needs_sign_in")
        self.assertEqual(world.state.dump("node")["orders"]["text"], "Sign in to Box")
        self.assertEqual(len(world.incidents()), 1)  # uma conta, um pedido, mesmo com três nós parados
        self.assertLess(len(world.code.jobs) - asked, 12)
        self.assertEqual(world.box.rows("orders"), [])
        world.sign_in("google-1", self.key("new"))
        world.minutes(2)
        self.assertEqual((len(world.box.rows("orders")), len(world.box.rows("plans")), world.incidents(), world.held()), (4, 1, {}, 0))

    def test_a_step_in_the_middle_does_not_need_the_account(self):
        world = World(self, self.NODES, secrets={"google-1": self.key("old"), "shop-1": self.key("x")})
        world.code.wrong = lambda job: {"kind": "sign_in"} if job["do"] == "write" else None
        world.send("shop", {"id": 1, "status": "paid"}, type="orders/create")
        world.minutes(2)
        self.assertEqual((world.held(), world.count()["rows"]), (0, 1))  # a linha está pronta, só não foi gravada


class Asked(unittest.TestCase):
    """Só vem o que este pipeline pediu, com as colunas que ele acrescentou, e o código recebe tudo que precisa para isso."""

    MANY = json.dumps({"racky": 1, "app": "many", "title": "Many", "logo": "many", "asks": {"every": "5m"}, "hosts": ["api.many.test"], "gives": {
        name: {"key": ["id"], "fields": {"id": {"type": "id", "needed": True}, "note": {"type": "text"}}} for name in ("one", "two", "three")}})
    CODE = "def fetch(ctx):\n    for name in ('one', 'two', 'three'):\n        yield {name: [{'id': name, 'note': ','.join(ctx.tables), 'deep': {'sku': 7}}]}\n"

    def test_only_the_tables_of_the_node(self):
        world = World(self, [source("many", start={"every": "5m"}, tables=["one", "three"]), box("things", "many", key=["id"])],
                      files={"connectors/many/connector.json": self.MANY, "connectors/many/connector.py": self.CODE})
        world.minutes()
        self.assertEqual([(row["id"], row["note"]) for row in world.box.rows("things")], [("one", "one,three"), ("three", "one,three")])
        self.assertEqual(world.count(), {"events": 2, "rows": 2})  # a outra não conta, não fica guardada e não custa

    def test_an_event_of_a_table_nobody_asked_for(self):
        world = World(self, [source("shop", tables=["orders"]), box("orders", "shop", key=["order_id"])])
        world.send("shop", {"id": 1, "email": "not an email"}, type="customers/update")
        world.send("shop", {"id": 2}, type="orders/create")
        world.minutes()
        self.assertEqual((len(world.box.rows("orders")), world.count()), (1, {"events": 2, "rows": 1, "ignored": 1}))
        self.assertEqual(world.incidents(), {})

    def test_the_columns_of_the_pipeline_win_over_those_of_the_connector(self):
        add = {"orders": {"sku": {"from": "extra.sku", "type": "id"}, "status": {"from": "state.name", "type": "text"}}}
        world = World(self, [source("shop", tables=["orders"], add=add), box("orders", "shop", key=["order_id"])])
        world.send("shop", {"id": 1, "status": "1", "state": {"name": "paid"}, "extra": {"sku": 7}, "note": "x"}, type="orders/create")
        world.minutes()
        self.assertEqual(world.box.rows("orders"), [{"order_id": "1", "status": "paid", "sku": "7", "note": "x"}])

    def test_what_the_code_receives(self):
        """Uma chave que o conector imprime também não chega ao log."""
        many = json.dumps({**json.loads(self.MANY), "auth": {"type": "key", "fields": [{"name": "api_key", "title": "API key", "secret": True}],
                                                             "headers": {"Authorization": "Bearer {api_key}"}}})
        world = World(self, [source("many", start={"every": "5m"}, tables=["one"], connection="many-1"),
                             source("kept", "sheet", start={"every": "5m"}, keep=True),
                             step("clean", "many"), box("things", "clean", key=["id"])], zone="America/Sao_Paulo",
                      files={"connectors/many/connector.json": many,
                             "connectors/many/connector.py": self.CODE.replace("    for", "    print(ctx.values, ctx._headers)\n    for")},
                      secrets={"many-1": auth.typed("key", "test", {"api_key": "a-very-secret-key"}, AT)})
        world.minutes()
        [fetch], [clean] = world.code.did("fetch", "many"), world.code.did("step", "clean")
        self.assertEqual((fetch["connection"], fetch["tables"], fetch["zone"], fetch["day"]), ("many-1", ["one"], "America/Sao_Paulo", "2033-05-18"))
        self.assertIn("a-very-secret-key", fetch["access"]["hide"])
        self.assertEqual((clean["zone"], clean["day"], list(clean["keep"])), ("America/Sao_Paulo", "2033-05-18", ["kept"]))
        self.assertEqual(len(world.box.rows("things")), 1)
        said = json.dumps(world.log(), ensure_ascii=False)
        self.assertIn("\u2022\u2022\u2022\u2022", said)
        self.assertNotIn("a-very-secret-key", said)


class Deliveries(unittest.TestCase):
    """Quem desiste é o motor, na oitava entrega; a fila só desiste na vigésima."""

    def world(self) -> World:
        world = World(self, ORDERS)
        world.rough = True
        world.send("shop", {"id": 1}, type="orders/create")
        return world

    def test_a_message_that_the_place_delivered_many_times_is_held_at_the_eighth(self):
        world = self.world()
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "rows" else None
        for _ in range(6):  # ninguém respondeu por ela: a função foi cortada antes de fazer qualquer coisa
            world.place.queue.receive(1, 1)
            world.clock.pass_time(2)
        world.settle()
        self.assertEqual((world.held(), len(world.place.queue.waiting)), (0, 1))  # a sétima
        world.clock.pass_time(3600)
        world.work()
        self.assertEqual((world.held(), world.place.queue.waiting, world.place.queue.lost), (1, [], []))
        world.code.wrong = lambda job: None
        world.minutes()
        world.engine.release(world.incidents()["Shop is not answering"]["id"])
        world.minutes()
        self.assertEqual((len(world.box.rows("orders")), world.incidents()), (1, {}))

    def test_a_place_that_is_down_for_a_day_does_not_lose_the_message(self):
        """O erro é do lugar, não dela: ela espera, e nem por isso acaba na fila morta."""
        world = self.world()
        real = world.state.put

        def down(part, key, data, **more):
            if part.startswith("seen:"):
                raise Unavailable("no answer")
            return real(part, key, data, **more)
        world.state.put = down
        world.settle(86400)
        self.assertEqual((len(world.place.queue.waiting), world.place.queue.lost), (1, []))
        world.state.put = real
        world.minutes(20)
        self.assertEqual(len(world.box.rows("orders")), 1)

    def test_waiting_for_another_one_is_not_a_failure(self):
        world = self.world()
        [message] = world.place.queue.receive(1, 60)
        engine = world.another()
        self.assertEqual(engine.desk.claim(engine.live.task(message), engine.desk.open(world.clock.at + 7200)), MINE)
        world.engine.work([message], world.clock.at + 60)
        self.assertEqual([one.deliveries for one in world.place.queue.waiting], [0])  # uma cópia nova, que não gastou nenhuma entrega


class Paused(unittest.TestCase):
    def test_pausing_never_loses_an_event(self):
        world = World(self, [*PEOPLE, box("alerts", "people", how="append")])
        world.fill([ANA])
        world.send("shop", {"id": 1, "email": "cid@x.com"})
        world.engine.pause(True)
        world.minutes(3)
        for id in range(2, 5):
            self.assertEqual(world.send("shop", {"id": id, "email": f"p{id}@x.com"}).status, 200)
        world.minutes(60 * 24)
        self.assertEqual((world.box.rows("people"), len(world.code.jobs), world.place.queue.waiting), ([], 0, []))
        world.engine.pause(False)
        world.minutes(3)
        self.assertEqual((len(world.box.rows("people")), len(world.box.rows("alerts")), world.count()["events"], world.held()), (5, 5, 5, 0))

    def test_pausing_for_some_time(self):
        world = World(self, SHEET)
        world.fill([ANA])
        world.state.put("meta", "paused", {"why": "cost", "at": world.clock.at, "until": world.clock.at + 600})
        world.minutes(9)
        self.assertEqual(world.box.rows("plans"), [])
        world.minutes(3)
        self.assertEqual(len(world.box.rows("plans")), 1)


if __name__ == "__main__":
    unittest.main()
