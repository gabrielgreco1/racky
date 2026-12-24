"""Um pipeline pequeno para os testes do Google Cloud: uma loja que manda webhooks, um passo e uma tabela."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

STORE = {"racky": 1, "app": "store", "title": "Store", "logo": "shopify", "hosts": ["store.example.com"],
         "auth": {"fields": [{"name": "webhook_secret", "title": "Webhook secret"}]},
         "receives": {"signature": {"scheme": "token", "header": "x-store-token"}, "id": "header:x-store-id", "type": "header:x-store-topic"},
         "asks": {"every": "1h"},
         "gives": {"orders": {"key": ["order_id"], "fields": {"order_id": {"from": "id", "type": "id"}, "total": {"from": "total", "type": "money"}}}}}
SHEET = {"racky": 1, "app": "sheet", "title": "Sheet", "logo": "google_sheets", "kind": "files", "hosts": ["sheets.example.com"],
         "auth": {"provider": "google", "scopes": ["sheets"]}, "writes": {"how": ["merge", "append"]}}
FILES = {
    "connectors/store/connector.py": 'def rows(ctx, event):\n    return {"orders": [event.body]}\n\n\ndef fetch(ctx):\n    yield {"orders": []}\n',
    "connectors/sheet/connector.py": 'import json\n\n\ndef write(ctx, rows):\n    with open(ctx.config["file"], "a") as out:\n'
                                     '        out.writelines(json.dumps(row, default=str) + "\\n" for row in rows)\n    return {"rows": len(rows)}\n',
    "steps/tidy.py": "def tidy(row):\n    return row\n",
}


def folder(at: Path, *, nodes: Mapping[str, Mapping[str, Any]] | None = None, files: Mapping[str, str] | None = None, **changes: Any) -> Path:
    """`nodes` muda ou acrescenta nós pelo id, `files` troca arquivos, e o resto muda o pipeline."""
    every = {
        "store": {"kind": "source", "connector": "store", "connection": "store-main", "start": {"webhook": True}},
        "tidy": {"kind": "step", "after": ["store"], "code": "steps/tidy.py", "text": "one row per order"},
        "sheet": {"kind": "destination", "after": ["tidy"], "connector": "sheet", "connection": "google-acme", "key": ["order_id"],
                  "config": {"file": str(at.parent / "sheet.jsonl")}},
    }
    for id, node in (nodes or {}).items():
        every[id] = {**every.get(id, {}), **node}
    pipeline = {"racky": 1, "name": "hotel-prices", "place": "gcp", "region": "us-central1", "mode": "live",
                "nodes": [{"id": id, **node} for id, node in every.items()], **changes}
    written = {"pipeline.json": json.dumps(pipeline, indent=1), "connectors/store/connector.json": json.dumps(STORE),
               "connectors/sheet/connector.json": json.dumps(SHEET), **FILES, **(files or {})}
    for path, text in written.items():
        (at / path).parent.mkdir(parents=True, exist_ok=True)
        (at / path).write_text(text, encoding="utf-8")
    return at
