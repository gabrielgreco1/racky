"""O motor de verdade no Azure de mentira: o pacote que o `deploy.py` publicou, com as configurações e as permissões que o molde deu.

O Azure daqui só abre um serviço para quem tem o papel que o abre: se faltasse uma permissão ou uma variável no molde, isto pararia.
"""

from __future__ import annotations

import json
import unittest

from racky.engine.core import Engine
from racky.engine.worker import InProcess
from tests.fakes.azure import container, shop
from tests.fakes.azure.case import SECRET, SECRETS, Case
from tests.helpers import FakeServer


class Running(Case):
    real_engine = True

    def setUp(self):
        super().setUp()
        self.orders, self.table, self.down = [], {}, False
        self.outside = self.enterContext(FakeServer(self.answer))

    def answer(self, seen):
        """A loja, com os pedidos dela, e a tabela, que fica com a versão mais nova de cada linha."""
        if seen.method == "GET":
            key, new = SECRETS["shop-acme"]["fields"]["key"], [one for one in self.orders if one["id"] > int(seen.query["after"])]
            return (200, new) if seen.headers["x-shop-key"] == key else (401, "who?")
        if self.down:
            return 503, "closed for a while"
        for row in seen.json():
            if row["_v"] > self.table.get(row["order_id"], {"_v": 0})["_v"]:
                self.table[row["order_id"]] = row
        return 200, {}

    def start(self, **changes):
        self.pipe = self.pipeline(url=self.outside.url, **changes)
        self.made = self.create(self.pipe)
        self.place = self.deployer.connect(self.made)

    def register(self):
        """O endereço para dar à loja, criado do Mac com o login da pessoa."""
        engine = Engine(self.place, self.pipe, InProcess(), now=self.cloud.now)
        self.addCleanup(engine.close)
        return engine.register("shop", self.made.address)

    def send(self, address, order, *, token=SECRET):
        headers = {"X-Shop-Token": token, "X-Shop-Id": f"event-{order['id']}", "Content-Type": "application/json"}
        return self.host.receive("POST", address, headers, json.dumps(order).encode())

    def totals(self):
        return {key: row["total"] for key, row in self.table.items()}


class Live(Running):
    def test_a_webhook_goes_from_the_shop_to_the_table(self):
        self.start()
        address = self.register()
        self.assertRegex(address, f"^{self.made.address}/in/shop/[A-Za-z0-9_-]{{32}}$")
        order = {"id": 1, "total": "9.90"}
        self.assertEqual([self.send(address, order), self.send(address, order)], [200, 200])  # a loja manda duas vezes quando duvida
        self.assertEqual(self.table, {})
        self.host.work()
        self.assertEqual(self.totals(), {"1": "9.90"})
        self.assertEqual([self.send(address, order, token="wrong"), self.send(address[:-1] + "!", order)], [401, 404])
        self.host.work()
        self.assertEqual((self.totals(), self.place.queue.depth().dead), ({"1": "9.90"}, 0))

    def test_nothing_is_lost_while_the_table_is_closed(self):
        self.start()
        address, self.down = self.register(), True
        for number in range(1, 6):
            self.assertEqual(self.send(address, {"id": number, "total": f"{number}.00"}), 200)
        for _ in range(4):
            self.host.minute()
        self.assertEqual(self.table, {})
        self.down = False
        for _ in range(20):
            self.host.minute()
        self.assertEqual(self.totals(), {str(number): f"{number}.00" for number in range(1, 6)})

    def test_what_comes_while_paused_waits_and_then_goes(self):
        self.start()
        address = self.register()
        self.deployer.pause(self.made, True)
        self.assertEqual(self.send(address, {"id": 7, "total": "7.00"}), 200)
        for _ in range(3):
            self.host.minute()
        self.assertEqual(self.table, {})
        self.deployer.pause(self.made, False)
        for _ in range(3):
            self.host.minute()
        self.assertEqual(self.totals(), {"7": "7.00"})

    def test_a_source_that_needs_a_browser_asks_from_the_container(self):
        """E continua dali: na segunda vez só vem o que é novo."""
        self.orders, installed = [{"id": number, "total": f"{number}.50"} for number in range(1, 4)], []
        self.start(**shop.PORTAL)
        for _ in range(65):
            self.host.minute()
            installed += container.run(self.cloud, self.root / "containers")
            self.orders += [{"id": 4, "total": "4.50"}] if len(self.table) == 3 and len(self.orders) == 3 else []
        self.assertEqual(self.totals(), {"1": "1.50", "2": "2.50", "3": "3.50", "4": "4.50"})
        self.assertEqual((set(self.cloud.arm.executions.values()), len(installed)), ({"Succeeded"}, 2))
        self.assertIn("playwright==1.66.0", installed[0])

    def test_a_new_publication_wins_over_an_old_fix(self):
        """Um conserto troca o código sem publicar. A publicação que vem depois é a que vale."""
        self.start()
        self.place.files.put("code/oldfix.zip", b"whatever it was")
        self.place.state.put("meta", "code", {"version": "oldfix", "at": 1, "by": "app", "why": "fix"})
        self.pipe = self.with_new_code()
        self.made = self.create(self.pipe, self.made)
        self.host.minute()
        self.assertEqual(self.place.state.get("meta", "health").data["version"], self.made.version)
        self.assertIsNone(self.place.state.get("incident", "new-code"))


class Scheduled(Running):
    def test_a_run_at_six_in_new_york_with_a_long_step_in_the_container(self):
        self.orders = [{"id": number, "total": f"{number}.50"} for number in range(1, 4)]
        self.start(**shop.SCHEDULED)
        self.until_new_york(6)
        self.host.doors.clock()
        installed = []
        for _ in range(12):
            self.host.work()
            installed += container.run(self.cloud, self.root / "containers")
            self.cloud.pass_time(61)
        self.assertEqual(self.totals(), {"1": "1.50", "2": "2.50", "3": "3.50"})
        self.assertEqual({row["double"] for row in self.table.values()}, {"3.00", "5.00", "7.00"})
        self.assertEqual([doc.data["state"] for doc in self.place.state.list("run")], ["done"])
        self.assertEqual((list(self.cloud.arm.executions.values()), installed), (["Succeeded"], [[]]))

    def test_the_other_hour_of_daylight_saving_runs_nothing(self):
        """Em UTC o relógio toca às 10 e às 11: uma das duas é a errada, conforme a época do ano."""
        self.start(**shop.SCHEDULED)
        self.until_new_york(5)
        self.host.doors.clock()
        self.host.work()
        self.assertEqual(self.place.state.list("run"), [])
        self.until_new_york(6)
        self.host.doors.clock()
        self.assertEqual(len(self.place.state.list("run")), 1)


if __name__ == "__main__":
    unittest.main()
