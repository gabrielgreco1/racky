"""A linha guardada: a última palavra de cada app sobre cada coluna, em qualquer ordem de chegada."""

from __future__ import annotations

import itertools
import json
import random
import threading
import unittest
from dataclasses import replace

from racky.engine.kit import Kit
from racky.engine.rows import Rows, Table, Word, changed, line, row_key, tell
from tests.memory_place import memory_place
from tests.test_engine_world import ORDERS, PEOPLE, World, box, source, step, without

KEY = ("id",)


def word(who: str, at: float, *, deleted: bool = False, **values) -> Word:
    """`who`: "shop", "shop.orders" ou "shop.orders:1001"."""
    origin, _, record = who.partition(":")
    source, _, table = origin.partition(".")
    return Word(source, table, at, {"id": "1", **values}, deleted=deleted, trace=f"{who}@{at}", record=record)


def shown(*words: Word) -> dict:
    doc: dict = {}
    for one in words:  # uma de cada vez, como chegam
        doc = tell(doc, [one], KEY)
    return doc


class LastWord(unittest.TestCase):
    def test_a_late_event_never_overwrites_newer_data(self):
        new, old = word("shop", 20, name="Ana Lima", city="Rio"), word("shop", 10, name="Ana", phone="1")
        doc = shown(new, old)
        self.assertEqual(doc["row"], {"id": "1", "name": "Ana Lima", "city": "Rio", "phone": "1"})  # coluna por coluna: o telefone só veio no velho
        self.assertEqual(doc["from"]["name"], ["shop", 20])
        self.assertEqual(doc["from"]["phone"], ["shop", 10])

    def test_what_did_not_come_does_not_change_and_none_erases_only_its_own(self):
        doc = shown(word("chat", 10, phone="1"), word("bank", 20, phone=None, name="Ana"), word("shop", 30, city="Rio"))
        self.assertEqual(doc["row"], {"id": "1", "phone": "1", "name": "Ana", "city": "Rio"})
        self.assertIsNone(tell(doc, [word("chat", 40, phone=None)], KEY)["row"]["phone"])

    def test_a_silenced_value_comes_back_when_the_newer_one_is_erased(self):
        doc = shown(word("shop", 10, city="Rio"), word("chat", 20, city="Recife"))
        self.assertEqual(doc["row"]["city"], "Recife")
        self.assertEqual(tell(doc, [word("chat", 30, city=None)], KEY)["row"]["city"], "Rio")

    def test_deleting_takes_only_what_that_app_said(self):
        doc = shown(word("shop", 10, name="Ana", total="9"), word("chat", 20, phone="1"), word("shop", 30, deleted=True))
        self.assertEqual((doc["row"], doc["deleted"]), ({"id": "1", "phone": "1", "name": None, "total": None}, False))  # o destino precisa esvaziar
        doc = tell(doc, [word("chat", 40, deleted=True)], KEY)
        self.assertEqual((line("1", {**doc, "v": 7})), {"k": "1", "v": 7, "row": {"id": "1"}, "deleted": True})
        self.assertTrue(tell(doc, [word("shop", 25, name="Ana")], KEY)["deleted"])  # um aviso atrasado não ressuscita
        doc = tell(doc, [word("shop", 50, name="Bia")], KEY)  # um novo, sim
        self.assertEqual((doc["row"], doc["deleted"]), ({"id": "1", "name": "Bia", "phone": None, "total": None}, False))

    def test_another_order_of_the_same_person_does_not_erase_what_the_first_said(self):
        doc = shown(word("shop.orders:1", 10, phone="1", total="5"), word("shop.orders:2", 20, phone=None, total="9"))
        self.assertEqual(doc["row"], {"id": "1", "phone": "1", "total": "9"})
        self.assertEqual(tell(doc, [word("shop.orders:2", 30, deleted=True)], KEY)["row"], {"id": "1", "phone": "1", "total": "5"})
        self.assertEqual(tell(doc, [word("shop.orders:1", 30, phone=None)], KEY)["row"], {"id": "1", "phone": None, "total": "9"})

    def test_a_person_with_a_thousand_orders_is_still_a_small_document(self):
        doc: dict = {}
        for number in range(1000):
            doc = tell(doc, [word(f"shop.orders:{number}", number, total=str(number), phone="1" if number == 7 else None, note=None),
                             word(f"shop.orders:x{number}", number, deleted=True)], KEY)
        self.assertEqual(doc["row"], {"id": "1", "total": "999", "phone": "1", "note": None})
        self.assertLess(len(json.dumps(doc)), 4000)

    def test_a_person_that_a_hundred_tables_know(self):
        """Trinta e cinco apps, cada um com três tabelas das mesmas trinta colunas: o que já foi dito passa de 300 KB, e a linha tem 1 KB."""
        place = memory_place()
        rows, table = Rows(Kit(place, place.clock)), Table("people", KEY, {})
        told = [word(f"app-{n}.table_{t}:{'record' * 3}-{r}", n * 100 + t * 10 + r, **{f"column_{c}": f"value {n} {t} {r}" for c in range(30)})
                for n in range(35) for t in range(3) for r in range(3)]
        random.Random(3).shuffle(told)
        for at in range(0, len(told), 15):
            rows.merge(table, "1", told[at:at + 15])
        [row] = place.state.dump("row:people").values()
        self.assertEqual(row["row"], {"id": "1", **{f"column_{c}": "value 34 2 2" for c in range(30)}})
        rows.merge(table, "1", [word(f"app-34.table_2:{'record' * 3}-2", 9999, deleted=True)])
        self.assertEqual(place.state.dump("row:people")["1"]["row"]["column_7"], "value 34 2 1")  # e ainda sabe o que a outra dizia

    def test_any_order_gives_the_same_row(self):
        """Contra um modelo que não guarda nada pela metade: olha todas as palavras de uma vez."""
        chance = random.Random(5)
        for _ in range(300):
            words = [word(chance.choice(("shop.customers", "shop.orders:1", "shop.orders:2", "chat", "sheet")), at, deleted=chance.random() < 0.15,
                          **{name: chance.choice((None, "x", "y", "z")) for name in chance.sample(("a", "b", "c"), chance.randint(1, 3))})
                     for at in chance.sample(range(100), 5)]
            expected = simple(words)
            for order in itertools.islice(itertools.permutations(words), chance.randint(0, 20), None, 23):
                doc = shown(*order)
                self.assertEqual(({k: v for k, v in doc["row"].items() if k != "id" and v is not None}, doc["deleted"]), expected, words)
                self.assertEqual(shown(*order, *order), doc)  # dizer tudo outra vez não muda nada

    def test_saying_the_same_thing_again_is_not_a_correction(self):
        doc = shown(word("shop", 10, phone="1", city="Rio"), word("chat", 20, phone="2"), word("shop", 30, phone="1", city="Recife"))
        self.assertEqual((doc["row"]["phone"], doc["row"]["city"], doc["from"]["phone"]), ("2", "Recife", ["chat", 20]))
        self.assertEqual(tell(doc, [word("shop", 40, phone="3")], KEY)["row"]["phone"], "3")  # agora mudou: é uma palavra nova
        back = shown(word("shop", 10, phone="1"), word("shop", 15, phone="9"), word("chat", 20, phone="2"), word("shop", 30, phone="1"))
        self.assertEqual(back["row"]["phone"], "1")  # disse outra coisa no meio: voltar atrás também é mudar

    def test_a_new_order_that_carries_the_old_phone_is_not_a_correction(self):
        doc = shown(word("shop.customers", 5, phone="1"), word("chat", 20, phone="2"),
                    *(word(f"shop.orders:{number}", 30 + number, phone="1", total=str(number)) for number in range(20)))
        self.assertEqual((doc["row"]["phone"], doc["row"]["total"]), ("2", "19"))
        self.assertEqual(tell(doc, [word("shop.orders:77", 90, phone="3")], KEY)["row"]["phone"], "3")
        self.assertEqual(shown(word("shop.customers", 5, phone="1"), *(word(f"shop.orders:{number}", 6 + number, phone="7") for number in range(4)), word("chat", 20, phone="2"),
                               *(word(f"shop.orders:{number}", 30 + number, phone="1") for number in range(4, 20)))["row"]["phone"], "1")  # a loja tinha mudado, e voltou

    def test_what_is_repeated_is_not_forgotten_nor_deleted_by_an_old_notice(self):
        doc = shown(word("shop.orders:1", 10, phone="1"), word("shop.orders:1", 30, phone="1"), word("shop.orders:1", 20, deleted=True))
        self.assertEqual((doc["row"]["phone"], doc["from"]["phone"]), ("1", ["shop", 30]))  # disse de novo depois de apagado: vale, desde aí
        self.assertTrue(tell(doc, [word("shop.orders:1", 30, deleted=True)], KEY)["deleted"])
        rows = [word("chat", 12, phone="2")]
        for turn in range(20):  # um cadastro que se repete todo dia, entre pedidos com outros telefones
            rows += [word("shop.people:1", 1 + turn * 10, phone="1"), word(f"shop.people:{turn + 2}", 13 + turn * 10, phone=str(turn + 20))]
        self.assertEqual(shown(*rows, word("chat", 500, phone="5"), word("shop.people:1", 501, phone="1"))["row"]["phone"], "5")

    def test_the_same_money_again_is_not_a_correction(self):
        words = [word("shop", 10, total="249.9"), word("bank", 20, total="200"), word("shop", 30, total="249.90")]
        self.assertEqual(tell({}, words, KEY, {"total": "decimal"})["row"]["total"], "200")
        self.assertEqual(tell({}, words, KEY, {"total": "text"})["row"]["total"], "249.90")

    def test_a_row_kept_by_the_version_before_goes_on(self):
        old = {"row": {"id": "1", "phone": "1"}, "v": 5, "deleted": False, "trace": {}, "gone": {}, "from": {"id": ["shop", 30], "phone": ["shop", 30]},
               "said": {"id": {"shop": 30, "chat": 20}, "phone": {"shop": 30, "chat": 20}}, "under": {"id": {"chat": "1"}, "phone": {"chat": "2"}}}
        self.assertEqual(tell(old, [word("chat", 25, phone="2")], KEY)["row"]["phone"], "1")  # a hora que ela tinha vale como está
        self.assertEqual(tell(old, [word("shop", 40, phone="1"), word("chat", 35, phone="3")], KEY)["row"]["phone"], "3")

    def test_the_same_money_written_differently_is_not_a_change(self):
        types = {"total": "decimal", "code": "text"}
        self.assertEqual(changed({"row": {"total": "249.9", "code": "1.0"}}, {"row": {"total": "249.90", "code": "1.00"}}, types), {"code"})


def simple(words: list[Word]) -> tuple[dict, bool]:
    gone: dict[str, float] = {}
    for one in words:
        if one.deleted:
            gone[one.who] = max(one.at, gone.get(one.who, -1))
    told: dict[str, dict[str, list[tuple[float, object]]]] = {}
    for one in sorted(words, key=lambda one: one.at):
        if not one.deleted and one.at > gone.get(one.who, -1):
            for name, value in one.values.items():
                told.setdefault(name, {}).setdefault(one.who, []).append((one.at, value))
    row = {name: newest(told[name]) for name in told.keys() - {"id"}}
    return {name: value for name, value in row.items() if value is not None}, bool(gone) and not told


def newest(told: dict[str, list[tuple[float, object]]]) -> object:
    """O valor que aparece numa coluna: {registro: [(hora, o que disse), ...em ordem]}. A última MUDANÇA de um app, e não a última vez que ele falou."""
    found, runs, best = [], {}, (-1, -1, "", None)
    for who, said in told.items():
        since = next(at for place, (at, _) in enumerate(said) if all(value == said[-1][1] for _, value in said[place:]))
        found.append((since, who, said[-1], max((at for at, _ in said if at < since), default=-1)))
    for since, who, (last, value), other in sorted(found, key=lambda one: one[:2]):  # desde quando este app diz isto, por qualquer registro dele
        app = who.partition(":")[0].partition(".")[0]
        start, before = runs.get(app, (since, None))
        start = start if value == before and other < start else since
        if value is not None:
            runs[app] = start, value
            best = max(best, (start, last, who, value))
    return best[3]


class Joined(unittest.TestCase):
    def test_two_rows_of_one_person_remember_since_when_each_thing_was_said(self):
        """Dobrar uma linha dentro da outra dá a mesma coisa que ter ouvido tudo na mesma linha."""
        chance = random.Random(8)
        for _ in range(200):
            place = memory_place()
            rows, table = Rows(Kit(place, place.clock)), Table("people", KEY, {})
            told = [word(chance.choice(("shop.orders:1", "shop.orders:2", "chat")), at, deleted=chance.random() < 0.1, phone=chance.choice((None, "x", "y")))
                    for at in chance.sample(range(100), 6)]
            other = [replace(one, values={**one.values, "id": "2"}) for one in told if one.who == "chat"]
            for id, words in (("1", [one for one in told if one.who != "chat"]), ("2", other)):
                for one in words:
                    rows.merge(table, id, [one])
            rows.join(table, "2", "1")
            doc, expected = place.state.dump("row:people")["1"], shown(*told)
            self.assertEqual({name: doc.get(name) for name in ("said", "heard", "gone")}, {name: expected.get(name) for name in ("said", "heard", "gone")}, told)
            self.assertEqual(doc["row"].get("phone"), expected["row"].get("phone"), told)


class Saved(unittest.TestCase):
    """`row:<destino>/<chave>`, com gente escrevendo ao mesmo tempo."""

    def setUp(self):
        self.place = memory_place()
        self.table = Table("people", KEY, {}, True)
        self.rows = Rows(Kit(self.place, self.place.clock))

    def test_nothing_new_is_not_written_again(self):
        first = self.rows.merge(self.table, "1", [word("shop", 10, name="Ana")])
        self.assertEqual(first["row"], {"id": "1", "name": "Ana"})
        self.assertIsNone(self.rows.merge(self.table, "1", [word("shop", 11, name="Ana")]))
        self.assertIsNone(self.rows.merge(self.table, "1", [word("shop", 5, name="Bia")]))
        again = self.rows.merge(self.table, "1", [word("shop", 10, name="Ana")], again=True)  # quem retoma um lote precisa da linha de volta
        self.assertEqual(again, first)

    def test_versions_only_go_up_even_when_the_pipeline_is_made_again(self):
        old = self.rows.merge(self.table, "1", [word("shop", 10, name="Ana")])["v"]
        self.assertGreater(self.rows.merge(self.table, "1", [word("shop", 11, name="Bia")])["v"], old)  # no mesmo instante
        self.place.state.all.clear()
        self.place.clock.pass_time(1)
        self.assertGreater(self.rows.merge(self.table, "1", [word("shop", 12, name="Caio")])["v"], old + 1)

    def test_eight_writers_at_the_same_time(self):
        places = [Rows(Kit(self.place, self.place.clock)) for _ in range(8)]
        start = threading.Barrier(8)

        def write(rows: Rows, number: int) -> None:
            start.wait()
            for turn in range(25):
                rows.merge(self.table, "1", [word(f"app{number}", turn, **{f"column{number}": turn, "shared": f"{turn:02d}.{number}"})])
        threads = [threading.Thread(target=write, args=(rows, number)) for number, rows in enumerate(places)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        doc = self.place.state.dump("row:people")["1"]
        self.assertEqual(doc["row"], {"id": "1", "shared": "24.7", **{f"column{number}": 24 for number in range(8)}})


class ThroughTheEngine(unittest.TestCase):
    def test_events_out_of_order(self):
        world = World(self, ORDERS)
        now = world.clock.at
        world.send("shop", {"id": 1, "status": "shipped"}, type="orders/updated", at=now - 10)
        world.settle()
        world.send("shop", {"id": 1, "status": "paid", "note": "gift"}, type="orders/create", at=now - 60)
        world.settle()
        self.assertEqual(world.box.rows("orders"), [{"order_id": "1", "status": "shipped", "note": "gift"}])

    def test_two_apps_do_not_erase_each_other(self):
        world = World(self, [source("shop"), source("shop-two", "shop"), box("orders", "shop", "shop-two", key=["order_id"])])
        world.send("shop", {"id": 1, "status": "paid", "note": None}, type="orders/create", at=world.clock.at - 5)
        world.send("shop-two", {"id": 1, "note": "gift"}, type="orders/create", at=world.clock.at - 9)
        world.settle()
        world.send("shop", {"id": 1, "status": "shipped", "note": None}, type="orders/updated", at=world.clock.at - 3)
        world.settle()
        self.assertEqual(world.box.rows("orders"), [{"order_id": "1", "status": "shipped", "note": "gift"}])

    def test_the_app_that_only_repeats_does_not_undo_a_correction(self):
        """A pessoa corrige o nome no chat, e a loja manda o cadastro de novo com o nome velho e outro total."""
        world = World(self, [source("shop"), source("chat"), step("match", "shop", "chat", match={"by": ["phone"], "into": "customer_id"}),
                             box("people", "match", key=["customer_id"])])
        phone = "+5511987654301"
        for app, body in (("shop", {"id": 1, "phone": phone, "name": "Ana", "total_spent": "1.00"}), ("chat", {"phone": phone, "name": "Ana Lima", "text": "fix it"}),
                              ("shop", {"id": 1, "phone": phone, "name": "Ana", "total_spent": "2.00"})):
            world.clock.pass_time(10)
            world.send(app, body)
            world.settle()
        self.assertEqual([(row["name"], row["total"]) for row in world.box.rows("people")], [("Ana Lima", "2.00")])

    def test_two_records_of_one_app_are_one_person_and_neither_erases_the_other(self):
        world = World(self, [source("shop"), step("match", "shop", match={"by": ["email"], "into": "customer_id"}), box("people", "match", key=["customer_id"])])
        world.send("shop", {"id": 1, "email": "ana@x.com", "phone": "+5511987654321", "name": "Ana"})
        world.settle(5)
        world.send("shop", {"id": 2, "email": "ana@x.com", "phone": None, "name": "Ana Lima"})
        world.settle(5)
        both = {"shop_id": "2", "email": "ana@x.com", "phone": "+5511987654321", "name": "Ana Lima"}
        self.assertEqual(without(world.box.rows("people"), "customer_id"), [both])
        world.send("shop", {"id": 2}, type="customers/delete")
        world.settle(5)
        self.assertEqual(without(world.box.rows("people"), "customer_id"), [{**both, "shop_id": "1", "name": "Ana"}])

    def test_a_deleted_order_leaves_the_table_and_a_late_event_does_not_bring_it_back(self):
        world = World(self, ORDERS)
        now = world.clock.at
        for id in (1, 2):
            world.send("shop", {"id": id, "status": "paid"}, type="orders/create", at=now - 60)
        world.settle()
        world.send("shop", {"id": 1}, type="orders/delete", at=now - 30)
        world.settle()
        world.send("shop", {"id": 1, "status": "late"}, type="orders/updated", at=now - 40)
        world.settle()
        self.assertEqual([row["order_id"] for row in world.box.rows("orders")], ["2"])
        world.send("shop", {"id": 1, "status": "back"}, type="orders/updated", at=now - 10)
        world.settle()
        self.assertEqual([row["status"] for row in world.box.rows("orders")], ["back", "paid"])

    def test_a_row_never_loses_a_column_another_app_wrote(self):
        """O destino trata como vazia a coluna que falta na linha: cada conjunto de colunas vai numa gravação."""
        world = World(self, PEOPLE)
        world.send("shop", {"id": 1, "email": "ana@x.com", "phone": "+5511987654321"})
        world.settle()
        world.send("chat", {"phone": "+5511987654321", "text": "hi"})
        world.send("shop", {"id": 2, "email": "bia@x.com", "name": "bia"})
        world.settle()
        self.assertEqual(without(world.box.rows("people"), "customer_id"), without([
            {"shop_id": "1", "email": "ana@x.com", "phone": "+5511987654321", "last_message": "hi"}, {"shop_id": "2", "email": "bia@x.com", "name": "Bia"}]))

    def test_a_row_key_can_be_two_columns(self):
        self.assertEqual(row_key(["7"]), "7")
        self.assertNotEqual(row_key(["a", "b"]), row_key(["ab", ""]))


if __name__ == "__main__":
    unittest.main()
