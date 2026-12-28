"""Escreve fixtures/views/*.json: um exemplo de cada documento das telas, com os dados das imagens aprovadas (docs/pipelines/telas).

O Swift, a web e o serviço testam com os mesmos arquivos. Rode de runtime/pipelines: python3 -m fixtures.build_views
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from racky.control.views import facts, layout, shapes
from racky.control.views.layout import Group

OUT = Path(__file__).parent / "views"
VIEWS = [{"id": "steps", "label": "Steps"}, {"id": "where", "label": "Where it runs"}]


def logo(name: str) -> dict[str, str]:
    return {"logo": name}


def icon(name: str) -> dict[str, str]:
    return {"icon": name}


def act(id: str, label: str, style: str = "outline", **more: Any) -> dict[str, Any]:
    return {"id": id, "label": label, "style": style, **more}


def tile(id: str, mark: str, title: str, label: str, state: str = "ok", **more: Any) -> dict[str, Any]:
    return {"id": id, "shape": "tile", "mark": logo(mark), "title": title, "label": label, "state": state, "progress": None, "by": None, "drag": False, **more}


def service(id: str, *rows: tuple[str, str, str]) -> dict[str, Any]:
    return {"id": id, "shape": "service", "state": "ok", "drag": False, "rows": [{"mark": logo(m), "title": t, "text": s, "tone": "neutral"} for m, t, s in rows]}


def card(id: str, mark: dict[str, str], title: str, text: str, state: str = "ok", foot: tuple[str, str] | None = None, body: list[Any] | None = None, **more: Any) -> dict[str, Any]:
    return {"id": id, "shape": "card", "mark": mark, "title": title, "text": text, "mono": False, "state": state, "drag": False,
            "body": body or [], "foot": {"text": foot[0], "tone": foot[1]} if foot else None, **more}


def ghost(title: str) -> dict[str, Any]:
    return {"id": "add", "shape": "ghost", "title": title, "state": "idle", "drag": False, "action": act("ui.add", title, "plain", icon="plus")}


def bars(heights: list[int], tones: dict[int, str] | None = None) -> list[dict[str, Any]]:
    return [{"h": h, "tone": (tones or {}).get(i, "neutral")} for i, h in enumerate(heights)]


def step(id: str, title: str, text: str, tone: str = "ai", mark: dict[str, str] | None = None) -> dict[str, Any]:
    return {"id": id, "kind": "step", "title": title, "text": text, "tone": tone, "mark": mark}


def said(id: str, kind: str, text: str) -> dict[str, Any]:
    return {"id": id, "kind": kind, "title": None, "text": text, "tone": "neutral", "mark": None}


PIPES = [
    {"name": "orders-sync", "text": "Every 5 minutes", "marks": None, "bars": bars([9, 9, 10, 9, 11, 9, 10])},
    {"name": "supplier-catalog", "text": "Mondays, 03:00", "marks": None, "bars": bars([14, 13, 16, 14, 15, 13, 14])},
    {"name": "ads-spend", "text": "Every day, 07:30", "marks": None, "bars": bars([8, 10, 9, 8, 11, 9, 9])},
]


def menu(name: str, *, place: str = "AWS", paused: bool = False, running: bool = False) -> list[dict[str, Any]]:
    """O nome do pipeline é um botão. O clique direito na lateral abre o mesmo. `place=""`: ainda não existe em lugar nenhum."""
    return [*([] if not place else [act("unpause", "Resume", "plain", icon="play") if paused else act("pause", "Pause", "plain", icon="pause", ask=f"Pause {name}? Nothing is lost. What arrives waits until you resume.")]),
            *([act("stop", "Stop this run", "plain", icon="cross", args={"run": 214}, ask="Stop run 214? The steps that finished are kept.")] if running else []),
            act("ui.select", "Versions", "plain", icon="replay", args={"view": "steps", "node": "pipeline", "tab": "versions"}), act("ui.select", "Settings", "plain", icon="gear", args={"view": "steps", "node": "pipeline", "tab": "settings"}),
            act("ui.open_web", "Open in browser", "plain", icon="arrow"), act("remove", f"Remove from {place}", "danger", icon="cross") if place else act("remove", "Remove", "danger", icon="cross", ask=f"Take {name} off the list? It runs nowhere. Its folder stays on this Mac.")]


NEW = act("ui.new", "New pipeline", "primary", icon="plus")


def linkedin_needs() -> dict[str, Any]:
    return {"id": "customer-360:sign-in:linkedin", "pipeline": "customer-360", "title": "customer-360", "text": "LinkedIn Ads needs you", "tone": "info", "action": act("sign_in", "Sign in", args={"node": "linkedin"})}


def home(customer: str, hotel_tone: str, needs: bool) -> dict[str, Any]:
    heights = [11, 12, 10, 13, 11, 12, 17 if hotel_tone != "neutral" else 13]
    places = {"ads-spend": "this Mac", "orders-sync": "this Mac"}
    rows = [{"name": "customer-360", "text": customer, "marks": [logo("shopify"), logo("stripe"), logo("whatsapp")], "bars": None},
            {"name": "hotel-prices", "text": "Every day, 06:00", "marks": None, "bars": bars(heights, {6: hotel_tone})}, *PIPES]
    return {"rev": 1, "status": {"text": "1 cloud computer running"}, "here": [row["name"] for row in PIPES if row["name"] in places], "new": NEW,
            "needs": [{"id": "hotel-prices:fix", "pipeline": "hotel-prices", "title": "hotel-prices", "text": "Fix ready", "tone": "info",
                       "action": act("ui.select", "Review", args={"pipeline": "hotel-prices", "view": "steps", "node": "hotels", "tab": "fix"})}] if needs else [],
            "pipelines": [{**row, "dot": None, "menu": menu(row["name"], place=places.get(row["name"], "AWS"))} for row in rows],
            "agents": [{"id": "price-watcher", "mark": logo("claude"), "title": "price-watcher"}, {"id": "schema-keeper", "mark": logo("codex"), "title": "schema-keeper"}], "empty": None}


COLORS = {"calendar": facts.COLORS["google_calendar"], "sheets": facts.COLORS["google_sheets"], "carrier": facts.OWN,
          **{id: facts.COLORS[id] for id in ("shopify", "stripe", "whatsapp", "hubspot", "postgres", "mixpanel", "linkedin")}}


def customer_canvas() -> dict[str, Any]:
    webhooks = Group("webhooks", logo("webhook"), "Webhooks", [
        tile("shopify", "shopify", "Shopify", "Shopify"), tile("stripe", "stripe", "Stripe", "Stripe"), tile("whatsapp", "whatsapp", "WhatsApp", "WhatsApp"),
        tile("hubspot", "hubspot", "HubSpot", "HubSpot"), tile("calendar", "google_calendar", "Google Calendar", "Calendar"),
    ], service("service:webhooks", ("aws_lambda", "Lambda", "receives webhooks"), ("aws_sqs", "SQS", "queue, none lost")), colors=COLORS)
    asked = Group("asked", icon("clock"), "APIs and databases", [
        tile("postgres", "postgres", "PostgreSQL", "Postgres", "building", progress=0.5, by="claude"), tile("sheets", "google_sheets", "Google Sheets", "Sheets"),
        tile("mixpanel", "mixpanel", "Mixpanel", "Mixpanel", "building", progress=0.85, by="codex"), tile("linkedin", "linkedin", "LinkedIn Ads", "LinkedIn", "needs_you"),
    ], service("service:asked", ("aws_eventbridge", "EventBridge", "every 15 minutes"), ("aws_lambda", "Lambda", "asks for new data")), colors=COLORS)
    sites = Group("sites", icon("monitor"), "No API", [tile("carrier", "@customer-360/carrier_portal", "Carrier", "Carrier")],
                  service("service:sites", ("aws_fargate", "Fargate", "every morning"), ("chromium", "Browser", "opens the site")), colors=COLORS)
    cards = [
        card("clean", logo("python"), "Clean", "dates, money, repeats", body=[{"type": "changes", "lines": [
            {"mark": logo("google_sheets"), "before": "R$ 249,90", "after": "249.90"}, {"mark": logo("@customer-360/carrier_portal"), "before": "23/12/26", "after": "2026-12-23"}]}]),
        card("join", logo("python"), "Join", "same person, one row", body=[{"type": "join", "to": "Ana", "marks": [
            logo("shopify"), logo("stripe"), logo("whatsapp"), logo("google_sheets"), logo("@customer-360/carrier_portal")]}]),
        card("customers", logo("bigquery"), "BigQuery", "updated just now", text_tone="good", body=[{"type": "count", "value": "48,214", "label": "customers"}]),
        card("slack", logo("slack"), "Slack", "alerts on big orders")]
    return layout.live([webhooks, asked, sites], cards, [("clean", "join"), ("join", "customers"), ("customers", "slack")], ghost("Add an app"))


def customer() -> dict[str, Any]:
    return {"rev": 1, "name": "customer-360", "client": {"name": "Acme", "letter": "A", "color": "#5b5fd6"}, "mode": "live", "place": "aws",
            "badge": {"text": "7 of 10 connected", "tone": "ai"}, "views": VIEWS, "view": "steps", "places": None,
            "actions": [act("ui.replay_build", "Watch it being built", icon="replay")], "menu": menu("customer-360"),
            "strip": {"kind": "live", "on": True, "mark": logo("shopify"), "title": "Shopify", "text": "Order of R$ 249.90", "count": "1,285 events today",
                      "action": act("ui.hold_view", "Freeze this line", "plain", icon="pause")},
            "notice": None, "canvas": customer_canvas(), "select": {"node": "shopify", "tab": "arrives"}}


def panel(node: str, mark: dict[str, str], title: str, tabs: list[tuple[str, str]], tab: str, body: dict[str, Any], *, caption: str | None = None, actions: list[Any] | None = None) -> dict[str, Any]:
    return {"rev": 1, "node": node, "mark": mark, "title": title, "tabs": [{"id": i, "label": l} for i, l in tabs], "tab": tab, "caption": caption,
            "actions": actions or [], "newer": None, "body": body}


SOURCE_TABS = [("arrives", "What arrives"), ("live", "Live"), ("data", "Customers"), ("code", "Code"), ("settings", "Settings")]


def arrives() -> dict[str, Any]:
    lines = [("{", False), ('  "id": 5821,', False), ('  "email": "ana@example.com",', True), ('  "total_price": "249.90",', True), ('  "created_at": "2026-12-23T12:04:31-03:00"', True), ("}", False)]
    return panel("shopify", logo("shopify"), "Shopify", SOURCE_TABS, "arrives", {
        "kind": "arrives",
        "way": [{"mark": logo("shopify"), "title": "Shopify", "text": "sends"}, {"mark": logo("aws_lambda"), "title": "Lambda", "text": "receives it"}, {"mark": logo("aws_sqs"), "title": "SQS", "text": "queue"},
                {"mark": logo("python"), "title": "Python", "text": "cleans and joins"}, {"mark": logo("bigquery"), "title": "BigQuery", "text": "customers"}],
        "request": {"method": "POST", "address": "in.acme.example/shopify", "lines": [{"text": t, "used": u} for t, u in lines]},
        "fields": {"columns": ["Field", "Column", "Value"], "rows": [["email", "email", "ana@example.com"], ["total_price", "order_total", "249.90"], ["created_at", "ordered_at", "2026-12-23 12:04"]]},
        "proof": {"icon": "shield", "text": "Signature checked on every event. Repeats are dropped.", "tone": "good"},
    }, actions=[act("test_event", "Send a test event", args={"node": "shopify"})])


def happening() -> dict[str, Any]:
    said_ = [("shopify", "Shopify", "orders/create", "Order of R$ 249.90"), ("whatsapp", "WhatsApp", "messages", "Message received"), ("stripe", "Stripe", "invoice.paid", "Invoice paid, R$ 89.00"),
             ("google_calendar", "Google Calendar", "events.changed", "Meeting moved to 15:00"), ("hubspot", "HubSpot", "contact.creation", "New contact")]
    return panel("shopify", logo("shopify"), "Shopify", SOURCE_TABS, "live", {"kind": "live", "more": None, "rows": [
        {"id": f"e{i}", "mark": logo(m), "title": t, "event": e, "text": s, "at": f"12:04:{31 - i * 4:02}", "took": f"{34 + i * 7} ms", "tone": "good"} for i, (m, t, e, s) in enumerate(said_)]})


def code() -> dict[str, Any]:
    text = ['"""Shopify orders and customers."""', "", "def fetch(ctx):", '    since = ctx.cursor or {}', '    for page in ctx.http.pages("/admin/api/orders.json", since=since.get("orders")):', '        yield {"orders": page}, {"orders": page[-1]["updated_at"]}']
    return panel("shopify", logo("shopify"), "Shopify", SOURCE_TABS, "code", {
        "kind": "code", "files": [{"path": "connectors/shopify/connector.json", "label": "connector.json"}, {"path": "connectors/shopify/connector.py", "label": "connector.py"}],
        "file": "connectors/shopify/connector.py", "editable": False, "lines": [{"n": i + 1, "text": t, "op": None} for i, t in enumerate(text)]},
        actions=[act("ui.open_file", "Open in editor", args={"path": "connectors/shopify/connector.py"})])


def settings() -> dict[str, Any]:
    return panel("shopify", logo("shopify"), "Shopify", SOURCE_TABS, "settings", {"kind": "settings", "groups": [
        {"title": "How it starts", "fields": [
            {"id": "start.webhook", "label": "Receive webhooks", "help": "Shopify calls Racky when something happens.", "type": "switch", "value": True, "options": None, "error": None},
            {"id": "start.every", "label": "Also ask", "help": "Catches what a webhook may have missed.", "type": "choice", "value": "6h", "error": None,
             "options": [{"id": "1h", "label": "Every hour"}, {"id": "6h", "label": "Every 6 hours"}, {"id": "", "label": "Never"}]}]},
        {"title": "Account", "fields": [{"id": "connection", "label": "Shopify", "help": None, "type": "sign_in", "value": "acme.myshopify.com", "options": None, "error": None}]}]},
        actions=[act("settings.save", "Save", "primary", args={"node": "shopify"})])


def customer_agent() -> dict[str, Any]:
    return {"rev": 1, "agent": {"id": "claude", "title": "Claude Code", "text": "On your Claude plan", "session": "s-1"}, "state": {"text": "Building 2 apps", "tone": "ai"},
            "building": [{"node": "postgres", "mark": logo("postgres"), "title": "PostgreSQL", "stage": "sign-in", "progress": 0.5, "by": "claude"},
                         {"node": "mixpanel", "mark": logo("mixpanel"), "title": "Mixpanel", "stage": "real test", "progress": 0.85, "by": "codex"}],
            "messages": [said("m1", "user", "Connect every app Acme uses into one customer table."),
                         step("m2", "Found 10 apps", "5 webhooks, 4 APIs and databases, 1 site without an API."),
                         step("m3", "Split the work between 3 agents", "Two on Claude Code and one on Codex."),
                         step("m4", "7 apps connected", "Each one was tested with real data.", "good")],
            "questions": [], "needs": [{"id": "sign-in:linkedin", "mark": logo("linkedin"), "text": "LinkedIn Ads needs you", "action": act("sign_in", "Sign in", "primary", args={"node": "linkedin"})}],
            "auto_fix": None, "suggestion": {"mark": logo("shopify"), "text": "What if Shopify renames a field?"}, "ask": {"placeholder": "Ask for a change", "off": None}}


AUTO_FIX = {"on": False, "title": "Apply fixes without asking", "text": "Only when every check passes", "ask": "Claude's code will go live before you see it."}
HEIGHTS = [13, 15, 12, 14, 13, 16, 14, 12, 13, 15, 14, 21, 13, 12, 15, 14, 13, 14, 16, 13, 12, 14, 15, 13, 14, 12, 13, 15, 14, 22]


def hotel(state: str, end: int = 213) -> dict[str, Any]:
    """`review`: conserto pronto, esperando a pessoa. `healthy`: tudo certo. `end`: a última corrida da faixa."""
    ok = state == "healthy"
    later = "ok" if ok else "waiting"
    wait = ("Waiting", "neutral")
    foot = lambda text: (text, "neutral") if ok else wait
    page = {"type": "page", "address": "hotels.example/floripa", "lines": [["Praia Norte", "R$ 412"], ["Lagoa Inn", "R$ 298"], ["Casa do Morro", "R$ 530"]], "bar": {"text": "GET /api/v2/rates 200", "tone": "neutral"}}
    rules = ["price above zero", "no repeated hotel", "rows within 10%"]
    nodes = [
        card("start", icon("clock"), "Daily", "06:00", foot=("Next: tomorrow", "neutral"), role="start", drag=True),
        card("hotels", logo("@hotel-prices/hotels_example"), "hotels.example", "Cloud computer", "ok" if ok else "needs_you", ("1,291 rows in 38 s", "neutral") if ok else ("Fix ready for you", "info"), [page], role="source", drag=True),
        card("exchange-rates", logo("wise"), "Exchange rates", "GET /v1/rates", foot=("3 rows in 0.4 s", "neutral"), role="source", mono=True, drag=True),
        card("clean-prices", logo("python"), "Clean prices", "clean_prices()", later, foot("1,291 rows in 2 s"), [{"type": "pairs", "dim": not ok, "lines": [["Praia Norte", "412.00"], ["Lagoa Inn", "298.50"]]}], role="step", mono=True, drag=True),
        card("prices-look-right", icon("shield"), "Prices look right", "3 checks", later, foot("All pass"), [{"type": "checks", "lines": [{"text": r, "state": later} for r in rules]}], role="check", drag=True),
        card("postgres", logo("postgres"), "Postgres", "hotel_prices", later, foot("1,291 rows upserted"), role="destination", mono=True, drag=True),
        card("archive", logo("aws_s3"), "S3 archive", "hotels/{date}", later, foot("1 file, 84 KB"), role="destination", mono=True, drag=True)]
    links = [("start", "hotels"), ("start", "exchange-rates"), ("hotels", "clean-prices"), ("exchange-rates", "clean-prices"), ("clean-prices", "prices-look-right"),
             ("prices-look-right", "postgres"), ("prices-look-right", "archive")]
    placed = {"start": (14, 176), "hotels": (176, 28), "exchange-rates": (176, 300), "clean-prices": (428, 40), "prices-look-right": (428, 236), "postgres": (660, 40), "archive": (660, 184), "add": (660, 344)}
    last = {"text": "28 clean, 2 fixed by Claude", "tone": "ai"} if ok else {"text": "28 clean, 1 fixed by Claude, 1 waiting", "tone": "info"}
    more = {11: ", fixed by Claude", 29: ", fixed by Claude" if ok else ", waiting for you"}
    runs = [{"h": h, "tone": "ai" if i == 11 else last["tone"] if i == 29 else "neutral", "run": end - 29 + i, "title": f"Run {end - 29 + i}{more.get(i, '')}"} for i, h in enumerate(HEIGHTS)]
    off = {} if ok else {"off": "Run 213 stopped before it read everything."}
    return {"rev": 1, "name": "hotel-prices", "client": None, "mode": "runs", "place": "aws", "badge": {"text": "Healthy", "tone": "good"} if ok else {"text": "Waiting for you", "tone": "info"},
            "views": VIEWS, "view": "steps", "places": None, "actions": [act("run", "Run now", icon="play")], "menu": menu("hotel-prices"),
            "strip": {"kind": "runs", "label": "Last 30 runs", "bars": runs, "text": last["text"], "action": act("replay", "Replay run 213", "plain", icon="replay", args={"run": 213}, **off)},
            "notice": None, "canvas": layout.steps(nodes, links, moved=placed, ghost=ghost("Add a step")), "select": {"node": "postgres", "tab": "data"} if ok else {"node": "hotels", "tab": "fix"}}


FIX_TABS = [("fix", "Fix"), ("data", "Data"), ("code", "Code"), ("logs", "Logs"), ("settings", "Settings")]


def fix() -> dict[str, Any]:
    lines = [(" ", '@source(runs_on="computer", retries=3)'), (" ", "def hotels(page):"), ("-", '    for card in page.select(".rate-card"):'), ("-", '        yield {"hotel": card.text(".name"),'), ("-", '               "price": card.text(".price")}'),
             ("+", '    rates = page.wait_for_json("/api/v2/rates")'), ("+", '    for h in rates["hotels"]:'), ("+", '        yield {"hotel": h["name"], "price": h["price"]}')]
    return panel("hotels", logo("@hotel-prices/hotels_example"), "hotels.example", FIX_TABS, "fix", {
        "kind": "fix", "why": None, "warnings": [], "tested": [{"text": t, "state": "ok"} for t in ("1,291 rows on today's page", "Same 1,284 hotels as yesterday", "3 of 3 checks pass")],
        "files": [{"mark": logo("python"), "file": "hotel_prices.py", "note": "3 lines changed", "lines": [{"op": o, "text": t} for o, t in lines]}], "hosts": None, "held": None, "hash": "9d1c"},
        actions=[act("fix.discard", "Discard", "plain", args={"fix": "f-1"}), act("fix.approve", "Approve and resume", "primary", args={"fix": "f-1", "hash": "9d1c"})])


def data() -> dict[str, Any]:
    rows = [("Praia Norte", "412.00", "75.40"), ("Lagoa Inn", "298.50", "54.63"), ("Casa do Morro", "530.00", "96.99"), ("Pousada Vento Sul", "245.90", "45.00"), ("Ilha Central", "367.00", "67.16")]
    return panel("postgres", logo("postgres"), "Postgres", FIX_TABS, "data", {
        "kind": "data", "columns": [{"id": "hotel", "label": "hotel", "align": "left", "mono": False}, {"id": "price_brl", "label": "price_brl", "align": "right", "mono": True},
                                    {"id": "price_usd", "label": "price_usd", "align": "right", "mono": True}, {"id": "collected_on", "label": "collected_on", "align": "left", "mono": True}],
        "rows": [{"key": f"{h}/2026-12-23", "cells": [h, b, u, "2026-12-23"]} for h, b, u in rows], "selected": "Lagoa Inn/2026-12-23", "more": "5",
        "source": {"title": "Where this row came from", "items": [
            {"label": "Request", "marks": [logo("@hotel-prices/hotels_example")], "text": "GET hotels.example/api/v2/rates?page=2", "mono": True}, {"label": "Answer", "marks": [], "text": "200 in 0.32 s", "mono": True},
            {"label": "Collected", "marks": [], "text": "06:41:33 by hotels-1", "mono": True}, {"label": "Loaded", "marks": [logo("postgres"), logo("aws_s3")], "text": "Run 213, Postgres and S3", "mono": True}]},
    }, caption="hotel_prices, 5 of 1,291 rows")


def logs() -> dict[str, Any]:
    lines = [("06:00:00", "run 213 started", "neutral"), ("06:00:01", "exchange-rates ok, 3 rows", "neutral"), ("06:00:14", "hotels try 1 failed: price not found", "bad"), ("06:00:39", "hotels try 2 failed after a 25 s wait", "bad"),
             ("06:01:44", "hotels try 3 failed after a 65 s wait", "bad"), ("06:01:44", "run paused, finished steps kept", "neutral"), ("06:01:46", "Claude opened hotels-1", "ai"), ("06:02:34", "fix ready, waiting for approval", "info")]
    return panel("hotels", logo("@hotel-prices/hotels_example"), "hotels.example", FIX_TABS, "logs", {"kind": "logs", "more": None, "lines": [{"at": a, "text": t, "tone": o} for a, t, o in lines]}, caption="Run 213")


def hotel_agent(state: str) -> dict[str, Any]:
    review = [step("m1", "Run 213 stopped at hotels.example", "3 tries, no prices on the page. Finished steps were kept.", "bad"), step("m2", "Opened the page in a cloud computer", "hotels-1, same login and same region as the run"),
              step("m3", "Found what changed", "Prices left the HTML. They now load from GET /api/v2/rates."), step("m4", "Rewrote hotels()", "3 lines changed"),
              step("m5", "Tested the fix", "1,291 rows, the same 1,284 hotels as yesterday plus 7 new, 3 of 3 checks"),
              said("m6", "say", "The fix is ready. Approve it and the run continues from hotels.example, without repeating the steps that already worked.")]
    healthy = [step("m7", "Fix approved and live", "hotels() reads /api/v2/rates"), step("m8", "Run 213 finished", "1,291 rows in Postgres and S3", "good"),
               said("m9", "say", "All healthy. The next run is tomorrow at 06:00, and it is plain Python: I only come back if something breaks.")]
    where = [said("m1", "user", "I don't want a machine on all day. Make it serverless."), step("m2", "Read the last 30 runs", "Only hotels.example takes long: 38 s, because it opens a browser."),
             step("m3", "hotels-1 found a shortcut", "The agent inside the computer saw the prices come from an API that answers without a browser. It proposed moving the step out.", mark=logo("codex")),
             step("m4", "Looked at what you have in AWS", "shop-prod and acme-archive are now on the canvas, ready to use.", mark=logo("aws")),
             said("m5", "say", "This is where I would run each step. Drag a step to another row if you disagree. I create nothing until you approve.")]
    waiting = {"text": "Waiting for you", "tone": "info"}
    return {"rev": 1, "agent": {"id": "claude", "title": "Claude Code", "text": "On your Claude plan", "session": "s-2"}, "state": {"text": "Watching", "tone": "neutral"} if state == "healthy" else waiting,
            "building": [], "messages": {"review": review, "healthy": healthy, "where": where}[state], "questions": [], "needs": [], "auto_fix": None if state == "where" else AUTO_FIX,
            "suggestion": {"mark": None, "text": "What if it grows 100 times?" if state == "where" else "Alert me if a price drops 20%"}, "ask": {"placeholder": "Ask for a change", "off": None}}


def hotel_where() -> dict[str, Any]:
    lanes = [{"id": "clock", "mark": logo("aws_eventbridge"), "title": "EventBridge", "text": "starts the run"}, {"id": "browser", "mark": logo("aws_fargate"), "title": "Fargate browser", "text": "needs a real browser", "drop": "browser"},
             {"id": "function", "mark": logo("aws_lambda"), "title": "Lambda", "text": "short steps", "drop": "function"}, {"id": "job", "mark": logo("aws_fargate"), "title": "Fargate", "text": "long or heavy steps", "drop": "job"},
             {"id": "data", "mark": logo("aws"), "title": "Your data", "text": "found in your account"}]
    steps_ = [card("hotels", logo("@hotel-prices/hotels_example"), "hotels.example", "2 s, API only", "new", lane="function"), card("exchange-rates", logo("wise"), "Exchange rates", "0.4 s", "new", lane="function"),
              card("clean-prices", logo("python"), "Clean prices", "2 s", "new", lane="function"), card("prices-look-right", icon("shield"), "Prices look right", "3 checks", "new", lane="function")]
    data_ = [card("postgres", logo("aws_rds"), "shop-prod", "RDS Postgres"), card("archive", logo("aws_s3"), "acme-archive", "S3 bucket")]
    links = [("start", "hotels"), ("start", "exchange-rates"), ("hotels", "clean-prices"), ("exchange-rates", "clean-prices"), ("clean-prices", "prices-look-right"), ("prices-look-right", "postgres"), ("prices-look-right", "archive")]
    base = hotel("review")
    places = [{"id": i, "label": l, "logo": i, "selected": i == "aws"} for i, l in (("aws", "AWS"), ("gcp", "Google Cloud"), ("azure", "Azure"))] + [{"id": "mac", "label": "This Mac", "logo": "mac", "selected": False}]
    return {**base, "view": "where", "places": places, "actions": [], "menu": menu("hotel-prices", place="this Mac"),
            "strip": {"kind": "where", "options": [{"id": "today", "label": "Today"}, {"id": "claude", "label": "Claude's choice"}], "selected": "claude", "text": "Nothing stays on between runs. Under US$ 1 a month."},
            "canvas": layout.where(lanes, card("start", icon("clock"), "Daily", "06:00"), steps_, data_, links), "select": {"node": "hotels", "tab": "plan"}}


def thing(mark: str, kind: str, name: str, detail: str, change: str = "create", state: str = "todo", **more: Any) -> dict[str, Any]:
    return {"mark": logo(mark), "kind": kind, "name": name, "detail": detail, "change": change, "state": state, "public": False, "keeps": False, "error": None, **more}


def plan() -> dict[str, Any]:
    made = [("aws_eventbridge", "EventBridge", "daily", "Every day at 06:00"), ("aws_lambda", "Lambda", "run", "Runs the 4 steps, tries 3 times"), ("aws_sqs", "SQS", "work", "Queue, none lost"), ("aws_dynamodb", "DynamoDB", "state", "What already ran"),
            ("aws_s3", "S3", "files", "The rows of each run"), ("aws_iam", "IAM role", "run", "1 table and 1 bucket")]
    return panel("hotels", logo("@hotel-prices/hotels_example"), "hotels.example", [("plan", "Plan"), ("code", "Code"), ("terminal", "Terminal")], "plan", {
        "kind": "plan", "question": {"title": "Where hotels.example runs", "text": "Good. The API answers without a browser, so nothing has to stay on.", "options": [
            {"id": "browser", "mark": logo("aws_fargate"), "title": "Fargate browser", "text": None, "selected": False}, {"id": "function", "mark": logo("aws_lambda"), "title": "Lambda", "text": "Claude's choice", "selected": True},
            {"id": "job", "mark": logo("aws_fargate"), "title": "Fargate", "text": None, "selected": False}]},
        "does": "create", "columns": ["Will create", "Name", "Detail"], "rows": [thing(*one) for one in made], "warnings": [], "steps": [], "keep_data": None,
        "accounts": [{"id": "acme-data", "label": "acme-data", "text": "Ana, us-east-1", "selected": True}, {"id": "acme-dev", "label": "acme-dev", "text": "Ana, us-east-1", "selected": False}],
        "files": [{"path": "racky-hotel-prices-app.json", "label": "CloudFormation"}, {"path": "racky-hotel-prices-data.json", "label": "CloudFormation, files"}], "cost": "Under US$ 1 a month", "hash": "5f0c"},
        caption="acme-data, us-east-1. Under US$ 1 a month", actions=[act("plan.approve", "Create in AWS", "primary", args={"plan": "p-1", "hash": "5f0c"})])


def terminal() -> dict[str, Any]:
    lines = [("hotels-1", "codex", "racky pipeline propose hotels --runs function", "neutral"), ("", None, "the API answers without a browser, tested 3 times", "neutral"), ("builder", "claude", "aws sts get-caller-identity", "neutral"),
             ("", None, "acme-data, signed in by you in the browser", "neutral"), ("builder", "claude", "aws rds describe-db-instances", "neutral"), ("", None, "shop-prod", "neutral")]
    return panel("hotels", logo("@hotel-prices/hotels_example"), "hotels.example", [("plan", "Plan"), ("code", "Code"), ("terminal", "Terminal")], "terminal",
                 {"kind": "terminal", "lines": [{"who": w, "mark": logo(m) if m else None, "text": t, "tone": o} for w, m, t, o in lines]})


def account_menu(id: str, who: str, another: bool) -> list[dict[str, Any]]:
    more = [act("sign_in", "Add another account", "plain", icon="plus", args={"id": id.rpartition("/")[2]})] if another else []
    return [act("connection.show", who, "plain", off="Used by customer-360 and hotel-prices"), *more,
            act("connection.remove", "Sign out", "danger", args={"connection": id}, ask="Sign out? customer-360 and hotel-prices stop asking for new data until you sign in again.")]


def connections() -> dict[str, Any]:
    def entry(id: str, mark: str, title: str, text: str, state: str | None = None, action: str | None = None, **more: Any) -> dict[str, Any]:
        return {"id": id, "mark": logo(mark), "title": title, "text": text, "mono": False, "state": {"text": state, "tone": "good"} if state else None,
                "action": act("connection.use" if action == "Add" else "sign_in", action, args={"id": id}) if action else None, "note": None, "selected": False,
                "menu": account_menu(id, text.replace("Sign in with ", "") + ", as Ana", another=":" not in id) if state == "Connected" else [], **more}
    both = ["This Mac", "Your cloud machine"]
    google, others = "Sign in with Google", [("shopify", "Shopify", True), ("hubspot", "HubSpot", True), ("salesforce", "Salesforce", False)]
    return {"rev": 1, "title": "Connections", "text": "Sign in once. Every pipeline can use it, on this Mac and in the cloud.",
            "ai": [entry("claude", "claude", "Claude Code", "Your Claude plan", "Signed in", places=both), entry("codex", "codex", "Codex", "Your ChatGPT plan", "Signed in", places=both)],
            "ai_note": "You sign in inside the original tool. Racky never sees or stores that login.",
            "clouds": [entry("aws", "aws", "AWS", "aws login", "Signed in", mono=True, selected=True), entry("gcp", "gcp", "Google Cloud", "gcloud auth login", action="Sign in", mono=True), entry("azure", "azure", "Azure", "az login", action="Sign in", mono=True)],
            "clouds_text": "Pick one when you set up Racky. Claude builds there with the official command line tool, on your login.",
            "found": {"mark": logo("aws"), "title": ["Found in your", "AWS", "account"], "text": "No host or password to type. Drop any of these on a pipeline.", "items": [
                entry("rds:shop-prod", "aws_rds", "shop-prod", "Postgres on RDS", "Connected"), entry("s3:acme-archive", "aws_s3", "acme-archive", "S3 bucket", "Connected"), entry("redshift:analytics", "aws_redshift", "analytics", "Redshift", action="Add"),
                entry("sqs:orders-events", "aws_sqs", "orders-events", "SQS queue", action="Add"), entry("s3:site-logs", "aws_s3", "site-logs", "S3 bucket", action="Add"), {**entry("secrets", "aws_secrets", "4 passwords", "Secrets Manager"), "note": "Never copied"}]},
            "found_note": "Only the agent that builds uses this login. Agents that browse the web never get it.",
            "databases": [], "databases_add": act("sign_in", "Add a database", icon="plus", args={"provider": "postgres"}), "pages": None,
            "others": [entry("google/bigquery", "bigquery", "BigQuery", google, "Connected"), entry("google/calendar", "google_calendar", "Google Calendar", google, "Connected"), entry("google/sheets", "google_sheets", "Google Sheets", google, action="Sign in"),
                       *(entry(i, i, t, f"Sign in with {t}", "Connected") if on else entry(i, i, t, f"Sign in with {t}", action="Sign in") for i, t, on in others)]}


def sign_in(state: str) -> dict[str, Any]:
    base = {"rev": 1, "id": "si-1", "mark": logo("slack"), "title": "Sign in to Slack", "state": state, "text": None, "steps": [], "url": None, "code": None, "fields": [], "account": None, "goes_to": {"text": "Goes only to slack.com.", "by": None}, "actions": []}
    cancel = act("sign_in.cancel", "Cancel", "plain", args={"id": "si-1"})
    return base | {
        "app": {"text": "Slack asks for an app of your own. You do this once.", "steps": [{"text": "Open this ready form, choose your workspace and click Create.", "url": "https://api.slack.com/apps?new_app=1"}, {"text": "In Basic Information, under App Credentials, copy the Client ID.", "url": None}],
                "fields": [{"id": "client_id", "label": "Client ID", "secret": False, "help": None}],
                "actions": [cancel, act("sign_in.next", "Continue", "primary", args={"id": "si-1"})]},
        "browser": {"text": "Continue in your browser. This closes by itself.", "url": "https://slack.com/oauth/v2/authorize", "actions": [cancel, act("ui.open", "Open again", args={"url": "https://slack.com/oauth/v2/authorize"})]},
        "install": {"mark": logo("aws"), "title": "Sign in to AWS", "text": "The AWS tool is not on this Mac yet.", "goes_to": None, "steps": [{"text": "Install it from the official page", "url": "https://aws.amazon.com/cli/"}],
                    "actions": [cancel, act("sign_in.again", "Check again", "primary", args={"id": "si-1"})]},
        "window": {"mark": logo("site"), "title": "Sign in to portal.example", "text": "Sign in on the window that opened. Racky never sees the password.", "goes_to": {"text": "Goes only to portal.example.", "by": "Connector written by Claude."},
                   "actions": [cancel]},
        "checking": {"text": "Checking with Slack", "actions": [cancel]},
        "confirm": {"text": "Confirm on this Mac.", "actions": [cancel]},
        "code": {"mark": logo("github"), "title": "Sign in to GitHub", "text": "Type this code on the page that opened.", "goes_to": {"text": "Goes only to github.com and api.github.com.", "by": None}, "code": "WDJB-MJHT", "url": "https://github.com/login/device", "actions": [cancel]},
        "key": {"mark": logo("stripe"), "title": "Connect Stripe", "text": "You type this once. Racky keeps it in the vault on this Mac.", "goes_to": {"text": "Goes only to api.stripe.com.", "by": None}, "steps": [{"text": "Open API keys in Stripe and click Create secret key.", "url": "https://dashboard.stripe.com/apikeys"}, {"text": "Choose custom permissions, never full access.", "url": None}],
                "fields": [{"id": "access_token", "label": "Secret key", "secret": True, "help": "Starts with rk_live_ or rk_test_"}], "actions": [cancel, act("sign_in.next", "Connect", "primary", args={"id": "si-1"})]},
        "done": {"text": "Signed in", "account": "Acme workspace, as Ana", "actions": [act("sign_in.close", "Done", "primary", args={"id": "si-1"})]},
        "failed": {"text": "Slack said no: you chose Cancel on its page.", "actions": [cancel, act("sign_in.again", "Try again", "primary", args={"id": "si-1"})]},
    }[state]


def many() -> dict[str, Any]:
    """35 apps de um cliente só: a tela tem que continuar clara."""
    hooks = "shopify stripe whatsapp hubspot google_calendar slack notion jira zendesk intercom typeform twilio github mailchimp".split()
    asked = "postgres google_sheets mixpanel linkedin salesforce airtable quickbooks asana mysql mongodb trello monday clickup dropbox google_drive google_ads meta linear snowflake".split()
    group = lambda i, m, t, ids, s: Group(i, m, t, [tile(x.replace("_", "-"), "site" if i == "sites" else x, x.replace("_", " ").title(), x.title() if i == "sites" else x) for x in ids], s,
                                          colors={x.replace("_", "-"): facts.color(logo("site" if i == "sites" else x)) for x in ids})
    groups = [group("webhooks", logo("webhook"), "Webhooks", hooks, service("service:webhooks", ("gcp_run", "Cloud Run", "receives webhooks"), ("gcp_pubsub", "Pub/Sub", "queue, none lost"))),
              group("asked", icon("clock"), "APIs and databases", asked, service("service:asked", ("gcp_scheduler", "Cloud Scheduler", "every 15 minutes"), ("gcp_run", "Cloud Run", "asks for new data"))),
              group("sites", icon("monitor"), "No API", ["supplier", "carrier"], service("service:sites", ("gcp_run", "Cloud Run job", "every morning"), ("chromium", "Browser", "opens the site")))]
    cards = [card("clean", logo("python"), "Clean", "dates, money, repeats"), card("join", logo("python"), "Join", "same person, one row"), card("bigquery", logo("bigquery"), "BigQuery", "updated just now", text_tone="good", body=[{"type": "count", "value": "1,204,118", "label": "customers"}]),
             card("postgres-out", logo("postgres"), "Postgres", "waiting for the server", "failed"), card("slack-out", logo("slack"), "Slack", "alerts on big orders")]
    return customer() | {"name": "acme-everything", "place": "gcp", "badge": {"text": "35 of 35 connected", "tone": "good"}, "menu": menu("acme-everything", place="Google Cloud"),
                         "notice": {"tone": "warn", "text": "Postgres is not answering. 214 rows are waiting and nothing was lost.", "action": act("ui.select", "See", args={"node": "postgres-out", "tab": "logs"})},
                         "canvas": layout.live(groups, cards, [("clean", "join"), ("join", "bigquery"), ("join", "postgres-out"), ("bigquery", "slack-out")], ghost("Add an app"))}


def new() -> dict[str, Any]:
    return customer() | {"name": "new-pipeline", "client": None, "place": "mac", "badge": {"text": "Empty", "tone": "neutral"}, "actions": [], "menu": menu("new-pipeline", place=""),
                         "strip": {"kind": "live", "on": False, "mark": None, "title": None, "text": "Nothing has arrived yet", "count": "0 events today", "action": None}, "canvas": layout.live([], [], [], ghost("Add an app")), "select": None}


def build_doc() -> dict[str, Any]:
    order = ["shopify", "stripe", "postgres", "whatsapp", "sheets", "hubspot", "mixpanel", "calendar", "carrier"]
    frames: list[dict[str, Any]] = [{"t": 0, "badge": {"text": "0 of 10 connected", "tone": "ai"}, "message": said("m1", "user", "Connect every app Acme uses into one customer table."),
                                     "nodes": {i: {"state": "idle", "progress": None, "by": None} for i in [*order, "linkedin"]}}]
    for n, i in enumerate(order):
        frames.append({"t": round(1.2 + n * 1.1, 1), "badge": None, "message": None, "nodes": {i: {"state": "building", "progress": 0.15, "by": "codex" if n % 3 == 2 else "claude"}}})
        frames.append({"t": round(1.9 + n * 1.1, 1), "badge": None, "message": None, "nodes": {i: {"state": "building", "progress": 0.75, "by": "codex" if n % 3 == 2 else "claude"}}})
        frames.append({"t": round(2.6 + n * 1.1, 1), "badge": {"text": f"{n + 1} of 10 connected", "tone": "ai"}, "message": None, "nodes": {i: {"state": "ok", "progress": None, "by": None}}})
    frames.append({"t": 12.5, "badge": None, "message": step("m4", "9 apps connected", "Each one was tested with real data.", "good"), "nodes": {"linkedin": {"state": "needs_you", "progress": None, "by": None}}})
    return {"seconds": 14, "frames": sorted(frames, key=lambda f: f["t"])}


def add() -> dict[str, Any]:
    items = [("shopify", "Shopify", "webhook"), ("stripe", "Stripe", "webhook"), ("gmail", "Gmail", "mailbox"), ("google_sheets", "Google Sheets", "API"), ("postgres", "PostgreSQL", "database"), ("webhook", "Any app", "webhook")]
    return {"title": "Add an app", "items": [{"id": i, "mark": logo(i), "title": t, "text": k, "action": act("add", "Add", args={"app": i, "after": None})} for i, t, k in items], "more": None, "ask": {"text": 'Build a connector for "Acme ERP"', "action": act("connector.build", "Build", args={"name": "Acme ERP"})}}


def message(id: str, role: str, text: str | None = None, tool: dict[str, Any] | None = None, at: str = "14:02") -> dict[str, Any]:
    return {"id": id, "role": role, "text": text, "tool": tool, "at": at}


def sessions() -> dict[str, Any]:
    rows = [("s-1", "claude", "customer-360", "Claude Code, building 2 apps", "Working", "ai"), ("s-2", "claude", "hotel-prices", "Claude Code, fix ready", "Waiting for you", "info"),
            ("s-3", "codex", "Mixpanel connector", "Codex, started by customer-360", "Working", "ai"), ("s-4", "claude", "orders-sync", "Claude Code, 2 days ago", "Finished", "neutral")]
    return {"rev": 1, "title": "Sessions", "text": "Every agent running on this Mac. Write here or in Racky, it is the same conversation.",
            "rows": [{"id": i, "mark": logo(m), "title": t, "text": x, "state": {"text": s, "tone": o}} for i, m, t, x, s, o in rows], "off": None, "empty": None}


def chat(state: str) -> dict[str, Any]:
    ask = {"placeholder": "Write to Claude Code", "off": None}
    messages = [
        message("m1", "user", "Connect every app Acme uses into one customer table."),
        message("m2", "assistant", "Acme uses **10 apps**. Five of them can call us the moment something happens, so those come in by webhook:\n\n- Shopify, Stripe, WhatsApp, HubSpot, Google Calendar\n- "
                "PostgreSQL, Google Sheets, Mixpanel and LinkedIn Ads are asked every 15 minutes\n- the carrier has no API, so a browser opens its site every morning\n\nI will split this between 3 agents."),
        message("m3", "tool", None, {"name": "Bash", "title": "Checked the pipeline", "text": "racky pipeline check customer-360", "state": "ok", "out": "10 apps, 2 steps, 2 destinations. No problem found."}),
        message("m4", "tool", None, {"name": "Task", "title": "Started an agent for Mixpanel", "text": "racky-pipeline-connector", "state": "running", "out": None}),
        message("m5", "assistant", "| App | Rows | Checked with |\n|---|---|---|\n| Shopify | 1,204 | real orders |\n| Stripe | 318 | real invoices |\n\nThe field `total_price` arrives as text, so I read it like this:\n\n```python\ndef rows(ctx, event):\n    return "
                "{\"orders\": [event.body]}\n```\n\nDocs: https://shopify.dev/docs/api"),
        message("m6", "note", "Shopify, Stripe and 5 more apps are connected.")]
    doc = {"rev": 1, "id": "s-1", "title": "customer-360", "mark": logo("claude"), "state": {"text": "Working", "tone": "ai"}, "messages": messages, "older": None, "asks": None, "ask": ask}
    return doc | {"working": {}, "asks": {"state": {"text": "Waiting for you", "tone": "info"}, "asks": {"text": "Claude wants to run: racky pipeline plan customer-360", "options": [], "where": "Answer in Racky"},
                                          "ask": ask | {"off": "Answer the question first."}},
                  "closed": {"state": {"text": "Racky is closed", "tone": "neutral"}, "messages": messages[:2], "ask": ask | {"off": "Open Racky to use this."}}}[state]


def computers() -> dict[str, Any]:
    items = [("hotels-1", "Codex, opening hotels.example", "This Mac", "Working", "ai", "s-3"), ("carrier-1", "Browser, every morning", "AWS, us-east-1", "Off until 06:00", "neutral", None)]
    return {"rev": 1, "title": "Computers", "text": "Each agent that opens a website gets its own computer.", "off": None, "empty": None,
            "items": [{"id": i, "title": i, "text": t, "where": w, "state": {"text": s, "tone": o}, "session": c, "picture": None} for i, t, w, s, o, c in items]}


def tables() -> dict[str, Any]:
    items = [("hotel-prices/postgres", "postgres", "hotel_prices", "hotel-prices, 1,291 rows"), ("customer-360/customers", "bigquery", "customers", "customer-360, 48,214 rows"), ("ads-spend/spend", "sqlite", "ads_spend", "ads-spend, 9,120 rows")]
    shown = data()
    return {"rev": 1, "title": "Data", "text": "Every table your pipelines fill.", "items": [{"id": i, "mark": logo(m), "title": t, "text": x} for i, m, t, x in items], "selected": items[0][0],
            "table": {"caption": shown["caption"], **{k: shown["body"][k] for k in ("columns", "rows", "more")}}, "empty": None}


def library() -> dict[str, Any]:
    known = [("shopify", "Shopify", "Orders, customers and refunds", "webhook and API"), ("stripe", "Stripe", "Payments, invoices and customers", "webhook and API"), ("whatsapp", "WhatsApp", "Messages from your business number", "webhook"),
             ("gmail", "Gmail", "New e-mails and their spreadsheets", "mailbox"), ("google_sheets", "Google Sheets", "Rows of a sheet, both ways", "API"), ("bigquery", "BigQuery", "Tables, both ways", "database"), ("postgres", "PostgreSQL", "Tables, both ways", "database"),
             ("slack", "Slack", "Messages and alerts", "webhook and API")]
    row = lambda i, t, x, k: {"id": i, "mark": logo(i), "title": t, "text": x, "kind": k}
    return {"rev": 1, "title": "Library", "text": "Connectors Racky already has. Missing one? An agent builds it.", "items": [row(*k) for k in known],
            "yours": [row("@customer-360/carrier_portal", "Carrier", "Shipments and delivery dates", "site"), row("@hotel-prices/hotels_example", "hotels.example", "Room prices", "site")],
            "action": act("ui.build_connector", "Build a connector", icon="plus")}


PULSE = {"source": "shopify", "at": "12:04:31", "text": "Order of R$ 249.90", "count": "1,285 events today", "tone": "good"}

DOCS = {
    "home": lambda: home("10 apps, live", "info", True), "home.apps": lambda: home("7 apps, live", "neutral", False) | {"needs": [linkedin_needs()]}, "home.web": lambda: home("10 apps, live", "ai", False),
    "home.empty": lambda: {"rev": 1, "status": None, "here": [], "new": NEW, "needs": [], "pipelines": [], "agents": [], "empty": {"title": "No pipelines yet", "text": "Tell Claude what data you need and where it should end up.", "action": act("ui.new", "New pipeline", "primary", icon="plus")}},
    "customer-360": customer, "customer-360.panel.arrives": arrives, "customer-360.panel.live": happening, "customer-360.panel.code": code, "customer-360.panel.settings": settings, "customer-360.agent": customer_agent,
    "customer-360.build": build_doc, "customer-360.pulse": lambda: PULSE, "hotel-prices.review": lambda: hotel("review"), "hotel-prices.healthy": lambda: hotel("healthy"), "hotel-prices.where": hotel_where,
    "hotel-prices.panel.fix": fix, "hotel-prices.panel.data": data, "hotel-prices.panel.logs": logs, "hotel-prices.panel.plan": plan, "hotel-prices.panel.terminal": terminal,
    "hotel-prices.agent.review": lambda: hotel_agent("review"), "hotel-prices.agent.healthy": lambda: hotel_agent("healthy"), "hotel-prices.agent.where": lambda: hotel_agent("where"),
    "sessions": sessions, "chat": lambda: chat("working"), "chat.asks": lambda: chat("asks"), "chat.closed": lambda: chat("closed"), "computers": computers, "data": tables, "library": library,
    "acme-everything": many, "new-pipeline": new, "connections": connections, "add": add,
    **{f"sign-in.{s}": (lambda s=s: sign_in(s)) for s in ("app", "browser", "code", "key", "done", "failed", "install", "window", "checking", "confirm")},
}


KINDS = {"customer-360": "pipeline", "hotel-prices.review": "pipeline", "hotel-prices.healthy": "pipeline", "hotel-prices.where": "pipeline", "acme-everything": "pipeline", "new-pipeline": "pipeline"}


def kind(name: str) -> str:
    """De qual documento este arquivo é exemplo: `hotel-prices.panel.fix` → `panel`."""
    parts = name.split(".")
    return KINDS.get(name) or next((part for part in parts if part in shapes.DOCUMENTS), "pipeline")


def text(name: str) -> str:
    doc = DOCS[name]()
    problems = shapes.wrong(kind(name), doc)
    if problems:
        raise SystemExit(f"{name} is not what 05-telas.md says:\n  " + "\n  ".join(problems[:20]))
    return json.dumps(doc, ensure_ascii=False, indent=1) + "\n"


def main() -> None:
    from fixtures import build_views, more_views  # este arquivo rodado direto é `__main__`: o dicionário tem que ser um só

    build_views.DOCS.update(more_views.MORE)
    OUT.mkdir(exist_ok=True)
    texts = {name: build_views.text(name) for name in build_views.DOCS}
    for old in OUT.glob("*.json"):
        if old.stem not in texts:
            old.unlink()
    for name, said_ in texts.items():
        (OUT / f"{name}.json").write_text(said_, "utf-8")
    print(f"{len(texts)} documents in {OUT}")


if __name__ == "__main__":
    main()
