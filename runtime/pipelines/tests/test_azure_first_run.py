"""O caminho de `tests/live/first_run_azure.md`, comando por comando, no Azure de mentira: quem o seguir de verdade não acha passo quebrado."""

from __future__ import annotations

import contextlib
import functools
import io
import re
import subprocess
import sys
import time
import types
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from racky.engine.core import Engine
from racky.http import Client
from racky.places.azure.names import names
from tests.fakes.azure import container, first_run
from tests.fakes.azure.account import SUBSCRIPTION
from tests.fakes.azure.case import Case
from tests.helpers import FakeServer

CHECKLIST = Path(__file__).with_name("live") / "first_run_azure.md"
NAME = "shop-orders"  # o nome que está nos moldes gravados em `snapshots/`
HOST = f"{names(SUBSCRIPTION, NAME)['app']}.azurewebsites.net"
RATES = [{"date": "2026-12-23", "base": "USD", "quote": "BRL", "rate": 5.6607}, {"date": "2026-12-23", "base": "USD", "quote": "EUR", "rate": 0.93525}]


class Died(BaseException):
    """O programa caiu: quem chamava não recebe erro nenhum para tratar."""


class FirstRun(Case):
    real_engine = True

    def setUp(self):
        super().setUp()
        self.first = self.root / "first"
        bank, door = self.enterContext(FakeServer(lambda _: (200, RATES))), self.enterContext(FakeServer(self.door))
        self.enterContext(elsewhere({"api.frankfurter.dev": bank.url, HOST: door.url, "127.0.0.1": ""}))
        self.enterContext(mock.patch.object(first_run, "time", types.SimpleNamespace(
            time=self.cloud.now, sleep=self.sleep, monotonic=time.monotonic, strftime=time.strftime, localtime=time.localtime)))
        self.enterContext(mock.patch.object(first_run, "Engine", functools.partial(Engine, now=self.cloud.now)))
        self.enterContext(mock.patch.dict(first_run.NAMES, dict.fromkeys(first_run.NAMES, NAME)))

    def door(self, seen):
        """O que está na frente do app: desligado, é o Azure quem responde."""
        if not self.host.running:
            return 403, "This web app is stopped."
        return self.host.receive(seen.method, f"https://{HOST}{seen.path}", seen.headers, seen.body), ""

    def do(self, line, answer="yes"):
        """Um comando como a pessoa escreve. Devolve o que apareceu na tela."""
        said, words = io.StringIO(), [{"$F": str(self.first), "$S": SUBSCRIPTION}.get(word, word) for word in line.split()]
        terminal = mock.Mock(isatty=lambda: True)
        with mock.patch("builtins.input", return_value=answer), mock.patch("sys.stdin", terminal), contextlib.redirect_stdout(said):
            self.code = first_run.main(words, self.deployer)
        return said.getvalue()

    def minutes(self, many):
        for _ in range(many):
            self.host.minute()

    def rows(self, table="orders-table"):
        """As linhas que `look` mostra desta tabela."""
        found = re.search(rf"^{table}: \d+ rows\n((?:  .*\n)*)", self.do("look $F"), re.M)
        return found[1].splitlines() if found else []


    def place_rows(self):
        return self.deployer.connect(first_run._needed(self.first)[0]).state.list("row:orders-table", limit=1000)


class Whole(FirstRun):
    def test_the_whole_way(self):
        self.assertEqual(self.do("accounts"), f"{SUBSCRIPTION}: Acme, as {self.cloud.email}. Ready\n")
        self.do("new $F --region eastus2")
        listed = self.do("plan $F --subscription $S")
        self.assertEqual(re.findall(r"(?m)^(.*\S): .*\(public\)$", listed), ["create  Web address            /in/orders"])
        self.assertIn("Nothing changed.", self.do("create $F --subscription $S", answer="no"))
        self.assertEqual(self.cloud.account.resources, {})
        self.assertRegex(self.do("create $F --subscription $S"), r"Waiting for the pipeline to answer\n.* Starting it\nDone in \d+ seconds\.\n$")
        self.assertRegex(self.do("running --subscription $S"), rf"^{NAME}: ready, [0-9a-f]{{12}}\n$")
        self.assertEqual({name: (self.first / name).stat().st_mode & 0o777 for name in ("made.json", "secret")},
                         {"made.json": 0o600, "secret": 0o600})

        answers = [self.do(f"send $F {what}").partition(" ")[0] for what in ("1", "1", "2 --wrong", "3 --large")]
        self.assertEqual(answers, ["200", "200", "401", "200"])
        self.minutes(6)
        self.assertEqual(self.rows(), ['  {"order_id": "1", "total": "1.50", "note": null}', '  {"order_id": "3", "total": "3.50", "note": null}'])
        self.assertEqual(len(self.rows("rates-table")), 2)

        self.do("pause $F")
        self.assertTrue(self.do("send $F 4").startswith("200 x 1 "))
        self.minutes(3)
        self.assertRegex(self.do("look $F"), r"(?m)^Paused: person$")
        self.assertEqual(len(self.rows()), 2)
        self.do("resume $F")
        self.minutes(3)
        self.assertEqual(len(self.rows()), 3)

        self.assertIn("keep    Storage account", self.do("remove $F"))
        self.assertEqual({one["type"] for one in self.cloud.account.resources.values() if one["id"].count("/") == 8},
                         {"Microsoft.Storage/storageAccounts"})
        self.assertIn("nothing was created from this folder", self.do("look $F"))
        self.assertEqual(self.code, 1)
        self.do("create $F --subscription $S")
        self.assertEqual(len(self.rows()), 3)
        said = self.do("remove $F --data")
        self.assertRegex(said, r"\ndelete  Webhook +/in/orders: You pasted this address there\. Take it out\. \(public\)\nRemoved\. Some things")
        self.assertEqual((self.cloud.account.resources, self.cloud.account.buried, self.cloud.account.records), ({}, {}, {}))

    def test_what_kills_the_program_is_given_up_and_comes_back_after_the_fix(self):
        self.do("new $F --region eastus2")
        self.do("create $F --subscription $S")
        self.do("send $F 5 --note break")
        with mock.patch.object(Engine, "work", side_effect=Died):
            for _ in range(20):
                with self.assertRaises(Died):
                    self.host.minute()
                self.cloud.pass_time(600)
        self.minutes(11)
        said = self.do("look $F")
        self.assertRegex(said, r"(?m)^Queue: 0 waiting, 0 working, 1 given up$")
        self.assertIn("Incident dead-letters, open: Some messages were given up. The program stopped every time it worked on them.", said)
        self.assertEqual(self.rows(), [])

        self.do("new $F --region eastus2 --step works")
        listed = self.do("create $F --subscription $S")
        self.assertEqual(re.findall(r"(?m)^(create|update|delete) +(\w+)", listed), [("update", "Code")])
        self.assertEqual(self.do("release $F dead-letters"), "1 back in the queue.\n")
        self.minutes(1)
        self.assertEqual(self.rows(), ['  {"order_id": "5", "total": "5.50", "note": "BREAK"}'])

    def test_past_the_limit_of_the_day_it_pauses_and_still_takes_everything(self):
        self.do("new $F --region eastus2 --step works --limit 90")
        self.do("create $F --subscription $S")
        self.assertRegex(self.do("send $F 100 --many 120"), r"^200 x 120 in ")
        self.minutes(4)
        self.assertRegex(self.do("look $F"), r"(?m)^Paused: ")
        before = len(self.place_rows())
        self.assertTrue(0 < before < 120)
        self.do("resume $F")
        self.minutes(4)
        self.assertEqual(len(self.place_rows()), 120)

    def test_the_step_that_breaks_really_kills_the_program(self):
        program = f"{first_run.STEPS['breaks']}\nclean({{'note': 'break'}})\nprint('still here')"
        done = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (1, "", ""))

    def test_a_page_read_by_a_browser_in_the_container(self):
        page = mock.MagicMock(url="https://example.com/")
        page.title.return_value = "Example Domain"
        play = mock.MagicMock()
        play.return_value.__enter__.return_value.chromium.launch.return_value.new_page.return_value = page
        self.enterContext(mock.patch.dict(sys.modules, {"playwright": types.ModuleType("playwright"),
                                                        "playwright.sync_api": types.SimpleNamespace(sync_playwright=play)}))
        self.do("new $F --region eastus2 --shape browser --step works")
        self.assertRegex(self.do("create $F --subscription $S"), r"(?m)^create  Container job +racky-shop-orders: Runs A page, then stops\. Starts from the public Playwright image$")
        for _ in range(4):
            self.host.minute()
            container.run(self.cloud, self.root / "containers")
        self.assertEqual(self.rows("page-table"), ['  {"address": "https://example.com/", "title": "Example Domain"}'])

    def test_once_a_day_with_the_long_step_in_the_container(self):
        self.do("new $F --region eastus2 --shape daily --at 06:00 --zone America/New_York")
        self.assertNotIn("(public)", self.do("create $F --subscription $S"))
        self.until_new_york(6)
        self.host.doors.clock()
        for _ in range(8):
            self.host.work()
            container.run(self.cloud, self.root / "containers")
        self.assertRegex(self.do("look $F"), r"(?m)^Run 1: done, rates done, right done, rates-table done$")


class Checklist(unittest.TestCase):
    def test_every_command_in_it_exists(self):
        found = re.findall(r"^first-run (.+)$", CHECKLIST.read_text(encoding="utf-8"), re.M)
        self.assertGreater(len(found), 15)
        for line in found:
            with self.subTest(line):
                first_run._parser().parse_args(line.partition("#")[0].split())

    def test_an_agent_cannot_say_yes(self):
        with mock.patch("sys.stdin", mock.Mock(isatty=lambda: False)), self.assertRaisesRegex(first_run.PlaceError, "^Only a person"):
            first_run._yes(mock.Mock(does="create"))


@contextlib.contextmanager
def elsewhere(hosts):
    """Leva cada endereço de fora para quem responde por ele aqui. Qualquer outro é erro do teste."""
    real = Client._connection

    def connection(client, parts, timeout):
        there = hosts[parts.hostname]
        return real(client, urllib.parse.urlsplit(there) if there else parts, timeout)
    with mock.patch.object(Client, "_connection", connection):
        yield


if __name__ == "__main__":
    unittest.main()
