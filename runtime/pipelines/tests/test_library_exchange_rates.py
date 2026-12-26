"""Câmbio: pede só o que falta, relê os últimos dias, e diz com todas as letras quando uma moeda não existe naquele banco."""
from __future__ import annotations

import datetime as dt
import unittest
from decimal import Decimal
from unittest import mock

from racky.engine import worker
from tests.helpers import FakeServer, Seen
from tests.library_case import LibraryCase

RATES = {"BRL": 5.661, "EUR": 0.93525}


def answer(seen: Seen) -> tuple:
    """Responde como a Frankfurter: uma linha por dia e moeda que existe, e nada (sem erro) para a que não existe."""
    day, last = (dt.date.fromisoformat(seen.query[name]) for name in ("from", "to"))
    rows = []
    while day <= last:
        rows += [{"date": day.isoformat(), "base": seen.query["base"], "quote": code, "rate": RATES[code]}
                 for code in seen.query["quotes"].split(",") if code in RATES]
        day += dt.timedelta(days=1)
    return 200, rows


class ExchangeRates(LibraryCase):
    app = "exchange_rates"

    def ask(self, answer=answer, cursor=None, most=10 ** 6, job=None, **config):
        """`most`: quantos pedidos cabem no tempo desta chamada."""
        with FakeServer(answer) as server, self.at({"api.frankfurter.dev": server}), \
                mock.patch.object(worker.Context, "hurry", lambda ctx: len(server.seen) >= most):
            got = self.call("fetch", config={"base": "usd", "currencies": "BRL, eur", **config}, cursor=cursor, **(job or {}))
        return got, server.seen

    def test_the_first_time_brings_the_last_week(self):
        got, seen = self.ask()
        self.good(got)
        self.assertEqual([one.path for one in seen], ["/v2/rates"])
        self.assertEqual(seen[0].query, {"from": "2026-12-16", "to": "2026-12-23", "base": "USD", "quotes": "BRL,EUR"})
        rows = got.rows("rates")
        self.assertEqual(len(rows), 16)
        self.assertEqual(rows[-2], {"date": dt.date(2026, 12, 23), "base": "USD", "currency": "BRL", "rate": Decimal("5.661")})
        self.assertEqual(got.cursor, {"last": "2026-12-23"})

    def test_the_last_day_is_the_one_of_the_pipeline(self):
        """Às 12:00 de 23/12 em UTC já é dia 24 em Auckland. E uma corrida antiga, feita de novo, acaba no dia dela."""
        got, seen = self.ask(job={"zone": "Pacific/Auckland"}, start_from="1d")
        self.good(got)
        self.assertEqual((seen[0].query["from"], seen[0].query["to"]), ("2026-12-23", "2026-12-24"))
        got, seen = self.ask(cursor={"last": "2026-12-23"}, job={"day": "2026-12-10"})
        self.good(got)
        self.assertEqual((seen[0].query["from"], seen[0].query["to"], got.cursor), ("2026-12-05", "2026-12-10", {"last": "2026-12-23"}))

    def test_the_next_time_reads_the_last_days_again(self):
        """O banco corrige a taxa de ontem: sem reler, a tabela ficaria com o número velho para sempre."""
        got, seen = self.ask(cursor={"last": "2026-12-22"})
        self.good(got)
        self.assertEqual(seen[0].query["from"], "2026-12-17")
        self.assertEqual(got.cursor, {"last": "2026-12-23"})

    def test_one_bank_is_asked_by_its_own_address(self):
        got, seen = self.ask(bank="BCB")
        self.good(got)
        self.assertEqual(seen[0].path, "/v2/providers/bcb/rates")

    def test_a_long_period_is_split_without_holes(self):
        got, seen = self.ask(start_from="2024-06-01", currencies=["BRL"])
        self.good(got)
        asked = [(one.query["from"], one.query["to"]) for one in seen]
        self.assertEqual(asked, [("2024-06-01", "2025-06-01"), ("2025-06-02", "2026-06-02"), ("2026-06-03", "2026-12-23")])
        dates = [row["date"] for row in got.rows("rates")]
        self.assertEqual(len(dates), len(set(dates)))
        self.assertEqual(len(dates), (dt.date(2026, 12, 23) - dt.date(2024, 6, 1)).days + 1)
        self.assertEqual([page["cursor"] for page in got.pages], [
            {"last": "2025-06-01", "next": "2025-06-02"}, {"last": "2026-06-02", "next": "2026-06-03"}, {"last": "2026-12-23"}])

    def test_a_long_period_goes_on_where_the_time_ended(self):
        """Também quando os primeiros anos ainda não tinham taxa nenhuma: sem andar por eles, cada chamada pararia no mesmo lugar."""
        def late(seen: Seen) -> tuple:
            return answer(seen) if seen.query["from"] >= "2023" else (200, [])
        whole, _ = self.ask(late, start_from="2018-01-01")
        for most in (1, 2, 5):
            rows, cursor, calls = [], None, 0
            while calls == 0 or "next" in cursor:
                got, seen = self.ask(late, cursor, most=most, start_from="2018-01-01")
                rows, cursor, calls = rows + self.good(got).raw("rates"), got.cursor, calls + 1
                self.assertLessEqual(len(seen), most)
            self.assertEqual((rows, cursor), (whole.raw("rates"), {"last": "2026-12-23"}))
        yesterday = [{"date": "2026-12-22", "base": "USD", "quote": code, "rate": 1.5} for code in RATES]  # o serviço repete a última que conhece
        got, _ = self.ask(lambda seen: (200, yesterday), {"last": "2026-12-22", "next": "2026-12-23"}, start_from="2018-01-01")
        self.assertEqual(self.good(got).cursor, {"last": "2026-12-22"}, "today has no rate yet, and the past is not read again")

    def test_a_day_without_rates_does_not_move_back(self):
        friday = [{"date": "2026-12-18", "base": "USD", "quote": code, "rate": 1.5} for code in RATES]
        got, _ = self.ask(lambda seen: (200, friday), cursor={"last": "2026-12-20"})
        self.good(got)
        self.assertEqual(got.cursor, {"last": "2026-12-20"})

    def test_a_currency_the_bank_does_not_have_is_said_out_loud(self):
        """O serviço responde vazio, sem erro. Calado, a pessoa só descobriria na conta que não fecha."""
        got, _ = self.ask(bank="ecb", currencies="BRL ARS")
        self.assertEqual(got.error["kind"], "stop")
        self.assertEqual(got.error["text"], 'The bank "ecb" has no rate for ARS. Take it out of the list or leave the bank empty.')
        self.assertEqual({row["currency"] for row in got.rows("rates")}, {"BRL"})

    def test_what_the_service_refuses_reaches_the_person(self):
        got, _ = self.ask(lambda seen: (422, {"status": 422, "message": "invalid currency: XXQ"}), currencies="XXQ")
        self.assertEqual(got.error["kind"], "stop")
        self.assertEqual(got.error["text"], "The rates service did not accept this: invalid currency: XXQ.")
        got, _ = self.ask(lambda seen: (404, {"status": 404, "message": "not found"}), bank="nope")
        self.assertEqual(got.error["kind"], "stop")
        self.assertIn('no central bank with the key "nope"', got.error["text"])

    def test_a_service_that_is_down_is_tried_later(self):
        got, _ = self.ask(lambda seen: (503, "", {"retry-after": "600"}))
        self.assertEqual((got.error["kind"], got.error["after"]), ("retry", 600.0))

    def test_a_wrong_setting_is_explained_before_any_request(self):
        for config, text in (({"base": ""}, '"base" needs currency codes'), ({"base": "USD EUR"}, '"base" is one currency'),
                             ({"currencies": "REAL"}, '"REAL" is not one'), ({"start_from": "23/12/2026"}, "or a date, like 2026-01-31"),
                             ({"start_from": "2027-01-01"}, "has not come yet"),
                             ({"bank": "../v1"}, "is not the key of a central bank")):
            with self.subTest(config):
                got, seen = self.ask(**config)
                self.assertEqual(got.error["kind"], "stop")
                self.assertIn(text, got.error["text"])
                self.assertEqual(seen, [])


if __name__ == "__main__":
    unittest.main()
