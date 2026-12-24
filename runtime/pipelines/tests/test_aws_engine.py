"""O motor de verdade na AWS de mentira, com o que o `deploy.py` publicou: o ambiente, os papéis e os horários que o molde deu.

A AWS daqui recusa o que o papel não deixa. Se faltasse uma permissão, uma variável ou um arquivo no pacote, estes testes parariam.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import tempfile
import unittest
import warnings
import zoneinfo
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest import mock

from racky.engine.hold import LIMIT
from racky.engine.swap import publish
from racky.model import LIBRARY
from racky.places import package
from racky.places.base import Deployment
from tests.fakes.aws import shop
from tests.fakes.aws.host import Host, nothing_leaves
from tests.fakes.aws.server import REGION
from tests.fakes.aws.shop import order
from tests.test_aws_deploy import Case


class Running(Case):
    """Uma loja e uma tabela lá fora, e a conta rodando o pipeline no meio."""

    real = False

    @classmethod
    def setUpClass(cls) -> None:
        """Uma cópia do motor, para o pacote não mudar no meio de um teste quando alguém edita o motor de verdade."""
        super().setUpClass()
        cls.engine = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="racky-engine-")), "racky")
        shutil.copytree(package.ENGINE, cls.engine, ignore=shutil.ignore_patterns("__pycache__", "library", "control"))

    def setUp(self) -> None:
        # As threads do motor ficam com a conexão delas aberta, e `Client.close` só alcança a de quem chama.
        self.enterContext(warnings.catch_warnings(action="ignore", category=ResourceWarning))
        super().setUp()
        self.enterContext(mock.patch.object(package, "ENGINE", self.engine))
        self.enterContext(nothing_leaves(self.aws))
        self.outside = self.enterContext(shop.Outside())
        self.host = Host(self.cli, self.folder / "packages", self.real)
        self.addCleanup(self.host.close)
        self.addCleanup(lambda: self.assertEqual(self.host.denied, []))

    def write(self, *, tidy: str = "row", nodes: Mapping[str, Any] | None = None, files: Mapping[str, str] | None = None,
              **changes: Any) -> None:
        self.change(files={**self.outside.files(tidy), **(files or {})}, nodes=self.outside.nodes(nodes), **changes)

    def start(self, **changes: Any) -> Deployment:
        self.write(**changes)
        self.made = self.create(current=getattr(self, "made", None))
        self.place = self.deployer.connect(self.made)
        return self.made

    def address(self) -> str:
        """O endereço para dar à loja: o motor o cria lá dentro, com a primeira ordem que a criação deixou na fila."""
        self.host.settle()
        return self.place.secrets.get("webhook-shop")["address"]


class Live(Running):
    def test_a_webhook_goes_from_the_shop_to_the_table(self) -> None:
        self.start()
        address = self.address()
        self.assertRegex(address, rf"^{self.made.address}/in/shop/[A-Za-z0-9_-]{{32}}$")
        for _ in range(2):  # a loja repete quando duvida
            self.assertEqual(self.outside.send(address, order(1)), 200)
        self.assertEqual(self.outside.table, {})
        self.host.settle()
        self.assertEqual(self.outside.totals(), {"1": "1.50"})
        self.assertEqual([self.outside.send(address, order(2), token="wrong"), self.outside.send(address[:-1] + "!", order(2))], [401, 404])
        self.host.settle()
        depth = self.place.queue.depth()
        self.assertEqual((self.outside.totals(), depth.waiting, depth.dead), ({"1": "1.50"}, 0, 0))

    def test_a_large_event_goes_through_a_file(self) -> None:
        self.start()
        address = self.address()
        self.assertEqual(self.outside.send(address, order(3, note="x" * 1_000_000)), 200)
        self.assertEqual(len(self.place.files.list("queue/")), 1)
        self.host.settle()
        self.assertEqual((self.outside.totals(), self.place.files.list("queue/")), ({"3": "3.50"}, []))

    def test_a_file_in_a_bucket_of_the_person_without_a_key(self) -> None:
        """O conector do S3 da biblioteca, com a credencial da função: o papel só abre a pasta que o nó diz."""
        told, code = ((LIBRARY / "s3" / name).read_text("utf-8") for name in ("connector.json", "connector.py"))
        open_to_all = json.dumps({name: value for name, value in json.loads(told).items() if name != "auth"})  # o modelo pede uma conexão
        files = {"connectors/s3/connector.json": open_to_all, "connectors/s3/connector.py": code}
        archive = {"kind": "destination", "title": "Archive", "after": ["tidy"], "connector": "s3", "how": "append",
                   "config": {"bucket": "acme-archive", "region": REGION, "path": "orders/{date}.csv"}}
        kept = self.aws.theirs["acme-archive"] = {}
        self.start(nodes={"archive": archive}, files=files)
        address = self.address()
        for number in (1, 2):
            self.assertEqual(self.outside.send(address, order(number)), 200)
            self.host.minutes(6)
        (name, (body, *_)), = kept.items()
        self.assertRegex(name, r"^orders/\d{4}-\d\d-\d\d\.csv$")
        self.assertEqual([line.split(",")[:2] for line in body.decode().split()], [["order_id", "total"], ["1", "1.50"], ["2", "2.50"]])

    def test_nothing_is_lost_while_the_table_is_closed(self) -> None:
        self.start()
        address, self.outside.closed = self.address(), True
        for number in range(1, 13):
            self.assertEqual(self.outside.send(address, order(number)), 200)
        self.host.minutes(3)
        self.assertEqual(self.outside.table, {})
        self.outside.closed = False
        self.host.minutes(20)
        self.assertEqual(self.outside.totals(), {str(number): f"{number}.50" for number in range(1, 13)})

    def test_the_clock_asks_the_shop_and_goes_on_from_where_it_stopped(self) -> None:
        self.outside.orders = [order(number) for number in range(1, 4)]
        self.start(nodes={"shop": {"start": {"every": "5m"}}})
        self.host.minutes(2)
        self.assertEqual(sorted(self.outside.table), ["1", "2", "3"])
        self.outside.orders.append(order(4))
        self.host.minutes(6)
        self.assertEqual(sorted(self.outside.table), ["1", "2", "3", "4"])
        self.assertEqual([seen.query["after"] for seen in self.outside.seen if seen.method == "GET"][:3], ["0", "3", "3"])

    def test_a_long_question_runs_in_a_container(self) -> None:
        self.outside.orders = [order(5)]
        self.start(nodes={"shop": {"start": {"every": "30m"}, "runs": "job", "timeout": 3600}})
        self.host.minutes(5)
        self.assertEqual((self.outside.totals(), set(self.host.codes)), ({"5": "5.50"}, {0}))
        self.assertEqual(self.place.queue.depth().dead, 0)


class Stopped(Running):
    """Pausa, freio e volta: o que chega no meio espera."""

    def setUp(self) -> None:
        super().setUp()
        self.start()
        self.door = self.address()

    def goes_on_after_a_resume(self, *numbers: int) -> None:
        self.deployer.pause(self.made, False)
        self.host.minutes(3)
        self.assertEqual(sorted(self.outside.table), sorted(map(str, numbers)))

    def test_a_person_pauses(self) -> None:
        self.deployer.pause(self.made, True)
        self.assertEqual(self.outside.send(self.door, order(7)), 200)
        self.host.minutes(3)
        self.assertEqual(self.outside.table, {})
        self.goes_on_after_a_resume(7)

    def test_the_money_alarm_only_slows_it_down_until_the_next_day(self) -> None:
        with self.assertLogs(level="ERROR"):
            self.host.alarm("Money")
        self.assertEqual((self.host.workers, self.outside.send(self.door, order(8))), (2, 200))
        self.host.minutes(1)
        self.assertEqual(sorted(self.outside.table), ["8"])
        self.host.ring(86400 * 20_000)
        self.assertEqual(self.host.workers, 10)

    def test_over_the_limit_of_the_day_the_engine_pauses_and_the_address_stays_open(self) -> None:
        self.start(limits={"events_per_day": 5})
        for number in range(1, 7):
            self.assertEqual(self.outside.send(self.door, order(number)), 200)
            self.host.minutes(1)
        self.assertEqual(self.place.state.get("meta", "paused").data["why"], LIMIT)
        self.assertTrue(0 < len(self.outside.table) < 6)  # as perguntas à loja também contam
        self.goes_on_after_a_resume(*range(1, 7))


class NewCode(Running):
    def test_an_update_and_then_a_fix_without_publishing(self) -> None:
        """Quem publica é o login da pessoa. O pipeline só lê o código novo, e troca sozinho em segundos."""
        self.start()
        door = self.address()
        self.start(tidy='{**row, "total": "1.00"}')
        self.assertEqual((self.address(), self.outside.send(door, order(1))), (door, 200))
        self.host.settle()
        self.assertEqual(self.outside.totals(), {"1": "1.00"})
        self.write(tidy='{**row, "total": "2.00"}')
        content = self.deployer.content(self.pipeline)
        version = publish(self.place, content, by="app", why="fix", now=self.aws.now(), instead_of=self.made.code)["version"]
        self.host.minutes(1)
        self.outside.send(door, order(2))
        self.host.settle()
        self.assertEqual(self.outside.totals(), {"1": "1.00", "2": "2.00"})
        self.assertEqual(self.place.state.get("meta", "health").data["version"], version)
        self.assertIsNone(self.place.state.get("incident", "new-code"))


    def test_the_packages_go_with_the_code_and_a_fix_can_bring_another(self) -> None:
        """Na criação, e numa troca de código, que não mexe em recurso nenhum."""
        def asks(name: str) -> dict[str, str]:
            step = f"import {name}\n\ndef tidy(row):\n    return {{**row, 'total': {name}.total(row)}}\n"
            return {"steps/tidy.py": step, "requirements.txt": f"{name}==1.0\n"}
        self.cli.wheels = {"fives/__init__.py": "def total(row):\n    return '5.00'\n"}
        self.start(files=asks("fives"))
        door = self.address()
        self.outside.send(door, order(1))
        self.host.settle()
        self.cli.wheels = {"sixes/__init__.py": "from sixes.up import total\n", "sixes/up.py": "def total(row):\n    return '6.00'\n"}
        ran = len(self.cli.changed())
        self.start(files=asks("sixes"))
        self.assertEqual(self.cli.changed()[ran:], [])
        self.host.minutes(1)
        self.outside.send(door, order(2))
        self.host.settle()
        self.assertEqual(self.outside.totals(), {"1": "5.00", "2": "6.00"})


class Scheduled(Running):
    def test_one_run_a_day_at_six_in_new_york(self) -> None:
        self.outside.orders = [order(number) for number in range(1, 4)]
        self.start(mode="runs", schedule={"at": "06:00", "zone": "America/New_York"},
                   nodes={"shop": {"start": None}, "heavy": shop.LONG["heavy"], "sheet": {"after": ["heavy"]}})
        self.host.minutes(24 * 60)
        self.assertEqual(self.outside.totals(), {"1": "1.50", "2": "2.50", "3": "3.50"})
        run, = self.place.state.list("run")
        started = dt.datetime.fromtimestamp(run.data["started"], zoneinfo.ZoneInfo("America/New_York"))
        self.assertEqual((run.data["state"], started.strftime("%H:%M"), self.host.codes), ("done", "06:00", [0]))
        self.assertEqual(self.place.queue.depth().dead, 0)


class Real(Running):
    """O pacote e os comandos do molde em processos de verdade, sem este repositório por perto."""

    real = True

    def test_from_the_webhook_through_a_container_to_the_table(self) -> None:
        self.outside.orders = [order(2)]
        self.start(nodes={"shop": {"start": {"webhook": True, "every": "1h"}, "runs": "job", "timeout": 3600}})
        door = self.address()
        self.assertEqual((self.outside.totals(), self.host.codes), ({"2": "2.50"}, [0]))  # a primeira pergunta não espera o relógio, e é longa
        self.assertEqual(self.outside.send(door, order(1)), 200)
        self.host.settle()
        self.assertEqual((self.outside.totals(), self.host.codes), ({"1": "1.50", "2": "2.50"}, [0]))
        self.outside.orders.append(order(3))
        self.host.ring(60)
        self.host.settle()
        self.assertEqual((sorted(self.outside.table), self.host.codes), (["1", "2", "3"], [0, 0]))

    def test_a_step_that_ends_the_function(self) -> None:
        """O que acontece depois está em `test_aws_first_run.py`, onde o tempo pula."""
        self.start(tidy='__import__("os")._exit(1)')
        self.assertEqual(self.outside.send(self.address(), order(1)), 200)
        self.host.settle()
        held, = self.aws.queues["racky-shop-orders-queue"]
        self.assertAlmostEqual(held["from"] - self.aws.now(), 60 + 30, delta=20)
        self.assertEqual(self.outside.table, {})


if __name__ == "__main__":
    unittest.main()
