"""O serviço de verdade (porta, chaves, fluxo) com os documentos de exemplo no lugar dos pipelines. Para criar telas sem nuvem e sem agente.

    python3 -m fixtures.serve [--port 4747] [--live]      mostra o endereço já com o código de abertura

`--live` manda um pulso de mentira a cada 2 s, para ver o desenho andar. Só existe aqui: o serviço de verdade nunca inventa movimento.
"""

from __future__ import annotations

import argparse
import itertools
import json
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from racky.control.gate import Who
from racky.control.server import Problem, Server
from racky.control.stream import Hub

HERE = Path(__file__).parent
VIEWS = HERE / "views"
WEB = HERE.parent / "web"
LOGOS = HERE.parent / "logos"

# tópico → arquivo. O que a pessoa faz troca o arquivo: é assim que os exemplos contam a história inteira.
TOPICS = {
    "home": "home", "connections": "connections", "library": "library", "sessions": "sessions", "computers": "computers", "data": "data",
    "pipeline/customer-360/steps": "customer-360", "agent/customer-360": "customer-360.agent", "pipeline/hotel-prices/steps": "hotel-prices.review",
    "pipeline/hotel-prices/where": "hotel-prices.where", "agent/hotel-prices": "hotel-prices.agent.review", "pipeline/acme-everything/steps": "acme-everything",
    "agent/acme-everything": "customer-360.agent", "pipeline/new-pipeline/steps": "new-pipeline",
}
AFTER = {"fix.approve": {"home": "home.apps", "pipeline/hotel-prices/steps": "hotel-prices.healthy", "agent/hotel-prices": "hotel-prices.agent.healthy"}}


class Examples:
    version = "examples"

    def __init__(self) -> None:
        self.hub, self.topics, self.asked = Hub(), dict(TOPICS), []
        self._rev = itertools.count(2)
        self._stop = threading.Event()

    def document(self, topic: str, query: Mapping[str, str], who: Who) -> dict[str, Any] | None:
        parts = topic.split("/")
        if parts[0] == "panel":
            names = [f"{parts[1]}.panel.{parts[-1]}", f"hotel-prices.panel.{parts[-1]}", f"customer-360.panel.{parts[-1]}"]
        elif parts[0] == "sign-in":
            names = [f"sign-in.{parts[1]}"]
        elif parts[0] == "chat":
            names = [f"chat.{parts[1]}", "chat"]
        elif parts[0] == "pipelines" and parts[-1] == "build":
            names = [f"{parts[1]}.build", "customer-360.build"]
        elif parts[0] == "pipelines" and parts[-1] == "add":
            names = ["add"]
        else:
            names = [self.topics.get(topic, "-")]
        found = next((VIEWS / f"{n}.json" for n in names if (VIEWS / f"{n}.json").is_file()), None)
        return json.loads(found.read_text("utf-8")) if found else None

    def post(self, path: list[str], body: dict[str, Any], who: Who) -> dict[str, Any]:
        self.asked.append({"path": "/".join(path), "body": body, "who": who.level})
        if body.get("id") in ("fix.approve", "plan.approve", "auto_fix"):
            who.must_be_person()
        if body.get("id") == "pause" and body.get("args", {}).get("fail"):
            raise Problem("The cloud did not answer. Try again in a minute.", 502)
        for topic, name in AFTER.get(str(body.get("id")), {}).items():
            self.topics[topic] = name
            self.show(topic)
        return {"ok": True}

    def show(self, topic: str) -> None:
        doc = self.document(topic, {}, Who("app"))
        if doc:
            self.hub.publish(topic, doc | {"rev": next(self._rev)})

    def logo(self, name: str, dark: bool) -> bytes | None:
        for file in ([LOGOS / f"{name}-dark.svg"] if dark else []) + [LOGOS / f"{name}.svg"]:
            if file.is_file():
                return file.read_bytes()
        return None

    def picture(self, path: list[str]) -> tuple[str, bytes] | None:
        return None

    def live(self) -> None:
        """Pulsos de mentira, na ordem das fontes do exemplo."""
        said = [("shopify", "Order of R$ 249.90"), ("whatsapp", "Message received"), ("stripe", "Invoice paid, R$ 89.00"), ("calendar", "Meeting moved to 15:00"), ("hubspot", "New contact")]
        for n, (source, text) in enumerate(itertools.cycle(said)):
            if self._stop.wait(2):
                return
            self.hub.pulse("pulse/customer-360", {"source": source, "at": time.strftime("%H:%M:%S"), "text": text, "count": f"{1285 + n:,} events today", "tone": "good"})

    def close(self) -> None:
        self._stop.set()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    examples = Examples()
    server = Server(examples, WEB, port=args.port, log=print).start()
    if args.live:
        threading.Thread(target=examples.live, daemon=True).start()
    print(f"http://localhost:{server.port}/#code={server.gate.code()}", flush=True)
    print(f"app key for tests: {server.gate.app_key}", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        examples.close()
        server.stop()


if __name__ == "__main__":
    main()
