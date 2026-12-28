"""O molde do Azure com o compilador oficial. Precisa do programa `bicep` no PATH: um arquivo só, em github.com/Azure/bicep/releases.

    python3.12 -m unittest tests.live.test_azure_bicep       # confere
    python3.12 -m tests.live.test_azure_bicep write          # depois de mudar infra/: grava o que os outros testes e a pessoa usam

`stack.json` é o que o `az` da pessoa manda, e `repair.json` o pedaço que entra nele com o conserto na nuvem ligado.
`tests/fakes/azure/snapshots/*.json` é cada recurso que o primeiro cria, resolvido pelo próprio Bicep, sem conta nenhuma: é o que o Azure de
mentira responde nos testes de `deploy.py`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from racky import model
from racky.places.azure import planner
from racky.places.azure import names as named
from racky.places.azure.listing import Person
from tests.fakes.azure import shop
from tests.fakes.azure.arm import SUBSCRIPTION
from tests.fakes.azure.cloud import EMAIL, PERSON, TENANT

SNAPSHOTS = Path(__file__).parent.parent / "fakes/azure/snapshots"
TEMPLATES = ("stack", "repair")
CASES: dict[str, dict[str, Any]] = {"live": {}, "browser": shop.PORTAL, "runs": shop.SCHEDULED}


def bicep(folder: Path, *arguments: str) -> str:
    env = {"PATH": os.environ["PATH"], "HOME": str(folder)}
    done = subprocess.run(["bicep", *arguments], cwd=folder, env=env, capture_output=True, text=True, timeout=120)
    if done.returncode or "Warning" in done.stderr or "Error" in done.stderr:
        raise AssertionError(f"bicep {' '.join(arguments)}\n{done.stdout[-2000:]}{done.stderr[-4000:]}")
    return done.stdout


def infra(at: Path) -> Path:
    return Path(shutil.copytree(planner.INFRA, at / "infra", ignore=shutil.ignore_patterns("__pycache__")))


def compiled(folder: Path, name: str) -> dict[str, Any]:
    bicep(folder, "lint", f"{name}.bicep")
    return json.loads(bicep(folder, "build", f"{name}.bicep", "--stdout"))


def resolved(folder: Path, case: str) -> dict[str, Any]:
    """Os parâmetros que o plano manda e cada recurso que sai deles."""
    pipeline = model.load(shop.folder(folder / case, **CASES[case]))
    files = planner._files(pipeline, SUBSCRIPTION, "eastus2", named.names(SUBSCRIPTION, pipeline.name), Person(PERSON, "User", EMAIL), None)
    given = {name: one["value"] for name, one in json.loads(files["parameters.json"])["parameters"].items()}
    text = "using 'stack.bicep'\n\n" + "\n".join(f"param {name} = {_literal(value)}" for name, value in given.items())
    (folder / f"{case}.bicepparam").write_text(text + "\n", encoding="utf-8")
    bicep(folder, "snapshot", f"{case}.bicepparam", "--mode", "overwrite",
          "--subscription-id", SUBSCRIPTION, "--tenant-id", TENANT, "--location", "eastus2",
          "--deployment-name", named.deployment(pipeline.name, "eastus2"))
    said = json.loads((folder / f"{case}.snapshot.json").read_text(encoding="utf-8"))
    if said["diagnostics"]:
        raise AssertionError(said["diagnostics"])
    return {"parameters": given, "resources": said["predictedResources"], "outputs": said["outputs"]}


def _literal(value: Any) -> str:
    if isinstance(value, dict):
        return "{\n" + "\n".join(f"  {name}: {_literal(one)}" for name, one in value.items()) + "\n}"
    return f"'{value}'" if isinstance(value, str) else json.dumps(value)


@unittest.skipUnless(shutil.which("bicep"), "needs the bicep program in PATH")
class Bicep(unittest.TestCase):
    def setUp(self):
        self.folder = infra(Path(self.enterContext(tempfile.TemporaryDirectory())))

    def test_what_the_person_runs_is_what_the_source_says(self):
        for name in TEMPLATES:
            made, kept = compiled(self.folder, name), json.loads((planner.INFRA / f"{name}.json").read_text(encoding="utf-8"))
            for one in (made, kept):
                _forget(one)
            self.assertEqual(made, kept, name)

    def test_the_other_tests_use_what_the_template_really_creates(self):
        for case in CASES:
            self.assertEqual(resolved(self.folder, case), json.loads((SNAPSHOTS / f"{case}.json").read_text(encoding="utf-8")), case)


def _forget(template: Any) -> None:
    """A versão do compilador e o resumo que ele põe em cada molde."""
    if isinstance(template, dict):
        template.get("metadata", {}).pop("_generator", None)
        for one in template.values():
            _forget(one)


def write() -> None:
    with tempfile.TemporaryDirectory() as at:
        folder = infra(Path(at))
        for name in TEMPLATES:
            made = json.dumps(compiled(folder, name), indent=1, ensure_ascii=False) + "\n"
            (planner.INFRA / f"{name}.json").write_text(made, encoding="utf-8")
        SNAPSHOTS.mkdir(exist_ok=True)
        for case in CASES:
            made = json.dumps(resolved(folder, case), indent=1, ensure_ascii=False) + "\n"
            (SNAPSHOTS / f"{case}.json").write_text(made, encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1:] != ["write"]:
        raise SystemExit("usage: python3 -m tests.live.test_azure_bicep write")
    write()
