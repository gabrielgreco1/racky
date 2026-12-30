"""O caminho de `tests/live/first_run_gcp.md` no Google de mentira: quem o seguir de verdade não acha um passo quebrado."""

import contextlib
import io
import json
import logging
import re
import shlex
import sys
import types
import unittest
from pathlib import Path
from subprocess import run  # guardado aqui: `Case` troca o `subprocess.run` pelo `gcloud` de mentira
from unittest import mock

from tests.fakes.gcp import first_run
from tests.fakes.gcp.case import Case
from tests.fakes.gcp.cloud import AGENT
from tests.fakes.gcp.containers import nothing_leaves
from tests.fakes.gcp.server import NUMBER, PROJECT
from tests.helpers import FakeServer

CHECKLIST = Path(__file__).with_name("live") / "first_run_gcp.md"
BUCKET = f"{NUMBER}-racky-first-run"
RATES = [{"date": "2026-12-23", "base": "USD", "quote": quote, "rate": rate} for quote, rate in (("BRL", 5.6607), ("EUR", 0.93525))]


class FirstRun(Case):
    def setUp(self):
        super().setUp()
        self.cloud.containers.real = True
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.addCleanup(lambda: self.assertEqual(self.cloud.broken, []))
        bank = self.enterContext(FakeServer(lambda _: (200, RATES)))
        self.enterContext(nothing_leaves(self.cloud, {"api.frankfurter.dev": bank.url}))

    def do(self, line, answer="yes"):
        """Um comando como a pessoa escreve. Devolve o que apareceu na tela."""
        said = io.StringIO()
        words = [str(self.root / "first") if word == "FOLDER" else word for word in line.replace("PROJECT", f"--project {PROJECT}").split()]
        with mock.patch("builtins.input", return_value=answer), contextlib.redirect_stdout(said):
            self.code = first_run.main(words, self.deployer)
        return said.getvalue()

    def minutes(self, many=1):
        for _ in range(many * 6):
            self.cloud.sleep(10)
            self.cloud.containers.work_jobs()

    def standing(self):
        return sorted(key for key in self.cloud.things if AGENT not in key and key != "databases/(default)")

    def rows(self, destination):
        return [json.loads(line) for line in self.do(f"rows FOLDER {destination}").splitlines()]

    def test_the_whole_way(self):
        self.assertIn("demo-project: Demo project, as ana@acme.com", self.do("accounts"))
        self.do("new FOLDER")
        self.assertRegex(self.do("plan FOLDER PROJECT"), r"Web address +/in/orders: Open to the internet, for what Webhook sends.*\(public\)")
        self.assertIn("Nothing changed.", self.do("create FOLDER PROJECT", answer="no"))
        self.assertEqual(self.standing(), [])
        self.assertRegex(self.do("create FOLDER PROJECT"), r"Waiting for the clock to wake the pipeline.*\nDone in \d+ seconds\.\n$")
        self.assertEqual((self.root / "first/made.json").stat().st_mode & 0o777, 0o600)
        self.minutes()

        sent = [self.do(f"send FOLDER {what}")[:3] for what in ("1", "1", "2 --wrong", "3 --large")]
        self.assertEqual(sent, ["200", "200", "401", "200"])
        self.minutes(6)
        self.assertEqual(sorted(row["order_id"] for row in self.rows("orders-file")), ["1", "3"])
        self.assertEqual(sorted(row["currency"] for row in self.rows("rates-file")), ["BRL", "EUR"])
        self.assertIn("orders-file: 2 rows", self.do("look FOLDER"))

        self.do("pause FOLDER")
        self.assertEqual(self.do("send FOLDER 4")[:3], "200")
        self.minutes(3)
        self.assertIn("Paused: person", self.do("look FOLDER"))
        self.assertEqual(len(self.rows("orders-file")), 2)
        self.do("resume FOLDER")
        self.minutes(3)
        self.assertEqual(len(self.rows("orders-file")), 3)

        self.assertRegex(self.do("remove FOLDER"), r"keep +Cloud Storage[\s\S]*Kept: Cloud Storage")
        self.assertEqual(self.standing(), [f"b/{BUCKET}"])
        self.do("create FOLDER PROJECT")
        self.minutes()
        self.assertEqual(len(self.rows("orders-file")), 3)  # os dados que ficaram
        self.assertRegex(self.do("remove FOLDER --data"), r"Every file is erased for good[\s\S]*Kept: Firestore database[\s\S]*Removed\.\n$")
        self.assertEqual((self.standing(), self.cloud.firestore.databases), ([], {"(default)": {}}))
        self.assertIn("nothing was created", self.do("look FOLDER"))
        self.assertEqual(self.code, 1)

    def test_an_order_that_kills_the_program_until_the_step_is_repaired(self):
        self.do("new FOLDER")
        self.do("create FOLDER PROJECT")
        self.minutes()
        self.assertEqual(self.do("send FOLDER 5 --note break")[:3], "200")
        self.minutes(34)  # três mortes, dez minutos cada
        self.do("send FOLDER 6")
        self.minutes(3)
        self.assertIn("Incident, open: Orders sent something that stops the program.", self.do("look FOLDER"))
        self.assertEqual([row["order_id"] for row in self.rows("orders-file")], ["6"])

        self.do("new FOLDER --step works")
        listed = re.findall(r"^(create|update|delete) +(\S+)", self.do("create FOLDER PROJECT"), re.MULTILINE)
        self.assertEqual(listed, [("update", "Code")])
        self.assertEqual(self.do("release FOLDER"), "Orders sent something that stops the program: 1 sent back\n")
        self.minutes(3)
        self.assertEqual({row["order_id"]: row.get("note") for row in self.rows("orders-file")}, {"5": "BREAK", "6": None})

    def test_code_that_does_not_start(self):
        self.do("new FOLDER")
        self.do("create FOLDER PROJECT")
        self.cloud.containers.breaks = "RuntimeError: broken on purpose"
        self.assertIn("The code did not start in Google Cloud. It wrote: RuntimeError: broken on purpose. The code from before is still running.",
                      self.do("create FOLDER PROJECT --broken"))
        self.cloud.containers.breaks = ""
        self.minutes()
        self.assertEqual(self.do("send FOLDER 1")[:3], "200")

    def test_a_container_and_a_browser(self):
        page = mock.MagicMock(url="https://example.com/")
        page.title.return_value = "Example Domain"
        play = mock.MagicMock()
        play.return_value.__enter__.return_value.chromium.launch.return_value.new_page.return_value = page
        self.enterContext(mock.patch.dict(sys.modules, {"playwright": types.ModuleType("playwright"),
                                                        "playwright.sync_api": types.SimpleNamespace(sync_playwright=play)}))
        self.do("new FOLDER --shape long --step works")
        self.assertRegex(self.do("create FOLDER PROJECT"), r"Cloud Run job .*Runs A page in a browser in a browser for up to 20 minutes")
        self.minutes(8)
        self.assertEqual(sorted(row.get("title") or row["currency"] for row in self.rows("long-file")), ["BRL", "EUR", "Example Domain"])
        self.do("remove FOLDER --data")
        self.assertEqual(self.standing(), [])

    def test_once_a_day(self):
        self.do("new FOLDER --shape daily --at 06:00")
        self.assertNotIn("(public)", self.do("create FOLDER PROJECT"))
        self.minutes(24 * 60 + 5)
        self.assertRegex(self.do("look FOLDER"), r"Run 1: done, rates done, right done, rates-file done")
        self.assertEqual(sorted(row["currency"] for row in self.rows("rates-file")), ["BRL", "EUR"])

    def test_the_step_that_stops_the_program(self):
        """Ele para mesmo, sem erro nenhum para o motor anotar."""
        program = f"{first_run.STEPS['breaks']}\nclean({{'note': 'break'}})\nprint('still here')"
        broken = run([sys.executable, "-c", program], capture_output=True, text=True)
        self.assertEqual((broken.returncode, broken.stdout, broken.stderr), (1, "", ""))

    def test_the_checklist_uses_only_commands_that_exist(self):
        found = re.findall(r"^first-run (.+)$", CHECKLIST.read_text("utf-8"), re.MULTILINE)
        self.assertGreater(len(found), 15)
        for line in found:
            words = shlex.split(line, comments=True)
            self.assertEqual(first_run.parser().parse_args(words).do.__name__, words[0])


if __name__ == "__main__":
    unittest.main()
