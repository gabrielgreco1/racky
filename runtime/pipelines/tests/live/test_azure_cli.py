"""Os comandos que o Racky manda, e os que `first_run_azure.md` pede à pessoa, existem no `az` desta máquina, com as opções que eles usam.

Só pede a ajuda (`az <comando> --help`), com HOME e configuração em pastas vazias: não entra em conta nenhuma, nem olha se alguém já entrou.

    python3 -m unittest tests.live.test_azure_cli
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tests.fakes.azure.cli import COMMANDS

AZ = shutil.which("az")
CHECKLIST = Path(__file__).with_name("first_run_azure.md")


@unittest.skipUnless(AZ, "needs the az program")
class Az(unittest.TestCase):
    def test_has_every_command_and_option(self):
        """O `az` de mentira recusa o que não está em `COMMANDS`, então aqui basta conferir essa lista."""
        self.check({name: options | {"--output"} | (set() if name == "account list" else {"--subscription"})
                    for name, options in COMMANDS.items()})

    def test_has_what_the_checklist_asks_the_person_to_type(self):
        typed: dict[str, set[str]] = {}
        for line in re.findall(r"^az (.+)$", CHECKLIST.read_text(encoding="utf-8"), re.M):
            words = shlex.split(line)
            options = [word for word in words if word.startswith("--")]
            typed.setdefault(" ".join(words[:words.index(options[0])] if options else words), set()).update(options)
        self.assertGreater(len(typed), 8)
        self.check(typed)

    def check(self, commands: dict[str, set[str]]) -> None:
        with tempfile.TemporaryDirectory(prefix="racky-az-") as folder, ThreadPoolExecutor(4) as pool:
            helps = list(pool.map(lambda name: self.help(name, folder), commands))
        for (name, options), said in zip(commands.items(), helps, strict=True):
            with self.subTest(name):
                there = {word for line in re.findall(r"^    (-.+)$", said, re.M) for word in re.match(r"(?:--?[\w-]+ ?)+", line)[0].split()}
                self.assertLessEqual(options, there)

    def help(self, name: str, folder: str) -> str:
        env = {"PATH": os.environ["PATH"], "HOME": folder, "AZURE_CONFIG_DIR": f"{folder}/azure", "AZURE_CORE_COLLECT_TELEMETRY": "no",
               "AZURE_CORE_NO_COLOR": "yes", "AZURE_EXTENSION_USE_DYNAMIC_INSTALL": "no"}
        done = subprocess.run([AZ, *name.split(), "--help"], env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout


if __name__ == "__main__":
    unittest.main()
