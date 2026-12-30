"""As fotos (`Look`) dos exemplos de `fixtures/views`, feitas à mão com os modelos de verdade e com o estado como o motor o escreve.

    customer(), hotel("review"), orders(), many(), empty()       cada uma aceita trocas: customer(seen={"problem": "no_answer"})
"""

from __future__ import annotations

import atexit
import dataclasses
import datetime as dt
import json
import shutil
import tempfile
import zoneinfo
from pathlib import Path
from typing import Any

from racky import model
from racky.control.look import Look, Seen
from racky.control.parts import Missing, Stage
from racky.control.store import Change, Link, Planned, Repair, Version
from racky.places.base import Account, Deployment, Item, Plan

ZONE = "America/Sao_Paulo"
_ROOT = Path(tempfile.mkdtemp(prefix="racky-looks-"))
atexit.register(shutil.rmtree, _ROOT, ignore_errors=True)
_known: dict[str, model.Pipeline] = {}


def at(text: str, day: str = "2026-12-23") -> float:
    return dt.datetime.fromisoformat(f"{day}T{text}").replace(tzinfo=zoneinfo.ZoneInfo(ZONE)).timestamp()


NOW = at("14:10:00")


def draw(name: str, nodes: list[dict[str, Any]], *, connectors: dict[str, dict[str, Any]] | None = None, good: bool = True, **about: Any) -> model.Pipeline:
    """O pipeline lido da pasta, como no serviço. `good=False`: um rascunho pela metade serve."""
    design = {"racky": 1, "name": name, "place": "aws", "region": "us-east-1", "zone": ZONE, "mode": "live", "nodes": nodes, **about}
    if design["place"] == "mac":
        design.pop("region")
    text = json.dumps([design, connectors], sort_keys=True)
    if text not in _known:
        folder = _ROOT / str(len(_known)) / name
        files = {"pipeline.json": design, **{f"connectors/{app}/connector.json": {"racky": 1, "app": app, "logo": "logo.svg", "kind": "app",
                "about": "One of the examples.", "hosts": [f"{app.replace('_', '-')}.example"], "asks": {"every": "15m"}, "gives": {"rows": {"key": ["id"],
                "fields": {"id": {"from": "id", "type": "id"}}}}, **one} for app, one in (connectors or {}).items()}}
        files |= {node["code"]: "def run(rows, ctx):\n    return rows\n" for node in nodes if node.get("code")}
        files |= {f"connectors/{app}/connector.py": "def fetch(ctx):\n    yield {}, {}\n" for app in connectors or {}}
        for file, data in files.items():
            path = folder / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data if isinstance(data, str) else json.dumps(data), "utf-8")
        found, problems = model.draft(folder)
        if good and problems:
            raise AssertionError(f"{name} has:\n" + "\n".join(map(str, problems)))
        _known[text] = found
    return _known[text]


def source(id: str, app: str, start: dict[str, Any] | None = None, **more: Any) -> dict[str, Any]:
    return {"id": id, "kind": "source", "connector": app, "connection": more.pop("connection", id), "start": start or {"webhook": True}, **more}


def deployed(name: str, place: str = "aws") -> Deployment:
    account = Account(place, "acme-data", "acme-data", "Ana", "" if place == "mac" else "us-east-1")
    return Deployment(place, name, account, account.region, "v7", at("06:00:00", "2026-12-01"), state="ready")


def look(draft: model.Pipeline, *, live: bool = True, place: str = "", seen: dict[str, Any] | None = None, link: dict[str, Any] | None = None,
         **more: Any) -> Look:
    about = {"folder": "/nowhere", "asked": "", "agent": "claude", "session": "s-1", "color": "#5b5fd6", **(link or {})}
    base = {"live": draft if live else None, "deployment": deployed(draft.name, place or draft.place) if live else None, "seen": Seen(**{"at": NOW, **seen})
            if seen is not None else None}
    return Look(draft.name, NOW, Link(**about), draft, **{**base, **more})


def change(one: Look, **new: Any) -> Look:
    """A mesma foto com outra coisa; `seen` recebe só o que muda."""
    if isinstance(new.get("seen"), dict) and one.seen:
        new["seen"] = dataclasses.replace(one.seen, **new["seen"])
    return dataclasses.replace(one, **new)


def arrived(rows: int = 10, **more: Any) -> dict[str, Any]:
    return {"rows": rows, "calls": 3, "seconds": 0.03, "at": NOW - 20, "real": NOW - 20, "state": "ok", "text": "", **more}


def plan(name: str, *, place: str = "aws", state: str = "open", does: str = "create", cost: str = "Under US$ 1 a month", **more: Any) -> Planned:
    account = Account(place, "acme-data", "acme-data", "Ana", "us-east-1")
    return Planned("p-1", Plan(place, name, account, "us-east-1", "v8", (Item("aws_lambda", "Lambda", "run", "Runs the 4 steps"),), cost, does=does),
                   NOW - 60, "agent", state=state, **more)


# ---- customer-360


CARRIER = {"carrier_portal": {"title": "Carrier", "kind": "site"}}


def customer_design() -> model.Pipeline:
    both, every = {"webhook": True, "every": "6h"}, {"every": "15m"}
    nodes = [source("shopify", "shopify", both, title="Shopify", tables=["orders"]), source("stripe", "stripe", both, title="Stripe", tables=["invoices"]),
            source("whatsapp", "whatsapp", title="WhatsApp", tables=["messages"]), source("hubspot", "hubspot", both, title="HubSpot", tables=["contacts"]),
            source("calendar", "google_calendar", both, title="Google Calendar"), source("postgres", "postgres", every, title="PostgreSQL",
            config={"table": "people"}), source("sheets", "google_sheets", every, title="Google Sheets",
            config={"sheet": "https://docs.google.com/spreadsheets/d/abc"}), source("mixpanel", "mixpanel", every, title="Mixpanel", tables=["people"]),
            source("linkedin", "linkedin_ads", every, title="LinkedIn Ads", tables=["daily_results"]), source("carrier", "carrier_portal", {"at": "06:00"},
            title="Carrier", runs="browser")]
    ids = [node["id"] for node in nodes]
    nodes += [{"id": "clean", "kind": "step", "title": "Clean", "text": "dates, money, repeats", "after": ids, "code": "steps/clean.py"},
              {"id": "join", "kind": "step", "title": "Join", "text": "same person, one row", "after": ["clean"],
               "match": {"by": ["email", "phone"], "into": "customer_id"}},
              {"id": "customers", "kind": "destination", "title": "BigQuery", "after": ["join"], "connector": "bigquery", "connection": "bigquery",
               "config": {"table": "customers"}, "key": ["customer_id"]},
              {"id": "slack", "kind": "destination", "title": "Slack", "text": "alerts on big orders", "after": ["customers"], "connector": "slack",
               "connection": "slack", "config": {"channel": "#sales"}, "how": "append",
               "when": [{"rule": "above", "field": "order_total", "value": 1000}]}]
    return draw("customer-360", nodes, connectors=CARRIER, client="Acme")


def customer(**new: Any) -> Look:
    ready = ("shopify", "stripe", "whatsapp", "hubspot", "calendar", "sheets", "carrier")
    nodes = {id: arrived() for id in (*ready, "clean", "join")}
    nodes["sheets"]["changes"] = [{"field": "total", "before": "R$ 249,90", "after": "249.90"}]
    nodes["carrier"]["changes"] = [{"field": "eta", "before": "24/12/26", "after": "2026-12-24"},
                                   {"field": "sent", "before": "23/12/26", "after": "2026-12-23"}]
    seen = {"nodes": nodes, "today": {"events": 1285}, "into": {"customers": {"rows": 48214, "written": 60110, "at": NOW - 9},
                                                                "slack": {"rows": None, "written": 31, "at": NOW - 4000}},
            "feed": ({"key": "f-9", "source": "shopify", "type": "orders/create", "text": "Order of R$ 249.90", "at": NOW - 9, "took": 0.034, "state": "ok",
                      "rows": 1},),
            "peeks": {"join": {"rows": [{"customer_id": "c-1", "name": "Ana Souza", "email": "ana@example.com"}], "types": {}}}}
    stages = {**{id: Stage("ready", 1.0, at=NOW - 9000 + 60 * n) for n, id in enumerate(ready)}, "postgres": Stage("sign-in", 0.5, "claude"),
              "mixpanel": Stage("real test", 0.85, "codex"), "linkedin": Stage("sign-in", 0.5)}
    missing = (Missing("postgres", "postgres", "PostgreSQL", ("postgres",), "new", "PostgreSQL needs you", show=False),
               Missing("linkedin", "linkedin_ads", "LinkedIn Ads", ("linkedin",), "new", "LinkedIn Ads needs you"))
    first = look(customer_design(), seen=seen, stages=stages, missing=missing, choice={"claude": {"carrier": {"runs": "browser", "why": "No API"}}, "mine": {},
            "account": None}, plans=(plan("customer-360", state="done"),), lines=lines(),
            link={"asked": "Connect every app Acme uses into one customer table."}, session={"state": "working", "text": "", "said": "", "session": "s-1"},
            talk=({"id": "m1", "who": "user", "text": "Connect every app Acme uses into one customer table.", "at": NOW - 9600},))
    return change(first, **new)


def lines() -> tuple[dict[str, Any], ...]:
    """O que `build.jsonl` guardou enquanto o pipeline era feito."""
    order = ["shopify", "stripe", "postgres", "whatsapp", "sheets", "hubspot", "mixpanel", "calendar", "carrier"]
    found: list[dict[str, Any]] = [{"kind": "note", "title": "Found 10 apps", "text": "5 webhooks, 4 APIs and databases, 1 site without an API.", "node": "",
                                    "by": "claude", "at": NOW - 9500},
                                   {"kind": "note", "title": "Split the work between 3 agents", "text": "Two on Claude Code and one on Codex.", "node": "",
                                    "by": "claude", "at": NOW - 9400}]
    for n, node in enumerate(order):
        found += [{"kind": "stage", "stage": stage, "node": node, "print": "x", "text": "", "by": "codex" if n % 3 == 2 else "claude",
                   "at": NOW - 9300 + 300 * n + 100 * k} for k, stage in enumerate(("docs", "sample test"))]
    found += [{"kind": "fact", "title": "7 apps connected", "text": "Each one was tested with real data.", "tone": "good", "node": "", "at": NOW - 300},
              {"kind": "idea", "title": "What if Shopify renames a field?", "text": "", "node": "shopify", "by": "claude", "at": NOW - 200}]
    return tuple({"id": f"l{n}", **one} for n, one in enumerate(sorted(found, key=lambda one: one["at"])))


# ---- hotel-prices


SPOTS = {"start": [14, 176], "hotels": [176, 28], "exchange-rates": [176, 300], "clean-prices": [428, 40], "prices-look-right": [428, 236],
         "postgres": [660, 40], "archive": [660, 184], "add": [660, 344]}
HEIGHTS = [13, 15, 12, 14, 13, 16, 14, 12, 13, 15, 14, 21, 13, 12, 15, 14, 13, 14, 16, 13, 12, 14, 15, 13, 14, 12, 13, 15, 14, 22]
TITLES = ["price above zero", "no repeated hotel", "rows within 10%"]


def hotel_design(hotels: str = "browser") -> model.Pipeline:
    nodes = [{"id": "hotels", "kind": "source", "title": "hotels.example", "connector": "hotels_example", "config": {"page": "https://hotels.example/floripa"},
            "runs": hotels}, {"id": "exchange-rates", "kind": "source", "title": "Exchange rates", "text": "GET /v1/rates", "connector": "wise_rates",
            "connection": "wise"}, {"id": "clean-prices", "kind": "step", "title": "Clean prices", "after": ["hotels", "exchange-rates"],
            "code": "steps/clean_prices.py"}, {"id": "prices-look-right", "kind": "check", "title": "Prices look right", "after": ["clean-prices"],
            "rules": [{"rule": "above", "field": "price_brl", "value": 0, "title": TITLES[0]}, {"rule": "unique", "fields": ["hotel"], "title": TITLES[1]},
            {"rule": "rows_within", "percent": 10, "title": TITLES[2]}]}, {"id": "postgres", "kind": "destination", "title": "Postgres",
            "after": ["prices-look-right"], "connector": "postgres", "connection": "shop-prod", "config": {"table": "hotel_prices"}, "key": ["hotel",
            "collected_on"]}, {"id": "archive", "kind": "destination", "title": "S3 archive", "after": ["prices-look-right"], "connector": "s3",
            "connection": "acme-archive", "config": {"path": "hotels/{date}"}, "how": "append"}]
    return draw("hotel-prices", nodes, mode="runs", schedule={"at": "06:00"}, connectors={"wise_rates": {"title": "Wise", "logo": "wise"},
            "hotels_example": {"title": "hotels.example", "short": "Hotels", "kind": "site", "hosts": ["hotels.example"], "settings": [{"name": "page",
            "title": "Page", "hint": "x"}]}})


def ran(id: str, state: str = "done", **more: Any) -> dict[str, Any]:
    rows = {"exchange-rates": 3}.get(id, 1291)
    seconds = {"hotels": 38, "exchange-rates": 0.4, "clean-prices": 2, "prices-look-right": 0.2}.get(id, 1.1)
    done = {"tries": 1, "seconds": seconds, "rows": rows, "started": NOW - 60, "raw": [f"{id}.jsonl"]} if state == "done" else {"tries": 0}
    if id == "prices-look-right" and state == "done":
        done["checks"] = [{"title": title, "state": "ok", "text": ""} for title in TITLES]
    if id == "archive" and state == "done":
        done["wrote"] = {"files": 1, "bytes": 84_000}
    return {"state": state, **done, **more}


NODES = ("hotels", "exchange-rates", "clean-prices", "prices-look-right", "postgres", "archive")


def history(last: dict[str, Any], *, end: int = 213, heights: list[int] | None = None) -> tuple[dict[str, Any], ...]:
    """30 corridas, a mais nova primeiro. A altura da barra diz quanto cada uma durou."""
    heights = heights or HEIGHTS
    found = []
    for n, height in enumerate(heights):
        started = at("06:00:00") - 86400 * (len(heights) - 1 - n)
        found.append({"id": end - len(heights) + 1 + n, "why": "schedule", "by": "", "state": "done", "started": started,
                      "ended": started + 2 ** ((height - 3) / 2), "nodes": {id: ran(id) for id in NODES}})
    return tuple(reversed([*found[:-1], found[-1] | last]))


def hotel(state: str = "review", **new: Any) -> Look:
    """`review`, `healthy`, `running`, `fixing` ou `paused`."""
    ok = state in ("healthy", "paused")
    broken = {"hotels": ran("hotels", "failed", error={"kind": "crash", "title": "hotels.example stopped on an error", "text": "price not found",
                                                       "incident": "i-1"}),
              "exchange-rates": ran("exchange-rates"), **{id: ran(id, "wait") for id in NODES[2:]}}
    first = {"healthy": {}, "paused": {}, "running": {"state": "running", "started": at("14:02:00"), "ended": None,
            "nodes": {**{id: ran(id) for id in NODES[:2]}, "clean-prices": ran("clean-prices", "running", started=NOW - 2), **{id: ran(id,
            "wait") for id in NODES[3:]}}}}.get(state, {"state": "waiting", "ended": None, "nodes": broken})
    runs = history(first, end=214 if state == "running" else 213)
    if ok:                                   # parou, esperou o conserto e terminou
        runs = (runs[0] | {"ended": at("06:41:40")}, *runs[1:])
    old = runs[29 - 11]
    fixes = [Change("f-0", "fix", "Fix for hotels.example", "new class name", "claude", old["started"] + 5, "b", "s0", "hotels", state="applied")]
    versions = [Version(5, "v5", "s0", old["started"] + 9, "app", "Fix for hotels.example", "f-0", "fix", "hotels")]
    if state != "running":
        fixes.insert(0, Change("f-1", "fix", "Fix for hotels.example", "prices moved to an API", "claude", at("06:02:34"), "b", "s1", "hotels",
                               state="applied" if ok else "ready", incident="i-1"))
    if ok:
        versions.insert(0, Version(7, "v7", "s1", at("06:41:00"), "app", "Fix for hotels.example", "f-1", "fix", "hotels"))
    repairs = ()
    if state == "fixing":
        fixes, repairs = fixes[1:], (Repair("r-1", "i-1", "hotels", "claude", NOW - 60, text="Claude is reading the page"),)
    seen = {"runs": runs, "nodes": {id: arrived(seconds=ran(id)["seconds"]) for id in NODES}, "paused": {"why": "Paused", "at": NOW - 50}
            if state == "paused" else None,
            "incidents": {"i-1": {"node": "hotels", "kind": "crash", "title": "hotels.example stopped on an error", "text": "price not found", "count": 3,
                                  "waiting": 0, "state": "open", "first": NOW - 99, "last": NOW - 90}} if state in ("review", "fixing") else {},
            "peeks": {"hotels": {"rows": [{"hotel": "Praia Norte", "price": "R$ 412"}, {"hotel": "Lagoa Inn", "price": "R$ 298"},
                                          {"hotel": "Casa do Morro", "price": "R$ 530"}],
                                 "types": {}, "request": {"method": "GET", "address": "https://hotels.example/api/v2/rates?page=2", "status": 200}},
                      "clean-prices": {"rows": [{"hotel": "Praia Norte", "price_brl": "412.00"}, {"hotel": "Lagoa Inn", "price_brl": "298.50"},
                                                {"hotel": "Casa do Morro", "price_brl": "530.00"}], "types": {"hotel": "text", "price_brl": "money"}}}}
    one = look(hotel_design(), seen=seen, changes=tuple(fixes), versions=tuple(versions), repairs=repairs, positions=SPOTS, link={"session": "s-2"},
               session={"state": "idle", "text": "", "said": "", "session": "s-2"})
    return change(one, **new)


def moving(**new: Any) -> Look:
    """O hotel-prices que roda neste Mac e vai para a AWS, sem o navegador."""
    done = hotel("healthy")
    live = dataclasses.replace(hotel_design(), place="mac", region=None)
    one = change(done, live=live, draft=hotel_design("function"), deployment=deployed("hotel-prices", "mac"), plans=(plan("hotel-prices"),),
                 choice={"claude": {"hotels": {"runs": "function", "why": "The API answers without a browser", "seconds": 2}}, "mine": {}, "account": None},
                 found={"shop-prod": {"logo": "aws_rds", "text": "Postgres on RDS"}, "acme-archive": {"logo": "aws_s3", "text": "S3 bucket"}})
    return change(one, **new)


# ---- os outros


def orders(**new: Any) -> Look:
    nodes = [source("shop", "shopify", {"every": "5m"}, title="Shopify", text="orders, every 5 minutes", tables=["orders"]),
             source("prices", "imap", {"every": "1m"}, title="Supplier e-mail", text="a list by e-mail", tables=["attachments"]),
             source("carrier", "carrier_portal", {"every": "30m"}, title="Carrier", text="every 30 minutes", runs="browser"),
             {"id": "one-table", "kind": "step", "title": "One table", "text": "price and shipment of each order", "after": ["shop", "prices", "carrier"],
              "match": {"by": ["order_id"], "into": "order_key"}},
             {"id": "orders", "kind": "destination", "title": "Postgres", "after": ["one-table"], "connector": "postgres", "connection": "shop-db",
              "config": {"table": "orders"}, "key": ["order_id"]}]
    draft = draw("orders-sync", nodes, connectors=CARRIER, place="mac",
                 alerts={"late-orders": {"from": "orders", "when": [{"rule": "passed", "field": "promised_date"}], "text": "Order {order_id} is late"}})
    seen = {"nodes": {id: arrived() for id in ("shop", "prices", "carrier", "one-table")}, "today": {"events": 96},
            "into": {"orders": {"rows": 3418, "at": NOW - 5}},
            "feed": ({"key": "f", "source": "prices", "type": "e-mail", "text": "New price list, 412 rows", "at": NOW - 5, "state": "ok", "rows": 412},
                     ), "peeks": {"one-table": {"rows": [{"order_id": 5821, "price": "10.00"}], "types": {}}}}
    return change(look(draft, seen=seen, link={"session": ""}), **new)


HOOKS = "shopify stripe whatsapp hubspot google_calendar slack notion jira zendesk intercom typeform twilio github mailchimp".split()
ASKED = ("postgres google_sheets mixpanel linkedin salesforce airtable quickbooks asana mysql mongodb trello monday clickup dropbox google_drive "
         "google_ads meta linear snowflake").split()


ALL_NEW = HOOKS[:4]


def many(**new: Any) -> Look:
    """35 apps de um cliente só."""
    own = {f"app_{id}": {"title": id.replace("_", " ").title(), "logo": id, "short": id[:10], "kind": "app"} for id in (*HOOKS, *ASKED)}
    own |= {id: {"title": id.title(), "logo": "site", "kind": "site"} for id in ("supplier", "carrier")}
    nodes = [source(id, f"app_{id}", {"webhook": True, "every": "6h"}) for id in HOOKS] + [source(id, f"app_{id}",
            {"every": "15m"}) for id in ASKED] + [source(id, id, {"at": "06:00"}, runs="browser") for id in ("supplier", "carrier")]
    hooks = {f"app_{id}": {"receives": {"signature": {"scheme": "github"}, "type": "body:type"}} for id in HOOKS}
    connectors = {app: {**one, **hooks.get(app, {})} for app, one in own.items()}
    for node in nodes:
        node["id"] = node["id"].replace("_", "-")
    ids = [node["id"] for node in nodes]
    nodes += [{"id": "clean", "kind": "step", "title": "Clean", "text": "dates, money, repeats", "after": ids, "code": "steps/clean.py"},
              {"id": "join", "kind": "step", "title": "Join", "text": "same person, one row", "after": ["clean"], "code": "steps/join.py"},
              {"id": "bigquery", "kind": "destination", "title": "BigQuery", "after": ["join"], "connector": "bigquery", "connection": "bigquery",
               "config": {"table": "customers"}, "key": ["customer_id"]},
              {"id": "postgres-out", "kind": "destination", "title": "Postgres", "after": ["join"], "connector": "postgres", "connection": "shop-db",
               "config": {"table": "customers"}, "key": ["customer_id"]},
              {"id": "slack-out", "kind": "destination", "title": "Slack", "text": "alerts on big orders", "after": ["bigquery"], "connector": "slack",
               "connection": "slack-out", "config": {"channel": "#sales"}, "how": "append"}]
    seen = {"nodes": {id: arrived() for id in (*ids, "clean", "join")} | {"postgres-out": arrived(state="waiting", text="Waiting for Postgres")},
            "today": {"events": 1285},
            "into": {"bigquery": {"rows": 1_204_118, "at": NOW - 5}, "slack-out": {"rows": None, "at": NOW - 5},
                     "postgres-out": {"rows": 1_203_904, "at": NOW - 900}},
            "feed": ({"key": "f", "source": "shopify", "type": "orders/create", "text": "Order of R$ 249.90", "at": NOW - 5, "state": "ok", "rows": 1},),
            "incidents": {"i-7": {"node": "postgres-out", "kind": "retry", "title": "Postgres is not answering", "text": "timeout", "count": 9,
                                  "waiting": 214, "state": "open", "last": NOW}}}
    draft = draw("acme-everything", nodes, connectors=connectors, place="gcp", region="us-central1", client="Acme")
    return change(look(draft, seen=seen, lines=lines(), choice={"claude": {"carrier": {"runs": "browser", "why": "No API"}}, "mine": {}, "account": None},
                       plans=(plan("acme-everything", place="gcp", state="done", cost="About US$ 4 a month"),)), **new)


def simple(name: str, schedule: dict[str, Any], heights: list[int], place: str = "aws", **new: Any) -> Look:
    """Uma tabela lida por horário."""
    nodes = [{"id": "rows", "kind": "source", "title": "Orders", "connector": "postgres", "connection": "shop-db", "config": {"table": "orders"}},
             {"id": "orders", "kind": "destination", "title": "Orders", "after": ["rows"], "connector": "sqlite", "config": {"table": "orders"}, "key": ["id"]}]
    runs = tuple({**run, "nodes": {"rows": ran("rows"), "orders": ran("orders")}} for run in history({}, heights=heights))
    return change(look(draw(name, nodes, mode="runs", place=place, schedule=schedule),
                       seen={"runs": runs, "nodes": {"rows": arrived(), "orders": arrived()}}), **new)


def empty(**new: Any) -> Look:
    return change(look(draw("new-pipeline", [], place="mac", good=False), live=False), **new)
