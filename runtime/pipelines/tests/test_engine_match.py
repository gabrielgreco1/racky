"""A mesma pessoa, uma linha: quem tem o mesmo e-mail ou o mesmo telefone ganha o mesmo id, até com oito processos ao mesmo tempo."""

from __future__ import annotations

import collections
import dataclasses
import itertools
import multiprocessing
import random
import time
import unittest
from multiprocessing.managers import BaseManager

from racky.engine.kit import Kit
from racky.engine.match import Match
from racky.engine.rows import Rows, Table, Word, row_key
from racky.ports import ABSENT, ANY
from tests.memory_place import MemoryState, memory_place
from tests.test_engine_world import PEOPLE, World, box, check, source, step, without

BY = ["email", "phone"]
TABLE = Table("people", ("customer_id",), {}, False)


class Remote(BaseManager):
    """O State de mentira num processo, para os outros usarem pela rede local."""


class Served(MemoryState):
    def put(self, part, key, data, *, expect="ANY", ttl=None):
        return super().put(part, key, data, expect={"ANY": ANY, "ABSENT": ABSENT}.get(expect, expect), ttl=ttl)


class Far:
    """O lado de cá: as marcas ANY e ABSENT não sobrevivem à viagem, o nome delas sim."""

    def __init__(self, state):
        self._state = state

    def get(self, part, key):
        return self._state.get(part, key)

    def put(self, part, key, data, *, expect=ANY, ttl=None):
        return self._state.put(part, key, data, expect=repr(expect) if expect in (ANY, ABSENT) else expect, ttl=ttl)


def take(kit: Kit, rows: list[tuple[str, float, dict]], batch: int = 5) -> list[dict]:
    """O que o motor faz com cada lote: acha a pessoa, junta a linha e só então dá as junções por prontas."""
    lines = []
    for at in range(0, len(rows), batch):
        match = Match(kit, "match", BY, [TABLE])
        for app, when, row in rows[at:at + batch]:
            person = match.person(row)
            made = Rows(kit).merge(TABLE, row_key([person]), [Word(app, "", when, {**row, "customer_id": person})], again=True)
            lines += [made] if made else []
        lines += match.lines["people"]
        match.close()
    return lines


def far_away(address, key: bytes, rows: list[tuple[str, float, dict]], answers) -> None:
    Remote.register("state")
    remote = Remote(address, authkey=key)
    remote.connect()
    answers.put(take(Kit(dataclasses.replace(memory_place(), state=Far(remote.state())), time.time), rows))


def told(people: int, many: int, chance: random.Random) -> list[tuple[str, float, dict]]:
    """Linhas de pessoas que têm dois e-mails e dois telefones. As três primeiras de cada uma ligam os quatro."""
    rows = []
    for person in range(people):
        emails, phones = [f"{person}.{n}@x.com" for n in "ab"], [f"+{person}{n}" for n in "12"]
        links = [(emails[0], phones[0]), (phones[0], emails[1]), (emails[1], phones[1])]
        rows += [{name: mark for mark in pair for name in BY if (name == "email") == ("@" in mark)} for pair in links]
        rows += [{name: chance.choice(marks)} for name, marks in chance.choices((("email", emails), ("phone", phones)), k=many)]
    chance.shuffle(rows)
    return [(f"app{n % 3}", float(n), {**row, "about": row.get("email", row.get("phone"))[:1].strip("+") or "0", f"n{n}": n}) for n, row in enumerate(rows)]


class Test(unittest.TestCase):
    def one_row_each(self, people: int, rows: list, lines: list[dict], state: dict[str, dict]) -> None:
        """Só o que foi mandado gravar, na ordem das versões: é o que está no destino."""
        newest: dict[str, dict] = {}
        for line in lines:
            if line["v"] >= newest.get(line["k"], line)["v"]:
                newest[line["k"]] = line
        table = [line["row"] for line in newest.values() if not line.get("deleted")]
        self.assertEqual(len(table), people)
        self.assertEqual(table, [state[row["customer_id"]]["row"] for row in table])
        columns = collections.Counter(name for row in table for name in row if name[0] == "n")
        self.assertEqual(columns, collections.Counter(f"n{n}" for n in range(len(rows))))  # nada do que foi dito se perdeu, nem apareceu em dois

    def test_two_people_become_one(self):
        place = memory_place()
        rows = [("shop", 1.0, {"email": "ana@x.com", "name": "Ana"}), ("chat", 2.0, {"phone": "1", "name": "Aninha"}), ("shop", 3.0, {"email": "ana@x.com", "phone": "1"})]
        kit = Kit(place, place.clock)
        take(kit, rows[:1])
        place.clock.pass_time(1)
        take(kit, rows[1:2])
        oldest = place.state.dump("match:match")["email:ana@x.com"]["id"]
        lines = take(kit, rows[2:])
        self.assertEqual([(line["row"]["customer_id"] == oldest, line.get("deleted", False)) for line in lines], [(True, False), (True, False), (False, True)])
        self.assertEqual(lines[1]["row"], {"customer_id": oldest, "email": "ana@x.com", "phone": "1", "name": "Aninha"})  # o mais novo de cada coluna

    def test_any_order_gives_one_row_for_each_person(self):
        for seed in range(25):
            place, rows = memory_place(), told(2, 3, random.Random(seed))
            lines = take(Kit(place, place.clock), rows, batch=1 + seed % 4)
            self.one_row_each(2, rows, lines, place.state.dump("row:people"))

    def test_eight_processes_at_the_same_time(self):
        rows = told(5, 25, random.Random(8))
        local = memory_place()
        state, key = Served(local.clock, local.faults), b"test"
        Remote.register("state", callable=lambda: state)
        server = Remote(("127.0.0.1", 0), authkey=key).get_server()
        spawn = multiprocessing.get_context("spawn")
        answers = spawn.Queue()
        workers = [spawn.Process(target=far_away, args=(server.address, key, rows[n::8], answers), daemon=True) for n in range(8)]
        for worker in workers:
            worker.start()
        with self.assertRaises(SystemExit):  # o servidor termina assim quando alguém pede
            serve_until(server, workers)
        lines = list(itertools.chain.from_iterable(answers.get(timeout=5) for _ in workers))
        answers.close()
        self.assertEqual([worker.exitcode for worker in workers], [0] * 8)
        self.one_row_each(5, rows, lines, state.dump("row:people"))


class ThroughTheEngine(unittest.TestCase):
    def people(self, world: World) -> list[dict]:
        return without(world.box.rows("people"), "customer_id")

    def test_an_app_that_only_knows_the_number_of_the_customer(self):
        """O cliente trocou de e-mail, e depois foi apagado: os dois avisos têm que achar a mesma pessoa."""
        world = World(self, PEOPLE)
        world.send("shop", {"id": 5, "email": "ana@x.com", "name": "ana"})
        world.settle()
        world.send("shop", {"id": 5, "email": "ana@new.com"})
        world.settle()
        self.assertEqual(self.people(world), [{"shop_id": "5", "email": "ana@new.com", "name": "Ana"}])
        world.send("shop", {"id": 5}, type="customers/delete")
        world.settle()
        self.assertEqual(self.people(world), [])

    def test_a_deleted_customer_nobody_knew(self):
        """O app apagou alguém de antes deste pipeline existir: não há o que apagar, nem o que consertar."""
        world = World(self, PEOPLE)
        world.send("shop", {"id": 5}, type="customers/delete")
        world.minutes()
        self.assertEqual((world.held(), world.incidents(), self.people(world)), (0, {}, []))
        world.send("shop", {"id": 5, "email": "ana@x.com"}, at=world.clock.at - 300)  # de antes de apagar, e só chegou agora
        world.minutes()
        self.assertEqual(self.people(world), [])

    def test_a_row_nobody_can_be_told_from_waits(self):
        world = World(self, PEOPLE)
        world.send("shop", {"id": 5, "name": "ana"}, id="e5")
        world.send("shop", {"id": 6, "email": "bia@x.com"}, id="e6")
        world.minutes()
        self.assertEqual(self.people(world), [{"shop_id": "6", "email": "bia@x.com"}])
        incident = world.incidents()["Match: no email or phone"]
        self.assertEqual((incident["waiting"], incident["text"]), (1, "There is no email or phone to tell who this is."))

    def test_two_tables_of_people(self):
        """A junção vale para todo destino que tem uma linha por pessoa."""
        world = World(self, [source("shop"), source("chat"), step("match", "shop", "chat", match={"by": BY, "into": "customer_id"}),
                             box("people", "match", key=["customer_id"]), check("good", "match", rules=[{"rule": "present", "field": "phone"}]),
                             box("phones", "good", key=["customer_id"])])
        world.send("shop", {"id": 1, "email": "ana@x.com", "phone": "+5511987654321"})
        world.send("chat", {"phone": "+5511912345678", "text": "hi"})
        world.settle()
        world.send("shop", {"id": 1, "email": "ana@x.com", "phone": "+5511912345678"})
        world.settle()
        for table in ("people", "phones"):
            self.assertEqual(without(world.box.rows(table), "customer_id"), [
                {"shop_id": "1", "email": "ana@x.com", "phone": "+5511912345678", "last_message": "hi"}])


def serve_until(server, workers) -> None:
    """Atende até o último processo sair."""
    import threading

    def wait() -> None:
        for worker in workers:
            worker.join(30)
        server.stop_event.set()
    threading.Thread(target=wait, daemon=True).start()
    server.serve_forever()


if __name__ == "__main__":
    unittest.main()
