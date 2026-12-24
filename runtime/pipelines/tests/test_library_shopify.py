"""Shopify contra uma loja de mentira, que guarda os objetos com os nomes da API e devolve só o que a consulta pede."""
import re
import unittest
from decimal import Decimal
from unittest import mock

from racky.engine import worker
from tests.helpers import FakeServer
from tests.library_case import LibraryCase

ACCESS = {"values": {"shop": "acme"}, "headers": {"X-Shopify-Access-Token": "test"}}
ADDRESS = "https://pipes.example.com/in/shopify/k1"
ORDER, CUSTOMER, REFUND = 5824360906931, 7309412532403, 912345678901
TWO = {"attempt": 50, "tables": ["orders"]}  # páginas de dois: a cada tentativa o conector pede uma menor


def bag(amount):
    return {"shopMoney": {"amount": amount, "currencyCode": "BRL"}, "presentmentMoney": {"amount": amount, "currencyCode": "BRL"}}


def refund():
    return {
        "id": f"gid://shopify/Refund/{REFUND}", "legacyResourceId": str(REFUND), "order": {"legacyResourceId": str(ORDER)},
        "totalRefundedSet": bag("196.45"), "note": "Came with a torn strap", "processedAt": "2026-12-22T13:12:39Z",
    }


def line(sku="BAG-01"):
    return {"sku": sku, "title": "Canvas bag", "quantity": 2, "originalUnitPriceSet": bag("196.45")}


def sent(status, *numbers):
    return {"status": status, "trackingInfo": [{"number": number} for number in numbers]}


def order(**changes):
    """O pedido de `samples/orders-updated.json`, como a API o mostra."""
    return {
        "id": f"gid://shopify/Order/{ORDER}", "legacyResourceId": str(ORDER), "name": "#1042", "email": "ana.souza@example.com",
        "phone": None, "customer": {"legacyResourceId": str(CUSTOMER)}, "displayFinancialStatus": "PARTIALLY_REFUNDED",
        "displayFulfillmentStatus": "FULFILLED", "totalPriceSet": bag("412.9"), "currentTotalPriceSet": bag("216.45"),
        "subtotalPriceSet": bag("392.9"), "totalShippingPriceSet": bag("20.0"), "totalTaxSet": bag("0.0"), "totalDiscountsSet": bag("0.0"),
        "currencyCode": "BRL", "shippingAddress": {"city": "São Paulo", "countryCodeV2": "BR"}, "sourceName": "web",
        "tags": ["vip", "wholesale"], "test": False, "processedAt": "2026-12-20T18:00:26Z", "cancelledAt": None,
        "updatedAt": "2026-12-22T13:12:40Z", "refunds": [refund()], "lines": [line()],
        "fulfillments": [sent("SUCCESS", "AA123456785BR")], **changes,
    }


def customer():
    """O cliente de `samples/customers-update.json`, como a API o mostra."""
    return {
        "id": f"gid://shopify/Customer/{CUSTOMER}", "legacyResourceId": str(CUSTOMER), "firstName": "Ana", "lastName": "Souza",
        "defaultEmailAddress": {"emailAddress": "ana.souza@example.com"}, "defaultPhoneNumber": {"phoneNumber": "+5511987654321"},
        "defaultAddress": {"city": "Campinas", "countryCodeV2": "BR"}, "createdAt": "2026-12-20T17:58:03Z",
        "updatedAt": "2026-12-21T12:10:11Z",
    }


def many(times):
    return [order(legacyResourceId=str(i + 1), updatedAt=when, refunds=[]) for i, when in enumerate(times)]


def select(query):
    """A consulta em árvore, `(apelido, nome, campos)`: só o pedaço do GraphQL que o conector usa."""
    words = re.findall(r"\.\.\.|\w+|[{}():]", re.sub(r"\([^)]*\)", "", query))
    fragments, found = {}, None

    def fields():
        inside = []
        words.pop(0)
        while words[0] != "}":
            alias = name = words.pop(0)
            if name == "...":
                inside.append(("...", words.pop(0), None))
                continue
            if words[0] == ":":
                words.pop(0)
                name = words.pop(0)
            inside.append((alias, name, fields() if words[0] == "{" else None))
        words.pop(0)
        return inside
    while words:
        if words.pop(0) == "fragment":
            name = words.pop(0)
            del words[:2]
            fragments[name] = fields()
        else:
            found = fields()
    return found, fragments


def show(thing, fields, fragments):
    """Só o que foi pedido, com os apelidos. Campo que a API não tem quebra o teste."""
    if thing is None or fields is None:
        return thing
    if isinstance(thing, list):
        return [show(one, fields, fragments) for one in thing]
    shown = {}
    for alias, name, inside in fields:
        shown |= show(thing, fragments[name], fragments) if alias == "..." else {alias: show(thing[name], inside, fragments)}
    return shown


class Shop:
    """`refuse`: respostas que saem antes da de verdade, uma por pedido."""

    LONGEST = 25_000

    def __init__(self, orders=(), customers=(), refuse=()):
        self.lists = {"orders": list(orders), "customers": list(customers)}
        self.hooks, self.refuse, self.asked, self.queries, self.made = {}, list(refuse), [], [], 0

    def answer(self, seen):
        assert seen.path == "/admin/api/2026-10/graphql.json" and seen.headers["x-shopify-access-token"] == "test"
        given = seen.json()["variables"]
        self.asked.append(given)
        self.queries.append(seen.json()["query"])
        if self.refuse:
            return self.refuse.pop(0)
        fields, fragments = select(seen.json()["query"])
        self.lines = int((re.search(r"lineItems\(first: (\d+)", seen.json()["query"]) or [0, 0])[1])
        data = {alias: show(getattr(self, name)(name, given), inside, fragments) for alias, name, inside in fields}
        return 200, {"data": data}

    def orders(self, name, given):
        """`place` é a data que a busca ainda guarda de algo que acabou de mudar. O cursor é o lugar da última linha mostrada."""
        def place(one):
            return one.get("place") or one["updatedAt"], one["legacyResourceId"]
        since = re.fullmatch(r"updated_at:>='([^']+)'", given["changed"])[1] if given["changed"] else ""
        found = sorted((one for one in self.lists[name] if place(one)[0] >= since), key=place)
        start = sum(place(one) <= tuple(given["after"].split("/")) for one in found) if given["after"] else 0
        end = start + given["first"]
        assert end <= self.LONGEST, "Shopify shows nothing after this"
        shown = [{**one, "lineItems": self.items(one, 0)} for one in found[start:end]]
        return {"nodes": shown, "pageInfo": {"hasNextPage": len(found) > end, "endCursor": "/".join(place(shown[-1])) if shown else None}}

    customers = orders

    def items(self, order, start):
        lines, end = order.get("lines", ()), start + self.lines
        return {"nodes": lines[start:end], "pageInfo": {"hasNextPage": len(lines) > end, "endCursor": str(end)}}

    def order(self, _, given):
        found = next(one for one in self.lists["orders"] if given["id"] == f"gid://shopify/Order/{one['legacyResourceId']}")
        return {"lineItems": self.items(found, int(given["after"]))}

    def refund(self, _, given):
        return next((one for order in self.lists["orders"] for one in order["refunds"] if one["id"] == given["id"]), None)

    def shop(self, *_):
        return {"name": "Acme"}

    def webhookSubscriptions(self, _, given):
        return {"nodes": [{"id": id, "topic": topic} for id, (topic, address) in self.hooks.items() if address == given["address"]]}

    def webhookSubscriptionCreate(self, _, given):
        if (given["topic"], given["address"]) in self.hooks.values():
            return {"webhookSubscription": None, "userErrors": [{"message": "Address for this topic has already been taken"}]}
        self.made += 1
        id = f"gid://shopify/WebhookSubscription/{self.made}"
        self.hooks[id] = (given["topic"], given["address"])
        return {"webhookSubscription": {"id": id}, "userErrors": []}

    def webhookSubscriptionDelete(self, _, given):
        gone = self.hooks.pop(given["id"], None)
        return {"userErrors": [] if gone else [{"field": ["id"], "message": "Webhook subscription does not exist"}]}


def failed(code, message="Throttled"):
    return 200, {"errors": [{"message": message, "extensions": {"code": code}}]}


class ShopifyTests(LibraryCase):
    app = "shopify"

    def run_at(self, shop, do, **job):
        with FakeServer(shop.answer) as server, self.at({"acme.myshopify.com": server}):
            return self.call(do, access=ACCESS, **job)

    def run_small(self, shop, longest):
        """Páginas de dois e listas de `longest`."""
        real = worker._module

        def module(folder, file):
            found = real(folder, file)
            self.addCleanup(setattr, found, "LIST", found.LIST)
            found.LIST = longest
            return found
        with mock.patch.object(worker, "_module", module):
            return self.run_at(shop, "fetch", **TWO)

    def run_pages(self, shop, count, **job):
        """Páginas de dois, e o tempo acaba depois de `count`."""
        with mock.patch("racky.engine.worker.Context.hurry", side_effect=[False] * count + [True] * 2):
            return self.good(self.run_at(shop, "fetch", **TWO, **job))

    def event(self, name, **changes):
        sample = self.sample(f"{name}.json")
        return {"type": sample["headers"]["X-Shopify-Topic"], "headers": sample["headers"], "body": {**sample["body"], **changes}}

    def test_the_samples_are_what_the_connector_brings(self):
        got = self.good(self.run_at(Shop([order()], [customer()]), "fetch"))
        for table in self.connector().gives:
            self.assertEqual(got.raw(table), self.sample(f"{table}.json"))

    def test_an_order_is_the_same_row_by_webhook_and_by_asking(self):
        asked = self.good(self.run_at(Shop([order()], [customer()]), "fetch"))
        came = self.good(self.run_at(Shop(), "rows", event=self.event("orders-updated")))
        self.assertEqual(asked.rows("orders"), came.rows("orders"))
        row = came.rows("orders")[0]
        self.assertEqual((row["order_id"], row["order_name"], row["customer_id"]), ("5824360906931", "#1042", "7309412532403"))
        self.assertEqual((row["order_total"], row["current_total"], row["currency"]), (Decimal("412.90"), Decimal("216.45"), "BRL"))
        self.assertEqual((row["payment_status"], row["shipping_status"]), ("partially_refunded", "fulfilled"))
        self.assertEqual((row["tags"], row["country"]), ("vip, wholesale", "BR"))
        self.assertEqual(row["ordered_at"].isoformat(), "2026-12-20T18:00:26+00:00")
        self.assertEqual(row["items"], [{"sku": "BAG-01", "title": "Canvas bag", "quantity": 2, "price": "196.45"}])
        self.assertEqual(row["tracking_numbers"], ["AA123456785BR"])

    def test_every_item_of_a_long_order_comes(self):
        skus = [f"BAG-{i:03}" for i in range(320)]
        got = self.good(self.run_at(Shop([order(lines=[line(sku) for sku in skus])]), "fetch", tables=["orders"]))
        self.assertEqual([item["sku"] for item in got.rows("orders")[0]["items"]], skus)

    def test_a_cancelled_shipment_has_nothing_to_follow(self):
        packages = [sent("CANCELLED", "AA000000000BR"), sent("SUCCESS", "AA123456785BR", None), sent("SUCCESS", "AA123456785BR", "BB2")]
        asked = self.good(self.run_at(Shop([order(fulfillments=packages)]), "fetch", tables=["orders"]))
        body = [{"status": "cancelled", "tracking_numbers": ["AA000000000BR"]}, {"status": "success", "tracking_numbers": ["AA123456785BR", "BB2"]}]
        came = self.good(self.run_at(Shop(), "rows", event=self.event("orders-updated", fulfillments=body)))
        for got in (asked, came):
            self.assertEqual(got.rows("orders")[0]["tracking_numbers"], ["AA123456785BR", "BB2"])

    def test_only_the_chosen_tables_are_asked_and_registered(self):
        for table, asked in (("orders", {"lineItems", "customer"}), ("customers", {"defaultEmailAddress"}), ("refunds", {"totalRefundedSet"})):
            with self.subTest(table):
                shop = Shop([order()], [customer()])
                got = self.good(self.run_at(shop, "fetch", tables=[table]))
                self.assertEqual((len(got.raw(table)), list(got.cursor)), (1, [table]))
                self.assertEqual({name for name in ("lineItems", "customer", "defaultEmailAddress", "totalRefundedSet")
                                  if re.search(rf"\b{name}\b", shop.queries[0])}, asked)
                self.good(self.run_at(shop, "register", address=ADDRESS))
                self.good(self.run_at(shop, "register", address=ADDRESS, tables=[table]))
                self.assertEqual({topic.partition("_")[0].lower() for topic, _ in shop.hooks.values()}, {table})
        shop = Shop([order()])
        self.assertEqual(self.good(self.run_at(shop, "rows", event=self.event("refunds-create"), tables=["orders"])).value, {})
        self.assertEqual(shop.asked, [])

    def test_a_customer_is_the_same_row_by_webhook_and_by_asking(self):
        asked = self.good(self.run_at(Shop([order()], [customer()]), "fetch"))
        came = self.good(self.run_at(Shop(), "rows", event=self.event("customers-update")))
        self.assertEqual(asked.rows("customers"), came.rows("customers"))
        self.assertEqual(came.rows("customers")[0]["city"], "Campinas")

    def test_a_refund_gets_its_total_from_the_api(self):
        shop = Shop([order()])
        asked = self.good(self.run_at(shop, "fetch"))
        came = self.good(self.run_at(shop, "rows", event=self.event("refunds-create")))
        self.assertEqual(asked.rows("refunds"), came.rows("refunds"))
        row = came.rows("refunds")[0]
        self.assertEqual((row["refund_id"], row["order_id"]), (str(REFUND), str(ORDER)))
        self.assertEqual((row["amount"], row["currency"]), (Decimal("196.45"), "BRL"))
        late = self.run_at(Shop([order(refunds=[])]), "rows", event=self.event("refunds-create", created_at="2026-12-23T08:59:00-03:00"))
        self.assertEqual(late.error["kind"], "retry")

    def test_a_refund_shopify_does_not_show_anymore_does_not_wait_forever(self):
        """O pedido dele foi apagado, ou é de antes do que o app pode ler. O webhook diz o resto, só não diz o total."""
        got = self.good(self.run_at(Shop(), "rows", event=self.event("refunds-create", created_at="2026-12-20T10:00:00-03:00")))
        [row] = got.rows("refunds")
        self.assertEqual((row["refund_id"], row["order_id"], row["note"]), (str(REFUND), str(ORDER), "Came with a torn strap"))
        self.assertIsNotNone(row["refunded_at"])
        self.assertNotIn("amount", row)

    def test_every_event_becomes_a_row(self):
        shop, topics = Shop([order()]), self.connector().receives["events"]
        self.assertEqual(sorted(self.connector().says), sorted(topics))
        for topic in topics:
            with self.subTest(topic):
                table, _, what = topic.partition("/")
                got = self.good(self.run_at(shop, "rows", event=self.event(topic.replace("/", "-"))))
                self.assertEqual(list(got.value), [table])
                self.assertEqual(got.raw(table)[0].get("_deleted"), True if what == "delete" else None)
                self.assertTrue(got.rows(table)[0][self.connector().gives[table]["key"][0]])

    def test_pages_go_from_old_to_new_and_survive_a_stop(self):
        times = [f"2026-12-0{day}T10:00:00Z" for day in range(1, 8)]
        shop = Shop(many(times))
        first = self.run_pages(shop, 2)
        self.assertEqual([row["id"] for row in first.raw("orders")], ["1", "2", "3", "4"])
        self.assertEqual([page["cursor"] for page in first.pages], [{"orders": times[0]}, {"orders": times[2]}])
        rest = self.good(self.run_at(shop, "fetch", cursor=first.cursor, **TWO))
        self.assertEqual([row["id"] for row in rest.raw("orders")], ["3", "4", "5", "6", "7"])
        self.assertEqual(rest.cursor["orders"], times[6])
        quiet = self.good(self.run_at(shop, "fetch", cursor=rest.cursor, tables=["orders"]))
        self.assertEqual(([row["id"] for row in quiet.raw("orders")], quiet.cursor), (["7"], rest.cursor))

    def test_a_long_list_starts_again_before_it_ends(self):
        """O Shopify não mostra nada depois do item 25.000 de uma lista. Com a mesma data em tudo não há de onde recomeçar: segue nela."""
        for step, longest in ((1, 7), (0, 12)):
            with self.subTest(step=step), mock.patch.object(Shop, "LONGEST", longest):
                shop = Shop(many([f"2026-12-01T10:00:{i * step:02}Z" for i in range(12)]))
                got = self.good(self.run_small(shop, 6))
                self.assertEqual({row["id"] for row in got.raw("orders")}, {str(i + 1) for i in range(12)})
                self.assertLess(len(shop.asked), 12)

    def test_an_order_out_of_place_does_not_hide_the_rest(self):
        """A busca ainda mostra um pedido no lugar antigo, já com a data nova. Seguir essa data pularia os que vêm depois dele."""
        for shown in ("2026-12-20T10:00:00Z", "2026-12-23T11:59:00Z"):
            with self.subTest(shown):
                orders = many(["2026-12-01T10:00:00Z", shown, "2026-12-03T10:00:00Z", "2026-12-04T10:00:00Z"])
                orders[1]["place"] = "2026-12-02T10:00:00Z"
                first = self.run_pages(Shop(orders), 1)
                rest = self.good(self.run_at(Shop(orders), "fetch", cursor=first.cursor, **TWO))
                self.assertEqual({row["id"] for row in [*first.raw("orders"), *rest.raw("orders")]}, set("1234"))

    def test_a_change_that_the_search_shows_late_still_comes(self):
        """O pedido 2 mudou antes do 3, mas a busca só o mostrou depois da parada. Entre as leituras o Mac pode ter dormido uma hora."""
        orders = many([f"2026-12-23T11:{minute}:00Z" for minute in (30, 56, 57, 58, 59)])
        late = orders.pop(1)
        first = self.run_pages(Shop(orders), 1)
        self.assertEqual([row["id"] for row in first.raw("orders")], ["1", "3"])
        rest = self.good(self.run_at(Shop([*orders, late]), "fetch", cursor=first.cursor, now=1798027200 + 3600))
        self.assertEqual({row["id"] for row in rest.raw("orders")}, set("12345"))

    def test_a_failed_page_is_asked_again_smaller(self):
        """Página cara demais não tem um erro só dela: é o mesmo de quando o Shopify está fora do ar."""
        for code in ("INTERNAL_SERVER_ERROR", "TIMEOUT"):
            with self.subTest(code):
                shop = Shop([order()], refuse=[failed(code)])
                self.assertEqual(self.run_at(shop, "fetch").error["kind"], "retry")
                self.good(self.run_at(shop, "fetch", attempt=2))
                self.assertEqual([given["first"] for given in shop.asked[:2]], [100, 50])

    def test_throttled_waits_and_asks_again(self):
        shop = Shop([order()], refuse=[failed("THROTTLED")] * 2)
        with mock.patch("time.sleep") as slept:
            got = self.good(self.run_at(shop, "fetch"))
        self.assertEqual((slept.call_count, len(got.raw("orders"))), (2, 1))
        self.assertEqual(self.run_at(Shop(refuse=[failed("THROTTLED")]), "test", deadline=1).error["kind"], "retry")

    def test_a_refusal_tells_what_to_do(self):
        closed = {"message": "This app is not approved to access the Customer object."}
        for answer, kind, text in (
            (failed("ACCESS_DENIED", "Access denied for orders field."), "stop", "Access denied for orders field."),
            ((200, {"data": {"page": {"nodes": [None]}}, "errors": [closed]}), "stop", "ask for customer data"),
            ((402, {"errors": "Unavailable Shop"}), "stop", "Unavailable Shop"),
            ((404, "<html>"), "stop", "answered 404"),
            ((401, {"errors": "[API] Invalid API key or access token"}), "sign_in", ""),
        ):
            with self.subTest(text or kind):
                got = self.run_at(Shop(refuse=[answer]), "fetch")
                self.assertEqual((got.error["kind"], got.pages), (kind, []))
                self.assertIn(text, got.error["text"])

    def test_an_empty_store_and_an_order_with_gaps(self):
        empty = self.good(self.run_at(Shop(), "fetch"))
        self.assertEqual(([page["tables"] for page in empty.pages], empty.cursor), ([{}, {}, {}], {"orders": "", "customers": "", "refunds": ""}))
        bare = order(customer=None, email=None, shippingAddress=None, tags=[], totalTaxSet=None, displayFinancialStatus=None,
                     displayFulfillmentStatus="ON_HOLD", refunds=[])
        row = self.good(self.run_at(Shop([bare]), "fetch")).rows("orders")[0]
        self.assertEqual((row["order_id"], row["order_total"]), (str(ORDER), Decimal("412.90")))
        gone = ("customer_id", "email", "country", "tags", "tax", "payment_status", "shipping_status")
        self.assertEqual({row.get(name) for name in gone}, {None})

    def test_it_starts_where_the_person_asked(self):
        """2026-01-31 começa à meia-noite de São Paulo, três horas depois da de Londres."""
        for asked, before, after in (("2026-01-31", "2026-01-31T02:59:59Z", "2026-01-31T03:00:00Z"),
                                     ("60d", "2026-10-24T02:59:59Z", "2026-10-24T03:00:00Z")):
            with self.subTest(asked):
                got = self.good(self.run_at(Shop(many([before, after])), "fetch", config={"start_from": asked}, zone="America/Sao_Paulo"))
                self.assertEqual([row["id"] for row in got.raw("orders")], ["2"])

    def test_registering_twice_makes_one_webhook_per_topic(self):
        shop, topics = Shop(), self.connector().receives["events"]
        shop.hooks["other"] = ("ORDERS_CREATE", "https://someone.example.com/hook")
        first = self.good(self.run_at(shop, "register", address=ADDRESS)).value
        again = self.good(self.run_at(shop, "register", address=ADDRESS)).value
        self.assertEqual(first, again)
        ours = [topic for topic, address in shop.hooks.values() if address == ADDRESS]
        self.assertEqual(sorted(ours), sorted(topic.upper().replace("/", "_") for topic in topics))
        self.good(self.run_at(shop, "unregister", registered=first))
        self.good(self.run_at(shop, "unregister", registered=first))  # já não existem: não é erro
        self.assertEqual(list(shop.hooks), ["other"])

    def test_a_webhook_that_shopify_refuses(self):
        none = {"webhookSubscriptions": {"nodes": []}}
        no = {"done": {"webhookSubscription": None, "userErrors": [{"field": ["uri"], "message": "Address is not allowed"}]}}
        got = self.run_at(Shop(refuse=[(200, {"data": none}), (200, {"data": no})]), "register", address=ADDRESS)
        self.assertEqual((got.error["kind"], got.error["text"]), ("stop", "Shopify refused: Address is not allowed"))

    def test_the_account_is_the_name_of_the_store(self):
        self.assertEqual(self.good(self.run_at(Shop(), "test")).value, {"account": "Acme"})


if __name__ == "__main__":
    unittest.main()
