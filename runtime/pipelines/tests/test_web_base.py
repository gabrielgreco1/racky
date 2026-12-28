"""A página: sessão, endereços, moldura, canvas, pulso, teclado e o que fica por cima. Tudo num navegador de verdade, sobre os documentos de exemplo."""
import re
import threading

from fixtures.serve import WEB
from tests.web_case import WebCase, example

STEPS, WHERE, LIVE = "pipeline/hotel-prices/steps", "pipeline/hotel-prices/where", "pipeline/customer-360/steps"
HEALTHY = {"home": "home.web", STEPS: "hotel-prices.healthy"}

# Anota cada mudança no DOM: em qual caixa (ou outro lugar com nome) ela caiu.
WATCH = """() => {
  window.changes = [];
  new MutationObserver((all) => all.forEach(({target, type, attributeName}) => {
    const el = target.nodeType === 1 ? target : target.parentElement;
    changes.push([el.closest("[data-node]")?.dataset.node ?? el.closest(".pulses, .strip, .side, .panel, .agent, .head")?.classList[0] ?? el.className, type,
        attributeName ?? ""]);
  })).observe(document.getElementById("page"), {subtree: true, childList: true, attributes: true, characterData: true});
}"""


class Pictures(WebCase):
    """Pixel por pixel contra as imagens aprovadas. Fora ficam os logos (os oficiais) e a tabela "O que muda de propósito"."""

    def close(self, page, picture, area, most, skip=()):
        found = self.unlike(page, picture, area, skip)
        self.assertLess(len(found), most, f"{picture}: {found[:20]}")

    def test_web(self):
        self.close(self.open("/hotel-prices", show=HEALTHY), "Web", (0, 44, 1099, 610), 120)

    def test_main(self):
        page = self.open("/hotel-prices")
        self.close(page, "Main", (0, 44, 1099, 607), 220)

    def test_apps(self):
        page = self.open("/customer-360", show={"home": "home.apps"})
        self.close(page, "Apps", (228, 44, 1099, 624), 220, [".choices", ".badge", ".client", "[data-node=clean]", "[data-node='service:sites']"])

    def test_cloud(self):
        page = self.open("/hotel-prices/where", show={"home": "home.web"})
        self.close(page, "Cloud", (0, 44, 1099, 607), 300, ["[aria-label=Place]", ".lane:nth-child(2) .lane-name"])


class Safe(WebCase):
    def test_files_have_no_way_in(self):
        """Nada de HTML vindo de texto, de código vindo de texto, de lugar para guardar além da aba, nem endereço de fora."""
        for file in [WEB / "index.html", *sorted((WEB / "js").glob("*.js")), *sorted((WEB / "css").glob("*.css"))]:
            text = file.read_text("utf-8")
            for bad in (r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|DOMParser|setHTMLUnsafe", r"\beval\(|new Function|import\(",
                r"localStorage|indexedDB|document\.cookie|serviceWorker|caches\.",
                        r"""(src|href|url)\s*[=(]\s*["']?(https?:)?//""", r"<[^>]+ style="):
                self.assertIsNone(re.search(bad, text), f"{file.name}: {bad}")
        self.assertNotRegex((WEB / "index.html").read_text("utf-8"), r"<script(?![^>]+src=)|<style")

    def test_text_from_outside_is_only_text(self):
        doc, bad = example("hotel-prices.review"), "<img src=x onerror=alert(1)>"
        page = self.open("/hotel-prices")
        doc["canvas"]["nodes"][1] |= {"title": bad, "text": bad}
        self.send(STEPS, doc)
        self.until(page, "document.querySelector('[data-node=hotels] .name').textContent.startsWith('<img')")
        self.assertEqual(page.locator("img[src=x]").count(), 0)

    def test_what_a_newer_service_sends_does_not_break_this_page(self):
        doc = example("hotel-prices.review")
        doc["badge"]["tone"], doc["later"] = "constructor", {"a": 1}
        doc["actions"].append({"id": "ui.constructor", "label": "Later", "style": "plain"})
        doc["canvas"]["nodes"][1]["body"] = [{"type": "constructor"}, {"type": "later"}]
        doc["canvas"]["nodes"].append({"id": "later", "shape": "constructor", "x": 0, "y": 0, "w": 9, "h": 9, "state": "ok"})
        page = self.open("/hotel-prices")
        self.send(STEPS, doc)
        self.until(page, "document.querySelector('.badge')?.classList.contains('t-neutral')")
        self.assertEqual(page.get_by_text("Later").count(), 0)
        self.assertEqual(page.locator("[data-node=later]").count(), 0)

    def test_session(self):
        page = self.open("/hotel-prices")
        self.assertNotIn("code", page.url)
        self.assertEqual(page.evaluate("[localStorage.length, document.cookie, Object.keys(sessionStorage).join()]"), [0, "", "racky.session"])
        page.reload()
        self.until(page, "document.querySelector('[data-node=hotels]')")

    def test_without_a_session(self):
        page = self.open("/hotel-prices", code=False, wait="document.querySelector('.locked')")
        self.assertEqual(page.locator("h1").inner_text(), "Open this page from Racky")

    def test_a_session_that_ends(self):
        page = self.open("/hotel-prices")
        page.evaluate("sessionStorage.setItem('racky.session', 'old')")
        page.click("text=Run now")
        self.until(page, "document.querySelector('.locked')")
        self.assertIsNone(page.evaluate("sessionStorage.getItem('racky.session')"))
        self.wrong = [line for line in self.wrong if "401" not in line]        # o Chromium anota toda resposta 401

    def test_logo_of_a_private_app(self):
        """O logo de um `@` só vem com a chave, nunca com ela no endereço, e é solto quando sai da tela."""
        page, asked = self.open("/"), []
        page.on("request", lambda one: asked.append((one.url, one.headers.get("authorization",
            ""))) if "/logos/@" in one.url or "/logos/%40" in one.url else None)
        page.evaluate("() => { window.freed = []; const free = URL.revokeObjectURL; URL.revokeObjectURL = (url) => { freed.push(url); free(url); }; }")
        page.click(".side >> text=hotel-prices >> nth=1")
        self.until(page, "document.querySelector('[data-node=hotels] .logo')?.src.startsWith('blob:')")
        url = page.locator("[data-node=hotels] .logo").get_attribute("src")
        self.assertTrue(asked and all(key.startswith("Bearer ") and "key" not in where and "Bearer" not in where for where, key in asked), asked)
        page.click("nav >> text=Library")
        self.until(page, f"freed.includes('{url}')")


class Addresses(WebCase):
    def test_each_address_opens_alone(self):
        for path, shown in (("/", "Pipelines"), ("/hotel-prices", "hotel-prices"), ("/hotel-prices/where", "hotel-prices"), ("/connections", "Connections"),
            ("/sessions", "Sessions"),
                            ("/computers", "Computers"), ("/data", "Data"), ("/library", "Library")):
            with self.subTest(path):
                page = self.open(path, wait="document.querySelector('main h1')")
                self.assertEqual((page.locator("main h1").inner_text(), page.evaluate("location.pathname")), (shown, path))
                page.context.close()

    def test_back_and_forward(self):
        page = self.open("/")
        page.click("main >> text=hotel-prices")
        self.until(page, "document.querySelector('.stage.steps')")
        page.click("text=Where it runs")
        self.until(page, "document.querySelector('.stage.where')")
        page.click("nav >> text=Pipelines >> nth=0")
        self.until(page, "document.querySelector('.list')")
        page.go_back()
        self.until(page, "document.querySelector('.stage.where')")
        page.go_back()
        self.until(page, "document.querySelector('.stage.steps')")
        page.go_forward()
        self.until(page, "document.querySelector('.stage.where')")
        self.assertEqual(page.title(), "hotel-prices, Racky")

    def test_a_button_of_another_pipeline_acts_on_that_one(self):
        page = self.open("/customer-360")
        page.click("text=Review")
        self.until(page, "location.pathname === '/hotel-prices' && document.querySelector('[data-node=hotels][aria-pressed=true]')")
        page.click(".side >> text=customer-360", button="right")
        page.click("[role=menuitem] >> text=Settings")
        self.until(page, "location.pathname === '/customer-360'")

    def test_a_pipeline_that_is_removed(self):
        page = self.open("/hotel-prices")
        self.until(page, "document.querySelector('[data-node=hotels]')")
        self.change("home", pipelines=[one for one in example("home")["pipelines"] if one["name"] != "hotel-prices"])
        self.until(page, "location.pathname === '/' && document.querySelector('.list')")

    def test_an_address_of_nothing(self):
        for path, end in (("/no-such-pipeline", "/"), ("/sessions/no-such", "/sessions")):
            self.examples.document = lambda topic, query, who, real=self.examples.document: None if "no-such" in topic else real(topic, query, who)
            page = self.open(path, wait=f"location.pathname === '{end}'")
            page.context.close()


class Drawing(WebCase):
    def test_a_document_repaints_only_what_changed(self):
        """O serviço manda até 4 por segundo: só a caixa diferente é tocada."""
        page = self.open("/hotel-prices")
        self.until(page, "document.querySelector('[data-node=archive]')")
        page.wait_for_timeout(300)
        page.evaluate(WATCH)
        for n in range(8):
            doc = example("hotel-prices.review")
            doc["canvas"]["nodes"][3]["foot"]["text"] = f"Cleaning {n} rows"
            self.send(STEPS, doc)
            self.until(page, f"document.querySelector('[data-node=clean-prices] .foot').textContent === 'Cleaning {n} rows'")
        self.assertEqual(page.evaluate("changes"), [["clean-prices", "attributes", "aria-label"], ["clean-prices", "characterData", ""]] * 8)

    def test_the_same_document_again_touches_nothing(self):
        page = self.open("/acme-everything")
        self.until(page, "document.querySelectorAll('.tile').length === 35")
        page.wait_for_timeout(300)
        page.evaluate(WATCH)
        self.change("pipeline/acme-everything/steps")
        page.wait_for_timeout(300)
        self.assertEqual(page.evaluate("changes"), [])

    def test_the_layer_keeps_elements_focus_and_typing(self):
        page = self.open("/library")
        self.assertEqual(page.evaluate("""async () => {
          const {h, mount, part} = await import("/assets/js/view.js"), root = document.body.appendChild(document.createElement("div"));
          let list = ["a", "b", "c"], drawn = 0;
          const Row = (id) => (drawn++, h("input", {key: id, id, value: ""})),
              draw = mount(root, () => h("div", null, list.map((id) => ({...part(Row, id), key: id}))));
          draw();
          const b = root.querySelector("#b");
          b.focus();
          b.value = "typed";
          list = ["c", "b", "d", "a"];
          draw();
          const now = [...root.querySelectorAll("input")].map((el) => el.id).join("");
          return [now, root.querySelector("#b") === b, b.value, document.activeElement === b, drawn];
        }"""), ["cbda", True, "typed", True, 4])

    def test_a_wire_follows_its_boxes(self):
        """As contas de `curve` em 05-telas.md."""
        page = self.open("/hotel-prices")
        self.assertEqual(page.evaluate("""async () => {
          const {Wires} = await import("/assets/js/wires.js"), boxes = new Map([["a", {x: 0, y: 0, w: 100, h: 40}], ["b", {x: 200, y: 100, w: 50, h: 20}]]);
          return ["side", "down"].map((curve) => Wires([{id: "w", from: "a", to: "b", path: null, curve, style: "solid", tone: "dim"}], boxes,
              "steps")[1].children[0].props.d);
        }"""), ["M100 20 C150 20 150 110 200 110", "M50 40 C50 70 225 70 225 100"])

    def test_every_state_and_shape_draws(self):
        page = self.open("/hotel-prices")
        doc = example("hotel-prices.review")
        for state in ("idle", "waiting", "running", "ok", "failed", "fixing", "needs_you", "building", "new", "paused"):
            doc["canvas"]["nodes"][3]["state"] = state
            self.send(STEPS, doc)
            self.until(page, f"document.querySelector('[data-node=clean-prices]').classList.contains('is-{state}')")
        self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('[data-node=hotels]')).borderTopColor"), "rgb(138, 180, 255)")

    def test_zoom_and_fit(self):
        page = self.open("/hotel-prices")
        page.mouse.move(700, 400)
        page.keyboard.down("Control")
        page.mouse.wheel(0, -200)
        page.keyboard.up("Control")
        self.until(page, "Number(document.querySelector('.drawing').dataset.scale) > 2")
        self.assertTrue(page.evaluate("(() => { const el = document.querySelector('.stage'); "
                                      "return el.scrollWidth > el.clientWidth && document.documentElement.scrollWidth <= innerWidth; })()"))
        page.click("[aria-label=Fit]")
        self.until(page, "Number(document.querySelector('.drawing').dataset.scale) < 1.1")

    def test_watch_it_being_built(self):
        page = self.open("/customer-360")
        page.click("text=Watch it being built")
        self.until(page, "document.querySelector('.tile.is-building[style*=\"--turn\"]')")


class Live(WebCase):
    PULSE = {"source": "shopify", "at": "14:02:11", "text": "Order of R$ 80.00", "count": "1,286 events today", "tone": "good"}

    def live(self, **more):
        page = self.open("/customer-360", **more)
        self.until(page, "document.querySelector('[data-node=slack]')")
        page.wait_for_timeout(500)
        return page

    def test_nothing_moves_without_an_event(self):
        page = self.live()
        self.assertEqual(page.evaluate("document.getAnimations().length"), 0)

    def test_a_pulse_runs_the_wires(self):
        page = self.live()
        page.evaluate(WATCH)
        self.examples.hub.pulse("pulse/customer-360", self.PULSE)
        self.until(page, "document.querySelector('.pulses path')")
        self.until(page, "document.querySelector('.strip').textContent.includes('R$ 80.00') && document.querySelector('.strip').textContent.includes('1,286')")
        self.until(page, "document.querySelector('[data-node=slack]').getAnimations().length")
        self.until(page, "!document.querySelector('.pulses path') && !document.getAnimations().length")
        self.assertEqual({where for where, *_ in page.evaluate("changes")}, {"pulses", "strip"})

    def test_less_motion_only_lights(self):
        page = self.live(reduced_motion="reduce")
        page.evaluate(WATCH)
        self.examples.hub.pulse("pulse/customer-360", self.PULSE)
        self.until(page, "document.querySelector('[data-node=clean]').getAnimations().length")
        self.assertNotIn("pulses", {where for where, *_ in page.evaluate("changes")})

    def test_holding_the_view_stops_only_the_view(self):
        page = self.live()
        page.click("[aria-label^='Pause'], .strip .do")
        self.examples.hub.pulse("pulse/customer-360", self.PULSE)
        page.wait_for_timeout(300)
        self.assertEqual((page.locator(".pulses path").count(), "R$ 80.00" in page.locator(".strip").inner_text(), self.examples.asked), (0, False, []))
        page.click("[aria-label=Resume]")
        self.examples.hub.pulse("pulse/customer-360", self.PULSE)
        self.until(page, "document.querySelector('.pulses path')")


class Service(WebCase):
    def test_the_service_falls_and_comes_back(self):
        page = self.open("/hotel-prices")
        self.until(page, "document.querySelector('[data-node=hotels]')")
        page.route("**/api/stream*", lambda route: route.abort())
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")      # a aba voltou: refaz as ligações
        self.until(page, "document.querySelector('.notice')?.textContent === 'Racky stopped answering. Trying again.'")
        self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('.hold')).opacity"), "0.5")
        self.assertEqual(page.locator("[data-node=hotels]").count(), 1)
        page.unroute("**/api/stream*")
        self.until(page, "!document.querySelector('.notice')")
        self.wrong = [line for line in self.wrong if "ERR_FAILED" not in line]

    def test_windows_side_by_side_do_not_block_each_other(self):
        """O navegador abre 6 ligações por endereço, somando as janelas. Todas visíveis, a última ainda abre, e um clique nela ainda sai."""
        page = self.open("/hotel-prices")
        for _ in range(4):
            page = page.context.new_page()
            page.set_default_timeout(8000)
            page.goto(f"{self.home}/hotel-prices#code={self.server.gate.code()}")
            self.until(page, "document.querySelector('.panel > .body:not([inert])')?.textContent && document.querySelector('.messages')")
        page.locator("[data-agent-field]").fill("Every order")
        page.get_by_role("button", name="Send").click()
        self.until(page, "document.querySelector('[data-agent-field]').value === ''")
        self.assertEqual(len(self.asked("ask")), 1)

    def test_waits_between_tries(self):
        """1, 2, 4, 8 e 15 segundos, com o relógio do navegador na mão do teste."""
        page = self.open("/", code=False, wait="document.querySelector('.locked')")      # sem sessão a página não abre ligação nenhuma: só a do teste
        page.evaluate("() => { window.waits = []; const real = setTimeout; "
                      "window.setTimeout = (run, ms, ...rest) => real(run, ms >= 1000 && ms <= 15000 ? (waits.push(ms), 0) : ms, ...rest); }")
        page.route("**/api/stream*", lambda route: route.abort())
        page.evaluate("import('/assets/js/net.js').then(({follow}) => follow('test', ['home']))")
        self.until(page, "waits.length >= 7")
        self.assertEqual(page.evaluate("waits.slice(0, 7)"), [1000, 2000, 4000, 8000, 15000, 15000, 15000])
        page.evaluate("import('/assets/js/net.js').then(({follow}) => follow('test', []))")
        page.context.close()
        self.wrong = [line for line in self.wrong if "ERR_FAILED" not in line]

    def test_a_document_that_is_late(self):
        ready, real = threading.Event(), self.examples.document
        self.addCleanup(ready.set)
        self.examples.document = lambda topic, query, who: (ready.wait(20) if topic == STEPS else None, real(topic, query, who))[1]
        page = self.open("/hotel-prices", wait="document.querySelector('.opening')")
        self.assertEqual((page.locator(".opening").inner_text(), page.locator(".node").count()), ("Opening hotel-prices", 0))
        ready.set()
        self.until(page, "document.querySelector('[data-node=hotels]') && !document.querySelector('.opening')")

    def test_a_no_stays_until_it_is_closed(self):
        page = self.open("/hotel-prices")
        doc = example("hotel-prices.review")
        doc["actions"] = [{"id": "pause", "label": "Try", "style": "outline", "args": {"fail": True}}]
        self.send(STEPS, doc)
        page.click("text=Try")
        self.until(page, "document.querySelector('.say[role=alert]')?.textContent === 'The cloud did not answer. Try again in a minute.'")
        page.click(".say [aria-label=Close]")
        self.until(page, "!document.querySelector('.say')")
        self.wrong = [line for line in self.wrong if "502" not in line]


class Dragging(WebCase):
    def drag(self, page, node, dx, dy, before_drop=lambda: None):
        box = page.locator(f"[data-node={node}]").bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + dx / 2, y + dy / 2, steps=4)
        page.mouse.move(x + dx, y + dy, steps=4)
        before_drop()
        page.mouse.up()

    def test_a_step_goes_to_another_place(self):
        page = self.open("/hotel-prices/where")
        self.until(page, "document.querySelector('[data-node=clean-prices]')")
        wire = page.locator(".wires path").nth(2).get_attribute("d")

        def held():
            self.until(page, "document.querySelector('.lane.hot .name').textContent === 'Fargate' && document.querySelector('.lane-empty').textContent")
            self.assertIn("Drop it here", page.locator(".lane.hot").inner_text())
            self.assertNotEqual([path.get_attribute("d") for path in page.locator(".wires path").all()].count(wire), 2)
        self.drag(page, "clean-prices", 0, 100, held)
        self.until(page, "document.querySelector('[data-node=clean-prices]').style.top === '280px'")
        self.assertEqual([(one["path"], one["args"]) for one in self.asked("place.step")],
            [("pipelines/hotel-prices/actions", {"node": "clean-prices", "runs": "job", "why": ""})])

    def test_dropped_where_it_cannot_run_it_goes_back(self):
        page = self.open("/hotel-prices/where")
        self.until(page, "document.querySelector('[data-node=clean-prices]')")
        at = page.locator("[data-node=clean-prices]").get_attribute("style")
        self.drag(page, "clean-prices", 0, -170)
        self.until(page, f"document.querySelector('[data-node=clean-prices]').getAttribute('style') === {at!r}")
        self.assertEqual(self.asked("place.step"), [])

    def test_refused_it_goes_back(self):
        page = self.open("/hotel-prices/where")
        self.until(page, "document.querySelector('[data-node=clean-prices]')")
        page.route("**/actions", lambda route: route.fulfill(status=409, json={"error": {"text": "This step needs a browser."}}))
        at = page.locator("[data-node=clean-prices]").get_attribute("style")
        self.drag(page, "clean-prices", 0, 100)
        self.until(page, "document.querySelector('.say')?.textContent === 'This step needs a browser.'")
        self.assertEqual(page.locator("[data-node=clean-prices]").get_attribute("style"), at)
        self.wrong = [line for line in self.wrong if "409" not in line]


class Hands(WebCase):
    """Teclado, menus, confirmações e folhas."""

    def focus(self, page):
        return page.evaluate("document.activeElement.dataset.node ?? document.activeElement.getAttribute('aria-label') ?? document.activeElement.textContent")

    def test_tab_goes_through_the_page_in_order(self):
        page, seen = self.open("/hotel-prices"), []
        self.until(page, "document.querySelector('[data-node=hotels]')")
        for _ in range(40):
            page.keyboard.press("Tab")
            seen.append(self.focus(page))
            if seen[-1] == "hotels":
                break
        self.assertEqual(seen[:2], ["Pipelines, 1 waiting for you", "Sessions"])
        self.assertEqual(seen[-7:], ["hotel-prices", "Steps", "Where it runs", "Run now", seen[-3], "Replay run 213", "hotels"])
        self.assertIn("213", seen[-3])

    def test_arrows_go_to_the_nearest_box(self):
        page = self.open("/hotel-prices")
        page.focus("[data-node=hotels]")
        walked = []
        for key in ("ArrowRight", "ArrowRight", "ArrowDown", "ArrowDown", "ArrowLeft", "ArrowLeft", "ArrowLeft"):
            page.keyboard.press(key)
            walked.append(self.focus(page))
        self.assertEqual(walked, ["clean-prices", "postgres", "archive", "add", "prices-look-right", "exchange-rates", "start"])
        self.assertEqual(page.locator(".stage [tabindex='0']").count(), 1)

    def test_enter_opens_the_panel_and_escape_comes_back(self):
        page = self.open("/hotel-prices")
        page.focus("[data-node=postgres]")
        page.keyboard.press("Enter")
        self.until(page, "document.activeElement.classList.contains('panel') && document.querySelector('[data-node=postgres][aria-pressed=true]')")
        page.keyboard.press("Escape")
        self.assertEqual(self.focus(page), "postgres")
        page.keyboard.press("Escape")
        self.until(page, "!document.querySelector('.node[aria-pressed=true]')")

    def test_the_bars_are_one_stop(self):
        page, asked = self.open("/hotel-prices"), []
        page.on("request", lambda one: asked.append(one.url))
        page.focus(".strip .bar[tabindex='0']")
        last = self.focus(page)
        page.keyboard.press("ArrowLeft")
        self.assertNotEqual(self.focus(page), last)
        page.keyboard.press("Enter")
        page.wait_for_timeout(200)
        self.assertIn("/hotels/logs?run=", asked[-1])

    def test_menu_and_confirmation(self):
        page = self.open("/hotel-prices")
        page.focus(".head .title")
        page.keyboard.press("Enter")
        self.until(page, "document.activeElement.textContent === 'Pause'")
        self.assertEqual([item.inner_text() for item in page.get_by_role("menuitem").all()], ["Pause", "Versions", "Settings", "Remove from AWS"])
        page.keyboard.press("ArrowUp")
        self.assertEqual(self.focus(page), "Remove from AWS")
        page.keyboard.press("Home")
        page.keyboard.press("Enter")
        self.until(page, "document.querySelector('[role=alertdialog]')?.contains(document.activeElement)")
        self.assertEqual(self.focus(page), "Cancel")
        page.keyboard.press("Enter")
        self.until(page, "!document.querySelector('[role=alertdialog]')")
        self.assertEqual((self.focus(page), self.asked("pause")), ("hotel-prices", []))
        page.click(".head .title")
        page.click("[role=menuitem] >> text=Pause")
        page.click("[role=alertdialog] >> text=Pause >> nth=-1")
        self.until(page, "document.querySelector('.badge').textContent === 'Paused'")
        self.assertEqual(len(self.asked("pause")), 1)

    def test_a_sheet_holds_the_focus(self):
        page = self.open("/hotel-prices")
        page.focus("[data-node=add]")
        page.keyboard.press("Enter")
        self.until(page, "document.querySelector('[role=dialog] h2')?.textContent === 'Add a step'")
        for _ in range(12):
            page.keyboard.press("Tab")
            self.assertTrue(page.evaluate("document.activeElement === document.body || !!document.activeElement.closest('[role=dialog]')"), self.focus(page))
        page.keyboard.press("Escape")
        self.until(page, "!document.querySelector('[role=dialog]')")
        self.assertEqual(self.focus(page), "add")


class Sizes(WebCase):
    def test_narrow(self):
        page = self.open("/hotel-prices", size=(1200, 800))
        self.assertEqual(page.evaluate("[...document.querySelectorAll('.side, .agent')].map((el) => el.offsetWidth)"), [58, 310])
        self.assertTrue(page.locator(".waiting-dot").is_visible())
        page.click("nav.side a >> nth=0")
        self.until(page, "document.querySelector('.rail')?.offsetWidth === 228")
        page.click(".rail >> text=customer-360")
        self.until(page, "location.pathname === '/customer-360' && !document.querySelector('.rail')")

    def test_a_cut_text_is_whole_under_the_mouse(self):
        page = self.open("/customer-360/where")
        name = page.locator("[data-node] .name", has_text="APIs and databases")
        name.hover()
        self.assertEqual(name.get_attribute("title"), "APIs and databases")

    def test_stacked(self):
        page = self.open("/hotel-prices", size=(700, 900))
        tops = page.evaluate("['.needs', '.head', '.hold', '.panel', '.agent'].map((one) => document.querySelector(one).getBoundingClientRect().top)")
        self.assertEqual((tops, page.evaluate("[document.querySelector('.hold').offsetHeight, document.documentElement.scrollWidth]")),
            (sorted(tops), [360, 700]))

    def test_what_was_fixed_with_the_mac_closed_opens_and_goes_back(self):
        page = self.open("/", show={"home": "home.late"})
        row = page.locator(".need", has_text="Fixed while your Mac was closed")
        words, see, back = (one.bounding_box() for one in (row.locator(".small"), row.get_by_role("button", name="See"), row.get_by_role("button", name="Go back")))
        self.assertGreaterEqual(min(see["y"], back["y"]), words["y"] + words["height"], "the sentence keeps the whole line")
        self.assertEqual(page.evaluate("[...document.querySelectorAll('.need .small')].filter((one) => one.scrollWidth > one.clientWidth).length"), 0)
        row.get_by_role("button", name="Go back").click()
        page.get_by_text("Go back to version 1? It goes live right away.").wait_for()
        self.assertEqual(self.asked("rollback"), [])
        page.get_by_role("alertdialog").get_by_role("button", name="Go back").click()
        for _ in range(40):
            if self.asked("rollback"):
                break
            page.wait_for_timeout(50)
        [asked] = self.asked("rollback")
        self.assertIn("supplier-catalog", asked["path"])
        self.assertEqual(asked["args"], {"version": 1})

    def test_every_place_to_run_is_within_reach_on_a_phone(self):
        page = self.open("/hotel-prices/where", size=(390, 844))
        self.assertEqual(page.evaluate("[document.querySelectorAll('.head .choices button').length, [...document.querySelectorAll('.head button')].filter((el) => el.getBoundingClientRect().right > innerWidth).length]"), [6, 0])

    def test_the_head_grows_when_its_buttons_do_not_fit(self):
        """1280 por 720 com um nome comprido: "Watch it being built" desce para outra linha e ficava por cima da faixa."""
        page = self.open("/customer-360", size=(1280, 720))
        self.change("pipeline/customer-360/steps", client={"name": "Acme Outdoor Store", "letter": "A", "color": "#5b5bd6"})
        self.until(page, "document.querySelector('.head').textContent.includes('Outdoor')")
        self.assertGreaterEqual(page.evaluate("""(() => { const head = document.querySelector('.head').getBoundingClientRect();
            return head.bottom - Math.max(...[...document.querySelectorAll('.head button')].map((el) => el.getBoundingClientRect().bottom)); })()"""), 11)

    def test_low_window_keeps_the_panel_closed(self):
        page = self.open("/hotel-prices", size=(1440, 640))
        self.until(page, "document.querySelector('[data-node=hotels]')")
        self.assertFalse(page.locator(".panel .body").is_visible())
        canvas = page.locator(".hold").bounding_box()
        page.focus("[data-node=hotels]")
        page.keyboard.press("Enter")
        self.until(page, "document.querySelector('.panel .body').offsetHeight === 246")
        self.assertEqual(page.locator(".hold").bounding_box(), canvas)
        page.keyboard.press("Escape")
        self.until(page, "!document.querySelector('.panel .body').offsetHeight")
