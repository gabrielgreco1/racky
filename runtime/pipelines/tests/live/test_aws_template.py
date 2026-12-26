"""Os moldes contra o cfn-lint, que traz o esquema que a AWS publica de cada recurso, em três regiões."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path

from racky.places.aws import template
from tests.fakes.aws import live, shop
from tests.fakes.aws.server import ACCOUNT, REGION
from tests.test_aws_template import ENGINE, large

DAILY = {"mode": "runs", "schedule": {"at": "02:30", "zone": "America/New_York", "days": "weekdays"}, "nodes": {"shop": {"start": None}}}
# I3011 pede proteção para quando a AWS troca um recurso que guarda dados: aqui essa troca é recusada antes, em `cloudformation.py`.
LINT = ["cfn-lint", "--regions", "us-east-1", "sa-east-1", "eu-west-1", "--include-checks", "I", "--ignore-checks", "I3011", "--"]


def shapes(folder: Path) -> Iterator[template.Here]:
    """Cada forma que um pipeline pode ter: ao vivo, com contêiner, com hora marcada, numa conta pequena e o maior que faz sentido."""
    for changes in ({}, {"nodes": shop.LONG}, DAILY, {"nodes": {"shop": {"start": {"every": "15m"}}}}):
        for room in (True, False):
            yield template.Here(shop.folder(folder, **changes), ACCOUNT, REGION, ENGINE, room)
    yield template.Here(large(), ACCOUNT, REGION, ENGINE, True)


@unittest.skipIf(live.missing(), live.missing())
class Lint(unittest.TestCase):
    def test_nothing_to_say_about_any_shape(self) -> None:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="racky-live-")))
        files = []
        for number, here in enumerate(shapes(folder / "shop")):
            for stack in (template.data(here), template.app(here)):
                files.append(folder / f"{number}-{stack.name}.json")
                files[-1].write_text(stack.body(), encoding="utf-8")
        done = subprocess.run(["uvx", "--python", "3.12", "--from", live.CFN_LINT, *LINT, *map(str, files)], capture_output=True, text=True,
                              timeout=300, env=live.clean_env(folder / "home"))
        self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)


if __name__ == "__main__":
    unittest.main()
