"""O app mudou o que manda: o motor nota, diz o que mudou e guarda o que veio torto para passar de novo depois do conserto."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from racky.engine.shape import similar
from tests.memory_place import Crash
from tests.test_engine_world import FILES, ORDERS, World, box, source, step

SHOP, SHEET = FILES["connectors/shop/connector.json"], FILES["connectors/sheet/connector.json"]


class AnAppThatChanged(unittest.TestCase):
    def order(self, world: World, id: int, **fields) -> None:
        world.send("shop", {"id": id, "status": "paid", **fields}, type="orders/create")
        world.settle(1)

    def waiting(self, world: World, incident: dict) -> list[str]:
        return sorted(doc.data["title"] for doc in world.engine.kit.state.list(f"held:{incident['id']}"))

    def usual(self) -> World:
        world = World(self, ORDERS)
        for id in range(30):
            self.order(world, id, amount="10.00", customer={"name": "Ana"})
        world.minutes()
        self.assertEqual(world.incidents(), {})
        return world

    def test_a_field_that_changed_its_name(self):
        world = self.usual()
        for id in range(30, 34):
            self.order(world, id, total_amount="20.00", shipped_at="2033-05-18")
        world.minutes()
        self.assertEqual(world.incidents(), {})  # quatro ainda pode ser acaso
        for id in range(34, 37):
            self.order(world, id, total_amount="20.00", shipped_at="2033-05-18")
            world.minutes()
        incident = world.incidents()["Shop stopped sending amount"]
        self.assertEqual((incident["kind"], incident["node"], incident["field"], incident["before"], incident["similar"]), (
            "shape", "shop", "amount", "10.00", [{"field": "total_amount", "value": "20.00"}]))
        self.assertEqual(self.waiting(world, incident), [f"Order {id}" for id in range(30, 37)])
        # Nada parou: os pedidos estão no banco, só sem o valor, e os que vieram tortos esperam o conserto.
        self.assertEqual((len(world.box.rows("orders")), world.count()["events"], incident["waiting"], world.held(), world.count()["held"]), (37, 37, 7, 7, 7))

        (world.folder / "connectors/shop/connector.json").write_text(SHOP.replace('"amount": {', '"amount": {"from": "amount|total_amount", '))
        world.restart()
        self.assertEqual(world.engine.release(incident["id"]), 7)
        world.minutes(2)
        self.assertEqual([row["amount"] for row in world.box.rows("orders")].count("20.00"), 7)
        self.assertEqual((world.incidents(), world.held(), world.count()), ({}, 0, {"events": 37, "rows": 37}))

    def test_a_field_that_cannot_be_read_any_more(self):
        world = self.usual()
        for id in range(30, 35):
            self.order(world, id, amount={"value": 20, "currency": "BRL"})
        world.minutes()
        [incident] = world.incidents().values()
        self.assertEqual((incident["title"], incident["waiting"]), ("amount from Shop cannot be read", 5))
        self.assertEqual({doc.data["why"] for doc in world.state.list(f"held:{incident['id']}")}, {"amount cannot be read"})

    def test_a_field_that_comes_and_goes_is_not_a_change(self):
        world = World(self, ORDERS)
        for id in range(60):
            self.order(world, id, **({"amount": "10.00"} if id % 10 else {}))
        for id in range(60, 70):
            self.order(world, id)
        world.minutes()
        self.assertEqual(world.incidents(), {})

    def test_the_field_came_back(self):
        """Seis pedidos ficaram sem o valor, e só o app manda: a pessoa precisa saber, mesmo com tudo de volta."""
        world = self.usual()
        world.send("shop", [{"id": id, "status": "paid", "amount": "1.00"} for id in range(1000, 1400)], type="orders/create")  # já vende há um tempo
        for id in range(30, 36):
            self.order(world, id)
        world.minutes()
        [incident] = world.incidents().values()
        self.assertFalse(incident["back"])
        self.order(world, 36, amount="5.00")
        world.minutes()
        [incident] = world.incidents().values()
        self.assertEqual((incident["title"], incident["waiting"], incident["back"]), ("Shop sends amount again", 6, True))
        for id in range(37, 42):  # e sumiu outra vez
            self.order(world, id)
        world.minutes()
        [incident] = world.incidents().values()
        self.assertEqual((incident["title"], incident["waiting"], incident["back"]), ("Shop stopped sending amount", 11, False))
        self.order(world, 42, amount="5.00")
        world.minutes()
        self.assertEqual(world.engine.discard(incident["id"]), 11)  # "ficam como estão": e a coluna continua sendo de sempre
        world.minutes(2)
        self.assertEqual((world.incidents(), world.count()["events"], world.held()), ({}, 44, 0))
        self.assertGreater(world.engine.kit.state.get("shape:shop", "orders").data["fields"]["amount"]["of"], 400)

    def test_three_names_changed_at_once(self):
        """Três avisos, e um conserto só."""
        world = World(self, ORDERS)
        for id in range(30):
            self.order(world, id, amount="10.00", note="gift")
        for id in range(30, 36):
            world.send("shop", {"id": id, "state": "paid", "value": "20.00", "remark": "gift"}, type="orders/create")
            world.settle(1)
        world.minutes()
        self.assertEqual({title: one["waiting"] for title, one in world.incidents().items()},
                         {f"Shop stopped sending {name}": 6 for name in ("amount", "note", "status")})
        gives = json.loads(SHOP)
        for name, new in (("amount", "value"), ("note", "remark"), ("status", "state")):
            gives["gives"]["orders"]["fields"][name]["from"] = f"{name}|{new}"
        (world.folder / "connectors/shop/connector.json").write_text(json.dumps(gives))
        world.restart()
        incident = world.incidents()["Shop stopped sending note"]
        world.engine.release(incident["id"])
        world.engine.again(incident["id"], {"shop"})
        world.minutes(3)
        self.assertEqual((world.incidents(), world.held(), world.count()), ({}, 0, {"events": 36, "rows": 36}))
        rows = [row for row in world.box.rows("orders") if int(row["order_id"]) >= 30]
        self.assertEqual({(row["status"], row["amount"], row["note"]) for row in rows}, {("paid", "20.00", "gift")})

    def test_all_of_them_counted_at_once(self):
        """Num lote só, e fora de ordem: quem conta segue a hora em que cada pedido chegou."""
        world = World(self, ORDERS)
        real, world.engine.books.fold = world.engine.books.fold, lambda now=False: None
        for id in range(36):
            self.order(world, id, **({"amount": "10.00"} if id < 30 else {}))
        self.assertEqual(world.state.dump("shape:shop"), {})
        world.engine.books.fold = real
        world.minutes()
        self.assertEqual({title: one["waiting"] for title, one in world.incidents().items()}, {"Shop stopped sending amount": 6})

    def test_new_code_that_was_not_a_repair(self):
        """O agente mexeu no conector por outro motivo, e de quebra leu o nome novo."""
        world = self.usual()
        for id in range(30, 36):
            self.order(world, id, value="20.00")
        world.minutes()
        (world.folder / "connectors/shop/connector.json").write_text(SHOP.replace('"amount": {', '"amount": {"from": "amount|value", '))
        world.restart()
        world.engine.again("", {"shop"})
        world.minutes(3)
        self.assertEqual([row["amount"] for row in world.box.rows("orders")].count("20.00"), 6)
        self.assertEqual((world.incidents(), world.held()), ({}, 0))

    def test_an_event_of_many_rows_is_one(self):
        """Cinco itens sem o valor no mesmo pedido são um pedido só."""
        world = self.usual()
        world.send("shop", [{"id": id, "status": "paid"} for id in range(30, 40)], type="orders/create")
        world.settle()
        world.minutes()
        self.assertEqual(world.incidents(), {})

    def test_the_same_order_many_times_is_one(self):
        world = self.usual()
        for status in ("new", "paid", "packed", "sent", "late", "delivered", "closed"):
            self.order(world, 30, status=status)
            world.minutes()
        self.assertEqual(world.incidents(), {})

    def test_a_step_that_did_not_answer_the_first_time(self):
        """Cada pedido foi lido duas vezes, e espera uma vez só. A segunda volta pode cair na mesma soma da primeira, ou em outra."""
        for together in (True, False):
            world = World(self, [source("shop", tables=["orders"]), step("slow", "shop"), box("orders", "slow", key=["order_id"])],
                          files={"steps.py": "def slow(row):\n    return row\n"})
            for id in range(30):
                self.order(world, id, amount="10.00")
            asked: list[int] = []
            world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "step" and not asked.append(1) and len(asked) % 2 else None
            real = world.engine.books.fold
            world.engine.books.fold = (lambda now=False: None) if together else real
            for id in range(30, 36):
                self.order(world, id)
                world.minutes(2)
            world.engine.books.fold = real
            world.minutes(3)
            [incident] = world.incidents().values()
            self.assertEqual((incident["waiting"], world.count()["held"], world.held(), len(world.box.rows("orders"))), (6, 6, 6, 36))

    def test_what_was_deleted_says_nothing(self):
        world = self.usual()
        for id in range(8):
            world.send("shop", {"id": id}, type="orders/delete")
            world.settle()
        world.minutes()
        self.assertEqual(world.incidents(), {})

    def test_when_it_began(self):
        """O conserto volta até aqui, e não até a hora em que deu para ter certeza."""
        world = self.usual()
        began = world.clock.at
        for id in range(30, 35):
            self.order(world, id)
            world.minutes(5)
        [incident] = world.incidents().values()
        self.assertEqual(incident["first"], began)

    def test_a_column_nobody_asks_for_any_more(self):
        """O conserto tirou a coluna do conector: não há mais o que esperar dela."""
        world = self.usual()
        for id in range(30, 36):
            self.order(world, id)
        world.minutes()
        [incident] = world.incidents().values()
        gives = json.loads(SHOP)
        del gives["gives"]["orders"]["fields"]["amount"]
        (world.folder / "connectors/shop/connector.json").write_text(json.dumps(gives))
        world.restart()
        self.assertEqual(world.engine.release(incident["id"]), 6)
        self.order(world, 36)
        world.minutes(2)
        self.assertEqual(world.incidents(), {})

    def test_a_row_that_waits_says_who_it_is(self):
        """Uma linha sem um valor que não pode faltar: a lista mostra o pedido, e não "Event"."""
        world = World(self, [source("sheet", start={"every": "5m"}), box("plans", "sheet", key=["email"])], files={
            "connectors/sheet/connector.json": SHEET.replace('"plan": {', '"plan": {"needed": true, ')})
        world.fill([{"email": "ana@x.com", "plan": "gold"}, {"email": "bia@x.com", "plan": None}, *({"email": f"p{n}@x.com"} for n in range(4))])
        world.minutes()
        titles = sorted(title for incident in world.incidents().values() for title in self.waiting(world, incident))
        self.assertEqual(titles, ["Row bia@x.com, Row p0@x.com, Row p1@x.com and 2 more"])


class AWholeListEveryTime(unittest.TestCase):
    """Uma planilha, ou a página de um site: cada busca traz tudo de novo."""

    def sheet(self, *lists: list[dict], every: int = 6) -> World:
        world = World(self, [source("sheet", start={"every": "5m"}), box("plans", "sheet", key=["email"])])
        for rows in lists:
            world.fill(rows)
            world.minutes(every)
        return world

    def people(self, first: int, many: int, **fields) -> list[dict]:
        return [{"email": f"p{id}@x.com", **{name: value(id) if callable(value) else value for name, value in fields.items()}} for id in range(first, first + many)]

    def test_all_of_them_lost_it(self):
        world = self.sheet(self.people(0, 40, plan="gold"), self.people(0, 40, level="gold"))
        [incident] = world.incidents().values()
        self.assertEqual((incident["title"], incident["text"], incident["waiting"], incident["similar"]), (
            "Sheet stopped sending plan", 'The column "plan" of rows is not being updated.', 0, [{"field": "level", "value": "gold"}]))
        self.assertEqual((len(world.box.rows("plans")), world.held()), (40, 0))
        world.fill(self.people(0, 40, plan="silver"))
        world.minutes(6)
        self.assertEqual(world.incidents(), {})  # voltou, e fechou sozinho

    def test_it_comes_empty(self):
        world = self.sheet(self.people(0, 40, plan="gold"), self.people(0, 40, plan=""))
        [incident] = world.incidents().values()
        self.assertEqual(incident["text"], 'It comes empty now, and empties the column "plan" of rows.')

    def test_most_of_the_same_list_had_it(self):
        """Seis de dez tinham: nunca foi 98%, mas a mesma lista perdeu todos de uma vez."""
        some = self.people(0, 10, plan=lambda id: "gold" if id < 6 else None)
        self.assertEqual(self.sheet(some).incidents(), {})
        self.assertEqual(list(self.sheet(some, self.people(0, 10)).incidents()), ["Sheet stopped sending plan"])

    def test_a_promotion_that_ended(self):
        some = self.people(0, 10, plan=lambda id: "gold" if id < 3 else None)
        self.assertEqual(self.sheet(some, self.people(0, 10)).incidents(), {})

    def test_the_newest_do_not_have_it_yet(self):
        self.assertEqual(self.sheet(self.people(0, 40, plan="gold"), [*self.people(0, 40, plan="gold"), *self.people(40, 30)]).incidents(), {})

    def test_the_list_of_each_day_starts_again(self):
        """De manhã a lista nova só tem o que ainda não aconteceu."""
        half = self.people(0, 40, plan=lambda id: "gold" if id % 2 else None)
        self.assertEqual(self.sheet(half, self.people(100, 8), self.people(100, 40)).incidents(), {})

    def test_the_list_of_each_day_lost_it(self):
        self.assertEqual(self.sheet(self.people(0, 40, plan="gold"), self.people(100, 8)).incidents(), {})  # oito é pouco para ter certeza
        self.assertEqual(list(self.sheet(self.people(0, 40, plan="gold"), self.people(100, 30)).incidents()), ["Sheet stopped sending plan"])

    def test_a_list_nobody_touches_does_not_add_up(self):
        """Três linhas com um telefone que não dá para ler são três, por mais vezes que a mesma lista venha."""
        world = self.sheet(self.people(0, 3, phone="ask her"), [*self.people(0, 3, phone="ask her", plan="gold")], every=30)
        self.assertEqual(world.incidents(), {})
        world.fill(self.people(0, 6, phone="ask her"))
        world.minutes(6)
        [incident] = world.incidents().values()
        self.assertEqual(incident["title"], "phone from Sheet cannot be read")


FEED = """
import json
from pathlib import Path

def fetch(ctx):
    pages, seen = json.loads(Path(ctx.config["sheet"]).read_text()), ctx.cursor or 0
    ctx.cursor = seen
    if seen:
        yield {"rows": pages[seen - 1][-1:]}  # o último de antes vem de novo, como em toda busca por data
    for number, page in enumerate(pages[seen:], seen + 1):
        ctx.cursor = number
        yield {"rows": page}
"""


class OnlyWhatChanged(unittest.TestCase):
    """Uma loja que só manda o que mudou desde a última busca."""

    def shop(self, history: list[dict], *readings: list[dict], every: int = 6) -> World:
        world = World(self, [source("sheet", start={"every": "5m"}), box("plans", "sheet", key=["email"])], files={"connectors/sheet/connector.py": FEED})
        self.all: list[list[dict]] = []
        for rows in (history, *readings):
            self.add(world, rows, every=every)
        return world

    def add(self, world: World, rows: list[dict], *, every: int = 6, says=lambda row: row) -> None:
        """Mais estes pedidos. `says`: como o app escreve hoje todos os que ele tem."""
        self.all.append(rows)
        world.fill([[says(row) for row in page] for page in self.all])
        world.minutes(every)

    def orders(self, first: int, many: int, plan: str | None = "gold") -> list[dict]:
        return [{"email": f"p{id}@x.com", **({"plan": plan} if plan else {})} for id in range(first, first + many)]

    def renamed(self, row: dict) -> dict:
        return {"tier" if name == "plan" else name: value for name, value in row.items()}

    def stopped(self) -> tuple[World, dict]:
        world = self.shop(self.orders(0, 5), *(self.orders(100 * day, 10) for day in range(1, 5)))
        self.add(world, self.orders(900, 10), says=self.renamed)
        self.assertEqual(world.incidents(), {})  # dez linhas podem ser de dois pedidos
        self.began = world.clock.at
        self.add(world, self.orders(910, 15), says=self.renamed)
        [incident] = world.incidents().values()
        return world, incident

    def test_the_history_does_not_teach_what_is_usual(self):
        """Quase todo pedido velho já saiu, e os oito mais novos ainda não."""
        history = [*self.orders(0, 2000), *self.orders(2000, 8, None)]
        self.assertEqual(self.shop(history).incidents(), {})
        self.assertEqual(self.shop(history, *(self.orders(3000 + 10 * day, 10, None) for day in range(6))).incidents(), {})

    def test_the_history_teaches_what_is_not(self):
        """Um cupom que uma promoção pôs em todo pedido durante uma semana."""
        history = self.orders(0, 2000, None)
        history[0]["plan"] = "gold"
        days = [*(self.orders(3000 + 10 * day, 10) for day in range(6)), *(self.orders(4000 + 10 * day, 10, None) for day in range(6))]
        self.assertEqual(self.shop(history, *days).incidents(), {})

    def test_it_was_there_every_day_and_stopped(self):
        _, incident = self.stopped()
        self.assertEqual((incident["title"], incident["waiting"], incident["before"], incident["similar"]), (
            "Sheet stopped sending plan", 0, "gold", [{"field": "tier", "value": "gold"}]))
        self.assertLess(incident["first"], self.began)  # desde a primeira vez que faltou

    def test_who_read_them_died(self):
        """O cursor já tinha andado: quem continua não recebe estas linhas de novo, e ainda assim elas contam."""
        world = self.shop(self.orders(0, 5), *(self.orders(100 * day, 10) for day in range(1, 5)))
        with mock.patch.object(world.engine.desk, "close", side_effect=Crash("poll")), self.assertRaises(Crash):
            self.add(world, self.orders(900, 25), says=self.renamed)
        world.restart()
        world.minutes(20)
        self.assertEqual({one["title"]: one["similar"] for one in world.incidents().values()}, {"Sheet stopped sending plan": [{"field": "tier", "value": "gold"}]})
        self.assertEqual(len(world.box.rows("plans")), 70)

    def test_the_app_is_read_again_after_the_fix(self):
        """Nada ficou segurado: o que veio sem a coluna é pedido de novo, desde antes de ela sumir."""
        world, incident = self.stopped()
        without = [row["email"] for row in world.box.rows("plans") if row.get("plan") is None]
        self.assertEqual(len(without), 25)
        (world.folder / "connectors/sheet/connector.json").write_text(SHEET.replace('"plan": {', '"plan": {"from": "plan|tier", '))
        world.restart()
        world.engine.release(incident["id"])
        world.engine.again(incident["id"], {"sheet"})
        world.minutes(2)
        self.assertEqual([row for row in world.box.rows("plans") if row.get("plan") is None], [])
        self.assertEqual((world.incidents(), world.held()), ({}, 0))
        self.assertNotIn("first", world.state.dump("cursor")["sheet"])  # a releitura chegou ao fim, e o que vier agora é de hoje

    def test_it_comes_back_by_itself(self):
        """O app parou por umas horas e voltou: o que veio sem a coluna é pedido de novo, sem ninguém pedir."""
        world, _ = self.stopped()
        self.assertEqual(len([row for row in world.box.rows("plans") if row.get("plan") is None]), 25)
        self.add(world, self.orders(950, 3))
        world.minutes(6)
        self.assertEqual([row for row in world.box.rows("plans") if row.get("plan") is None], [])
        self.assertEqual((world.incidents(), world.held()), ({}, 0))
        self.assertIn("Sheet sends plan again", [line["text"] for line in world.log()])
        asked = world.state.dump("cursor")["sheet"]
        world.minutes(6)
        self.assertEqual(world.state.dump("cursor")["sheet"]["cursor"], asked["cursor"])  # uma vez só

    def test_the_last_one_comes_again_and_again(self):
        """À noite nada muda, e a busca traz sempre o último pedido. Ele não tem o valor, e é um só."""
        days = [self.orders(100 * day, 10) for day in range(1, 5)]
        self.assertEqual(self.shop(self.orders(0, 5), *days, self.orders(900, 1, None), every=90).incidents(), {})

    def test_the_last_one_does_not_make_it_usual(self):
        """O mesmo, ao contrário: quem repete tem o valor, e quase nenhum outro tem."""
        world = self.shop(self.orders(0, 5, None), self.orders(100, 10, None), self.orders(200, 1), every=300)
        for day in range(3, 9):
            self.add(world, self.orders(100 * day, 10, None))
        self.assertEqual(world.incidents(), {})


class InRuns(unittest.TestCase):
    """Com horário: não há aviso segurado, e a corrida chega ao fim sem a coluna."""

    ROWS = [{"email": f"p{id}@x.com", "plan": "gold"} for id in range(40)]
    FIXED = {"connectors/sheet/connector.json": SHEET.replace('"plan": {', '"plan": {"from": "plan|tier", ')}

    def renamed(self, rows: list[dict]) -> list[dict]:
        return [{"email": row["email"], "tier": row["plan"]} for row in rows]

    def fix(self, world: World) -> None:
        [(incident, app)] = [(one["id"], one["node"]) for one in world.incidents().values()]
        for path, text in self.FIXED.items():
            (world.folder / path).write_text(text)
        world.restart()
        world.engine.release(incident)
        world.engine.again(incident, {app})
        world.minutes(3)
        self.assertEqual((world.incidents(), world.held()), ({}, 0))

    def test_the_whole_list(self):
        world = World(self, [source("sheet", start={}), box("plans", "sheet", key=["email"])], mode="runs", schedule={"every": "1h"})
        world.fill(self.ROWS)
        world.minutes(61)
        world.fill(self.renamed(self.ROWS))
        world.minutes(60)
        self.assertEqual(list(world.incidents()), ["Sheet stopped sending plan"])
        self.assertEqual({row["plan"] for row in world.box.rows("plans")}, {"gold"})  # a coluna fica como estava
        ran = len(world.state.dump("run"))
        self.fix(world)
        self.assertEqual([run["why"] for run in world.state.dump("run").values()][0], "again")  # sem esperar o próximo horário
        self.assertEqual(len(world.state.dump("run")), ran + 1)

    def test_only_what_changed(self):
        """O que veio sem a coluna é pedido de novo, e só isso."""
        world = World(self, [source("sheet", start={}), box("plans", "sheet", key=["email"])], mode="runs", schedule={"every": "1h"},
                      files={"connectors/sheet/connector.py": FEED})
        pages = [self.ROWS[:5], self.ROWS[5:40]]
        for many in (1, 2):
            world.fill(pages[:many])
            world.minutes(61)
        new = [[{"email": f"q{page}.{id}@x.com", "plan": "gold"} for id in range(15)] for page in range(2)]
        for many in (1, 2):
            world.fill([self.renamed(page) for page in [*pages, *new[:many]]])
            world.minutes(60)
        self.assertEqual(sum(row.get("plan") is None for row in world.box.rows("plans")), 30)
        self.assertEqual(list(world.incidents()), ["Sheet stopped sending plan"])
        self.fix(world)
        self.assertEqual([row for row in world.box.rows("plans") if row.get("plan") is None], [])
        last = next(iter(world.state.dump("run").values()))
        self.assertEqual((last["why"], last["nodes"]["sheet"]["rows"]), ("again", 31))  # as duas corridas tortas, e a linha que sempre se repete

    def test_it_comes_back_by_itself(self):
        """Dois dias sem a coluna, e no terceiro o app voltou a mandá-la: os três são lidos de novo. Também se a primeira corrida só foi contada depois da
        segunda, porque quem a fez morreu no fim."""
        for late in (False, True):
            world = World(self, [source("sheet", start={}), box("plans", "sheet", key=["email"])], mode="runs", schedule={"every": "1h"},
                          files={"connectors/sheet/connector.py": FEED})
            pages, note, last = [self.ROWS[:5], self.ROWS[5:40]], world.engine.desk.note, []
            for many in (1, 2):
                world.fill(pages[:many])
                world.minutes(61)
            new = [[{"email": f"q{page}.{id}@x.com", "plan": "gold"} for id in range(15)] for page in range(3)]
            for many in (1, 2):
                if late:
                    world.engine.desk.note = lambda tally, once="": note(tally, once=once) if last or not tally["shape"] else last.append((tally, once))
                world.fill([self.renamed(page) for page in [*pages, *new[:many]]])
                world.minutes(60)
            for tally, once in last:
                note(tally, once=once)
            world.engine.books.settle()
            self.assertEqual(list(world.incidents()), ["Sheet stopped sending plan"])
            world.fill([*pages, *new])
            world.minutes(62)
            self.assertEqual([row for row in world.box.rows("plans") if row.get("plan") is None], [])
            self.assertEqual((world.incidents(), [run["why"] for run in world.state.dump("run").values()].count("again")), ({}, 1))

    def test_a_table_that_only_grows(self):
        """Perguntar de novo repetiria as linhas: o conserto vale daqui para a frente."""
        world = World(self, [source("sheet", start={}), box("log", "sheet", how="append")], mode="runs", schedule={"every": "1h"})
        world.fill(self.ROWS)
        world.minutes(61)
        world.fill(self.renamed(self.ROWS))
        world.minutes(60)
        ran, rows = len(world.state.dump("run")), len(world.box.rows("log"))
        [incident] = world.incidents().values()
        world.engine.again(incident["id"], {"sheet"})
        world.minutes(3)
        self.assertEqual((len(world.state.dump("run")), len(world.box.rows("log"))), (ran, rows))

    def test_what_arrives_on_its_own(self):
        """Um aviso que abre uma corrida: ele passa, fica anotado, e depois do conserto abre outra. O último ainda nem tinha passado quando o conserto entra."""
        world = World(self, [source("shop"), box("orders", "shop", key=["order_id"]), box("log", "shop", how="append")], mode="runs")
        for id in range(36):
            world.send("shop", {"id": id, "status": "paid", **({"amount": "10.00"} if id < 30 else {"tier": "20.00"})}, type="orders/create")
            world.minutes(2)
        [incident] = world.incidents().values()
        self.assertEqual((incident["title"], incident["waiting"]), ("Shop stopped sending amount", 6))
        world.send("shop", {"id": 36, "status": "paid", "tier": "20.00"}, type="orders/create")
        world.settle()
        self.assertEqual((len(world.state.dump("inbox:shop")), world.held()), (1, 7))
        (world.folder / "connectors/shop/connector.json").write_text(SHOP.replace('"amount": {', '"amount": {"from": "amount|tier", '))
        world.restart()
        self.assertEqual(world.engine.release(incident["id"]), 7)
        world.engine.again(incident["id"], {"shop"})
        world.minutes(4)
        self.assertEqual([row["amount"] for row in world.box.rows("orders")].count("20.00"), 7)
        self.assertEqual((world.incidents(), world.held()), ({}, 0))
        self.assertEqual(sorted(int(row["order_id"]) for row in world.box.rows("log")), [*range(37)])  # o que já foi acrescentado não vai de novo


class WhatThePersonSays(unittest.TestCase):
    def test_it_may_be_empty(self):
        """Uma lista: nada ficou segurado, e mesmo assim dá para dizer que é assim mesmo."""
        world = World(self, [source("sheet", start={"every": "5m"}), box("plans", "sheet", key=["email"])])
        rows = [{"email": f"p{id}@x.com", "plan": "gold"} for id in range(40)]
        world.fill(rows)
        world.minutes(6)
        world.fill([{"email": row["email"]} for row in rows])
        world.minutes(6)
        [incident] = world.incidents().values()
        self.assertEqual(world.engine.discard(incident["id"], by="The person"), 0)
        world.minutes()
        self.assertEqual(world.incidents(), {})
        world.fill([{"email": row["email"], "phone": "+55 11 98765-4321"} for row in rows])
        world.minutes(6)
        self.assertEqual(world.incidents(), {})  # não pergunta outra vez
        self.assertIn("The person said it is fine: Sheet stopped sending plan", [line["text"] for line in world.log()])

    def test_the_orders_that_passed_without_it(self):
        world = World(self, ORDERS)
        for id in range(36):
            world.send("shop", {"id": id, "status": "paid", **({"amount": "10.00"} if id < 30 else {})}, type="orders/create")
            world.settle(1)
        world.minutes()
        [incident] = world.incidents().values()
        self.assertEqual(world.engine.discard(incident["id"]), 6)
        world.minutes()
        self.assertEqual((world.incidents(), world.held(), len(world.box.rows("orders"))), ({}, 0, 36))
        for id in range(36, 50):
            world.send("shop", {"id": id, "status": "paid"}, type="orders/create")
            world.settle(1)
        world.minutes()
        self.assertEqual(world.incidents(), {})


class Similar(unittest.TestCase):
    def test_only_what_looks_like_it(self):
        new = {"order.total": "19.90", "total_price_v2": "20.00", "note": "total price", "id": "x", "paid": True, "customer.email": "ana@x.com"}
        self.assertEqual([one["field"] for one in similar("total_price", "10.00", new)], ["total_price_v2", "order.total"])
        self.assertEqual([one["field"] for one in similar("contact_email", "bia@x.com", new)], ["customer.email"])
        self.assertEqual(similar("status", "paid", new), [])
        self.assertEqual([one["field"] for one in similar("status", "total price", new)], ["note"])


if __name__ == "__main__":
    unittest.main()
