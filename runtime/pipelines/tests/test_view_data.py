"""A tela Data: igual aos exemplos, e honesta sobre o que cada tabela tem."""

from __future__ import annotations

import unittest

from racky.control.parts import Rows
from racky.control.server import Problem
from racky.control.views import data, shapes
from racky.model import Node
from tests.test_view_panel import CUSTOMER, Case, app, customer, example, hotels, look, plain, run, seen

ADS = [*CUSTOMER, app("sqlite", "SQLite", "sqlite", kind="database"), app("slack", "Slack", "slack", settings=({"name": "channel"}, {"name": "text"}))]


def ads(**more):
    nodes = [Node("linkedin", "source", "LinkedIn Ads", connector="linkedin"),
             Node("spend", "destination", "SQLite", after=("linkedin",), connector="sqlite", config={"table": "ads_spend"}),
             Node("tell", "destination", "Slack", after=("spend",), connector="slack", config={"channel": "#ads"}, how="append")]
    return look("ads-spend", nodes, ADS, **more)


class DataTests(Case):
    def page(self, looks, **query):
        doc = data.document(self.parts, looks, query)
        self.assertEqual(shapes.wrong("data", {"rev": 1, **doc}), [])
        return doc

    def house(self):
        done = {"state": "done", "files": ["x"], "rows": 1291}
        return [ads(seen=seen(into={"spend": {"rows": 9120, "at": 10}, "tell": {"rows": 4, "at": 99}})),
                customer(seen=seen(into={"customers": {"rows": 48214, "at": 20}})),
                hotels(seen=seen(into={"postgres": {"rows": 1291, "at": 30}}, runs=(run(214, "running"), run(state="done", postgres=done))))]

    def test_every_table_and_the_rows_of_the_newest(self):
        want = example("data")
        types = {"hotel": "text", "price_brl": "decimal", "price_usd": "decimal", "collected_on": "date"}
        self.reader.rows.return_value = Rows(tuple({**dict(zip(types, row["cells"], strict=True)), "_key": row["key"]} for row in want["table"]["rows"]), "5",
                                             1291, types)
        self.assertEqual(plain(self.page(self.house())), plain(want))
        self.reader.rows.assert_called_with("postgres", run=213, after="", limit=50)     # a 214 ainda não chegou à tabela

    def test_no_table_yet(self):
        for looks in ([], [customer()], [customer(live=False)], [ads(seen=seen(into={"tell": {"rows": 4, "at": 99}}))]):      # mensagem no Slack não é tabela
            self.assertEqual(plain(self.page(looks)), plain(example("data.empty")))

    def test_another_table_and_its_next_page(self):
        self.reader.rows.return_value = Rows(({"customer_id": 1, "_key": "1"},), "", 48214, {"customer_id": "integer"})
        doc = self.page(self.house(), id="customer-360/customers", after="0009")
        self.assertEqual((doc["selected"], doc["table"]["caption"], doc["table"]["more"]), ("customer-360/customers", "customers, 1 of 48,214 rows", None))
        self.reader.rows.assert_called_with("customers", run=None, after="0009", limit=50)
        self.assertEqual(self.page(self.house(), id="nobody/here")["selected"], "hotel-prices/postgres")

    def test_a_place_that_does_not_answer_does_not_hide_the_other_tables(self):
        self.reader.rows.side_effect = Problem("AWS did not answer. Try again.", 503)
        doc = self.page(self.house())
        self.assertEqual((doc["off"], doc["table"], len(doc["items"])), ("AWS did not answer. Try again.", None, 3))


del Case        # os testes dele são de `test_view_panel`

if __name__ == "__main__":
    unittest.main()
