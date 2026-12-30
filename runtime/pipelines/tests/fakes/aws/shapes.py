"""Como a Lambda abre uma função e o formato do pedido que chega por um endereço público.

Serve a `host.py`, no Python dos testes, e a `moto_server.py`, num Python separado: por isso só usa a biblioteca padrão.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from typing import Any

# O programa da função: na pasta do pacote, só com o ambiente que o molde deu. Cada linha que entra é um pedido, e cada uma que sai, a
# resposta.
LAMBDA = '''
import importlib, json, os, sys
out = os.fdopen(os.dup(1), "w")
module, _, name = os.environ["_HANDLER"].rpartition(".")
handler = getattr(importlib.import_module(module), name)
class Context:
    def get_remaining_time_in_millis(self): return 60_000
for line in sys.stdin:
    print(json.dumps(handler(json.loads(line), Context())), file=out, flush=True)
'''


def web_event(method: str, target: str, headers: Mapping[str, str], body: bytes) -> dict[str, Any]:
    """O formato 2.0 de um endereço de função. Só chega como texto o que diz ser JSON ou texto."""
    path, _, query = target.partition("?")
    text = headers.get("content-type", "").startswith(("application/json", "text/"))
    asked = {"method": method, "path": path, "protocol": "HTTP/1.1", "sourceIp": "203.0.113.7"}
    return {"version": "2.0", "routeKey": "$default", "rawPath": path, "rawQueryString": query, "headers": dict(headers),
            "requestContext": {"http": asked, "stage": "$default"}, "isBase64Encoded": not text,
            **({"body": body.decode() if text else base64.b64encode(body).decode()} if body else {})}
