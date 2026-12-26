"""A porta do serviço local, atacada: site de fora, agente que tenta aprovar, link velho, corpo torto, fluxo que não acaba."""
import http.client
import http.server
import json
import socket
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

from fixtures.serve import Examples
from racky.control.gate import CODE_SECONDS, Gate, Refused
from racky.control import server as server_module
from racky.control.server import READ, SEND, Server
from racky.control.stream import Hub, Listener, line


class ServerCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        web = Path(folder.name)
        (web / "index.html").write_text("<!doctype html><title>Racky</title>")
        (web / "app.js").write_text("export {}")
        self.enterContext(unittest.mock.patch.object(Server, "poll", 0.02))
        self.log, self.examples = [], Examples()
        self.server = Server(self.examples, web, log=self.log.append).start()
        self.addCleanup(self.server.stop)
        self.gate = self.server.gate

    def ask(self, method, path, body=None, key=None, host=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(connection.close)
        send = {"Host": host or f"localhost:{self.server.port}", **({"Authorization": f"Bearer {key}"} if key else {}), **({"Content-Type": "application/json"} if method == "POST" else {})}
        send |= {name.replace("_", "-"): value for name, value in headers.items()}
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        connection.request(method, path, data, send)
        answer = connection.getresponse()
        raw = answer.read()
        return answer.status, json.loads(raw) if answer.headers.get_content_type() == "application/json" else raw, answer.headers

    def web_key(self):
        return self.ask("POST", "/api/session", {"code": self.gate.code()})[1]["key"]


class FromOutsideTests(ServerCase):
    def test_another_name_for_this_mac_is_refused(self):
        for host in ("evil.example", f"evil.example:{self.server.port}", "localhost", f"localhost:{self.server.port + 1}", f"127.0.0.1.evil.example:{self.server.port}", ""):
            with self.subTest(host):
                status, body, _ = self.ask("GET", "/api/home", key=self.gate.app_key, host=host or " ")
                self.assertEqual(status, 421)
                self.assertNotIn("pipelines", body)

    def test_a_page_of_another_site_gets_nothing_even_with_a_key(self):
        for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Sec_Fetch_Site": "cross-site"}, {"Sec_Fetch_Site": "same-site"}, {"Origin": f"http://localhost:{self.server.port + 1}"}):
            with self.subTest(headers):
                self.assertEqual(self.ask("GET", "/api/home", key=self.gate.app_key, **headers)[0], 403)
                self.assertEqual(self.ask("GET", "/api/logos/shopify.svg", **headers)[0], 403)
                self.assertEqual(self.ask("POST", "/api/session", {"code": self.gate.code()}, **headers)[0], 403)

    def test_a_form_cannot_post(self):
        for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", ""):
            self.assertEqual(self.ask("POST", "/api/session", b'{"code":"x"}', Content_Type=kind)[0], 415)

    def test_no_permission_is_ever_given_to_another_origin(self):
        for method, path in (("GET", "/"), ("GET", "/api/health"), ("OPTIONS", "/api/home")):
            _, _, headers = self.ask(method, path)
            self.assertFalse([name for name in headers if name.lower().startswith("access-control")])

    def test_the_page_can_only_load_from_racky(self):
        status, _, headers = self.ask("GET", "/")
        self.assertEqual(status, 200)
        for part in ("default-src 'none'", "script-src 'self'", "frame-ancestors 'none'", "form-action 'none'", "base-uri 'none'"):
            self.assertIn(part, headers["content-security-policy"])
        self.assertNotIn("unsafe", headers["content-security-policy"])
        self.assertEqual((headers["x-content-type-options"], headers["cross-origin-resource-policy"]), ("nosniff", "same-origin"))
        self.assertNotIn("set-cookie", headers)

    def test_paths_that_try_to_leave(self):
        for path in ("/../server.py", "/assets/../../racky/control/gate.py", "/assets/%2e%2e/x", "/api/logos/..%2F..%2Fx.svg", "/api/pipeline/%2e%2e/steps", "/api/panel/a%2Fb/steps/x/data", "/api//home", "/api/" + "a/" * 9 + "b"):
            with self.subTest(path):
                self.assertEqual(self.ask("GET", path, key=self.gate.app_key)[0], 404)


class KeysTests(ServerCase):
    def test_without_a_key_only_the_empty_page_answers(self):
        self.assertEqual([self.ask("GET", p)[0] for p in ("/", "/assets/app.js", "/api/health", "/api/home", "/api/stream?topic=home")], [200, 200, 200, 401, 401])
        self.assertEqual(self.ask("GET", "/api/home", key="x" * 43)[0], 401)
        self.assertEqual(self.ask("GET", "/api/home?key=" + self.gate.app_key)[0], 401)

    def test_the_link_opens_once_and_for_one_minute(self):
        code = self.gate.code()
        status, body, _ = self.ask("POST", "/api/session", {"code": code})
        self.assertEqual((status, self.ask("GET", "/api/home", key=body["key"])[0]), (200, 200))
        self.assertEqual(self.ask("POST", "/api/session", {"code": code})[0], 401)
        now = [1000.0]
        gate = Gate(1, "a" * 40, "b" * 40, now=lambda: now[0])
        code = gate.code()
        now[0] += CODE_SECONDS + 1
        self.assertRaises(Refused, gate.open, code)

    def test_only_the_app_makes_a_link(self):
        self.assertEqual(self.ask("POST", "/api/session/code", {}, key=self.gate.app_key)[0], 200)
        for key in (self.gate.agent_token, self.web_key()):
            self.assertEqual(self.ask("POST", "/api/session/code", {}, key=key)[0], 403)

    def test_an_agent_reads_but_never_approves(self):
        approve = {"id": "plan.approve", "args": {"plan": "p-1", "hash": "x"}}
        self.assertEqual(self.ask("GET", "/api/home", key=self.gate.agent_token)[0], 200)
        self.assertEqual(self.ask("POST", "/api/pipelines/hotel-prices/actions", approve, key=self.gate.agent_token)[0], 403)
        self.assertEqual(self.ask("POST", "/api/pipelines/hotel-prices/actions", approve, key=self.web_key())[0], 200)

    def test_leaving_ends_the_page_and_its_stream(self):
        key = self.web_key()
        name = self.gate.sessions()[0]["id"]
        listening = threading.Thread(target=lambda: self.ask("GET", "/api/stream?topic=home", key=key), daemon=True)
        listening.start()
        while not self.examples.hub.watched():
            time.sleep(0.01)
        self.assertEqual(self.ask("POST", "/api/session/close", {"id": name}, key=self.gate.app_key)[0], 200)
        self.examples.show("home")
        listening.join(3)
        self.assertFalse(listening.is_alive())
        self.assertEqual(self.ask("GET", "/api/home", key=key)[0], 401)


class WhoTests(ServerCase):
    def test_an_agent_sees_nothing_that_is_only_of_the_person(self):
        agent, person = self.gate.agent_token, self.web_key()
        for path in ("/api/new", "/api/connections", "/api/sign-in/done", "/api/sessions", "/api/chat/s-1", "/api/computers", "/api/data", "/api/stream?topic=chat/s-1", "/api/stream?topic=home&topic=connections"):
            with self.subTest(path):
                self.assertEqual(self.ask("GET", path, key=agent)[0], 403)
                if "stream" not in path:
                    self.assertEqual(self.ask("GET", path, key=person)[0], 200)
        self.assertEqual(self.ask("GET", "/api/computers/c-1/picture", key=agent)[0], 403)
        for path in ("/api/pipelines", "/api/connections/actions", "/api/sign-ins/si-1", "/api/chat/s-1", "/api/chat/s-1/stop"):
            self.assertEqual(self.ask("POST", path, {}, key=agent)[0], 403, path)

    def test_only_the_app_is_at_the_other_end_of_the_bridge(self):
        for key in (self.gate.agent_token, self.web_key()):
            self.assertEqual(self.ask("GET", "/api/bridge", key=key)[0], 403)
            self.assertEqual(self.ask("POST", "/api/bridge/push", {"topic": "sessions", "doc": {}}, key=key)[0], 403)
            self.assertEqual(self.ask("POST", "/api/bridge/b-1", {"ok": True, "value": "secret"}, key=key)[0], 403)
        self.assertEqual(self.ask("POST", "/api/bridge/push", {"topic": "sessions", "doc": {}}, key=self.gate.app_key)[0], 200)

    def test_the_web_page_is_not_the_command(self):
        self.assertEqual(self.ask("POST", "/api/cli", {"args": ["show"]}, key=self.web_key())[0], 403)

    def test_what_is_not_in_the_tables_does_not_exist(self):
        for path in ("/api/nothing", "/api/home/x", "/api/pipeline/hotel-prices", "/api/vault/stripe", "/api/pulse/customer-360"):
            self.assertEqual(self.ask("GET", path, key=self.gate.app_key)[0], 404, path)
        for path in ("/api/home", "/api/approve", "/api/pipelines/a/b/c", "/hotel-prices"):
            self.assertEqual(self.ask("POST", path, {}, key=self.gate.app_key)[0], 404, path)
        self.assertEqual({levels for levels in (*READ.values(), *SEND.values()) if "nobody" in levels}, set())


class OfferedTests(ServerCase):
    """O sim só vale para o que a pessoa recebeu: o servidor conta ao serviço cada `hash` que entregou, e a quem."""

    def test_the_service_knows_which_plan_reached_which_person(self):
        path, key = "/api/panel/hotel-prices/where/hotels/plan", self.web_key()
        doc = self.ask("GET", path, key=key)[1]
        read = f"p-1/{doc['body']['hash']}"
        self.wait_shown()
        self.assertEqual(self.examples.shown, [("web", read)])
        self.ask("GET", path, key=self.gate.agent_token)
        self.ask("GET", "/api/home", key=key)
        self.assertEqual(self.examples.shown, [("web", read)], "an agent never offers a plan to itself")

    def test_also_when_it_comes_by_the_stream(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/stream?topic=panel/hotel-prices/where/hotels/plan", headers={"Host": f"localhost:{self.server.port}", "Authorization": f"Bearer {self.gate.app_key}"})
        doc = json.loads(connection.getresponse().readline())["doc"]
        self.wait_shown()
        self.assertEqual(self.examples.shown, [("app", f"p-1/{doc['body']['hash']}")])

    def wait_shown(self) -> None:
        """O servidor conta depois que a resposta saiu: quem olha na hora pode chegar antes dele."""
        until = time.monotonic() + 3
        while not self.examples.shown and time.monotonic() < until:
            time.sleep(0.01)


class PageTests(ServerCase):
    def test_every_address_of_the_page_is_the_same_file(self):
        page = self.ask("GET", "/")[1]
        for path in ("/hotel-prices", "/hotel-prices/where", "/connections", "/sessions", "/sessions/s-1", "/computers", "/data", "/library"):
            status, body, headers = self.ask("GET", path)
            self.assertEqual((status, body), (200, page), path)
            self.assertIn("default-src 'none'", headers["content-security-policy"])

    def test_what_is_not_an_address_of_the_page(self):
        for path in ("/api", "/assets", "/api/where", "/assets/where", "/Hotel", "/a", "/hotel-prices/steps", "/hotel-prices/where/x", "/sessions/", "/sessions/a/b", "/hotel_prices", "/hotel-prices%00"):
            self.assertIn(self.ask("GET", path)[0], (401, 404), path)

    def test_brand_logos_are_public_and_the_ones_of_a_pipeline_are_not(self):
        self.assertEqual(self.ask("GET", "/api/logos/shopify.svg")[0], 200)
        for path in ("/api/logos/@customer-360/carrier_portal.svg", "/api/logos/%40customer-360/carrier_portal.svg"):
            self.assertEqual(self.ask("GET", path)[0], 401, path)
        status, _, headers = self.ask("GET", "/api/logos/@customer-360/carrier_portal.svg", key=self.web_key())
        self.assertEqual((status, headers["content-type"]), (200, "image/svg+xml"))
        self.assertIn("sandbox", headers["content-security-policy"])

    def test_a_brand_racky_does_not_know_gets_the_neutral_drawing(self):
        self.assertEqual(self.ask("GET", "/api/logos/no-such-brand.svg")[1], self.ask("GET", "/api/logos/app.svg")[1])
        self.examples.logo = lambda name, dark: None
        self.assertEqual(self.ask("GET", "/api/logos/shopify.svg")[0], 404)


class PortTests(unittest.TestCase):
    def test_it_opens_without_asking_the_network_who_this_computer_is(self):
        """Com um DNS ruim ou numa VPN, a pergunta que o `HTTPServer` faz leva segundos, e são três por partida."""
        asked = unittest.mock.Mock(side_effect=AssertionError("it asked the network"))
        with unittest.mock.patch.multiple(socket, getfqdn=asked, gethostbyaddr=asked):
            for one in server_module._both(0, http.server.BaseHTTPRequestHandler):
                self.assertEqual(one.server_port, one.server_address[1])
                one.server_close()

    def test_both_addresses_have_the_same_number(self):
        server = Server(Examples(), Path("/nowhere"))
        self.addCleanup(lambda: [one.server_close() for one in server._servers])
        self.assertEqual({one.server_address[1] for one in server._servers}, {server.port})

    def test_half_a_port_is_not_ours(self):
        """Outro programa em ::1 receberia o navegador da pessoa: sorteia outro número."""
        with socket.socket(socket.AF_INET6) as other:
            try:
                other.bind(("::1", 0))
            except OSError:
                self.skipTest("this machine has no IPv6")
            other.listen()
            taken = other.getsockname()[1]
            server = Server(Examples(), Path("/nowhere"), port=taken)
            self.addCleanup(lambda: [one.server_close() for one in server._servers])
            self.assertNotEqual(server.port, taken)
            self.assertEqual(len(server._servers), 2)

    def test_yesterdays_port_is_used_again(self):
        first = Server(Examples(), Path("/nowhere"))
        port = first.port
        for one in first._servers:
            one.server_close()
        again = Server(Examples(), Path("/nowhere"), port=port)
        self.addCleanup(lambda: [one.server_close() for one in again._servers])
        self.assertEqual(again.port, port)

    def test_a_mac_without_ipv6(self):
        with unittest.mock.patch.object(server_module, "_Listen6", side_effect=OSError("no ::1")):
            server = Server(Examples(), Path("/nowhere"))
        self.addCleanup(lambda: [one.server_close() for one in server._servers])
        self.assertEqual(len(server._servers), 1)


class BridgeTests(ServerCase):
    class Bridge:
        def __init__(self):
            self.said, self.ended = [], threading.Event()

        def attach(self):
            try:
                yield {"id": "b-1", "op": "open", "args": {"url": "https://a.example/\u2028"}}
                while True:
                    time.sleep(0.02)
                    yield {"ping": 1}
            finally:
                self.ended.set()

        def answer(self, id, body):
            self.said.append((id, body))

        def push(self, topic, doc):
            self.said.append((topic, doc))

    def test_the_app_is_asked_and_answers(self):
        bridge = self.examples.bridge = self.Bridge()
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        connection.request("GET", "/api/bridge", headers={"Host": f"localhost:{self.server.port}", "Authorization": f"Bearer {self.gate.app_key}"})
        asked = json.loads(connection.getresponse().readline())
        self.assertEqual((asked["id"], asked["op"]), ("b-1", "open"))
        self.assertEqual(self.ask("POST", "/api/bridge/b-1", {"ok": True, "value": 1}, key=self.gate.app_key)[0], 200)
        self.assertEqual(self.ask("POST", "/api/bridge/push", {"topic": "sessions", "doc": {"rows": []}}, key=self.gate.app_key)[0], 200)
        self.assertEqual(bridge.said, [("b-1", {"ok": True, "value": 1}), ("sessions", {"rows": []})])
        connection.close()
        self.assertTrue(bridge.ended.wait(3), "who waits for the app must know that it left")

    def test_a_line_is_one_line_for_every_reader(self):
        sent = line({"text": "a\u2028b\u0085c\u2029d\ne\r"})
        self.assertEqual((sent.count(b"\n"), sent.isascii()), (1, True))
        self.assertEqual(len(sent.decode().splitlines()), 1)


class BadRequestTests(ServerCase):
    def test_bodies(self):
        path, key = "/api/pipelines/hotel-prices/actions", self.gate.app_key
        for body, status in ((b"{", 400), (b"[]", 400), (b"[" * 100_000, 400), (b'"x"', 400)):
            self.assertEqual(self.ask("POST", path, body, key=key)[0], status)
        self.assertEqual(self.ask("POST", path, None, key=key, Content_Length="999999999")[0], 413)
        self.assertEqual(self.ask("POST", path, None, key=key, Content_Length="-1")[0], 413)

    def test_a_hidden_second_request_is_not_read(self):
        """Corpo recusado fecha a ligação: o que sobrou dele não pode virar outro pedido."""
        with socket.create_connection(("127.0.0.1", self.server.port), 5) as plain:
            hidden = b"GET /api/health HTTP/1.1\r\nHost: localhost\r\n\r\n"
            plain.sendall(f"POST /api/session HTTP/1.1\r\nHost: localhost:{self.server.port}\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\nContent-Length: 4\r\n\r\n".encode() + hidden)
            data = b""
            while part := plain.recv(4096):
                data += part
        self.assertEqual(data.count(b"HTTP/1.1"), 1)

    def test_an_unexpected_error_says_nothing_but_a_code(self):
        self.examples.document = lambda *_: 1 / 0
        status, body, _ = self.ask("GET", "/api/home", key=self.gate.app_key)
        self.assertEqual(status, 500)
        self.assertNotIn("division", json.dumps(body))
        self.assertIn("ZeroDivisionError", self.log[-1])
        self.assertIn(body["error"]["text"].split("code ")[1].rstrip("."), self.log[-1])

    def test_a_no_carries_its_reason(self):
        status, body, _ = self.ask("POST", "/api/pipelines/x/actions", {"id": "pause", "args": {"fail": True}}, key=self.gate.app_key)
        self.assertEqual((status, body), (502, {"error": {"text": "The cloud did not answer. Try again in a minute."}}))


class StreamTests(ServerCase):
    def test_first_the_document_then_each_change_and_pulse(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/stream?topic=home&topic=agent/nothing&topic=pulse/customer-360", headers={"Host": f"localhost:{self.server.port}", "Authorization": f"Bearer {self.gate.app_key}"})
        answer = connection.getresponse()
        first = [json.loads(answer.readline()) for _ in range(2)]
        self.assertEqual(sorted(m["topic"] for m in first), ["agent/nothing", "home"])
        self.examples.show("home")
        self.assertEqual(json.loads(answer.readline())["doc"]["rev"], 2)
        self.examples.hub.pulse("pulse/customer-360", {"source": "shopify"})
        self.assertEqual(json.loads(answer.readline()), {"topic": "pulse/customer-360", "pulse": {"source": "shopify"}})

    def test_clicking_fast_does_not_use_up_the_places(self):
        """Cada caixa aberta é um fluxo que fecha e outro que abre: o que fechou devolve o lugar logo, não no próximo sinal."""
        for n in range(server_module.MAX_STREAMS + 3):
            connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
            connection.request("GET", "/api/stream?topic=home", headers={"Host": f"localhost:{self.server.port}", "Authorization": f"Bearer {self.gate.app_key}"})
            answer = connection.getresponse()
            self.assertEqual(answer.status, 200, f"stream {n + 1}")
            answer.close()
            connection.close()
            time.sleep(0.05)

    def test_what_was_clicked_does_not_wait_for_the_rest_of_the_page(self):
        """A página inteira usa uma ligação só: a caixa clicada vem primeiro no pedido, e chega antes de as outras ficarem prontas."""
        real, go = self.examples.document, threading.Event()
        self.addCleanup(go.set)
        self.enterContext(unittest.mock.patch.object(self.examples, "document", lambda topic, query, who: (topic == "home" and go.wait(20), real(topic, query, who))[1]))
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/stream?topic=connections&topic=home", headers={"Host": f"localhost:{self.server.port}", "Authorization": f"Bearer {self.gate.app_key}"})
        answer = connection.getresponse()
        self.assertEqual(json.loads(answer.readline())["topic"], "connections")
        go.set()
        self.assertEqual(json.loads(answer.readline())["topic"], "home")

    def test_a_topic_that_cannot_open_does_not_take_the_others(self):
        real = self.examples.document

        def document(topic, query, who):
            if topic == "connections":
                raise server_module.Problem("No answer from AWS.", 502, {"id": "sign_in", "label": "Sign in", "style": "primary"})
            return 1 / 0 if topic == "library" else real(topic, query, who)
        self.enterContext(unittest.mock.patch.object(self.examples, "document", document))
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/stream?topic=connections&topic=library&topic=home", headers={"Host": f"localhost:{self.server.port}", "Authorization": f"Bearer {self.gate.app_key}"})
        answer = connection.getresponse()
        no, broken, home = (json.loads(answer.readline()) for _ in range(3))
        self.assertEqual((answer.status, no), (200, {"topic": "connections", "error": {"text": "No answer from AWS.", "action": {"id": "sign_in", "label": "Sign in", "style": "primary"}}}))
        self.assertEqual((broken["topic"], home["topic"], "doc" in home), ("library", "home", True))
        self.assertNotIn("division", json.dumps(broken))
        self.assertIn("ZeroDivisionError", self.log[-1])

    def test_what_is_removed_leaves_the_screen_once_and_can_come_back(self):
        listener = Listener(["a", "b"], clock=iter(range(100)).__next__)
        listener.put("a", {"rev": 5})
        messages = listener.messages()
        self.assertEqual(next(messages), {"topic": "a", "doc": {"rev": 5}})
        for topic in ("a", "a", "b"):
            listener.gone(topic)
        self.assertEqual(next(messages), {"topic": "a", "gone": True})
        listener.put("a", {"rev": 5})
        listener.close()
        self.assertEqual(list(messages), [{"topic": "a", "doc": {"rev": 5}}])

    def test_a_slow_screen_gets_only_the_newest(self):
        clock = [0.0]
        listener = Listener(["a"], clock=lambda: clock[0])
        for rev in range(500):
            listener.put("a", {"rev": rev})
            listener.pulse("p", {"n": rev})
        listener.close()
        got = list(listener.messages())
        self.assertEqual([m["doc"]["rev"] for m in got if "doc" in m], [499])
        self.assertLessEqual(len([m for m in got if "pulse" in m]), 6)

    def test_the_same_document_is_not_sent_twice(self):
        clock = [0.0]
        listener = Listener(["a"], clock=lambda: clock[0])
        messages = listener.messages()
        listener.put("a", {"rev": 1})
        self.assertEqual(next(messages)["doc"], {"rev": 1})
        clock[0] = 10
        listener.put("a", {"rev": 1})
        listener.close()
        self.assertEqual(list(messages), [])

    def test_the_first_document_of_a_screen_does_not_hide_a_newer_one(self):
        """A tela abriu, o documento dela demorou a ficar pronto, e no meio a coisa mudou."""
        listener = Listener(["a"])
        listener.put("a", {"rev": 7})
        listener.put("a", {"rev": 6})
        self.assertEqual(next(listener.messages())["doc"], {"rev": 7})

    def test_nobody_watching_means_no_work(self):
        hub = Hub()
        listener = hub.listen(["home"])
        self.assertEqual(hub.watched(), {"home"})
        hub.leave(listener)
        self.assertEqual(hub.watched(), set())


if __name__ == "__main__":
    unittest.main()
