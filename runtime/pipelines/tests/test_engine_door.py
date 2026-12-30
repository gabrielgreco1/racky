"""A porta: só responde 200 depois que a fila guardou, e só abre para quem prova quem é."""

from __future__ import annotations

import hmac
import json
import unittest
from pathlib import Path

from racky import model
from racky.engine.core import WebRequest
from racky.engine.kit import digest
from tests.test_engine_world import AT, FILES, KEY, ORDERS, TOKEN, World, box, source

ORDER = {"id": 1, "status": "paid"}


class Receiving(unittest.TestCase):
    def setUp(self):
        self.world = World(self, ORDERS)

    def ask(self, path: str = f"/in/shop/{KEY}", body: bytes = b"{}", method: str = "POST", **headers: str) -> int:
        return self.world.engine.receive(WebRequest(method, path, {}, {"x-token": TOKEN, **headers}, body)).status

    def test_a_webhook_costs_one_message_and_nothing_else(self):
        self.world.send("shop", ORDER, type="orders/create")
        self.world.faults.restart()  # a segunda em diante: a chave e o segredo já estão na memória
        self.assertEqual(self.world.send("shop", ORDER, type="orders/create").status, 200)
        self.assertEqual(dict(self.world.faults.names), {"queue.send": 1})

    def test_nothing_is_said_to_strangers(self):
        for path in ("/", "/in/shop", f"/in/shop/{'x' * 32}", f"/in/other/{KEY}", f"/in/shop/{KEY}/more", f"/in/orders/{KEY}"):
            self.assertEqual(self.ask(path), 404, path)
        self.assertEqual(self.ask(**{"x-token": "wrong"}), 401)
        self.assertEqual(self.world.place.queue.waiting, [])
        self.world.minutes()
        self.assertEqual((self.world.count(), self.world.incidents()), ({"refused": 1}, {}))

    def test_too_big(self):
        self.assertEqual(self.ask(body=b" " * (1024 * 1024 + 1)), 413)
        self.assertEqual(self.ask(body=b" " * (1024 * 1024)), 200)

    def test_asking_if_the_address_exists_brings_nothing(self):
        self.assertEqual((self.ask(method="HEAD"), self.world.place.queue.waiting), (200, []))

    def test_the_queue_is_down_so_the_app_must_send_again(self):
        self.world.faults.plan = lambda n, name, write: "fail" if name == "queue.send" else None
        answer = self.world.send("shop", ORDER, type="orders/create")
        self.assertEqual((answer.status, answer.headers), (503, {"retry-after": "30"}))
        self.world.faults.restart()
        self.world.send("shop", ORDER, type="orders/create")
        self.world.settle()
        self.assertEqual(len(self.world.box.rows("orders")), 1)

    def test_an_app_nobody_knows_proves_itself_the_way_the_node_says(self):
        library = Path(model.__file__).parent / "library" / "webhook"
        files = {f"connectors/webhook/{name}": (library / name).read_text() for name in ("connector.json", "connector.py")}
        chosen = {"signature": {"scheme": "hmac", "header": "x-proof", "encoding": "hex"}, "type": "header:x-event", "id": "body:number", "time": "body:when"}
        world = World(self, [source("bell", "webhook", connection="bell", config={**chosen, "key": ["number"]}), box("calls", "bell", key=["number"])],
                      files=files, secrets={"bell": {"provider": "webhook", "kind": "key", "fields": {}}})
        body = json.dumps({"number": "n-7", "when": "2033-05-18T03:00:00Z", "said": "hi"}).encode()

        def ask(**headers: str) -> int:
            return world.engine.receive(WebRequest("POST", f"/in/bell/{KEY}", {}, {"x-event": "call.made", **headers}, body)).status
        self.assertEqual((ask(**{"x-webhook-secret": TOKEN}), ask(**{"x-proof": hmac.new(TOKEN.encode(), body, "sha256").hexdigest()})), (401, 200))
        [message] = [json.loads(json.dumps(one.body)) for one in world.place.queue.receive(5, 1)]
        self.assertEqual((message["id"], message["type"], message["at"] < AT), ("n-7", "call.made", True))

    def test_nothing_that_opens_a_door_is_kept(self):
        self.world.engine.receive(WebRequest("POST", f"/in/shop/{KEY}", {"sig": "s1", "page": "2"}, {
            "X-Token": TOKEN, "Authorization": "Bearer s2", "Cookie": "s3", "X-Hub-Signature-256": "s4", "X-Type": "orders/create", "X-Id": "e1"}, json.dumps(ORDER).encode()))
        self.world.settle()
        kept = [data for data, _ in self.world.place.files.all.values()] + [row.text.encode() for row in self.world.state.all.values()]
        for secret in (TOKEN, "s1", "s2", "s3", "s4", KEY):
            self.assertFalse([one for one in kept if f'"{secret}"'.encode() in one or secret == KEY and KEY.encode() in one], secret)
        raw = json.loads(self.world.place.files.all["raw/shop/2033-05-18/e1.json"][0])
        self.assertEqual((raw["body"], raw["query"], raw["address"]), (ORDER, {"page": "2"}, "/in/shop"))
        self.assertEqual(self.world.state.dump("trace")[digest("raw/shop/2033-05-18/e1.json")]["address"], "/in/shop")

    def test_an_app_that_counts_from_one_again(self):
        """O Google Calendar numera os avisos de cada canal, e um canal dura uma semana: o aviso 1 do canal novo não é o do antigo."""
        shop = json.loads(FILES["connectors/shop/connector.json"])
        shop["receives"]["id"] = "header:x-channel + header:x-number"
        world = World(self, [source("shop"), box("log", "shop", how="append")], files={"connectors/shop/connector.json": json.dumps(shop)})
        for channel, number in (("a", "1"), ("a", "2"), ("a", "2"), ("b", "1"), ("b", None), ("b", None)):
            headers = {"X-Token": TOKEN, "X-Type": "orders/create", "X-Channel": channel, **({"X-Number": number} if number else {})}
            world.engine.receive(WebRequest("POST", f"/in/shop/{KEY}", {}, headers, b'{"id": 1}'))
        world.minutes()
        self.assertEqual((world.count()["events"], world.count()["repeated"]), (4, 2))

    def test_an_id_that_looks_like_a_path(self):
        for id in ("../../code/x", "a/b", "a:b", "a" * 900, "é"):
            self.world.send("shop", {"id": id[:20], "status": "paid"}, type="orders/create", id=id)
        self.world.settle()
        self.assertEqual(len(self.world.box.rows("orders")), 5)
        self.assertEqual({name.count("/") for name in self.world.place.files.all if name.startswith("raw/")}, {3})

    def test_forms_and_half_an_emoji(self):
        form = {"x-token": TOKEN, "content-type": "application/x-www-form-urlencoded", "x-type": "orders/create"}
        self.world.engine.receive(WebRequest("POST", f"/in/shop/{KEY}", {}, form, b"id=7&status=paid&note="))
        self.ask(body=b'{"id": 8, "status": "cut \\ud83d"}', **{"x-type": "orders/create"})
        self.world.settle()
        self.assertEqual([(row["order_id"], row["status"]) for row in self.world.box.rows("orders")], [("7", "paid"), ("8", "cut ?")])

    def test_the_time_is_never_in_the_future(self):
        event = lambda time: self.world.engine.door.event(self.world.engine.pipeline.node("shop"), WebRequest("POST", "/", {}, {"x-time": time}))["at"]
        self.assertEqual(event("2033-05-18T03:00:00.250Z"), AT - 3600 + 0.25)
        self.assertEqual((event("2099-01-01T00:00:00Z"), event("yesterday"), event("")), (AT, AT, AT))
        before = event("2033-05-18T03:00:00Z")  # o app só manda segundos: no mesmo segundo vale quem chegou depois
        self.world.clock.pass_time(1)
        self.assertLess(AT - 3600, before)
        self.assertLess(before, event("2033-05-18T03:00:00Z"))
        self.assertLess(event("2033-05-18T03:00:00Z"), AT - 3599)

    def test_a_secret_changed_while_the_program_was_on(self):
        self.world.send("shop", ORDER)
        self.world.place.secrets.all["webhook-shop"] = json.dumps({"key": KEY, "address": "x", "secret": ["new one"]})
        self.assertEqual(self.ask(), 200)  # ainda está na memória
        self.world.clock.pass_time(31)
        self.assertEqual(self.ask(**{"x-token": "new one"}), 200)
        self.assertEqual(self.ask(), 401)

    def test_what_is_missing_on_our_side_shows_on_the_card(self):
        self.world.place.secrets.all["webhook-shop"] = json.dumps({"key": KEY, "address": "x"})
        self.assertEqual(self.ask(), 500)
        self.world.minutes()
        self.assertEqual(self.world.state.dump("node")["shop"]["door"], "The signing secret is missing.")
        self.world.place.secrets.all["webhook-shop"] = json.dumps({"key": KEY, "address": "x", "secret": [TOKEN]})
        self.world.clock.pass_time(300)
        self.world.send("shop", ORDER, type="orders/create")
        self.world.minutes()
        self.assertEqual(self.world.state.dump("node")["shop"]["door"], "")


class Registering(unittest.TestCase):
    CODE = '''
def register(ctx, address):
    ctx.log(f"registered {address}")
    return {"id": "hook-1", "secret": ctx.config["secret"]}

def unregister(ctx, registered):
    ctx.log(f"took {registered['id']} away")
'''

    def world_with(self, how: str) -> World:
        app = {"racky": 1, "app": "store", "title": "Store", "logo": "x", "settings": [{"name": "secret", "title": "Secret"}],
               "gives": {"orders": {"key": ["id"], "fields": {"id": {"type": "id"}}}},
               "receives": {"signature": {"scheme": "token", "header": "x-token"}, "register": how}}
        return World(self, [source("store", config={"secret": "from the app"}), box("orders", "store", key=["id"])], files={
            "connectors/store/connector.json": json.dumps(app), "connectors/store/connector.py": self.CODE})

    def test_the_connector_registers_the_address(self):
        world = self.world_with("api")
        world.place.secrets.all.clear()
        address = world.engine.register("store", "https://hooks.test/")
        path = address.removeprefix("https://hooks.test")
        self.assertRegex(path, r"^/in/store/[\w-]{32}$")
        hook = {"x-token": "from the app"}
        self.assertEqual(world.engine.receive(WebRequest("POST", path, {}, hook, b'{"id": 1}')).status, 200)
        self.assertEqual(world.engine.register("store", "https://hooks.test"), address)  # publicar de novo não troca nada
        self.assertEqual(json.loads(world.place.secrets.all["webhook-store"])["secret"], ["from the app"])
        world.nodes[0]["config"]["secret"] = "a new one"
        world.restart().register("store", "https://hooks.test")
        for token in ("a new one", "from the app"):  # há aviso no caminho assinado com o segredo de antes
            self.assertEqual(world.engine.receive(WebRequest("POST", path, {}, {"x-token": token}, b'{"id": 2}')).status, 200)
        world.engine.unregister("store")
        self.assertEqual(json.loads(world.place.secrets.all["webhook-store"]), {"key": path.split("/")[-1], "address": address})
        self.assertEqual([job["do"] for job in world.code.jobs], ["register", "register", "register", "unregister"])

    def test_an_app_that_tells_its_secret_in_the_first_request(self):
        app = json.dumps({**json.loads(FILES["connectors/chat/connector.json"]), "receives": {"signature": {"scheme": "notion"}, "register": "hand"}})
        world = World(self, [source("chat"), box("contacts", "chat", key=["phone"])], files={"connectors/chat/connector.json": app})
        world.place.secrets.all["webhook-chat"] = json.dumps({"key": KEY, "address": f"https://x.test/in/chat/{KEY}"})

        def ask(body: dict, sign: str = "") -> int:
            data = json.dumps(body).encode()
            headers = {"x-notion-signature": "sha256=" + hmac.new(sign.encode(), data, "sha256").hexdigest()} if sign else {}
            return world.engine.receive(WebRequest("POST", f"/in/chat/{KEY}", {}, headers, data)).status
        other = world.another()
        self.assertEqual(other.receive(WebRequest("HEAD", f"/in/chat/{KEY}", {}, {}, b"")).status, 200)  # leu o cofre antes de haver segredo
        self.assertEqual(ask({"verification_token": "the-first-secret"}), 200)
        other.receive(WebRequest("POST", f"/in/chat/{KEY}", {}, {}, b'{"verification_token": "of-a-late-stranger"}'))
        self.assertEqual(ask({"phone": "+5511987654321", "text": "hi"}, "the-first-secret"), 200)
        ask({"verification_token": "of-a-stranger"})  # quem descobre o endereço não troca o segredo
        self.assertEqual(json.loads(world.place.secrets.all["webhook-chat"])["secret"], ["the-first-secret"])
        self.assertEqual(ask({"phone": "+5511987654321", "text": "bad"}, "of-a-stranger"), 401)
        world.settle()
        self.assertEqual([row["last_message"] for row in world.box.rows("contacts")], ["hi"])

    def test_registered_by_hand(self):
        world = self.world_with("hand")
        self.assertEqual(world.engine.register("store", "https://hooks.test"), f"https://hooks.test/in/store/{KEY}")
        self.assertEqual(world.code.jobs, [])


if __name__ == "__main__":
    unittest.main()
