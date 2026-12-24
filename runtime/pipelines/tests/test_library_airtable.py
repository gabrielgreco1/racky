import base64
import datetime as dt
import hashlib
import hmac
import json
import re
import types
import unittest
from decimal import Decimal
from unittest import mock

from racky import http, values
from racky.connect import signatures
from tests.helpers import FakeServer
from tests.library_case import LibraryCase

NOW = 1798027200  # 23/12/2026, 12:00 UTC
BASE = "https://airtable.com/appShopAAAAAAAAAA/tblOrdersAAAAAAAA/viwOrdersAAAAAAAA?blocks=hide"
HOOK = "https://in.example.com/in/orders/key"


def iso(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def refused(status, type, message):
    return status, {"error": {"type": type, "message": message}}


class Formula:
    """Faz a conta de uma fórmula do Airtable para um registro. Só o que o conector usa: outra coisa é erro do teste."""

    def __init__(self, text, record):
        self.left, self.record = re.findall(r'"(?:[^"\\]|\\.)*"|\{[^}]*\}|[A-Z_]+(?=\()|-?\d+(?:\.\d+)?|[(),&=]', text), record
        assert "".join(self.left) == text, f"unexpected formula: {text}"

    def value(self):
        found = self._joined()
        while self.left and self.left[0] == "=":
            self.left.pop(0)
            found = found == self._joined()
        return found

    def _joined(self):
        found = self._one()
        while self.left and self.left[0] == "&":
            self.left.pop(0)
            found = f"{'' if found is None else found}{self._one()}"
        return found

    def _one(self):
        token = self.left.pop(0)
        if token[0] == '"':
            return re.sub(r"\\(.)", r"\1", token[1:-1])
        if token[0] == "{":
            return self.record["fields"].get(token[1:-1])
        if token == "(":
            found = self.value()
            assert self.left.pop(0) == ")"
            return found
        if re.fullmatch(r"-?[\d.]+", token):
            return float(token)
        assert self.left.pop(0) == "("
        given = []
        while self.left[0] != ")":
            given.append(self.value())
            if self.left[0] == ",":
                self.left.pop(0)
        self.left.pop(0)
        return getattr(self, token)(*given)

    def OR(self, *given): return any(given)
    def AND(self, *given): return all(given)
    def IF(self, test, yes, no): return yes if test else no
    def IS_AFTER(self, one, other): return one > other
    def RECORD_ID(self): return self.record["id"]
    def CREATED_TIME(self): return self.record["createdTime"][:19]
    def LAST_MODIFIED_TIME(self): return self.record.get("moved")
    def DATETIME_FORMAT(self, value, how): return value and {"YYYY-MM-DD": value[:10]}[how]
    def DATETIME_PARSE(self, value, how): return {"YYYY-MM-DD HH:mm:ss": value.replace(" ", "T")}[how]


class FakeAirtable:
    """Uma base de mentira: tabelas, registros, webhooks e a lista de mudanças, com as regras que a documentação descreve."""

    def __init__(self, schema, records=(), page=100):
        self.tables = json.loads(json.dumps(schema["tables"]))
        self.records, self.page, self.hooks, self.payloads = [dict(one) for one in records], page, [], []
        self.lists, self.made, self.gone, self.fail, self.params = {}, 0, 0, None, None

    def __call__(self, seen):
        found = self.fail(seen) if self.fail else None
        if found:
            return found
        path = seen.path.removeprefix("/v0/")
        if path == "meta/whoami":
            return 200, {"id": "usrAnaAAAAAAAAAAA", "email": "ana@example.com"}
        if path.startswith("meta/bases/appShopAAAAAAAAAA/tables"):
            return self._schema(seen, path.split("/")[4:])
        if path.startswith("bases/appShopAAAAAAAAAA/webhooks"):
            return self._hooks(seen, path.split("/")[3:])
        base, name, *more = path.split("/")
        table = next((one for one in self.tables if name in (one["id"], one["name"])), None)
        if base != "appShopAAAAAAAAAA" or table is None:
            return refused(403, "INVALID_PERMISSIONS_OR_MODEL_NOT_FOUND", "Invalid permissions, or the requested model was not found.")
        if more == ["listRecords"]:
            return self._list(seen.json())
        return self._delete(seen) if seen.method == "DELETE" else self._upsert(seen.json(), table)

    def _schema(self, seen, rest):
        if seen.method == "GET":
            return 200, {"tables": self.tables}
        given = seen.json()
        if not rest:
            fields = [self._field(one) for one in given["fields"]]
            self.tables.append({"id": f"tblNew{len(self.tables):011d}", "name": given["name"], "fields": fields})
            return 200, self.tables[-1]
        table = next(one for one in self.tables if one["id"] == rest[0])
        if given["name"].lower() in [one["name"].lower() for one in table["fields"]]:
            return refused(422, "DUPLICATE_OR_EMPTY_FIELD_NAME", f'"{given["name"]}" already exists.')
        table["fields"].append(self._field(given))
        return 200, table["fields"][-1]

    def _field(self, given):
        self.made += 1
        return {"id": f"fldNew{self.made:011d}", **given}

    def _list(self, asked):
        place = asked.get("offset")
        if place and place not in self.lists:
            return refused(422, "LIST_RECORDS_ITERATOR_NOT_AVAILABLE", "The iterator is not available.")
        found, start = self.lists[place] if place else (self._found(asked), 0)
        size = min(asked.get("pageSize", 100), self.page)
        answer = {"records": [{name: one[name] for name in ("id", "createdTime", "fields")} for one in found[start:start + size]]}
        if start + size < len(found):
            answer["offset"] = f"itr{len(self.lists)}/{start + size}"
            self.lists[answer["offset"]] = found, start + size
        return 200, answer

    def _found(self, asked):
        assert asked["returnFieldsByFieldId"] is True
        found = [one for one in self.records if "filterByFormula" not in asked or Formula(asked["filterByFormula"], one).value()]
        for sort in asked.get("sort", ()):
            field = next(one["id"] for table in self.tables for one in table["fields"] if one["name"] == sort["field"])
            found.sort(key=lambda one: one["fields"].get(field) or 0, reverse=sort["direction"] == "desc")
        return found[:asked.get("maxRecords")]

    def _upsert(self, given, table):
        assert given["typecast"] is True and len(given["records"]) <= 10
        by, known = given["performUpsert"]["fieldsToMergeOn"], {one["id"] for one in table["fields"]}
        for one in given["records"]:
            assert set(one["fields"]) <= known
            same = [record for record in self.records if record["id"] == one.get("id") or "id" not in one
                    and all(record["fields"].get(field) == one["fields"].get(field) for field in by)]
            if len(same) > 1:
                return refused(422, "INVALID_REQUEST_UNKNOWN", "More than one record matches.")
            if not same:
                self.made += 1
                same = [{"id": f"recNew{self.made:011d}", "createdTime": iso(NOW), "fields": {}}]
                self.records += same
            now = {**same[0]["fields"], **one["fields"]}
            same[0]["fields"] = {name: value for name, value in now.items() if value not in (None, False, "", [])}
        return 200, {"records": [], "createdRecords": [], "updatedRecords": []}

    def _delete(self, seen):
        ids = self.params["records[]"]
        assert 0 < len(ids) <= 10 and seen.query["records[]"] == ids[-1]
        self.gone += len(ids)
        self.records = [one for one in self.records if one["id"] not in ids]
        return 200, {"records": [{"id": id, "deleted": True} for id in ids]}

    def _hooks(self, seen, rest):
        if seen.method == "POST":
            self.made += 1
            hook = {"id": f"achNew{self.made:011d}", "expirationTime": iso(NOW + 7 * 86400)}
            self.hooks.append({**hook, **seen.json(), "cursorForNextPayload": 1, "isHookEnabled": True, "areNotificationsEnabled": True})
            return 200, {**hook, "macSecretBase64": base64.b64encode(f"secret {self.made}".encode()).decode()}
        if seen.method == "DELETE":
            there = [one for one in self.hooks if one["id"] == rest[0]]
            self.hooks = [one for one in self.hooks if one["id"] != rest[0]]
            return (200, "") if there else refused(403, "INVALID_PERMISSIONS_OR_MODEL_NOT_FOUND", "Invalid permissions, or the model was not found.")
        if rest[1:] == ["payloads"]:
            start, limit = int(seen.query["cursor"]), int(seen.query["limit"])
            assert 0 < limit <= 50
            some = [(number, one) for number, one in enumerate(self.payloads, 1) if number >= start and one][:limit]
            after = some[-1][0] + 1 if some else start
            return 200, {"payloads": [one for _, one in some], "cursor": after, "mightHaveMore": after <= len(self.payloads)}
        return 200, {"webhooks": self.hooks}


class AirtableTests(LibraryCase):
    app = "airtable"
    access = {"headers": {"Authorization": "Bearer patTest"}}

    def shop(self, records=None, **more):
        return FakeAirtable(self.sample("schema.json"), self.sample("list.json")["records"] if records is None else records, **more)

    def ask(self, airtable, do, *, config=None, **job):
        real = http.Client.request

        def request(client, method, url, **more):
            airtable.params = more.get("params")  # `Seen.query` só guarda o último de vários valores com o mesmo nome
            return real(client, method, url, **more)
        with FakeServer(airtable) as server, self.at({"api.airtable.com": server}), mock.patch.object(http.Client, "request", request):
            got = self.call(do, access=self.access, config={"base": BASE, **(config or {})}, **job)
        self.seen = server.seen
        return got

    def orders(self, airtable, **job):
        """(linhas, cursor) de uma leitura."""
        got = self.good(self.ask(airtable, "fetch", **job))
        return [row["order"] for row in got.raw("records")], got.cursor

    def order(self, number, moved=NOW - 3600, made=NOW - 86400, **cells):
        fields = {"fldOrderAAAAAAAAA": str(number), **{f"fld{name:A<14}": value for name, value in cells.items()}}
        return {"id": f"recOrder{number:A<9}", "createdTime": iso(made), "moved": iso(moved)[:19], "fields": fields}

    def paths(self):
        return [f"{seen.method} {seen.path.removeprefix('/v0/').replace('appShopAAAAAAAAAA', 'app')}" for seen in self.seen]

    # Fonte -----------------------------------------------------------------------------------------------------------------------
    def test_each_column_has_its_own_type(self):
        got = self.good(self.ask(self.shop(), "fetch"))
        self.assertEqual(got.raw("records"), self.sample("records.json"))
        types = got.pages[0]["tables"]["records"]["types"]
        self.assertEqual({types[name] for name in ("order_total_r", "discount", "net", "weight_kg")}, {"decimal"})
        self.assertEqual((types["items"], types["due_date"], types["paid_at"], types["gift"]), ("integer", "date", "time", "boolean"))

    def test_a_whole_number_keeps_the_type_of_its_column(self):
        page = self.good(self.ask(self.shop([self.order(1, Weight=2, Items=2, Discount=1)]), "fetch")).pages[0]["tables"]["records"]
        self.assertEqual([page["types"][name] for name in ("weight_kg", "items", "discount")], ["decimal", "integer", "decimal"])

    def test_what_is_empty_goes_as_empty(self):
        first, second = self.good(self.ask(self.shop(), "fetch")).raw("records")
        self.assertEqual(set(first), set(second))  # o Airtable só mandou 6 das 20 células do segundo
        self.assertEqual((second["gift"], second["status"], second["price_of_each"]), (False, None, None))

    def test_less_common_columns(self):
        """Nome do campo, tipo, opções, célula, e o que sai."""
        columns = {
            "phone": ("Phone", "phoneNumber", {}, "555 0100", "555 0100"),
            "mobile": ("Mobile", "phoneNumber", {}, "+55 11 98765-4321", "+5511987654321"),
            "site": ("Site", "url", {}, "Example.com/a", "https://example.com/a"),
            "email": ("E-mail", "email", {}, "not an e-mail", "not an e-mail"),
            "code": ("Code", "barcode", {}, {"text": "789", "type": "ean13"}, "789"),
            "summary": ("Summary", "aiText", {}, {"state": "generated", "isStale": False, "value": "Call back"}, "Call back"),
            "column_2nd_try": ("2nd try", "aiText", {}, {"state": "error", "errorType": "x", "isStale": True, "value": None}, None),
            "team": ("Team", "multipleCollaborators", {}, [{"id": "usr1", "name": "Rui"}, {"id": "usr2"}], ["Rui", "usr2"]),
            "created_at_2": ("Created at", "createdTime", {}, "2026-12-23T10:00:00.000Z", "2026-12-23T10:00:00Z"),
            "length": ("Length", "duration", {}, 90.5, "90.5"),
            "broken": ("Broken", "formula", {"result": None}, {"error": "#ERROR!"}, None),
            "ends": ("Ends", "formula", {"result": {"type": "date"}}, "2026-12-24", "2026-12-24"),
            "late": ("Late?", "formula", {"result": {"type": "checkbox"}}, True, True),
            "late_2": ("Late!", "count", {}, None, None),
            "fldkanji": ("\u6ce8\u6587", "singleLineText", {}, "x", "x"),  # sem uma letra latina, vale o código do campo
        }
        fields = [{"id": f"fld{column.removeprefix('fld')}", "name": name, "type": type, "options": options}
                  for column, (name, type, options, _, _) in columns.items()]
        cells = {f"fld{column.removeprefix('fld')}": cell for column, (_, _, _, cell, _) in columns.items() if cell is not None}
        airtable = self.shop([{"id": "rec1", "createdTime": iso(NOW), "fields": cells}])
        airtable.tables[1]["fields"] = fields
        self.assertEqual(self.good(self.ask(airtable, "fetch")).raw("records"), [
            {"record_id": "rec1", "created_at": "2026-12-23T12:00:00Z", **{column: what[4] for column, what in columns.items()}}])

    def test_one_odd_cell_does_not_stop_the_table(self):
        airtable = self.shop([self.order(1, Due="0026-12-23", Weight=1e300, Items=2), self.order(2, Due="2026-12-24")])
        airtable.tables[1]["fields"] = [{"id": f"fld{name:A<14}", "name": name, "type": type} for name, type in (
            ("Order", "singleLineText"), ("Due", "date"), ("Weight", "number"), ("Items", "number"))]
        got = self.good(self.ask(airtable, "fetch"))
        self.assertEqual([(row["order"], row["due"], row["weight"], row["items"]) for row in got.raw("records")],
                         [("1", None, None, 2), ("2", "2026-12-24", None, None)])
        self.assertEqual(got.log[0], 'due of recOrder1AAAAAAAA stays empty: "0026-12-23" is not a real date or time.')
        self.assertEqual(len(got.log), 2)

    def test_pages_and_goes_on_after_a_stop_in_the_middle(self):
        airtable = self.shop([self.order(n) for n in range(1, 6)], page=2)
        with mock.patch("racky.engine.worker.Context.hurry", side_effect=[False, True]):
            some, cursor = self.orders(airtable)
        self.assertEqual((some, cursor), (["1", "2", "3", "4"], {"since": None, "began": "2026-12-23 11:55:00", "offset": "itr1/4"}))
        rest, cursor = self.orders(airtable, cursor=cursor, now=NOW + 60)
        self.assertEqual((rest, cursor), (["5"], {"since": "2026-12-23 11:55:00"}))  # vale a hora em que a leitura começou

    def test_a_list_that_closed_starts_again(self):
        airtable = self.shop([self.order(n) for n in range(1, 4)], page=2)
        with mock.patch("racky.engine.worker.Context.hurry", side_effect=[True]):
            cursor = self.orders(airtable)[1]
        airtable.lists.clear()  # o Airtable esquece a lista depois de alguns minutos
        again, cursor = self.orders(airtable, cursor=cursor, now=NOW + 3600)
        self.assertEqual((again, cursor), (["1", "2", "3"], {"since": "2026-12-23 11:55:00"}))
        airtable.fail = lambda seen: refused(422, "LIST_RECORDS_ITERATOR_NOT_AVAILABLE", "The iterator is not available.")
        middle = {"since": None, "began": "2026-12-23 11:55:00", "offset": "itr9/9"}
        self.assertEqual(self.ask(airtable, "fetch", cursor=middle).error["kind"], "retry")
        self.assertEqual(len(self.seen), 2)

    def test_only_what_changed_since_the_last_time(self):
        airtable = self.shop([self.order(1, moved=NOW - 900), self.order(2, moved=NOW - 200), self.order(3, moved=NOW + 30)])
        airtable.records.append({"id": "recBlank", "createdTime": iso(NOW + 40), "fields": {}})  # em branco: não tem hora de mudança
        rows, cursor = self.orders(airtable, cursor={"since": "2026-12-23 11:55:00"}, now=NOW + 3600)
        self.assertEqual((rows, cursor), (["2", "3", None], {"since": "2026-12-23 12:55:00"}))

    def test_nothing_new_costs_one_request(self):
        got = self.good(self.ask(self.shop([self.order(1, moved=NOW - 900)]), "fetch", cursor={"since": "2026-12-23 11:55:00"}))
        self.assertEqual((got.raw("records"), len(got.pages), self.paths()), ([], 1, ["POST app/tblOrdersAAAAAAAA/listRecords"]))
        self.assertEqual(got.cursor, {"since": "2026-12-23 11:55:00"})

    def test_a_record_that_is_as_it_once_was_is_still_news(self):
        """O motor descarta a linha igualzinha a uma que já passou. A marca muda a cada leitura, e só vai no que já existia."""
        airtable = self.shop([self.order(1, moved=NOW), self.order(2, moved=NOW, made=NOW)])
        def marks(cursor): return [row.get("_read") for row in self.good(self.ask(airtable, "fetch", cursor=cursor)).raw("records")]
        self.assertEqual(marks({"since": "2026-12-23 11:55:00"}), ["2026-12-23 11:55:00", None])
        self.assertEqual(marks({"since": "2026-12-23 11:55:00", "began": "2026-12-23 11:57:00"}), ["2026-12-23 11:57:00", None])
        self.assertEqual(marks(None), [None, None])

    def test_first_time_from_the_date_asked(self):
        airtable = self.shop([self.order(1, moved=NOW - 9 * 86400), self.order(2)])
        for asked in ("2026-12-20", "3d"):
            self.assertEqual(self.orders(airtable, config={"start_from": asked})[0], ["2"])
        self.good(self.ask(airtable, "fetch", config={"start_from": "3d"}, zone="America/Sao_Paulo"))
        self.assertIn("2026-12-20 03:00:00", str([seen.json() for seen in self.seen if seen.path.endswith("/listRecords")]))
        self.assertEqual(self.ask(airtable, "fetch", config={"start_from": "yesterday"}).error["kind"], "stop")

    def test_empty_table(self):
        self.assertEqual(self.orders(self.shop([])), ([], {"since": "2026-12-23 11:55:00"}))

    def test_the_table_by_its_name(self):
        self.assertEqual(self.orders(self.shop(), config={"base": "appShopAAAAAAAAAA", "table": "Orders"})[0], ["1042", "1043"])
        for config, says in (({"base": "https://airtable.com/shop"}, "address"), ({"base": "appShopAAAAAAAAAA"}, "Which table?")):
            self.assertIn(says, self.ask(self.shop(), "fetch", config=config).error["text"])

    def test_rate_limit(self):
        airtable = self.shop()
        airtable.fail = lambda seen: refused(429, "RATE_LIMIT_REACHED", "Rate limit exceeded. Please try again later")
        error = self.ask(airtable, "fetch").error
        self.assertEqual((error["kind"], error["after"], len(self.seen)), ("retry", 30, 1))

    def test_what_airtable_refuses(self):
        airtable = self.shop()
        error = self.ask(airtable, "fetch", config={"base": "https://airtable.com/appOtherAAAAAAAAA/tblOrdersAAAAAAAA"}).error
        self.assertEqual(error["kind"], "stop")
        self.assertIn("if the token has data.records:read. INVALID_PERMISSIONS_OR_MODEL_NOT_FOUND", error["text"])
        airtable.fail = lambda seen: (404, {"error": "NOT_FOUND"})
        self.assertIn("NOT_FOUND", self.ask(airtable, "test").error["text"])
        airtable.fail = lambda seen: refused(401, "AUTHENTICATION_REQUIRED", "Authentication required")
        self.assertEqual(self.ask(airtable, "fetch").error["kind"], "sign_in")

    # Webhook ---------------------------------------------------------------------------------------------------------------------
    def change(self, at, table="tblOrdersAAAAAAAA", created=(), changed=(), destroyed=()):
        what = {"createdRecordsById": {id: {"cellValuesByFieldId": {}, "createdTime": iso(at)} for id in created},
                "changedRecordsById": {id: {"current": {"cellValuesByFieldId": {}}} for id in changed},
                "destroyedRecordIds": list(destroyed)}
        return {"timestamp": iso(at), "baseTransactionNumber": 4, "payloadFormat": "v0", "actionMetadata": {"source": "client"},
                "changedTablesById": {table: {name: value for name, value in what.items() if value}}}

    def notice(self, airtable, payloads, at=NOW - 2):
        event = {"id": "1", "type": "", "at": at, "headers": {}, "query": {}, **self.sample("change.json")}
        ours = {"id": "achOrdersAAAAAAAA", "cursorForNextPayload": len(payloads) + 1}
        airtable.hooks, airtable.payloads = [{"id": "achOther", "cursorForNextPayload": 900}, ours], payloads
        return self.good(self.ask(airtable, "rows", event=event)).raw("records")

    def test_the_notice_brings_what_changed(self):
        airtable = self.shop([self.order(n) for n in range(1, 5)])
        one, two, three = (self.order(n)["id"] for n in (1, 2, 3))
        rows = self.notice(airtable, [
            self.change(NOW - 3600, changed=[self.order(4)["id"]]),  # já foi contada por outro aviso
            self.change(NOW - 30, created=[one], changed=[two, "recGone"]),
            self.change(NOW - 20, table="tblCustomersAAAAA", changed=[three]),
            self.change(NOW - 10, changed=[one], destroyed=["recGone"]),
            {"timestamp": iso(NOW - 5), "error": True, "code": "INVALID_HOOK", "payloadFormat": "v0"}])
        self.assertEqual([row.get("order") for row in rows], ["1", "2", None])
        self.assertEqual(rows[2], {"record_id": "recGone", "_deleted": True})
        asked = self.good(self.ask(airtable, "fetch")).raw("records")
        self.assertEqual(rows[0], asked[0])  # igual ao que a busca traz: não conta duas vezes

    def test_a_record_that_came_back_is_not_deleted(self):
        id = self.order(1)["id"]
        rows = self.notice(self.shop([self.order(1)]), [self.change(NOW - 9, destroyed=[id]), self.change(NOW - 5, created=[id])])
        self.assertEqual([(row["record_id"], row.get("_deleted")) for row in rows], [(id, None)])

    def test_many_changes_at_once(self):
        airtable = self.shop([self.order(n) for n in range(1, 131)])
        payloads = [self.change(NOW - 9, changed=[self.order(n)["id"]]) for n in range(1, 131)]
        self.assertEqual(len(self.notice(airtable, payloads)), 130)
        self.assertEqual([seen.query for seen in self.seen if seen.path.endswith("payloads")],
                         [{"cursor": "81", "limit": "50"}, {"cursor": "31", "limit": "50"}, {"cursor": "1", "limit": "30"}])

    def test_changes_that_airtable_already_forgot(self):
        old = [None] * 400  # depois de uma semana elas somem, e a contagem continua
        rows = self.notice(self.shop([self.order(1)]), [*old, self.change(NOW - 9, changed=[self.order(1)["id"]])])
        self.assertEqual([row["order"] for row in rows], ["1"])
        self.assertLess(len(self.seen), 7)

    def test_a_notice_with_nothing_new(self):
        self.assertEqual(self.notice(self.shop(), []), [])  # o primeiro, que chega assim que o webhook nasce
        self.assertEqual(self.notice(self.shop(), [self.change(NOW - 7200, changed=["recOrder1042AAAAA"])]), [])

    def test_signature(self):
        receives, secret = self.connector().receives, base64.b64encode(b"a secret from Airtable").decode()
        body = json.dumps(self.sample("change.json")["body"]).encode()
        mac = hmac.new(b"a secret from Airtable", body, hashlib.sha256).hexdigest()
        def seen(sign): return types.SimpleNamespace(method="POST", query={}, headers={"X-Airtable-Content-MAC": sign}, body=body)
        signatures.check(receives)
        signatures.verify(receives, seen(f"hmac-sha256={mac}"), {"webhook_secret": secret}, NOW)
        for wrong in (f"hmac-sha256={'0' * 64}", mac, ""):
            with self.assertRaises(signatures.Refused):
                signatures.verify(receives, seen(wrong), {"webhook_secret": secret}, NOW)

    def test_registering_twice_leaves_one_webhook(self):
        airtable = self.shop()
        airtable.hooks = [{"id": "achOther", "notificationUrl": "https://other.example.com/in", "cursorForNextPayload": 7}]
        first = self.good(self.ask(airtable, "register", address=HOOK)).value
        second = self.good(self.ask(airtable, "register", address=HOOK)).value
        self.assertEqual([hook["id"] for hook in airtable.hooks], ["achOther", second["id"]])
        self.assertNotEqual(first["secret"], second["secret"])  # o segredo não dá para ler de novo, então o webhook é outro
        self.assertEqual(second["expires_at"], NOW + 7 * 86400)
        self.assertEqual(airtable.hooks[1]["specification"]["options"], {
            "filters": {"dataTypes": ["tableData"], "recordChangeScope": "tblOrdersAAAAAAAA"}})
        for _ in range(2):
            self.good(self.ask(airtable, "unregister", registered=second))
        self.assertEqual([hook["id"] for hook in airtable.hooks], ["achOther"])

    def test_the_account_has_a_name(self):
        self.assertEqual(self.good(self.ask(self.shop(), "test")).value, {"account": "ana@example.com"})
        airtable = self.shop()
        airtable.fail = lambda seen: (200, {"id": "usrAnaAAAAAAAAAAA"})  # o e-mail só vem com user.email:read
        self.assertEqual(self.good(self.ask(airtable, "test")).value, {"account": "usrAnaAAAAAAAAAAA"})

    # Destino ---------------------------------------------------------------------------------------------------------------------
    TYPES = {"order_id": "text", "order_total": "decimal", "items": "integer", "paid": "boolean", "due": "date", "paid_at": "time",
             "lines": "json"}
    ROW = {"order_id": "1042", "order_total": Decimal("249.90"), "items": 2, "paid": True, "due": dt.date(2026, 12, 28),
           "paid_at": dt.datetime(2026, 12, 23, 12, tzinfo=dt.timezone.utc), "lines": [{"sku": "A"}], "_v": 1000}

    def save(self, airtable, rows, key=("order_id",), columns=None, name="Sales", **more):
        table = {"name": name, "key": list(key), "how": "merge", "columns": columns or self.TYPES}
        return self.ask(airtable, "write", batch=values.encode(rows), table=table, config={"table": name}, **more)

    def sales(self, airtable):
        """As linhas da tabela, pelos nomes dos campos."""
        names = {field["id"]: field["name"] for field in airtable.tables[-1]["fields"]}
        return [{names[id]: value for id, value in record["fields"].items()} for record in airtable.records]

    def test_creates_the_table_once(self):
        airtable, table = self.shop([]), {"name": "Sales", "key": ["order_id"], "how": "merge", "columns": self.TYPES}
        for _ in range(2):
            self.good(self.ask(airtable, "prepare", table=table, config={"table": "Sales"}))
        self.assertEqual(self.paths(), ["GET meta/bases/app/tables"])  # na segunda vez não falta nada
        self.assertEqual([(field["name"], field["type"]) for field in airtable.tables[-1]["fields"]], [
            ("order_id", "singleLineText"), ("order_total", "number"), ("items", "number"), ("paid", "checkbox"), ("due", "date"),
            ("paid_at", "dateTime"), ("lines", "multilineText"), ("_v", "number")])
        self.assertEqual([field.get("options", {}).get("precision") for field in airtable.tables[-1]["fields"][:3]], [None, 2, 0])

    def test_adds_only_the_columns_that_are_missing(self):
        airtable = self.shop([])
        columns = {"order": "text", "order_total_r": "decimal", "channel": "text"}
        self.good(self.ask(airtable, "prepare", table={"key": ["order"], "columns": columns}))
        self.assertEqual([seen.json()["name"] for seen in self.seen if seen.method == "POST"], ["channel", "_v"])

    def test_the_key_must_be_something_airtable_can_find(self):
        airtable = self.shop([])
        for name, kind in (("email", "text"), ("due_date", "time")):  # duas horas do mesmo dia seriam uma linha só
            self.assertIn(f'"{name}"', self.ask(airtable, "prepare", table={"key": [name], "columns": {name: kind}}).error["text"])
        for key in ([], ["a", "b", "c", "d"]):
            self.assertIn("1 to 3 columns", self.ask(airtable, "prepare", table={"key": key, "columns": {}}).error["text"])
        row, columns = {"day": True, "at": self.ROW["paid_at"], "_v": 1}, {"day": "boolean", "at": "time"}
        self.good(self.save(airtable, [row], key=("day", "at"), columns=columns))
        self.assertEqual(self.sales(airtable), [{"day": "True", "at": "2026-12-23T12:00:00Z", "_v": 1}])

    def test_a_table_that_is_not_there(self):
        table = {"key": ["order"], "columns": {}}
        gone = self.ask(self.shop([]), "prepare", table=table, config={"base": "https://airtable.com/appShopAAAAAAAAAA/tblGoneAAAAAAAAAA"})
        self.assertIn('no table "tblGoneAAAAAAAAAA"', gone.error["text"])

    def test_writes_each_value_in_its_own_format(self):
        airtable = self.shop([])
        self.good(self.save(airtable, [self.ROW]))
        self.assertEqual(self.sales(airtable), [{"order_id": "1042", "order_total": 249.9, "items": 2, "paid": True, "due": "2026-12-28",
                                                 "paid_at": "2026-12-23T12:00:00Z", "lines": '[{"sku":"A"}]', "_v": 1000}])
        self.good(self.save(airtable, [{"order_id": "1042", "order_total": None, "paid": False, "_v": 1001}]))
        self.assertEqual({"order_total", "paid"} & set(self.sales(airtable)[0]), set())
        self.assertEqual(self.sales(airtable)[0]["items"], 2)  # a coluna que não veio fica como está

    def test_uses_the_fields_of_a_table_that_already_exists(self):
        airtable = self.shop([])
        row = {"order": "1042", "discount": Decimal("12.5"), "tags": ["Gift"], "notes": Decimal("7.50"), "status": "Paid", "_v": 1}
        types = {"order": "text", "discount": "decimal", "tags": "json", "notes": "decimal", "status": "text"}
        self.good(self.save(airtable, [row], key=("order",), columns=types, name="Orders"))
        self.assertEqual({name[3:].rstrip("A"): value for name, value in airtable.records[0]["fields"].items()},
                         {"Order": "1042", "Discount": 0.125, "Tags": ["Gift"], "Notes": "7.50", "Status": "Paid", "New00000000001": 1})

    def test_writing_twice_changes_nothing(self):
        airtable, rows = self.shop([]), [{**self.ROW, "order_id": str(n)} for n in range(60)]
        self.good(self.save(airtable, rows))
        self.assertEqual([len(seen.json()["records"]) for seen in self.seen if seen.method == "PATCH"], [10] * 6)
        before = self.sales(airtable)
        self.good(self.save(airtable, rows))
        self.assertEqual((self.sales(airtable), len(before)), (before, 60))
        self.assertEqual(self.paths(), ["GET meta/bases/app/tables", *["POST app/Sales/listRecords"] * 2])  # não grava de novo

    def test_an_older_version_never_wins(self):
        airtable = self.shop([])
        self.good(self.save(airtable, [{"order_id": "1", "items": 5, "_v": 200}]))
        self.good(self.save(airtable, [{"order_id": "1", "items": 4, "_v": 100}, {"order_id": "1", "_v": 150, "_deleted": True}]))
        self.assertEqual(self.sales(airtable), [{"order_id": "1", "items": 5, "_v": 200}])
        self.good(self.save(airtable, [{"order_id": "1", "items": 6, "_v": 201}]))
        self.assertEqual(self.sales(airtable), [{"order_id": "1", "items": 6, "_v": 201}])

    def test_deleted_rows(self):
        airtable = self.shop([])
        self.good(self.save(airtable, [{"order_id": str(n), "_v": 1} for n in range(25)]))
        self.good(self.save(airtable, [{"order_id": str(n), "_v": 2, "_deleted": True} for n in range(1, 30)]))
        self.assertEqual((self.sales(airtable), airtable.gone), ([{"order_id": "0", "_v": 1}], 24))

    def test_keys_of_every_kind(self):
        kinds = {"integer": (-1, 2), "decimal": (Decimal("5.00"), Decimal("0.10")), "text": ("5", "5.00"), "boolean": (True, False),
                 "date": (dt.date(2026, 12, 23), dt.date(2026, 1, 2)), "time": (self.ROW["paid_at"], self.ROW["paid_at"].replace(day=2))}
        for kind, both in kinds.items():
            airtable, columns = self.shop([]), {"items": "integer", "k": kind}
            for v in (2, 3, 1):  # a última é antiga: só perde se a chave guardada for reconhecida
                self.good(self.save(airtable, [{"items": v, "k": k, "_v": v} for k in both], key=("k",), columns=columns))
            self.assertEqual([row["items"] for row in self.sales(airtable)], [3, 3], kind)
            self.assertEqual(airtable.tables[-1]["fields"][0]["name"], "k")  # o primeiro campo é o título de cada registro

    def test_a_key_of_three_columns(self):
        airtable, types = self.shop([]), {"n": "integer", "price": "decimal", "day": "date"}
        for v in (1, 2):
            rows = [{"n": n, "price": Decimal("5.00"), "day": dt.date(2026, 12, 23), "_v": v} for n in (-1, 2)]
            self.good(self.save(airtable, rows, key=("n", "price", "day"), columns=types))
        self.assertEqual(self.sales(airtable), [{"n": n, "price": 5, "day": "2026-12-23", "_v": 2} for n in (-1, 2)])

    def test_a_key_cannot_change_the_question(self):
        tricky = ['x","")=""),RECORD_ID()=RECORD_ID(),(("', "back\\slash\\", 'say "hi"', "{fldOrderAAAAAAAAA}", "it's a\nline"]
        airtable = self.shop([])
        for v in (1, 2):
            self.good(self.save(airtable, [{"order_id": text, "items": v, "_v": v} for text in tricky]))
        self.assertEqual(self.sales(airtable), [{"order_id": text, "items": 2, "_v": 2} for text in tricky])

    def test_goes_on_after_a_stop_in_the_middle(self):
        airtable, rows = self.shop([]), [{"order_id": str(n), "_v": 1} for n in range(120)]
        with mock.patch("racky.engine.worker.Context.hurry", return_value=True):
            for total in (50, 100):
                error = self.save(airtable, rows).error
                self.assertEqual((error["kind"], error["after"], len(airtable.records)), ("retry", 1, total))
            self.good(self.save(airtable, rows))
        self.assertEqual(sorted(int(row["order_id"]) for row in self.sales(airtable)), list(range(120)))

    def test_a_record_someone_copied_by_hand(self):
        airtable = self.shop([])
        self.good(self.save(airtable, [{"order_id": "1", "items": 1, "_v": 10}]))
        stamp = airtable.tables[-1]["fields"][-1]["id"]
        airtable.records.append({"id": "recCopy", "createdTime": iso(NOW), "fields": {**airtable.records[0]["fields"], stamp: 5}})
        self.good(self.save(airtable, [{"order_id": "1", "items": 2, "_v": 8}]))
        self.assertEqual([row["items"] for row in self.sales(airtable)], [1, 1])
        self.good(self.save(airtable, [{"order_id": "1", "items": 3, "_v": 11}]))
        self.assertEqual([row["items"] for row in self.sales(airtable)], [3, 1])

    def test_a_field_someone_deleted_is_created_again(self):
        airtable = self.shop([])
        self.good(self.save(airtable, [{"order_id": "1", "items": 1, "_v": 1}]))
        airtable.tables[-1]["fields"] = [field for field in airtable.tables[-1]["fields"] if field["name"] != "items"]
        self.good(self.save(airtable, [{"order_id": "1", "items": 2, "_v": 2}]))
        self.assertEqual([field["name"] for field in airtable.tables[-1]["fields"]][-2:], ["_v", "items"])

    def test_read_shows_the_newest_first(self):
        airtable = self.shop([])
        self.good(self.save(airtable, [{**self.ROW, "order_id": str(n), "_v": n} for n in (3, 1, 2)]))
        rows = values.plain(values.decode(self.good(self.ask(airtable, "read", limit=2, config={"table": "Sales"})).value))
        self.assertEqual([row["order_id"] for row in rows], ["3", "2"])
        self.assertEqual((rows[0]["order_total"], rows[0]["due"], set(rows[0])), ("249.9", "2026-12-28", set(self.TYPES)))
        self.assertEqual(len(values.decode(self.good(self.ask(self.shop(), "read", limit=5)).value)), 2)  # uma tabela em que nunca gravamos

    def test_read_goes_over_more_than_one_page(self):
        airtable = self.shop([self.order(n) for n in range(130)])
        self.assertEqual(len(values.decode(self.good(self.ask(airtable, "read", limit=120)).value)), 120)

    def test_it_does_not_count(self):
        self.assertEqual((self.ask(self.shop(), "count").error["kind"], self.seen), ("stop", []))

    def test_a_refused_write_says_what_is_missing(self):
        airtable, denied = self.shop([]), refused(403, "INVALID_PERMISSIONS", "You are not permitted to perform this operation")
        needs = {"POST /tables": "schema.bases:write", "PATCH /Sales": "data.records:write", "GET /tables": "schema.bases:read"}
        for asked, scope in needs.items():
            airtable.fail = lambda seen: denied if f"{seen.method} /{seen.path.split('/')[-1]}" == asked else None
            self.assertIn(f"{scope}. INVALID_PERMISSIONS: You are not permitted", self.save(airtable, [self.ROW]).error["text"])
        airtable.fail = lambda seen: denied if "/webhooks" in seen.path else None
        self.assertIn("webhook:manage", self.ask(airtable, "register", address=HOOK).error["text"])
        said = refused(422, "INVALID_VALUE_FOR_COLUMN", 'Field "Due" cannot accept the provided value')
        airtable.fail = lambda seen: said if seen.method == "PATCH" else None
        self.assertEqual(self.save(airtable, [self.ROW]).error["text"],
                         'Airtable refused: INVALID_VALUE_FOR_COLUMN: Field "Due" cannot accept the provided value')


if __name__ == "__main__":
    unittest.main()
