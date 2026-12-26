"""Stripe contra uma conta de mentira, que pagina como a de verdade: do mais novo ao mais antigo, para os dois lados."""
import copy
import unittest
import urllib.parse
from datetime import UTC, datetime
from decimal import Decimal
from unittest import mock

from racky.engine import worker
from tests.helpers import FakeServer
from tests.library_case import LibraryCase

ACCESS = {"headers": {"Authorization": "Bearer test"}}
ADDRESS = "https://pipes.example.com/in/stripe/k1"
VERSION = "2026-12-16.endive"
NOW, DAY = 1798027200, 86400
AGAIN = {"retry-after": "0"}
BUSY = 429, {"error": {"type": "invalid_request_error", "code": "rate_limit"}}, AGAIN


def charge(number, **changes):
    return {"id": f"ch_{number}", "object": "charge", "amount": 1000, "currency": "usd", "created": NOW - DAY * 90 + number, **changes}


def customer(**changes):
    return {"id": "cus_1", "object": "customer", "created": 1, **changes}


def event(number, one, type="charge.updated", ago=DAY, version=VERSION):
    return {"id": f"evt_{number}", "object": "event", "api_version": version, "created": NOW - ago, "data": {"object": one}, "type": type}


def refused(status, message, **more):
    return status, {"error": {"type": "invalid_request_error", "message": message, **more}}


def denied(permission):
    return refused(403, "The provided key 'rk_test_***' does not have the required permissions for this endpoint on account 'acct_1Acme'. "
                        f"Having the '{permission}' permission would allow this request to continue.")


BAD_KEY = refused(401, "Invalid API Key provided: rk_test_***")


def mark(event):
    """Onde a leitura para quando todas as listas já foram lidas."""
    return {"event": event, "read": ["charges", "refunds", "customers", "subscriptions", "invoices"]}


class Account:
    """`refuse`: respostas que saem antes da de verdade, uma por pedido. `falls`: depois de quantos pedidos ela para de responder."""

    def __init__(self, refuse=(), falls=999, **lists):
        self.lists, self.hooks, self.refuse, self.falls, self.asked = lists, {}, list(refuse), falls, []

    def answer(self, seen):
        assert (seen.headers["stripe-version"], seen.headers["authorization"]) == (VERSION, "Bearer test")
        name, _, id = seen.path.removeprefix("/v1/").partition("/")
        self.asked.append((name, seen.query))
        if self.refuse:
            return self.refuse.pop(0)
        if len(self.asked) > self.falls:
            return 500, {"error": {"type": "api_error", "message": "An error occurred."}}, AGAIN
        if name == "account":
            return 200, {"id": "acct_1Acme", "object": "account", "email": "team@example.com", "business_profile": {"name": None},
                         "settings": {"dashboard": {"display_name": "Acme"}}}
        return self.webhook(seen, id) if name == "webhook_endpoints" else self.page(name, seen.query)

    def page(self, name, query):
        found = [one for one in self.lists.get(name, ()) if one["created"] >= int(query.get("created[gte]", 0))
                 and query.get("charge") in (None, one.get("charge"))]
        if name == "subscriptions" and query.get("status") != "all":
            found = [one for one in found if one["status"] != "canceled"]
        found = found[::-1]  # o teste escreve do mais antigo ao mais novo
        ids, limit = [one["id"] for one in found], int(query["limit"])
        for way in ("starting_after", "ending_before"):
            if way in query and query[way] not in ids:
                return refused(400, f"No such {name[:-1]}: '{query[way]}'", code="resource_missing", param=way)
        if "ending_before" in query:
            found = found[:ids.index(query["ending_before"])]
            page = found[-limit:]
        else:
            found = found[ids.index(query["starting_after"]) + 1:] if "starting_after" in query else found
            page = found[:limit]
        return 200, {"object": "list", "url": f"/v1/{name}", "has_more": len(found) > limit, "data": page}

    def webhook(self, seen, id):
        if seen.method == "GET":
            return 200, {"object": "list", "has_more": False, "data": [{"id": id, **hook} for id, hook in self.hooks.items()]}
        if seen.method == "POST":
            form = urllib.parse.parse_qs(seen.body.decode())
            id = f"we_{len(self.asked)}"
            self.hooks[id] = {"url": form["url"][0], "enabled_events": form["enabled_events[]"], "api_version": form["api_version"][0]}
            return 200, {"id": id, **self.hooks[id], "secret": f"whsec_{id}"}
        if self.hooks.pop(id, None):
            return 200, {"id": id, "object": "webhook_endpoint", "deleted": True}
        return refused(404, f"No such webhook endpoint: '{id}'", code="resource_missing", param="webhook_endpoint")


class StripeTests(LibraryCase):
    app = "stripe"

    @property
    def module(self):
        return worker._module(str(self.folder), "connector.py")

    def run_at(self, account, do, page=100, **job):
        with mock.patch.object(self.module, "PAGE", page), FakeServer(account.answer) as server, self.at({"api.stripe.com": server}):
            return self.call(do, access=ACCESS, **job)

    def body(self, type):
        return self.sample(type.replace(".", "-").replace("_", "-") + ".json")["body"]

    def came(self, body):
        """As linhas de um evento, já limpas, sem perguntar nada à Stripe."""
        with self.at({}):
            got = self.good(self.call("rows", event={"id": body["id"], "type": body["type"], "at": body["created"], "body": body}))
        return {table: got.rows(table) for table in got.value}

    def whole(self):
        """Uma conta com um item de cada, os mesmos dos exemplos."""
        last = {"charges": "charge.updated", "customers": "customer.updated", "invoices": "invoice.paid", "refunds": "refund.updated",
                "subscriptions": "customer.subscription.deleted"}
        return Account(events=[self.body("customer.created")], **{name: [self.body(type)["data"]["object"]] for name, type in last.items()})

    def test_the_samples_are_what_the_connector_brings(self):
        got = self.good(self.run_at(self.whole(), "fetch"))
        for table in self.connector().gives:
            self.assertEqual(got.raw(table), self.sample(f"{table}.json"))
        self.assertEqual([name for names in self.module.EVENTS.values() for name in names], self.connector().receives["events"])

    def test_every_event_becomes_clean_columns(self):
        money = {text: Decimal(text) for text in ("99.90", "0.00", "142.80", "120.00", "120.50", "250.00", "5000.00", "15.00")}
        ana, ben = {"customer_id": "cus_RkAna4SouzaQ1z"}, {"customer_id": "cus_RkBen7CarterW8x"}
        paid = {**ana, "amount": money["99.90"], "currency": "BRL", "name": "Ana Souza", "country": "BR", "method": "card"}
        first = {**ana, "customer_name": "Ana Souza", "subscription_id": "sub_1QrStAcmeAna001RkSubMo", "total": money["99.90"]}
        late = {**ben, "total": money["142.80"], "total_without_tax": money["120.00"], "currency": "EUR", "subscription_id": None}
        plan = {**ana, "amount": money["99.90"], "currency": "BRL", "interval": "month", "interval_count": 1, "quantity": 1}
        expected = {
            "charge.succeeded": {**paid, "status": "succeeded", "captured": True, "card_brand": "mastercard", "card_last4": "4444"},
            "charge.updated": {**paid, "description": "First month of the monthly plan"},
            "charge.refunded": {**paid, "amount_refunded": money["99.90"]},
            "charge.failed": {"amount": money["5000.00"], "currency": "JPY", "status": "failed", "card_last4": "0341",
                              "failure_code": "card_declined", "failure_message": "Your card has insufficient funds."},
            "charge.pending": {**ben, "amount": money["250.00"], "status": "pending", "method": "us_bank_account", "card_last4": None},
            "charge.captured": {"amount": money["120.50"], "currency": "USD", "captured": True, "disputed": False},
            "charge.expired": {"amount": money["120.50"], "captured": False, "amount_refunded": money["120.50"]},
            "charge.dispute.created": {"charge_id": "ch_3QrStAcmeBen004Rk1ChAr", "disputed": True},
            "refund.created": {"amount": money["99.90"], "currency": "BRL", "status": "pending", "reason": "requested_by_customer"},
            "refund.updated": {"status": "succeeded", "charge_id": "ch_3QrStAcmeAna001Rk0ChAr"},
            "refund.failed": {"status": "failed", "failure_reason": "expired_or_canceled_card", "amount": money["15.00"]},
            "customer.created": {**ana, "name": "Ana Souza", "email": "ana.souza@example.com", "city": "São Paulo"},
            "customer.updated": {**ana, "city": "Campinas", "country": "BR", "phone": "+5511987654321"},
            "customer.deleted": ben,
            "customer.subscription.created": {**plan, "status": "active", "cancels_at": None},
            "customer.subscription.updated": {**plan, "status": "active", "cancel_at_period_end": True},
            "customer.subscription.deleted": {**plan, "status": "canceled"},
            "invoice.created": {**first, "status": "draft", "number": None, "billing_reason": "subscription_create"},
            "invoice.finalized": {**first, "status": "open", "number": "ACMEANA1-0001", "amount_remaining": money["99.90"]},
            "invoice.paid": {**first, "status": "paid", "amount_paid": money["99.90"], "amount_remaining": money["0.00"]},
            "invoice.updated": {**late, "status": "draft"},
            "invoice.marked_uncollectible": {**late, "status": "uncollectible"},
            "invoice.voided": {**late, "status": "void"},
            "invoice.deleted": {"invoice_id": "in_1QrStAcmeBen001RkInvEu"},
        }
        self.assertEqual(set(expected), set(self.connector().receives["events"]))
        tables = {"dispute": "charges", "charge": "charges", "refund": "refunds", "customer": "customers", "subscription": "subscriptions",
                  "invoice": "invoices"}
        for type, columns in expected.items():
            with self.subTest(type):
                body = self.body(type)
                table, rows = tables[body["data"]["object"]["object"]], self.came(body)
                self.assertEqual((list(rows), len(rows[table])), ([table], 1))
                self.assertEqual({name: rows[table][0].get(name) for name in columns}, columns)

    def test_times_are_utc(self):
        paid = self.came(self.body("invoice.paid"))["invoices"][0]
        self.assertEqual(paid["created_at"], datetime(2026, 12, 20, 18, 0, 2, tzinfo=UTC))
        self.assertEqual(paid["paid_at"], datetime(2026, 12, 20, 18, 0, 6, tzinfo=UTC))
        ended = self.came(self.body("customer.subscription.deleted"))["subscriptions"][0]
        self.assertEqual(ended["ended_at"], datetime(2026, 12, 22, 17, 30, tzinfo=UTC))
        self.assertEqual(ended["period_ends_at"], datetime(2027, 1, 20, 18, 0, 2, tzinfo=UTC))

    def test_a_deleted_item_leaves_and_a_dispute_touches_only_its_column(self):
        for type, table in (("customer.deleted", "customers"), ("invoice.deleted", "invoices")):
            body = self.body(type)
            got = self.good(self.run_at(Account(), "rows", event={"type": type, "body": body}))
            self.assertEqual(got.raw(table), [{"id": body["data"]["object"]["id"], "_deleted": True}])
        dispute = self.came(self.body("charge.dispute.created"))
        self.assertEqual(dispute, {"charges": [{"charge_id": "ch_3QrStAcmeBen004Rk1ChAr", "disputed": True}]})
        body = self.body("charge.dispute.created")
        disputed = event(3, {**body["data"]["object"], "charge": "ch_2"}, body["type"])
        both = Account(events=[event(1, charge(1)), event(2, charge(2)), disputed])
        row = self.good(self.run_at(both, "fetch", cursor=mark("evt_1"))).rows("charges")
        self.assertEqual([(one["charge_id"], one["amount"], one["disputed"]) for one in row], [("ch_2", Decimal("10.00"), True)])

    def test_any_event_counts_when_it_brings_an_item(self):
        """A lista traz os eventos de tudo. Os de um dos cinco itens valem, mesmo de um tipo que o webhook não assina."""
        late = self.body("invoice.finalized")["data"]["object"]
        account = Account(events=[
            event(1, charge(1)), event(2, late, "invoice.payment_failed"), event(3, {"object": "balance"}, "balance.available"),
            event(4, {"id": "di_1", "object": "discount"}, "customer.discount.created"),
            event(5, {"object": "invoice", "currency": "usd", "total": 1}, "invoice.upcoming"),
        ])
        got = self.good(self.run_at(account, "fetch", cursor=mark("evt_1")))
        self.assertEqual(([page["tables"].keys() for page in got.pages], got.raw("invoices")[0]["id"], got.cursor),
                         ([{"invoices"}], late["id"], mark("evt_5")))

    def test_a_refund_of_an_account_in_an_old_version(self):
        """Antes de 2024-10-28 só o evento da cobrança avisa do reembolso, e ele não diz qual foi."""
        paid, back = charge(1, amount_refunded=300), {"object": "refund", "currency": "usd", "amount": 300, "created": NOW - DAY}
        account = Account(refunds=[{**back, "id": "re_1", "charge": "ch_1"}, {**back, "id": "re_2", "charge": "ch_2"}])
        asked = [("re_1", "ch_1", Decimal("3.00"))]
        for version, expected in ("2023-10-16", asked), (None, asked), (VERSION, []):
            with self.subTest(version):
                account.lists["events"] = [event(1, charge(1)), event(2, paid, "charge.refunded", version=version)]
                got = self.good(self.run_at(account, "fetch", cursor=mark("evt_1")))
                self.assertEqual([(row["refund_id"], row["charge_id"], row["amount"]) for row in got.rows("refunds")], expected)
                self.assertEqual(got.rows("charges")[0]["amount_refunded"], Decimal("3.00"))

    def test_money_follows_the_currency(self):
        for currency, amount, expected in (("usd", 1099, "10.99"), ("usd", 99999999, "999999.99"), ("jpy", 1099, "1099.00"),
                                           ("clp", 0, "0"), ("kwd", 1090, "1.09"), ("isk", 109900, "1099.00"), ("ugx", 500000, "5000.00")):
            with self.subTest(currency=currency, amount=amount):
                got = self.good(self.run_at(Account(charges=[charge(1, amount=amount, currency=currency)]), "fetch"))
                self.assertEqual(got.rows("charges")[0]["amount"], Decimal(expected))

    def test_a_subscription_has_an_amount_only_when_it_is_sure(self):
        item = self.body("customer.subscription.created")["data"]["object"]["items"]["data"][0]

        def priced(quantity=1, usage="licensed", interval="month", **price):
            one = copy.deepcopy(item)
            one["price"]["recurring"].update(interval=interval, usage_type=usage)
            one["price"].update(price)
            return {**one, "quantity": quantity}
        for items, expected in (
            ([priced()], "99.90"),
            ([priced(3), priced(1000, unit_amount_decimal="0.5")], "304.70"),
            ([priced(), priced(usage="metered")], None),
            ([priced(), priced(interval="year")], None),
            ([priced(unit_amount_decimal=None)], None),
            ([priced(10, transform_quantity={"divide_by": 5, "round": "up"})], None),
            ([{"id": "si_old", "plan": {"amount": 100}}], None),
        ):
            body = self.body("customer.subscription.created")
            body["data"]["object"]["items"]["data"] = items
            self.assertEqual(self.came(body)["subscriptions"][0]["amount"], expected and Decimal(expected))
        body = self.body("customer.subscription.created")
        body["data"]["object"]["items"]["has_more"] = True  # podem ser 100 preços, e só vêm os primeiros
        self.assertIsNone(self.came(body)["subscriptions"][0]["amount"])

    def test_the_first_time_reads_every_list_and_then_only_events(self):
        ended = self.body("customer.subscription.deleted")["data"]["object"]
        charges = [charge(n) for n in range(1, 6)]
        account = Account(charges=charges, customers=[customer()], subscriptions=[ended], events=[event(1, charge(5))])
        first = self.good(self.run_at(account, "fetch", page=2))
        self.assertEqual([one["id"] for one in first.raw("charges")], ["ch_5", "ch_4", "ch_3", "ch_2", "ch_1"])
        self.assertEqual((len(first.raw("customers")), len(first.raw("subscriptions"))), (1, 1))
        self.assertEqual(first.pages[0]["cursor"], {"event": "evt_1", "read": [], "after": {"charges": "ch_4"}})
        self.assertEqual(first.cursor, mark("evt_1"))
        account.asked.clear()
        quiet = self.good(self.run_at(account, "fetch", cursor=first.cursor))
        self.assertEqual((quiet.pages, account.asked), ([], [("events", {"limit": "100", "ending_before": "evt_1"})]))
        account.lists["events"] += [event(n, charge(5, description=f"change {n}")) for n in range(2, 7)]
        news = self.good(self.run_at(account, "fetch", page=2, cursor=first.cursor))
        self.assertEqual([page["cursor"]["event"] for page in news.pages], ["evt_3", "evt_5", "evt_6"])
        self.assertEqual([one["description"] for one in news.raw("charges")], ["change 3", "change 5", "change 6"])  # uma por página

    def test_a_stop_at_any_point_loses_nothing(self):
        for falls in range(1, 10):  # nove pedidos leem tudo: a marca, sete páginas de listas e uma de eventos
            with self.subTest(falls=falls):
                charges = [charge(n) for n in range(1, 6)]
                account = Account(charges=charges, customers=[customer()], events=[event(1, charge(1))], falls=falls)
                first = self.run_at(account, "fetch", page=2)
                self.assertEqual(first.error and first.error["kind"], "retry" if falls < 9 else None)
                account.falls = 999
                for n in (4, 5, 6):  # enquanto isso, a conta anda
                    account.lists["charges"][n - 1:n] = [charge(n, description="new")]
                    account.lists["events"].append(event(n, charge(n, description="new")))
                rest = self.good(self.run_at(account, "fetch", page=2, cursor=first.cursor))
                latest = {one["id"]: one.get("description") for one in [*first.raw("charges"), *rest.raw("charges")]}
                self.assertEqual(latest, {"ch_1": None, "ch_2": None, "ch_3": None, "ch_4": "new", "ch_5": "new", "ch_6": "new"})
                self.assertEqual(rest.cursor, mark("evt_6"))
                self.assertLessEqual(len(rest.pages), 9 - len(first.pages))  # não recomeça do zero

    def test_an_event_of_now_is_read_again_next_time(self):
        """Um evento atrasado entra na lista atrás dos que já foram lidos."""
        account = Account(events=[event(1, charge(1)), event(2, charge(2)), event(4, charge(4), ago=60)])
        first = self.good(self.run_at(account, "fetch", cursor=mark("evt_1")))
        soon = self.good(self.run_at(account, "fetch", cursor=first.cursor))
        self.assertEqual((first.cursor, soon.cursor, len(soon.raw("charges"))), (mark("evt_2"), mark("evt_2"), 1))
        account.lists["events"].insert(2, event(3, charge(3), ago=61))
        again = self.good(self.run_at(account, "fetch", cursor=first.cursor, now=NOW + 900))
        self.assertEqual(([one["id"] for one in again.raw("charges")], again.cursor), (["ch_3", "ch_4"], mark("evt_4")))

    def test_when_the_mark_is_gone_it_reads_everything_again(self):
        """Mais de 30 dias parado; uma conta sem evento nenhum que ganhou mais de uma página deles; um item apagado no meio da leitura."""
        account = Account(charges=[charge(1), charge(2)], events=[event(5, charge(2)), *(event(n, charge(1)) for n in (6, 7, 8))])
        for cursor in (mark("evt_1"), mark(None), {"event": "evt_5", "read": [], "after": {"charges": "ch_deleted"}}):
            with self.subTest(cursor):
                got = self.good(self.run_at(account, "fetch", page=2, cursor=cursor))
                self.assertEqual(([one["id"] for one in got.raw("charges")], got.cursor), (["ch_2", "ch_1"], mark("evt_8")))

    def test_an_empty_account(self):
        account = Account()
        got = self.good(self.run_at(account, "fetch"))
        self.assertEqual((got.cursor, [page["tables"] for page in got.pages if page["tables"]]), (mark(None), []))
        account.lists["events"] = [event(1, charge(1))]
        news = self.good(self.run_at(account, "fetch", cursor=got.cursor))
        self.assertEqual((len(news.raw("charges")), news.cursor), (1, mark("evt_1")))

    def test_items_with_gaps_and_old_versions_of_the_api(self):
        bare = charge(1, billing_details=None, payment_method_details=None)
        row = self.good(self.run_at(Account(charges=[bare]), "fetch")).rows("charges")[0]
        self.assertEqual((row["charge_id"], row["amount"]), ("ch_1", Decimal("10.00")))
        self.assertEqual({row.get(name) for name in ("email", "country", "card_brand", "status")}, {None})
        old = {"id": "in_1", "object": "invoice", "currency": "usd", "total": 500, "subscription": "sub_1", "created": NOW}
        row = self.came(event(1, old, "invoice.paid"))["invoices"][0]
        self.assertEqual((row["subscription_id"], row["total"], "status" in row), ("sub_1", Decimal("5.00"), False))
        body = self.body("customer.subscription.created")
        one = body["data"]["object"]
        one["current_period_end"] = one["items"]["data"][0].pop("current_period_end")
        self.assertEqual(self.came(body)["subscriptions"][0]["period_ends_at"], datetime(2027, 1, 20, 18, 0, 2, tzinfo=UTC))

    def test_since_cuts_what_happened_and_keeps_who_it_happened_to(self):
        midnight = datetime(2026, 1, 1, 3, tzinfo=UTC).timestamp()  # em São Paulo
        account = Account(charges=[charge(1, created=midnight - 1), charge(2, created=midnight)], customers=[customer(created=1)])
        got = self.good(self.run_at(account, "fetch", config={"start_from": "2026-01-01"}, zone="America/Sao_Paulo"))
        self.assertEqual(([one["id"] for one in got.raw("charges")], len(got.raw("customers"))), (["ch_2"], 1))

    def test_only_the_chosen_tables_are_asked(self):
        paid = event(2, charge(1, amount_refunded=300), "charge.refunded", version=None)
        account = Account(charges=[charge(1)], customers=[customer()], events=[event(1, customer(), "customer.updated"), paid])
        got = self.good(self.run_at(account, "fetch", tables=["charges"], cursor={"event": "evt_1", "read": []}))
        self.assertEqual(({name for name, _ in account.asked}, {table for page in got.pages for table in page["tables"]}),
                         ({"charges", "events"}, {"charges"}))
        self.good(self.run_at(account, "register", address=ADDRESS, tables=["charges", "refunds"]))
        [hook] = account.hooks.values()
        self.assertEqual({name.partition(".")[0] for name in hook["enabled_events"]}, {"charge", "refund"})
        body = self.body("customer.updated")
        self.assertEqual(self.good(self.run_at(account, "rows", tables=["charges"], event={"type": body["type"], "body": body})).value, {})

    def test_a_table_chosen_later_comes_whole(self):
        """Os eventos só contam o que mudou: sem ler a lista, os clientes de antes nunca chegariam. O que saiu e voltou também recomeça."""
        account = Account(charges=[charge(1)], customers=[customer()], events=[event(1, charge(1))])
        first = self.good(self.run_at(account, "fetch", tables=["charges"]))
        both = self.good(self.run_at(account, "fetch", cursor=first.cursor, tables=["charges", "customers"]))
        self.assertEqual((len(both.raw("charges")), len(both.raw("customers"))), (0, 1))
        account.lists["events"].append(event(2, customer(), "customer.updated"))
        alone = self.good(self.run_at(account, "fetch", cursor=both.cursor, tables=["customers"]))
        self.assertEqual((alone.cursor["read"], len(alone.raw("customers"))), (["customers"], 1))

    def test_too_many_requests(self):
        got = self.good(self.run_at(Account(charges=[charge(1)], refuse=[BUSY] * 3), "fetch"))
        self.assertEqual(len(got.raw("charges")), 1)
        self.assertEqual(self.run_at(Account(refuse=[BUSY] * 9), "fetch").error["kind"], "retry")

    def test_a_refusal_tells_which_permission_is_missing(self):
        got = self.run_at(Account(refuse=[denied("rak_event_read")]), "fetch").error
        self.assertEqual(got["kind"], "stop")
        self.assertRegex(got["text"], "^Stripe refused: The provided key .* Having the 'rak_event_read' permission")
        self.assertEqual(self.run_at(Account(refuse=[BAD_KEY]), "fetch").error["kind"], "sign_in")
        full = Account(refuse=[(200, {"data": []}), refused(400, "You have reached the maximum of 16 webhook endpoints.")])
        text = self.run_at(full, "register", address=ADDRESS).error["text"]
        self.assertEqual(text, "Stripe refused: You have reached the maximum of 16 webhook endpoints.")

    def test_registering_twice_leaves_one_webhook(self):
        account = Account()
        account.hooks["we_other"] = {"url": "https://someone.example.com/hook"}
        self.good(self.run_at(account, "register", address=ADDRESS))
        again = self.good(self.run_at(account, "register", address=ADDRESS)).value
        self.assertEqual((list(account.hooks), again["secret"]), (["we_other", again["id"]], f"whsec_{again['id']}"))
        ours = {"url": ADDRESS, "api_version": VERSION, "enabled_events": self.connector().receives["events"]}
        self.assertEqual(account.hooks[again["id"]], ours)
        self.good(self.run_at(account, "unregister", registered=again))
        self.good(self.run_at(account, "unregister", registered=again))  # já não existe: não é erro
        self.assertEqual(list(account.hooks), ["we_other"])

    def test_the_account_has_a_name_even_when_the_key_cannot_read_it(self):
        bare = 200, {"id": "acct_1Acme", "email": None, "business_profile": None, "settings": {"dashboard": {"display_name": None}}}
        cannot = denied("rak_account_read")
        for answers, name in ([], "Acme"), ([bare], "acct_1Acme"), ([cannot], "acct_1Acme"), ([refused(403, "No.")], "Stripe"):
            self.assertEqual(self.good(self.run_at(Account(answers), "test")).value, {"account": name})
        self.assertEqual(self.run_at(Account(refuse=[BAD_KEY]), "test").error["kind"], "sign_in")


if __name__ == "__main__":
    unittest.main()
