"""O motor de verdade andando neste Mac: pergunta ao app, limpa num processo preso, grava no destino, e continua depois de um `kill -9`.

Rodado como programa (`python -m tests.test_mac_engine <casa> <horas>`), este arquivo é o serviço que o teste mata.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from racky import model
from racky.engine import swap
from racky.engine.worker import InProcess
from racky.places import package
from racky.places.mac import keeper
from racky.places.mac.keeper import Keeper
from racky.places.mac.ports import FileVault
from racky.ports import Place
from tests.helpers import FakeServer
from tests.test_mac_sandbox import ROOT, until

ORDERS = 230
LIVE, LONG = {"start": {"every": "1m"}}, {"runs": "job", "timeout": 3600}
HERE = {"connector": "sqlite", "config": {"table": "orders"}}  # o destino é um arquivo deste Mac

SHOP = '''
def fetch(ctx):
    while page := ctx.http.get(f"{ctx.config['url']}/orders", params={"after": ctx.cursor or 0}).json():
        ctx.cursor = page[-1]["id"]
        yield {"orders": page}
'''
TABLE = '''
from racky import values

def write(ctx, rows):
    ctx.http.post(f"{ctx.config['url']}/table", json=values.plain(rows))
'''
STEPS = '''
def clean(row):
    return {**row, "more": row["total"] * 2}
'''


class World:
    """A loja, com os pedidos, e a tabela do destino, que guarda a versão mais nova de cada um. Quem pede `slow` espera até `gate` abrir."""

    def __init__(self) -> None:
        self.table: dict[str, dict] = {}
        self.slow, self.waiting, self.gate = "", threading.Event(), threading.Event()

    def answer(self, seen) -> tuple:
        if seen.path == self.slow:
            self.waiting.set()
            self.gate.wait(40)
        if seen.path == "/orders":
            after = int(seen.query["after"])
            return 200, [{"id": n, "total": f"{n}.50"} for n in range(after + 1, min(after + 50, ORDERS) + 1)]
        for row in seen.json():
            if row["_v"] > self.table.get(row["order_id"], {"_v": 0})["_v"]:
                self.table[row["order_id"]] = row
        return 200, {}


def write(folder: Path, files: dict[str, object]) -> None:
    for name, content in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(content if isinstance(content, str) else json.dumps(content))


def rows(place: Place) -> dict[str, float]:
    """O que o destino `sqlite` gravou nas tabelas deste lugar."""
    try:
        with contextlib.closing(sqlite3.connect(f"file:{place.info['tables']}?mode=ro", uri=True)) as db:
            return dict(db.execute("SELECT order_id, more FROM orders"))
    except sqlite3.OperationalError:  # ainda não há arquivo, ou não há tabela
        return {}


@unittest.skipUnless(sys.platform == "darwin", "the sandbox is part of macOS")
class ThisMac(unittest.TestCase):
    """Uma casa do Racky vazia, a loja, e um pipeline de verdade para pôr a andar."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.home)
        self.world = World()
        self.server = self.enterContext(FakeServer(self.world.answer))
        self.addCleanup(self.world.gate.set)
        self.server._server.handle_error = lambda *_: None  # um passo morto larga a conexão no meio
        self.enterContext(mock.patch.object(keeper.log, "disabled", True))
        self.enterContext(mock.patch.object(keeper, "CLOSING", 0.2))
        self.keepers: list[Keeper] = []
        self.asked: list[str] = []
        self.enterContext(DEVELOPING)
        self.url = self.server.url.replace("127.0.0.1", "shop.localhost")
        app = {"racky": 1, "logo": "x", "hosts": [self.url.removeprefix("http://")], "settings": [{"name": "url", "title": "Address"}]}
        write(self.home / "code", {
            "connectors/shop/connector.json": {**app, "app": "shop", "title": "Shop", "asks": {"every": "1m"}, "gives": {"orders": {
                "key": ["order_id"], "fields": {"order_id": {"from": "id", "type": "id", "needed": True}, "total": {"type": "money"}}}}},
            "connectors/shop/connector.py": SHOP,
            "connectors/table/connector.json": {**app, "app": "table", "title": "Table", "writes": {"how": ["merge"]}},
            "connectors/table/connector.py": TABLE,
            "steps/clean.py": STEPS})

    def pipeline(self, mode: str, changes: dict[str, dict], folder: str = "code", name: str = "shop-orders") -> model.Pipeline:
        """Da loja para a tabela, passando por um passo. `changes`: o que muda em cada nó."""
        later = time.strftime("%H:%M", time.gmtime(time.time() + 12 * 3600))  # nenhum teste espera pela hora marcada, nem com o relógio adiantado
        config, when = {"url": self.url}, {"zone": "UTC", "schedule": {"at": later}} if mode == "runs" else {}
        nodes = [{"id": "shop", "kind": "source", "connector": "shop", "config": config},
                 {"id": "clean", "kind": "step", "after": ["shop"], "code": "steps/clean.py"},
                 {"id": "table", "kind": "destination", "after": ["clean"], "connector": "table", "key": ["order_id"], "config": config}]
        write(self.home / folder, {"pipeline.json": {"racky": 1, "name": name, "place": "mac", "mode": mode, **when,
                                                     "nodes": [{**node, **changes.get(node["id"], {})} for node in nodes]}})
        return model.load(self.home / folder)

    def keeper(self, **options) -> Keeper:
        self.keepers.append(Keeper(self.home, FileVault(self.home / "vault"), **options))
        self.addCleanup(self.keepers[-1].close)
        return self.keepers[-1]

    def everything_arrived(self, times: Decimal = Decimal(2)) -> None:
        self.assertTrue(until(lambda: len(self.world.table) == ORDERS, 30), f"{len(self.world.table)} of {ORDERS}")
        self.assertEqual({key: Decimal(row["more"]) for key, row in self.world.table.items()},
                         {str(n): Decimal(f"{n}.50") * times for n in range(1, ORDERS + 1)})


class RealEngine(ThisMac):
    def computers(self, job, wanted):
        """No lugar de um computador do Racky."""
        self.asked.append(job["node"]["id"])
        yield from InProcess().run(job)

    def finished(self, here: keeper.Local, run: int) -> dict:
        """A corrida, quando ela terminar."""
        self.assertTrue(until(lambda: here.engine.runs.read(run)["state"] == "done"), here.engine.runs.read(run))
        return here.engine.runs.read(run)

    def test_live(self):
        for shop in ({}, {"runs": "browser"}):
            with self.subTest(**shop):
                self.world.table.clear()
                shutil.rmtree(self.home / "pipelines", ignore_errors=True)
                here = self.keeper(computers=self.computers).start(self.pipeline("live", {"shop": {**LIVE, **shop}}))
                self.everything_arrived()
                self.assertIsNone(here.problem)
                here.close()
        self.assertEqual(self.asked, ["shop"])

    def test_the_tables_of_this_mac(self):
        """Do app até um arquivo deste Mac, com o conector SQLite de verdade: nem o destino está fora daqui."""
        here = self.keeper().start(self.pipeline("live", {"shop": LIVE, "table": HERE}))
        self.assertTrue(until(lambda: len(rows(here.place)) == ORDERS, 30), len(rows(here.place)))
        self.assertEqual(rows(here.place), {str(n): 2 * n + 1 for n in range(1, ORDERS + 1)})

    def test_a_step_reads_the_rows_kept_from_a_source(self):
        """`"keep": true`: o motor escreve o arquivo aqui fora, e o processo preso consegue abrir."""
        write(self.home / "code", {"steps/clean.py": "def clean(row, ctx): return {**row, 'more': len(ctx.rows('shop'))}"})
        self.keeper().start(self.pipeline("live", {"shop": {**LIVE, "keep": True}}))
        self.assertTrue(until(lambda: len(self.world.table) == ORDERS, 30), len(self.world.table))
        self.assertEqual(max(int(row["more"]) for row in self.world.table.values()), ORDERS)

    def test_a_run_with_long_work_and_a_browser(self):
        here = self.keeper(computers=self.computers).start(self.pipeline("runs", {"shop": {"runs": "browser"}, "clean": LONG}))
        self.finished(here, here.engine.start_run("person"))
        self.everything_arrived()
        self.assertEqual(self.asked, ["shop"])

    def test_racky_closed_in_the_middle_of_a_run(self):
        """O que estava no meio continua na próxima vez, e fechar o Racky não conta como erro de nenhum passo."""
        for slow, shop in (("/table", {}), ("/orders", LONG)):
            with self.subTest(slow):
                self.world.slow = slow
                self.world.waiting.clear()
                self.world.gate.clear()
                pipeline = self.pipeline("runs", {"shop": shop})
                first = self.keeper()
                run = first.start(pipeline).engine.start_run("person")
                self.assertTrue(self.world.waiting.wait(30))
                first.close()
                self.world.gate.set()
                run = self.finished(self.keeper(now=lambda: time.time() + 61).start(pipeline), run)
                self.assertEqual([node["tries"] for node in run["nodes"].values()], [0, 0, 0])
                self.everything_arrived()
                self.keepers.pop().close()

    def test_a_fix_approved_while_it_runs(self):
        """O motor abre o código novo numa pasta dele: é de lá que o processo preso passa a ler, e o que mudou nos nós já vale."""
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.home)))  # é onde o motor abre
        here = self.keeper(computers=self.computers).start(self.pipeline("runs", {}), version="first")
        shutil.copytree(self.home / "code", self.home / "fixed")
        write(self.home / "fixed", {"steps/clean.py": STEPS.replace("* 2", "* 3")})
        content = package.files(self.pipeline("runs", {"shop": {"runs": "browser"}}, "fixed"), "mac")
        swap.publish(here.place, content, by="app", why="Fix the total", now=time.time())
        self.finished(here, here.engine.start_run("person"))
        self.everything_arrived(times=Decimal(3))
        self.assertEqual(self.asked, ["shop"])

    def test_a_service_killed_in_the_middle(self):
        self.pipeline("live", {"shop": LIVE})
        for hours in range(3):
            service = subprocess.Popen([sys.executable, "-B", "-m", "tests.test_mac_engine", str(self.home), str(hours)],
                                       cwd=ROOT, stdin=subprocess.PIPE)
            with contextlib.closing(service.stdin):
                try:
                    if hours < 2:
                        before = len(self.world.table)   # num Mac lento a primeira vida pode ter gravado tudo antes de alguém olhar
                        self.assertTrue(until(lambda: len(self.world.table) > before or before == ORDERS, 30), f"{before} before")
                    else:
                        self.everything_arrived()
                finally:
                    service.kill()
                    service.wait()


# O app e o destino de mentira moram neste Mac, onde um passo de verdade nunca chega.
DEVELOPING = mock.patch.dict(os.environ, {"RACKY_CONTROL_DEV": "1"})


def serve(home: Path, hours: int) -> None:
    """Cada vida do serviço começa uma hora depois da outra: o que a anterior tinha na mão já venceu."""
    with DEVELOPING:
        Keeper(home, FileVault(home / "vault"), now=lambda: time.time() + hours * 3600).start(model.load(home / "code"))
        sys.stdin.read()


if __name__ == "__main__":
    serve(Path(sys.argv[1]), int(sys.argv[2]))
