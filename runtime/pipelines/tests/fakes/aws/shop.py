"""O pipeline pequeno dos testes da AWS: uma loja que manda avisos, um passo e uma planilha. `LONG` traz um passo longo e um site.
`Outside` é a loja e a planilha de verdade, num servidor daqui."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from racky import model
from racky.connect import auth
from racky.http import Client
from tests.helpers import FakeServer, Seen

SECRET = "shop-webhook-secret"
_KEY = {"kind": "key", "access_token": "", "client_id": "", "client_secret": "", "refresh_token": "", "expires_at": None, "scopes": [],
        "fields": {}, "signed_in_at": 1_700_000_000}
SHOP = {"racky": 1, "app": "shop", "title": "Shop", "logo": "shopify", "hosts": ["shop.example.com"],
        "settings": [{"name": "url", "title": "Address"}],
        "auth": {"fields": [{"name": "webhook_secret", "title": "Webhook secret", "secret": True}]},
        "receives": {"signature": {"scheme": "token", "header": "x-shop-token"}, "id": "header:x-shop-id", "type": "header:x-shop-topic"},
        "asks": {"every": "1h"},
        "gives": {"orders": {"key": ["order_id"], "fields": {
            "order_id": {"from": "id", "type": "id", "needed": True}, "total": {"from": "total", "type": "money", "decimal": "."}}}}}
SHEET = {"racky": 1, "app": "sheet", "title": "Sheet", "logo": "google_sheets", "kind": "files", "hosts": ["sheets.example.com"],
         "settings": [{"name": "url", "title": "Address"}, {"name": "table", "title": "Table"}],
         "auth": {"fields": [{"name": "key", "title": "Key", "secret": True}]}, "writes": {"how": ["merge", "append"]}}
_ACCOUNTS = {"shop-acme": {**_KEY, "provider": "shop", "account": "acme", "webhook_secret": SECRET},
             "sheet-acme": {**_KEY, "provider": "sheet", "account": "ana@acme.com", "access_token": "sheet-token-value"}}
FILES = {
    "connectors/shop/connector.json": json.dumps(SHOP),
    "connectors/shop/connector.py": 'def fetch(ctx):\n    yield {"orders": []}\n',
    "connectors/sheet/connector.json": json.dumps(SHEET),
    "connectors/sheet/connector.py": "def write(ctx, rows):\n    pass\n",
    "steps/tidy.py": "def tidy(row):\n    return row\n",
    "steps/heavy.py": "def heavy(rows):\n    return rows\n",
}
NODES: dict[str, dict[str, Any]] = {
    "shop": {"kind": "source", "title": "Shop", "connector": "shop", "connection": "shop-acme", "start": {"webhook": True, "every": "1h"}},
    "tidy": {"kind": "step", "title": "Tidy up", "after": ["shop"], "code": "steps/tidy.py"},
    "sheet": {"kind": "destination", "title": "Orders", "after": ["tidy"], "connector": "sheet", "connection": "sheet-acme",
              "key": ["order_id"], "config": {"table": "orders"}},
}
LONG = {"heavy": {"kind": "step", "title": "Match rooms", "after": ["tidy"], "code": "steps/heavy.py", "runs": "job", "timeout": 3600},
        "site": {"kind": "source", "title": "Hotel prices", "connector": "shop", "connection": "shop-acme", "start": {"every": "1h"},
                 "runs": "browser", "timeout": 1800}}


def folder(at: Path, *, nodes: Mapping[str, Mapping[str, Any] | None] | None = None, files: Mapping[str, str] | None = None,
           **changes: Any) -> model.Pipeline:
    """Escreve a pasta e lê de volta. `nodes` muda, acrescenta ou tira (None) nós; `files` troca arquivos; o resto muda o pipeline."""
    every = {**NODES, **{id: node and {**NODES.get(id, {}), **node} for id, node in (nodes or {}).items()}}
    pipeline = {"racky": 1, "name": "shop-orders", "place": "aws", "region": "us-east-1", "mode": "live",
                "nodes": [{"id": id, **node} for id, node in every.items() if node], **changes}
    for path, text in {**FILES, "pipeline.json": json.dumps(pipeline, indent=1), **(files or {})}.items():
        (at / path).parent.mkdir(parents=True, exist_ok=True)
        (at / path).write_text(text, encoding="utf-8")
    return model.load(at)


def connections(pipeline: model.Pipeline) -> dict[str, dict[str, Any]]:
    """Como `control` os entrega: com o sim da pessoa a cada app deste pipeline."""
    found = {name: dict(one) for name, one in _ACCOUNTS.items()}
    for node in pipeline.nodes:
        if node.connection in found:
            found[node.connection] = auth.allow(found[node.connection], pipeline.name, pipeline.connectors[node.connector or ""])
    return found


_FETCH = '''
def fetch(ctx):
    while page := ctx.http.get(f"{ctx.config['url']}/orders", params={"after": ctx.cursor or 0}).json():
        ctx.cursor = page[-1]["id"]
        yield {"orders": page}
'''
_WRITE = '''
from racky import values

def write(ctx, rows):
    ctx.http.post(f"{ctx.config['url']}/table", json=values.plain(rows))
'''


class Outside(FakeServer):
    """O que fica fora da AWS: a loja que manda e guarda pedidos, e a planilha que fica com a linha mais nova de cada um."""

    def __init__(self) -> None:
        super().__init__(self._answer)
        self.orders: list[dict[str, Any]] = []
        self.table: dict[str, dict[str, Any]] = {}
        self.closed = False

    def _answer(self, seen: Seen) -> tuple:
        if self.closed:
            return 503, "closed for a while"
        if seen.method == "GET":
            return 200, [order for order in self.orders if order["id"] > int(seen.query["after"])]
        for row in seen.json():
            if row["_v"] > self.table.get(row["order_id"], {"_v": 0})["_v"]:
                self.table[row["order_id"]] = row
        return 200, {}

    def files(self, tidy: str = "row") -> dict[str, str]:
        """Os conectores que falam com os dois, e os passos. `tidy` é o que o passo devolve."""
        hosts = [self.url.removeprefix("http://")]
        return {
            "connectors/shop/connector.json": json.dumps({**SHOP, "hosts": hosts}), "connectors/shop/connector.py": _FETCH,
            "connectors/sheet/connector.json": json.dumps({**SHEET, "hosts": hosts}), "connectors/sheet/connector.py": _WRITE,
            "steps/tidy.py": f"def tidy(row):\n    return {tidy}\n",
            "steps/heavy.py": 'def heavy(rows):\n    return [{**row, "heavy": True} for row in rows]\n'}

    def nodes(self, given: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
        given = given or {}
        return {**given, **{id: {"config": {"url": self.url}, **given.get(id, {})} for id in ("shop", "sheet")}}

    def send(self, address: str, order: Mapping[str, Any], token: str = SECRET) -> int:
        """O aviso que a loja manda quando nasce um pedido."""
        headers = {"X-Shop-Token": token, "X-Shop-Id": f"event-{order['id']}", "X-Shop-Topic": "orders/create"}
        with contextlib.closing(Client(tries=1)) as client:
            return client.post(address, json=order, headers=headers, ok=range(600)).status

    def totals(self) -> dict[str, str]:
        return {id: row["total"] for id, row in self.table.items()}


def order(number: int, **more: Any) -> dict[str, Any]:
    return {"id": number, "total": f"{number}.50", **more}
