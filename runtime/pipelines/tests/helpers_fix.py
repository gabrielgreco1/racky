"""Um pipeline de verdade que quebra: um site e uma API de mentira neste Mac, o motor de verdade e o processo preso. Para `harness.judge` e `fix.py`."""

from __future__ import annotations

import json
import os
import time
import unittest
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from unittest import mock

from racky import model
from racky.control import story
from racky.control.folder import spread, theirs
from racky.control.parts import Parts
from racky.engine.core import Engine
from racky.places import mac, package
from racky.places.mac.ports import FileVault
from racky.places.mac.sandbox import Sandboxed
from tests.helpers import FakeServer
from tests.helpers_control import pipeline

DEVELOPING = mock.patch.dict(os.environ, {"RACKY_CONTROL_DEV": "1"})
HOTELS = ("Aurora", "Baltic", "Cedar", "Dune", "Elm", "Fjord", "Grove", "Harbor", "Iris", "Juniper")
WORDS = {"Delivered": "DELIVERED", "On the way": "IN_TRANSIT", "Late": "LATE"}
SITE = '''import re

WORDS = {"Delivered": "DELIVERED", "On the way": "IN_TRANSIT", "Late": "LATE"}


def fetch(ctx):
    page = ctx.http.get("@/hotels").text
    for code, name, status, price in re.findall(r\'<li data-id="(.+?)"><b>(.+?)</b><i>(.+?)</i><span class="price">(.+?)</span>\', page):
        yield {"prices": [{"code": code, "name": name, "status": WORDS[status], "price": price}]}
    if "price" not in page:
        raise RuntimeError("The page has no prices.")
'''
API = '''def fetch(ctx):
    answer = ctx.http.get("@/orders", params={"since": ctx.cursor or "0"}).json()
    ctx.cursor = answer["now"]
    yield {"orders": answer["data"]}
'''
STEP = '''import datetime as dt


def add_days(row, ctx):
    promised = dt.datetime.strptime(row["promised"], "%Y-%m-%d").date()
    return {**row, "promised": promised, "days": (promised - dt.date(2026, 12, 1)).days}
'''


class Broken:
    """`mode` runs: um site com preços, lido inteiro. live: pedidos que chegam por busca, com um passo que lê uma data."""

    def __init__(self, test: unittest.TestCase, parts: Parts, *, mode: str = "runs", code: str = SITE, step: str = STEP, name: str = "hotel-prices",
                 nodes: Any = None, gives: Any = None):
        test.enterContext(DEVELOPING)
        self.server = test.enterContext(FakeServer(lambda seen: self.answer(seen)))
        self.answer: Callable[[Any], tuple] = lambda seen: (404, "")
        self.parts, self.name = parts, name
        self.url = self.server.url.replace("127.0.0.1", "shop.localhost")
        host = self.url.removeprefix("http://")
        prices = {"key": ["code"], "fields": {"code": {"type": "id", "needed": True}, "name": {"type": "text"}, "status": {"type": "text"},
                                              "price": {"type": "money"}}}
        orders = {"key": ["order_id"], "fields": {"order_id": {"from": "id", "type": "id", "needed": True}, "total": {"type": "money"},
                                                  "promised": {"type": "text"}}}
        app = {"racky": 1, "app": "shop", "title": "Shop", "logo": "shop", "kind": "site" if mode == "runs" else "app", "hosts": [host],
               "asks": {"every": "15m"}, "gives": gives or ({"prices": prices} if mode == "runs" else {"orders": orders})}
        middle = [{"id": "above-zero", "title": "Above zero", "kind": "check", "after": ["shop"],
                   "rules": [{"rule": "above", "field": "price", "value": 0}]}] if mode == "runs" else \
            [{"id": "add-days", "title": "Add days", "kind": "step", "after": ["shop"], "code": "steps/days.py"}]
        source = {"id": "shop", "title": "Shop", "kind": "source", "connector": "shop", **({} if mode == "runs" else {"start": {"every": "15m"}})}
        table = {"id": "table", "title": "Table", "kind": "destination", "after": [middle[0]["id"]], "connector": "sqlite",
                 "config": {"table": "rows", "file": str(Path(parts.home).resolve() / "rows.sqlite3")}, "key": ["code" if mode == "runs" else "order_id"]}
        self.folder = pipeline(parts, name, mode=mode, nodes=nodes or [source, *middle, table], **({"schedule": {"at": "06:00"}} if mode == "runs" else {}),
                               files={"connectors/shop/connector.json": app, "connectors/shop/connector.py": code.replace("@", self.url),
                                      "steps/days.py": step})
        self.home = Path(parts.home).resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        self.clock = parts.now
        self.clock.at = time.time()
        self.place = mac.place(name, self.home / "places", FileVault(self.home / "vault"), parts.now)
        test.addCleanup(mac.close, self.place)
        self.sandbox = Sandboxed(self.home / "scratch", tables=str(self.home / "rows.sqlite3"))
        test.addCleanup(self.sandbox.close)
        self.load(self.packed())
        parts.watch.place.side_effect = lambda _: self.place
        parts.changes.running.side_effect = lambda _: self.running

    def packed(self) -> dict[str, bytes]:
        """A pasta do pipeline como o pacote a leva, só o que é dele."""
        return {file: data for file, data in package.files(model.draft(self.folder)[0], "mac").items() if theirs(file)}

    def load(self, content: Mapping[str, bytes]) -> None:
        self.running = dict(content)
        folder = self.home / f"live-{package.version(self.running)}"
        spread(self.running, folder)
        self.pipeline = model.load(folder)
        self.engine = Engine(self.place, self.pipeline, self.sandbox, self.parts.now)

    def drain(self) -> None:
        story._drain(self.engine, self.place, self.pipeline, self.clock)

    def run(self) -> dict[str, Any]:
        self.clock.at += 3600
        number = self.engine.start_run("test")
        self.drain()
        return self.engine.runs.read(number)

    def poll(self) -> None:
        self.clock.at += 3600
        self.place.queue.send([{"t": "poll", "source": "shop", "slot": str(int(self.clock.at))}])
        self.drain()

    def incidents(self) -> dict[str, dict[str, Any]]:
        return {doc.key: doc.data for doc in self.place.state.list("incident") if doc.data["state"] == "open"}

    def edit(self, *pairs: tuple[str, str], file: str = "pipeline/connectors/shop/connector.py") -> dict[str, bytes]:
        """O pacote que roda com estas trocas."""
        text = self.running[file].decode()
        for old, new in pairs:
            assert old in text, old
            text = text.replace(old, new)
        return {**self.running, file: text.encode()}

    def redesign(self, change: Callable[[dict[str, Any]], Any], file: str = "pipeline/pipeline.json") -> dict[str, bytes]:
        data = json.loads(self.running[file])
        change(data)
        return {**self.running, file: json.dumps(data).encode()}


def site(prices: Mapping[str, float], *, status: Mapping[str, str] = {},
         item: str = '<li data-id="{id}"><b>{name}</b><i>{status}</i><span class="price">{price:.2f}</span></li>') -> str:
    return "<ul>" + "".join(item.format(id=f"h-{at:03}", name=name, status=status.get(name, list(WORDS)[at % 3]), price=price)
                            for at, (name, price) in enumerate(prices.items())) + "</ul>"


__all__ = ["API", "Broken", "DEVELOPING", "HOTELS", "SITE", "STEP", "site"]
