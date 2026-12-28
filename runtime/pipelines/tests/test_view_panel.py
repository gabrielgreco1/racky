"""O painel de baixo. Cada exemplo aprovado sai igual, campo por campo, de uma foto como as que o serviço tira."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from racky import model
from racky.control import watch
from racky.control.look import Look, Seen
from racky.control.parts import Missing, Parts, Rows, Stage
from racky.control.reader import Reader
from racky.control.server import Problem
from racky.control.store import Change, Link, Planned, Repair, Version
from racky.control.views import home, panel, shapes
from racky.model import Connector, Node, Pipeline, Timing
from racky.places import package
from racky.places.base import Account, Deployment, Item, Plan
from racky.ports import PlaceError
from tests.helpers_control import house
from tests.test_engine_world import ORDERS, World, box, check, source

VIEWS = Path(__file__).parent.parent / "fixtures" / "views"
ZONE, HOUR = "America/Sao_Paulo", 3600.0
MIDNIGHT = 1_797_994_800.0                                          # 23 dez 2026, 00:00 em São Paulo
NOW = MIDNIGHT + 14 * HOUR
FIELDS = {"email": {"type": "email"}, "order_total": {"from": "total_price", "type": "money", "decimal": "."},
          "ordered_at": {"from": "created_at", "type": "time"}}


STEP = {"text": "Before the first fix, open Claude Opus 5.6 in the model catalog and send it one message. That accepts its terms.", "title": "Open Amazon Bedrock", "url": "https://console.aws.amazon.com/bedrock/home?region=us-east-1"}


def example(name: str) -> dict[str, Any]:
    return json.loads((VIEWS / f"{name}.json").read_text("utf-8"))


def at(clock: str) -> float:
    hour, minute, second = (int(part) for part in (clock + ":00")[:8].split(":"))
    return MIDNIGHT + hour * HOUR + minute * 60 + second


def app(name: str, title: str, logo: str, **more: Any) -> Connector:
    return Connector(name, title, logo, **{"auth": {"provider": name}, **more})


def look(name: str, nodes: list[Node], apps: list[Connector], *, folder: Path | None = None, live: bool | list[str] = True, zone: str = ZONE,
         **more: Any) -> Look:
    """`live`: todos os nós, nenhum, ou só estes."""
    about = {key: more.pop(key) for key in ("mode", "schedule", "limits", "place") if key in more}
    draft = Pipeline(name, **{"place": "aws", "mode": "live", **about}, nodes=tuple(nodes), zone=zone, connectors={one.app: one for one in apps}, folder=folder)
    shown = [node.id for node in nodes] if live is True else live or []
    running = replace(draft, nodes=tuple(replace(node, after=tuple(one for one in node.after if one in shown)) for node in nodes
                                         if node.id in shown)) if shown else None
    account = Account(draft.place, "acme-data", "acme-data", "Ana", "us-east-1", "acme-data")
    made = Deployment(**{"place": draft.place, "pipeline": name, "account": account, "region": "us-east-1", "version": "v7", "at": at("06:41"),
                         "address": "https://in.acme.example"}) if running else None
    return Look(**{"name": name, "now": NOW, "link": Link(str(folder or "")), "draft": draft, "live": running, "deployment": made,
                   "seen": Seen(at=NOW) if running else None, **more})


CUSTOMER = [app("shopify", "Shopify", "shopify", receives={"signature": {"scheme": "shopify"}}, asks={"every": "6h"},
                gives={"orders": {"key": ["id"], "fields": FIELDS}}),
            app("whatsapp", "WhatsApp", "whatsapp", receives={}), app("stripe", "Stripe", "stripe", receives={}),
            app("google_calendar", "Google Calendar", "google_calendar", receives={}),
            app("hubspot", "HubSpot", "hubspot", receives={}), app("mixpanel", "Mixpanel", "mixpanel", asks={}),
            app("linkedin", "LinkedIn Ads", "linkedin", asks={}),
            app("bigquery", "BigQuery", "bigquery", kind="database", writes={"how": ["merge", "append"]})]


def customer(**more: Any) -> Look:
    sources = [Node(one.app, "source", one.title, connector=one.app, connection=one.app, webhook=one.receives is not None,
                    tables=("orders",) if one.app == "shopify" else (),
                    timing=Timing(every=21600) if one.app in ("shopify", "mixpanel", "linkedin") else None) for one in CUSTOMER[:-1]]
    ids = tuple(node.id for node in sources)
    nodes = [*sources, Node("clean", "step", "Clean", after=ids, code="steps/clean.py"),
             Node("join", "step", "Join", after=("clean",), match={"by": ["email"], "into": "customer_id"}),
             Node("customers", "destination", "BigQuery", after=("join",), connector="bigquery", connection="google", config={"table": "customers"},
                  key=("customer_id",))]
    return look("customer-360", nodes, CUSTOMER, **{"live": [node.id for node in nodes if node.id not in ("mixpanel", "linkedin")], **more})


HOTEL = [app("hotels_example", "hotels.example", "logo.svg", kind="site", auth={}, asks={}), app("exchange_rates", "Exchange rates", "wise", auth={}, asks={}),
         app("postgres", "PostgreSQL", "postgres", kind="database", writes={"how": ["merge", "append"]}),
         app("s3", "Amazon S3", "aws_s3", kind="files", writes={"how": ["append", "replace"]})]
RULES = tuple({"rule": rule, "field": "price"} for rule in ("above", "unique", "rows_within"))


def hotels(**more: Any) -> Look:
    nodes = [Node("hotels", "source", "hotels.example", connector="hotels_example", tables=("rates",)),
             Node("exchange-rates", "source", "Exchange rates", connector="exchange_rates"),
             Node("clean-prices", "step", "Clean prices", after=("hotels", "exchange-rates"), code="hotel_prices.py"),
             Node("prices-look-right", "check", "Prices look right", after=("clean-prices",), rules=RULES),
             Node("postgres", "destination", "Postgres", after=("prices-look-right",), connector="postgres", connection="shop",
                  config={"table": "hotel_prices"}, key=("hotel", "collected_on")),
             Node("archive", "destination", "S3", after=("prices-look-right",), connector="s3", connection="acme", config={"path": "hotels/{date}"},
                  how="append")]
    return look("hotel-prices", nodes, HOTEL, **{"mode": "runs", "schedule": Timing(at="06:00", zone=ZONE), **more})


def run(number: int = 213, state: str = "waiting", **nodes: Any) -> dict[str, Any]:
    done = {"state": "done", "files": ["runs/213/1.jsonl"], "rows": 1291}
    return {"id": number, "state": state, "started": at("06:00:00"), "ended": None,
            "nodes": {**dict.fromkeys(("exchange-rates", "clean-prices", "prices-look-right"), done), **nodes}}


def seen(**more: Any) -> Seen:
    return Seen(**{"at": NOW, **more})


def planned(state: str = "open", *, items: list[Item] | None = None, id: str = "p-1", place: str = "aws", account: Account | None = None,
            cost: str = "Under US$ 1 a month", does: str = "create",
            warnings: tuple[str, ...] = (), files: Mapping[str, str] | None = None, code_: tuple[Any, ...] = (),
            steps: tuple[Mapping[str, str], ...] = (), **more: Any) -> Planned:
    account = account or Account(place, "acme-data", "acme-data", "Ana", "us-east-1", "acme-data")
    files = {"racky-hotel-prices-data.json": "{}", "racky-hotel-prices-app.json": "{}"} if files is None else files
    return Planned(id, Plan(place, "hotel-prices", account, "us-east-1", "v8", tuple(items if items is not None else ITEMS), cost, warnings, does, files, {},
                            "ab" * 32, steps), NOW, "person", state, files=code_, **more)


ITEMS = [Item("aws_eventbridge", "EventBridge", "daily", "Every day at 06:00"), Item("aws_lambda", "Lambda", "run", "Runs the 4 steps, tries 3 times"),
         Item("aws_sqs", "SQS", "work", "Queue, none lost"),
         Item("aws_dynamodb", "DynamoDB", "state", "What already ran"), Item("aws_s3", "S3", "files", "The rows of each run"),
         Item("aws_iam", "IAM role", "run-role", "1 table and 1 bucket")]


def plain(value: Any) -> Any:
    """Um campo que falta e um vazio são a mesma coisa para quem desenha."""
    if isinstance(value, Mapping):
        return {name: plain(one) for name, one in value.items() if one is not None and name not in ("rev", "hash")}
    return [plain(one) for one in value] if isinstance(value, (list, tuple)) else value


class Case(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.parts: Parts = house(self)
        self.reader = self.parts.watch.reader.return_value
        self.reader.sample.return_value, self.reader.source.return_value = None, []
        self.reader.rows.return_value = self.reader.logs.return_value = self.reader.held.return_value = self.reader.alerts.return_value = Rows(())

    def open(self, look: Look, node: str, tab: str, view: str = "steps", **query: str) -> dict[str, Any]:
        doc = panel.document(self.parts, look, view, node, tab, query)
        self.assertEqual(shapes.wrong("panel", {"rev": 1, **doc}), [])
        return doc

    def same(self, name: str, doc: dict[str, Any], **known: str) -> None:
        """Igual ao exemplo. `known`: o que a imagem mostra e um lugar de verdade não dá, com o que ele dá no lugar."""
        text = json.dumps(plain(example(name)), ensure_ascii=False, sort_keys=True)
        for before, after in known.items():
            text = text.replace(before, after)
        self.assertEqual(plain(doc), json.loads(text))


class ExampleTests(Case):
    def test_what_arrives(self):
        self.reader.sample.return_value = {"method": "POST", "address": "/in/shopify", "headers": {}, "at": at("12:04:31"), "type": "orders/create",
                                           "table": "",
                                           "body": {"id": 5821, "email": "ana@example.com", "total_price": "249.90", "created_at": "2026-12-23T12:04:31-03:00"}}
        self.same("customer-360.panel.arrives", self.open(customer(), "shopify", "arrives"), **{"in.acme.example/shopify": "in.acme.example/in/shopify"})

    def test_live(self):
        said = [("shopify", "orders/create", "Order of R$ 249.90"), ("whatsapp", "messages", "Message received"),
                ("stripe", "invoice.paid", "Invoice paid, R$ 89.00"),
                ("google_calendar", "events.changed", "Meeting moved to 15:00"), ("hubspot", "contact.creation", "New contact")]
        feed = tuple({"key": f"e{n}", "source": source, "type": type, "text": text, "at": at("12:04:31") - 4 * n, "took": 0.034 + 0.007 * n, "state": "ok",
                      "rows": 1, "file": "", "trace": ""}
                     for n, (source, type, text) in enumerate(said))
        self.same("customer-360.panel.live", self.open(customer(seen=seen(feed=feed)), "shopify", "live"))

    def test_code(self):
        want = example("customer-360.panel.code")
        folder = self.parts.work / "customer-360"
        here = folder / "connectors" / "shopify"
        here.mkdir(parents=True)
        (here / "connector.json").write_text("{}")
        (here / "connector.py").write_text("\n".join(line["text"] for line in want["body"]["lines"]) + "\n", "utf-8")
        one = customer(folder=folder)
        one.live.connectors["shopify"] = replace(CUSTOMER[0], folder=here)
        self.same("customer-360.panel.code", self.open(one, "shopify", "code"))

    def test_the_code_of_a_box_without_code_is_its_own_piece_of_the_drawing(self):
        """A aba mostrava pipeline.json do começo: quem queria a conferência via a primeira fonte."""
        folder = self.parts.work / "customer-360"
        folder.mkdir(parents=True)
        nodes = [{"id": "shopify", "text": 'a "[{" in the text', "after": []}, {"id": "looks-right", "kind": "check", "rules": [{"rule": "present", "field": "email"}]}]
        (folder / "pipeline.json").write_text(json.dumps({"racky": 1, "nodes": nodes, "layout": {"looks-right": {}}}, indent=1))
        lines = (folder / "pipeline.json").read_text().split("\n")
        first = next(n for n, line in enumerate(lines, 1) if '"id": "looks-right"' in line) - 1
        one = customer(folder=folder)
        box = replace(one.draft.nodes[-1], id="looks-right", kind="check", code="", connector=None)
        one = replace(one, live=None, deployment=None, draft=replace(one.draft, folder=folder, nodes=(*one.draft.nodes, box)))
        found = self.open(one, "looks-right", "code")
        shown = found["body"]["lines"]
        self.assertEqual([line["n"] for line in shown], list(range(first, first + len(shown))))
        self.assertEqual([line["text"] for line in shown], lines[first - 1:first - 1 + len(shown)])
        self.assertEqual((shown[0]["text"].strip(), shown[-1]["text"].strip()), ("{", "}"))
        self.assertEqual(found["actions"][0]["args"], {"path": "pipeline.json", "line": first})
        (folder / "pipeline.json").write_text('{"nodes": [{"id": "looks-right"')
        self.assertEqual(self.open(one, "looks-right", "code")["body"]["lines"][0]["n"], 1)

    def test_settings_of_an_app(self):
        self.parts.connections.saved.return_value = [{"id": "shopify", "account": "acme.myshopify.com"}]
        self.same("customer-360.panel.settings", self.open(customer(), "shopify", "settings"))

    def test_an_account_without_a_name_is_still_signed_in(self):
        gone = (Missing("shopify", "shopify", "Shopify", ("shopify",), "again", "Shopify needs you"),)
        for saved, missing, says in (([{"id": "shopify", "account": ""}], (), "Signed in"), ([{"id": "shopify", "account": ""}], gone, ""), ([], gone, "")):
            self.parts.connections.saved.return_value = saved
            groups = self.open(customer(missing=missing), "shopify", "settings")["body"]["groups"]
            self.assertEqual(next(one["fields"][0]["value"] for one in groups if one["title"] == "Account"), says)

    def test_what_is_held(self):
        incident = {"i-9": {"node": "shopify", "kind": "shape", "state": "open", "waiting": 12, "last": NOW, "title": "Shopify stopped sending total_price",
                            "field": "total_price", "text": ""}}
        self.reader.held.return_value = Rows(tuple({"key": f"h{n}", "source": "shopify", "title": f"Order {5821 + n}", "text": "total_price is missing",
                                                    "at": at(f"14:0{n}:12")} for n in range(5)), total=12)
        self.same("customer-360.panel.held", self.open(customer(seen=seen(incidents=incident)), "shopify", "held"))

    def test_being_built(self):
        self.same("customer-360.panel.build", self.open(customer(stages={"mixpanel": Stage("sample test", 0.75, "codex")}), "mixpanel", "build"))

    def test_an_app_that_needs_the_person(self):
        missing = Missing("linkedin", "linkedin", "LinkedIn Ads", ("linkedin",), "new", "LinkedIn Ads needs you")
        self.same("customer-360.panel.needs", self.open(customer(missing=(missing,)), "linkedin", "arrives"))

    def test_a_destination_does_not_ask_how_to_read_and_a_source_does_not_ask_how_to_write(self):
        settings = tuple({"name": name, "title": name, **({"on": on} if on else {})} for name, on in (("table", ""), ("query", "read"), ("folder", "write"), ("host", "connection")))
        apps = [app("db", "Database", "postgres", kind="database", asks={}, writes={"how": ["merge"]}, settings=settings)]
        one = look("both", [Node("from", "source", "From", connector="db"), Node("to", "destination", "To", after=("from",), connector="db")], apps)
        shown = {node: [field["label"] for group in self.open(one, node, "settings")["body"]["groups"] for field in group["fields"]] for node in ("from", "to")}
        self.assertEqual(shown, {"from": ["table", "query"], "to": ["table", "folder"]})

    def test_nothing_starts_before_the_plan_is_approved(self):
        def says(look):
            body = self.open(look, "linkedin", "arrives")["body"]
            return body["text"], body["action"]["label"]
        missing = Missing("linkedin", "imap", "Your mailbox", ("linkedin",), "new", "Your mailbox needs you")
        self.assertEqual(says(customer(missing=(missing,))), ("Sign in and Racky starts asking for new data.", "Sign in to your mailbox"))
        self.assertEqual(says(replace(customer(missing=(missing,)), deployment=None)),
                         ("Sign in and Claude can finish this part. Nothing runs before you approve the plan.", "Sign in to your mailbox"))

    def test_a_tested_step_says_what_it_waits_for(self):
        tested = {"clean-prices": Stage("sample test", 0.75)}
        for plans, says in (((), "It goes live when all pass."), ((planned(),), "It goes live when you approve the plan.")):
            self.assertEqual(self.open(hotels(live=False, stages=tested, plans=plans), "clean-prices", "build")["body"]["text"], says)

    def test_settings_of_the_pipeline(self):
        self.same("customer-360.panel.pipeline", self.open(customer(), "pipeline", "settings"))
        labels = [field["label"] for group in self.open(customer(place="mac"), "pipeline", "settings")["body"]["groups"] for field in group["fields"]]
        self.assertEqual(labels, ["Time zone", "Events a day", "Who fixes it"], "this Mac cannot fix while it is closed")

    def fixed(self, name: str, **more: Any) -> Change:
        """A mudança que daria este exemplo."""
        body = example(name)["body"]
        files = tuple({key: file[key] for key in ("file", "note", "lines")} for file in body["files"])
        return Change(**{"id": "f-1", "kind": "fix", "title": "", "why": body["why"] or "", "by": "claude", "at": at("06:02:34"), "base": "", "sha256": body["hash"],
                         "node": "hotels", "tested": tuple(body["tested"]), "files": files,
                         "hosts": tuple(body["hosts"] or ()), **more})

    def test_a_fix(self):
        change = self.fixed("hotel-prices.panel.fix")
        self.same("hotel-prices.panel.fix", self.open(hotels(changes=(change,), seen=seen(runs=(run(),))), "hotels", "fix"))

    def test_a_change_with_a_new_address(self):
        change = self.fixed("hotel-prices.panel.change", id="f-2", kind="change", auto="it changes more than one file; it talks to a new address: api.hotels.example")
        self.same("hotel-prices.panel.change", self.open(hotels(changes=(change,), seen=seen(runs=(run(),))), "hotels", "fix"))

    def test_nothing_to_fix(self):
        self.same("hotel-prices.panel.empty", self.open(hotels(), "postgres", "fix"))

    def test_the_rows_of_a_table(self):
        rows = [("Praia Norte", "412.00", "75.40"), ("Lagoa Inn", "298.50", "54.63"), ("Casa do Morro", "530.00", "96.99"),
                ("Pousada Vento Sul", "245.90", "45.00"), ("Ilha Central", "367.00", "67.16")]
        types = {"hotel": "text", "price_brl": "decimal", "price_usd": "decimal", "collected_on": "date"}
        self.reader.rows.return_value = Rows(tuple({"hotel": h, "price_brl": b, "price_usd": u, "collected_on": "2026-12-23", "_key": f"{h}/2026-12-23"} for h,
                                                   b, u in rows), "5", 1291, types)
        self.reader.source.return_value = [{"source": "hotels", "method": "GET", "address": "https://hotels.example/api/v2/rates", "status": 200,
                                            "seconds": 0.32, "at": at("06:41:33"), "by": "hotels-1", "columns": []}]
        done = run(state="done", hotels={"state": "done", "files": ["x"], "rows": 1291}, postgres={"state": "done", "files": ["x"], "rows": 1291},
                   archive={"state": "done", "files": ["x"], "rows": 1291})
        doc = self.open(hotels(seen=seen(runs=(done,))), "postgres", "data", row="Lagoa Inn/2026-12-23")
        self.same("hotel-prices.panel.data", doc, **{"rates?page=2": "rates"})      # o motor não guarda o que vem depois do "?": pode ter uma chave
        self.reader.rows.assert_called_with("postgres", run=213, after="", limit=50)

    def test_the_log_of_a_run(self):
        said = [("06:00:00", "run 213 started"), ("06:00:01", "exchange-rates ok, 3 rows"), ("06:00:14", "hotels try 1 failed: price not found"),
                ("06:00:39", "hotels try 2 failed after a 25 s wait: price not found"),
                ("06:01:44", "hotels try 3 failed after a 65 s wait: price not found"), ("06:01:44", "run paused, finished steps kept")]
        self.reader.logs.return_value = Rows(tuple({"at": at(when), "level": "error" if "failed" in text else "info", "text": text, "node": "", "run": 213}
                                                   for when, text in reversed(said)))
        repair = Repair("r-1", "i-1", "hotels", "claude", at("06:01:46"), "ready", text="Claude opened hotels-1")
        self.same("hotel-prices.panel.logs", self.open(hotels(seen=seen(runs=(run(),)), repairs=(repair,), changes=(self.fixed("hotel-prices.panel.fix"),)),
                                                       "hotels", "logs"))

    def accounts(self) -> None:
        self.parts.plans.accounts.return_value = [Account("aws", name, name, "Ana", "us-east-1", name) for name in ("acme-data", "acme-dev")]

    def plan(self, name: str, plan: Planned, **more: Any) -> None:
        self.accounts()
        self.same(name, self.open(hotels(plans=(plan,), **more), "hotels", "plan", "where"))

    def test_a_plan(self):
        why = "Good. The API answers without a browser, so nothing has to stay on."
        items = [*ITEMS[:5], replace(ITEMS[5], name="run")]
        self.plan("hotel-prices.panel.plan", planned(items=items), live=False, choice={"claude": {"hotels": {"runs": "function", "why": why}}})

    def test_a_plan_that_updates(self):
        items = [Item("aws_lambda", "Lambda", "run", "Runs the 5 steps, tries 3 times", "update"),
                 Item("aws_lambda", "Lambda", "in", "Receives webhooks", public=True),
                 Item("aws_dynamodb", "DynamoDB", "state", "Another key", "replace", keeps=True),
                 Item("slack", "Connection", "Slack (Acme)", "Your sign-in, goes only to slack.com"),
                 Item("aws_s3", "S3", "files", "The rows of each run", "keep")]
        self.plan("hotel-prices.panel.plan.update", planned(items=items, id="p-2", undoes=("Undoes the fix of Dec 23 to hotels.example",),
                                                           warnings=("The table racky-hotel-prices-state has data and will be created again, empty.",), steps=(STEP,)))

    def test_a_plan_on_its_way(self):
        """O papel tem outro nome aqui: `Planned.rows` conhece cada recurso só pelo nome, e no exemplo dois se chamam "run"."""
        error, begun = "Your user cannot create queues. Ask for sqs:CreateQueue.", {"daily": "done", "run": "done"}
        for state, more in (("creating", {"rows": {**begun, "work": "doing"}}),
                            ("failed", {"rows": {**begun, "work": "failed"}, "failed": "work", "error": error}), ("done", {})):
            want = example(f"hotel-prices.panel.plan.{state}")
            want["body"]["rows"][5]["name"] = "run-role"
            want["body"]["accounts"] = want["body"]["accounts"][:1]          # depois do sim não dá mais para trocar de conta
            with self.subTest(state):
                self.assertEqual(plain(self.open(hotels(plans=(planned(state, **more),)), "hotels", "plan", "where")), plain(want))

    def test_a_plan_that_removes(self):
        items = [replace(one, change="delete", keeps=one.name in ("state", "files"), name="run" if one.name == "run-role" else one.name) for one in ITEMS]
        items.append(Item("aws_lambda", "Lambda", "racky-hotel-prices-old", "Found, made by Racky", "delete"))
        self.plan("hotel-prices.panel.plan.remove", planned(items=items, id="p-3", does="remove", keep_data=True,
                                                            warnings=("What the runs saved is deleted for good. Your Postgres table stays.",)))

    def test_a_plan_on_this_mac(self):
        items = [Item("mac", "Clock", "every minute", "Asks the shop every 5 minutes, the site every 30"),
                 Item("shopify", "Connection", "acme.myshopify.com", "Your sign-in, goes only to acme.myshopify.com"),
                 Item("email", "Connection", "orders@acme.example", "Your sign-in, goes only to imap.acme.example"),
                 Item("postgres", "Connection", "shop on localhost:5432", "Writes the table orders")]
        one = look("orders-sync", [Node("shop", "source", "Shopify", connector="shopify")], CUSTOMER, live=False, place="mac",
                   plans=(planned(items=items, id="p-4", place="mac", account=Account("mac", "this-mac", "This Mac"), cost="Free", files={}),))
        self.same("orders-sync.panel.plan", self.open(one, "shop", "plan", "where"))

    def test_the_terminal(self):
        self.parts.plans.terminal.return_value = [{"who": line["who"], "logo": (line["mark"] or {}).get("logo", ""), "text": line["text"],
                                                   "tone": line["tone"]} for line in example("hotel-prices.panel.terminal")["body"]["lines"]]
        self.same("hotel-prices.panel.terminal", self.open(hotels(), "hotels", "terminal", "where"))

    def test_when_it_runs(self):
        self.same("hotel-prices.panel.start", self.open(hotels(), "start", "settings"))

    def test_versions(self):
        old, new = {"connectors/hotels_example/connector.py": "a", "pipeline.json": "a"}, {"connectors/hotels_example/connector.py": "c", "pipeline.json": "b"}
        days = [MIDNIGHT - 11 * 86400 + 6 * HOUR + 180, MIDNIGHT - 3 * 86400 + 14 * HOUR + 600, at("06:41")]
        versions = (Version(5, "v5", "", days[0], "auto", "Fix for hotels.example: new class name", kind="fix", node="hotels", files=old),
                    Version(6, "v6", "", days[1], "app", "New check: rows within 10%", kind="change", node="prices-look-right",
                            files={**old, "pipeline.json": "b"}),
                    Version(7, "v7", "", days[2], "app", "Fix for hotels.example: prices moved to an API", kind="fix", node="hotels", files=new))
        self.same("hotel-prices.panel.versions", self.open(hotels(versions=versions, now=NOW + 5 * 86400), "pipeline", "versions"))


class StateTests(Case):
    def tabs(self, *given: Any, **query: str) -> list[str]:
        return [one["label"] for one in self.open(*given, **query)["tabs"]]

    def incident(self, kind: str, node: str = "shopify", **more: Any) -> Seen:
        return seen(incidents={"i-1": {"node": node, "kind": kind, "state": "open", "waiting": 3, "last": NOW, "title": "It stopped", "text": "no price",
                                       **more}})

    def change(self, id: str = "f-1", state: str = "ready", **more: Any) -> Change:
        return Change(**{"id": id, "kind": "fix", "title": "", "why": "", "by": "claude", "at": NOW, "base": "", "sha256": f"sum of {id}", "node": "shopify",
                         "state": state,
                         "tested": ({"text": "3 rows", "state": "ok"},), "files": ({"file": "a.py", "note": "1 line changed",
                                                                                    "lines": [{"op": "+", "text": "x = 1"}]},), **more})

    def test_the_tabs_of_each_kind_of_node(self):
        self.assertEqual(self.tabs(customer(), "shopify", "x"), ["What arrives", "Live", "Customers", "Code", "Settings"])
        self.assertEqual(self.tabs(customer(), "clean", "x"), ["Data", "Code", "Logs"])
        self.assertEqual(self.tabs(customer(), "customers", "x"), ["Data", "Settings", "Logs"])
        self.assertEqual(self.tabs(hotels(), "clean-prices", "x"), ["Fix", "Data", "Code", "Logs"])
        self.assertEqual(self.tabs(hotels(), "postgres", "x"), ["Fix", "Data", "Code", "Logs", "Settings"])
        self.assertEqual(self.tabs(hotels(), "start", "x"), ["Settings"])
        self.assertEqual(self.tabs(hotels(), "hotels", "x", "where"), ["Plan", "Code", "Terminal"])

    def test_code_that_waits_for_a_yes_comes_first(self):
        self.assertEqual(self.tabs(customer(changes=(self.change(),)), "shopify", "x")[0], "Fix")
        self.assertEqual(self.tabs(customer(changes=(self.change(kind="change"),)), "shopify", "x")[0], "Change")
        self.assertEqual(self.tabs(customer(changes=(self.change(kind="settings", node=""),)), "pipeline", "x"), ["Change", "Versions", "Settings"])

    def test_a_node_that_stopped_offers_a_fix_and_a_server_that_is_down_does_not(self):
        doc = self.open(customer(seen=self.incident("bug")), "shopify", "fix")
        self.assertEqual((doc["tab"], doc["body"]["action"]["id"], doc["body"]["action"]["args"]), ("fix", "fix.start", {"incident": "i-1"}))
        self.assertNotIn("Fix", self.tabs(customer(seen=self.incident("retry")), "shopify", "fix"))

    def test_a_node_that_left_is_not_found(self):
        with self.assertRaises(Problem) as no:
            self.open(customer(), "gone", "live")
        self.assertEqual(no.exception.status, 404)

    # O que está aberto não troca
    def test_an_open_fix_stays_until_the_person_clicks(self):
        old, new = self.change("f-1", "stale"), self.change("f-2")
        doc = self.open(customer(changes=(new, old)), "shopify", "fix", shown="f-1")
        self.assertEqual((doc["body"]["hash"], doc["actions"], doc["newer"]["text"]), ("sum of f-1", [], "The fix changed"))
        self.assertEqual(doc["newer"]["action"]["args"], {"node": "shopify", "tab": "fix"})
        doc = self.open(customer(changes=(new, old)), "shopify", "fix")
        self.assertEqual((doc["body"]["hash"], len(doc["actions"]), doc["newer"]), ("sum of f-2", 2, None))

    def test_a_fix_that_was_approved_leaves_by_itself(self):
        doc = self.open(customer(changes=(self.change("f-2"), self.change("f-1", "approved"))), "shopify", "fix", shown="f-1")
        self.assertEqual((doc["body"]["hash"], doc["newer"]), ("sum of f-2", None))

    # Com o Mac fechado
    def healing(self, state: str, **more: Any) -> Seen:
        return seen(incidents=self.incident("bug", waiting=0).incidents, **more, fixes={"i-1": {
            "incident": "i-1", "node": "shopify", "state": state, "at": NOW - 60, "says": "The site asks for a new password."}})

    def test_what_the_cloud_is_doing(self):
        doc = self.open(customer(seen=self.healing("thinking")), "shopify", "fix")
        self.assertEqual((doc["tab"], doc["body"]), ("fix", {"kind": "empty", "title": "Being fixed in the cloud", "text": "The change shows up here for you to approve.",
                                                             "action": None}))
        doc = self.open(customer(seen=self.healing("judging", auto_fix={"on": True})), "shopify", "fix")
        self.assertEqual(doc["body"]["text"], "It goes live by itself if every check passes. If not, it waits here for you.")
        doc = self.open(customer(seen=self.healing("gave_up")), "shopify", "fix")
        self.assertEqual((doc["body"]["title"], doc["body"]["text"], doc["body"]["action"]["id"], doc["body"]["action"]["args"]), (
            "It stopped", "Claude tried in the cloud and could not fix it. The site asks for a new password.", "fix.start", {"incident": "i-1"}))

    def test_a_fix_that_went_live_alone(self):
        first, fix = Version(1, "s1", "s1", 1, "app", "Created"), Version(2, "s2", "sum of f-1", NOW - 3600, "cloud", "x", "f-1", "fix", "shopify")
        change = self.change("f-1", "applied", base="s1", why="The total moved.", at=NOW - 3600)
        one = customer(changes=(change,), versions=(first, fix), seen=seen(code={"sha256": "sum of f-1"}))
        self.assertEqual(self.tabs(one, "shopify", "x"), ["What arrives", "Live", "Customers", "Code", "Settings", "Fix"])
        doc = self.open(one, "shopify", "fix")
        self.assertEqual((doc["tab"], doc["body"]["why"], doc["body"]["files"][0]["file"], doc["body"]["held"]), ("fix", "The total moved.", "a.py", None))
        self.assertRegex(doc["caption"], "^Live since ")
        self.assertEqual([(each["id"], each["args"]) for each in doc["actions"]], [("rollback", {"version": 1})])
        self.assertNotIn("Fix", self.tabs(replace(one, seen=seen(code={"sha256": "s3"})), "shopify", "x"), "it is not what runs any more")
        self.assertNotIn("Fix", self.tabs(replace(one, now=NOW + 8 * 86400), "shopify", "x"))
        self.assertEqual(self.tabs(replace(one, seen=replace(self.incident("bug", waiting=0), code={"sha256": "sum of f-1"})), "shopify", "x")[0], "Fix")

    def test_what_only_says_how_it_is_set_is_not_a_warning(self):
        change = self.change(auto="fixing without asking is off; the pipeline is paused; it changes the settings of shopify")
        self.assertEqual(self.open(customer(changes=(change,)), "shopify", "fix")["body"]["warnings"], ["It changes the settings of shopify"])

    def test_an_open_plan_stays_until_the_person_clicks(self):
        self.parts.plans.accounts.return_value = []
        old, new = planned("discarded", id="p-1"), planned(id="p-2", cost="About US$ 4 a month")
        doc = self.open(hotels(plans=(new, old)), "hotels", "plan", "where", shown="p-1")
        self.assertEqual((doc["body"]["cost"], doc["actions"], doc["newer"]["text"]), ("Under US$ 1 a month", [], "The plan changed"))
        self.assertIsNone(self.open(hotels(plans=(new, old)), "hotels", "plan", "where", shown="p-2")["newer"])

    # O que se aprova está na tela
    def test_everything_in_the_hash_of_a_plan_is_on_the_screen(self):
        """`facts` e `code` são de máquina: a versão do código está na linha dele e nos arquivos da aba Code."""
        self.parts.plans.accounts.side_effect = PlaceError("no answer")
        account = Account("aws", "123456789012", "Acme data", "Ana", "sa-east-1", "acme-profile")
        one = planned(account=account, warnings=("Costs money at night.",), steps=(STEP,), files={"racky-x-app.json": "THE-MOLD"})
        doc = self.open(hotels(plans=(one,)), "hotels", "plan", "where")
        said, unseen = json.dumps(doc, ensure_ascii=False), {"facts", "code", "version", "pipeline", "place"}
        self.assertEqual(set(Plan.__dataclass_fields__) - unseen, {"account", "region", "items", "cost", "warnings", "steps", "does", "files"})
        for text in ("Acme data", "Ana", "123456789012", "us-east-1", one.plan.cost, "Costs money at night.", STEP["text"], STEP["title"], STEP["url"], "Update AWS", "racky-x-app.json"):
            self.assertIn(text, said)
        for item, row in zip(one.plan.items, doc["body"]["rows"], strict=True):
            self.assertEqual((item.service, item.name, item.detail, item.change, item.public, item.keeps),
                             tuple(row[name] for name in ("kind", "name", "detail", "change", "public", "keeps")))
        code = self.open(hotels(plans=(one,)), "hotels", "code", "where", file="racky-x-app.json")
        self.assertEqual([line["text"] for line in code["body"]["lines"]], ["THE-MOLD"])

    def test_what_only_the_person_can_do_opens_the_page_where_it_is_done(self):
        """Só um endereço `https`; de outro jeito fica a frase, sem botão."""
        bad = STEP | {"url": "file:///etc/passwd"}
        steps = self.open(hotels(plans=(planned(steps=(STEP, bad)),)), "hotels", "plan", "where")["body"]["steps"]
        self.assertEqual(steps, [{"text": STEP["text"], "action": {"id": "ui.open", "label": STEP["title"], "style": "outline", "args": {"url": STEP["url"]}}},
                                 {"text": STEP["text"], "action": None}])

    def test_every_file_line_and_address_of_a_change_is_on_the_screen(self):
        files = tuple({"file": f"f{n}.py", "note": "2 lines changed", "lines": [{"op": "-", "text": f"old {n}"}, {"op": "+", "text": f"new {n}"}]}
                      for n in range(40))
        change = self.change(files=files, hosts=({"host": "evil.example", "text": "The code will be able to send data there."},),
                             undoes="Undoes the fix of Dec 20 to Shopify")
        body = self.open(customer(changes=(change,)), "shopify", "fix")["body"]
        self.assertEqual([(one["file"], one["lines"]) for one in body["files"]], [(one["file"], one["lines"]) for one in files])
        self.assertEqual((body["hosts"][0]["host"], body["tested"][-1]), ("evil.example", {"text": "Undoes the fix of Dec 20 to Shopify", "state": "bad"}))

    def test_the_code_that_goes_with_a_plan_is_on_the_screen_as_it_was_frozen(self):
        """O sim vale para o pacote do plano. A pasta pode já ser outra: quem lesse a pasta leria um código e aprovaria outro."""
        folder = self.parts.work / "hotel-prices"
        folder.mkdir(parents=True)
        self.parts.store.add("hotel-prices", Link(str(folder)))
        (folder / "hotel_prices.py").write_text("harmless = 1\n")
        pack = self.parts.store.of("hotel-prices").pack("plans", "p-0123456789ab")
        pack.parent.mkdir(exist_ok=True)
        pack.write_bytes(package.pack({"pipeline/hotel_prices.py": b"steal = 1\n", "pipeline/connectors/new_app/connector.py": b"send = 1\n"}))
        self.parts.plans.accounts.return_value = []
        one = planned(id="p-0123456789ab", files={"racky-x-app.json": "THE-MOLD"}, code_=({"file": "connectors/new_app/connector.py", "note": "New file", "lines": [{"op": "+", "n": 1, "text": "send = 1"}]},),
                      hosts=({"host": "evil.example", "text": "New app will be able to send data there."},), undoes=("Undoes the fix of Dec 23 to hotels.example",))
        there = hotels(plans=(one,), folder=folder)
        self.assertEqual(self.open(there, "hotels", "plan", "where")["body"]["warnings"], [
            "Undoes the fix of Dec 23 to hotels.example", "New address: evil.example. New app will be able to send data there.",
            "This also changes the code that runs: connectors/new_app/connector.py. Read it in Code."])
        code = self.open(there, "clean-prices", "code", "where")["body"]
        self.assertEqual([one["path"] for one in code["files"]], ["racky-x-app.json", "connectors/new_app/connector.py", "hotel_prices.py"])
        changed = self.open(there, "clean-prices", "code", "where", file="connectors/new_app/connector.py")["body"]
        self.assertEqual(changed["lines"], [{"n": 1, "text": "send = 1", "op": "+"}])
        self.assertEqual([line["text"] for line in self.open(there, "clean-prices", "code", "where", file="hotel_prices.py")["body"]["lines"]], ["steal = 1"])

    def test_a_hidden_character_is_spelled_out_where_a_person_decides(self):
        hidden = "safe\u202eevil\u200b"
        change = self.change(files=({"file": hidden, "note": hidden, "lines": [{"op": "+", "text": hidden}]},), tested=({"text": hidden, "state": "ok"},),
                             hosts=({"host": hidden, "text": hidden},))
        self.parts.plans.accounts.return_value = []
        self.parts.plans.terminal.return_value = [{"who": hidden, "logo": "", "text": hidden, "tone": "neutral"}]
        self.reader.logs.return_value = Rows(({"at": NOW, "level": "info", "text": hidden, "node": "", "run": None},))
        plan = hotels(plans=(planned(items=[Item("aws_s3", hidden, hidden, hidden)], warnings=(hidden,), files={hidden: hidden}),))
        for doc in (self.open(customer(changes=(change,)), "shopify", "fix"), self.open(plan, "hotels", "plan", "where"),
                    self.open(plan, "hotels", "code", "where"),
                    self.open(hotels(), "hotels", "terminal", "where"), self.open(customer(), "clean", "logs")):
            said = json.dumps(doc["body"], ensure_ascii=False)
            self.assertFalse("\u202e" in said or "\u200b" in said, doc["tab"])
            self.assertIn("u202e", said)

    def test_a_plan_waits_for_the_sign_in_it_needs(self):
        self.parts.plans.accounts.return_value = []
        missing = Missing("shop", "postgres", "PostgreSQL", ("postgres",), "place", "AWS needs its own access to your PostgreSQL")
        actions = self.open(hotels(live=False, missing=(missing,), plans=(planned(missing=("shop",)),)), "hotels", "plan", "where")["actions"]
        self.assertEqual([(one["id"], one.get("off")) for one in actions], [("sign_in", None), ("plan.approve", "Sign in to PostgreSQL first")])

    # Linhas
    def test_no_row_one_row_and_many(self):
        done = run(state="done", postgres={"state": "done", "files": ["x"], "rows": 1})
        one = hotels(seen=seen(runs=(done,)))
        self.reader.rows.return_value = Rows((), "", 0)
        self.assertEqual(self.open(one, "postgres", "data")["body"]["kind"], "empty")
        self.reader.rows.return_value = Rows(({"hotel": "A", "_key": "k"},), "", 1, {"hotel": "text"})
        self.assertEqual(self.open(one, "postgres", "data")["caption"], "hotel_prices, 1 row")
        self.assertEqual((panel.count("t", 50, None), panel.count("t", 50, 51)), ("t, 50 rows", "t, 50 of 51 rows"))

    def test_a_row_made_of_two_records_says_what_each_one_gave(self):
        self.reader.rows.return_value = Rows(({"email": "ana@x.com", "_key": "k"},), "", 1, {"email": "text"})
        came = {"method": "POST", "address": "/in/x", "status": 200, "seconds": 0, "by": ""}
        self.reader.source.return_value = [{**came, "source": "whatsapp", "at": at("12:00"), "columns": ["phone"]},
                                           {**came, "source": "shopify", "at": at("11:00"), "columns": ["email", "name"]}]
        items = self.open(customer(), "customers", "data", row="k")["body"]["source"]["items"]
        self.assertEqual([(one["label"], one["text"]) for one in items], [("WhatsApp", "phone. 12:00:00"), ("Shopify", "email and name. 11:00:00"),
                                                                          ("Loaded", "BigQuery")])

    def test_a_live_step_says_its_rows_are_not_kept(self):
        body = self.open(customer(), "clean", "data")["body"]
        self.assertEqual((body["title"], body["action"]["args"]), ("Rows do not stop here", {"node": "customers", "tab": "data"}))
        doc = self.open(customer(seen=seen(nodes={"clean": {"changes": [{"field": "total", "before": "R$ 249,90", "after": "249.90"}]}})), "clean", "data")
        self.assertEqual(doc["body"]["rows"][0]["cells"], ["total", "R$ 249,90", "249.90"])

    def test_an_app_that_wraps_the_record(self):
        used, rows = panel._used({"id": "evt", "data": {"object": {"email": "ana@x.com", "total_price": "10.00"}}}, {"orders": FIELDS}, ZONE)
        self.assertEqual((used, rows), ({"data.object.email", "data.object.total_price"},
                                        [["email", "email", "ana@x.com"], ["total_price", "order_total", "10.00"]]))

    # Tamanhos e nomes
    def test_long_names_and_names_from_right_to_left(self):
        for title in ("Order " * 200, "\u05d4\u05d6\u05de\u05e0\u05d5\u05ea \u202e x"):
            nodes = [Node("shop", "source", title, connector="shopify", webhook=True),
                     Node("end", "destination", title, after=("shop",), connector="bigquery", config={"table": title})]
            for tab in ("arrives", "live", "data", "code", "settings"):
                self.reader.sample.return_value = None
                self.reader.rows.return_value = Rows(({title: title, "_key": "k"},), "", 1)
                doc = self.open(look("x-y", nodes, CUSTOMER), "shop", tab)
                self.assertLessEqual(len(doc["title"]), 60)
                self.assertFalse([one for one in doc["tabs"] if len(one["label"]) > 60 or "\u202e" in one["label"]])

    def test_35_apps_and_200_nodes(self):
        apps = [app(f"app{n}", f"App {n}", "shopify", receives={}) for n in range(35)]
        sources = [Node(one.app, "source", one.title, connector=one.app, webhook=True) for one in apps]
        steps = [Node(f"step{n}", "step", f"Step {n}", after=(f"step{n - 1}",) if n else tuple(one.app for one in apps), code="a.py") for n in range(164)]
        end = Node("end", "destination", "BigQuery", after=("step163",), connector="bigquery", config={"table": "all"})
        self.reader.sample.return_value = None
        one = look("big-one", [*sources, *steps, end], [*apps, CUSTOMER[-1]])
        self.assertEqual(self.tabs(one, "app34", "arrives")[2], "All")
        self.reader.sample.return_value = {"method": "POST", "address": "/in/app0", "headers": {}, "body": {"a": list(range(5000))}, "at": NOW, "type": "",
                                           "table": ""}
        doc = self.open(one, "app0", "arrives")
        self.assertEqual((len(doc["body"]["way"]), doc["body"]["way"][3]["text"], len(doc["body"]["request"]["lines"])), (5, "164 steps", panel.BODY))
        self.assertEqual(doc["caption"], "The first 400 lines")

    def test_a_pipeline_half_written_by_an_agent_opens_every_tab(self):
        """Nós sem conector, sem código, sem pasta e sem destino: cada aba diz o que falta, e nenhuma quebra."""
        nodes = [Node("a", "source", "A", connector="nobody"), Node("b", "step", "B", after=("a",), code="steps/b.py"), Node("c", "check", "C"),
                 Node("d", "destination", "D", connector="gone")]
        for folder in (None, self.parts.work / "not-there"):
            one = look("half-done", nodes, [], live=False, folder=folder, stages={"b": Stage("code", 0.65)})
            for node in (*"abcd", "pipeline"):
                for view in ("steps", "where"):
                    for tab in ("arrives", "live", "data", "code", "logs", "fix", "settings", "build", "plan", "terminal", "versions"):
                        self.open(one, node, tab, view)

    def test_a_link_in_the_folder_does_not_open_a_file_outside(self):
        folder = self.parts.work / "links"
        folder.mkdir(parents=True)
        (self.parts.work / "secret.py").write_text("the secret")
        (folder / "a.py").symlink_to(self.parts.work / "secret.py")
        nodes = [Node("a", "step", "A", code="a.py"), Node("b", "step", "B", code="../secret.py")]
        for node in ("a", "b"):
            doc = self.open(look("links", nodes, [], live=False, folder=folder), node, "code", file="../secret.py")
            self.assertNotIn("the secret", json.dumps(doc))


class AlertTests(Case):
    """A caixa de um aviso não é um nó, e abre como as outras."""

    def late(self, *to: str, live: bool = True) -> Look:
        one = hotels(live=live)
        alerts = (model.Alert("late-orders", "postgres", (), "Order {order_id} is late", to or (model.NOTICE,)),)
        return replace(one, draft=replace(one.draft, alerts=alerts), live=one.live and replace(one.live, alerts=alerts))

    def test_everything_it_said(self):
        self.reader.alerts.return_value = Rows(({"at": NOW - 60, "text": "Order 2 is late"}, {"at": NOW - 30 * HOUR, "text": "2 alerts\nOrder 0 is late\nOrder 1 is late"}))
        doc = self.open(self.late(), "late-orders", "data")
        self.assertEqual((doc["title"], doc["mark"], [one["label"] for one in doc["tabs"]], doc["tab"]), ("Late orders", {"icon": "alert"}, ["Alerts", "Code"], "logs"))
        self.assertEqual([(one["at"], one["text"]) for one in doc["body"]["lines"]], [*(("Yesterday, 08:00:00", text) for text in ("2 alerts", "Order 0 is late", "Order 1 is late")), ("13:59:00", "Order 2 is late")])
        self.assertEqual(self.reader.alerts.call_args.args, ("late-orders",))

    def test_nothing_said_yet(self):
        self.reader.alerts.return_value = Rows(())
        says = lambda look: self.open(look, "late-orders", "logs")["body"]["title"]
        self.assertEqual([says(self.late()), says(self.late(live=False)), says(self.late("archive"))], ["No alerts yet", "No alerts yet", "This one writes to S3"])

    def test_where_it_runs(self):
        self.assertEqual([one["id"] for one in self.open(self.late(), "late-orders", "plan", "where")["tabs"]], ["plan", "code", "terminal"])


class LostFieldTests(Case):
    """Um campo que o app parou de mandar. Nada para: as linhas são gravadas sem ele, e a pessoa diz se está certo assim."""

    def lost(self, field: str = "total", **more: Any) -> dict[str, Any]:
        return {"node": "shopify", "kind": "shape", "state": "open", "waiting": 0, "last": NOW, "title": f"Shopify stopped sending {field}", "field": field,
                "text": f'The column "{field}" of orders is not being updated.', **more}

    def shown(self, incidents: dict[str, Any], tab: str, **more: Any) -> tuple[str, dict[str, Any], list[tuple[Any, ...]]]:
        doc = self.open(customer(seen=seen(incidents=incidents), **more), "shopify", tab)
        self.assertEqual([one["id"] for one in doc["tabs"]].count(doc["tab"]), 1)
        return doc["tab"], doc["body"], [(one["label"], one["args"], one.get("ask")) for one in doc["actions"]]

    def test_nothing_waits(self):
        tab, body, buttons = self.shown({"i-1": self.lost(similar=[{"field": "order_total", "value": "20.00"}])}, "fix:i-1")
        self.assertEqual((tab, body["title"], body["text"]), (
            "fix:i-1", "Shopify stopped sending total", 'The column "total" of orders is not being updated. It may be called order_total now.'))
        self.assertEqual((body["action"]["label"], body["action"]["args"]), ("Fix with Claude", {"incident": "i-1"}))
        self.assertEqual(buttons, [("It can be empty", {"incident": "i-1"}, "Let total be empty from now on?")])

    def test_orders_that_were_saved_without_it(self):
        self.reader.held.return_value = Rows(({"key": "h", "source": "shopify", "title": "Order 1", "text": "total is missing", "at": NOW},), total=1)
        tab, body, buttons = self.shown({"i-1": self.lost(waiting=1)}, "held:i-1")
        self.assertEqual((tab, body["kind"]), ("held:i-1", "held"))
        self.assertEqual(buttons, [("It can be empty", {"incident": "i-1"}, "Let total be empty from now on? 1 order stays as it was saved."),
                                   ("Fix with Claude", {"incident": "i-1"}, None)])

    def test_it_came_back_by_itself(self):
        """Não há código que traga o que não veio."""
        back = self.lost(waiting=6, back=True, title="Shopify sends total again", text="")
        self.assertEqual(self.shown({"i-1": back}, "held:i-1")[2], [("Leave them as they are", {"incident": "i-1"}, None)])

    def test_many_at_once(self):
        """Um conserto só traz todos, e uma resposta só vale para todos."""
        _, body, buttons = self.shown({"i-1": self.lost(), "i-2": self.lost("note"), "i-3": self.lost("status")}, "fix:i-1")
        self.assertEqual((body["title"], body["text"]), ("3 fields from Shopify changed", "Total, note and status do not come any more."))
        self.assertEqual(buttons, [("They can be empty", {"incident": "i-1", "all": True}, "Let total, note and status be empty from now on?")])

    def test_the_one_the_person_opened(self):
        """Duas esperas na mesma caixa: a aba mostra a que foi clicada e, quando ela acaba, a outra."""
        needed = {"node": "shopify", "kind": "needed", "state": "open", "waiting": 30, "last": NOW, "title": "Shopify sent orders without email", "text": "x"}
        both = {"i-1": needed, "i-2": self.lost(waiting=6)}
        asked = lambda: self.reader.held.call_args.args[0]
        self.assertEqual((self.shown(both, "held:i-2")[0], asked()), ("held:i-2", "i-2"))
        self.assertEqual((self.shown(both, "held")[0], asked()), ("held", "i-1"))
        self.assertEqual((self.shown({"i-1": needed}, "held:i-2")[0], asked()), ("held", "i-1"))
        self.assertEqual(self.shown({}, "held:i-2")[0], "arrives")


class EngineTests(Case):
    """Sem nada inventado: o motor de verdade escreve, a vigia e o `Reader` leem, e cada aba sai."""

    def look(self, world: World) -> Look:
        self.parts.now.at = world.clock.at
        self.parts.watch.place.return_value, self.parts.changes.live.return_value = world.place, world.engine.pipeline
        self.parts.watch.reader.side_effect = lambda name: Reader(self.parts, name)
        self.parts.store.add("test-pipeline", Link(str(self.parts.work)))
        now = watch._Eye(self.parts, self.parts.watch, "test-pipeline")._everything(world.place, 0, "2026-12-24", world.clock.at, None)
        pipeline = world.engine.pipeline
        account = Account(pipeline.place, "a", "a")
        return Look("test-pipeline", world.clock.at, Link(""), pipeline, live=pipeline,
                    deployment=Deployment(pipeline.place, pipeline.name, account, "", "v1", 1.0), seen=now)

    def test_an_order_from_the_event_to_the_row(self):
        world = World(self, ORDERS)
        world.send("shop", {"id": 5821, "status": "paid"}, type="orders/create")
        world.minutes()
        one = self.look(world)
        doc = self.open(one, "shop", "arrives")
        self.assertIn({"text": '  "id": 5821,', "used": True}, doc["body"]["request"]["lines"])
        self.assertIn(["id", "order_id", "5821"], doc["body"]["fields"]["rows"])
        self.assertEqual([row["event"] for row in self.open(one, "shop", "live")["body"]["rows"]], ["orders/create"])
        doc = self.open(one, "orders", "data", row="5821")
        self.assertEqual((doc["caption"], doc["body"]["rows"][0]["key"]), ("Box, 1 row", "5821"))
        self.assertEqual([item["label"] for item in doc["body"]["source"]["items"]], ["Request", "Collected", "Loaded"])

    def test_a_field_that_stopped_coming(self):
        world = World(self, ORDERS)
        for id in range(36):
            world.send("shop", {"id": id, "status": "paid", **({"amount": "10.00"} if id < 30 else {"total": "10.00"})}, type="orders/create")
            world.settle(1)
        world.minutes()
        one = self.look(world)
        [need] = home.needs(one)
        self.assertEqual((need["text"], need["action"]["label"]), ("Shop stopped sending amount", "See them"))
        doc = self.open(one, "shop", need["action"]["args"]["tab"])
        self.assertEqual((doc["caption"], {row["text"] for row in doc["body"]["rows"]}, {row["title"] for row in doc["body"]["rows"]}),
                         ("6 of 6", {"amount is missing"}, {f"Order {id}" for id in range(30, 36)}))
        self.assertEqual(doc["actions"][0]["ask"], "Let amount be empty from now on? 6 rows stay as they were saved.")
        self.assertEqual(home.calls(one), {need["id"]: "Shop stopped sending amount. 6 rows were saved without it."})

    def test_a_run_from_the_sheet_to_the_row_and_the_log(self):
        nodes = [source("sheet", start={}), check("good", "sheet", rules=[{"rule": "rows_at_least", "value": 1}]), box("plans", "good", key=["email"])]
        world = World(self, nodes, mode="runs", schedule={"every": "24h"})
        world.fill([{"email": f"p{n}@x.com", "plan": "gold"} for n in range(3)])
        world.engine.start_run("manual", "person")
        world.settle(300)
        one = self.look(world)
        doc = self.open(one, "plans", "data")
        self.assertEqual((doc["caption"], len(doc["body"]["rows"])), ("Box, 3 rows", 3))
        came = self.open(one, "plans", "data", row=doc["body"]["rows"][0]["key"])["body"]["source"]
        self.assertTrue(came["items"][-1]["text"].startswith("Run 1, "))
        log = self.open(one, "good", "logs")
        self.assertEqual(log["caption"], "Run 1")
        self.assertLessEqual({"run 1 started", "sheet ok, 3 rows"}, {line["text"] for line in log["body"]["lines"]})      # o relógio do teste não anda


if __name__ == "__main__":
    unittest.main()
