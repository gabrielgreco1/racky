"""Servidor de controle do runtime: autenticação, roteamento, lock de escrita, ingestão ao egress e contrato de erros.
Sem Chromium: o navegador é um dublê. O comportamento com o Chromium real é coberto pelo teste vivo (CoreTests/LiveComputerTests)."""
import asyncio
import os
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from racky_runtime import API_VERSION  # noqa: E402
from racky_runtime.browser import OpError  # noqa: E402
from racky_runtime.ingest import Ingestor, post_json  # noqa: E402
from racky_runtime.server import OPS, READS, RuntimeServer  # noqa: E402
from racky_runtime.ulid import new_ulid  # noqa: E402

TOKEN = "runtime-token-0123456789abcdef"


class FakeBrowser:
    ready = True
    suspended = None
    resumed = None

    def __init__(self):
        self.write_lock = asyncio.Lock()
        self.calls = []
        self.concurrent_writes = 0
        self.max_concurrent_writes = 0
        self.blockers = []
        self.marked_human = 0

    def mark_human(self):
        self.marked_human += 1

    def idle_blockers(self):
        return list(self.blockers)

    async def restore(self, skip_active=False):
        self.calls.append(("restore", skip_active))
        if self.suspended is not None:
            self.suspended = None
            self.resumed = {"reason": "idle", "note": "reloaded"}

    async def open(self, a):
        self.concurrent_writes += 1
        self.max_concurrent_writes = max(self.max_concurrent_writes, self.concurrent_writes)
        await asyncio.sleep(0.15)
        self.concurrent_writes -= 1
        self.calls.append(("open", a))
        return {"url": a["url"], "status": 200}

    async def read(self, a):
        self.calls.append(("read", a))
        return {"content": "text"}

    async def click(self, a):
        raise OpError("timeout", "selector not found", 408)

    async def type(self, a):
        raise ValueError("boom: secret detail\nsecond line")

    async def tabs(self, a):
        return {"tabs": [a.get("action")]}

    async def cookies(self, a):
        return {"cookies": [a.get("action")]}

    async def status(self, a):
        return {"ready": True}

    async def screenshot(self, a):
        return {"png_b64": ""}

    async def eval(self, a):
        return {"result_json": "1"}


class FakeDisplay:
    mode = "headless"
    xvfb_starts = 0
    vnc_starts = 0

    async def start_xvfb(self):
        self.xvfb_starts += 1

    async def ensure_vnc(self):
        self.vnc_starts += 1

    async def set_mode(self, display):
        if display not in ("headless", "desktop"):
            raise OpError("invalid_argument", "display must be headless or desktop")
        self.mode = display
        return {"display": display, "reloaded": False}


async def call(port, method, path, token=TOKEN, payload=None, raw=None):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    body = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else b"")
    auth = f"Authorization: Bearer {token}\r\n" if token else ""
    w.write(f"{method} {path} HTTP/1.1\r\nHost: x\r\n{auth}Content-Length: {len(body)}\r\n\r\n".encode() + body)
    await w.drain()
    data = await asyncio.wait_for(r.read(), 10)
    w.close()
    head, _, rest = data.partition(b"\r\n\r\n")
    return int(head.split()[1]), head, json.loads(rest) if rest else None


class ServerTests(unittest.TestCase):
    def run_server(self, fn, token=TOKEN):
        async def body():
            browser, display = FakeBrowser(), FakeDisplay()
            server = RuntimeServer(browser, token, display)
            listener = await asyncio.start_server(server.handle, "127.0.0.1", 0)
            try:
                await fn(listener.sockets[0].getsockname()[1], browser, display)
            finally:
                listener.close()

        asyncio.run(body())

    def test_health_is_open_and_carries_the_contract_version(self):
        async def fn(port, browser, display):
            status, head, payload = await call(port, "GET", "/v1/health", token=None)
            self.assertEqual(status, 200)
            self.assertTrue(payload["ready"] and payload["api"] == API_VERSION == "2")
            self.assertIn(f"X-Racky-Runtime: {API_VERSION}".encode(), head)

        self.run_server(fn)

    def test_everything_else_needs_the_token(self):
        async def fn(port, browser, display):
            for token in (None, "wrong", TOKEN + "x", ""):
                status, _, payload = await call(port, "POST", "/v1/open", token=token, payload={"url": "http://x/"})
                self.assertEqual((status, payload["error"]), (401, "unauthorized"), token)
            self.assertEqual(browser.calls, [])
            self.assertEqual((await call(port, "POST", "/v1/open", payload={"url": "http://x/"}))[0], 200)

        self.run_server(fn)

    def test_no_token_configured_locks_everything_but_health(self):
        async def fn(port, browser, display):
            self.assertEqual((await call(port, "POST", "/v1/open", token="anything", payload={}))[0], 401)
            self.assertEqual((await call(port, "GET", "/v1/health", token=None))[0], 200)

        self.run_server(fn, token=None)

    def test_routing_and_bad_input(self):
        async def fn(port, browser, display):
            self.assertEqual((await call(port, "POST", "/v1/nope", payload={}))[0], 404)
            self.assertEqual((await call(port, "GET", "/v1/open"))[0], 404)
            self.assertEqual((await call(port, "POST", "/v2/open", payload={}))[0], 404)
            status, _, payload = await call(port, "POST", "/v1/open", raw=b"{not json")
            self.assertEqual((status, payload["error"]), (400, "invalid_argument"))
            status, _, payload = await call(port, "POST", "/v1/open", raw=b"[1,2]")
            self.assertEqual((status, payload["error"]), (400, "invalid_argument"))
            self.assertEqual(set(OPS), {"open", "read", "screenshot", "click", "type", "press", "select", "scroll", "wait", "eval", "cookies", "tabs",
                                        "back", "forward", "reload", "download", "upload", "status", "mode", "lease", "vnc_ticket", "frame", "selection"})

        self.run_server(fn)

    def test_errors_keep_their_codes_and_never_leak_internals(self):
        async def fn(port, browser, display):
            status, _, payload = await call(port, "POST", "/v1/click", payload={"selector": "#x"})
            self.assertEqual((status, payload["error"]), (408, "timeout"))
            status, _, payload = await call(port, "POST", "/v1/type", payload={"text": "x"})
            self.assertEqual(status, 400)
            self.assertEqual(payload["error"], "invalid_argument")
            self.assertNotIn("second line", payload["message"])  # só a primeira linha, sem stack
            status, _, payload = await call(port, "POST", "/v1/mode", payload={"display": "http"})
            self.assertEqual((status, payload["error"]), (400, "invalid_argument"))
            status, _, payload = await call(port, "POST", "/v1/mode", payload={"display": "desktop"})
            self.assertEqual((status, payload), (200, {"display": "desktop", "reloaded": False}))
            self.assertEqual(display.mode, "desktop")

        self.run_server(fn)

    def test_writes_are_serialized_but_reads_do_not_wait_for_them(self):
        async def fn(port, browser, display):
            started = asyncio.get_running_loop().time()
            writes = [asyncio.ensure_future(call(port, "POST", "/v1/open", payload={"url": f"http://x/{i}"})) for i in range(3)]
            await asyncio.sleep(0.03)
            # CS-193: leituras, screenshot e status não disputam o lock das escritas
            read_started = asyncio.get_running_loop().time()
            for op, payload in (("read", {"what": "text"}), ("status", {}), ("screenshot", {}), ("eval", {"js": "1"}),
                                ("tabs", {"action": "list"}), ("cookies", {"action": "get"})):
                self.assertEqual((await call(port, "POST", f"/v1/{op}", payload=payload))[0], 200, op)
            self.assertLess(asyncio.get_running_loop().time() - read_started, 0.12, "reads waited behind a write")
            await asyncio.gather(*writes)
            self.assertEqual(browser.max_concurrent_writes, 1)  # escritas uma por vez
            self.assertGreaterEqual(asyncio.get_running_loop().time() - started, 0.4)
            # `tabs` e `cookies` que ESCREVEM entram no lock; os de leitura não
            self.assertIn("read", READS)

        self.run_server(fn)


class IngestorTests(unittest.TestCase):
    def test_no_token_drops_and_counts(self):
        ing = Ingestor(None)
        ing.submit({"source": "browser"})
        self.assertEqual(ing.dropped, 1)

    def test_posts_with_the_token_and_flush_waits_for_delivery(self):
        async def body():
            seen = {}

            async def egress(r, w):
                head = await r.readuntil(b"\r\n\r\n")
                headers = {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip() for l in head.decode().split("\r\n")[1:] if ":" in l}
                seen["auth"] = headers["authorization"]
                seen["line"] = head.decode().split("\r\n")[0]
                seen["body"] = json.loads(await r.readexactly(int(headers["content-length"])))
                await asyncio.sleep(0.1)
                w.write(b'HTTP/1.1 200 X\r\nContent-Length: 2\r\n\r\n{}')
                await w.drain()
                w.close()

            server = await asyncio.start_server(egress, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            ing = Ingestor(TOKEN, host="127.0.0.1", port=port)
            rid = new_ulid()
            ing.submit({"id": rid, "source": "browser", "url": "http://x/"}, response_body="hello")
            self.assertNotIn("auth", seen)  # ainda em voo
            await ing.flush()
            self.assertEqual(seen["auth"], f"Bearer {TOKEN}")
            self.assertEqual(seen["line"], "POST /v1/reqlog/ingest HTTP/1.1")
            self.assertEqual(seen["body"]["record"]["id"], rid)
            self.assertEqual(seen["body"]["response_body"], "hello")
            self.assertEqual(ing.dropped, 0)
            server.close()

        asyncio.run(body())

    def test_unreachable_egress_never_raises(self):
        async def body():
            ing = Ingestor(TOKEN, host="127.0.0.1", port=1)
            ing.submit({"source": "browser"})
            await ing.flush()
            self.assertEqual(ing.dropped, 1)

        asyncio.run(body())


class UlidTests(unittest.TestCase):
    def test_shape_and_order(self):
        a, b = new_ulid(1_000), new_ulid(2_000)
        self.assertEqual((len(a), len(b)), (26, 26))
        self.assertLess(a, b)
        self.assertEqual(new_ulid(0, b"\x00" * 10), "0" * 26)




class LazyBrowser(FakeBrowser):
    """Navegador que começa desligado: `start` conta quantas vezes subiu."""
    ready = False

    def __init__(self, saved_cookies=False):
        super().__init__()
        self.starts = 0
        self.saved_cookies = saved_cookies

    async def start(self):
        await asyncio.sleep(0.05)
        self.starts += 1
        self.ready = True

    def has_saved_cookies(self):
        return self.saved_cookies


class LazyBrowserTests(unittest.TestCase):
    """Backlog 20: o computador nasce sem tela nem Chromium; só o agente (ou a tela ao vivo) liga."""

    def run_lazy(self, fn, saved_cookies=False):
        async def body():
            b, display = LazyBrowser(saved_cookies), FakeDisplay()  # dentro do loop: o asyncio.Lock do 3.9 exige
            server = RuntimeServer(b, TOKEN, display)
            listener = await asyncio.start_server(server.handle, "127.0.0.1", 0)
            try:
                await fn(listener.sockets[0].getsockname()[1], b, display)
            finally:
                listener.close()

        asyncio.run(body())

    def test_health_is_ready_with_the_browser_off(self):
        async def fn(port, browser, display):
            _, _, payload = await call(port, "GET", "/v1/health", token=None)
            self.assertEqual((payload["ready"], payload["browser"]), (True, "off"))
            self.assertEqual((browser.starts, display.xvfb_starts, display.vnc_starts), (0, 0, 0))

        self.run_lazy(fn)

    def test_background_polls_never_wake_the_browser(self):
        async def fn(port, browser, display):
            polls = [("status", {}), ("frame", {"quality": 40}), ("tabs", {"action": "list"}), ("cookies", {"action": "get"}),
                     ("selection", {}), ("lease", {"action": "status"})]
            for op, args in polls:
                status, _, payload = await call(port, "POST", f"/v1/{op}", payload=args)
                self.assertEqual(status, 200, (op, payload))
            self.assertEqual(browser.starts, 0)
            self.assertNotIn("jpeg_b64", (await call(port, "POST", "/v1/frame", payload={}))[2])

        self.run_lazy(fn)

    def test_first_agent_command_starts_screen_and_browser_once(self):
        async def fn(port, browser, display):
            results = await asyncio.gather(*[call(port, "POST", "/v1/open", payload={"url": f"http://x/{i}"}) for i in range(3)])
            self.assertTrue(all(r[0] == 200 for r in results))
            self.assertEqual((browser.starts, display.xvfb_starts, display.vnc_starts), (1, 1, 0))
            _, _, payload = await call(port, "GET", "/v1/health", token=None)
            self.assertEqual(payload["browser"], "on")

        self.run_lazy(fn)

    def test_live_screen_starts_the_vnc_and_the_browser(self):
        async def fn(port, browser, display):
            status, _, payload = await call(port, "POST", "/v1/vnc_ticket", payload={})
            self.assertEqual(status, 200)
            self.assertIn("ticket", payload)
            self.assertEqual((browser.starts, display.vnc_starts), (1, 1))

        self.run_lazy(fn)

    def test_saved_login_cookies_are_read_from_the_real_browser(self):
        async def fn(port, browser, display):
            status, _, _ = await call(port, "POST", "/v1/cookies", payload={"action": "get"})
            self.assertEqual((status, browser.starts), (200, 1))

        self.run_lazy(fn, saved_cookies=True)


class IdleBrowser(LazyBrowser):
    """Navegador ligado que sabe fechar parado: `suspend` guarda o que `restore` devolve."""
    ready = True

    def __init__(self):
        super().__init__()
        self.suspends = 0

    async def suspend(self, idle_s=0):
        if self.blockers:
            return False
        await asyncio.sleep(0.05)
        self.suspends += 1
        self.ready = False
        self.suspended = {"cookies": [{"name": "sid", "value": "s1", "domain": ".x.test"}, {"name": "o", "value": "1", "domain": "other.test"}],
                          "tabs": [{"url": "https://x.test/a", "title": "A", "active": False, "session": {}},
                                   {"url": "https://x.test/b", "title": "B", "active": True, "session": {"k": "v"}}],
                          "frame": {"jpeg_b64": "anBn", "bytes": 3, "url": "https://x.test/b", "title": "B"}, "idle_s": round(idle_s)}
        return True

    def suspended_tabs(self):
        return [{"index": i, "url": t["url"], "title": t["title"], "active": t["active"]} for i, t in enumerate(self.suspended["tabs"])]

    async def frame(self, a):
        return {"jpeg_b64": "bGl2ZQ==", "url": "https://x.test/b"}


class IdleCloseTests(unittest.TestCase):
    """Backlog 21: Chromium parado é fechado e volta sob demanda, sem perder o que o agente deixou e sem acordar por consulta de fundo."""

    def run_idle(self, fn, idle_close_s=600):
        async def body():
            now = [1000.0]
            browser, display = IdleBrowser(), FakeDisplay()
            server = RuntimeServer(browser, TOKEN, display, idle_close_s=idle_close_s, clock=lambda: now[0])
            listener = await asyncio.start_server(server.handle, "127.0.0.1", 0)
            try:
                await fn(listener.sockets[0].getsockname()[1], server, browser, now)
            finally:
                listener.close()

        asyncio.run(body())

    def test_closes_only_after_the_idle_period(self):
        async def fn(port, server, browser, now):
            await call(port, "POST", "/v1/open", payload={"url": "http://x/"})
            now[0] += 599
            self.assertFalse(await server.close_if_idle())
            now[0] += 2
            self.assertTrue(await server.close_if_idle())
            self.assertEqual((browser.suspends, browser.ready, server.browser_state), (1, False, "off"))
            self.assertFalse(await server.close_if_idle())  # já está fechado

        self.run_idle(fn)

    def test_background_polls_do_not_count_as_use_but_agent_calls_do(self):
        async def fn(port, server, browser, now):
            now[0] += 400
            for op in ("frame", "status", "selection"):
                await call(port, "POST", f"/v1/{op}", payload={})
            await call(port, "POST", "/v1/lease", payload={"action": "status"})
            now[0] += 250
            self.assertTrue(await server.close_if_idle())  # 650 s sem uso de verdade
            browser.ready, browser.suspended = True, None
            await call(port, "POST", "/v1/read", payload={"what": "text"})
            now[0] += 400
            self.assertFalse(await server.close_if_idle())

        self.run_idle(fn)

    def test_kept_while_a_human_watches_or_controls(self):
        async def fn(port, server, browser, now):
            now[0] += 700
            server.bridge.active.add(object())  # viewer ligado
            self.assertFalse(await server.close_if_idle())
            server.bridge.active.clear()
            self.assertFalse(await server.close_if_idle())  # o tempo parado recomeça quando o viewer sai
            now[0] += 601
            await call(port, "POST", "/v1/lease", payload={"action": "force_take"})
            self.assertGreaterEqual(browser.marked_human, 1)  # revoking e human: as páginas abertas passam a ser dele
            now[0] += 700
            self.assertFalse(await server.close_if_idle())
            await call(port, "POST", "/v1/lease", payload={"action": "give"})
            now[0] += 599
            self.assertFalse(await server.close_if_idle())
            now[0] += 2
            self.assertTrue(await server.close_if_idle())

        self.run_idle(fn)

    def test_kept_while_a_page_holds_state_or_a_call_is_running(self):
        async def fn(port, server, browser, now):
            now[0] += 700
            browser.blockers = ["agent input on x.test"]
            self.assertFalse(await server.close_if_idle())
            self.assertTrue(browser.ready)
            browser.blockers = []
            running = asyncio.ensure_future(call(port, "POST", "/v1/open", payload={"url": "http://x/"}))
            await asyncio.sleep(0.05)
            now[0] += 700
            self.assertFalse(await server.close_if_idle())
            await running

        self.run_idle(fn)

    def test_zero_disables_it(self):
        if "RACKY_BROWSER_IDLE_S" not in os.environ:
            from racky_runtime import server as module
            self.assertEqual(module.IDLE_CLOSE_S, 0)  # desligado por padrão: só fecha quem pedir pelo ambiente

        async def fn(port, server, browser, now):
            now[0] += 100000
            self.assertFalse(await server.close_if_idle())
            await asyncio.wait_for(server.idle_watch(), 1)  # sem laço: volta na hora

        self.run_idle(fn, idle_close_s=0)

    def test_closed_browser_answers_the_app_from_what_it_kept(self):
        async def fn(port, server, browser, now):
            now[0] += 700
            await server.close_if_idle()
            _, _, status = await call(port, "POST", "/v1/status", payload={})
            self.assertEqual((status["ready"], status["suspended"], status["url"], status["tabs"], status["lease"]),
                             (False, True, "https://x.test/b", 2, "agent"))
            _, _, tabs = await call(port, "POST", "/v1/tabs", payload={"action": "list"})
            self.assertEqual([(t["url"], t["active"]) for t in tabs["tabs"]], [("https://x.test/a", False), ("https://x.test/b", True)])
            _, _, cookies = await call(port, "POST", "/v1/cookies", payload={"action": "get", "domain": "x.test"})
            self.assertEqual([c["name"] for c in cookies["cookies"]], ["sid"])
            _, _, frame = await call(port, "POST", "/v1/frame", payload={"quality": 40})
            self.assertEqual((frame["jpeg_b64"], frame["suspended"]), ("anBn", True))  # a miniatura segue com a última tela
            _, _, health = await call(port, "GET", "/v1/health", token=None)
            self.assertEqual((health["ready"], health["browser"]), (True, "off"))
            self.assertEqual(browser.starts, 0)

        self.run_idle(fn)

    def test_next_agent_call_reopens_once_and_is_told(self):
        async def fn(port, server, browser, now):
            now[0] += 700
            await server.close_if_idle()
            results = await asyncio.gather(*[call(port, "POST", "/v1/read", payload={"what": "text"}) for _ in range(3)])
            self.assertTrue(all(r[0] == 200 for r in results))
            self.assertEqual(browser.starts, 1)
            self.assertIn(("restore", False), browser.calls)
            notes = [r[2].get("browser_resumed") for r in results]
            self.assertEqual(len([n for n in notes if n]), 1)  # uma vez só, na primeira chamada que devolve o resultado inteiro
            _, _, again = await call(port, "POST", "/v1/read", payload={"what": "text"})
            self.assertNotIn("browser_resumed", again)

        self.run_idle(fn)

    def test_the_note_waits_for_a_call_that_reaches_the_agent(self):
        async def fn(port, server, browser, now):
            now[0] += 700
            await server.close_if_idle()
            await call(port, "POST", "/v1/vnc_ticket", payload={})  # o humano abriu a tela: acorda, mas o aviso é do agente
            self.assertEqual(browser.starts, 1)
            for op, args in (("screenshot", {}), ("frame", {}), ("tabs", {"action": "list"}), ("cookies", {"action": "get"})):
                _, _, payload = await call(port, "POST", f"/v1/{op}", payload=args)
                self.assertNotIn("browser_resumed", payload, op)
            _, _, payload = await call(port, "POST", "/v1/open", payload={"url": "http://x/"})
            self.assertEqual(payload["browser_resumed"]["reason"], "idle")

        self.run_idle(fn)

    def test_an_open_wakes_it_without_reloading_the_page_it_replaces(self):
        async def fn(port, server, browser, now):
            now[0] += 700
            await server.close_if_idle()
            status, _, payload = await call(port, "POST", "/v1/open", payload={"url": "http://x/new"})
            self.assertEqual(status, 200)
            self.assertIn(("restore", True), browser.calls)
            self.assertIn("browser_resumed", payload)

        self.run_idle(fn)

    def test_a_background_poll_arriving_while_it_closes_does_not_reopen_it(self):
        """A miniatura do app chega a cada segundo e o fechamento leva mais que isso numa VM: a consulta que cai no meio espera e
        é respondida do que foi guardado (visto na VM real: sem isso o navegador fechava e reabria em seguida)."""
        async def fn(port, server, browser, now):
            now[0] += 700
            closing = asyncio.ensure_future(server.close_if_idle())
            await asyncio.sleep(0.01)  # o fechamento está no meio
            polls = await asyncio.gather(call(port, "POST", "/v1/frame", payload={"quality": 40}), call(port, "POST", "/v1/status", payload={}),
                                         call(port, "POST", "/v1/tabs", payload={"action": "list"}), call(port, "POST", "/v1/cookies", payload={"action": "get"}),
                                         call(port, "POST", "/v1/selection", payload={}))
            self.assertTrue(await closing)
            self.assertTrue(all(status == 200 for status, _, _ in polls))
            self.assertEqual((polls[0][2]["jpeg_b64"], polls[1][2]["suspended"], len(polls[2][2]["tabs"])), ("anBn", True, 2))
            self.assertEqual((browser.starts, browser.ready, server.browser_state), (0, False, "off"))

        self.run_idle(fn)

    def test_a_browser_that_just_started_gets_a_full_idle_period(self):
        async def fn(port, server, browser, now):
            now[0] += 700
            await server.close_if_idle()
            now[0] += 5000
            await call(port, "POST", "/v1/vnc_ticket", payload={})  # reaberto por alguém que não é chamada de agente
            server.bridge.active.clear()
            now[0] += 599
            self.assertFalse(await server.close_if_idle())
            now[0] += 2
            self.assertTrue(await server.close_if_idle())

        self.run_idle(fn)

    def test_a_call_arriving_while_it_closes_waits_and_reopens(self):
        async def fn(port, server, browser, now):
            now[0] += 700
            closing = asyncio.ensure_future(server.close_if_idle())
            await asyncio.sleep(0.01)  # o fechamento está no meio
            status, _, payload = await call(port, "POST", "/v1/read", payload={"what": "text"})
            self.assertTrue(await closing)
            self.assertEqual((status, payload["content"], browser.starts), (200, "text", 1))

        self.run_idle(fn)


if __name__ == "__main__":
    unittest.main()
