"""O painel de baixo num navegador de verdade: cada miolo, as listas que crescem, o conserto e o plano que esperam um sim, e os ajustes."""
import copy
import json
import threading

from fixtures.serve import VIEWS
from racky.control.server import Problem
from tests.web_case import WebCase, example

HOTELS, WHERE = "panel/hotel-prices/steps/hotels", "panel/hotel-prices/where/hotels"
SHOPIFY = "panel/customer-360/steps/shopify"
KINDS = {"arrives", "live", "data", "code", "logs", "fix", "plan", "terminal", "settings", "held", "versions", "build", "empty"}
NASTY = '<img src=x onerror="window.owned=1"><b>x</b>'


def lines(first: int, last: int) -> list[dict]:
    return [{"at": f"06:{n // 60 % 60:02}:{n % 60:02}", "text": f"line {n}", "tone": "neutral"} for n in range(first, last)]


def events(first: int, last: int) -> list[dict]:
    """Os mais novos em cima, como o serviço manda."""
    row = example("customer-360.panel.live")["body"]["rows"][0]
    return [row | {"id": f"e{n}", "text": f"Order {n}"} for n in range(last - 1, first - 1, -1)]


class Panels(WebCase):
    def setUp(self):
        super().setUp()
        self.given, self.queries = {}, []
        real = self.examples.document

        def document(topic, query, who):
            if topic.startswith("panel/") and query:
                self.queries.append((topic, dict(query)))
            found = self.given.get(topic)
            if found is None:
                return real(topic, query, who)
            return copy.deepcopy(found(query) if callable(found) else found)
        self.examples.document = document

    def give(self, topic, doc, **body):
        """O serviço passa a responder isto, e avisa quem está olhando. `doc` também pode ser uma função da pergunta."""
        if isinstance(doc, str):
            doc = example(doc)
        if not callable(doc):
            _, _, _, node, tab = topic.split("/")
            doc = doc | {"node": node, "tab": tab, "body": doc["body"] | body}
        self.given[topic] = doc
        self.send(topic, doc({}) if callable(doc) else doc)
        return doc

    def look(self, topic, **more):
        """Abre a página já nesta aba desta caixa."""
        _, name, view, node, tab = topic.split("/")
        page = self.open(f"/{name}{'/where' if view == 'where' else ''}", **more)
        self.until(page, "document.querySelector('.tabs [aria-pressed]')")
        page.evaluate("([node, tab]) => import('/assets/js/act.js').then((act) => act.select({node, tab}))", [node, tab])
        self.until(page, f"document.querySelector('.tabs [aria-pressed=true]') && !document.querySelector('.panel > .body').inert"
                         f" && document.querySelector('.panel > .body').textContent")
        return page

    def body(self, page) -> str:
        return page.locator(".panel > .body").inner_text()

    def says(self, page, text: str) -> None:
        self.until(page, f"document.querySelector('.panel').innerText.includes({json.dumps(text)})")


class Pictures(Panels):
    NEW = ".tab:nth-of-type(5)"         # Settings é nova, por decisão nossa: está na tabela "O que muda de propósito" de 05-telas.md

    def close(self, page, picture, area, most, skip=()):
        found = self.unlike(page, picture, area, skip)
        self.assertLess(len(found), most, f"{picture}: {found[:20]}")

    def test_fix_and_its_agent(self):
        page = self.open("/hotel-prices")
        self.close(page, "Main", (229, 607, 1099, 900), 20, [self.NEW])
        self.close(page, "Main", (1101, 44, 1440, 900), 40, ["textarea"])

    def test_data(self):
        page = self.open("/hotel-prices", show={"pipeline/hotel-prices/steps": "hotel-prices.healthy", "agent/hotel-prices": "hotel-prices.agent.healthy"})
        self.close(page, "Web", (229, 612, 800, 890), 20, [self.NEW])
        self.close(page, "Web", (800, 612, 1099, 770), 20)      # daí para baixo, na imagem, a resposta ficou solta do nome dela por 9 px
        self.close(page, "Web", (1101, 44, 1440, 900), 40, ["textarea"])

    def test_what_arrives_and_what_is_being_built(self):
        page = self.open("/customer-360")
        self.close(page, "Apps", (229, 627, 1099, 900), 60, [self.NEW])
        self.close(page, "Apps", (1101, 44, 1440, 780), 60, [".job .track"])

    def test_plan(self):
        page = self.open("/hotel-prices/where")
        self.close(page, "Cloud", (229, 607, 1099, 872), 60, [".caption", ".from-account", ".lane-choice .lane-title", ".planned tbody"])


class Bodies(Panels):
    def test_every_example_draws(self):
        seen = {}
        for file in sorted(VIEWS.glob("*.panel.*.json")):
            seen.setdefault(example(file.stem)["body"]["kind"], file.stem)
        self.assertEqual(set(seen), KINDS)
        page = self.look(f"{HOTELS}/data")
        for file in sorted(VIEWS.glob("*.panel.*.json")):
            doc = self.give(f"{HOTELS}/data", file.stem)
            kind = doc["body"]["kind"]
            with self.subTest(file.stem):
                self.until(page, f"document.querySelector('.panel > .body.of-{kind}')")
                self.assertGreater(len(self.body(page)), 5)

    def test_each_box_opens_where_it_was_left(self):
        """Como no app: a aba de uma caixa não passa para a outra, e o que chegou depois vem primeiro."""
        page = self.open("/hotel-prices", show={"pipeline/hotel-prices/steps": "hotel-prices.healthy"})
        self.until(page, "document.querySelector('.tabs [aria-pressed]')")

        def opens(**asked):
            return page.evaluate("async (asked) => { const [act, state] = await Promise.all(['act', 'state'].map((one) => import(`/assets/js/${one}.js`)));"
                                 " act.select(asked); return state.panelTopic().split('/').slice(3).join(' '); }", asked)
        first, second = [node["id"] for node in example("hotel-prices.healthy")["canvas"]["nodes"] if node["shape"] == "card" and node["id"] != "start"][:2]
        self.assertEqual([opens(node=first), opens(node=first, tab="logs"), opens(node=second), opens(node=first), opens(node="pipeline"), opens(node=second)],
                         [f"{first} data", f"{first} logs", f"{second} data", f"{first} logs", "pipeline settings", f"{second} data"])
        doc = example("hotel-prices.healthy")
        for node in doc["canvas"]["nodes"]:
            node["state"] = "needs_you" if node["id"] == first else node["state"]
        self.given["pipeline/hotel-prices/steps"] = doc          # a página pode estar trocando de ligação bem agora
        self.send("pipeline/hotel-prices/steps", doc)
        self.until(page, "document.querySelector('.node.is-needs_you')")
        self.assertEqual((opens(node=first), opens(node=second), opens(node=first)), (f"{first} fix", f"{second} data", f"{first} fix"))

    def test_a_body_from_a_newer_service(self):
        page = self.look(f"{HOTELS}/data")
        self.give(f"{HOTELS}/data", example("hotel-prices.panel.data") | {"body": {"kind": "toString", "rows": 3}})
        self.says(page, "Update Racky to see this.")
        self.assertEqual(page.locator(".tab").count(), 5)

    def test_text_from_outside_is_only_text(self):
        def nasty(value, key=""):
            if isinstance(value, dict):
                return {k: nasty(v, k) for k, v in value.items()}
            if isinstance(value, list):
                return [nasty(v, key) for v in value]
            fixed = ("kind", "id", "node", "tab", "tone", "state", "logo", "icon", "type", "change", "does", "hash", "op", "style", "align", "key", "value")
            return value + NASTY if isinstance(value, str) and key not in fixed else value
        page = self.look(f"{HOTELS}/data")
        for file in sorted(VIEWS.glob("*.panel.*.json")):
            doc = example(file.stem)
            self.give(f"{HOTELS}/data", {**doc, "body": nasty(doc["body"]), "caption": NASTY})
            self.until(page, f"document.querySelector('.panel > .body.of-{doc['body']['kind']}')?.textContent.includes('onerror')")
            self.assertEqual(page.evaluate("[document.querySelectorAll('.panel [onerror], .panel b').length, window.owned ?? null]"), [0, None], file.stem)

    def test_a_tab_that_is_late_does_not_show_the_other_box(self):
        page, go = self.look(f"{HOTELS}/logs"), threading.Event()
        real = self.examples.document

        def slow(topic, query, who):
            if topic == f"{HOTELS}/code":
                go.wait(5)
            return real(topic, query, who)
        self.examples.document = slow
        page.get_by_role("button", name="Code", exact=True).click()
        self.until(page, "document.querySelector('.tab[aria-pressed=true]').textContent === 'Code'")
        self.says(page, "Opening")
        page.get_by_role("button", name="Data", exact=True).click()
        self.says(page, "Praia Norte")
        go.set()
        page.wait_for_timeout(300)
        self.assertIn("Praia Norte", self.body(page))

    def test_a_panel_that_does_not_open_says_why_and_what_to_do(self):
        page, real = self.look(f"{HOTELS}/data"), self.examples.document

        def no(topic, query, who):
            if topic == f"{HOTELS}/logs":
                raise Problem("AWS did not answer.", 502, {"id": "sign_in", "label": "Sign in to AWS", "style": "primary", "args": {}})
            return real(topic, query, who)
        self.examples.document = no
        page.get_by_role("button", name="Logs", exact=True).click()
        self.says(page, "AWS did not answer.")
        page.get_by_role("button", name="Sign in to AWS").click()
        self.until(page, "document.querySelector('.sheet')")

    def test_the_box_that_leaves_gives_its_place_to_the_suggested_one(self):
        topic, real = "panel/hotel-prices/steps/fx/data", self.examples.document
        page = self.look(topic)
        self.examples.document = lambda asked, query, who: None if asked == topic else real(asked, query, who)     # vale também para quem se liga depois
        self.examples.hub.gone(topic)
        self.until(page, "document.querySelector('.tab[aria-pressed=true]')?.textContent === 'Fix'")

    def test_an_answer_opens_a_tab(self):
        self.examples.post = lambda path, body, who: {"ok": True, "open": f"{HOTELS}/logs"}
        page = self.look(f"{HOTELS}/fix")
        page.get_by_role("button", name="Discard").click()
        self.says(page, "run paused, finished steps kept")
        self.assertTrue(page.url.endswith("/hotel-prices"))


class Growing(Panels):
    """Listas que crescem enquanto a pessoa lê."""
    TOP = """([text]) => { const row = [...document.querySelectorAll('.panel .row-of')].find((el) => el.textContent.includes(text));
      return row && Math.round(row.getBoundingClientRect().top) }"""

    def test_new_events_arrive_on_top(self):
        page = self.look(f"{SHOPIFY}/live")
        self.give(f"{SHOPIFY}/live", "customer-360.panel.live", rows=events(0, 50))
        self.says(page, "Order 49")
        self.give(f"{SHOPIFY}/live", "customer-360.panel.live", rows=events(1, 51))
        self.says(page, "Order 50")
        self.assertIn("Order 50", page.locator(".panel .row-of").first.inner_text())
        self.assertEqual(page.evaluate("document.querySelector('.panel > .body').scrollTop"), 0)

    def test_the_event_being_read_stays_where_it_is(self):
        page = self.look(f"{SHOPIFY}/live")
        self.give(f"{SHOPIFY}/live", "customer-360.panel.live", rows=events(0, 50))
        self.says(page, "Order 49")
        page.evaluate("document.querySelector('.panel > .body').scrollTop = 420")
        page.wait_for_timeout(100)
        before = page.evaluate(self.TOP, ["Order 30"])
        self.give(f"{SHOPIFY}/live", "customer-360.panel.live", rows=events(5, 55))
        self.says(page, "Order 54")
        self.assertEqual(page.evaluate(self.TOP, ["Order 30"]), before)
        self.assertIsNotNone(page.evaluate(self.TOP, ["Order 0"]), "the last ones, still under the reader, went away")

    def test_a_log_follows_its_end_and_lets_go_when_the_person_reads(self):
        page = self.look(f"{HOTELS}/logs")
        self.give(f"{HOTELS}/logs", "hotel-prices.panel.logs", lines=lines(0, 200))
        self.says(page, "line 199")
        end = "(() => { const el = document.querySelector('.panel > .body'); return el.scrollHeight - el.clientHeight - el.scrollTop < 5 })()"
        self.until(page, end)
        self.give(f"{HOTELS}/logs", "hotel-prices.panel.logs", lines=lines(0, 210))
        self.says(page, "line 209")
        self.until(page, end)
        page.evaluate("document.querySelector('.panel > .body').scrollTop = 1000")
        page.wait_for_timeout(100)
        before = page.evaluate(self.TOP, ["line 60"])
        self.give(f"{HOTELS}/logs", "hotel-prices.panel.logs", lines=lines(20, 230))
        self.says(page, "line 229")
        self.assertEqual(page.evaluate(self.TOP, ["line 60"]), before)

    def test_older_lines_come_above_without_moving_the_page(self):
        def logs(query):
            doc = example("hotel-prices.panel.logs")
            above = query.get("after")
            return doc | {"body": {"kind": "logs", "lines": lines(0, 200) if above else lines(200, 400), "more": None if above else "p2"}}
        page = self.look(f"{HOTELS}/logs")
        self.give(f"{HOTELS}/logs", logs)
        self.says(page, "line 399")
        page.evaluate("document.querySelector('.panel > .body').scrollTop = 20")
        page.wait_for_timeout(100)
        before = page.evaluate(self.TOP, ["line 200"])
        page.evaluate("[...document.querySelectorAll('.panel button')].find((el) => el.textContent === 'More').click()")
        self.says(page, "line 0")
        self.assertEqual(self.queries[-1], (f"{HOTELS}/logs", {"after": "p2"}))
        self.assertAlmostEqual(page.evaluate(self.TOP, ["line 200"]), before, delta=1)
        self.assertEqual(page.evaluate("[...document.querySelectorAll('.panel button')].some((el) => el.textContent === 'More')"), False)
        self.send(f"{HOTELS}/logs", example("hotel-prices.panel.logs") | {"tab": "logs", "body": {"kind": "logs", "lines": lines(250, 401), "more": "p2"}})
        self.says(page, "line 400")
        self.assertEqual(page.locator(".panel .row-of").count(), 401)

    def test_thousands_of_lines_do_not_hold_the_page(self):
        page = self.look(f"{HOTELS}/logs")
        self.give(f"{HOTELS}/logs", "hotel-prices.panel.logs", lines=lines(0, 5000))
        self.says(page, "line 4999")
        took = page.evaluate("""async () => {
          const {heard} = await import('/assets/js/panel-doc.js'), {state} = await import('/assets/js/state.js');
          const topic = 'panel/hotel-prices/steps/hotels/logs', doc = structuredClone(state.docs.get(topic));
          doc.body.lines.push({at: '07:00:00', text: 'one more', tone: 'neutral'});
          const began = performance.now();
          heard(topic, doc);
          await new Promise((go) => requestAnimationFrame(() => setTimeout(go)));
          return performance.now() - began;
        }""")
        self.says(page, "one more")
        self.assertLess(took, 400, "ms for one new line under 5,000")

    def test_code_of_thousands_of_lines_and_another_file(self):
        def code(query):
            doc, other = example("customer-360.panel.code"), query.get("file") == "connector.json"
            files = [{"path": path, "label": path} for path in ("connector.json", "connector.py")]
            return doc | {"tab": "code", "body": {"kind": "code", "files": files, "file": files[not other]["path"],
                                                  "lines": [{"n": n, "text": f"{'j' if other else 'p'}{n}", "op": None} for n in range(1, 5001)]}}
        page = self.look(f"{SHOPIFY}/code")
        self.give(f"{SHOPIFY}/code", code)
        self.says(page, "p1")
        page.evaluate("document.querySelector('.panel > .body').scrollTop = 1e6")
        self.until(page, "[...document.querySelectorAll('.panel .ln')].at(-1).getBoundingClientRect().top < 900")
        page.get_by_role("button", name="connector.json").click()
        self.until(page, "document.querySelector('.panel .ln').textContent === '1j1'")
        self.assertEqual(page.evaluate("document.querySelector('.panel > .body').scrollTop"), 0)
        self.send(f"{SHOPIFY}/code", code({}))
        page.wait_for_timeout(300)
        self.assertEqual(page.locator(".panel .ln").first.text_content(), "1j1")


class Rows(Panels):
    def test_where_this_row_came_from(self):
        def data(query):
            doc = example("hotel-prices.panel.data")
            row = query.get("row", doc["body"]["selected"])
            doc["body"] |= {"selected": row}
            doc["body"]["source"]["items"][0]["text"] = f"GET /rates?row={row}"
            return doc
        page = self.look(f"{HOTELS}/data")
        self.give(f"{HOTELS}/data", data)
        page.locator(".sheet-of tbody tr").nth(3).locator("td").first.click()
        key = example("hotel-prices.panel.data")["body"]["rows"][3]["key"]
        self.says(page, f"GET /rates?row={key}")
        self.assertEqual(page.locator(".sheet-of tr.on").locator("th").inner_text(), "Pousada Vento Sul")
        self.assertEqual(page.locator(".sheet-of [aria-pressed=true]").count(), 1)
        self.send(f"{HOTELS}/data", data({}))
        page.wait_for_timeout(400)
        self.assertIn(f"row={key}", self.body(page), "a new document took the person's row away")

    def test_buttons_that_do_not_fit_go_down_together(self):
        page = self.look("panel/customer-360/steps/shopify/arrives")
        doc = example("customer-360.panel.held")
        buttons = [doc["actions"][0] | {"id": f"held.{i}", "label": label} for i, label in enumerate(("Discard", "Fix with Claude", "Send it again"))]
        self.give("panel/customer-360/steps/shopify/arrives", doc | {"title": "Northwind Bikes", "caption": "5 of 12", "actions": buttons})
        self.says(page, "Send it again")
        rects = [page.locator(".right-of").get_by_role("button", name=one["label"]).bounding_box() for one in buttons]
        self.assertEqual({one["y"] for one in rects}, {rects[0]["y"]})
        self.assertGreater(rects[-1]["x"] + rects[-1]["width"], page.locator(".tabs").bounding_box()["x"] + page.locator(".tabs").bounding_box()["width"] - 30)

    def test_held_and_versions_carry_their_buttons(self):
        page = self.look(f"{HOTELS}/data")
        self.give(f"{HOTELS}/data", "hotel-prices.panel.versions")
        self.says(page, "Live now")
        page.get_by_role("button", name="Go back").first.click()
        page.get_by_role("alertdialog").get_by_role("button", name="Go back").click()
        self.until(page, "!document.querySelector('[role=alertdialog]')")
        page.wait_for_timeout(200)
        self.assertEqual(len(self.asked("rollback")), 1)


class Approving(Panels):
    def test_a_fix_never_changes_under_the_person(self):
        page = self.look(f"{HOTELS}/fix")
        self.says(page, "for card in page.select")
        self.give(f"{HOTELS}/fix", lambda query: self.examples._kept(example("hotel-prices.panel.change"), query.get("shown", "")))
        self.says(page, "The fix changed")
        self.assertEqual(self.queries[-1], (f"{HOTELS}/fix", {"shown": "f-1"}))
        self.assertIn("for card in page.select", self.body(page))
        self.assertEqual(page.get_by_role("button", name="Approve").count(), 0, "an old fix can be approved")
        page.get_by_role("button", name="Show it").click()
        self.says(page, "New address: api.hotels.example")
        page.get_by_role("button", name="Approve with new address").click()
        self.until(page, "document.querySelector('.panel')")
        page.wait_for_timeout(200)
        self.assertEqual([one["args"] for one in self.asked("fix.approve")], [{"fix": "f-2", "hash": "77ab"}])

    def test_what_is_sent_is_the_hash_on_the_screen(self):
        page = self.look(f"{HOTELS}/fix")
        doc = example("hotel-prices.panel.fix")
        doc["actions"][1]["args"]["hash"] = "other"
        self.give(f"{HOTELS}/fix", doc)
        page.wait_for_timeout(300)
        page.get_by_role("button", name="Approve and resume").click()
        page.wait_for_timeout(200)
        self.assertEqual(self.asked("fix.approve")[0]["args"]["hash"], doc["body"]["hash"])

    def test_no_key_approves(self):
        page = self.look(f"{HOTELS}/fix")
        page.locator(".panel").focus()
        for key in ("Enter", "Meta+Enter", "Control+Enter", "Space", "y", "a", "Meta+s"):
            page.keyboard.press(key)
        page.locator("[data-agent-field]").focus()
        for key in ("Meta+Enter", "Control+Enter"):
            page.keyboard.press(key)
        page.wait_for_timeout(200)
        self.assertEqual(self.examples.asked, [])
        self.assertIsNone(page.locator("button", has_text="Approve and resume").get_attribute("title"))

    def test_the_yes_is_given_on_the_mac(self):
        page, go, real = self.look(f"{HOTELS}/fix"), threading.Event(), self.examples.post

        def held(path, body, who):
            go.wait(5)
            return real(path, body, who)
        self.examples.post = held
        page.get_by_role("button", name="Approve and resume").click()
        self.until(page, "document.querySelector('.say')?.innerText === 'Confirm on this Mac.'")
        page.get_by_role("button", name="Approve and resume").click(force=True)
        page.wait_for_timeout(200)
        self.assertIn("for card in page.select", self.body(page))
        go.set()
        self.until(page, "!document.querySelector('.say')")
        page.wait_for_timeout(200)
        self.assertEqual(len(self.asked("fix.approve")), 1, "two clicks, two yeses")

    def test_everything_the_mac_asks_about_says_so_while_it_waits(self):
        page, real = self.look(f"{HOTELS}/fix"), self.examples.post
        for id, args, says in (("discard", {"incident": "i-1"}, True), ("settings.save", {"node": "hotels", "values": {"tries": 2}}, True),
                               ("connection.remove", {"connection": "shop-prod"}, True), ("place.step", {"node": "hotels", "runs": "container"}, False)):
            with self.subTest(id):
                go = threading.Event()
                self.addCleanup(go.set)
                self.examples.post = lambda path, body, who, go=go: go.wait(5) and real(path, body, who)
                page.evaluate("([id, args]) => void import('/assets/js/act.js').then((act) => act.post(act.receiver('hotel-prices'), id, args))", [id, args])
                page.wait_for_timeout(500)
                self.assertEqual(page.evaluate("document.querySelector('.say')?.innerText ?? ''"), "Confirm on this Mac." if says else "")
                go.set()
                self.until(page, "document.querySelector('.say')?.innerText !== 'Confirm on this Mac.'")

    def test_a_refused_yes_says_why_and_the_fix_stays(self):
        def no(path, body, who):
            raise Problem("This changed. Look at it again.", 409)
        page = self.look(f"{HOTELS}/fix")
        self.examples.post = no
        page.get_by_role("button", name="Approve and resume").click()
        self.until(page, "document.querySelector('.say[role=alert]')?.innerText.includes('This changed')")
        self.assertIn("for card in page.select", self.body(page))
        self.wrong.clear()       # o navegador também anota o 409

    def test_the_choice_of_the_person_brings_the_new_plan_without_asking(self):
        page, real = self.look(f"{WHERE}/plan"), self.examples.post

        def other(path, body, who):
            if body["id"] == "place.step":
                doc = example("hotel-prices.panel.plan")
                doc["body"] |= {"hash": "beef", "question": doc["body"]["question"] | {"text": "Ten times slower."}}
                doc["actions"][0]["args"] = {"plan": "p-9", "hash": "beef"}
                self.give(f"{WHERE}/plan", lambda query: self.examples._kept(doc, query.get("shown", "")))
            return real(path, body, who)
        self.examples.post = other
        page.get_by_role("radio", name="Fargate", exact=True).click()
        self.says(page, "Ten times slower.")
        self.assertNotIn("The plan changed", page.locator(".panel").inner_text())
        runs = example("hotel-prices.panel.plan")["body"]["question"]["options"][2]["id"]
        self.assertEqual(self.asked("place.step")[0]["args"], {"node": "hotels", "runs": runs, "why": ""})
        self.give(f"{WHERE}/plan", lambda query: self.examples._kept(example("hotel-prices.panel.plan.update"), query.get("shown", "")))
        self.says(page, "The plan changed")        # este foi o agente

    def test_a_plan_shows_everything_the_yes_covers(self):
        page = self.look(f"{WHERE}/plan")
        self.give(f"{WHERE}/plan", "hotel-prices.panel.plan.update")
        doc = example("hotel-prices.panel.plan.update")
        self.says(page, doc["body"]["warnings"][0])
        said = page.locator(".panel").inner_text()
        for row in doc["body"]["rows"]:
            for text in (row["kind"], row["name"], row["detail"]):
                self.assertIn(text, said)
        for text in (*doc["body"]["warnings"], doc["caption"], "open to the internet", "has data, will be deleted"):
            self.assertIn(text, said)

    def test_what_only_the_person_can_do_opens_in_another_tab(self):
        page = self.look(f"{WHERE}/plan")
        self.give(f"{WHERE}/plan", "hotel-prices.panel.plan.update")
        [step] = example("hotel-prices.panel.plan.update")["body"]["steps"]
        self.says(page, step["text"])
        page.evaluate("window.open = (...given) => { window.opened = given; }")          # nada sai deste Mac
        page.get_by_role("button", name=step["action"]["label"]).click()
        self.assertEqual(page.evaluate("window.opened"), [step["action"]["args"]["url"], "_blank", "noopener,noreferrer"])

    def test_another_account(self):
        page = self.look(f"{WHERE}/plan")
        page.locator(".from-account").click()
        page.get_by_role("menuitem", name="acme-dev").click()
        page.wait_for_timeout(200)
        self.assertEqual(self.asked("place.account")[0]["args"], {"account": "acme-dev"})

    def test_removing_says_what_is_lost_and_can_keep_the_data(self):
        page = self.look(f"{WHERE}/plan")
        self.give(f"{WHERE}/plan", "hotel-prices.panel.plan.remove")
        page.get_by_role("switch", name="Keep my tables and files").click()
        page.wait_for_timeout(200)
        self.assertEqual(self.asked("remove")[0]["args"], {"keep_data": False})

    def test_a_template_opens_in_the_code_tab(self):
        page = self.look(f"{WHERE}/plan")
        page.locator(".templates button").first.click()
        self.until(page, "document.querySelector('.tab[aria-pressed=true]').textContent === 'Code'")
        page.wait_for_timeout(200)
        self.assertEqual(self.queries[-1], (f"{WHERE}/code", {"file": example("hotel-prices.panel.plan")["body"]["files"][0]["path"]}))


class Adjusting(Panels):
    FIELDS = (("text", "acme", None), ("number", 20000, None),
              ("choice", "daily", [{"id": "daily", "label": "Every day"}, {"id": "hourly", "label": "Every hour"}]),
              ("list", ["mon"], [{"id": "mon", "label": "Monday"}, {"id": "tue", "label": "Tuesday"}]), ("time", "06:00", None), ("switch", True, None),
              ("sign_in", "acme.myshopify.com", None), ("color", "red", None))

    def setUp(self):
        super().setUp()
        self.doc = example("customer-360.panel.settings")
        self.doc["body"] = {"kind": "settings", "groups": [{"title": "All", "fields": [
            {"id": kind, "label": f"The {kind}", "help": None, "type": kind, "value": value, "options": options, "error": None}
            for kind, value, options in self.FIELDS]}]}

    def test_every_type_and_only_what_changed_is_saved(self):
        page = self.look(f"{SHOPIFY}/settings")
        self.give(f"{SHOPIFY}/settings", self.doc)
        self.says(page, "The time")
        save = page.get_by_role("button", name="Save")
        self.assertEqual(save.get_attribute("aria-disabled"), "true")
        page.get_by_label("The number").fill("500")
        page.get_by_label("The choice").select_option("hourly")
        page.get_by_role("button", name="Tuesday").click()
        page.get_by_label("The time").fill("07:30")
        page.get_by_role("switch", name="The switch").click()
        page.get_by_label("The text").fill("acme 2")
        page.get_by_label("The text").fill("acme")                  # voltou ao que era: não mudou
        page.get_by_label("The color").fill("blue")                 # tipo que não conhecemos: texto
        save.click()
        page.wait_for_timeout(200)
        self.assertEqual(self.asked("settings.save")[0]["args"], {"node": "shopify", "values": {
            "number": 500, "choice": "hourly", "list": ["mon", "tue"], "time": "07:30", "switch": False, "color": "blue"}})

    def test_a_new_document_keeps_what_is_being_typed(self):
        page = self.look(f"{SHOPIFY}/settings")
        self.give(f"{SHOPIFY}/settings", self.doc)
        self.says(page, "The time")
        page.get_by_label("The text").fill("half a na")
        self.doc["body"]["groups"][0]["fields"][1]["value"] = 777
        self.give(f"{SHOPIFY}/settings", self.doc)
        self.until(page, "[...document.querySelectorAll('.panel input')].some((el) => el.value === '777')")
        self.assertEqual(page.get_by_label("The text").input_value(), "half a na")
        page.get_by_role("button", name="Live", exact=True).click()
        self.says(page, "orders/create")
        page.get_by_role("button", name="Settings", exact=True).click()
        self.says(page, "The time")
        self.assertEqual(page.get_by_label("The text").input_value(), "half a na")

    def test_the_account_signs_in_again(self):
        page = self.look(f"{SHOPIFY}/settings")
        self.give(f"{SHOPIFY}/settings", self.doc)
        page.get_by_role("button", name="The sign_in acme.myshopify.com").click()
        self.until(page, "document.querySelector('.sheet')")
        self.assertEqual(self.asked("sign_in")[0]["args"], {"node": "shopify"})


class Sizes(Panels):
    def test_nothing_spills_at_any_width(self):
        for width in (1440, 1240, 821, 820, 390):
            page = self.look(f"{HOTELS}/fix", size=(width, 900))
            for file in ("hotel-prices.panel.data", "customer-360.panel.arrives", "hotel-prices.panel.versions", "customer-360.panel.settings",
                         "hotel-prices.panel.plan"):
                doc = self.give(f"{HOTELS}/data", file)
                page.evaluate("import('/assets/js/act.js').then((act) => act.select({node: 'hotels', tab: 'data'}))")
                self.until(page, f"document.querySelector('.panel > .body.of-{doc['body']['kind']}')")
                spill = page.evaluate("(() => { const el = document.querySelector('.panel'); return el.scrollWidth - el.clientWidth })()")
                self.assertLessEqual(spill, 0, (width, file))
            page.context.close()

    def test_on_a_phone_only_what_is_wide_scrolls_sideways(self):
        page = self.open("/customer-360", size=(390, 844))
        page.locator("[data-node=shopify]").click()
        self.until(page, "document.querySelector('.panel .way')")
        self.assertLessEqual(page.evaluate("(() => { const body = document.querySelector('.panel > .body'); return body.scrollWidth - body.clientWidth; })()"), 0)

    def test_low_window_opens_the_panel_over_the_canvas(self):
        page = self.open("/customer-360", size=(1280, 680))
        self.assertFalse(page.locator(".panel > .body").is_visible())
        page.get_by_role("button", name="What arrives", exact=True).click()
        self.until(page, "document.querySelector('.panel > .body').offsetHeight > 200")
        self.assertLessEqual(page.evaluate("document.querySelector('.panel').getBoundingClientRect().bottom"), 680)
