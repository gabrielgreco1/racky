import base64
import dataclasses
import hashlib
import hmac
import json
import types
import unittest

from racky import model, values
from racky.connect import signatures
from racky.engine import worker
from racky.engine.door import Door, WebRequest
from tests.library_case import LibraryCase

NOW = 1798027200  # 23/12/2026, 12:00 UTC
STANDARD = {"scheme": "hmac", "header": "webhook-signature", "prefix": "v1,", "encoding": "base64", "key": "base64",
            "signs": "{header:webhook-id}.{time}.{body}", "time": "header:webhook-timestamp"}
FIELDS = {
    "order_id": {"from": "id", "type": "id", "needed": True},
    "email": {"from": "customer.email", "type": "email"},
    "total": {"type": "money", "needed": True},
    "paid_at": {"from": "paidAt", "type": "time"},
    "event": {"from": "_body.type", "type": "text"},
}


class WebhookTests(LibraryCase):
    app = "webhook"

    def arrive(self, body=b"", headers=None, query=None, **config):
        """O aviso como sai da porta. `signature`, `type`, `id` e `time` da pessoa tomam o lugar dos de connector.json."""
        chosen = {name: config[name] for name in ("signature", "type", "id", "time") if name in config}
        self.receives = {**(self.connector().receives or {}), **chosen}
        pipeline = types.SimpleNamespace(connectors={"webhook": dataclasses.replace(self.connector(), receives=self.receives)})
        door = Door(types.SimpleNamespace(kit=types.SimpleNamespace(now=lambda: NOW), pipeline=pipeline))
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.request = WebRequest("POST", "/in/orders/key", query or {}, headers or {}, data)
        return door.event(model.Node(id="orders", title="Orders", kind="source", connector="webhook", webhook=True), self.request)

    def read(self, body=b"", headers=None, query=None, **config):
        return self.call("rows", event=self.arrive(body, headers, query, **config), config=config)

    def sent(self, name, **config):
        """As linhas de um exemplo, já com os tipos."""
        sample = self.sample(f"{name}.json")
        return self.good(self.read(sample["body"], sample["headers"], **config)).raw("events")

    def stopped(self, got, *parts):
        self.assertEqual(got.error and got.error["kind"], "stop", got.error)
        for part in parts:
            self.assertIn(part, got.error["text"])

    # As linhas -------------------------------------------------------------------------------------------------------------------
    def test_a_message_becomes_a_row(self):
        self.assertEqual(self.sent("order-paid", list="data", key="order_id", fields=FIELDS), [{
            "order_id": "ord_1042", "email": "ana@example.com", "total": "249.90", "paid_at": "2026-12-23T11:59:58Z",
            "event": "order.paid"}])

    def test_one_row_per_item_of_a_list(self):
        fields = {"order_id": {"from": "_body.data.id", "type": "id"}, "sku": {"type": "id"}, "quantity": {"type": "integer"},
                  "message": {"from": "_headers.webhook-id", "type": "id"}}
        same = {"order_id": "ord_1042", "message": "msg_2KWPBgLlAfxdpx2AI54pPJ85f4W"}
        self.assertEqual(self.sent("order-paid", list="data.lines", key=["order_id", "sku"], fields=fields),
                         [{**same, "sku": "A-1", "quantity": 2}, {**same, "sku": "B-7", "quantity": 1}])

    def test_without_columns_it_goes_as_it_came(self):
        self.assertEqual(self.sent("order-paid", key="order_id"), [self.sample("order-paid.json")["body"]])
        self.assertEqual(self.sent("order-deleted", deletes="order.deleted", list="data"), [{"id": "ord_1042", "_deleted": True}])

    def test_a_deleted_row_needs_only_the_key(self):
        row = {"order_id": "ord_1042", "event": "order.deleted", "_deleted": True}
        self.assertEqual(self.sent("order-deleted", list="data", key="order_id", fields=FIELDS, deletes=["order.deleted"]), [row])
        strange = {"type": "order.deleted", "data": {"total": "x"}}
        got = self.read(strange, list="data", key="order_id", fields=FIELDS, deletes="order.deleted")
        self.stopped(got, '"order_id" is missing')

    def test_only_the_events_you_want(self):
        ping = {"type": "ping", "data": {}}
        config = {"list": "data", "key": "order_id", "fields": FIELDS, "events": "order.paid, order.refunded", "deletes": "order.deleted"}
        self.assertEqual(self.good(self.read(ping, **config)).raw("events"), [])
        self.assertEqual([len(self.sent(name, **config)) for name in ("order-paid", "order-deleted")], [1, 1])
        self.stopped(self.read(ping, **{**config, "events": ""}), '"order_id" is missing')  # sem a lista, nada some calado

    def test_what_cannot_be_read(self):
        order = {"id": "1", "total": "249.90", "customer": {"email": "ana at example"}}
        got = self.good(self.read(order, key="order_id", fields=FIELDS))
        self.assertNotIn("email", got.raw("events")[0])  # um e-mail torto não segura uma compra
        self.assertIn('"email" was left out', got.log[0])
        self.stopped(self.read({**order, "total": "about ten"}, key="order_id", fields=FIELDS), '"total" could not be read', "about ten")
        self.stopped(self.read({"id": "1"}, key="order_id", fields=FIELDS), '"total" is missing')
        loose = {"day": {"type": "date"}, "total": {"type": "money"}}
        self.stopped(self.read({"day": "someday"}, key="day", fields=loose), '"day" could not be read')
        self.stopped(self.read({"total": 1}, key="day", fields=loose), '"day" is missing')

    def test_every_shape_of_message(self):
        form, one = {"content-type": "application/x-www-form-urlencoded"}, {"id": {"type": "id"}}
        self.assertEqual(self.good(self.read(b"id=7&name=Ana+Souza", form, fields=one)).raw("events"), [{"id": "7"}])
        self.assertEqual(self.good(self.read([{"id": 1}, {"id": 2}], fields=one)).raw("events"), [{"id": "1"}, {"id": "2"}])
        self.assertEqual(self.good(self.read(b"", query={"id": "9"}, fields=one)).raw("events"), [{"id": "9"}])  # tudo no endereço
        self.assertEqual(self.good(self.read({"ids": [1, 2]}, list="ids")).raw("events"), [{"value": 1}, {"value": 2}])
        self.assertEqual(self.good(self.read({"data": []}, list="data")).raw("events"), [])
        batch = {"events": [{"data": {"id": 1}}, {"data": {"id": 2}}]}
        self.assertEqual(self.good(self.read(batch, list="events[].data", fields=one)).raw("events"), [{"id": "1"}, {"id": "2"}])

    def test_messages_without_rows(self):
        self.stopped(self.read(b"<order><id>1</id></order>"), "not JSON", "<order>")
        self.stopped(self.read({"id": 1, "payload": {}}, list="data"), 'nothing in "data"', "id, payload")
        self.stopped(self.read([1], list="data"), 'nothing in "data"')

    def test_settings_that_are_not_right(self):
        for fields, *parts in (({"Order ID": {"type": "id"}}, '"Order ID"'), ({"id": "id"}, '"id"'),
                               ({"id": {"type": "code"}}, "id.type", "code"), ({"total": {"type": "money"}}, '"key" has "id"')):
            self.stopped(self.read({"id": 1}, key="id", fields=fields), *parts)

    # O mapa proposto ---------------------------------------------------------------------------------------------------------------
    def learn(self, *samples):
        return worker._module(str(self.folder), "connector.py").learn(list(samples))

    def test_learns_the_columns_from_the_first_messages(self):
        first = self.sample("order-paid.json")["body"]
        second = {**first, "data": {**first["data"], "id": "ord_1043", "total": "80.00", "paidAt": "2026-12-23T12:10:00Z"}}
        found = self.learn(first, second)
        self.assertEqual((found["list"], found["key"], found["unclear"]), ("data", ["id"], []))
        self.assertEqual({name: field["type"] for name, field in found["fields"].items()}, {
            "id": "id", "customer_name": "text", "customer_email": "email", "total": "money", "currency": "currency", "paid_at": "time",
            "lines": "json"})
        config = {name: found[name] for name in ("list", "key", "fields")}  # o que ela propõe serve como está
        self.assertEqual(self.sent("order-paid", **config)[0]["customer_email"], "ana@example.com")

    def test_learns_where_the_row_is(self):
        order = {"id": 1, "total": 9.9}
        for path, message in (("data.object", {"id": "evt_1", "data": {"object": order}}), ("payload", {"event": "x", "payload": order})):
            found = self.learn(message)
            self.assertEqual((found["list"], list(found["fields"])), (path, ["id", "total"]))
        for messages in ([{**order, "customer": {"id": 7}}], [{"data": order}, {"data": [order]}], []):
            self.assertNotIn("list", self.learn(*messages))

    # A prova -----------------------------------------------------------------------------------------------------------------------
    def proved(self, secret, headers, body=b'{"id":1}', **config):
        event = self.arrive(body, headers, **config)
        signatures.verify(self.receives, self.request, {"webhook_secret": secret}, NOW)
        self.assertNotIn(secret, values.dumps(event))
        return event

    def refused(self, *given, **config):
        with self.assertRaises(signatures.Refused):
            self.proved(*given, **config)

    def test_a_secret_header(self):
        self.proved("invented-long-text", {"X-Webhook-Secret": "invented-long-text"})
        self.refused("invented-long-text", {"X-Webhook-Secret": "another"})
        self.refused("invented-long-text", {})
        chosen = {"scheme": "token", "header": "authorization", "prefix": "Bearer "}
        self.proved("invented-long-text", {"Authorization": "Bearer invented-long-text"}, signature=chosen)
        self.refused("invented-long-text", {"X-Webhook-Secret": "invented-long-text"}, signature=chosen)

    def test_a_signature(self):
        body = b'{"id":1}'
        for hash, encoding in (("sha1", "hex"), ("sha256", "base64"), ("sha512", "hex")):
            digest = hmac.new(b"invented", body, hash).digest()
            written = digest.hex() if encoding == "hex" else base64.b64encode(digest).decode()
            chosen = {"scheme": "hmac", "header": "x-shop-hmac", "hash": hash, "encoding": encoding, "prefix": f"{hash}="}
            self.proved("invented", {"X-Shop-Hmac": f"{hash}={written}"}, signature=chosen)
            self.refused("invented", {"X-Shop-Hmac": f"{hash}={written}"}, b'{"id":2}', signature=chosen)
            self.refused("other", {"X-Shop-Hmac": f"{hash}={written}"}, signature=chosen)

    def test_a_user_and_a_password(self):
        headers = {"Authorization": "Basic " + base64.b64encode(b"racky:invented").decode()}
        self.proved("racky:invented", headers, signature={"scheme": "basic"})
        self.refused("racky:other", headers, signature={"scheme": "basic"})

    def test_standard_webhooks(self):
        """O id, a hora da tentativa e o corpo assinados com um segredo em base64."""
        sample, key = self.sample("order-paid.json"), base64.b64encode(b"an invented key").decode()
        body, id = json.dumps(sample["body"]).encode(), sample["headers"]["webhook-id"]

        def headers(sent):
            mine = hmac.new(b"an invented key", f"{id}.{sent}.".encode() + body, hashlib.sha256).digest()
            return {"webhook-id": id, "webhook-timestamp": str(sent), "webhook-signature": f"v1a,x v1,{base64.b64encode(mine).decode()}"}
        event = self.proved(f"whsec_{key}", headers(NOW - 60), body, signature=STANDARD)
        self.assertEqual((event["id"], event["type"], int(event["at"])), (id, "order.paid", 1798027198))  # a hora em que aconteceu
        self.refused(f"whsec_{key}", headers(NOW - 3600), body, signature=STANDARD)  # um aviso antigo, copiado
        self.refused(f"whsec_{key}", {**headers(NOW - 60), "webhook-id": "msg_other"}, body, signature=STANDARD)

    def test_the_name_the_id_and_the_time_of_other_apps(self):
        body = {"event": {"name": "paid", "at": 1798027000}, "delivery": 55}
        event = self.arrive(body, {"X-Topic": "orders/paid"}, type="header:x-topic", id="body:delivery", time="body:event.at")
        self.assertEqual((event["type"], event["id"], int(event["at"])), ("orders/paid", "55", 1798027000))
        same = [self.arrive(body)["id"] for _ in range(2)]
        self.assertEqual((same[0], len(same[0])), (same[1], 64))  # sem id, o mesmo conteúdo é o mesmo aviso

    def test_the_connection(self):
        self.assertEqual(self.good(self.call("test")).value, {"account": "Webhook"})


del LibraryCase

if __name__ == "__main__":
    unittest.main()
