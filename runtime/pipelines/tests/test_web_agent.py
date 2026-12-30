"""A coluna do agente num navegador de verdade: a conversa, o que ele pergunta, o que ele pede e o campo."""
from racky.control.server import Problem
from tests.test_web_panels import NASTY
from tests.web_case import WebCase, example

ORDERS, HOTELS, ACME = "agent/orders-sync", "agent/hotel-prices", "agent/customer-360"
FIELD = "document.querySelector('[data-agent-field]')"


class Agent(WebCase):
    def settle(self, page, id: str, count: int = 1) -> list[dict]:
        """Espera as ações com este id chegarem."""
        for _ in range(30):
            if len(self.asked(id)) >= count:
                break
            page.wait_for_timeout(50)
        page.wait_for_timeout(100)
        return [one["args"] for one in self.asked(id)]

    # O campo -----------------------------------------------------------------------------------------------------------------------
    def test_command_or_control_return_sends_and_return_is_a_line(self):
        page = self.open("/hotel-prices")
        page.locator("[data-agent-field]").click()
        low = page.evaluate(f"{FIELD}.offsetHeight")
        page.keyboard.type("First line")
        page.keyboard.press("Enter")
        page.keyboard.type("second line")
        self.assertEqual(self.examples.asked, [])
        self.until(page, f"{FIELD}.offsetHeight > {low}")
        page.keyboard.press("Meta+Enter")
        self.assertEqual(self.settle(page, "ask"), [{"text": "First line\nsecond line"}])
        self.until(page, f"{FIELD}.value === ''")
        page.keyboard.type("Another")
        page.keyboard.press("Control+Enter")
        self.assertEqual(self.settle(page, "ask", 2)[1], {"text": "Another"})
        page.keyboard.press("Meta+Enter")
        page.wait_for_timeout(200)
        self.assertEqual(len(self.asked("ask")), 2, "an empty message was sent")

    def test_a_message_that_did_not_go_stays_in_the_field(self):
        def no(path, body, who):
            raise Problem("Claude Code is not signed in.", 409)
        page = self.open("/hotel-prices")
        self.examples.post = no
        page.locator("[data-agent-field]").fill("Alert me")
        page.get_by_role("button", name="Send").click()
        self.until(page, "document.querySelector('.say[role=alert]')")
        self.assertEqual(page.locator("[data-agent-field]").input_value(), "Alert me")
        self.wrong.clear()       # o navegador também anota o 409
        del self.examples.post
        page.get_by_role("button", name="Send").click()
        self.until(page, f"{FIELD}.value === ''")
        self.assertEqual(page.locator(".say[role=alert]").count(), 0, "the old refusal stayed after it worked")

    def test_a_new_document_does_not_touch_what_is_being_typed(self):
        page = self.open("/hotel-prices")
        page.locator("[data-agent-field]").click()
        page.keyboard.type("Alert me if")
        page.keyboard.press("ArrowLeft")
        new = {"id": "new", "kind": "say", "title": None, "text": "One more thing.", "tone": "neutral", "mark": None}
        self.change(HOTELS, messages=[*self.document(HOTELS)["messages"], new])
        self.until(page, "document.querySelector('.messages').innerText.includes('One more thing.')")
        page.keyboard.type("!")
        self.assertEqual(page.locator("[data-agent-field]").input_value(), "Alert me i!f")
        page.get_by_role("link", name="customer-360").click()
        self.until(page, "document.querySelector('.building')")
        self.assertEqual(page.locator("[data-agent-field]").input_value(), "")
        page.go_back()
        self.until(page, f"{FIELD}?.value === 'Alert me i!f'")

    def test_a_button_can_write_in_the_field(self):
        page = self.open("/hotel-prices")
        page.evaluate("import('/assets/js/act.js').then((act) => act.act({id: 'ui.write', args: {text: 'Move it to '}}))")
        self.until(page, f"{FIELD}.value === 'Move it to ' && document.activeElement === {FIELD}")

    def test_the_field_closed_says_why(self):
        page = self.open("/hotel-prices")
        self.change(HOTELS, ask={"placeholder": "Ask for a change", "off": "Connect Claude Code first."})
        self.until(page, "document.querySelector('.asking').innerText.includes('Connect Claude Code first.')")
        self.assertEqual(page.locator("[data-agent-field]").count(), 0)

    def test_the_suggestion_is_one_click(self):
        page = self.open("/hotel-prices")
        page.get_by_role("button", name="Alert me if a price drops 20%").click()
        self.assertEqual(self.settle(page, "ask"), [{"text": "Alert me if a price drops 20%"}])

    # Perguntas e pedidos -----------------------------------------------------------------------------------------------------------
    def test_a_question_takes_an_option_or_the_own_words(self):
        page = self.open("/orders-sync")
        late, box = page.get_by_role("group", name="When is an order late?"), page.get_by_role("group", name="Which mailbox")
        self.assertIn("Claude's choice", late.get_by_role("button").first.inner_text())
        late.get_by_role("button", name="Not shipped after 2 days").click()
        box.get_by_role("textbox").fill("orders@acme.example, from the supplier")
        box.get_by_role("textbox").press("Meta+Enter")
        self.assertEqual(self.settle(page, "answer", 2), [{"question": "q-3", "text": "Not shipped after 2 days"},
                                                          {"question": "q-2", "text": "orders@acme.example, from the supplier"}])
        self.assertEqual(self.asked("ask"), [], "the answer went as a message")
        self.assertIn("acme.myshopify.com", page.locator(".answered").inner_text())

    def test_many_needs_show_three_and_count_the_rest(self):
        page = self.open("/customer-360")
        need = self.document(ACME)["needs"][0]
        self.change(ACME, needs=[need | {"id": f"n{i}", "text": f"App {i} needs you"} for i in range(5)])
        self.until(page, "document.querySelectorAll('.asks-you').length === 3")
        page.get_by_role("button", name="2 more").click()
        self.until(page, "document.querySelectorAll('.asks-you').length === 5")
        page.locator(".asks-you", has_text="App 4").get_by_role("button", name="Sign in").click()
        self.until(page, "document.querySelector('.sheet')")

    def test_what_the_agent_says_is_drawn_as_in_the_conversation(self):
        page = self.open("/hotel-prices")
        text = "It reads **1,291** rooms.\n\n- Praia Norte\n- <b>Lagoa</b> Inn"
        self.change(HOTELS, messages=[{"id": "m", "kind": "say", "title": None, "text": text, "tone": "neutral", "mark": None}])
        self.until(page, "document.querySelector('.says-it li')")
        self.assertEqual([one for one in page.locator(".says-it").inner_text().split("\n") if one], ["It reads 1,291 rooms.", "Praia Norte", "<b>Lagoa</b> Inn"])

    def test_an_app_without_a_logo_keeps_its_letters_small(self):
        page = self.open("/customer-360")
        self.change(ACME, needs=[self.document(ACME)["needs"][0] | {"mark": {"letters": "NB"}, "text": "Northwind Bikes needs you"}])
        self.until(page, "document.querySelector('.asks-you .letters')")
        box = page.locator(".asks-you .letters").bounding_box()
        self.assertEqual(box["width"], box["height"])

    def test_what_is_being_built_opens_its_box(self):
        page = self.open("/customer-360")
        page.get_by_role("button", name="Mixpanel").last.click()
        self.until(page, "document.querySelector('.panel > .body.of-build')")
        self.assertEqual(page.locator(".tabs .subject").inner_text(), "Mixpanel")

    def test_automatic_fixes_ask_first_and_wait_for_the_mac(self):
        page = self.open("/hotel-prices")
        flip = page.get_by_role("switch", name="Apply fixes without asking")
        flip.click()
        ask = page.get_by_role("alertdialog")
        self.assertIn(example("hotel-prices.agent.review")["auto_fix"]["ask"], ask.inner_text())
        ask.get_by_role("button", name="Cancel").click()
        page.wait_for_timeout(200)
        self.assertEqual(self.asked("auto_fix"), [])
        flip.click()
        page.get_by_role("alertdialog").get_by_role("button", name="Apply fixes without asking").click()
        self.assertEqual(self.settle(page, "auto_fix"), [{"on": True}])
        self.assertEqual(flip.get_attribute("aria-checked"), "false", "it looked on before the service said so")
        self.change(HOTELS, auto_fix=self.document(HOTELS)["auto_fix"] | {"on": True})
        self.until(page, "document.querySelector('.asking [role=switch]').getAttribute('aria-checked') === 'true'")
        flip.click()
        self.assertEqual(self.settle(page, "auto_fix", 2)[1], {"on": False})

    # A conversa --------------------------------------------------------------------------------------------------------------------
    def test_a_message_being_read_stays_and_the_end_is_followed(self):
        page = self.open("/hotel-prices")
        some = [{"id": f"m{i}", "kind": "fact", "title": f"Fact {i}", "text": "What happened, in a few words.", "tone": "ai", "mark": None} for i in range(60)]
        self.change(HOTELS, messages=some[:40])
        end = "(() => { const el = document.querySelector('.messages'); return el.scrollHeight - el.clientHeight - el.scrollTop < 5 })()"
        self.until(page, f"document.querySelectorAll('.fact').length === 40 && {end}")
        self.change(HOTELS, messages=some[:45])
        self.until(page, f"document.querySelectorAll('.fact').length === 45 && {end}")
        page.evaluate("document.querySelector('.messages').scrollTop = 900")
        page.wait_for_timeout(100)
        self.change(HOTELS, messages=some[:50])
        self.until(page, "document.querySelectorAll('.fact').length === 50")
        self.assertEqual(page.evaluate("document.querySelector('.messages').scrollTop"), 900)

    def test_watch_it_being_built_tells_its_own_story(self):
        page = self.open("/customer-360")
        said = page.locator(".messages").inner_text()
        page.get_by_role("button", name="Watch it being built").click()
        first = example("customer-360.build")["frames"][0]["message"]["text"]
        self.until(page, f"document.querySelectorAll('.messages > *').length === 1 && document.querySelector('.messages').innerText === {first!r}")
        self.assertFalse(page.locator(".building").count() or page.locator(".asks-you").count(), "what waits now is shown as part of the past")
        page.get_by_role("link", name="hotel-prices").click()
        page.go_back()
        self.until(page, "document.querySelector('.building')")
        self.assertEqual(page.locator(".messages").inner_text(), said)

    def test_text_from_outside_is_only_text(self):
        page, doc = self.open("/orders-sync"), self.document(ORDERS)
        self.change(ORDERS, messages=[one | {"text": NASTY, "title": NASTY} for one in doc["messages"]], suggestion={"text": NASTY, "mark": None},
                    questions=[one | {"text": NASTY, "options": [NASTY]} for one in doc["questions"]], agent=doc["agent"] | {"title": NASTY})
        self.until(page, "document.querySelector('.talk h2').textContent.includes('onerror')")
        self.assertEqual(page.evaluate("[document.querySelectorAll('.agent [onerror], .agent b').length, window.owned ?? null]"), [0, None])
