"""As páginas em volta do pipeline: Connections, entrar numa conta, criar, Sessions, a conversa, Computers, Data e Library."""
import json

from tests.web_case import WebCase, example

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cfc0f01f0005000"
                    "1ffa2d3c1c50000000049454e44ae426082")


class Case(WebCase):
    def signing(self, state: str = "app", **more):
        """A folha de entrar aberta por um clique em Connections, neste estado."""
        self.examples.signs["si-1"] = state
        real = self.examples.post
        self.examples.post = lambda path, body, who: {"ok": True, "open": "sign-in/si-1"} if body.get("id") == "sign_in" else real(path, body, who)
        page = self.open("/connections", wait="document.querySelector('.account')", **more)
        page.click("[aria-label='Google Cloud: Sign in']")
        self.until(page, f"document.querySelector('.signing.is-{state}')")
        return page

    def sent(self, path: str) -> list[dict]:
        return [one["body"] for one in self.examples.asked if one["path"] == path]

    def focus(self, page) -> str:
        return page.evaluate("(({ariaLabel, name, textContent}) => ariaLabel || name || textContent)(document.activeElement)")


class Connections(Case):
    def test_is_the_approved_picture(self):
        page = self.open("/connections", show={"home": "home.web"}, wait="document.querySelector('.account')")
        found = self.unlike(page, "Connections", (229, 44, 1440, 896))
        self.assertLess(len(found), 60, found[:20])

    def test_an_account_says_who_and_where_and_leaves_after_a_yes(self):
        page = self.open("/connections", wait="document.querySelector('.account')")
        page.click("[aria-label='BigQuery: Connected']")
        self.assertEqual(page.locator("[role=menu]").inner_text().split("\n"),
                         ["Google, as Ana", "Used by customer-360 and hotel-prices", "Add another account", "Sign out"])
        page.click("text=Sign out")
        self.assertIn("stop asking for new data", page.locator("[role=alertdialog]").inner_text())
        self.assertEqual(self.asked("connection.remove"), [])
        page.click("[role=alertdialog] .do:has-text('Sign out')")
        self.until(page, "!document.querySelector('[role=alertdialog]')")
        page.wait_for_timeout(100)
        self.assertEqual([one["args"] for one in self.asked("connection.remove")], [{"connection": "google/bigquery"}])
        self.assertEqual(self.asked("connection.remove")[0]["path"], "connections/actions")

    def test_a_card_with_a_problem_says_it_whole(self):
        page = self.open("/connections", wait="document.querySelector('.account')")
        doc, note = example("connections"), "It does not accept this sign-in any more."
        doc["others"][0] |= {"state": None, "note": note, "action":
                             {"id": "sign_in", "label": "Sign in again", "style": "outline", "args": {"connection": "g"}}}
        self.send("connections", doc)
        self.until(page, "document.querySelector('.account > p')")
        self.assertEqual(page.locator(".account > p").inner_text(), note)
        page.click("[aria-label='BigQuery: More']")
        self.assertIn("Google, as Ana", page.locator("[role=menu]").inner_text())

    def test_databases_show_only_when_there_are_some(self):
        page = self.open("/connections", wait="document.querySelector('.account')")
        self.assertEqual((page.locator("text=Databases with a host").count(), page.locator("text=Add a database").count()), (0, 1))
        self.send("connections", example("connections.databases"))
        self.until(page, "document.body.innerText.includes('Databases with a host and password')")
        self.assertEqual(page.locator("text=Add a database").count(), 1)


class SignIn(Case):
    def test_every_state_says_who_gets_it_before_the_button(self):
        page = self.signing("app")
        for state in ("install", "app", "browser", "code", "key", "window", "checking", "confirm", "failed", "done"):
            with self.subTest(state):
                doc = example(f"sign-in.{state}")
                self.examples.signs["si-1"] = state
                self.examples.show("sign-in/si-1")
                self.until(page, f"document.querySelector('.signing.is-{state}')")
                text = page.locator("[role=dialog]").inner_text()
                self.assertTrue(all(words in text for words in (doc["title"], doc["text"], *(one["label"] for one in doc["actions"]))), text)
                if doc["goes_to"]:
                    self.assertLess(text.index(doc["goes_to"]["text"]), text.rindex(doc["actions"][0]["label"]))
                    self.assertIn(doc["goes_to"]["by"] or "", text)
                self.assertTrue(page.evaluate("!!document.activeElement.closest('.signing')"), "the focus was lost")

    def test_a_secret_leaves_the_field_and_goes_only_to_the_service(self):
        page = self.signing("key")
        self.examples.post = lambda path, body, who: self.examples.asked.append({"path": "/".join(path), "body": body}) or {"ok": True}
        self.assertEqual(self.focus(page), "access_token")
        page.keyboard.type("rk_live_very_secret")
        page.keyboard.press("Enter")
        self.until(page, "document.querySelector('[name=access_token]').value === ''")
        page.wait_for_timeout(100)
        self.assertEqual(self.sent("sign-ins/si-1"), [{"id": "sign_in.next", "args": {"id": "si-1"}, "values": {"access_token": "rk_live_very_secret"}}])
        kept = page.evaluate("""async () => { const {state} = await import("/assets/js/state.js");
            return JSON.stringify([[...state.docs], [...state.drafts], state.says, state.sheet,
                {...sessionStorage}, location.href]) + document.body.outerHTML }""")
        self.assertNotIn("very_secret", kept)

    def test_a_no_keeps_what_is_not_secret(self):
        page = self.signing("app")
        fields = [*example("sign-in.app")["fields"], {"id": "client_secret", "label": "Client secret", "secret": True, "help": None}]
        self.send("sign-in/si-1", example("sign-in.app") | {"fields": fields})
        self.until(page, "document.querySelector('[name=client_secret]')")
        page.fill("[name=client_id]", "123.456")
        page.fill("[name=client_secret]", "hush")
        self.no("Fill in Client secret.")
        page.click("text=Continue")
        self.until(page, "document.querySelector('[role=alert]')")
        self.assertEqual(page.evaluate("[...document.querySelectorAll('.signing input')].map((one) => one.value)"), ["123.456", ""])
        self.wrong = [one for one in self.wrong if "400" not in one]

    def no(self, text: str, **more) -> None:
        from racky.control.server import Problem

        def post(path, body, who):
            raise Problem(text, **more)
        self.examples.post = post

    def test_the_official_page_opens_from_the_click(self):
        page = self.signing("app")
        link = page.locator(".to-do a")
        self.assertEqual([link.get_attribute(name) for name in ("href", "target", "rel")],
                         ["https://api.slack.com/apps?new_app=1", "_blank", "noopener noreferrer"])
        self.examples.signs["si-1"] = "browser"
        self.examples.show("sign-in/si-1")
        self.until(page, "document.querySelector('.is-browser')")
        page.evaluate("window.open = (...all) => (window.opened = [...all, navigator.userActivation.isActive])")
        page.click("text=Open again")
        self.assertEqual(page.evaluate("window.opened"), ["https://slack.com/oauth/v2/authorize", "_blank", "noopener,noreferrer", True])

    def test_it_follows_alone_and_closes_by_itself(self):
        page = self.signing("browser")
        page.clock.install()
        for state in ("checking", "done"):
            self.examples.signs["si-1"] = state
            self.examples.show("sign-in/si-1")
            page.clock.run_for(100)
            self.until(page, f"document.querySelector('.is-{state}')")
        self.assertIn("Acme workspace, as Ana", page.locator("[role=dialog]").inner_text())
        page.clock.run_for(3000)
        self.assertEqual(page.locator("[role=dialog]").count(), 1)
        page.clock.run_for(4000)
        self.until(page, "!document.querySelector('[role=dialog]')")

    def test_what_came_stays_until_done(self):
        page = self.signing("browser")
        page.clock.install()
        self.send("sign-in/si-1", example("sign-in.done") | {"text": "Signed in. This is what came:", "steps": [{"text": "orders: 1,204 rows", "url": None}]})
        page.clock.run_for(100)
        self.until(page, "document.querySelector('.is-done')")
        page.clock.run_for(10000)
        self.assertIn("orders: 1,204 rows", page.locator("[role=dialog]").inner_text())
        page.click("text=Done")
        self.until(page, "!document.querySelector('[role=dialog]')")

    def test_a_yes_is_never_under_the_first_enter(self):
        page = self.signing("checking")
        args = {"args": {"id": "si-1"}}
        self.send("sign-in/si-1", example("sign-in.key") | {"fields": [], "steps": [], "text": "acme_erp wants to use Stripe (Acme).", "actions": [
            {"id": "sign_in.refuse", "label": "Not this one", "style": "plain", **args},
            {"id": "sign_in.allow", "label": "Allow", "style": "primary", **args}]})
        self.until(page, "document.activeElement.textContent === 'Not this one'")
        page.click("text=Not this one")
        self.until(page, "!document.querySelector('[role=dialog]')")
        self.assertEqual([one["id"] for one in self.sent("sign-ins/si-1")], ["sign_in.refuse"])

    def test_cancel_closes_even_when_the_service_forgot(self):
        page = self.signing("app")
        self.no("This sign-in is over. Start again.", status=404)
        page.click("[role=dialog] >> text=Cancel")
        self.until(page, "!document.querySelector('[role=dialog]')")
        page.wait_for_timeout(100)
        self.assertEqual(page.locator("[role=alert]").count(), 0)
        self.assertEqual(self.focus(page), "Google Cloud: Sign in")
        self.wrong = [one for one in self.wrong if "404" not in one]


class Making(Case):
    def new(self, **more):
        page = self.open("/", wait="document.querySelector('.list')", **more)
        page.click("main >> text=New pipeline")
        self.until(page, "document.activeElement.matches('.ask')")
        return page

    def test_a_pipeline_is_made(self):
        page = self.new()
        page.keyboard.type("Every order, clean")
        page.click("[role=dialog] >> text=Globex")
        page.check("[value=mac]", force=True)
        page.click("text=Create")
        self.until(page, "location.pathname === '/new-pipeline'")
        self.assertEqual(self.sent("pipelines"), [{"ask": "Every order, clean", "name": "", "client": "Globex", "place": "mac", "agent": "claude"}])

    def test_the_draft_survives_closing_and_a_no(self):
        page = self.new()
        page.keyboard.type("Every order")
        page.keyboard.press("Escape")
        self.until(page, "!document.querySelector('[role=dialog]')")
        page.click("main >> text=New pipeline")
        self.until(page, "document.querySelector('.ask')?.value === 'Every order'")
        SignIn.no(self, "Sign in to AWS first.", action={"id": "sign_in", "label": "Sign in", "style": "outline", "args": {"id": "aws"}})
        page.keyboard.press("Control+Enter")
        self.until(page, "document.querySelector('[role=alert]')")
        self.assertIn("Sign in to AWS first.", page.locator("[role=alert]").inner_text())
        self.assertEqual((page.locator("[role=alert] >> text=Sign in >> nth=-1").count(), page.input_value(".ask")), (1, "Every order"))
        self.wrong = [one for one in self.wrong if "400" not in one]

    def test_with_only_the_keyboard(self):
        page = self.new()
        seen = []
        for _ in range(8):
            page.keyboard.press("Tab")
            seen.append(self.focus(page))
        self.assertEqual(seen[:6], ["name", "client", "AAcme", "GGlobex", "place", "agent"])
        page.focus("[value=aws]")
        page.keyboard.press("ArrowRight")
        self.assertTrue(page.is_checked("[value=gcp]"))

    def test_an_app_is_added_and_searched(self):
        page = self.open("/library", wait="document.querySelector('.account')")
        real, asked = self.examples.document, []

        def heard(topic, query, who):
            if topic.endswith("/add"):
                asked.append(dict(query))
            return real(topic, query, who)
        self.examples.document = heard
        page.evaluate("import('/assets/js/over.js').then(({sheet}) => sheet({kind: 'add', name: 'customer-360', what: 'source', after: null}))")
        self.until(page, "document.activeElement.type === 'search' && document.querySelector('.offer')")
        page.keyboard.type("Acme ERP")
        self.until(page, "document.querySelector('.offers')")
        page.wait_for_timeout(500)
        self.assertEqual(asked, [{"kind": "source"}, {"kind": "source", "q": "Acme ERP"}])
        self.assertEqual((page.input_value("[role=dialog] [type=search]"), self.focus(page)), ("Acme ERP", "Search"))
        page.click("text=Build a connector for \"Acme ERP\"")
        self.until(page, "!document.querySelector('[role=dialog]')")
        self.assertEqual(self.asked("connector.build")[0]["path"], "pipelines/customer-360/actions")

    def test_a_connector_from_the_library_goes_to_a_pipeline(self):
        page = self.open("/library", wait="document.querySelector('.account')")
        page.click("text=Build a connector")
        self.until(page, "document.activeElement.id === 'field-app'")
        page.keyboard.type("Acme ERP")
        page.select_option("select", "orders-sync")
        page.click("[role=dialog] >> text=Build >> nth=-1")
        self.until(page, "location.pathname === '/orders-sync'")
        self.assertEqual([(one["path"], one["args"]) for one in self.asked("connector.build")], [("pipelines/orders-sync/actions", {"name": "Acme ERP"})])


class Lists(Case):
    def test_sessions_open_the_conversation(self):
        page = self.open("/sessions", wait="document.querySelector('.item')")
        page.focus(".item >> nth=0")
        page.keyboard.press("Enter")
        self.until(page, "location.pathname === '/sessions/s-1' && document.querySelector('.mine')")

    def test_without_the_app_what_was_known_stays(self):
        page = self.open("/sessions", wait="document.querySelector('.item')")
        self.change("sessions", off="Open Racky to use this.")
        self.until(page, "document.body.innerText.includes('Open Racky to use this.')")
        self.assertEqual(page.locator(".item").count(), 4)

    def test_a_computer_shows_its_newest_picture_and_gives_the_old_one_back(self):
        asked = []
        self.examples.picture = lambda id: asked.append(id) or ("image/png", PNG)
        page = self.open("/computers", wait="document.querySelector('.computer')")
        items = example("computers")["items"]
        for version in ("1", "2"):
            self.change("computers", items=[items[0] | {"picture": version}, items[1]])
            page.wait_for_timeout(400)
        self.assertEqual(asked, ["hotels-1", "hotels-1"])
        url = page.get_attribute(".picture img", "src")
        self.assertTrue(url.startswith("blob:") and page.evaluate("document.querySelector('.picture img').naturalWidth === 1"))
        page.click(".side >> text=Data")
        self.until(page, "document.querySelector('.tables')")
        self.assertEqual(page.evaluate("(url) => fetch(url).then(() => 'alive', () => 'gone')", url), "gone")
        self.wrong = [one for one in self.wrong if "blob:" not in one and "ERR_FILE_NOT_FOUND" not in one]

    def test_a_table_is_chosen_and_goes_on(self):
        page = self.open("/data", wait="document.querySelector('tbody')")
        real, doc = self.examples.document, example("data")

        def more(topic, query, who):
            if topic != "data" or not query:
                return real(topic, query, who)
            if query.get("after"):
                return doc | {"table": doc["table"] | {"rows": [{"key": "new", "cells": ["Hotel Sol", "1", "2", "3"]}], "more": None}}
            return doc | {"selected": query["id"], "table": doc["table"] | {"caption": "customers, 1 row", "rows": doc["table"]["rows"][:1]}}
        self.examples.document = more
        page.click("text=More")
        self.until(page, "document.querySelectorAll('tbody tr').length === 6")
        self.assertEqual(page.locator("text=More").count(), 0)
        page.click("text=customer-360, 48,214 rows")
        self.until(page, "document.querySelectorAll('tbody tr').length === 1")
        self.assertEqual((page.locator(".rows > p").inner_text(), 
                          page.locator("[aria-pressed=true]").inner_text().split("\n")[0]), ("customers, 1 row", "customers"))

    def test_the_library_is_searched(self):
        page = self.open("/library", wait="document.querySelector('.account')")
        page.fill("[type=search]", "mailbox")
        self.until(page, "document.querySelectorAll('.account').length === 1")
        page.fill("[type=search]", "acme")
        self.until(page, "document.body.innerText.includes('Nothing here called \"acme\".')")


class Chat(Case):
    def chat(self, **keys):
        page = self.open("/sessions/s-1", wait="document.querySelector('.mine')")
        if keys:
            self.change("chat/s-1", **keys)
        return page

    def said(self, *texts, role="assistant", first=0):
        return [{"id": f"n{first + n}", "role": role, "text": text, "tool": None, "at": "14:02"} for n, text in enumerate(texts)]

    def drawn(self, page, text):
        self.drawings = getattr(self, "drawings", 0) + 1
        self.change("chat/s-1", messages=self.said(text), state={"text": f"Drawing {self.drawings}", "tone": "neutral"})
        self.until(page, f"document.querySelector('.chat').innerText.includes('Drawing {self.drawings}')")
        return page.evaluate("document.querySelector('.prose').innerHTML")

    def test_what_racky_told_the_agent_keeps_its_lines(self):
        page = self.chat()
        self.change("chat/s-1", messages=self.said("2 things happened.\n- The plan was approved.\n- The first data came.", role="note"))
        self.until(page, "document.querySelector('.noted')?.textContent.startsWith('2 things')")
        self.assertEqual(page.locator(".noted").inner_text().split("\n"), ["2 things happened.", "- The plan was approved.", "- The first data came."])

    def test_the_small_markdown(self):
        page = self.chat()
        for text, drawn in (("# A\n### B", "<h3>A</h3><h4>B</h4>"), ("a **b *c*** d", "<p>a <strong>b <em>c</em></strong> d</p>"),
                            ("2 * 3 * 4 and `*x*`", '<p>2 * 3 * 4 and <code class="mono">*x*</code></p>'), ("snake_case_name", "<p>snake_case_name</p>"),
                            ("- a\n  - b\n- c", "<ul><li><p>a</p><ul><li><p>b</p></li></ul></li><li><p>c</p></li></ul>"),
                            ("3. a\n4. b", '<ol start="3"><li><p>a</p></li><li><p>b</p></li></ol>'), ("**never closed", "<p>**never closed</p>"),
                            ("```\n<b>x</b>\n", '<pre class="mono" tabindex="0">&lt;b&gt;x&lt;/b&gt;\n</pre>')):
            with self.subTest(text):
                self.assertEqual(self.drawn(page, text).replace(' class=""', ""), drawn)
        self.assertEqual(self.drawn(page, "|a|b|\n|-|-:|\n|1|2|").count("<td"), 2)

    def test_a_link_shows_where_it_goes(self):
        page = self.chat()
        for text, links in (("[Your bank](https://evil.example/x)", [["Your bank https://evil.example/x", "https://evil.example/x"]]),
                            ("see https://shopify.dev/docs.", [["https://shopify.dev/docs", "https://shopify.dev/docs"]]),
                            ("[a](https://bаnk.example/)", [["a https://xn--bnk-6cd.example/", "https://xn--bnk-6cd.example/"]]),
                            ("[a](javascript:alert(1)) [b](http://x.example) https://bank.example@evil.example/", [])):
            with self.subTest(text):
                self.drawn(page, text)
                self.assertEqual(page.evaluate("[...document.querySelectorAll('.prose a')].map((a) => [a.innerText, a.href])"), links)

    def test_text_made_to_be_slow_is_not(self):
        page = self.chat()
        spent = page.evaluate("""async () => { const {Markdown} = await import("/assets/js/markdown.js"), from = performance.now();
            for (const bad of ["**a ", "[a](", "*a _b ", "`a ``b ",
                "- ", "  - a\\n", "|-", "| a |\\n|-|\\n", "https://a)", "\\\\", "](", "# "]) Markdown(bad.repeat(20000 / bad.length));
            return performance.now() - from }""")
        self.assertLess(spent, 1500)

    def test_a_tool_opens_and_closes_and_stays_open(self):
        page = self.chat()
        page.focus(".tool summary")
        page.keyboard.press("Enter")
        self.until(page, "document.querySelector('.tool').open")
        self.assertIn("No problem found.", page.locator(".tool >> nth=0").inner_text())
        self.change("chat/s-1", state={"text": "Idle", "tone": "neutral"})
        self.until(page, "document.body.innerText.includes('Idle')")
        self.assertTrue(page.evaluate("document.querySelector('.tool').open"))

    def test_the_end_is_followed_and_reading_is_not_disturbed(self):
        page, many = self.chat(), self.said(*["A line\n\nAnother line"] * 60)
        end = "(({scrollHeight, scrollTop, clientHeight}) => scrollHeight - scrollTop - clientHeight < 2)(document.querySelector('.scroll'))"
        self.change("chat/s-1", messages=many[:59], older="c1")
        self.until(page, "document.querySelectorAll('.prose').length === 59")
        self.until(page, end)
        self.change("chat/s-1", messages=many, older="c1")
        self.until(page, "document.querySelectorAll('.prose').length === 60")
        self.until(page, end)
        page.evaluate("document.querySelector('.scroll').scrollTo(0, 600)")
        page.wait_for_timeout(100)
        self.change("chat/s-1", messages=many + self.said("Newest", first=60), older="c1")
        self.until(page, "document.querySelectorAll('.prose').length === 61")
        page.wait_for_timeout(100)
        self.assertEqual(page.evaluate("document.querySelector('.scroll').scrollTop"), 600)

    def test_older_messages_enter_without_a_jump(self):
        page, many = self.chat(), self.said(*[f"Line {n}" for n in range(40)])
        self.change("chat/s-1", messages=many[20:], older="c20")
        self.until(page, "document.querySelectorAll('.prose').length === 20")
        real = self.examples.document

        def before(topic, query, who):
            found = real(topic, {}, who)
            return found | {"messages": many[:21], "older": None} if query.get("before") == "c20" else found
        self.examples.document = before
        page.evaluate("document.querySelector('.scroll').scrollTo(0, 0)")
        page.wait_for_timeout(100)
        where = "[...document.querySelectorAll('.prose')].find((one) => one.textContent === 'Line 20').getBoundingClientRect().top"
        before = page.evaluate(where)
        page.click(".earlier")
        self.until(page, "document.querySelectorAll('.prose').length === 40")
        self.assertAlmostEqual(page.evaluate(where), before, delta=1)
        self.assertEqual(page.locator(".earlier").count(), 0)
        self.examples.document = real
        self.change("chat/s-1", messages=many[30:] + self.said("Line 40", first=40), older="c30")       # o serviço só manda as últimas: nada some
        self.until(page, "document.querySelectorAll('.prose').length === 41")
        self.assertEqual(page.evaluate("[...document.querySelectorAll('.prose')].map((one) => one.textContent)"), [f"Line {n}" for n in range(41)])

    def test_writing_and_stopping(self):
        page = self.chat()
        page.focus("textarea")
        page.keyboard.type("Also")
        page.keyboard.press("Shift+Enter")
        page.keyboard.type("Notion")
        page.keyboard.press("Enter")
        self.until(page, "document.querySelector('textarea').value === ''")
        page.click("[aria-label=Stop]")
        page.wait_for_timeout(100)
        self.assertEqual((self.sent("chat/s-1"), self.sent("chat/s-1/stop")), ([{"text": "Also\nNotion"}], [{}]))

    def test_a_refusal_keeps_the_text_and_brings_its_button(self):
        page = self.chat()
        SignIn.no(self, "Claude is asking something.", status=409, action={"id": "ui.open", "label": "Open", "style": "outline", "args": {"topic": "sessions"}})
        page.fill("textarea", "Go on")
        self.until(page, "!document.querySelector('.send').ariaDisabled")
        page.keyboard.press("Control+Enter")
        self.until(page, "document.querySelector('[role=alert]')")
        self.assertEqual(page.input_value("textarea"), "Go on")
        page.click("[role=alert] >> text=Open")
        self.until(page, "location.pathname === '/sessions'")
        self.wrong = [one for one in self.wrong if "409" not in one]

    def test_what_the_agent_asks_and_why_nobody_can_write(self):
        page = self.open("/sessions/asks", wait="document.querySelector('.asks')")
        text = page.locator(".chat").inner_text()
        self.assertTrue(all(one in text for one in ("racky pipeline plan customer-360", "Answer in Racky", "Answer the question first.")), text)
        self.assertEqual(page.evaluate("[document.querySelector('textarea').readOnly, document.querySelector('.send').ariaDisabled]"), [True, "true"])


class Sizes(Case):
    def test_nothing_runs_out_of_a_narrow_window(self):
        page = self.open("/")
        for path in ("/connections", "/sessions", "/sessions/s-1", "/computers", "/data", "/library", "/"):
            page.goto(self.home + path)
            self.until(page, "document.querySelector('main h1')")
            for size in ((1000, 700), (700, 900), (390, 800)):
                with self.subTest(path, size=size):
                    page.set_viewport_size({"width": size[0], "height": size[1]})
                    page.wait_for_timeout(150)
                    out = page.evaluate("""[document.documentElement.scrollWidth, ...[...document.querySelectorAll("main *")].filter((el) =>
                        el.getBoundingClientRect().right > innerWidth + 1 && !el.closest(".table-box, pre")).map((el) => el.className)]""")
                    self.assertEqual(out, [size[0]])

    def test_sheets_fit_a_small_window(self):
        page = Making.new(self, size=(390, 560))
        box = page.locator("[role=dialog]").bounding_box()
        self.assertTrue(box["x"] >= 0 and box["y"] >= 0 and box["x"] + box["width"] <= 390 and box["y"] + box["height"] <= 560, json.dumps(box))
        self.assertTrue(page.locator("text=Create").is_visible())

    def test_the_field_of_a_chat_is_always_in_sight(self):
        for size in ((1440, 600), (700, 900), (390, 700)):
            with self.subTest(size=size):
                page = self.open("/sessions/s-1", size=size, wait="document.querySelector('.writer')")
                box = page.locator(".writer").bounding_box()
                self.assertLessEqual(box["y"] + box["height"], size[1])
                self.assertGreater(page.locator(".chat .scroll").bounding_box()["height"], 120)
