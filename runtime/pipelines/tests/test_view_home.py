"""A lateral: igual aos exemplos, e o que espera a pessoa vem na ordem certa, com o botão que resolve."""
import dataclasses

from racky.control.look import Look
from racky.control.parts import Missing, Stage
from racky.control.store import Change, Repair, Version
from racky.control.views import agent, home, pipeline, shapes
from tests import looks
from tests.test_view_pipeline import Case

STATUS = {"computers": 1, "agents": ["claude", "codex"], "rows": [{"id": "price-watcher", "mark": {"logo": "claude"}, "title": "price-watcher"},
                                                                  {"id": "schema-keeper", "mark": {"logo": "codex"}, "title": "schema-keeper"}]}
ALL = ("shopify", "stripe", "whatsapp", "hubspot", "calendar", "postgres", "sheets", "mixpanel", "linkedin", "carrier")


def everyone(hotel: Look, customer: Look | None = None, **orders) -> list[Look]:
    ready = looks.customer(stages={id: Stage("ready", 1.0, at=1) for id in ALL}, missing=(), seen={"nodes": {id: looks.arrived() for id in ALL}})
    seven = [11, 12, 10, 13, 11, 12]
    last = 17 if hotel.seen.runs[0]["state"] == "waiting" or hotel.versions[0].number == 7 else 13
    runs = tuple(run | {"ended": run["started"] + 2 ** ((height - 3) / 2)} for run, height in zip(hotel.seen.runs, reversed([*seven, last])))
    if hotel.versions[0].number == 7:                # um conserto entrou enquanto a de hoje esperava
        hotel = looks.change(hotel, versions=(dataclasses.replace(hotel.versions[0], at=runs[0]["started"] + 1),))
    return [customer or ready, looks.change(hotel, seen={"runs": runs}), looks.simple("orders-sync", {"every": "5m"}, [9, 9, 10, 9, 11, 9, 10], "mac",
            **orders), looks.simple("supplier-catalog", {"at": "03:00", "days": ["mon"]}, [14, 13, 16, 14, 15, 13, 14]), looks.simple("ads-spend",
            {"at": "07:30"}, [8, 10, 9, 8, 11, 9, 9], "mac")]


def quiet() -> Look:
    return looks.hotel("healthy", versions=looks.hotel("review").versions)


class ExampleTests(Case):
    def test_every_example(self):
        late = {"notices": ({"key": "n-1", "node": "orders", "text": "3 orders are late", "at": looks.NOW},)}
        locked = (Missing("shop-prod", "postgres", "Postgres", ("postgres",), "locked", "Racky needs your Keychain"),)
        for name, found, status in (
                ("home", everyone(looks.hotel("review")), STATUS),
                ("home.apps", everyone(quiet(), looks.customer()), STATUS),
                ("home.web", everyone(looks.hotel("healthy")), STATUS),
                ("home.late", self.mended(everyone(looks.change(quiet(), missing=locked), seen=late)), STATUS),
                ("home.empty", [], None)):
            with self.subTest(name):
                self.same(name, "home", home.document(found, status))

    def mended(self, found: list[Look]) -> list[Look]:
        """O catálogo foi consertado na nuvem com o Mac fechado, depois da última corrida."""
        at = looks.NOW - 60
        fixed = Change("f-1", "fix", "Fix for Orders", "The total moved.", "cloud", at, "s1", "s2", "rows", state="applied", incident="i-1")
        versions = (Version(1, "v1", "s1", 1, "app", "Created"), Version(2, "v2", "s2", at, "cloud", "The total moved.", "f-1", "fix", "rows"))
        note = {"key": "n-2", "alert": "fix", "node": "rows", "text": "Fixed while your Mac was closed", "says": "The total moved.", "fix": "i-1"}
        return [looks.change(one, changes=(fixed,), versions=versions, seen={"notices": (note,), "code": {"sha256": "s2"}}) if one.name == "supplier-catalog" else one for one in found]


class NeedsTests(Case):
    def test_one_that_cannot_run_does_not_say_it_is_live(self):
        for look in (looks.orders(seen={"stopped": "The disk of this Mac is full."}), looks.simple("ads-spend", {"at": "07:30"}, [8, 10], "mac")):
            row = home.document([looks.change(look, seen={"stopped": "The disk of this Mac is full."})], None)["pipelines"][0]
            self.assertEqual((row["text"], row["dot"]), ("Not running", "bad"))
        self.assertEqual(self.texts(looks.orders(seen={"stopped": "The disk of this Mac is full."}))[0], ("The disk of this Mac is full.", "See"))
        self.assertEqual(home.calls(looks.orders(seen={"stopped": "The disk of this Mac is full."})), {
            "orders-sync:off": "The disk of this Mac is full. It is not running, and starts again by itself when this is solved."})
        self.assertEqual(home.topic(looks.orders(seen={"stopped": "x"}), "orders-sync:off"), "pipeline/orders-sync/steps")

    def texts(self, look):
        return [(one["text"], one["action"]["label"]) for one in home.needs(look)]

    def test_the_order_when_everything_happens_at_once(self):
        incidents = {"i-1": {"node": "clean", "kind": "bug", "title": "Clean stopped on an error", "waiting": 3, "state": "open", "last": 1},
                     "i-2": {"node": "shopify", "kind": "needed", "title": "x", "waiting": 12, "state": "open", "last": 1},
                     "i-3": {"node": "customers", "kind": "retry", "title": "BigQuery is not answering", "waiting": 9, "state": "open", "last": 1}}
        look = looks.customer(plans=(looks.plan("customer-360"),), changes=(looks.Change("f-1", "fix", "t", "w", "claude", 1, "b", "s", "clean", state="ready",
                incident="i-9"),), missing=(Missing("a", "a", "A", ("carrier",), "denied", "x"), Missing("l", "linkedin_ads", "LinkedIn Ads", ("linkedin",),
                "allow", "LinkedIn Ads needs you")), lines=({"id": "q", "kind": "question", "text": "Which shop?", "options": [], "node": "", "at": 1},),
                session={"state": "asks", "text": "Codex is waiting for you", "said": "", "session": "s-7"}, seen={"incidents": incidents,
                "paused": {"why": "Daily limit reached", "until": looks.NOW + 9}, "notices": ({"key": "n", "node": "customers", "text": "3 orders are late"},)})
        self.assertEqual(self.texts(look), [("Racky needs it to run customer-360", "Unlock"), ("Fix ready", "Review"), ("Plan ready", "Review"),
                ("Codex is asking something", "Answer"), ("1 question from Claude", "Answer"), ("LinkedIn Ads needs you", "Allow"), ("12 orders are waiting",
                "See them"), ("Clean stopped on an error", "See"), ("Daily limit reached", "Allow more today"), ("3 orders are late", "See")])
        self.assertIn("Always Allow", home.needs(look)[0]["action"]["off"])
        self.assertEqual(home.document([look], None)["pipelines"][0]["text"], "Daily limit reached")

    def test_what_the_mac_says_when_only_the_person_can_solve_it(self):
        incidents = {"i-1": {"node": "clean", "kind": "bug", "title": "Clean stopped on an error", "waiting": 0, "state": "open", "last": 1},
                     "i-2": {"node": "shopify", "kind": "needed", "title": "email from Shopify is empty", "waiting": 1, "state": "open", "last": 1},
                     "i-3": {"node": "customers", "kind": "retry", "title": "BigQuery is not answering", "waiting": 9, "state": "open", "last": 1}}
        look = looks.customer(plans=(looks.plan("customer-360"),), missing=(Missing("l", "linkedin_ads", "LinkedIn Ads", ("linkedin",), "again",
                "LinkedIn Ads needs you"),), seen={"incidents": incidents, "paused": {"why": "Daily limit reached", "until": looks.NOW + 9},
                "notices": ({"key": "n", "node": "customers", "text": "3 orders are late"},)})
        self.assertEqual(home.calls(look), {
            "customer-360:sign-in:linkedin": "LinkedIn Ads needs you. It goes on from where it stopped as soon as you sign in.",
            "customer-360:held:i-2": "Email from Shopify is empty. 1 order is waiting. The others went on.",
            "customer-360:stopped:i-1": "Clean stopped on an error. Nothing that arrived is lost.",
            "customer-360:limit": "Daily limit reached. What arrives waits until midnight."})
        self.assertEqual(home.calls(looks.customer(live=None, deployment=None, seen=None)), {})          # ainda sendo montado: quem está ali já vê

    def test_fields_the_app_stopped_sending(self):
        """Uma linha por app, diga ele o que disser: nada parou, e o mesmo conserto traz todos."""
        def lost(id: str, **more):
            return {id: {"node": "shopify", "kind": "shape", "title": f"Shopify stopped sending {id}", "field": id, "waiting": 0, "state": "open", "last": 1,
                         "text": f'The column "{id}" of orders is not being updated.', **more}}

        def said(**incidents):
            look = looks.customer(plans=(), missing=(), seen={"incidents": incidents})
            [need] = home.needs(look)
            [call] = home.calls(look).values()
            return need["text"], need["action"]["label"], need["action"]["args"]["tab"], call, pipeline.document(look, "steps")["notice"]["text"]

        self.assertEqual(said(**lost("total")), (
            "Shopify stopped sending total", "See", "fix:total", *['Shopify stopped sending total. The column "total" of orders is not being updated.'] * 2))
        self.assertEqual(said(**lost("total", waiting=12)), (
            "Shopify stopped sending total", "See them", "held:total", *["Shopify stopped sending total. 12 orders were saved without it."] * 2))
        self.assertEqual(said(**lost("total", waiting=1), **lost("note")), (
            "2 fields from Shopify changed", "See it", "held:total", *["2 fields from Shopify changed. 1 order was saved without them."] * 2))
        repair = Repair("r-1", "total", "shopify", "claude", looks.NOW, session="s-1")
        self.assertEqual(home.needs(looks.customer(plans=(), missing=(), repairs=(repair,), seen={"incidents": {**lost("total"), **lost("note")}})), [])

    def test_a_message_that_waits_for_the_terminal_is_not_a_question(self):
        why = "There is a message you did not finish in the terminal of Claude Code. Send it or clear it first."
        look = looks.customer(plans=(), missing=(), session={"state": "asks", "text": why, "said": "", "session": "s-7"})
        self.assertEqual(self.texts(look), [("A message for the agent waits", "Open")])
        [need] = agent.document(look)["needs"]
        self.assertEqual((need["text"], need["action"]["label"], need["action"]["args"]), (why, "Open", {"topic": "chat/s-7"}))

    def test_every_button_leaves_the_drawing_of_where_it_runs(self):
        """O painel de lá só tem Plan, Code e Terminal: sem a vista, o botão não abria nada."""
        looks_ = [looks.hotel("review"), looks.many(missing=tuple(Missing(id, id, id, (id,), "new", "x") for id in looks.ALL_NEW))]
        going = [need["action"] for look in looks_ for need in home.needs(look)] + [one for look in looks_ for one in home.facts.menu(look)]
        tabs = {one["args"]["tab"].partition(":")[0]: one["args"].get("view") for one in going if one["id"] == "ui.select" and one["args"].get("tab")}
        self.assertEqual(tabs, {"fix": "steps", "arrives": "steps", "versions": "steps", "settings": "steps"})

    def test_an_alert_opens_the_box_that_says_it_whole(self):
        long = "30 alerts\n" + "\n".join(f"Order {number} is late" for number in range(20))
        for name, known, opens in (("its own box", {"alert": "late-orders"}, ("late-orders", "logs")), ("a box that left", {"alert": "gone"}, ("orders", "data"))):
            with self.subTest(name):
                [need] = home.needs(looks.orders(missing=(), seen={"notices": ({"key": "n-1", "node": "orders", "text": long, **known},)}))
                self.assertEqual((need["action"]["id"], need["action"]["args"]), ("notice.seen", {"id": "n-1", "node": opens[0], "tab": opens[1]}))
                self.assertEqual(need["text"], "30 alerts")

    def test_what_was_fixed_with_the_mac_closed(self):
        """O aviso abre o conserto, e o botão ao lado o desfaz enquanto é ele que roda."""
        def needs(versions, **more):
            note = {"key": "n-1", "alert": "fix", "node": "shop", "text": "Fixed while your Mac was closed", "says": "The total moved.", "fix": "i-1"}
            fixed = Change("c-1", "fix", "Fix for Shopify", "The total moved.", "cloud", looks.NOW - 60, "s1", "s2", "shop", state="applied", incident="i-1")
            return home.needs(looks.orders(missing=(), changes=(fixed,), versions=tuple(versions), seen={"notices": (note,), "code": {"sha256": versions[-1].sha256}}, **more))
        first, fix = Version(1, "s1", "s1", 1, "app", "Created"), Version(2, "s2", "s2", looks.NOW - 60, "cloud", "The total moved.", "c-1", "fix", "shop")
        [need] = needs([first, fix])
        self.assertEqual((need["text"], need["action"]["label"], need["action"]["args"]), ("Fixed while your Mac was closed", "See", {"id": "n-1", "node": "shop", "tab": "fix"}))
        self.assertEqual((need["other"]["id"], need["other"]["label"], need["other"]["args"], need["other"]["ask"]),
                         ("rollback", "Go back", {"version": 1}, "Go back to version 1? It goes live right away."))
        self.assertEqual(shapes.wrong("home", home.document([looks.orders()], None) | {"rev": 1, "needs": [need]}), [])
        [later] = needs([first, fix, Version(3, "s3", "s3", looks.NOW, "app", "Settings: every: 1h", kind="settings")])
        self.assertNotIn("other", later, "another change went live on top of it")
        self.assertEqual(needs([first, fix, Version(3, "s1", "s1", looks.NOW, "app", "Back to version 1: Created", kind="rollback")]), [], "the person already went back")

    def test_what_the_cloud_is_fixing_now_is_not_asked(self):
        broken = {"i-1": {"node": "shop", "kind": "bug", "title": "Shopify stopped on an error", "waiting": 3, "state": "open", "last": 1}}
        for state, asked in (("thinking", 0), ("judging", 0), ("gave_up", 1)):
            fix = {"incident": "i-1", "node": "shop", "state": state, "at": looks.NOW - 60, "says": "x"}
            self.assertEqual(len(home.needs(looks.orders(missing=(), seen={"incidents": broken, "fixes": {"i-1": fix}}))), asked, state)

    def test_what_is_being_solved_is_not_asked_again(self):
        self.assertEqual(self.texts(looks.hotel("review")), [("Fix ready", "Review")])
        self.assertEqual(self.texts(looks.hotel("fixing")), [])

    def test_creation_that_stopped_and_an_agent_that_left(self):
        look = looks.customer(plans=(looks.plan("customer-360", state="failed"),), missing=(),
                              session={"state": "failed", "text": "", "said": "", "session": ""}, stages={"postgres": Stage("stopped", 0.5, "claude", "x")})
        self.assertEqual(self.texts(look), [("Creation stopped", "See"), ("Claude stopped before the end", "Continue")])
        self.assertEqual(home.document([look], None)["pipelines"][0]["dot"], "bad")

    def test_who_does_not_answer_the_reminders_is_said(self):
        """Tudo escrito e testado, o plano por fazer, e o agente quieto depois de três recados."""
        for state, stalled, found in (("idle", True, [("Claude stopped before the end", "Continue")]), ("idle", False, []), ("working", True, [])):
            self.assertEqual(self.texts(looks.orders(missing=(), session={"state": state, "text": "", "said": "", "stalled": stalled})), found)

    def test_the_limit_of_the_plan_is_said(self):
        limit = "You’ve hit your usage limit. Try again at 6:54 PM."
        for text, said in ((limit, "Claude stopped: You’ve hit your usage limit"), ("rate_limit", "Claude stopped: your plan reached its limit"),
                           ("strange_code", "Claude stopped before the end")):
            look = looks.customer(plans=(), missing=(), session={"state": "failed", "text": text, "said": "", "session": "s-1"},
                                  stages={"postgres": Stage("stopped", 0.5, "claude", "x")})
            self.assertIn((said, "Continue"), self.texts(look))
        look = dataclasses.replace(look, session={**look.session, "text": limit})
        self.assertIn(f"Claude stopped: {limit}", [need["text"] for need in agent.document(look)["needs"]])

    def test_many_sign_ins_are_one_line(self):
        missing = tuple(Missing(id, id, id.title(), (id,), "new", f"{id.title()} needs you") for id in looks.ALL_NEW)
        self.assertEqual(self.texts(looks.many(missing=missing)), [("Shopify and 3 more need you", "Open")])

    def test_the_same_keychain_is_asked_once(self):
        locked = (Missing("a", "a", "A", ("shopify",), "locked", "x"),)
        self.assertEqual([one["id"] for one in home.document([looks.customer(missing=locked), looks.many(missing=locked)], None)["needs"]], ["vault"])

    def test_the_keychain_comes_before_what_another_pipeline_needs(self):
        locked = (Missing("a", "a", "A", ("shopify",), "locked", "x"),)
        ids = [one["id"] for one in home.document([looks.hotel("review"), looks.customer(missing=locked)], None)["needs"]]
        self.assertEqual(ids, ["vault", "hotel-prices:fix"])

    def test_what_each_row_says(self):
        for text, look in (
                ("Empty", looks.empty()),
                ("Being built", looks.customer(live=None, deployment=None, seen=None)),
                ("Waiting for you", looks.customer(live=None, deployment=None, seen=None, plans=(looks.plan("x"),))),
                ("Paused", looks.hotel("paused")),
                ("7 apps, live", looks.customer()),
                ("1 app, live", looks.customer(seen={"nodes": {"shopify": looks.arrived()}}))):
            self.assertEqual(home.document([look], None)["pipelines"][0]["text"], text)


if __name__ == "__main__":
    import unittest
    unittest.main()
