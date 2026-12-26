"""Base dos testes de conector: roda o conector como o motor roda, com os endereços do app levados para um servidor de mentira.

    class ShopifyTests(LibraryCase):
        app = "shopify"
        def test_pages(self):
            with FakeServer(answer) as server, self.at({"acme.myshopify.com": server}):
                got = self.call("fetch", access={"values": {"shop": "acme"}})
                self.assertEqual(got.rows("orders")[0]["order_id"], "1")
"""

from __future__ import annotations

import contextlib
import json
import types
import unittest
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest import mock

from racky import clean, http, model
from racky.engine import worker
from racky.engine.worker import InProcess


@dataclass
class Got:
    connector: model.Connector
    pages: list[dict[str, Any]] = field(default_factory=list)
    value: Any = None
    error: dict[str, Any] | None = None
    log: list[str] = field(default_factory=list)
    done: dict[str, Any] | None = None

    @property
    def cursor(self) -> Any:
        return self.pages[-1]["cursor"] if self.pages else None

    def raw(self, table: str) -> list[dict[str, Any]]:
        """Os itens crus de uma tabela, de todas as páginas ou do valor de `rows`."""
        places = [page["tables"] for page in self.pages] or [self.value or {}]
        return [row for tables in places for row in (tables.get(table) or {}).get("rows") or ()]

    def rows(self, table: str) -> list[dict[str, Any]]:
        """Já com nome, tipo e limpeza de `gives`."""
        return [clean.item(raw, self.connector.gives[table]["fields"])[0] for raw in self.raw(table)]


class LibraryCase(unittest.TestCase):
    app = ""
    maxDiff = 4000

    @property
    def folder(self) -> Path:
        return model.LIBRARY / self.app

    def connector(self) -> model.Connector:
        return model.connector(json.loads((self.folder / "connector.json").read_text()), self.folder)

    def helper(self, name: str) -> types.ModuleType:
        """Um arquivo auxiliar do conector: o mesmo objeto que o código dele usa."""
        return getattr(worker._module(str(self.folder), "connector.py"), name)

    def sample(self, name: str) -> Any:
        return json.loads((self.folder / "samples" / name).read_text())

    def call(self, do: str, *, config: dict | None = None, access: dict | None = None, **job: Any) -> Got:
        connector = self.connector()
        got = Got(connector)
        full = {"do": do, "folder": str(self.folder), "file": "connector.py", "app": self.app, "node": {"id": self.app, "config": config or {}},
                "access": access or {}, "hosts": list(connector.hosts), "gives": dict(connector.gives), "now": 1798027200, "deadline": 4e9, **job}
        for message in InProcess().run(full):
            if "page" in message:
                got.pages.append(message["page"])
            elif "value" in message:
                got.value = message["value"]
            elif "error" in message:
                got.error = message["error"]
            elif "log" in message:
                got.log.append(message["log"])
            elif "done" in message:
                got.done = message["done"]
        return got

    def good(self, got: Got) -> Got:
        self.assertIsNone(got.error, got.error)
        return got

    @contextlib.contextmanager
    def at(self, hosts: dict[str, Any]):
        """Leva cada endereço de verdade para o seu `FakeServer`. Qualquer outro endereço é erro do teste."""
        real = http.Client._connection

        def connection(client, parts, timeout):
            server = hosts.get(parts.hostname)
            if server is None:
                raise AssertionError(f"unexpected call to {parts.hostname}")
            return real(client, urllib.parse.urlsplit(server.url), timeout)
        with mock.patch.object(http.Client, "_connection", connection):
            yield
