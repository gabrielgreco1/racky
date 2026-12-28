"""O caos: um pipeline inteiro com o processo morrendo, a rede falhando e a fila repetindo e trocando a ordem, a qualquer momento.

`Truth` só sabe o que foi mandado, e calcula de uma vez o que tem de estar no fim. Nenhuma queda pode mudar nada: nem uma linha, nem um aviso, nem
um número da tela.

    RACKY_SEEDS=500 python3 -m unittest tests.test_engine_chaos     # muito mais acasos que os de todo dia
    RACKY_SEED=1234 python3 -m unittest tests.test_engine_chaos     # só este, para olhar de perto
"""

from __future__ import annotations

import collections
import contextlib
import datetime as dt
import itertools
import json
import os
import random
import unittest
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any
from unittest import mock

from racky.engine import swap
from racky.places import package
from racky.ports import PlaceError
from tests.memory_place import Crash
from tests.test_engine_shape import FEED, SHEET, SHOP
from tests.test_engine_keep import BOTH, STEPS
from tests.test_engine_rows import newest
from tests.test_engine_world import World, box, check, source, step, without

STEP = '''
def clean(row):
    if row.get("name") == "boom":
        raise ValueError("this name breaks the step")
    return {**row, "name": row["name"].strip().title()} if row.get("name") else row
'''
RULE = {"rule": "matches", "field": "name", "pattern": "(?!Test).*", "or_empty": True, "title": "a real name"}
NODES = [
    source("shop"), source("chat"), source("sheet", start={"every": "5m"}), step("clean", "shop", "chat", "sheet"),
    step("match", "clean", match={"by": ["email", "phone"], "into": "customer_id"}), check("real", "match", title="Real people", rules=[RULE]),
    box("people", "real", key=["customer_id"]), box("alerts", "people", how="append", when=[{"rule": "one_of", "field": "plan", "values": ["gold"]}])]
TEST = "Real people: not a real name"
KINDS = ("crash", "crash_after", "fail", "lost")
SEEDS = [int(os.environ["RACKY_SEED"])] if "RACKY_SEED" in os.environ else range(int(os.environ.get("RACKY_SEEDS", 25)))


def read(world: World, filled: float) -> bool:
    """A planilha já foi lida como está desde `filled`?"""
    return world.state.dump("cursor").get("sheet", {}).get("at", 0) > filled


def email(person: int) -> str:
    return f"p{person}@x.com"


def phone(person: int) -> str:
    return f"+55119876543{person:02}"


@dataclass
class Said:
    """O que um registro de um app disse, já como deve ficar depois da limpeza."""

    record: str
    at: float
    values: dict[str, Any]
    deleted: bool = False
    event: str = ""

    def covers(self, old: Said) -> bool:
        """Diz tudo que a outra dizia, e é mais nova?"""
        return self is not old and self.record == old.record and self.at >= old.at and (self.deleted or old.values.keys() <= self.values.keys())


@dataclass
class Truth:
    """O que foi mandado, e o que tem de sair disso."""

    good: list[Said] = field(default_factory=list)
    refused: list[Said] = field(default_factory=list)  # pela conferência: junta pessoas, e só chega à tabela depois do conserto
    broken: list[Said] = field(default_factory=list)   # no passo: nem as pessoas se juntam antes do conserto
    counts: collections.Counter[str] = field(default_factory=collections.Counter)
    incidents: collections.Counter[str] = field(default_factory=collections.Counter)
    left: set[str] = field(default_factory=set)  # os recusados que saíram da espera sem passar, por uma versão melhor: a tabela nunca os ouviu

    def hold(self, title: str) -> None:
        self.incidents[title] += 1
        self.counts["held"] += 1

    def replaced(self) -> tuple[set[str], set[str]]:
        """Dos avisos que a conferência recusou, os que têm de sair da espera porque o app mandou versão melhor, e os que podem sair. Entre um e outro fica
        a versão boa do MEIO: quem chega depois dela só olha a mais nova de todas, e na dúvida espera."""
        sure, maybe = set(), set()
        for old in self.refused:
            newest = max((one for one in (*self.good, *self.refused, *self.broken) if one.record == old.record), key=lambda one: one.at)
            if newest not in self.broken and newest.covers(old):
                sure.add(old.event)
            if any(one.covers(old) for one in (*self.good, *self.refused)):
                maybe.add(old.event)
        return sure, maybe

    def people(self, *, repaired: bool = False) -> list[dict[str, Any]]:
        """A tabela, sem o id. Quem tem o mesmo e-mail ou telefone é a mesma pessoa, mesmo que a ligação só apareça depois."""
        matched = [*self.good, *self.refused, *(self.broken if repaired else ())]
        groups: list[set[str]] = []
        for one in matched:
            mine = {value for name in ("email", "phone") if (value := one.values.get(name))} | {one.record}
            for other in [group for group in groups if group & mine]:
                groups.remove(other)
                mine |= other
            groups.append(mine)
        gone: dict[str, float] = {}
        for one in matched:
            if one.deleted:
                gone[one.record] = max(one.at, gone.get(one.record, 0))
        rows = []
        for group in groups:
            told: dict[str, dict[str, list[tuple[float, Any]]]] = collections.defaultdict(lambda: collections.defaultdict(list))
            for one in sorted(matched if repaired else self.good, key=lambda one: one.at):
                if one.record in group and not one.deleted and one.at > gone.get(one.record, 0) and one.event not in self.left:
                    for name, value in one.values.items():
                        told[name][one.record].append((one.at, value))
            if told:
                rows.append({name: value for name, words in told.items() if (value := newest(words)) is not None})
        return without(rows)

    def alerts(self) -> list[str]:
        """Um para cada pessoa que passou a ter o plano, e nunca outro porque o telefone dela mudou ou porque ela virou uma pessoa só com outra."""
        return sorted({one.values["email"] for one in self.good if one.values.get("plan") == "gold"})


@contextlib.contextmanager
def fate(seed: int) -> Iterator[random.Random]:
    """A mesma semente conta sempre a mesma história: dela sai também o que o motor sorteia e o tempo que ele acha que levou."""
    chance, ticks = random.Random(seed), itertools.count()
    with (mock.patch.multiple("secrets", token_hex=lambda size: chance.randbytes(size).hex(), choice=chance.choice),
          mock.patch("time.monotonic", lambda: next(ticks) * 0.05)):
        yield chance


class Life:
    """Leva o mundo para a frente: quem morre renasce com tudo que estava guardado, e o relógio anda. `every`: de quantos em quantos segundos o
    lugar chama o relógio do motor; se ele morre, é chamado de novo."""

    def __init__(self, world: World, plan: Callable[[int, str, int], str | None] | None = None, every: int = 60):
        self.world, self.plan, self.every, self.deaths, self.tick = world, plan, every, 0, 0.0
        self.events: dict[str, dict[str, Any]] = {}  # os avisos que o app mandou, pelo id
        world.faults.plan = plan

    def do(self, what: Callable[[], Any]) -> Any:
        try:
            return what()
        except Crash:
            self.deaths += 1
            self.world.restart()
            self.world.faults.plan = self.plan
        except PlaceError:
            pass  # o lugar chama de novo daqui a pouco

    def post(self, truth: Truth, source: str, id: str, **event: Any) -> None:
        """O app manda até ouvir 200, então a mesma coisa pode entrar mais de uma vez."""
        queue = self.world.place.queue
        for _ in range(100):
            before = len(queue.waiting)
            answer = self.do(lambda: self.world.send(source, id=id, **event))
            if len(queue.waiting) > before:
                truth.counts["repeated" if id in self.events else "events"] += 1
                self.events[id] = {"source": source, **event}
            if answer and answer.status == 200:
                return
            self.world.clock.pass_time(1)
        raise AssertionError("the door never opened")

    def turn(self, limit: int = 10) -> None:
        """Um passo: o relógio se já é hora, e um lote da fila."""
        if self.world.clock.at >= self.tick and self.do(lambda: self.world.engine.tick()):
            self.tick = (self.world.clock.at // self.every + 1) * self.every
        self.do(lambda: self.world.work(limit))

    def done(self, id: str) -> bool:
        return self.world.state.dump(f"seen:{self.events[id]['source']}").get(id, {}).get("state") == "done"

    def calm(self, quiet: Callable[[], bool]) -> None:
        """Até a fila esvaziar e `quiet()`, com tudo ainda dando errado."""
        world = self.world
        for _ in range(5000):
            if not world.place.queue.waiting and quiet():
                return
            self.turn()
            slow = world.clock.at + 60 if world.place.queue.waiting else None  # o que já podia andar espera no máximo um minuto
            due = [at for at in (world.place.queue.next_due(), self.tick, slow) if at is not None and at > world.clock.at]
            world.clock.at = min(due) if due else world.clock.at
        raise AssertionError("it never ends")


class Patient(unittest.TestCase):
    """Ninguém desiste de um evento: nem o motor, nem a fila."""

    maxDiff = None

    def setUp(self):
        # Um evento que está na mão de três processos que morrem é separado dos outros, e quem é entregue oito vezes fica segurado: cada um tem um teste
        # só dele. Aqui se morre muito mais que isso.
        for place, limit in (("intake.DEATHS", 10 ** 6), ("poll.DEATHS", 10 ** 6), ("dates.DEATHS", 10 ** 6), ("live.WAITS", (30, 60, 120, 240, 480, *[900] * 1000))):
            patch = mock.patch(f"racky.engine.{place}", limit)
            patch.start()
            self.addCleanup(patch.stop)


class Chaos(Patient):
    def world(self) -> World:
        world = World(self, NODES, files={"steps.py": STEP})
        world.rough, world.place.queue.limit = True, 0  # nem a fila desiste de ninguém
        return world

    def check(self, world: World, truth: Truth, said: str) -> None:
        """Nada mais dá errado, e o que ficou no meio tem tempo de terminar."""
        world.restart()
        world.minutes(20)
        world.settle()
        table = [{name: value for name, value in row.items() if value is not None} for row in world.box.rows("people")]
        self.assertEqual(without(table, "customer_id"), truth.people(), said)
        self.assertEqual(sorted(row["email"] for row in world.box.rows("alerts")), truth.alerts(), said)
        left, (sure, maybe) = {one.event for one in truth.refused} - world.waiting(), truth.replaced()
        self.assertTrue(sure <= left <= maybe, f"{said}: {sure} <= {left} <= {maybe}")
        truth.left = left
        counts, incidents = truth.counts + collections.Counter(ignored=len(left)), truth.incidents - collections.Counter({TEST: len(left)})
        counts["held"] -= len(left)
        self.assertEqual(world.count(), {name: amount for name, amount in counts.items() if amount}, said)
        self.assertEqual(world.count("day:2033-05-18"), world.count(), said)
        self.assertEqual({title: one["waiting"] for title, one in world.incidents().items()}, dict(incidents), said)
        batches = [doc for doc in world.state.dump("batch").values() if not doc.get("void")]
        self.assertEqual((world.held(), world.left(), batches, world.place.queue.waiting), (counts["held"], [], [], []), said)
        self.assertEqual(world.count("dest:people")["rows"], len(table), said)

    def repair(self, world: World, truth: Truth, said: str) -> None:
        """Consertado o passo e afrouxada a regra, o que ficou segurado passa, cada coisa na hora em que aconteceu."""
        (world.folder / "steps.py").write_text(STEP.replace('"boom"', '"nothing"'))
        world.nodes = [{**node, "rules": [{"rule": "present", "field": "customer_id"}]} if node["id"] == "real" else node for node in NODES]
        world.restart()
        for incident in world.incidents().values():
            world.engine.release(incident["id"])
        world.minutes(3)
        table = [{name: value for name, value in row.items() if value is not None} for row in world.box.rows("people")]
        self.assertEqual(without(table, "customer_id"), truth.people(repaired=True), said)
        never = {title: many for title, many in truth.incidents.items() if title in NEVER}
        self.assertEqual({title: one["waiting"] for title, one in world.incidents().items()}, never, said)
        self.assertEqual((world.held(), world.count().get("held", 0), world.count()["events"]), (*[sum(never.values())] * 2, truth.counts["events"]), said)
        for incident in world.incidents().values():      # o que nem o conserto resolve a pessoa descarta, e não sobra nada na tela
            world.engine.discard(incident["id"], by="Ana")
        world.minutes(3)
        self.assertEqual((world.held(), world.count().get("held", 0), world.incidents()), (0, 0, {}), said)

    def test_random_crashes(self):
        for seed in SEEDS:
            with fate(seed) as chance:
                self.live(seed, chance)

    def live(self, seed: int, chance: random.Random) -> None:
        world, truth = self.world(), Truth()
        world.place.queue.mix, world.place.queue.repeat = chance, lambda: chance.random() < 0.1
        rate = chance.choice((0.0, 0.005, 0.02, 0.05))
        life = Life(world, lambda n, name, write: chance.choice(KINDS) if chance.random() < rate else None)
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "fetch" and chance.random() < rate * 4 else None
        story = Story(chance, life, truth)
        for _ in range(3):
            story.chapter()
        said = f"seed {seed}, {life.deaths} deaths"
        world.code.wrong = lambda job: None
        world.place.queue.repeat = lambda: False
        self.check(world, truth, said)
        self.repair(world, truth, said)
        world.close()

    def test_a_crash_after_every_single_write(self):
        """O mesmo dia curto, uma vez para cada gravação que existe nele: o processo morre logo depois dela, ou a resposta dela se perde."""
        world = self.world()
        writes = self.short_day(world, None)
        self.assertGreater(writes, 100)
        for fault in ("crash_after", "lost"):
            for number in range(1, writes + 1):
                world.begin()
                self.short_day(world, (fault, number))

    def short_day(self, world: World, fault: tuple[str, int] | None) -> int:
        """Três apps, um telefone que junta duas pessoas, uma delas com aviso já mandado, e um cadastro errado que a loja corrige. Devolve quantas gravações
        houve."""
        truth, total = Truth(), [0]

        def plan(n: int, name: str, write: int) -> str | None:
            total[0] += bool(write)
            return fault[0] if fault and write and total[0] == fault[1] else None
        life, at = Life(world, plan), world.clock.at
        world.fill([{"email": email(1), "plan": "gold"}])
        filled = at
        world.clock.pass_time(1)
        truth.good.append(Said(f"sheet:{email(1)}", at, {"email": email(1), "plan": "gold"}))
        truth.counts.update(events=1, rows=1)
        life.turn()
        for id, source, body, said in (
                ("e1", "chat", {"phone": phone(1), "text": "hi"}, {"phone": phone(1), "last_message": "hi"}),
                ("e2", "shop", {"email": email(1), "name": "no id"}, None),
                ("e3", "shop", {"id": 7, "email": email(1), "phone": phone(1), "name": "ana"}, {
                    "shop_id": "7", "email": email(1), "phone": phone(1), "name": "Ana"}),
                ("e4", "shop", {"id": 8, "email": email(2), "name": "Test user"}, {"shop_id": "8", "email": email(2), "name": "Test User"}),
                ("e5", "shop", {"id": 8, "email": email(2), "name": "bia"}, {"shop_id": "8", "email": email(2), "name": "Bia"})):
            life.post(truth, source, id, body=body, at=world.clock.at - 0.5)
            if said and said.get("name") == "Test User":
                truth.refused.append(Said("shop:8", world.clock.at - 0.5, said, event=id))
                truth.hold(TEST)
            elif said:
                truth.good.append(Said("shop:8" if id == "e5" else id, world.clock.at - 0.5, said))
                truth.counts["rows"] += 1
            else:
                truth.hold("Shop sent customers without shop_id")
            world.clock.pass_time(3)
            life.turn()
        life.calm(lambda: read(world, filled))
        world.faults.plan = None
        self.check(world, truth, f"{fault}")
        return total[0]


NEVER = ("Shop sent customers without shop_id", "email from Sheet cannot be read", "Sheet sent rows without email")  # não há conserto do lado de cá: voltam a ficar segurados


class Story:
    """Acasos de uma loja: gente que compra, conversa e está na planilha, com avisos atrasados, repetidos, errados e apagados."""

    def __init__(self, chance: random.Random, life: Life, truth: Truth):
        self.chance, self.life, self.truth, self.world = chance, life, truth, life.world
        self.sheet: dict[int, dict[str, Any]] = {}
        self.told: dict[str, list[str]] = {}  # registro da loja → os avisos dele que chegam até a junção
        self.number = 0

    def chapter(self) -> None:
        filled = self.write_sheet()
        todo: list[Callable[[], None]] = [self.chance.choices(
            (self.customer, self.message, self.again, self.delete, self.nothing, self.no_id), (8, 5, 3, 2, 1, 1))[0] for _ in range(12)]
        for do in todo:
            self.world.clock.pass_time(self.chance.choice((0.1, 3, 40)))
            do()
            for _ in range(self.chance.randint(0, 2)):
                self.life.turn(self.chance.randint(1, 10))
        self.life.calm(lambda: read(self.world, filled))

    def write_sheet(self) -> float:
        """Cada linha que muda é um evento. O plano só melhora: um aviso por pessoa."""
        for person in self.chance.sample(range(6), 3):
            old = self.sheet.get(person)
            row = {"email": email(person), "plan": self.chance.choice(("free", "gold")) if old is None else "gold"}
            if self.chance.random() < 0.5:
                row["phone"] = phone(person)
            if old and "phone" in old and not any("phone" in one for other, one in self.sheet.items() if other != person):
                row["phone"] = phone(person)   # a planilha que perde a coluna inteira é outra história: o motor avisa, e com razão
            if row != old:
                self.sheet[person] = row
                self.truth.good.append(Said(f"sheet:{person}", self.world.clock.at, dict(row)))
                self.truth.counts.update(events=1, rows=1)
        broken = [{"email": "nobody", "plan": "free"}, {"plan": "free"}] if self.number else []   # na mesma página, cada uma por um motivo
        if broken and not self.truth.incidents[NEVER[1]]:
            self.truth.counts["events"] += 2
            for why in NEVER[1:]:
                self.truth.hold(why)
        self.world.fill([*self.sheet.values(), *broken])
        filled = self.world.clock.at
        self.world.clock.pass_time(0.5)
        return filled

    def at(self) -> float:
        return round(self.world.clock.at - self.chance.uniform(0.01, 900), 5)

    def post(self, source: str, at: float, body: dict[str, Any], type: str) -> str:
        self.number += 1
        self.life.post(self.truth, source, f"e{self.number}", body=body, at=at, type=type)
        return f"e{self.number}"

    def customer(self) -> None:
        person, at = self.chance.randrange(6), self.at()
        record, total = str(person * 10 + self.chance.randrange(2)), self.chance.randrange(1, 1000)
        name = self.chance.choice(("ana", " bia lima", "CAIO", None, "Test user", "boom") if self.chance.random() < 0.5 else ("davi", "eva"))
        body = {"id": int(record), "email": email(person).upper(), "total_spent": f"{total}.5", "name": name}
        said = {"shop_id": record, "email": email(person), "total": f"{total}.50", "name": name and name.strip().title()}
        if self.chance.random() < 0.6:
            body["phone"] = said["phone"] = self.chance.choice((phone(person), None))
        id = self.post("shop", at, body, "customers/update")
        one = Said(f"shop:{record}", at, said, event=id)
        if name == "boom":
            self.truth.broken.append(one)
            self.truth.hold("Clean stopped on an error")
            return
        self.told.setdefault(record, []).append(id)
        if name == "Test user":
            self.truth.refused.append(one)
            self.truth.hold(TEST)
        else:
            self.truth.good.append(one)
            self.truth.counts["rows"] += 1

    def message(self) -> None:
        person, at, text = self.chance.randrange(6), self.at(), self.chance.choice(("hi", "ok", "where is it?"))
        body, said = {"phone": phone(person), "text": text}, {"phone": phone(person), "last_message": text}
        if self.chance.random() < 0.3:
            body["name"] = said["name"] = "Zoe"
        self.post("chat", at, body, "message")
        self.truth.good.append(Said(f"chat:{person}", at, said))
        self.truth.counts["rows"] += 1

    def again(self) -> None:
        if self.life.events:
            id = self.chance.choice(sorted(self.life.events))
            self.life.post(self.truth, id=id, **self.life.events[id])

    def delete(self) -> None:
        """Só quem já passou por aqui: de um registro que ninguém conhece não há o que apagar."""
        known = [record for record, ids in sorted(self.told.items()) if all(map(self.life.done, ids))]
        if known:
            record, at = self.chance.choice(known), self.world.clock.at - 0.01
            self.post("shop", at, {"id": int(record)}, "customers/delete")
            self.truth.good.append(Said(f"shop:{record}", at, {}, deleted=True))
            self.truth.counts["rows"] += 1

    def nothing(self) -> None:
        self.post("shop", self.at(), {"id": 1}, "themes/publish")
        self.truth.counts["ignored"] += 1

    def no_id(self) -> None:
        self.post("shop", self.at(), {"email": email(0), "name": "nobody"}, "customers/update")
        self.truth.hold("Shop sent customers without shop_id")


NIGHT = [source("sheet", start={}), source("shop"), step("clean", "sheet", "shop"), step("match", "clean", match={"by": ["email", "phone"], "into": "customer_id"}),
         check("known", "match", rules=[{"rule": "present", "field": "customer_id"}]), box("people", "known", key=["customer_id"]),
         box("copy", "sheet", how="replace"), box("log", "shop", how="append")]


class Nights(Patient):
    """O mesmo caos num pipeline de corridas, que anda de hora em hora e cada vez que a loja avisa. O que para, uma pessoa manda continuar. Em
    metade dos mundos o relógio só passa na hora marcada, como nas nuvens: entre uma e outra, tudo tem de andar pela fila."""

    def test_random_crashes(self):
        for seed in SEEDS:
            with fate(seed) as chance:
                self.live(seed, chance)

    def live(self, seed: int, chance: random.Random) -> None:
        world, truth = World(self, NIGHT, mode="runs", schedule={"every": "1h"}, files={"steps.py": STEP}), Truth()
        world.rough = True
        world.place.queue.mix, world.place.queue.repeat = chance, lambda: chance.random() < 0.1
        rate = chance.choice((0.0, 0.002, 0.01, 0.03))
        life = Life(world, lambda n, name, write: chance.choice(KINDS) if chance.random() < rate else None, chance.choice((60, 3600)))
        world.code.wrong = lambda job: {"kind": "retry"} if job["do"] == "fetch" and chance.random() < rate * 4 else None
        sheet: list[dict[str, Any]] = []
        for chapter in range(3):
            for person in chance.sample(range(6), 2):
                sheet = [row for row in sheet if row["email"] != email(person)]
                sheet.append({"email": email(person), "plan": f"plan {chapter}", **({"phone": phone(person)} if chance.random() < 0.5 else {})})
                truth.good.append(Said(f"sheet:{person}", world.clock.at, dict(sheet[-1])))
            world.fill(sheet)
            filled = world.clock.at
            for number in range(chance.randint(0, 5)):
                world.clock.pass_time(chance.choice((0.1, 20, 90)))
                self.customer(chance, life, truth, f"e{chapter}.{number}")
                life.turn(chance.randint(1, 10))
            world.clock.pass_time(chance.choice((60, 3600, 8000)))
            life.calm(lambda: self.finished(life, filled))
        said = f"seed {seed}, {life.deaths} deaths"
        world.code.wrong, world.place.queue.repeat = lambda job: None, lambda: False
        world.restart()
        calm = world.clock.at
        life.calm(lambda: self.finished(life, calm))  # a próxima corrida acerta também o que a última queda deixou no meio
        self.check(world, truth, sheet, said)
        runs = len(world.state.dump("run"))
        for number in chance.sample(range(1, runs + 1), min(3, runs)):
            if number in {run["id"] for run in world.state.dump("run").values()}:  # quem morreu ao abrir uma corrida gastou um número
                world.engine.replay(number)
                world.settle(5)
        self.check(world, truth, sheet, f"{said}, replayed")  # os dados de antes não passam por cima de nada
        world.close()

    def customer(self, chance: random.Random, life: Life, truth: Truth, id: str) -> None:
        person, at = chance.randrange(6), round(life.world.clock.at - chance.uniform(0.01, 900), 5)
        if life.events and chance.random() < 0.2:
            id = chance.choice(sorted(life.events))
            return life.post(truth, id=id, **life.events[id])
        body = {"id": person * 10 + chance.randrange(2), "email": email(person), "total_spent": f"{len(life.events)}.25", "name": chance.choice(("ana", "bia lima", None))}
        said = {"shop_id": str(body["id"]), "email": body["email"], "total": body["total_spent"], "name": body["name"] and body["name"].title()}
        if chance.random() < 0.5:
            body["phone"] = said["phone"] = chance.choice((phone(person), None))
        life.post(truth, "shop", id, body=body, at=at)
        truth.good.append(Said(f"shop:{body['id']}", at, said))
        truth.counts["rows"] += 1

    def finished(self, life: Life, filled: float) -> bool:
        """Tudo terminou, e uma corrida leu a planilha como está desde `filled`? O que parou, continua."""
        runs = life.world.state.dump("run").values()
        for run in runs:
            if run["state"] == "failed":
                life.do(lambda: life.world.engine.resume(run["id"]))
        read = any(run["started"] > filled and run["why"] != "replay" for run in runs)
        return read and all(run["state"] == "done" for run in runs) and not life.world.state.dump("active")

    def check(self, world: World, truth: Truth, sheet: list[dict[str, Any]], said: str) -> None:
        runs, state = list(world.state.dump("run").values()), world.state
        table = [{name: value for name, value in row.items() if value is not None} for row in world.box.rows("people")]
        self.assertEqual(without(table, "customer_id"), truth.people(), said)
        self.assertEqual(without([{name: value for name, value in row.items() if value is not None} for row in world.box.rows("copy")]), without(sheet), said)
        shop = [one for one in truth.good if one.record.startswith("shop:")]
        self.assertEqual(sorted(row["total"] for row in world.box.rows("log")), sorted(one.values["total"] for one in shop), said)
        asked = sum(run["nodes"]["sheet"]["rows"] for run in runs if run["why"] != "replay")
        self.assertEqual(world.count(), {name: many for name, many in (truth.counts + collections.Counter(rows=asked)).items() if many}, said)
        arrived = collections.Counter(entry["file"] for run in runs if run["why"] == "arrival" for entry in run["inputs"]["shop"])
        self.assertEqual((len(arrived), set(arrived.values()) - {1}), (len(shop), set()), said)
        self.assertEqual((world.incidents(), world.left(), state.dump("active"), state.dump("inbox:shop"), world.place.queue.waiting), ({}, [], {}, {}, []), said)


PROMISED = {"steps.py": '''
def same(row):
    return row

def one(row, ctx):
    ctx.again(row.get("note"))
    return {**row, "is_late": bool(row.get("note")) and float(row["amount"]) <= ctx.now}

def many(rows, ctx):
    for row in rows:
        ctx.again(row.get("note"), row)
    return [{**row, "is_late": bool(row.get("note")) and float(row["amount"]) <= ctx.now} for row in rows]

def whole(rows, ctx):
    made = []
    for row in ctx.rows("shop"):
        ctx.again(row.get("note"), row)
        made.append({"order_id": row["order_id"], "status": row["status"], "is_late": bool(row.get("note")) and float(row["amount"]) <= ctx.now})
    return made
'''}


class Promises(Patient):
    """Pedidos com hora marcada (`ctx.again`): cada um fica atrasado na hora dele, sem aviso nenhum, com tudo dando errado em volta."""

    def test_random_crashes(self):
        for seed in SEEDS:
            with fate(seed) as chance:
                self.live(seed, chance)

    def live(self, seed: int, chance: random.Random) -> None:
        keep, function = chance.choice(((True, "one"), (True, "many"), (True, "whole"), (False, "one"), (False, "many")))
        late = [{"rule": "one_of", "field": "is_late", "values": [True]}]
        between = function != "whole" and chance.random() < 0.3     # outro passo no meio: a linha que volta é a cópia
        nodes = [source("shop", tables=["orders"], keep=keep), *([step("same", "shop", function="same")] if between else []),
                 step("late", "same" if between else "shop", function=function), box("orders", "late", key=["order_id"])]
        told = function != "whole"     # quem refaz todos os pedidos a cada aviso diria tudo de novo a um canal
        world = World(self, [*nodes, *([box("all", "late", how="append"), box("bad", "late", how="append", when=late)] if told else [])], files=PROMISED)
        world.rough, world.place.queue.limit = True, 0
        world.place.queue.mix, world.place.queue.repeat = chance, lambda: chance.random() < 0.1
        rate = chance.choice((0.0, 0.005, 0.02, 0.05))
        life, truth = Life(world, lambda n, name, write: chance.choice(KINDS) if chance.random() < rate else None), Truth()
        pages = 0
        last: dict[str, tuple[float, str, float | None]] = {}   # pedido → (hora, versão, prometido) da mais nova; versão "" = apagado
        for number in range(30):
            world.clock.pass_time(chance.choice((0.1, 5, 60, 400)))
            order, at = str(chance.randrange(5)), round(world.clock.at - chance.uniform(0.01, 600), 5)
            promised = round(world.clock.at + chance.uniform(-300, 3000), 3) if chance.random() < 0.85 else None
            if life.events and chance.random() < 0.15:
                id = chance.choice(sorted(life.events))
                life.post(truth, id=id, **life.events[id])
            elif order in last and chance.random() < 0.15:
                at = world.clock.at - 0.001
                life.post(truth, "shop", f"e{number}", body={"id": int(order)}, at=at, type="orders/delete")
                last[order] = max(last[order], (at, "", None))
            elif chance.random() < 0.15:     # tudo num aviso só, com a mesma hora: vale a posição
                note = dt.datetime.fromtimestamp(promised, dt.timezone.utc).isoformat() if promised else None
                body = [{"id": int(order), "status": f"v{number}", "note": note, "amount": str(promised or 0)}, {"id": int(order), "_deleted": True}]
                back = chance.random() < 0.5
                life.post(truth, "shop", f"e{number}", body=body[::-1] if back else body, at=at, type="orders/updated")
                last[order] = max(last.get(order, (0.0, "", None)), (at, f"v{number}", promised) if back else (at, "", None))
                pages += 1
            else:
                note = dt.datetime.fromtimestamp(promised, dt.timezone.utc).isoformat() if promised else None
                life.post(truth, "shop", f"e{number}", body={"id": int(order), "status": f"v{number}", "note": note, "amount": str(promised or 0)}, at=at, type="orders/updated")
                last[order] = max(last.get(order, (0.0, "", None)), (at, f"v{number}", promised))
            for _ in range(chance.randint(0, 3)):
                life.turn(chance.randint(1, 10))
        life.calm(lambda: True)
        said = f"seed {seed}, keep {keep}, {function}, between {between}, {life.deaths} deaths"
        world.place.queue.repeat = lambda: False
        world.restart()
        world.minutes(70)
        orders = {row["order_id"]: (row["status"], row["is_late"]) for row in world.box.rows("orders")}
        self.assertEqual(orders, {id: (version, promised is not None) for id, (_, version, promised) in last.items() if version}, said)
        self.assertEqual((world.state.dump("when:late"), world.held(), world.left(), world.incidents(), world.place.queue.waiting), ({}, 0, [], {}, []), said)
        self.assertEqual((world.count()["events"], world.count()["rows"]), (truth.counts["events"], truth.counts["events"] + pages), said)   # uma volta não é nada que chegou
        if told:
            every, bad = ([row["status"] for row in world.box.rows(table)] for table in ("all", "bad"))
            self.assertEqual((len(every), len(bad)), (len({*every}), len({*bad})), said)   # cada versão, uma vez
            self.assertLessEqual({version for _, version, promised in last.values() if version and promised}, {*bad}, said)
        world.close()


OTHER = SHEET.replace('"app": "sheet"', '"app": "feed"').replace('"Sheet"', '"Feed"')
RENAMED = {f"connectors/{app}/connector.json": told.replace(f'"{old}": {{', f'"{old}": {{"from": "{old}|{new}", ')
           for app, told, old, new in (("shop", SHOP, "amount", "total_amount"), ("sheet", SHEET, "plan", "tier"), ("feed", OTHER, "plan", "tier"))}
LOST, ODD = {"Shop stopped sending amount", "Sheet stopped sending plan", "Feed stopped sending plan"}, "One stopped on an error"


class Kept(Patient):
    """Duas listas guardadas que se procuram: o pedido acha as pessoas de agora, e a pessoa que muda refaz os pedidos. No fim, seja qual for a ordem em que
    tudo chegou, cada pedido que ainda existe tem o último valor e os nomes de agora, e os apagados não estão lá."""

    def test_random_crashes(self):
        for seed in SEEDS:
            for mode, nodes in itertools.product(("live", "runs"), BOTH[:2]):
                with fate(seed) as chance:
                    self.story(seed, chance, mode, nodes)

    def story(self, seed: int, chance: random.Random, mode: str, nodes: list[dict[str, Any]]) -> None:
        world, truth = World(self, nodes, files=STEPS, mode=mode), Truth()
        world.rough, world.place.queue.limit = True, 0
        world.place.queue.mix, world.place.queue.repeat = chance, lambda: chance.random() < 0.1
        rate = chance.choice((0.0, 0.005, 0.02, 0.05))
        life = Life(world, lambda n, name, write: chance.choice(KINDS) if chance.random() < rate else None)
        last: dict[tuple[str, str], tuple[float, str]] = {}
        for n in range(chance.randrange(5, 25)):
            source, type, field = chance.choice((("people", "customers/update", "name"), ("shop", "orders/updated", "amount"), ("shop", "orders/delete", "")))
            at, id = world.clock.at - chance.choice((0, 0, 0, 1, 30, 400)) + n * 0.01 - 0.997, str(chance.randrange(1, 5))
            life.post(truth, source, f"{source}-{n}", body={"id": id, **({field: f"{n}.00"} if field else {})}, type=type, at=at)
            last[source, id] = max(last.get((source, id), (0, "")), (at, f"{n}.00" if field else ""))
            for _ in range(chance.randrange(4)):
                life.turn(chance.choice((1, 2, 10)))
            world.clock.pass_time(chance.choice((0, 0, 1, 40)))
        life.calm(lambda: True)
        world.place.queue.repeat = lambda: False
        world.restart()
        world.minutes(20)
        for incident in world.state.dump("incident"):  # uma corrida em que se morreu vezes demais espera a pessoa mandar continuar
            world.engine.release(incident)
        world.minutes(20)
        names = ",".join(sorted(said for (source, _), (_, said) in last.items() if source == "people")) or None
        orders = {(id, said, names) for (source, id), (_, said) in last.items() if source == "shop" and said}
        self.assertEqual({(row["order_id"], row["amount"], row.get("names")) for row in world.box.rows("orders")}, orders, f"seed {seed} {mode} {nodes[2]['id']}, {life.deaths} deaths")
        self.assertEqual((world.held(), world.left(), world.place.queue.waiting, world.incidents()), (0, [], [], {}), f"seed {seed} {mode}")
        world.close()


class Changing(Patient):
    """O app troca o nome de um campo, ou para de mandar e volta, e no meio disso entram versões novas do código: uma que quebra em alguns pedidos, e a que
    conserta tudo. Três jeitos de ler um app: o aviso, a lista inteira de cada vez, e só o que mudou. Tudo cai em volta, também quem aprova."""

    def test_live(self):
        for seed in SEEDS[::2]:
            with fate(seed) as chance:
                self.story(seed, chance, "live")

    def test_in_runs(self):
        for seed in SEEDS[::2]:
            with fate(seed) as chance:
                self.story(seed, chance, "runs")

    def story(self, seed: int, chance: random.Random, mode: str) -> None:
        start = {} if mode == "runs" else {"every": "5m"}
        nodes = [source("shop", tables=["orders"]), source("sheet", start=start), source("feed", start=start, config={"sheet": "-"}), step("one", "shop"),
                 step("two", "one"), box("orders", "two", key=["order_id"]), box("log", "two", how="append"), box("plans", "sheet", key=["email"]),
                 box("visits", "feed", key=["email"])]
        self.world = world = World(self, nodes, mode=mode, **({"schedule": {"every": "1h"}} if mode == "runs" else {}), files={
            **self.code("first"), "connectors/feed/connector.py": FEED, "connectors/feed/connector.json": OTHER})
        nodes[2]["config"]["sheet"] = str(world.folder / "feed.json")
        world.restart()
        world.rough, world.place.queue.limit = True, 0
        world.place.queue.mix, world.place.queue.repeat = chance, lambda: chance.random() < 0.1
        rate = chance.choice((0.0, 0.002, 0.005, 0.01))  # aqui uma soma tem centenas de idas ao estado: com mais que isto nenhuma chegaria ao fim
        self.chance, self.truth, self.told, self.sheet, self.pages = chance, Truth(), {}, [], []
        self.life = Life(world, lambda n, name, write: chance.choice(KINDS) if chance.random() < rate else None)
        comes_back = chance.random() < 0.5
        now, said = None if comes_back else "tier", f"seed {seed}, {mode}, {'comes back' if comes_back else 'renamed'}"

        self.lists("plan", "plan 0", 5)
        self.life.post(self.truth, "shop", "o", type="orders/create", at=world.clock.at,
                       body=[self.order(number, "paid", "amount") for number in range(30)])  # ela já vendia antes, e o valor sempre veio
        self.calm(set())
        for number in (1, 2):
            self.lists("plan", f"plan {number}", 15)
            self.orders(2, "amount")
            self.calm(set())
        self.lists(now, "plan 3", 15)
        self.orders(4, now and "total_amount")
        self.publish(self.code("second", odd="odd"))  # e bem no meio entra um código que quebra em alguns pedidos
        self.orders(5, now and "total_amount", odd=True)
        self.calm(LOST - {"Feed stopped sending plan"})  # quinze linhas ainda podem ser de três pedidos
        self.lists(now, "plan 4", 15)
        self.calm(LOST)
        if comes_back:
            self.lists("plan", "plan 5", 15)
            self.orders(3, "amount")
            self.publish(self.code("third"))
            self.orders(3, "amount", odd=True)
        else:
            self.publish({**self.code("third"), **RENAMED})
            self.orders(3, "total_amount", odd=True)
            self.lists("tier", "plan 5", 15)
        self.calm({"Shop sends amount again"} if comes_back else set())
        self.check(f"{said}, {self.life.deaths} deaths", comes_back)
        world.close()

    def code(self, note: str, odd: str = "nothing") -> dict[str, str]:
        """Dois passos e um arquivo auxiliar: o de uma versão nunca pode aparecer na outra. `odd`: o estado em que esta versão quebra."""
        return {"steps.py": f"import helpers\n\ndef one(row):\n    if row['status'] == '{odd}':\n        raise ValueError('an odd order')\n"
                            f"    return {{**row, 'one': '{note}'}}\n\ndef two(row):\n    return {{**row, 'two': helpers.NOTE}}\n",
                "helpers.py": f"NOTE = '{note}'\n"}

    def order(self, number: int, status: str, name: str | None) -> dict[str, Any]:
        self.told[str(number)] = {"order_id": str(number), "status": status, "amount": f"{number}.50" if name else None}
        return {"id": number, "status": status, **({name: f"{number}.50"} if name else {})}

    def orders(self, many: int, name: str | None, odd: bool = False) -> None:
        for number in range(len(self.told), len(self.told) + many):
            body = self.order(number, self.chance.choice(("odd", "paid")) if odd else "paid", name)
            self.life.post(self.truth, "shop", f"o{number}", type="orders/create", at=self.world.clock.at - self.chance.uniform(0.01, 100), body=body)
            self.world.clock.pass_time(self.chance.choice((0.1, 5, 40)))
            for _ in range(self.chance.randint(0, 2)):
                self.life.turn(self.chance.randint(1, 10))

    def lists(self, name: str | None, plan: str, many: int) -> None:
        """A lista inteira troca de plano, e a que só conta o que mudou ganha uma página. O app escreve do jeito de hoje tudo que ele tem."""
        def says(row: dict[str, str]) -> dict[str, str]:
            return {"email": row["email"], **({name: row["plan"]} if name else {})}
        self.sheet = [{"email": f"s{number}@x.com", "plan": plan} for number in range(8)]
        self.pages.append([{"email": f"f{len(self.pages)}.{number}@x.com", "plan": plan} for number in range(many)])
        self.world.fill([says(row) for row in self.sheet])
        (self.world.folder / "feed.json").write_text(json.dumps([[says(row) for row in page] for page in self.pages]))
        self.filled = self.world.clock.at
        self.world.clock.pass_time(0.5)

    def calm(self, titles: set[str]) -> None:
        """Até tudo ter sido lido, trabalhado e contado, com só estes problemas abertos, e talvez o do código que quebra."""
        world = self.world

        def quiet() -> bool:
            if world.engine.pipeline.mode == "live":
                read = all(world.state.dump("cursor").get(id, {}).get("at", 0) > self.filled for id in ("sheet", "feed"))
            else:
                runs = world.state.dump("run").values()
                for run in runs:
                    if run["state"] == "failed" and not any((node["error"] or {}).get("kind") == "bug" for node in run["nodes"].values()):
                        self.life.do(lambda: world.engine.resume(run["id"]))
                read = any(run["started"] > self.filled for run in runs) and all(run["state"] in ("done", "failed") for run in runs)
            return read and {*world.incidents()} - {ODD} == titles and all(one.get("void") for one in world.state.dump("batch").values())
        self.life.calm(quiet)

    def publish(self, files: dict[str, str]) -> None:
        """O que o serviço faz quando a pessoa aprova: guarda o pacote e solta o que cada erro segurou. Se ele cai no meio, ela pede de novo."""
        world = self.world

        def apply() -> bool:
            content = {**package.files(world.pipeline(), "aws"), **{f"pipeline/{name}": text.encode() for name, text in files.items()}}
            swap.publish(world.place, content, by="Ana", why="fix", now=world.clock.at)
            engine = world.another()
            engine.swap.look(now=True)
            for id, about in world.state.dump("incident").items():
                if about["state"] == "open" and (about["kind"] != "shape" or files.keys() & RENAMED.keys()):
                    engine.release(id)
                    engine.again(id, {name.split("/")[1] for name in files if name.startswith("connectors/")})
                    if about.get("run") and engine.runs.read(about["run"])["state"] == "failed":
                        engine.resume(about["run"])
            return True
        for _ in range(200):
            if self.life.do(apply):
                return
            world.clock.pass_time(1)
        raise AssertionError("nobody could approve")

    def check(self, said: str, comes_back: bool) -> None:
        world, repeated = self.world, self.truth.counts["repeated"]
        world.place.queue.repeat = lambda: False
        world.restart()
        world.minutes(70)
        world.settle()
        self.orders(1, "amount" if comes_back else "total_amount")
        world.minutes(3)
        orders = {row["order_id"]: row for row in world.box.rows("orders")}
        self.assertEqual({id: {name: row.get(name) for name in ("order_id", "status", "amount")} for id, row in orders.items()}, self.told, said)
        self.assertEqual({row["one"] == row["two"] for row in [*orders.values(), *world.box.rows("log")]}, {True}, said)
        self.assertEqual(orders[str(len(self.told) - 1)]["one"], "third", said)
        self.assertEqual(sorted(row["order_id"] for row in world.box.rows("log")), sorted(self.told), said)
        self.assertEqual(without(world.box.rows("plans")), without(self.sheet), said)
        self.assertEqual(without(world.box.rows("visits")), without([row for page in self.pages for row in page]), said)
        lost = sum(one["amount"] is None for one in self.told.values())
        self.assertEqual((world.held(), world.count().get("held", 0), world.count().get("repeated", 0)), (lost, lost, repeated), said)
        for incident in world.incidents().values():
            self.assertEqual((incident["title"], incident["waiting"]), ("Shop sends amount again", lost), said)
            world.engine.discard(incident["id"], by="Ana")
        world.minutes(2)
        world.settle(30)  # a corrida que a última batida abriu, se deu a hora
        waiting = [one for one in world.place.queue.waiting if json.loads(one.text)["t"] != "poll"]  # a próxima pergunta de cada lista já pode estar marcada
        self.assertEqual((world.incidents(), world.held(), world.left(), waiting, world.state.dump("active")), ({}, 0, [], [], {}), said)


if __name__ == "__main__":
    unittest.main()
