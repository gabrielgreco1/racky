"""Câmbio com a internet de verdade, sem conta nem chave. Confere contra outra fonte oficial: o próprio Banco Central Europeu."""
from __future__ import annotations

import csv
import datetime as dt
import io
import socket
import time
import unittest
from decimal import Decimal

from racky.http import Client
from tests.library_case import LibraryCase


def online(*hosts: str) -> bool:
    try:
        for host in hosts:
            socket.create_connection((host, 443), 3).close()
    except OSError:
        return False
    return True


@unittest.skipUnless(online("api.frankfurter.dev", "data-api.ecb.europa.eu"), "no internet")
class ExchangeRates(LibraryCase):
    app = "exchange_rates"

    def ask(self, **config):
        got = self.call("fetch", config=config, now=time.time(), deadline=time.time() + 30)
        if got.error and got.error["kind"] == "retry":  # fora do ar agora não é defeito nosso
            self.skipTest(got.error["text"])
        return self.good(got)

    def test_every_day_has_a_rate(self):
        got = self.ask(base="USD", currencies="BRL, EUR")
        rows = got.rows("rates")
        today = dt.datetime.now(dt.timezone.utc).date()
        self.assertEqual({row["currency"] for row in rows}, {"BRL", "EUR"})
        self.assertGreaterEqual(len({row["date"] for row in rows}), 7)
        self.assertLessEqual(max(row["date"] for row in rows), today)
        self.assertGreaterEqual(dt.date.fromisoformat(got.cursor["last"]), today - dt.timedelta(days=2))
        self.assertTrue(all(isinstance(row["rate"], Decimal) and row["rate"] > 0 for row in rows))

    def test_the_rate_of_one_bank_is_exactly_what_the_bank_published(self):
        ours = {row["date"].isoformat(): row["rate"] for row in self.ask(base="EUR", currencies="BRL", bank="ecb").rows("rates")}
        client = Client()
        self.addCleanup(client.close)
        feed = client.get("https://data-api.ecb.europa.eu/service/data/EXR/D.BRL.EUR.SP00.A",
                          params={"startPeriod": min(ours), "format": "csvdata", "detail": "dataonly"}).text
        theirs = {line["TIME_PERIOD"]: Decimal(line["OBS_VALUE"]) for line in csv.DictReader(io.StringIO(feed))}
        both = ours.keys() & theirs.keys()
        self.assertGreaterEqual(len(both), 3)
        self.assertEqual({day: ours[day] for day in both}, {day: theirs[day] for day in both})


if __name__ == "__main__":
    unittest.main()
