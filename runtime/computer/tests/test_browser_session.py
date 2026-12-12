"""`BrowserSession` sem Chromium (o Playwright é um dublê): o que o gravador de rede manda ao reqlog conforme quem controla o
navegador, e o fechar-parado/voltar (`suspend`/`restore`). Com o Chromium real, o autoteste da VM cobre o mesmo caminho."""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from racky_runtime import browser as br  # noqa: E402


class Ingestor:
    def __init__(self):
        self.sent = []

    def submit(self, record, request_body=None, response_body=None):
        self.sent.append((record, request_body, response_body))

    async def flush(self, timeout=5.0):
        pass


class Frame:
    def __init__(self, page):
        self.page = page


class Response:
    def __init__(self, body=b'{"session":{"access_token":"tok-abcdef"}}', ctype="application/json"):
        self.status = 200
        self.headers = {"content-type": ctype}
        self.raw = body
        self.body_reads = 0

    async def all_headers(self):
        return dict(self.headers)

    async def body(self):
        self.body_reads += 1
        return self.raw


class Request:
    def __init__(self, page, method="POST", url="https://x.test/api/login", post='{"email":"ana@x.test","password":"hunter2"}',
                 navigation=False, rtype="xhr", response=None):
        self.method, self.url, self.resource_type, self.post_data = method, url, rtype, post
        self.post_data_buffer = post.encode() if post else None
        self.frame = page.main_frame
        self.navigation = navigation
        self.answer = response if response is not None else Response()
        self.failure = "net::ERR_ABORTED"

    def is_navigation_request(self):
        return self.navigation

    async def all_headers(self):
        return {"content-type": "application/json", "cookie": "sid=1"}

    async def response(self):
        return self.answer

    async def sizes(self):
        return {"responseBodySize": len(self.answer.raw), "requestBodySize": len(self.post_data_buffer or b"")}


class Page:
    def __init__(self, url="about:blank", title="", session=None):
        self.url, self.name = url, title
        self.session = dict(session or {})
        self.main_frame = Frame(self)
        self.handlers = {}
        self.gotos = []
        self.front = 0
        self.routes = {}

    async def route(self, url, handler):
        self.routes[url] = handler

    async def unroute(self, url):
        self.routes.pop(url)

    def on(self, event, fn):
        self.handlers[event] = fn

    def set_default_timeout(self, ms):
        pass

    async def title(self):
        return self.name

    async def evaluate(self, js, arg=None):
        if js == br.SESSION_DUMP:
            return dict(self.session)
        if js == br.SESSION_LOAD:
            if not self.url.endswith(br.SESSION_HOP) or self.url not in self.routes:
                raise AssertionError("sessionStorage written outside the locally answered document")
            self.session.update(arg)
            return True
        raise AssertionError(js)

    async def goto(self, url, **kwargs):
        self.gotos.append(url)
        self.url = url

    async def bring_to_front(self):
        self.front += 1

    async def screenshot(self, **kwargs):
        return b"jpeg-bytes"


class Context:
    def __init__(self, pages=None, cookies=None):
        self.pages = pages if pages is not None else [Page()]
        self.jar = list(cookies or [])
        self.closed = False

    async def cookies(self):
        return list(self.jar)

    async def add_cookies(self, cookies):
        if any(c.get("name") == "bad" for c in cookies):
            raise ValueError("invalid cookie")
        self.jar.extend(cookies)

    async def new_page(self):
        page = Page()
        self.pages.append(page)
        return page

    async def close(self):
        self.closed = True


def session_with(pages=None, cookies=None):
    session = br.BrowserSession(Ingestor(), proxy_server=None)
    session.ctx = Context(pages, cookies)
    for page in session.ctx.pages:
        session._on_page(page)
    session.page = session.ctx.pages[0]
    return session


def navigate(session, page, method="GET", url="https://x.test/next"):
    """Uma navegação de documento na aba: a requisição sai, o documento novo confirma, a requisição termina."""
    request = Request(page, method=method, url=url, post=None, navigation=True, rtype="document")
    session._on_request(request)
    page.url = url
    page.handlers["framenavigated"](page.main_frame)
    return request


class RecorderTests(unittest.IsolatedAsyncioTestCase):
    async def finish(self, session, request):
        await session._on_finished(request)
        return session.ingestor.sent[-1]

    async def test_agent_requests_carry_their_bodies(self):
        session = session_with()
        request = Request(session.page)
        session._on_request(request)
        record, sent, answer = await self.finish(session, request)
        self.assertIn("hunter2", sent)  # quem esconde a senha do agente é o egress, pela chave (test_reqlog/test_ingest_render)
        self.assertIn("tok-abcdef", answer)
        self.assertNotIn("human", record)
        self.assertNotIn("request_body_withheld", record)

    async def test_nothing_typed_by_the_human_leaves_the_browser(self):
        session = session_with()
        session.lease_state = lambda: "human"
        request = Request(session.page)
        session._on_request(request)
        record, sent, answer = await self.finish(session, request)
        self.assertIsNone(sent)
        self.assertIsNone(answer)
        self.assertEqual(request.answer.body_reads, 0)  # o corpo da resposta nem chega a ser lido do Chromium
        self.assertEqual((record["human"], record["request_body_withheld"], record["request_body_withheld_bytes"]),
                         (True, "human_lease", len(request.post_data.encode())))
        self.assertEqual((record["response_body_withheld"], record["response_body_withheld_bytes"]), ("human_lease", len(request.answer.raw)))
        self.assertEqual((record["method"], record["url"], record["status"]), ("POST", "https://x.test/api/login", 200))
        self.assertNotIn("hunter2", repr(session.ingestor.sent))

    async def test_revoking_counts_as_human(self):
        session = session_with()
        session.lease_state = lambda: "revoking"
        request = Request(session.page)
        session._on_request(request)
        _, sent, answer = await self.finish(session, request)
        self.assertEqual((sent, answer), (None, None))

    async def test_login_sent_by_the_human_and_answered_after_hand_back(self):
        state = {"lease": "human"}
        session = session_with()
        session.lease_state = lambda: state["lease"]
        request = Request(session.page)
        session._on_request(request)
        state["lease"] = "agent"  # Hand Back antes de a resposta do login chegar
        record, sent, answer = await self.finish(session, request)
        self.assertEqual((sent, answer, record["human"]), (None, None, True))
        # A próxima requisição, já do agente, volta a ser gravada inteira.
        again = Request(session.page, post='{"q":"permits"}')
        session._on_request(again)
        record, sent, answer = await self.finish(session, again)
        self.assertEqual(sent, '{"q":"permits"}')
        self.assertNotIn("human", record)

    async def test_request_in_flight_when_the_human_takes_over(self):
        state = {"lease": "agent"}
        session = session_with()
        session.lease_state = lambda: state["lease"]
        request = Request(session.page)
        session._on_request(request)
        state["lease"] = "human"
        _, sent, answer = await self.finish(session, request)
        self.assertEqual((sent, answer), (None, None))

    async def test_failed_request_under_the_human_has_no_body(self):
        session = session_with()
        session.lease_state = lambda: "human"
        request = Request(session.page)
        session._on_request(request)
        await session._on_failed(request)
        record, sent, _ = session.ingestor.sent[-1]
        self.assertIsNone(sent)
        self.assertEqual((record["request_body_withheld"], record["error"]), ("human_lease", "net::ERR_ABORTED"))

    async def test_human_get_without_body_is_marked_but_has_nothing_to_withhold(self):
        session = session_with()
        session.lease_state = lambda: "human"
        request = Request(session.page, method="GET", post=None, response=Response(b"\x89PNG", "image/png"), rtype="fetch")
        session._on_request(request)
        record, sent, answer = await self.finish(session, request)
        self.assertEqual((record["human"], sent, answer), (True, None, None))
        self.assertNotIn("request_body_withheld", record)
        self.assertNotIn("response_body_withheld", record)


class IdleStateTests(unittest.IsolatedAsyncioTestCase):
    async def test_pristine_pages_do_not_block(self):
        session = session_with([Page("https://x.test/a"), Page("about:blank")])
        self.assertEqual(session.idle_blockers(), [])

    async def test_typed_input_blocks_until_the_page_navigates(self):
        session = session_with([Page("https://x.test/form")])
        session._touch()
        self.assertEqual(session.idle_blockers(), ["agent input on x.test"])
        navigate(session, session.page)
        self.assertEqual(session.idle_blockers(), [])

    async def test_a_navigation_that_never_commits_keeps_the_input(self):
        session = session_with([Page("https://x.test/form")])
        session._touch()
        download = Request(session.page, method="GET", url="https://x.test/file.zip", post=None, navigation=True, rtype="document")
        session._on_request(download)
        await session._on_finished(download)  # virou download: o documento da aba não mudou
        session.page.handlers["framenavigated"](session.page.main_frame)  # um pushState depois não conta como documento novo
        self.assertEqual(session.idle_blockers(), ["agent input on x.test"])

    async def test_post_result_page_blocks(self):
        session = session_with([Page("https://x.test/form")])
        navigate(session, session.page, method="POST", url="https://x.test/result")
        self.assertEqual(session.idle_blockers(), ["POST result on x.test"])
        navigate(session, session.page, method="GET", url="https://x.test/list")
        self.assertEqual(session.idle_blockers(), [])

    async def test_pages_the_human_used_block_until_the_agent_navigates_away(self):
        state = {"lease": "agent"}
        session = session_with([Page("https://x.test/login")])
        session.lease_state = lambda: state["lease"]
        state["lease"] = "human"
        session.mark_human()
        navigate(session, session.page, url="https://x.test/account")  # o humano navegou: a página nova também é dele
        popup = Page("https://sso.test/")
        session.ctx.pages.append(popup)
        session._on_page(popup)
        state["lease"] = "agent"
        self.assertEqual(session.idle_blockers(), ["human input on x.test", "human input on sso.test"])
        navigate(session, session.ctx.pages[0])
        navigate(session, popup)
        self.assertEqual(session.idle_blockers(), [])


class SuspendRestoreTests(unittest.IsolatedAsyncioTestCase):
    COOKIES = [{"name": "sid", "value": "s1", "domain": "x.test", "path": "/", "expires": -1, "httpOnly": True, "secure": True, "sameSite": "Lax"},
               {"name": "pref", "value": "dark", "domain": ".y.test", "path": "/", "expires": 1999999999, "httpOnly": False, "secure": False, "sameSite": "Lax"}]

    def open_session(self):
        pages = [Page("https://x.test/app", "App", {"auth": "tok-1", "step": "3"}), Page("https://y.test/list?page=2", "List"), Page("about:blank")]
        session = session_with(pages, self.COOKIES)
        session.page = pages[1]

        async def start():
            session.ctx = Context()
            for page in session.ctx.pages:
                session._on_page(page)
            session.page = session.ctx.pages[0]

        session.start = start
        return session

    async def test_suspend_refuses_while_a_page_holds_state(self):
        session = self.open_session()
        session._touch()
        old = session.ctx
        self.assertFalse(await session.suspend(900))
        self.assertTrue(session.ready)
        self.assertFalse(old.closed)
        self.assertIsNone(session.suspended)

    async def test_suspend_keeps_cookies_tabs_and_session_storage(self):
        session = self.open_session()
        old = session.ctx
        self.assertTrue(await session.suspend(900))
        self.assertTrue(old.closed)
        self.assertFalse(session.ready)
        saved = session.suspended
        self.assertEqual(saved["cookies"], self.COOKIES)  # inclusive o de sessão (expires -1), que o perfil em disco não guarda
        self.assertEqual([(t["url"], t["active"]) for t in saved["tabs"]],
                         [("https://x.test/app", False), ("https://y.test/list?page=2", True), ("about:blank", False)])
        self.assertEqual(saved["tabs"][0]["session"], {"auth": "tok-1", "step": "3"})
        self.assertEqual(saved["frame"]["url"], "https://y.test/list?page=2")
        self.assertEqual(session.suspended_tabs()[1], {"index": 1, "url": "https://y.test/list?page=2", "title": "List", "active": True})

    async def test_suspend_refuses_when_the_state_cannot_be_read(self):
        session = self.open_session()

        async def broken(js, arg=None):
            raise RuntimeError("page crashed")

        session.ctx.pages[0].evaluate = broken
        self.assertFalse(await session.suspend(900))
        self.assertTrue(session.ready)

    async def test_restore_brings_back_cookies_tabs_session_storage_and_tells_the_agent(self):
        session = self.open_session()
        await session.suspend(900)
        await session.start()
        await session.restore()
        pages = session.ctx.pages
        self.assertEqual(session.ctx.jar, self.COOKIES)
        self.assertEqual([p.url for p in pages], ["https://x.test/app", "https://y.test/list?page=2", "about:blank"])
        # sessionStorage volta ANTES de a página abrir: documento vazio da mesma origem (respondido aqui), grava, e só então a URL.
        self.assertEqual(pages[0].gotos, ["https://x.test/.racky-session-restore", "https://x.test/app"])
        self.assertEqual(pages[0].routes, {})
        self.assertNotIn("session_storage_lost", session.resumed)
        self.assertEqual(pages[0].session, {"auth": "tok-1", "step": "3"})
        self.assertEqual(pages[1].gotos, ["https://y.test/list?page=2"])
        self.assertEqual(pages[2].gotos, [])
        self.assertIs(session.page, pages[1])
        self.assertEqual(pages[1].front, 1)
        self.assertIsNone(session.suspended)
        self.assertEqual((session.resumed["reason"], session.resumed["idle_s"], session.resumed["tabs"]), ("idle", 900, 3))
        self.assertIn("reloaded", session.resumed["note"])
        self.assertEqual(session.idle_blockers(), [])

    async def test_restore_for_an_open_leaves_the_active_tab_to_the_caller(self):
        session = self.open_session()
        await session.suspend(900)
        await session.start()
        await session.restore(skip_active=True)
        self.assertEqual(session.ctx.pages[1].gotos, [])
        self.assertEqual(session.ctx.pages[0].gotos[-1], "https://x.test/app")
        self.assertIs(session.page, session.ctx.pages[1])

    async def test_restore_reports_what_did_not_come_back(self):
        session = self.open_session()
        session.ctx.jar.append({"name": "bad", "value": "x", "domain": "z.test", "path": "/"})
        await session.suspend(900)
        await session.start()

        async def failing(url, **kwargs):
            raise RuntimeError("net::ERR_NAME_NOT_RESOLVED")

        session.ctx.pages[0].goto = failing
        await session.restore()
        self.assertEqual(session.resumed["tabs_failed"], ["https://x.test/app"])
        self.assertEqual(session.resumed["cookies_lost"], 1)
        self.assertEqual(session.ctx.jar, self.COOKIES)  # os bons entram um a um

    async def test_restore_says_when_session_storage_did_not_come_back(self):
        session = self.open_session()
        await session.suspend(900)
        await session.start()

        async def refused(url, handler):
            raise RuntimeError("route not supported")

        session.ctx.pages[0].route = refused
        await session.restore()
        self.assertEqual(session.resumed["session_storage_lost"], ["x.test"])
        self.assertEqual(session.ctx.pages[0].gotos, ["https://x.test/app"])  # a página volta mesmo assim
        self.assertNotIn("tabs_failed", session.resumed)

    async def test_the_restore_document_stays_out_of_the_request_log(self):
        session = session_with()
        request = Request(session.page, method="GET", url="https://x.test" + br.SESSION_HOP, post=None, navigation=True, rtype="document")
        session._on_request(request)
        await session._on_finished(request)
        self.assertEqual(session.ingestor.sent, [])

    async def test_restore_without_a_snapshot_does_nothing(self):
        session = session_with()
        await session.restore()
        self.assertIsNone(session.resumed)


if __name__ == "__main__":
    unittest.main()
