"""LinkedIn Ads: o endereço no formato que o LinkedIn exige, resposta cortada percebida, e os dias que ainda mudam lidos de novo."""
from __future__ import annotations

import datetime as dt
import re
import unittest
from decimal import Decimal
from unittest import mock

from racky import http
from racky.engine import worker
from tests.helpers import FakeServer, Seen
from tests.library_case import LibraryCase

NOW = 1798027200  # 23/12/2026, 12:00 UTC
DAY = 86400
NO = {"status": 403, "serviceErrorCode": 100, "code": "ACCESS_DENIED", "message": "Not enough permissions to access: GET /adAccounts"}


class LinkedIn:
    """Duas contas com campanhas que têm resultado todo dia."""

    def __init__(self) -> None:
        self.accounts = [{"id": 502, "name": "Acme Brazil", "currency": "BRL"}, {"id": 501, "name": "Acme US", "currency": "USD"}]
        self.campaigns = {501: [11], 502: [21, 22, 23]}
        self.refuse: tuple | None = None
        self.closed: set[str] = set()  # contas que este login não pode mais ler

    def answer(self, seen: Seen) -> tuple:
        if self.refuse:
            return self.refuse
        if any(f"/{id}" in seen.path or f"%3A{id}" in seen.path or f":{id})" in seen.query.get("accounts", "") for id in self.closed):
            return 403, NO
        if seen.path == "/rest/adAccounts":
            return 200, {"elements": self.accounts[: int(seen.query["pageSize"])], "metadata": {}}
        if found := re.fullmatch(r"/rest/adAccounts/(\d+)", seen.path):
            return 200, next(one for one in self.accounts if one["id"] == int(found[1]))
        if found := re.fullmatch(r"/rest/adAccounts/(\d+)/adCampaigns", seen.path):
            at = int(seen.query.get("pageToken", "at=0")[3:])
            all_ = [{"id": n, "name": f"Campaign {n}", "status": "ACTIVE", "campaignGroup": "urn:li:sponsoredCampaignGroup:9", "test": False,
                     "dailyBudget": {"amount": "18.50", "currencyCode": "BRL"}} for n in self.campaigns[int(found[1])]]
            return 200, {"elements": all_[at:at + 2], "metadata": {"nextPageToken": f"at={at + 2}"} if at + 2 < len(all_) else {}}
        account = int(seen.query["accounts"].rpartition(":")[2].rstrip(")"))
        day, last = (dt.date(*map(int, one)) for one in re.findall(r"year:(\d+),month:(\d+),day:(\d+)", seen.query["dateRange"]))
        rows = []
        while day <= last:
            when = {"year": day.year, "month": day.month, "day": day.day}
            rows += [{"pivotValues": [f"urn:li:sponsoredCampaign:{n}"], "dateRange": {"start": when, "end": when}, "clicks": 3,
                      "costInLocalCurrency": "19.91833", "costInUsd": "3.612"} for n in self.campaigns[account]]
            day += dt.timedelta(days=1)
        return 200, {"elements": rows[:self.most], "paging": {"count": 10, "links": [], "start": 0}}

    most = 15_000


class LinkedInAds(LibraryCase):
    app = "linkedin_ads"

    def setUp(self):
        self.app_ = LinkedIn()
        self.server = self.enterContext(FakeServer(self.app_.answer))
        self.enterContext(self.at({"api.linkedin.com": self.server}))

    def ask(self, cursor=None, now=NOW, attempt=1, run=None, most=10 ** 6, tables=("campaigns", "daily_results"), zone="UTC", **config):
        """`most`: quantos pedidos cabem no tempo desta chamada."""
        before = len(self.server.seen)
        with mock.patch.object(worker.Context, "hurry", lambda ctx: len(self.server.seen) - before >= most):
            got = self.call("fetch", config=config, access={"headers": {"Authorization": "Bearer t"}}, cursor=cursor, now=now,
                            attempt=attempt, run=run, tables=list(tables), zone=zone)
        self.seen = self.server.seen[before:]
        return got

    def round(self, most, **ask):
        """Como o motor: enquanto o tempo acabar antes, pergunta de novo a partir do cursor. Devolve tudo que veio."""
        cursor, found = None, []
        for _ in range(100):
            got = self.good(self.ask(cursor, most=most, **ask))
            found.append(got)
            if len(self.seen) < most or got.cursor == cursor:
                return found
            cursor = got.cursor
        self.fail("this round never ends")

    def ranges(self) -> list[str]:
        found = [re.findall(r"year:(\d+),month:(\d+),day:(\d+)", one.query["dateRange"]) for one in self.seen if one.path == "/rest/adAnalytics"]
        return [" ".join(dt.date(*map(int, one)).isoformat() for one in pair) for pair in found]

    def test_the_address_is_written_as_linkedin_reads_it(self):
        """Parêntese codificado dá erro 400; URN sem codificar também."""
        real = http.Client._send
        with mock.patch.object(http.Client, "_send", autospec=True, side_effect=real) as sent:
            self.good(self.ask(account="501", start_from="2026-12-22"))
        urls = [call.args[1].url for call in sent.call_args_list]
        self.assertEqual(urls[0], "https://api.linkedin.com/rest/adAccounts/501")
        self.assertEqual(urls[1], "https://api.linkedin.com/rest/adAccounts/501/adCampaigns?q=search&search=(status:(values:List(ACTIVE,PAUSED,ARCHIVED,"
                                  "COMPLETED,CANCELED,DRAFT,PENDING_DELETION,REMOVED)))&pageSize=500")
        self.assertTrue(urls[2].startswith(
            "https://api.linkedin.com/rest/adAnalytics?q=analytics&pivot=CAMPAIGN&timeGranularity=DAILY&dateRange=(start:(year:2026,month:12,day:22),"
            "end:(year:2026,month:12,day:23))&accounts=List(urn%3Ali%3AsponsoredAccount%3A501)&fields=dateRange,pivotValues,impressions,"), urls[2])
        headers = self.seen[0].headers
        self.assertEqual((headers["linkedin-version"], headers["x-restli-protocol-version"], headers["authorization"]), ("202611", "2.0.0", "Bearer t"))

    def test_every_account_with_its_campaigns_and_days(self):
        got = self.good(self.ask(start_from="2026-12-20"))
        campaigns = got.rows("campaigns")
        self.assertEqual([(row["account_id"], row["campaign_id"]) for row in campaigns], [("501", "11"), ("502", "21"), ("502", "22"), ("502", "23")])
        self.assertEqual((campaigns[1]["daily_budget"], campaigns[1]["group_id"], campaigns[1]["test"]), (Decimal("18.50"), "9", False))
        days = got.rows("daily_results")
        self.assertEqual(len(days), 4 * 4)
        self.assertEqual((days[0]["day"], days[0]["campaign_id"], days[0]["cost"], days[0]["currency"], days[0]["clicks"]),
                         (dt.date(2026, 12, 20), "11", Decimal("19.91833"), "USD", 3))
        self.assertEqual(days[0]["cost_usd"], Decimal("3.612"), "LinkedIn writes money as text, and this is not three thousand")
        self.assertEqual(got.cursor, {"days": {"501": "2026-12-23", "502": "2026-12-23"}})

    def test_the_last_month_is_read_again_and_the_far_past_only_once(self):
        got = self.good(self.ask(account="501", tables=["daily_results"]))
        self.assertEqual(self.ranges(), ["2026-11-23 2026-12-23"])
        self.good(self.ask(got.cursor, NOW + DAY, account="501", tables=["daily_results"]))
        self.assertEqual(self.ranges(), ["2026-11-23 2026-12-24"])
        got = self.good(self.ask(account="501", tables=["daily_results"], start_from="2026-01-01", most=2))
        self.assertEqual(self.ranges(), ["2026-01-01 2026-03-31"])
        got = self.good(self.ask(got.cursor, NOW + DAY, account="501", tables=["daily_results"], start_from="2026-01-01"))
        self.assertEqual(self.ranges(), ["2026-04-01 2026-06-29", "2026-06-30 2026-09-27", "2026-09-28 2026-12-24"])
        self.assertEqual(got.cursor, {"days": {"501": "2026-12-23"}}, "what still changed when this reading began is read again")

    def test_only_the_chosen_tables_are_asked(self):
        for table, path in (("campaigns", "/rest/adAccounts/501/adCampaigns"), ("daily_results", "/rest/adAnalytics")):
            with self.subTest(table):
                got = self.good(self.ask(account="501", tables=[table]))
                self.assertEqual([one.path for one in self.seen], ["/rest/adAccounts/501", path])
                self.assertEqual({name for page in got.pages for name in page["tables"]}, {table})

    def test_it_starts_on_the_day_the_person_asked(self):
        for zone in ("America/Sao_Paulo", "Asia/Tokyo"):
            for asked in ("5d", "2026-12-18"):
                self.good(self.ask(account="501", tables=["daily_results"], start_from=asked, zone=zone))
                self.assertEqual(self.ranges(), ["2026-12-18 2026-12-23"])

    def test_a_full_answer_is_split_until_nothing_is_missing(self):
        """A resposta para em 15 mil linhas sem dizer nada. Aceitar essa resposta perderia os últimos dias do período."""
        self.app_.most = 10
        with mock.patch.object(worker._module(str(self.folder), "connector.py"), "MOST", 10):
            got = self.good(self.ask(account="502", tables=["daily_results"], start_from="2026-12-14"))
        found = {(row["day"], row["campaign_id"]) for row in got.rows("daily_results")}
        self.assertEqual(found, {(dt.date(2026, 12, day), n) for day in range(14, 24) for n in ("21", "22", "23")})
        self.assertEqual(self.ranges()[0], "2026-12-14 2026-12-23")
        with mock.patch.object(worker._module(str(self.folder), "connector.py"), "MOST", 3):
            got = self.ask(account="502", tables=["daily_results"], start_from="2026-12-23")
        self.assertIn("more than 15,000 campaigns", got.error["text"])

    def test_a_round_cut_anywhere_ends_and_brings_each_row_once(self):
        """Com muitas contas o tempo acaba no meio. Recomeçar da primeira a cada chamada nunca chegaria à última."""
        for account in (503, 504):
            self.app_.accounts.append({"id": account, "name": f"Acme {account}", "currency": "EUR"})
            self.app_.campaigns[account] = [account * 10, account * 10 + 1, account * 10 + 2]

        def rows(found):
            return [(row.get("campaign") or row["id"], row.get("day")) for table in ("campaigns", "daily_results") for got in found for row in got.raw(table)]
        [whole] = self.round(10 ** 6, start_from="2026-08-01")
        self.assertEqual(len(set(rows([whole]))), len(rows([whole])))
        for chosen in (None, "501,502,503,504"):
            for most in (2, 3, 4, 5, 7, 11):
                with self.subTest(most=most, account=chosen):
                    found = self.round(most, start_from="2026-08-01", account=chosen)
                    self.assertGreater(len(found), 1)
                    self.assertEqual(rows(found), rows([whole]))
                    self.assertEqual(found[-1].cursor, whole.cursor)

    def test_an_account_that_refuses_does_not_hold_the_others(self):
        self.app_.closed = {"501"}
        for account in (None, "501,502"):
            for most in (1, 3, 100):
                with self.subTest(account=account, most=most):
                    cursor, rows, got = None, [], None
                    while got is None or got.error is None:
                        got = self.ask(cursor, account=account, most=most)
                        rows += got.rows("daily_results")
                        cursor = got.cursor
                    self.assertEqual({row["account_id"] for row in rows}, {"502"})
                    self.assertEqual(got.error["kind"], "stop")
                    self.assertIn("did not let this sign-in read ad account 501", got.error["text"])
                    self.assertEqual(cursor, {"days": {"502": "2026-12-23"}}, "the next reading tries every account again")

    def test_in_a_run_the_accounts_that_answer_go_on(self):
        self.app_.closed = {"501"}
        got = self.good(self.ask(run=7))
        self.assertEqual({row["account_id"] for row in got.rows("daily_results")}, {"502"})
        self.assertIn("read ad account 501", got.log[0])
        self.app_.closed = {"501", "502"}
        got = self.ask(run=7)
        self.assertEqual(got.error["kind"], "stop")
        self.assertIn("1 more ad accounts could not be read.", got.error["text"])

    def test_the_account_can_be_pasted_from_the_browser(self):
        for account in ("https://www.linkedin.com/campaignmanager/accounts/502/campaigns", "urn:li:sponsoredAccount:502", ["502"], "502"):
            with self.subTest(account):
                self.assertEqual({row["account_id"] for row in self.good(self.ask(account=account, tables=["campaigns"])).rows("campaigns")}, {"502"})
        self.assertIn("must be the number", self.ask(account="Acme").error["text"])

    def test_every_refusal_says_what_to_do(self):
        for refuse, attempt, kind, text in (
                ((403, NO), 1, "stop", "needs the Advertising API product approved by LinkedIn"), ((426, {}), 1, "stop", "retired version 202611"),
                ((400, {"message": "Invalid param"}), 1, "stop", "Invalid param"), ((401, {"code": "REVOKED_ACCESS_TOKEN"}), 1, "sign_in", "401"),
                ((429, {}, {"retry-after": "99"}), 1, "retry", "asked to wait")):
            with self.subTest(refuse[0]):
                self.app_.refuse = refuse
                got = self.ask(attempt=attempt)
                self.assertEqual(got.error["kind"], kind)
                self.assertIn(text, got.error["text"])

    def test_the_daily_limit_waits_for_midnight(self):
        self.app_.refuse = (429, {}, {"retry-after": "99"})
        self.assertEqual(self.ask(attempt=1).error["after"], 300)
        self.assertEqual(self.ask(attempt=4).error["after"], DAY / 2 + 60)

    def test_the_sign_in_is_proved_and_an_empty_one_is_explained(self):
        self.assertEqual(self.good(self.call("test")).value, {"account": "Acme US"})
        self.app_.accounts = []
        self.assertIn("has no ad account", self.call("test").error["text"])
        self.assertIn("has no ad account", self.ask().error["text"])


if __name__ == "__main__":
    unittest.main()
