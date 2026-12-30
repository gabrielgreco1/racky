"""Mata de verdade, com SIGKILL e a qualquer momento: os processos presos e o serviço inteiro. Nada some, nada dobra, nada fica órfão.

Rodado como programa (`python -m tests.test_mac_chaos <casa>`), este arquivo É o serviço que o teste mata.
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from racky.model import Node, Pipeline
from racky.places import mac
from racky.places.mac.keeper import Keeper
from racky.places.mac.ports import FileVault
from racky.ports import ABSENT, Conflict
from tests.test_mac_sandbox import ROOT, alive, until

NAME = "hotel-prices"
EVENTS = 300
STEP = '''
import random, time

def double(ctx):
    time.sleep(random.random() * 0.02)
    return ctx.config["n"] * 2
'''


class SmallEngine:
    """O que o motor promete, no menor tamanho: olha se já fez, faz no processo preso, grava uma vez e só então confirma."""

    def __init__(self, place, pipeline, code, now):
        self.place, self.pipeline, self.code = place, pipeline, code

    def work(self, messages, deadline):
        for message in messages:
            n = message.body["n"]
            if self.place.state.get("row", str(n)) is None:
                job = {"do": "test", "folder": str(self.pipeline.folder), "file": "step.py", "function": "double", "deadline": deadline,
                       "node": {"id": f"double-{n % 3}", "config": {"n": n}}}
                said = list(self.code.run(job))
                if "error" in said[-1]:
                    self.place.queue.retry(message, 0)
                    continue
                try:
                    self.place.state.put("row", str(n), {"value": said[0]["value"]}, expect=ABSENT)
                except Conflict:  # a mesma mensagem com dois ao mesmo tempo: não pode acontecer nunca
                    self.place.state.add("count", "doubled", {"n": 1})
            self.place.queue.ack(message)

    def tick(self):
        return {}

    def job(self, payload):
        raise NotImplementedError

    def close(self):
        pass


def serve(home: Path) -> None:
    """O serviço: anda até fecharem a entrada, como o de verdade."""
    keeper = Keeper(home, FileVault(home / "vault"), engine=SmallEngine)
    keeper.start(Pipeline(NAME, "mac", "live", folder=home / "code", nodes=tuple(Node(f"double-{n}", "step", "Double") for n in range(3))))
    sys.stdin.read()
    keeper.close()


@unittest.skipUnless(sys.platform == "darwin", "the sandbox is part of macOS")
class Chaos(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.home)
        (self.home / "code").mkdir()
        (self.home / "code" / "step.py").write_text(STEP)

    def ask(self, sql: str):
        """Como o app: outro processo, só leitura, com o serviço escrevendo."""
        with contextlib.closing(sqlite3.connect(f"file:{self.home}/pipelines/{NAME}/state.sqlite3?mode=ro", uri=True, timeout=10)) as db:
            return db.execute(sql).fetchone()[0]

    def rows(self) -> int:
        return self.ask("SELECT count(*) FROM docs WHERE part='row'")

    def service(self) -> subprocess.Popen:
        made = subprocess.Popen([sys.executable, "-B", "-m", "tests.test_mac_chaos", str(self.home)], cwd=ROOT, stdin=subprocess.PIPE)
        self.addCleanup(made.wait)
        self.addCleanup(made.kill)
        self.addCleanup(made.stdin.close)
        return made

    def caged(self, service: subprocess.Popen) -> list[int]:
        found = subprocess.run(["/usr/bin/pgrep", "-P", str(service.pid)], capture_output=True, text=True).stdout.split()
        return [int(pid) for pid in found]

    def test_killed_at_any_moment(self):
        place = mac.place(NAME, self.home, FileVault(self.home / "vault"))
        place.queue.send([{"n": n} for n in range(EVENTS)])
        mac.close(place)
        kills = 0
        for _ in range(4):
            service, before = self.service(), self.rows()
            for step in (5, 20):
                self.assertTrue(until(lambda: self.rows() > before + step, 15), "it does not move")
                for pid in random.sample(cages := self.caged(service), min(2, len(cages))):
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGKILL)
                        kills += 1
                time.sleep(random.random() * 0.03)
            cages = self.caged(service)
            service.kill()
            service.wait()
            self.assertTrue(until(lambda: not any(map(alive, cages))), "a step went on without its service")
        self.assertGreater(kills, 8)
        self.assertLess(self.rows(), EVENTS, "there was still work to interrupt in the last kill")

        last = self.service()
        self.assertTrue(until(lambda: self.rows() == EVENTS and not self.ask("SELECT count(*) FROM messages"), 15))
        started = time.monotonic()
        last.stdin.close()
        self.assertEqual(last.wait(5), 0)
        self.assertLess(time.monotonic() - started, 5)
        with contextlib.closing(sqlite3.connect(f"{self.home}/pipelines/{NAME}/state.sqlite3")) as db:
            rows = {int(key): json.loads(data)["value"] for key, data in db.execute("SELECT key, data FROM docs WHERE part='row'")}
            self.assertEqual(rows, {n: n * 2 for n in range(EVENTS)})
            self.assertEqual(db.execute("SELECT count(*) FROM docs WHERE key='doubled'").fetchone(), (0,))
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        self.assertEqual(os.listdir(self.home / "pipelines" / NAME / "scratch"), [])


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
