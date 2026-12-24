"""Um pipeline pequeno e de verdade para os testes do Azure: uma loja que manda webhooks e responde perguntas, e uma tabela."""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any

URL = [{"name": "url", "title": "Address"}]
SHOP = {"racky": 1, "app": "shop", "title": "Shop", "logo": "shopify", "settings": URL,
        "auth": {"fields": [{"name": "key", "title": "API key", "secret": True}], "send": {"headers": {"X-Shop-Key": "{key}"}}},
        "receives": {"signature": {"scheme": "token", "header": "x-shop-token"}, "id": "header:x-shop-id",
                     "where": "https://shop.example.com/webhooks"}, "asks": {"every": "1h"},
        "gives": {"orders": {"key": ["order_id"], "fields": {
            "order_id": {"from": "id", "type": "id", "needed": True}, "total": {"type": "money"}}}}}
SHEET = {"racky": 1, "app": "sheet", "title": "Sheet", "logo": "sheet", "kind": "files", "settings": URL, "writes": {"how": ["merge", "append"]}}
SHOP_CODE = """
def fetch(ctx):
    page = ctx.http.get(f"{ctx.config['url']}/orders", params={"after": ctx.cursor or 0}).json()
    if page:
        ctx.cursor = page[-1]["id"]
        yield {"orders": page}
"""
REGISTERS = """

def register(ctx, address):
    return ctx.http.post(f"{ctx.config['url']}/hooks", json={"address": address}).json()


def unregister(ctx, registered):
    ctx.http.delete(f"{ctx.config['url']}/hooks/{registered['id']}")
"""
SHEET_CODE = """
from racky import values

def write(ctx, rows):
    ctx.http.post(f"{ctx.config['url']}/table", json=values.plain(rows))
"""
KEY = "k" * 32
PORTAL = {"source": {"start": {"webhook": True, "every": "1h"}, "runs": "browser", "timeout": 600}}  # a loja só mostra os pedidos num site
PRICES = {"id": "prices", "kind": "step", "after": ["shop"], "code": "steps/prices.py", "runs": "job", "timeout": 600}
SCHEDULED = {"mode": "runs", "schedule": {"at": "06:00", "zone": "America/New_York"}, "source": {"start": None}, "step": PRICES}


def folder(at: Path, *, source: dict[str, Any] | None = None, sheet: dict[str, Any] | None = None, step: dict[str, Any] | None = None,
           sheet_auth: bool = False, registers: bool = False, url: str = "https://shop.example.com", **changes: Any) -> Path:
    """`source` e `sheet` mudam os nós (None tira o campo), `step` é um passo a mais entre os dois, `sheet_auth` faz a tabela pedir uma credencial,
    `registers` faz a loja aceitar o endereço pela API, `url` é onde atendem as duas, e o resto muda o pipeline."""
    config = {"url": url}
    nodes = [{"id": "shop", "kind": "source", "connector": "shop", "connection": "shop-acme", "start": {"webhook": True, "every": "6h"},
              "config": config,
              **(source or {})},
             *([step] if step else []),
             {"id": "orders", "kind": "destination", "after": [step["id"] if step else "shop"], "connector": "sheet", "key": ["order_id"],
              "config": config, **(sheet or {})}]
    pipeline = {"racky": 1, "name": "shop-orders", "place": "azure", "region": "eastus2", "mode": "live",
                "nodes": [{name: value for name, value in node.items() if value is not None} for node in nodes], **changes}
    write(at / "pipeline.json", json.dumps(pipeline))
    store = {**SHOP, "receives": {**SHOP["receives"], "register": "api"}} if registers else SHOP
    for one, code in ((store, SHOP_CODE + REGISTERS * registers), ({**SHEET, "auth": SHOP["auth"]} if sheet_auth else SHEET, SHEET_CODE)):
        write(at / f"connectors/{one['app']}/connector.json", json.dumps({**one, "hosts": [urllib.parse.urlsplit(url).netloc]}))
        write(at / f"connectors/{one['app']}/connector.py", code)
    if step:
        write(at / step["code"], f"def {step['id']}(row):\n    return {{**row, 'double': row['total'] * 2}}\n")
    return at


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
