"""O preço que o plano mostra, contra o que o motor de hoje gasta de verdade na AWS de mentira.

Se o motor passar a ler ou gravar mais, estes testes reclamam, e o número em `cost.py` muda junto.
"""

from __future__ import annotations

import collections
import contextlib
import json
import math
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from racky.places.aws import cost
from racky.places.aws.cost import Use
from tests.fakes.aws import shop
from tests.fakes.aws.shop import order
from tests.test_aws_engine import Running

HOOK = {"shop": {"start": {"webhook": True, "every": "24h"}}}
DAILY = {"mode": "runs", "schedule": {"at": "06:00", "zone": "UTC"}, "nodes": {"shop": {"start": None}}}


class Measured(Running):
    """O que a AWS cobraria de cada pedido que chegou nela."""

    def setUp(self) -> None:
        super().setUp()
        self.aws.pass_time(86_400 - self.aws.now() % 86_400 + 3_600)  # uma da manhã: nenhuma pergunta de um em um dia cai no meio da medida
        self.used: collections.Counter[str] = collections.Counter()
        self.enterContext(mock.patch.object(self.aws, "answer", self.meter(self.aws.answer)))
        self.enterContext(mock.patch.object(self.host, "call", self.counted(self.host.call)))

    def counted(self, call: Any) -> Any:
        def one(what: str, event: Any) -> Any:
            self.used["calls"] += 1
            if "Records" in event:  # a própria Lambda busca o lote na fila e apaga depois
                self.used["asks"] += 2
            return call(what, event)
        return one

    def meter(self, answer: Any) -> Any:
        def one(service: str, method: str, target: str, headers: dict[str, str], body: bytes) -> Any:
            fields = json.loads(body) if service == "dynamodb" else {}
            before = self.size(fields)
            said = answer(service, method, target, headers, body)
            if service == "dynamodb" and said[0] in ("GetItem", "Query"):
                self.used["reads"] += math.ceil(max(1, len(said[2])) / 4096)
            elif service == "dynamodb":
                self.used["writes"] += math.ceil(max(1, before, self.size(fields)) / 1024)
            elif service == "sqs":
                self.used["asks"] += math.ceil(len(body) / 65_536) if said[0] == "SendMessageBatch" else 1
            elif service == "s3" and said[0] != "DeleteObjects":  # apagar é de graça
                self.used["gets" if said[0] in ("GetObject", "HeadObject") else "puts"] += 1
            return said
        return one

    def size(self, fields: dict[str, Any]) -> int:
        """Do documento que o pedido muda, em bytes."""
        key = fields.get("Item") or fields.get("Key")
        return len(json.dumps(self.aws.items.get((key["part"]["S"], key["key"]["S"]), ""))) if key else 0

    @contextlib.contextmanager
    def spending(self, told: Use, most: float = 1.3) -> Iterator[None]:
        """Em dólares, o que se gasta aqui dentro é perto do que `cost.py` diz: ele pode errar um pouco para mais, quase nada para menos.
        O tempo de execução fica fora da conta: neste Mac ele não quer dizer nada."""
        self.used.clear()
        yield
        found = Use(**self.used)
        told = Use(**{name: getattr(told, name) for name in ("calls", "asks", "writes", "reads", "puts", "gets")})
        self.assertGreater(told.dollars({}) / found.dollars({}), 0.9, found)
        self.assertLess(told.dollars({}) / found.dollars({}), most, found)

    def test_an_event(self) -> None:
        self.start(nodes=HOOK)
        door = self.address()
        self.outside.send(door, order(1))
        self.host.minutes(2)
        with self.spending(cost.event(0.5)):
            self.outside.send(door, order(2, note="x" * 3000))
            self.host.settle()

    def test_an_idle_minute(self) -> None:
        self.start(nodes=HOOK)
        self.outside.send(self.address(), order(1))
        self.host.minutes(20)
        with self.spending(cost._tick(0.5) * 20):
            self.host.minutes(20)

    def test_a_question(self) -> None:
        self.start(nodes={"shop": {"start": {"every": "10m"}}})
        self.outside.orders.append(order(6))
        self.host.minutes(20)                    # a primeira boa do dia também guarda as respostas: uma vez por dia, não por busca
        self.outside.orders.append(order(7))
        with self.spending(cost._tick(0.5) * 10 + cost._once(self.pipeline.node("shop"), 3, 0.5)):
            self.host.minutes(10)

    def test_a_run(self) -> None:
        self.outside.orders = [order(1), order(2)]
        self.start(**DAILY)
        self.host.minutes(2)
        self.aws.pass_time(4.5 * 3600)
        self.host.minutes(2)
        with self.spending(cost._tick(0.5) * 60 + cost._once(self.pipeline.node("shop"), 30, 0.5) * 3, most=2.5):  # três nós, com a busca
            self.host.minutes(60)
        self.assertEqual(self.outside.totals(), {"1": "1.50", "2": "2.50"})


class Price(unittest.TestCase):
    """O que a pessoa lê no plano."""

    def price(self, memory: float = 0.5, events: int = 20_000, **changes: Any) -> cost.Price:
        with tempfile.TemporaryDirectory() as folder:
            return cost.price(shop.folder(Path(folder), **changes), memory, events)

    def test_the_words(self) -> None:
        self.assertEqual(self.price().words, "US$ 2 to 3 a month")
        self.assertEqual(self.price(**DAILY).words, "Under US$ 1 a month")
        site = {"nodes": {"shop": None, "tidy": {"after": ["site"]}, "site": shop.LONG["site"]}}
        self.assertEqual(self.price(**site).words, "US$ 4 to 5 a month")

    def test_what_was_supposed(self) -> None:
        self.assertEqual(self.price().counts, "The price counts 40,000 events a month. With 20,000 a day, the most this pipeline works on, "
                                              "it is about US$ 32 a month.")
        self.assertEqual(self.price(**DAILY).counts, "The price counts 30 runs a month, 30 seconds for a short step and 5 minutes for a "
                                                     "long one.")

    def test_the_alarm_rings_well_above_a_good_day(self) -> None:
        """Contra o que o alarme vê: o tempo da função que trabalha e o que a tabela leu e gravou."""
        one = cost.event(0.5)
        seen = Use(gigabyte_seconds=0.5, writes=one.writes, reads=one.reads)
        for events in (20_000, 1_000_000):
            self.assertAlmostEqual(cost.most(events) / (seen * events).dollars({}), 6, delta=1)
        self.assertEqual(cost.most(100), 1)


if __name__ == "__main__":
    unittest.main()
