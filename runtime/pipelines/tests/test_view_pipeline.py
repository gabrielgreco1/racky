"""O documento de um pipeline: igual aos exemplos, e honesto com o que ainda não aconteceu."""
import dataclasses
import json
import time
import unittest
from pathlib import Path

from racky.control.parts import Missing, Stage
from racky.control.views import agent, build, facts, home, pipeline, shapes
from tests import looks

VIEWS = Path(__file__).parent.parent / "fixtures" / "views"


def bare(value, at=""):
    """Sem o que o contrato trata como igual: `null` é o mesmo que ausente. `rev` é do serviço, e o nome falado tem teste próprio."""
    if isinstance(value, dict):
        return {key: bare(one, f"{at}.{key}") for key, one in value.items() if one is not None and key != "rev"
                and not (key == "name" and at.endswith("nodes"))}
    return [bare(one, at) for one in value] if isinstance(value, (list, tuple)) else value


def apart(ours, theirs, at=""):
    """Onde dois documentos diferem: uma linha por lugar."""
    if isinstance(ours, dict) and isinstance(theirs, dict):
        return [line for key in dict.fromkeys([*ours, *theirs]) for line in apart(ours.get(key, "(nothing)"), theirs.get(key, "(nothing)"), f"{at}.{key}")]
    if isinstance(ours, list) and isinstance(theirs, list) and len(ours) == len(theirs):
        return [line for n, pair in enumerate(zip(ours, theirs)) for line in apart(*pair, f"{at}[{n}]")]
    return [] if ours == theirs else [f"{at}: ours {str(ours)[:200]} | example {str(theirs)[:200]}"]


class Case(unittest.TestCase):
    maxDiff = None

    def same(self, name, kind, doc):
        self.assertEqual(shapes.wrong(kind, {**({"rev": 1} if "rev" in shapes.DOCUMENTS[kind] else {}), **doc}), [])
        example = json.loads((VIEWS / f"{name}.json").read_text("utf-8"))
        self.assertEqual([], apart(bare(json.loads(json.dumps(doc))), bare(example)), name)


class ExampleTests(Case):
    def test_every_example(self):
        for name, look, view in (
                ("customer-360", looks.customer(), "steps"),
                ("customer-360.where", looks.customer(), "where"),
                ("customer-360.offline", looks.customer(seen={"problem": "no_answer", "at": looks.at("14:02:00")}), "steps"),
                ("customer-360.limit",
                 looks.customer(seen={"paused": {"why": "Daily limit reached", "at": looks.NOW, "until": looks.NOW + 9000},
                                      "today": {"events": 20000}, "waiting": 214}), "steps"),
                ("customer-360.holding", looks.customer(seen={"incidents": {
                    "i-9": {"node": "shopify", "kind": "shape", "title": "Shopify stopped sending total_price", "waiting": 12,
                            "state": "open", "last": 1}}}), "steps"),
                ("hotel-prices.review", looks.hotel("review"), "steps"),
                ("hotel-prices.healthy", looks.hotel("healthy"), "steps"),
                ("hotel-prices.running", looks.hotel("running"), "steps"),
                ("hotel-prices.fixing", looks.hotel("fixing"), "steps"),
                ("hotel-prices.paused", looks.hotel("paused"), "steps"),
                ("hotel-prices.where", looks.moving(), "where"),
                ("orders-sync", looks.orders(), "steps"),
                ("orders-sync.where", looks.orders(), "where"),
                ("acme-everything", looks.many(), "steps"),
                ("acme-everything.where", looks.many(), "where"),
                ("new-pipeline", looks.empty(), "steps")):
            with self.subTest(name):
                self.same(name, "pipeline", pipeline.document(look, view))


def boxes(look, view="steps"):
    return {box["id"]: box for box in pipeline.document(look, view)["canvas"]["nodes"]}


class HonestTests(Case):
    """Verde só com dado de verdade, e nenhum número que o estado não tem."""

    def test_nothing_is_green_before_real_data(self):
        silent = {"nodes": {}, "into": {}, "feed": (), "today": {}, "peeks": {}}
        for name, look in (
                ("nothing read yet", looks.customer(seen=None)),
                ("created, nothing arrived", looks.customer(seen=silent)),
                ("tested, not created", looks.customer(live=None, deployment=None, seen=None, stages={"shopify": Stage("real test", 0.85)})),
                ("no run yet", looks.hotel(seen={"runs": (), "peeks": {}, "incidents": {}}, changes=()))):
            with self.subTest(name):
                doc = pipeline.document(look, "steps")
                green = [box["id"] for box in doc["canvas"]["nodes"] if box["state"] == "ok" and box["id"] != "start"]
                self.assertEqual(green, [])
                self.assertNotIn(doc["badge"]["text"], ("Live", "Healthy"))
                self.assertFalse([box for box in doc["canvas"]["nodes"] for block in box.get("body") or () if block["type"] == "count"])

    def test_a_test_that_passed_waits_for_the_yes_and_not_for_an_agent(self):
        stages = {"shopify": Stage("real test", 0.85)}
        self.assertEqual(boxes(looks.customer(live=None, deployment=None, seen=None, stages=stages))["shopify"]["state"], "building")
        self.assertEqual(boxes(looks.customer(live=None, deployment=None, seen=None, stages=stages, plans=(looks.plan("customer-360"),)))["shopify"]["state"],
                         "waiting")

    def test_a_pipeline_that_was_just_turned_on_waits_for_data_and_not_for_an_agent(self):
        """Entre o sim e a primeira leitura o último passo de construção ainda é o teste. Ninguém está construindo nada."""
        yes = looks.customer().deployment.at
        for at, says in ((yes - 60, "waiting"), (yes + 60, "building")):
            look = looks.customer(stages={"shopify": Stage("real test", 0.85, at=at), "clean": Stage("sample test", 0.75, at=at)}, missing=(), seen={"nodes": {}, "into": {}})
            self.assertEqual([boxes(look)[id]["state"] for id in ("shopify", "clean")], [says, says])

    def test_a_new_app_on_a_live_pipeline_does_not_look_live(self):
        live = looks.customer_design()
        old = dataclasses.replace(live, nodes=tuple(dataclasses.replace(node, after=tuple(id for id in node.after if id != "carrier")) for node in live.nodes
                                                    if node.id != "carrier"))
        look = looks.customer(live=old, stages={"carrier": Stage("code", 0.65, "claude")}, seen={"nodes": {id: looks.arrived() for id in ("shopify", "clean")}})
        self.assertEqual((boxes(look)["carrier"]["state"], boxes(look)["carrier"]["progress"], boxes(look)["shopify"]["state"]), ("building", 0.65, "ok"))

    def test_an_agent_that_changes_a_live_app_leaves_it_green(self):
        self.assertEqual(boxes(looks.customer(stages={"shopify": Stage("code", 0.65, "claude")}))["shopify"]["state"], "ok")

    def test_an_app_that_does_not_answer_is_told_while_racky_asks_again(self):
        """Racky pergunta de novo por até 45 minutos antes de parar: sem uma palavra, a pessoa vê "Live" e um dado velho."""
        def says(**doc):
            nodes = {**looks.customer().seen.nodes, "shopify": looks.arrived(**doc)}
            return pipeline.document(looks.customer(seen={"nodes": nodes}), "steps")["notice"]
        self.assertEqual(says(state="waiting", text="Shopify is not answering"),
                         {"tone": "neutral", "text": "Shopify is not answering. Racky keeps trying, and nothing is lost.", "action": None})
        self.assertIsNone(says())
        self.assertIsNone(says(state="waiting", text="Waiting for the first event", real=None))

    def test_zero_and_one(self):
        nothing, one = {"customers": {"rows": 0, "at": looks.NOW - 7200}}, {"customers": {"rows": 1, "at": looks.NOW}}
        box = boxes(looks.customer(seen={"into": nothing}))["customers"]
        self.assertEqual((box["body"][0]["value"], box["text"], box.get("text_tone")), ("0", "updated 2 h ago", None))
        self.assertEqual(boxes(looks.customer(seen={"into": one}))["customers"]["body"][0]["value"], "1")
        look = looks.hotel("healthy")
        run = look.seen.runs[0]
        few = {**run["nodes"], "hotels": looks.ran("hotels", rows=1), "clean-prices": looks.ran("clean-prices", rows=0),
               "postgres": looks.ran("postgres", rows=1), "archive": looks.ran("archive", wrote=None, rows=0)}
        shown = boxes(looks.change(look, seen={"runs": ({**run, "nodes": few},)}))
        self.assertEqual([shown[id]["foot"]["text"] for id in ("hotels", "clean-prices", "postgres", "archive")],
                         ["1 row in 38 s", "0 rows in 2 s", "1 row upserted", "0 rows added"])
        strip = pipeline.document(looks.change(look, seen={"runs": look.seen.runs[:1], "today": {"events": 1}}), "steps")["strip"]
        self.assertEqual(strip["label"], "Last run")
        held = {"i": {"node": "shopify", "kind": "shape", "title": "Shopify stopped sending total_price", "waiting": 1, "state": "open"}}
        doc = pipeline.document(looks.customer(seen={"incidents": held, "today": {"events": 1}}), "steps")
        self.assertEqual((doc["notice"]["text"], doc["strip"]["count"]), ("Shopify stopped sending total_price. 1 order was saved without it.", "1 event today"))

    def test_the_page_a_run_never_finished_reading_has_no_rows(self):
        box = boxes(looks.hotel(seen={"peeks": {}}))["hotels"]
        self.assertEqual((box["body"][0]["lines"], box["body"][0]["bar"]), ([], None))

    def test_a_check_that_failed_says_which(self):
        look = looks.hotel("healthy")
        run = look.seen.runs[0]
        bad = [{"title": title, "state": state, "text": ""} for title, state in zip(looks.TITLES, ("ok", "bad", "ok"))]
        nodes = {**run["nodes"], "prices-look-right": {"state": "failed", "tries": 1, "checks": bad, "error": {"kind": "check", "text": "2 hotels twice"}},
                 "postgres": {"state": "skipped"}}
        look = looks.change(look, seen={"runs": ({**run, "state": "failed", "nodes": nodes}, *look.seen.runs[1:])}, versions=())
        doc = pipeline.document(look, "steps")
        box = next(one for one in doc["canvas"]["nodes"] if one["id"] == "prices-look-right")
        self.assertEqual((box["state"], box["foot"]["text"], [one["state"] for one in box["body"][0]["lines"]]),
                         ("failed", "1 of 3 did not pass", ["ok", "bad", "ok"]))
        self.assertEqual((doc["badge"]["text"], doc["select"], doc["strip"]["bars"][-1]["title"]),
                         ("Run failed", {"node": "prices-look-right", "tab": "logs"}, "Run 213, failed"))


class HeadTests(Case):
    def head(self, look):
        doc = pipeline.document(look, "steps")
        return doc["badge"]["text"], doc["notice"] and doc["notice"]["text"], [one["label"] for one in doc["actions"]]

    def test_each_place_that_cannot_answer(self):
        self.assertEqual(self.head(looks.customer(seen={"problem": "sign_in", "at": looks.at("08:12:00")}))[1], "Last seen 08:12. Sign in to refresh.")
        self.assertEqual(self.head(looks.customer(seen={"problem": "no_answer", "at": looks.at("08:12:00", "2026-12-21")}))[1],
                         "No answer from AWS since Dec 21, 08:12. The pipeline keeps running there.")
        stopped = pipeline.document(looks.orders(seen={"stopped": "The disk of this Mac is full."}), "steps")
        self.assertEqual((stopped["notice"]["text"], stopped["strip"]["on"], stopped["badge"]), (
            "The disk of this Mac is full.", False, {"text": "Not running", "tone": "bad"}))

    def test_a_pause_that_ended_by_itself_is_over(self):
        limit = {"why": "Daily limit reached", "at": looks.NOW - 90, "until": looks.NOW - 1}
        self.assertEqual(self.head(looks.customer(seen={"paused": limit}))[0], "7 of 10 connected")
        self.assertEqual(self.head(looks.customer(seen={"paused": {"why": "Paused", "at": 1}, "waiting": 3})),
                         ("Paused", "3 events are waiting. Nothing is lost.", ["Resume"]))

    def test_creating(self):
        for state, does, badge in (
                ("creating", "create", "Creating in AWS"),
                ("failed", "create", "Creation stopped"),
                ("creating", "remove", "Removing from AWS"),
                ("failed", "remove", "Removal stopped")):
            self.assertEqual(self.head(looks.customer(plans=(looks.plan("customer-360", state=state, does=does),)))[0], badge)

    def test_an_open_site_counts_when_its_part_is_ready(self):
        look = looks.customer(live=None, deployment=None, seen=None, missing=(), stages={"carrier": Stage("real test", 1.0, at=5, done=True)})
        carrier = next(node for node in look.nodes if node.id == "carrier")
        self.assertEqual((facts.state(look, carrier).state, facts.state(look, carrier).text), ("waiting", "Ready"))
        self.assertTrue(facts._signed(look, dataclasses.replace(carrier, connection=None)))

    def test_who_signed_in_counts_before_the_first_row(self):
        """Antes de ir ao ar nada chega: o número é de quem já entrou, e não de quem já trouxe dado."""
        look = looks.customer(live=None, deployment=None, seen=None)
        sources = [node for node in look.nodes if node.kind == "source" and node.connection]
        waits = tuple(Missing(node.connection, node.connector, node.title, (node.id,), "new", f"{node.title} needs you") for node in sources)
        self.assertEqual(self.head(looks.change(look, missing=waits))[0], "0 of 10 connected")
        self.assertEqual(self.head(looks.change(look, missing=waits[1:]))[0], "1 of 10 connected")
        design = dataclasses.replace(look.draft, nodes=tuple(dataclasses.replace(node, connection="") if node.id == "carrier" else node for node in look.draft.nodes))
        for stage, says in (("real test", "0 of 10 connected"), ("ready", "1 of 10 connected")):
            open_site = looks.change(look, draft=design, missing=tuple(one for one in waits if one.nodes != ("carrier",)), stages={"carrier": Stage(stage, 1.0)})
            self.assertEqual(self.head(open_site)[0], says, "a site without a sign-in is connected when it is ready")

    def test_everything_connected(self):
        self.assertEqual(self.head(looks.orders())[0], "Live")

    def test_replay_says_why_not(self):
        look = looks.hotel("healthy")
        nodes = {**look.seen.runs[0]["nodes"], "hotels": looks.ran("hotels", raw=[])}
        action = pipeline.document(looks.change(look, seen={"runs": ({**look.seen.runs[0], "nodes": nodes},)}), "steps")["strip"]["action"]
        self.assertEqual(action["off"], "Run 213 stopped before it read everything.")

    def test_what_is_left_in_another_place_can_be_removed(self):
        nowhere = pipeline.document(looks.customer(deployment=None), "steps")["menu"][-1]
        self.assertEqual((nowhere["label"], nowhere["ask"]), ("Remove", "Take customer-360 off the list? It runs nowhere. Its folder stays on this Mac."))
        kept = pipeline.document(looks.customer(deployment=None, others=(looks.deployed("customer-360", "gcp"),)), "steps")["menu"]
        self.assertEqual([one["label"] for one in kept if one["id"] == "remove"], ["Remove from Google Cloud"])
        menu = pipeline.document(looks.customer(others=(looks.deployed("customer-360", "gcp"),)), "steps")["menu"]
        self.assertEqual([(one["label"], one.get("args")) for one in menu[-2:]], [("Remove from AWS", None), ("Remove from Google Cloud", {"place": "gcp"})])


class WhereTests(Case):
    def strip(self, **new):
        strip = pipeline.document(looks.moving(**new), "where")["strip"]
        return strip["selected"], [one["id"] for one in strip["options"]]

    def test_whose_choice_it_is(self):
        claude, mine = {"hotels": {"runs": "function", "why": "x"}}, {"hotels": {"runs": "browser", "why": ""}}
        here = {"deployment": looks.deployed("hotel-prices"), "live": looks.hotel_design()}
        self.assertEqual(self.strip(), ("claude", ["today", "claude"]))
        self.assertEqual(self.strip(**here, draft=looks.hotel_design("browser"), choice={"claude": claude, "mine": mine}), ("today", ["today", "claude"]))
        self.assertEqual(self.strip(**here, draft=looks.hotel_design("job"), choice={"claude": claude, "mine": mine}), ("mine", ["today", "claude", "mine"]))
        self.assertEqual(self.strip(live=None, deployment=None, choice={}), ("claude", ["claude"]))

    def test_only_what_changes_is_new(self):
        look = looks.moving(deployment=looks.deployed("hotel-prices"), live=looks.hotel_design())
        states = {id: box["state"] for id, box in boxes(look, "where").items()}
        self.assertEqual((states["hotels"], states["clean-prices"]), ("new", "ok"))

    def test_how_often_fits_in_the_box_of_this_mac(self):
        """"asks every 15 minutes" aparecia cortado."""
        nodes = [looks.source("shop", "postgres", {"every": "15m"}, config={"table": "t"}), {"id": "out", "kind": "destination", "connector": "sqlite", "config": {"table": "t"}, "key": ["id"], "after": ["shop"]}]
        self.assertEqual(boxes(looks.look(looks.draw("mac", nodes, place="mac")), "steps")["service:asked"]["rows"][0]["text"], "asks every 15 min")

    def test_many_apps_on_this_mac_become_groups(self):
        nodes = [looks.source(f"app-{n}", "postgres", {"every": "5m"}, config={"table": "t"}) for n in range(9)]
        nodes.append({"id": "out", "kind": "destination", "connector": "sqlite", "config": {"table": "t"}, "key": ["id"],
                      "after": [node["id"] for node in nodes]})
        shown = boxes(looks.look(looks.draw("big-mac", nodes, place="mac"), live=False), "where")
        self.assertEqual(list(shown), ["service:asked", "out"])
        self.assertEqual(shown["service:asked"]["body"][0]["more"], 5)


class RoughTests(Case):
    """O que um agente escreveu pela metade, nomes estranhos e tamanho: a tela sempre desenha."""

    def every(self, look):
        for view in ("steps", "where"):
            doc = pipeline.document(look, view)
            self.assertEqual(shapes.wrong("pipeline", {"rev": 1, **doc}), [])
            self.assertTrue(all(box["name"] for box in doc["canvas"]["nodes"]))
            known = {box["id"] for box in doc["canvas"]["nodes"]}
            self.assertTrue(all(wire[end] is None or wire[end] in known for wire in doc["canvas"]["wires"] for end in ("from", "to")))
        self.assertEqual(shapes.wrong("agent", {"rev": 1, **agent.document(look)}), [])
        self.assertEqual(shapes.wrong("home", {"rev": 1, **home.document([look], None)}), [])
        self.assertEqual(shapes.wrong("build", build.document(look)), [])

    def test_a_pipeline_half_written(self):
        for design in (looks.customer_design(), looks.hotel_design(), looks.orders().draft):
            raw = json.loads((design.folder / "pipeline.json").read_text("utf-8"))
            for n, node in enumerate(raw["nodes"]):
                for key in ("after", "connector", "title", "config", "kind", "code", "match", "start", "rules"):
                    if key in node:
                        nodes = [*raw["nodes"][:n], {name: one for name, one in node.items() if name != key}, *raw["nodes"][n + 1:n + 3]]
                        about = {name: raw[name] for name in ("mode", "place", "schedule") if name in raw}
                        with self.subTest(f"{raw['name']}, {node['id']} without {key}"):
                            self.every(looks.look(looks.draw(raw["name"], nodes, good=False, **about), live=False))

    def test_a_live_pipeline_whose_folder_is_empty_now(self):
        for look in (looks.customer(), looks.hotel("review"), looks.orders(), looks.many()):
            self.every(looks.change(look, draft=looks.draw(look.name, [], good=False, place=look.place, mode=look.pipeline.mode)))

    def test_names_of_every_kind(self):
        for name in ("W" * 60, "\u0645\u0631\u062d\u0628\u0627 \u0628\u0627\u0644\u0639\u0627\u0644\u0645", "a\u202egnp.exe", "\U0001f600", "<b>x</b>", "1"):
            nodes = [looks.source("one", "http_api", {"every": "5m"}, title=name, config={"host": "api.example.com", "path": "/x"}),
                     {"id": "out", "kind": "destination", "title": name, "connector": "sqlite", "config": {"table": "t"}, "key": ["id"], "after": ["one"]}]
            look = looks.look(looks.draw("names", nodes, good=False, place="mac"),
                              seen={"nodes": {"one": looks.arrived()}, "feed": ({"key": "f", "source": "one", "text": name, "at": 1, "state": "ok"},)})
            self.every(look)
            said = json.dumps(pipeline.document(look, "steps"), ensure_ascii=False)
            self.assertNotIn("\u202e", said)
        self.assertIn("\\\\u202e", json.dumps(pipeline.document(looks.customer(seen={"feed": ({"key": "f", "source": "shopify", "text": "a\u202eb", "at": 1,
                "state": "ok"},)}), "steps"), ensure_ascii=False))

    def test_rows_from_outside_never_break_a_box(self):
        for row in ({}, {"name": "  "}, {"name": None, "price": None}, {"price": "x" * 200}, {"a": True, "b": 1.5}, {"_id": 1}, {"customer_id": 0}):
            peeks = {id: {"rows": [row, {}], "types": {}, "request": {}} for id in ("hotels", "clean-prices", "shopify", "clean", "join")}
            with self.subTest(row):
                self.every(looks.hotel("healthy", seen={"peeks": peeks}))
                self.every(looks.customer(seen={"peeks": peeks}))

    def test_two_apps_from_the_same_general_connector_have_their_own_names(self):
        nodes = [looks.source(id, "http_api", {"every": "5m"}, title=title, config={"host": "api.example.com", "path": "/x"}) for id,
                 title in (("one", "Weather"), ("two", "Stock"))]
        self.assertEqual([boxes(looks.look(looks.draw("two", nodes, good=False), live=False))[id]["label"] for id in ("one", "two")], ["Weather", "Stock"])

    def test_two_hundred_steps(self):
        nodes = [looks.source("app-0", "postgres", {"every": "5m"}, config={"table": "t"})]
        nodes += [{"id": f"step-{n}", "kind": "step", "code": "steps/a.py", "after": [f"step-{before}" if (before := n - 1 - n % 3) > 0 else "app-0"]}
                  for n in range(1, 199)]
        nodes.append({"id": "out", "kind": "destination", "connector": "sqlite", "config": {"table": "t"}, "key": ["id"], "after": ["step-198"]})
        for mode in ("live", "runs"):
            look = looks.look(looks.draw("huge", nodes, good=False, mode=mode, place="mac"), seen={})
            began = time.process_time()   # o trabalho feito: o relógio conta também o que os outros programas fazem
            for view in ("steps", "where"):
                self.assertGreaterEqual(len(pipeline.document(look, view)["canvas"]["nodes"]), 200)
            self.assertLess(time.process_time() - began, 1.0)

    def test_an_unknown_logo_shows_letters(self):
        nodes = [looks.source("erp", "acme_erp", {"every": "5m"})]
        look = looks.look(looks.draw("letters", nodes, connectors={"acme_erp": {"title": "Acme ERP", "logo": "acme-erp"}}, good=False), live=False)
        self.assertEqual(boxes(look)["erp"]["mark"], {"letters": "AE"})

    def test_the_spoken_name(self):
        shown = boxes(looks.customer())
        self.assertEqual([shown[id]["name"] for id in ("shopify", "linkedin", "service:webhooks", "customers", "add")], ["Shopify, webhook, connected",
                "LinkedIn Ads, asked for new data, needs you", "Lambda, receives webhooks, SQS, queue, none lost",
                "BigQuery, updated just now, 48,214 customers", "Add an app"])
        self.assertEqual(boxes(looks.hotel("review"))["hotels"]["name"], "hotels.example, Cloud computer, Fix ready for you, needs you")


if __name__ == "__main__":
    unittest.main()
