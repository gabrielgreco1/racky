"""Os exemplos do que as imagens aprovadas não mostram: estados, folhas e painéis (`05-telas.md`). Mesmas peças de `build_views.py`."""

from __future__ import annotations

from typing import Any

from fixtures.build_views import (FIX_TABS, SOURCE_TABS, account_menu, act, card, connections, customer, customer_agent, ghost, hotel, icon, logo, many, menu,
                                  panel, plan, said, step, thing)
from racky.control.views import facts, layout

HOTELS = logo("@hotel-prices/hotels_example")
CARRIER = logo("@customer-360/carrier_portal")
WHERE_TABS = [("plan", "Plan"), ("code", "Code"), ("terminal", "Terminal")]
PLACES = (("aws", "AWS"), ("gcp", "Google Cloud"), ("azure", "Azure"), ("mac", "This Mac"))


def places(selected: str, off: dict[str, str] | None = None) -> list[dict[str, Any]]:
    return [{"id": i, "label": label, "logo": i, "selected": i == selected, "off": (off or {}).get(i)} for i, label in PLACES]


# ---- começar


def new() -> dict[str, Any]:
    said_ = {"aws": "Signed in", "gcp": "Sign in first", "azure": "Sign in first", "mac": "Works while this Mac is on"}
    return {"title": "New pipeline", "ask": {"placeholder": "Every order from the shop, in one clean table"}, "name": {"label": "Name", "help": "Optional. Racky makes one from what you write."},
            "clients": [{"name": "Acme", "letter": "A", "color": "#5b5fd6"}, {"name": "Globex", "letter": "G", "color": "#2f8f6b"}],
            "places": [{"id": i, "label": label, "logo": i, "text": said_[i], "selected": i == "aws", "off": None} for i, label in PLACES],
            "agents": [{"id": "claude", "label": "Claude Code", "logo": "claude", "selected": True, "off": None}, {"id": "codex", "label": "Codex", "logo": "codex", "selected": False, "off": None}],
            "action": act("create", "Create", "primary")}


def just_created() -> dict[str, Any]:
    return customer_agent() | {"state": {"text": "Reading your request", "tone": "ai"}, "building": [], "needs": [], "auto_fix": None, "suggestion": None,
                               "messages": [said("m1", "user", "Every order from the shop, in one clean table.")]}


def questions() -> dict[str, Any]:
    return customer_agent() | {
        "state": {"text": "Waiting for your answers", "tone": "info"}, "building": [], "needs": [], "suggestion": None,
        "messages": [said("m1", "user", "Every order from the shop, the price lists our supplier e-mails me and the carrier's website, in one clean table. Tell me when something is late."),
                     step("m2", "Drew the whole pipeline", "3 sources, 1 step, 1 table. Each part lights up when it is ready.")],
        "questions": [{"id": "q-1", "mark": logo("shopify"), "text": "Which shop is it? Its name or address.", "options": [], "answer": "acme.myshopify.com"},
                      {"id": "q-2", "mark": logo("email"), "text": "Which mailbox gets the supplier's lists, and from which address?", "options": [], "answer": None},
                      {"id": "q-3", "mark": None, "text": "When is an order late?", "options": ["Not delivered by the promised date", "Not shipped after 2 days"], "answer": None}]}


def asking() -> dict[str, Any]:
    """Mais de três coisas esperando: três cartões e o resto numa linha."""
    signs = [("shopify", "shopify", "Shopify needs you"), ("mail", "email", "Your mailbox needs you"), ("linkedin", "linkedin", "LinkedIn Ads needs you"), ("bigquery", "bigquery", "BigQuery needs you")]
    return customer_agent() | {"state": {"text": "Waiting for you", "tone": "info"}, "suggestion": None, "needs": [
        {"id": "asks:s-1", "mark": logo("claude"), "text": "Claude is asking something", "action": act("ui.open", "Answer", "primary", args={"topic": "chat/s-1"})},
        *({"id": f"sign-in:{i}", "mark": logo(m), "text": t, "action": act("sign_in", "Sign in", "primary", args={"node": i})} for i, m, t in signs)]}


def stopped() -> dict[str, Any]:
    doc = customer_agent()
    return doc | {"state": {"text": "Stopped", "tone": "warn"}, "building": [{**doc["building"][0], "stage": "Stopped. Ask Claude to continue."}],
                  "needs": [{"id": "stopped", "mark": logo("claude"), "text": "Claude stopped before the end", "action": act("ask", "Continue", "primary", args={"text": "Continue from where you stopped."})}]}


# ---- os estados de uma corrida


def _with(doc: dict[str, Any], states: dict[str, tuple[str, str, str]]) -> dict[str, Any]:
    nodes = [node | {"state": states[node["id"]][0], "foot": {"text": states[node["id"]][1], "tone": states[node["id"]][2]}} if node["id"] in states else node for node in doc["canvas"]["nodes"]]
    return doc | {"canvas": doc["canvas"] | {"nodes": nodes}}


def running() -> dict[str, Any]:
    doc = _with(hotel("review", 214), {"hotels": ("ok", "1,291 rows in 38 s", "neutral"), "clean-prices": ("running", "Cleaning 1,291 rows", "neutral"), "prices-look-right": ("waiting", "Waiting", "neutral")})
    wires = [w | {"tone": "live", "flow": True} if w["to"] == "clean-prices" else w for w in doc["canvas"]["wires"]]
    return doc | {"badge": {"text": "Running", "tone": "neutral"}, "actions": [act("stop", "Stop", icon="cross", args={"run": 214})], "menu": menu("hotel-prices", running=True),
                  "canvas": doc["canvas"] | {"wires": wires}, "strip": doc["strip"] | {"bars": [*doc["strip"]["bars"][:-1], doc["strip"]["bars"][-1] | {"h": 21, "tone": "neutral", "title": "Run 214, running"}], "text": "Run 214 started at 14:02", "action": None}, "select": {"node": "clean-prices", "tab": "logs"}}


def fixing() -> dict[str, Any]:
    doc = _with(hotel("review"), {"hotels": ("fixing", "Claude is reading the page", "ai")})
    return doc | {"badge": {"text": "Claude is fixing it", "tone": "ai"}, "select": {"node": "hotels", "tab": "logs"}}


def paused() -> dict[str, Any]:
    doc = _with(hotel("healthy"), {"start": ("ok", "Paused", "neutral")})
    return doc | {"badge": {"text": "Paused", "tone": "neutral"}, "actions": [act("unpause", "Resume", "primary", icon="play")], "menu": menu("hotel-prices", paused=True), "strip": doc["strip"] | {"action": None}}


def offline() -> dict[str, Any]:
    doc = customer()
    return doc | {"strip": doc["strip"] | {"on": False}, "notice": {"tone": "warn", "text": "No answer from AWS since 14:02. The pipeline keeps running there.", "action": None}}


def limit() -> dict[str, Any]:
    doc = customer()
    return doc | {"badge": {"text": "Daily limit reached", "tone": "warn"}, "strip": doc["strip"] | {"on": False, "count": "20,000 events today"},
                  "actions": [act("allow.today", "Allow more today", "primary"), act("ui.select", "Settings", args={"node": "pipeline", "tab": "settings"})],
                  "notice": {"tone": "warn", "text": "214 events are waiting. They run at midnight, or now if you allow more.", "action": None}}


def holding() -> dict[str, Any]:
    return customer() | {"notice": {"tone": "warn", "text": "Shopify stopped sending total_price. 12 orders were saved without it.",
                                    "action": act("ui.select", "See them", args={"node": "shopify", "tab": "held:i-9"})}, "select": {"node": "shopify", "tab": "held:i-9"}}


# ---- onde roda


LANES = {
    "aws": [("clock", "aws_eventbridge", "EventBridge", "checks every minute", None), ("browser", "aws_fargate", "Fargate browser", "needs a real browser", "browser"),
            ("function", "aws_lambda", "Lambda", "short steps", "function"), ("job", "aws_fargate", "Fargate", "long or heavy steps", "job")],
    "gcp": [("clock", "gcp_scheduler", "Cloud Scheduler", "checks every minute", None), ("browser", "gcp_run", "Cloud Run job", "needs a real browser", "browser"),
            ("function", "gcp_run", "Cloud Run", "short steps", "function"), ("job", "gcp_run", "Cloud Run job", "long or heavy steps", "job")]}


def _group(id: str, mark: dict[str, str], title: str, marks: list[dict[str, str]], lane: str) -> dict[str, Any]:
    return card(id, mark, title, None, "ok", body=[{"type": "marks", "marks": marks[:4], "more": max(0, len(marks) - 4)}], lane=lane)


def _live_where(base: dict[str, Any], place: str, groups: list[tuple[str, dict[str, str], str, str]], steps_: list[tuple[str, str, str]], ends: list[tuple[str, str, str, str]], cost: str, to: list[tuple[str, str]]) -> dict[str, Any]:
    """Ao vivo: uma caixa por JEITO DE CHEGAR, depois os passos. As duas primeiras colunas são os grupos."""
    shown = {g["id"]: g for g in base["canvas"]["nodes"] if g["shape"] == "service"}
    tiles = [n for n in base["canvas"]["nodes"] if n["shape"] == "tile"]
    boxes = [_group(f"service:{i}", mark, title, marks, lane) for i, mark, title, lane in groups if f"service:{i}" in shown for marks in [of_group(base, i)]]
    boxes += [card(i, logo("python"), title, text, "ok", lane="function") for i, title, text in steps_]
    lanes = [{"id": i, "mark": logo(m), "title": t, "text": x, "drop": d} for i, m, t, x, d in LANES[place]] + [{"id": "data", "mark": icon("table"), "title": "Your data", "text": "where it ends up"}]
    states = {n["id"]: n["state"] for n in base["canvas"]["nodes"]}
    data = [card(i, logo(m), title, text, states[i]) for i, m, title, text in ends]
    links = [("clock", "service:asked"), ("clock", "service:sites"), *((f"service:{g[0]}", steps_[0][0]) for g in groups), *((a[0], b[0]) for a, b in zip(steps_, steps_[1:])), *to]
    return base | {"view": "where", "places": places(place, {"mac": "Apps that send events need a cloud: nothing outside can call this Mac."}), "actions": [], "notice": None, "strip": {"kind": "where", "selected": "today", "text": cost, "options": [{"id": "today", "label": "Today"}, {"id": "claude", "label": "Claude's choice"}]},
                   "canvas": layout.where(lanes, card("clock", icon("clock"), "Clock", "every 15 minutes"), boxes, data, links), "select": {"node": "service:webhooks", "tab": "plan"}}


def of_group(base: dict[str, Any], group: str) -> list[dict[str, str]]:
    """Os logos de um grupo, na ordem da tela: os tiles entre a altura do título dele e a do próximo."""
    services = [n for n in base["canvas"]["nodes"] if n["shape"] == "service"]
    tops = sorted(s["y"] - 24 for s in services) + [10**6]
    top = next(s["y"] - 24 for s in services if s["id"] == f"service:{group}")
    end = tops[tops.index(top) + 1]
    marks = [n["mark"] for n in base["canvas"]["nodes"] if n["shape"] == "tile" and top <= n["y"] < end]
    more = next((n for n in base["canvas"]["nodes"] if n["shape"] == "more" and top <= n["y"] < end), None)
    return marks + [logo("app")] * (int(more["title"][1:]) if more else 0)


GROUPS = [("webhooks", logo("webhook"), "Webhooks", "function"), ("asked", icon("clock"), "APIs and databases", "function"), ("sites", icon("monitor"), "No API", "browser")]


def customer_where() -> dict[str, Any]:
    return _live_where(customer(), "aws", GROUPS, [("clean", "Clean", "dates, money, repeats"), ("join", "Join", "same person, one row")],
                       [("customers", "bigquery", "customers", "BigQuery table"), ("slack", "slack", "#sales", "Slack channel")], "Nothing stays on between events. Under US$ 1 a month.", [("join", "customers"), ("customers", "slack")])


def many_where() -> dict[str, Any]:
    return _live_where(many(), "gcp", GROUPS, [("clean", "Clean", "dates, money, repeats"), ("join", "Join", "same person, one row")],
                       [("bigquery", "bigquery", "customers", "BigQuery table"), ("postgres-out", "postgres", "customers", "Postgres table"), ("slack-out", "slack", "#sales", "Slack channel")], "Nothing stays on between events. About US$ 4 a month.",
                       [("join", "bigquery"), ("join", "postgres-out"), ("bigquery", "slack-out")])


def orders(view: str) -> dict[str, Any]:
    """Um pipeline inteiro neste Mac: sem webhook, tudo é perguntado."""
    sources = [("shop", "shopify", "Shopify", "orders, every 5 minutes"), ("prices", "email", "Supplier e-mail", "a list by e-mail"), ("carrier", "@orders-sync/carrier_portal", "Carrier", "every 30 minutes")]
    links = [("shop", "one-table"), ("prices", "one-table"), ("carrier", "one-table"), ("one-table", "orders"), ("orders", "late-orders")]
    base = {"rev": 1, "name": "orders-sync", "client": None, "mode": "live", "place": "mac", "badge": {"text": "Live", "tone": "good"}, "views": customer()["views"], "view": view, "places": None, "actions": [],
            "menu": menu("orders-sync", place="this Mac"), "notice": None, "select": {"node": "shop", "tab": "arrives"},
            "strip": {"kind": "live", "on": True, "mark": logo("email"), "title": "Supplier e-mail", "text": "New price list, 412 rows", "count": "96 events today", "action": act("ui.hold_view", "Freeze this line", "plain", icon="pause")}}
    if view == "where":
        boxes = [card(i, logo(m), t, x) for i, m, t, x in sources] + [card("one-table", logo("python"), "One table", "price and shipment of each order"), card("orders", logo("postgres"), "orders", "Postgres table"), card("late-orders", icon("alert"), "Late orders", "tells you once")]
        return base | {"places": places("mac"), "strip": {"kind": "where", "selected": "today", "text": "Works while this Mac is on and Racky is open. Free.", "options": [{"id": "today", "label": "Today"}]},
                       "canvas": layout.here({"id": "mac", "mark": logo("mac"), "title": "This Mac", "text": "everything runs here"}, boxes, links), "select": {"node": "shop", "tab": "plan"}}
    tiles = [{"id": i, "shape": "tile", "mark": logo(m), "title": t, "label": {"shop": "Shopify", "prices": "Email", "carrier": "Carrier"}[i], "state": "ok", "progress": None, "by": None, "drag": False} for i, m, t, _ in sources]
    peek = lambda id, text, mark="racky": {"id": id, "shape": "service", "state": "ok", "drag": False, "rows": [{"mark": logo("mac"), "title": "This Mac", "text": text, "tone": "neutral"}]}  # noqa: E731
    groups = [layout.Group("asked", icon("clock"), "APIs and databases", [tiles[0]], peek("service:asked", "asks every 5 min"), colors={"shop": facts.COLORS["shopify"]}),
              layout.Group("mail", icon("mail"), "E-mail", [tiles[1]], peek("service:mail", "looks every minute")),
              layout.Group("sites", icon("monitor"), "No API", [tiles[2]], peek("service:sites", "opens the site"), colors={"carrier": facts.OWN})]
    cards = [card("one-table", logo("python"), "One table", "price and shipment of each order", body=[{"type": "join", "to": "Order 5821", "marks": [logo("shopify"), logo("email"), logo("@orders-sync/carrier_portal")]}]),
             card("orders", logo("postgres"), "Postgres", "updated just now", text_tone="good", body=[{"type": "count", "value": "3,418", "label": "orders"}]), card("late-orders", icon("alert"), "Late orders", "tells you once")]
    return base | {"canvas": layout.live(groups, cards, [("one-table", "orders"), ("orders", "late-orders")], ghost("Add an app"))}


# ---- painéis


def versions() -> dict[str, Any]:
    def row(version: int, at: str, by: str, why: str, text: str | None = None) -> dict[str, Any]:
        now = version == 7
        return {"version": version, "at": at, "by": by, "why": why, "current": now, "text": text,
                "action": None if now else act("rollback", "Go back", "outline", args={"version": version}, ask=f"Go back to version {version}? It goes live right away.")}
    return panel("pipeline", logo("python"), "hotel-prices", [("versions", "Versions"), ("settings", "Settings")], "versions", {"kind": "versions", "rows": [
        row(7, "Dec 23, 06:41", "You", "Fix for hotels.example: prices moved to an API"), row(6, "Dec 20, 14:10", "You", "New check: rows within 10%", "Undoes the fix of Dec 23 to hotels.example"),
        row(5, "Dec 12, 06:03", "Claude, by itself", "Fix for hotels.example: new class name", "Undoes the fix of Dec 23 to hotels.example and 1 more")]})


def nothing_to_fix() -> dict[str, Any]:
    return panel("postgres", logo("postgres"), "Postgres", FIX_TABS, "fix", {"kind": "empty", "title": "Nothing to fix", "text": "When a run breaks, the change shows up here for you to approve.", "action": None})


def change() -> dict[str, Any]:
    """Uma mudança com dois arquivos e um endereço novo. O caractere escondido aparece por extenso."""
    one = [(" ", "def fetch(ctx):"), ("-", '    page = ctx.http.get("https://hotels.example/floripa")'), ("+", '    page = ctx.http.get("https://api.hotels.example/v2/rates")'), ("+", '    # \\u202e reversed text')]
    two = [(" ", ' "hosts": ['), ("-", '  "hotels.example"'), ("+", '  "hotels.example",'), ("+", '  "api.hotels.example"'), (" ", " ],")]
    lines = lambda given: [{"op": o, "text": t} for o, t in given]  # noqa: E731
    return panel("hotels", HOTELS, "hotels.example", [("fix", "Change"), *FIX_TABS[1:]], "fix", {
        "kind": "fix", "why": "The prices left the page. Now they come from the address the page itself asks, with the same columns.",
        "warnings": ["It changes more than one file"], "tested": [{"text": "1,291 rows, read for real", "state": "ok"}, {"text": "Same 1,284 hotels as yesterday", "state": "ok"}, {"text": "3 of 3 checks pass", "state": "ok"}],
        "files": [{"mark": logo("python"), "file": "connectors/hotels_example/connector.py", "note": "3 lines changed", "lines": lines(one)}, {"mark": icon("file"), "file": "connectors/hotels_example/connector.json", "note": "2 lines changed", "lines": lines(two)}],
        "hosts": [{"host": "api.hotels.example", "text": "The code will be able to send data there."}], "held": "Run 213 is waiting", "hash": "77ab"},
        actions=[act("fix.discard", "Discard", "plain", args={"fix": "f-2"}), act("fix.approve", "Approve with new address", "primary", args={"fix": "f-2", "hash": "77ab"})])


def held() -> dict[str, Any]:
    return panel("shopify", logo("shopify"), "Shopify", [("held", "Waiting"), *SOURCE_TABS], "held", {"kind": "held", "more": None, "rows": [
        {"id": f"h{n}", "mark": logo("shopify"), "title": f"Order {5821 + n}", "text": "total_price is missing", "at": f"14:0{n}:12"} for n in range(5)]},
        caption="5 of 12", actions=[act("discard", "It can be empty", "plain", args={"incident": "i-9"},
                                        ask="Let total_price be empty from now on? 12 orders stay as they were saved."),
                                    act("fix.start", "Fix with Claude", args={"incident": "i-9"})])


def building() -> dict[str, Any]:
    checks = [("Read the official docs", "ok"), ("Sign-in", "ok"), ("Code", "ok"), ("Sample test", "ok"), ("Real test", "waiting")]
    return panel("mixpanel", logo("mixpanel"), "Mixpanel", [("build", "Being built"), ("code", "Code")], "build", {"kind": "build", "progress": 0.75, "text": "It goes live when all pass.", "checks": [{"text": t, "state": s} for t, s in checks]})


def needs_you() -> dict[str, Any]:
    return panel("linkedin", logo("linkedin"), "LinkedIn Ads", [("arrives", "What arrives"), ("settings", "Settings")], "arrives", {
        "kind": "empty", "title": "LinkedIn Ads needs you once", "text": "Sign in and Racky starts asking for new data.", "action": act("sign_in", "Sign in to LinkedIn Ads", "primary", args={"provider": "linkedin", "node": "linkedin"})})


def _plan(body: dict[str, Any], actions: list[Any], caption: str = "acme-data, us-east-1. Under US$ 1 a month") -> dict[str, Any]:
    doc = plan()
    return doc | {"actions": actions, "caption": caption, "body": doc["body"] | body}


def plan_update() -> dict[str, Any]:
    rows = [thing("aws_lambda", "Lambda", "run", "Runs the 5 steps, tries 3 times", "update"), thing("aws_lambda", "Lambda", "in", "Receives webhooks", public=True), thing("aws_dynamodb", "DynamoDB", "state", "Another key", "replace", keeps=True),
            thing("slack", "Connection", "Slack (Acme)", "Your sign-in, goes only to slack.com"), thing("aws_s3", "S3", "files", "The rows of each run", "keep")]
    return _plan({"rows": rows, "question": None, "warnings": ["Undoes the fix of Dec 23 to hotels.example", "The table racky-hotel-prices-state has data and will be created again, empty."],
                  "steps": [{"text": "Before the first fix, open Claude Opus 5.6 in the model catalog and send it one message. That accepts its terms.",
                             "action": act("ui.open", "Open Amazon Bedrock", args={"url": "https://console.aws.amazon.com/bedrock/home?region=us-east-1"})}], "hash": "81aa"},
                 [act("fix.keep", "Keep the fix", "outline", args={"plan": "p-2"}), act("plan.approve", "Update AWS", "primary", args={"plan": "p-2", "hash": "81aa"})])


def plan_creating() -> dict[str, Any]:
    rows = plan()["body"]["rows"]
    states = ["done", "done", "doing", "todo", "todo", "todo"]
    return _plan({"question": None, "columns": ["Creating", "Name", "Detail"], "rows": [r | {"state": s} for r, s in zip(rows, states)]}, [])


def plan_failed() -> dict[str, Any]:
    rows = plan()["body"]["rows"]
    states = ["done", "done", "failed", "todo", "todo", "todo"]
    return _plan({"question": None, "columns": ["Creation stopped", "Name", "Detail"], "rows": [r | {"state": s, "error": "Your user cannot create queues. Ask for sqs:CreateQueue." if s == "failed" else None} for r, s in zip(rows, states)]},
                 [act("remove", "Remove", "danger", args={"place": "aws"}), act("plan.make", "Continue", "primary")])


def plan_done() -> dict[str, Any]:
    return _plan({"question": None, "columns": ["Created", "Name", "Detail"], "rows": [r | {"state": "done"} for r in plan()["body"]["rows"]]}, [act("remove", "Remove from AWS", args={"place": "aws"})])


def plan_remove() -> dict[str, Any]:
    rows = [r | {"change": "delete"} for r in plan()["body"]["rows"]]
    rows[3:5] = [r | {"keeps": True} for r in rows[3:5]]
    rows.append(thing("aws_lambda", "Lambda", "racky-hotel-prices-old", "Found, made by Racky", "delete"))
    return _plan({"does": "remove", "question": None, "columns": ["Will delete", "Name", "Detail"], "rows": rows, "warnings": ["What the runs saved is deleted for good. Your Postgres table stays."], "keep_data": {"on": True, "label": "Keep my tables and files"},
                  "hash": "c4d1"}, [act("plan.discard", "Cancel", "plain", args={"plan": "p-3"}), act("plan.approve", "Delete from AWS", "danger", args={"plan": "p-3", "hash": "c4d1"})], "acme-data, us-east-1")


def plan_mac() -> dict[str, Any]:
    rows = [thing("mac", "Clock", "every minute", "Asks the shop every 5 minutes, the site every 30"), thing("shopify", "Connection", "acme.myshopify.com", "Your sign-in, goes only to acme.myshopify.com"),
            thing("email", "Connection", "orders@acme.example", "Your sign-in, goes only to imap.acme.example"), thing("postgres", "Connection", "shop on localhost:5432", "Writes the table orders")]
    doc = panel("shop", logo("shopify"), "Shopify", WHERE_TABS, "plan", plan()["body"] | {"question": None, "columns": ["Will turn on", "Name", "Detail"], "rows": rows, "accounts": [], "files": [], "cost": "Free", "hash": "0b77"},
                caption="This Mac. Free", actions=[act("plan.approve", "Turn on", "primary", args={"plan": "p-4", "hash": "0b77"})])
    return doc


def _field(id: str, label: str, type: str, value: Any, help: str | None = None, options: list[tuple[str, str]] | None = None) -> dict[str, Any]:
    return {"id": id, "label": label, "help": help, "type": type, "value": value, "options": [{"id": i, "label": t} for i, t in options] if options else None, "error": None}


def start_settings() -> dict[str, Any]:
    days = [(str(n), day) for n, day in enumerate(("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"))]
    return panel("start", icon("clock"), "Daily", [("settings", "Settings")], "settings", {"kind": "settings", "groups": [{"title": "When it runs", "fields": [
        _field("at", "Time", "time", "06:00"), _field("days", "Days", "list", [i for i, _ in days], options=days), _field("zone", "Time zone", "text", "America/Sao_Paulo", "Next: tomorrow, 06:00")]}]},
        actions=[act("settings.save", "Save", "primary", args={"node": "start"})])


def pipeline_settings() -> dict[str, Any]:
    return panel("pipeline", logo("python"), "customer-360", [("versions", "Versions"), ("settings", "Settings")], "settings", {"kind": "settings", "groups": [
        {"title": "This pipeline", "fields": [_field("zone", "Time zone", "text", "America/Sao_Paulo"), _field("limits.events_per_day", "Events a day", "number", 20000, "Racky pauses when it gets there. Nothing is lost.")]},
        {"title": "When something breaks", "fields": [_field("repair.agent", "Who fixes it", "choice", "claude", options=[("claude", "Claude Code"), ("codex", "Codex")]),
            _field("limits.repair_usd_per_day", "Fix with this Mac closed", "number", 0, "Up to this many dollars a day, in your AWS account. 0 waits for your Mac.")]}]},
        actions=[act("settings.save", "Save", "primary", args={"node": "pipeline"})])


# ---- folhas e páginas


def add_step() -> dict[str, Any]:
    ideas = [("alert-price-drop", icon("bolt"), "Price drop alert", "Claude's idea")]
    ready = [("bigquery", logo("bigquery"), "BigQuery table", "Signed in with Google"), ("slack", logo("slack"), "Slack message", "Signed in as Ana"), ("google_sheets", logo("google_sheets"), "Google Sheets", "Signed in with Google")]
    add = lambda i, key: act("add", "Add", args={key: i, "after": "prices-look-right"})  # noqa: E731
    return {"title": "Add a step", "items": [*({"id": i, "mark": m, "title": t, "text": x, "action": add(i, "idea")} for i, m, t, x in ideas), *({"id": i, "mark": m, "title": t, "text": x, "action": add(i, "app")} for i, m, t, x in ready),
                                             {"id": "describe", "mark": icon("pencil"), "title": "Describe it", "text": "Claude writes the step", "action": act("ui.write", "Write", args={"text": "After Prices look right, "})}],
            "more": {"text": "All connectors", "action": act("ui.open", "Open", args={"topic": "library"})}, "ask": None}


def with_databases() -> dict[str, Any]:
    doc = connections()
    one = doc["others"][0] | {"id": "shop-prod", "mark": logo("postgres"), "title": "shop on db.acme.example", "text": "Postgres, as racky", "mono": False,
                              "menu": account_menu("shop-prod", "Postgres, as racky", another=False)}
    return doc | {"databases": [one], "pages": {"text": "1 page is open in your browser", "action": act("pages.close", "Close it", "plain")}}


def nothing(title: str, text: str, action: dict[str, Any] | None, **more: Any) -> dict[str, Any]:
    return {"rev": 1, "title": title, "text": "", "off": None, "empty": {"title": f"No {title.lower()} yet", "text": text, "action": action}, **more}


def late() -> dict[str, Any]:
    from fixtures.build_views import home
    doc = home("10 apps, live", "neutral", False)
    return doc | {"needs": [{"id": "vault", "pipeline": None, "title": "Keychain", "text": "Racky needs it to run hotel-prices", "tone": "info", "action": act("vault.unlock", "Unlock", "primary")},
                           {"id": "orders-sync:notice:n-1", "pipeline": "orders-sync", "title": "orders-sync", "text": "3 orders are late", "tone": "warn", "action": act("notice.seen", "See", args={"id": "n-1", "node": "orders", "tab": "data"})},
                           {"id": "supplier-catalog:notice:n-2", "pipeline": "supplier-catalog", "title": "supplier-catalog", "text": "Fixed while your Mac was closed", "tone": "info",
                            "action": act("notice.seen", "See", args={"id": "n-2", "node": "rows", "tab": "fix"}),
                            "other": act("rollback", "Go back", args={"version": 1}, ask="Go back to version 1? It goes live right away.")}],
                  "pipelines": [row | ({"dot": "warn"} if row["name"] == "orders-sync" else {}) for row in doc["pipelines"]]}


MORE = {
    "new": new, "new-pipeline.agent": just_created, "home.late": late, "customer-360.agent.questions": questions, "customer-360.agent.needs": asking, "customer-360.agent.stopped": stopped,
    "customer-360.where": customer_where, "acme-everything.where": many_where, "orders-sync": lambda: orders("steps"), "orders-sync.where": lambda: orders("where"),
    "hotel-prices.running": running, "hotel-prices.fixing": fixing, "hotel-prices.paused": paused, "customer-360.offline": offline, "customer-360.limit": limit, "customer-360.holding": holding,
    "hotel-prices.panel.versions": versions, "hotel-prices.panel.empty": nothing_to_fix, "hotel-prices.panel.change": change, "customer-360.panel.held": held, "customer-360.panel.build": building, "customer-360.panel.needs": needs_you,
    "hotel-prices.panel.plan.update": plan_update, "hotel-prices.panel.plan.creating": plan_creating, "hotel-prices.panel.plan.failed": plan_failed, "hotel-prices.panel.plan.done": plan_done, "hotel-prices.panel.plan.remove": plan_remove,
    "orders-sync.panel.plan": plan_mac, "hotel-prices.panel.start": start_settings, "customer-360.panel.pipeline": pipeline_settings, "add.step": add_step, "connections.databases": with_databases,
    "sessions.empty": lambda: nothing("Sessions", "Start one in Racky, or create a pipeline.", act("ui.new", "New pipeline", "primary", icon="plus"), rows=[]),
    "computers.empty": lambda: nothing("Computers", "One appears when an agent needs to open a website.", None, items=[]),
    "data.empty": lambda: nothing("Tables", "The first one appears when a pipeline saves something.", act("ui.new", "New pipeline", "primary", icon="plus"), items=[], selected=None, table=None) | {"title": "Data"},
}
