"""O serviço de verdade (porta, chaves, fluxo) com os documentos de exemplo no lugar dos pipelines. Para criar telas sem nuvem e sem agente.

    python3 -m fixtures.serve [--port 4747] [--live] [--show pipeline/hotel-prices/steps=hotel-prices.running]

Mostra o endereço já com o código de abertura. `--live` manda um pulso de mentira a cada 2 s, para ver o desenho andar: só existe aqui, o serviço de
verdade nunca inventa movimento. `--show` começa um tópico em outro exemplo (os nomes são os arquivos de `fixtures/views/`).

O que a pessoa clica conta a história: aprovar o conserto, criar na nuvem, rodar, pausar, entrar numa conta.
"""

from __future__ import annotations

import argparse
import itertools
import json
import threading
import time
from collections.abc import Iterator, Mapping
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
    "home": "home", "connections": "connections", "library": "library", "sessions": "sessions", "computers": "computers", "data": "data", "new": "new",
    "pipeline/customer-360/steps": "customer-360", "pipeline/customer-360/where": "customer-360.where", "agent/customer-360": "customer-360.agent",
    "pipeline/hotel-prices/steps": "hotel-prices.review", "pipeline/hotel-prices/where": "hotel-prices.where", "agent/hotel-prices": "hotel-prices.agent.review",
    "pipeline/acme-everything/steps": "acme-everything", "pipeline/acme-everything/where": "acme-everything.where", "agent/acme-everything": "customer-360.agent",
    "pipeline/orders-sync/steps": "orders-sync", "pipeline/orders-sync/where": "orders-sync.where", "agent/orders-sync": "customer-360.agent.questions",
    "pipeline/new-pipeline/steps": "new-pipeline", "pipeline/new-pipeline/where": "orders-sync.where", "agent/new-pipeline": "new-pipeline.agent",
    **{f"pipeline/{name}/steps": "hotel-prices.healthy" for name in ("supplier-catalog", "ads-spend")}, **{f"pipeline/{name}/where": "hotel-prices.where" for name in ("supplier-catalog", "ads-spend")},
    **{f"agent/{name}": "hotel-prices.agent.healthy" for name in ("supplier-catalog", "ads-spend")},
}
# painel de UM nó (`<pipeline>/<nó>/<aba>`), antes da regra geral por aba
PANELS = {
    "hotel-prices/start/settings": "hotel-prices.panel.start", "customer-360/pipeline/settings": "customer-360.panel.pipeline", "customer-360/postgres/build": "customer-360.panel.build",
    "customer-360/mixpanel/build": "customer-360.panel.build", "customer-360/linkedin/arrives": "customer-360.panel.needs", "orders-sync/*/plan": "orders-sync.panel.plan",
    "hotel-prices/hotels/fix": "hotel-prices.panel.fix", "*/*/fix": "hotel-prices.panel.empty", "*/pipeline/settings": "customer-360.panel.pipeline",
}
STEPS, WHERE, AGENT = "pipeline/hotel-prices/steps", "pipeline/hotel-prices/where", "agent/hotel-prices"
# ação → [(depois de quantos segundos, {tópico: arquivo})]
STORY: dict[str, list[tuple[float, dict[str, str]]]] = {
    "fix.approve": [(0, {"home": "home.apps", STEPS: "hotel-prices.healthy", AGENT: "hotel-prices.agent.healthy"})],
    "run": [(0, {STEPS: "hotel-prices.running"}), (3, {STEPS: "hotel-prices.healthy"})], "stop": [(0, {STEPS: "hotel-prices.healthy"})],
    "pause": [(0, {STEPS: "hotel-prices.paused"})], "unpause": [(0, {STEPS: "hotel-prices.healthy"})],
    "plan.approve": [(0, {"plan": "hotel-prices.panel.plan.creating"}), (3, {"plan": "hotel-prices.panel.plan.done"})], "remove": [(0, {"plan": "hotel-prices.panel.plan.remove"})],
}
SIGN_IN = {"app": ["browser", "checking", "done"], "key": ["checking", "done"], "browser": ["checking", "done"], "failed": ["browser", "checking", "done"], "install": ["browser", "checking", "done"],
           "code": ["checking", "done"], "window": ["checking", "done"]}
PERSON = ("fix.approve", "plan.approve", "auto_fix", "rollback", "answer")


class NoApp:
    """Aqui não há app ligado: quem precisa dele diz "Open Racky to use this."."""

    def attach(self) -> Iterator[dict[str, Any]]:
        yield {"ping": int(time.time())}

    def answer(self, id: str, body: dict[str, Any]) -> None:
        """Ninguém perguntou nada."""

    def push(self, topic: str, doc: dict[str, Any]) -> None:
        """Ninguém mostra nada."""


class Examples:
    version = "examples"

    def __init__(self, show: Mapping[str, str] | None = None) -> None:
        self.hub, self.topics, self.asked, self.shown, self.bridge = Hub(), {**TOPICS, **(show or {})}, [], [], NoApp()
        self.signs: dict[str, str] = {}      # login aberto → estado
        self.plan = "hotel-prices.panel.plan"
        self.opened: dict[str, dict[str, Any]] = {}      # conserto ou plano que ainda espera um sim → o painel em que ele apareceu
        self._rev = itertools.count(2)
        self._stop = threading.Event()

    # Ler ---------------------------------------------------------------------------------------------------------------------------
    def document(self, topic: str, query: Mapping[str, str], who: Who) -> dict[str, Any] | None:
        first, *rest = topic.split("/")
        if topic in self.topics:
            return self._named(_read(self.topics[topic]), topic)
        if first == "panel":
            return self._kept(self._panel(*rest), query.get("shown", ""))
        if first == "sign-in":
            doc = _read(f"sign-in.{self.signs.get(rest[0], rest[0])}")
            return doc and doc | {"id": rest[0]}
        if first == "chat":
            return _read(f"chat.{rest[0]}") or _read("chat")
        if first == "pipelines" and rest[-1] == "build":
            return _read(f"{rest[0]}.build") or _read("customer-360.build")
        if first == "pipelines" and rest[-1] == "add":
            return _read("add.step" if query.get("kind") == "step" else "add")
        return None

    def _named(self, doc: dict[str, Any] | None, topic: str) -> dict[str, Any] | None:
        """Pipelines da lista que não têm exemplo próprio usam o de outro, com o nome certo."""
        return doc | {"name": topic.split("/")[1]} if doc and topic.startswith("pipeline/") else doc

    def _panel(self, name: str, view: str, node: str, asked: str) -> dict[str, Any] | None:
        tab = asked.partition(":")[0]
        keys = [f"{name}/{node}/{tab}", f"{name}/*/{tab}", f"*/{node}/{tab}", f"*/*/{tab}"]
        found = next((PANELS[key] for key in keys if key in PANELS), None) or (self.plan if tab == "plan" else None)
        doc = next((doc for file in (found, f"{name}.panel.{tab}", f"hotel-prices.panel.{tab}", f"customer-360.panel.{tab}") if file and (doc := _read(file))), None)
        canvas = (_read(self.topics.get(f"pipeline/{name}/{view}", "-")) or {}).get("canvas")
        box = next((box for box in canvas["nodes"] if box["id"] == node), None) if canvas else None
        if doc and box and box["shape"] in ("tile", "card") and doc["node"] != node:  # o corpo é de exemplo; o nome é o da caixa em que se clicou
            doc |= {"node": node, "mark": box["mark"], "title": box["title"]}
        if doc and asked != tab:
            doc |= {"tab": asked, "tabs": [one | {"id": asked} if one["id"] == tab else one for one in doc["tabs"]]}
        return doc

    def _kept(self, doc: dict[str, Any] | None, shown: str) -> dict[str, Any] | None:
        """`shown` = o que está na tela da pessoa: chega outro, e o dela continua ali, sem botões e com o caminho para o novo."""
        id = next((id for act in (doc or {}).get("actions", ()) if (id := act["args"].get("fix") or act["args"].get("plan"))), "")
        if doc and id:
            self.opened[id] = doc
        if not doc or shown == id or shown not in self.opened:
            return doc
        text = "The plan changed" if doc["body"]["kind"] == "plan" else "The fix changed"
        return self.opened[shown] | {"actions": [], "newer": {"text": text, "action": {"id": "ui.select", "label": "Show it", "style": "outline",
                                                                                      "args": {"node": doc["node"], "tab": doc["tab"]}}}}

    # Fazer --------------------------------------------------------------------------------------------------------------------------
    def post(self, path: list[str], body: dict[str, Any], who: Who) -> dict[str, Any]:
        self.asked.append({"path": "/".join(path), "body": body, "who": who.level})
        id, args = str(body.get("id")), body.get("args") or {}
        if id in PERSON:
            who.must_be_person()
        if id == "pause" and args.get("fail"):
            raise Problem("The cloud did not answer. Try again in a minute.", 502)
        if path[0] == "pipelines" and len(path) == 1:
            return {"ok": True, "name": "new-pipeline"}
        if path[0] == "sign-ins":
            return self._sign(path[1], id)
        if id == "sign_in":
            self.signs["si-1"] = str(args.get("state") or "app")
            return {"ok": True, "open": "sign-in/si-1"}
        if id in ("fix.approve", "fix.discard", "plan.approve", "plan.discard"):
            self.opened.pop(args.get("fix") or args.get("plan"), None)
        for wait, change in STORY.get(id, ()):
            self._after(wait, lambda change=change: self._change(change))
        return {"ok": True}

    def _sign(self, id: str, action: str) -> dict[str, Any]:
        if action in ("sign_in.cancel", "sign_in.close"):
            self.signs.pop(id, None)
            return {"ok": True}
        for n, state in enumerate(SIGN_IN.get(self.signs.get(id, id), ())):
            self._after(n * 1.5, lambda state=state: self._signed(id, state))
        return {"ok": True}

    def _signed(self, id: str, state: str) -> None:
        self.signs[id] = state
        self.show(f"sign-in/{id}")

    def _after(self, seconds: float, do: Any) -> None:
        if not seconds:
            return do()
        timer = threading.Timer(seconds, lambda: None if self._stop.is_set() else do())
        timer.daemon = True
        timer.start()

    def _change(self, topics: Mapping[str, str]) -> None:
        for topic, name in topics.items():
            if topic == "plan":
                self.plan = name
                for watched in self.hub.watched():
                    if watched.startswith("panel/") and watched.endswith("/plan"):
                        self.show(watched)
            else:
                self.topics[topic] = name
                self.show(topic)

    def show(self, topic: str) -> None:
        doc = self.document(topic, {}, Who("app"))
        if doc:
            self.hub.publish(topic, doc | {"rev": next(self._rev)})

    # O resto ------------------------------------------------------------------------------------------------------------------------
    def logo(self, name: str, dark: bool) -> bytes | None:
        name = "site" if name.startswith("@") else name  # os conectores destes exemplos não existem em pasta nenhuma
        for file in ([LOGOS / f"{name}-dark.svg"] if dark else []) + [LOGOS / f"{name}.svg"]:
            if file.is_file():
                return file.read_bytes()
        return None

    def picture(self, computer: str) -> tuple[str, bytes] | None:
        return None

    def offered(self, who: Who, what: str) -> None:
        self.shown.append((who.level, what))

    def live(self) -> None:
        """Pulsos de mentira, na ordem das fontes do exemplo."""
        said = [("shopify", "Order of R$ 249.90"), ("whatsapp", "Message received"), ("stripe", "Invoice paid, R$ 89.00"), ("calendar", "Meeting moved to 15:00"), ("hubspot", "New contact")]
        for n, (source, text) in enumerate(itertools.cycle(said)):
            if self._stop.wait(2):
                return
            self.hub.pulse("pulse/customer-360", {"source": source, "at": time.strftime("%H:%M:%S"), "text": text, "count": f"{1285 + n:,} events today", "tone": "good"})

    def close(self) -> None:
        self._stop.set()


def _read(name: str) -> dict[str, Any] | None:
    file = VIEWS / f"{name}.json"
    return json.loads(file.read_text("utf-8")) if file.is_file() else None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--show", action="append", default=[], metavar="TOPIC=EXAMPLE")
    args = parser.parse_args()
    examples = Examples(dict(one.split("=", 1) for one in args.show))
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
