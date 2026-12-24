"""O caminho de `tests/live/first_run_aws.md` na AWS de mentira: quem o seguir de verdade não acha um passo quebrado."""

from __future__ import annotations

import contextlib
import io
import json
import re
import shlex
import sys
import types
import warnings
from pathlib import Path
from subprocess import run  # guardado aqui: `Case` troca o `subprocess.run` pela `aws` de mentira
from unittest import mock

from tests.fakes.aws import first_run
from tests.fakes.aws.host import Host, nothing_leaves
from tests.fakes.aws.server import REGION
from tests.helpers import FakeServer
from tests.test_aws_deploy import Case

CHECKLIST = Path(__file__).with_name("live") / "first_run_aws.md"
RATES = [{"date": "2026-12-23", "base": "USD", "quote": quote, "rate": rate} for quote, rate in (("BRL", 5.6607), ("EUR", 0.93525))]


class FirstRun(Case):
    def setUp(self) -> None:
        self.enterContext(warnings.catch_warnings(action="ignore", category=ResourceWarning))  # veja `test_aws_engine.py`
        super().setUp()
        bank = self.enterContext(FakeServer(lambda seen: (200, RATES)))
        self.enterContext(nothing_leaves(self.aws, {"api.frankfurter.dev": bank.url}))
        self.host = Host(self.cli, self.folder / "packages")
        self.addCleanup(self.host.close)
        self.addCleanup(lambda: self.assertEqual(self.host.denied, []))
        self.bucket = self.aws.theirs["acme-first-run"] = {}

    def do(self, line: str, answer: str = "yes") -> str:
        """Um comando como a pessoa escreve. Devolve o que apareceu na tela."""
        said = io.StringIO()
        words = [str(self.folder / "first") if word == "FOLDER" else word for word in line.split()]
        with mock.patch("builtins.input", return_value=answer), contextlib.redirect_stdout(said):
            self.code = first_run.main(words, self.deployer)
        return said.getvalue()

    def lines(self, folder: str) -> list[str]:
        """As linhas dos arquivos que o pipeline gravou no bucket da pessoa."""
        return [line for name, (body, *_) in sorted(self.bucket.items()) if name.startswith(f"{folder}/") for line in body.decode().split()]

    def test_the_whole_way(self) -> None:
        self.assertIn("acme: account 123456789012, as ana@acme.com", self.do("accounts"))
        self.do(f"new FOLDER --bucket acme-first-run --region {REGION}")
        self.assertIn("Lambda           racky-first-run-receive: Takes events from Webhook (public)", self.do("plan FOLDER --profile acme"))
        self.assertIn("Nothing changed.", self.do("create FOLDER --profile acme", answer="no"))
        self.assertEqual(self.standing(), [])
        self.assertRegex(self.do("create FOLDER --profile acme"), r"Checking that it answers\nDone in \d+ seconds\.\n$")
        kept = self.folder / "first/made.json"
        self.assertEqual(kept.stat().st_mode & 0o777, 0o600)

        sent = [self.do(f"send FOLDER {what}") for what in ("1", "1", "2 --wrong", "3 --large")]
        self.assertEqual(sent, ["200\n", "200\n", "401\n", "200\n"])
        self.host.minutes(6)
        self.assertEqual([line[:6] for line in self.lines("orders-file")], ["order_", "1,1.50", "3,3.50"])
        self.assertEqual(len(self.lines("rates-file")), 3)
        self.assertIn("orders-file: 2 rows", self.do("look FOLDER"))

        self.do("pause FOLDER")
        self.assertEqual(self.do("send FOLDER 4"), "200\n")
        self.host.minutes(6)
        self.assertEqual(len(self.lines("orders-file")), 3)
        self.do("resume FOLDER")
        self.host.minutes(6)
        self.assertEqual(len(self.lines("orders-file")), 4)

        self.assertIn("keep    DynamoDB", self.do("remove FOLDER"))
        self.assertEqual(self.standing(), ["racky-first-run-data"])
        self.assertIn("nothing was created", self.do("look FOLDER"))
        self.assertEqual(self.code, 1)
        self.do("create FOLDER --profile acme")
        self.assertRegex(self.do("remove FOLDER --data"), r"Every file and the table are erased for good\.[\s\S]*Removed\.\n$")
        self.assertEqual((self.standing(), self.aws.objects, self.aws.parameters), ([], {}, {}))

    def test_an_order_that_kills_the_program_until_the_step_is_repaired(self) -> None:
        self.do(f"new FOLDER --bucket acme-first-run --region {REGION}")
        self.do("create FOLDER --profile acme")
        self.assertEqual(self.do("send FOLDER 5 --note break"), "200\n")
        self.host.minutes(6)
        self.assertNotIn("Incident", self.do("look FOLDER"))
        self.host.minutes(6)
        self.do("send FOLDER 6")
        self.host.minutes(2)
        self.assertIn("Incident, open: Orders sent something that stops the program.", self.do("look FOLDER"))
        self.assertEqual([line[:6] for line in self.lines("orders-file")], ["order_", "6,6.50"])

        self.do(f"new FOLDER --bucket acme-first-run --region {REGION} --step works")
        listed = re.findall(r"^(create|update|delete) +(\S+)", self.do("create FOLDER --profile acme"), re.MULTILINE)
        self.assertEqual(listed, [("update", "Code")])
        self.assertEqual(self.do("release FOLDER"), "Orders sent something that stops the program: 1 sent back\n")
        self.host.minutes(6)
        self.assertIn("5,5.50,BREAK", self.lines("orders-file")[-1])

    def test_what_closes_when_an_alarm_rings(self) -> None:
        self.do(f"new FOLDER --bucket acme-first-run --region {REGION}")
        self.do("create FOLDER --profile acme")
        with self.assertLogs():
            self.host.alarm("Money")
        self.do("send FOLDER 1")
        self.host.minutes(3)
        self.assertRegex(self.do("look FOLDER"), r"^Queue: \d+ waiting, 0 working, 0 given up\nPaused: cost\n")
        self.assertEqual(self.lines("orders-file"), [])
        with self.assertLogs():
            self.host.alarm("Flood")
        self.assertEqual(self.do("send FOLDER 2"), "403\n")
        self.do("resume FOLDER")
        self.assertEqual(self.do("send FOLDER 2"), "200\n")
        self.host.minutes(6)
        self.assertEqual([line[:6] for line in self.lines("orders-file")], ["order_", "1,1.50", "2,2.50"])

    def test_the_steps_it_writes(self) -> None:
        """O que para o programa para mesmo, sem erro nenhum para o motor anotar; e os pacotes vão só com o passo que os usa."""
        program = f"{first_run.STEPS['breaks']}\nclean({{'note': 'break'}})\nprint('still here')"
        broken = run([sys.executable, "-c", program], capture_output=True, text=True)
        self.assertEqual((broken.returncode, broken.stdout, broken.stderr), (1, "", ""))
        self.cli.wheels = {"pydantic/__init__.py": "x = 1\n"}
        self.do(f"new FOLDER --bucket acme-first-run --region {REGION} --step packages")
        self.assertIn("with the packages of requirements.txt", self.do("create FOLDER --profile acme"))
        self.do(f"new FOLDER --bucket acme-first-run --region {REGION} --step works")
        self.assertNotIn("with the packages", self.do("plan FOLDER --profile acme"))

    def test_a_container_and_a_browser(self) -> None:
        page = mock.MagicMock(url="https://example.com/")
        page.title.return_value = "Example Domain"
        play = mock.MagicMock()
        play.return_value.__enter__.return_value.chromium.launch.return_value.new_page.return_value = page
        self.enterContext(mock.patch.dict(sys.modules, {"playwright": types.ModuleType("playwright"),
                                                        "playwright.sync_api": types.SimpleNamespace(sync_playwright=play)}))
        self.do(f"new FOLDER --bucket acme-first-run --region {REGION} --shape long --step works")
        self.assertIn("racky-first-run-browser: Runs Example page in a browser, up to 20 minutes", self.do("create FOLDER --profile acme"))
        self.host.minutes(36)
        self.assertEqual(self.host.codes[:2], [0, 0])
        rows = [json.loads(line) for name, (body, *_) in self.bucket.items() if name.startswith("long-file/") for line in body.splitlines()]
        self.assertEqual(sorted(row.get("title") or row["currency"] for row in rows), ["BRL", "EUR", "Example Domain"])
        self.do("remove FOLDER --data")
        self.assertEqual(self.standing(), [])

    def test_once_a_day(self) -> None:
        self.do(f"new FOLDER --bucket acme-first-run --region {REGION} --shape daily --at 06:00")
        self.do("create FOLDER --profile acme")
        self.host.minutes(24 * 60 + 5)
        self.assertRegex(self.do("look FOLDER"), r"Run 1: done, rates done, right done, rates-file done")
        self.assertEqual(len(self.lines("rates-file")), 3)

    def test_the_checklist_uses_only_commands_that_exist(self) -> None:
        text = CHECKLIST.read_text("utf-8")
        found = re.findall(r"^first-run (.+)$", text, re.MULTILINE)
        self.assertGreater(len(found), 15)
        for line in found:
            words = shlex.split(line, comments=True)
            self.assertEqual(first_run.parser().parse_args(words).do.__name__, words[0])
