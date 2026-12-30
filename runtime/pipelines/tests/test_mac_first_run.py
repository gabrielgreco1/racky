"""A vida inteira de dois pipelines neste Mac, um ao vivo e um de corridas: do sim da pessoa até apagar, com o serviço morto no meio de cada parte.

Rodado como programa (`python -m tests.test_mac_first_run <casa> <vida>`), este arquivo é o serviço que o teste mata: recebe um pedido por linha,
como o app faz, e guarda o registro do que ligou, como o serviço de verdade.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
import unittest
from dataclasses import asdict
from pathlib import Path

from racky import model
from racky.places import mac
from racky.places.base import Approval, Deployment
from racky.places.mac.deploy import MacDeployer, _deployment
from racky.places.mac.keeper import Keeper
from racky.places.mac.ports import FileVault
from tests.test_mac_engine import HERE, LIVE, ORDERS, ThisMac, rows
from tests.test_mac_sandbox import ROOT, until

HOUR = 3600  # cada vida do serviço começa uma hora depois da outra: o que a anterior tinha na mão já venceu


class Service:
    """O serviço local, no menor tamanho."""

    def __init__(self, home: Path, life: int):
        self.home, self.now = home, lambda: time.time() + life * HOUR
        self.keeper = Keeper(home, FileVault(home / "vault"), now=self.now)
        self.places = MacDeployer(self.keeper)

    def record(self, name: str) -> Deployment | None:
        file = self.home / f"{name}.record"
        return _deployment(json.loads(file.read_text())) if file.exists() else None

    def save(self, deployment: Deployment) -> None:
        file = self.home / f"{deployment.pipeline}.record"
        file.with_suffix(".new").write_text(json.dumps(asdict(deployment)))
        file.with_suffix(".new").replace(file)
        self.say({"saved": deployment.state})

    def say(self, answer: object) -> None:
        print(json.dumps(answer), flush=True)

    def create(self, name: str) -> object:
        pipeline, [account] = model.load(self.home / name), self.places.accounts()
        plan = self.places.plan(pipeline, account, self.record(name))
        return asdict(self.places.create(pipeline, plan, Approval(plan.hash, "app", time.time()), {}, lambda text: None, self.save))["state"]

    def remove(self, name: str) -> object:
        plan = self.places.removal(name, self.record(name), True)
        return [item.name for item in self.places.remove(plan, self.record(name), Approval(plan.hash, "app", time.time()), lambda text: None, self.save)]

    def run(self, name: str) -> object:
        return self.keeper.get(name).engine.start_run("person")

    def read(self, name: str) -> object:
        return self.keeper.get(name).engine.runs.read(1)["state"]


class TheWholeLife(ThisMac):
    def setUp(self):
        super().setUp()
        self.life = 0
        self.pipeline("live", {"shop": LIVE})
        shutil.copytree(self.home / "code", self.home / "nightly")
        self.pipeline("runs", {"table": HERE}, "nightly", "nightly")
        (self.home / "code").rename(self.home / "shop-orders")
        self.service = self.open()
        self.addCleanup(lambda: self.kill())

    def open(self) -> subprocess.Popen:
        service = subprocess.Popen([sys.executable, "-B", "-m", "tests.test_mac_first_run", str(self.home), str(self.life)], cwd=ROOT, text=True,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.woke = json.loads(service.stdout.readline())
        return service

    def kill(self) -> None:
        """SIGKILL: nada do que o serviço faria ao fechar acontece."""
        self.service.kill()
        self.service.wait()
        self.service.stdin.close()
        self.service.stdout.close()
        self.assertTrue(until(lambda: not self.caged()), "a step outlived its service")

    def killed(self) -> None:
        self.kill()
        self.life += 1
        self.service = self.open()
        self.assertEqual(self.woke, {})

    def caged(self) -> str:
        """Os processos presos desta casa, na lista do macOS."""
        return "".join(line for line in subprocess.run(["/bin/ps", "-axo", "command="], capture_output=True, text=True).stdout.splitlines()
                       if str(self.home) in line and "inside.py" in line)

    def ask(self, do: str, name: str, *, saves: int | None = None) -> object:
        """`saves`: o serviço morre logo depois de gravar o registro tantas vezes."""
        self.service.stdin.write(json.dumps([do, name]) + "\n")
        self.service.stdin.flush()
        for line in self.service.stdout:
            said = json.loads(line)
            if not isinstance(said, dict):
                return said
            if saves is not None and (saves := saves - 1) == 0:
                self.killed()
                return "killed"
        self.fail("the service died")

    def test_from_the_yes_to_nothing_left(self):
        # Ligar, com uma morte em cada parte
        for saves in (1, 3, 4):
            self.assertEqual(self.ask("create", "shop-orders", saves=saves), "killed")
        self.assertEqual(self.ask("create", "shop-orders"), "ready")
        self.assertEqual(self.ask("create", "nightly", saves=2), "killed")
        self.assertEqual(self.ask("create", "nightly"), "ready")

        # Trabalhar: o serviço morre com o ao vivo no meio, e com a corrida no meio
        self.assertTrue(until(lambda: self.world.table, 30))
        self.killed()
        self.world.slow = "/orders"
        self.world.waiting.clear()
        self.assertEqual(self.ask("run", "nightly"), 1)
        self.assertTrue(self.world.waiting.wait(30))
        self.killed()
        self.assertEqual(self.ask("read", "nightly"), "running")
        self.world.slow = ""
        self.world.gate.set()
        self.everything_arrived()
        self.assertTrue(until(lambda: self.ask("read", "nightly") == "done", 30))
        reading = mac.place("nightly", self.home, FileVault(self.home / "vault"))
        self.addCleanup(mac.close, reading)
        self.assertEqual(rows(reading), {str(n): 2 * n + 1 for n in range(1, ORDERS + 1)})

        # Apagar, com uma morte no meio
        self.assertEqual(self.ask("remove", "nightly", saves=2), "killed")
        self.assertEqual(self.ask("remove", "nightly"), [])
        self.assertFalse(list((self.home / "pipelines" / "nightly").iterdir()))
        self.assertTrue((self.home / "pipelines" / "shop-orders" / "state.sqlite3").exists(), "the other one is untouched")
        self.assertEqual(self.ask("remove", "shop-orders"), [])
        self.assertFalse(list((self.home / "pipelines" / "shop-orders").iterdir()))
        asked = len(self.server.seen)
        self.killed()
        self.assertEqual((len(self.server.seen), self.caged()), (asked, ""), "nothing turns on again")


def serve(service: Service) -> None:
    service.say(service.places.wake())
    for line in sys.stdin:
        do, name = json.loads(line)
        service.say(getattr(service, do)(name))
    service.places.close()


if __name__ == "__main__":
    serve(Service(Path(sys.argv[1]), int(sys.argv[2])))
