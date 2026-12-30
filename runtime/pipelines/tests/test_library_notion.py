import datetime as dt
import hashlib
import hmac
import json
import types
import unittest
from decimal import Decimal
from unittest import mock

from racky import http, values
from racky.connect import signatures
from tests.helpers import FakeServer
from tests.library_case import LibraryCase

NOW = 1798027200  # 23/12/2026, 12:00 UTC
ADDRESS = "https://app.notion.com/p/Orders-1a44be1209534631b4989e5817518db8?v=0b7a4f2f6f0e4a538f0b9f1c1d526a0e"
OTHER = "668d797c-76fa-4934-9b05-ad288df2d136"
EMPTY = {"title": [], "rich_text": [], "multi_select": [], "relation": [], "people": [], "files": [], "checkbox": False}
LISTS = ("title", "rich_text")


def minute(seconds):
    """O Notion arredonda a hora de uma página para o minuto."""
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:00.000Z")


def refused(status, code, message, **headers):
    return status, {"object": "error", "status": status, "code": code, "message": message}, headers


def text(*parts):
    return [{"type": "text", "text": {"content": part, "link": None}, "plain_text": part, "href": None} for part in parts]


def told(parts):
    return "".join(part["plain_text"] for part in parts)


class FakeNotion:
    """Um banco de mentira com as regras da documentação: filtro, ordem, partes, o limite por consulta e o formato de cada propriedade."""

    def __init__(self, database, source, pages, size=100, most=10_000):
        self.database, self.sources, self.pages = database, {source["id"]: source}, {page["id"]: page for page in pages}
        self.source, self.size, self.most, self.lists, self.wrote = source, size, most, {}, []
        self.fail = self.params = None

    def __call__(self, seen):
        found = self.fail(seen) if self.fail else None
        if found:
            return found
        assert seen.headers["notion-version"] == "2026-12-01"
        what, id, *more = [*seen.path.removeprefix("/v1/").split("/"), ""]
        if what == "users":
            return 200, {"object": "user", "id": "9188c6a5", "name": "Racky", "type": "bot", "bot": {"workspace_name": "Acme"}}
        if what == "databases":
            mine = self.database["id"].replace("-", "") == id.replace("-", "")
            return (200, self.database) if mine else refused(404, "object_not_found", f"Could not find database with ID: {id}.")
        if what == "data_sources":
            if more[0] == "query":
                return self._query(self.sources[id], seen.json())
            return 200, self.sources[id] if seen.method == "GET" else self._change(self.sources[id], seen.json())
        if seen.method != "GET":
            self.wrote.append((seen.method, id, seen.json()))
            return self._create(seen.json()) if seen.method == "POST" else self._update(self.pages[id], seen.json())
        if id not in self.pages:
            return refused(404, "object_not_found", f"Could not find page with ID: {id}.")
        return self._items(self.pages[id], more[1], seen.query) if more[0] else (200, self._shown(self.pages[id]))

    # Consulta
    def _query(self, source, asked):
        assert set(asked) <= {"filter", "sorts", "start_cursor", "page_size", "result_type"} and asked["page_size"] <= 100
        place = asked.get("start_cursor")
        if place and place not in self.lists:
            return refused(400, "validation_error", "The start_cursor provided is invalid.")
        found, start = self.lists[place] if place else (self._found(source, asked), 0)
        some = [self._shown(page, self.params["filter_properties"]) for page in found[:self.most][start:start + self.size]]
        answer = {"object": "list", "results": some, "has_more": start + self.size < min(len(found), self.most), "next_cursor": None,
                  "type": "page_or_data_source", "page_or_data_source": {}}
        if answer["has_more"]:
            answer["next_cursor"] = f"cursor-{len(self.lists)}"
            self.lists[answer["next_cursor"]] = found, start + self.size
        if len(found) > self.most and start == 0:  # "even if that signal appears before the last page you receive"
            answer["request_status"] = {"type": "incomplete", "incomplete_reason": "query_result_limit_reached"}
        return 200, answer

    def _found(self, source, asked):
        found = [page for page in self.pages.values() if page["parent"]["data_source_id"] == source["id"] and not page["in_trash"]
                 and self._matches(page, asked.get("filter") or {"and": []})]
        for sort in asked.get("sorts", ()):
            def by(page):
                return page[sort["timestamp"]] if "timestamp" in sort else page["properties"][sort["property"]]["number"] or 0
            found.sort(key=by, reverse=sort["direction"] == "descending")
        return found

    def _matches(self, page, asked):
        for name, how in (("and", all), ("or", any)):
            if name in asked:
                assert len(asked[name]) <= 100
                return how(self._matches(page, one) for one in asked[name])
        if "timestamp" in asked:
            return page[asked["timestamp"]][:19] >= asked[asked["timestamp"]]["on_or_after"][:19]
        given = page["properties"][asked["property"]]
        kind, value = given["type"], given[given["type"]]
        value = told(value) if kind in LISTS else value["start"] if kind == "date" and value else value
        equal = asked[kind]["equals"]  # KeyError aqui: o filtro tem que ser do tipo da propriedade
        # A documentação não diz se maiúscula conta. O conector tem que acertar mesmo quando não conta
        return value.casefold() == equal.casefold() if isinstance(value, str) else value == equal

    # Páginas
    def _shown(self, page, names=None):
        some = {}
        for name, given in page["properties"].items():
            kind = given["type"]
            if names is not None and name not in names:
                continue
            some[name] = {**given, kind: given[kind][:25]} if kind in ("relation", "people") else given
        return {**page, "properties": some}

    def _items(self, page, id, query):
        given = next(one for one in page["properties"].values() if one["id"] == id)
        kind, start, size = given["type"], int(query.get("start_cursor", 0)), min(int(query["page_size"]), self.size)
        results = [{"object": "property_item", "id": id, "type": kind, kind: one} for one in given[kind][start:start + size]]
        more = str(start + size) if start + size < len(given[kind]) else None
        return 200, {"object": "list", "results": results, "has_more": bool(more), "next_cursor": more, "type": "property_item"}

    def add(self, id, made=NOW - 86400, moved=NOW - 3600, **cells):
        """Uma página com estes valores, pelos nomes das propriedades."""
        given = {name: {"id": one["id"], "type": one["type"], one["type"]: cells.get(name, EMPTY.get(one["type"]))}
                 for name, one in self.source["properties"].items()}
        parent = {"type": "data_source_id", "data_source_id": self.source["id"], "database_id": self.database["id"]}
        self.pages[id] = {"object": "page", "id": id, "created_time": minute(made), "last_edited_time": minute(moved), "in_trash": False,
                          "parent": parent, "properties": given, "url": f"https://app.notion.com/p/{id}"}
        return self.pages[id]

    def _create(self, body):
        assert body["parent"] == {"type": "data_source_id", "data_source_id": self.source["id"]}
        page = self.add(f"page-{len(self.pages) + 1}", made=NOW, moved=NOW)
        return self._update(page, body)

    def _update(self, page, body):
        for name, given in (body.get("properties") or {}).items():
            place = page["properties"][name]
            kind = place["type"]
            place[kind] = self._stored(kind, given[kind])
        page["in_trash"] = body.get("in_trash", False)
        return 200, page

    def _stored(self, kind, value):
        """Recusa o que o Notion recusaria e guarda como ele devolve."""
        if kind in LISTS:
            assert len(value) <= 100 and all(len(part["text"]["content"].encode("utf-16-le")) <= 4000 for part in value)
            return text(*(part["text"]["content"] for part in value))
        if kind == "date" and value:
            return {"start": value["start"], "end": None, "time_zone": None}
        assert kind != "number" or value is None or type(value) in (int, float)
        assert kind not in ("select", "status") or value is None or "," not in value["name"]
        return value

    def _change(self, source, body):
        assert not set(body["properties"]) & set(source["properties"])
        for name, what in body["properties"].items():
            [(kind, settings)] = what.items()
            source["properties"][name] = {"id": f"new{len(source['properties'])}", "name": name, "type": kind, kind: settings}
            for page in self.pages.values():
                page["properties"][name] = {"id": source["properties"][name]["id"], "type": kind, kind: EMPTY.get(kind)}
        return source


class NotionCase(LibraryCase):
    app = "notion"
    access = {"headers": {"Authorization": "Bearer invented"}, "params": {}, "values": {}}

    def notion(self, properties=None, **more):
        """`properties`: nome → tipo, ou a definição inteira. Sem isso, o banco das amostras com as páginas delas."""
        database, source, pages = self.sample("database.json"), self.sample("data_source.json"), self.sample("query.json")["results"]
        if properties is not None:
            pages, source["properties"] = [], {}
            for n, (name, what) in enumerate(properties.items()):
                source["properties"][name] = {"id": f"p{n}", "name": name, **({"type": what, what: {}} if isinstance(what, str) else what)}
        return FakeNotion(database, source, pages, **more)

    def ask(self, notion, do, *, config=None, **job):
        real = http.Client.request

        def request(client, method, url, **more):
            notion.params = more.get("params")  # `Seen.query` só guarda o último de vários valores com o mesmo nome
            return real(client, method, url, **more)
        with FakeServer(notion) as server, self.at({"api.notion.com": server}), mock.patch.object(http.Client, "request", request):
            got = self.call(do, access=self.access, config={"database": ADDRESS, **(config or {})}, **job)
        self.seen = server.seen
        return got

    def paths(self):
        found = "\n".join(f"{seen.method} {seen.path.removeprefix('/v1/')}" for seen in self.seen)
        for id, name in (("1a44be1209534631b4989e5817518db8", "db"), ("2f26ee68-df30-4251-aad4-8ddc420cba3d", "source")):
            found = found.replace(id, name)
        return found.split("\n")

    def stopped(self, got, *parts):
        self.assertEqual(got.error and got.error["kind"], "stop", got.error)
        for part in parts:
            self.assertIn(part, got.error["text"])


class Source(NotionCase):
    def names(self, notion, **job):
        got = self.good(self.ask(notion, "fetch", **job))
        return [row["page_id"] for row in got.raw("pages")], got.cursor

    def orders(self, count, size=100, most=10_000, apart=60):
        """Um banco com `count` páginas, uma a cada `apart` segundos."""
        notion = self.notion({"Order": "title"}, size=size, most=most)
        for n in range(count):
            notion.add(f"p{n}", made=NOW - 86400 + n * apart)
        return notion

    def after(self, name, seconds):
        return {"and": [{"timestamp": name, name: {"on_or_after": minute(seconds)}}]}

    def test_a_database_becomes_a_table(self):
        notion = self.notion()
        got = self.good(self.ask(notion, "fetch"))
        self.assertEqual(got.raw("pages"), self.sample("pages.json"))
        self.assertEqual(self.paths(), ["GET databases/db", "GET data_sources/source", "POST data_sources/source/query"])
        self.assertEqual(self.seen[-1].json(), {"page_size": 100, "result_type": "page",
                                                "sorts": [{"timestamp": "created_time", "direction": "ascending"}]})
        self.assertEqual(sorted(notion.params["filter_properties"]), sorted(set(notion.source["properties"]) - {"Send update"}))
        self.assertEqual(got.cursor, {"since": "2026-12-23T11:55:00Z"})
        self.assertEqual({seen.headers["authorization"] for seen in self.seen}, {"Bearer invented"})

    def test_the_other_types(self):
        when, formula, rollup = "2026-12-01T09:00:00.000Z", {"type": "formula"}, {"type": "rollup"}
        cases = {
            "select": ({"type": "select"}, {"id": "a", "name": "Web", "color": "red"}, "Web"),
            "site": ({"type": "url"}, "example.com/Orders", "https://example.com/Orders"),
            "typed wrong": ({"type": "email"}, "ana at example", "ana at example"),
            "phone": ({"type": "phone_number"}, "98765-4321", "98765-4321"),  # sem o país não dá para saber
            "made by": ({"type": "created_by"}, {"object": "user", "id": "u1", "name": "Bia", "type": "person", "person": {}}, "Bia"),
            "edited by": ({"type": "last_edited_by"}, {"object": "user", "id": "u2"}, "u2"),
            "born": ({"type": "created_time"}, when, "2026-12-01T09:00:00Z"),
            "verified": ({"type": "verification"}, {"state": "verified", "verified_by": None, "date": None}, "verified"),
            "place": ({"type": "place"}, {"lat": -8, "name": "Recife"}, {"lat": -8, "name": "Recife"}),
            "shout": (formula, {"type": "string", "string": " HEY "}, "HEY"),
            "late": (formula, {"type": "boolean", "boolean": True}, True),
            "ends": (formula, {"type": "date", "date": {"start": "2026-12-30", "end": None}}, "2026-12-30"),
            "total": (rollup, {"type": "number", "number": 7.5, "function": "sum"}, "7.5"),
            "last": (rollup, {"type": "date", "date": {"start": when, "end": None}, "function": "max"}, "2026-12-01T09:00:00Z"),
            "none": (rollup, {"type": "array", "array": [], "function": "show_original"}, None),
            "code": ({"type": "unique_id", "unique_id": {"prefix": None}}, {"prefix": None, "number": 7}, "7"),
            "plain": ({"type": "number", "number": {"format": "number_with_commas"}}, 1234.5, "1234.5"),
            "price": ({"type": "number", "number": {"format": "dollar"}}, 12, "12.00"),
        }
        notion = self.notion({"Order": "title", **{name: {what["type"]: {}, **what} for name, (what, _, _) in cases.items()}})
        notion.add("p1", **{name: value for name, (_, value, _) in cases.items()})
        [row] = self.good(self.ask(notion, "fetch")).raw("pages")
        self.assertEqual({name: row[name.replace(" ", "_")] for name in cases}, {name: case[2] for name, case in cases.items()})

    def test_a_date_can_have_a_clock_of_its_own(self):
        notion = self.notion({"Order": "title", "Trip": "date"})
        notion.add("p1", Trip={"start": "2026-12-24T09:00:00.000", "end": "2026-12-26T09:00:00.000", "time_zone": "America/Sao_Paulo"})
        [row] = self.good(self.ask(notion, "fetch")).raw("pages")
        self.assertEqual((row["trip"], row["trip_end"]), ("2026-12-24T12:00:00Z", "2026-12-26T12:00:00Z"))

    def test_one_odd_value_does_not_stop_the_database(self):
        notion = self.notion({"Order": "title", "Due": "date", "Total": "number"})
        notion.add("p1", Due={"start": "0026-12-23", "end": None}, Total=5)
        notion.add("p2", Due={"start": "2026-12-24", "end": None}, Total=1e300)
        got = self.good(self.ask(notion, "fetch"))
        self.assertEqual([(row["due"], row["total"]) for row in got.raw("pages")], [(None, "5"), ("2026-12-24", None)])
        self.assertEqual(got.log[0], 'due of https://app.notion.com/p/p1 stays empty: "0026-12-23" is not a real date or time.')
        self.assertEqual(len(got.log), 2)

    def test_names_of_columns(self):
        names = ["Preço total", "preço TOTAL", "2nd try", "URL", "備考", "E-mail", "_v"]
        notion = self.notion({**{name: "rich_text" for name in names}, "Name": "title", "Press": "button"})
        notion.add("p1", **{name: text(name) for name in names if name != "Name"})
        [row] = self.good(self.ask(notion, "fetch")).raw("pages")
        self.assertEqual([(column, value) for column, value in row.items()][4:], [
            ("name", None), ("column_2nd_try", "2nd try"), ("email", "E-mail"), ("preco_total", "Preço total"), ("url_2", "URL"),
            ("preco_total_2", "preço TOTAL"), ("p4", "備考")])

    def test_a_property_that_did_not_come_is_left_out(self):
        notion = self.notion()
        for page in notion.pages.values():
            del page["properties"]["Status"]
        rows = self.good(self.ask(notion, "fetch")).raw("pages")
        self.assertEqual([("status" in row, "gift" in row) for row in rows], [(False, True)] * 2)

    def test_stops_in_the_middle_and_continues(self):
        notion = self.orders(5, size=2)
        with mock.patch("racky.engine.worker.Context.hurry", side_effect=[False, True]):
            some, cursor = self.names(notion)
        self.assertEqual((some, cursor["last"]), (["p0", "p1", "p2", "p3"], minute(NOW - 86400 + 180)))
        self.assertEqual(self.names(notion, cursor=cursor, now=NOW + 900), (["p4"], {"since": "2026-12-23T11:55:00Z"}))  # quando começou
        self.assertEqual([seen.json().get("start_cursor") for seen in self.seen if seen.method == "POST"], ["cursor-1"])

    def test_a_page_edited_during_the_reading_is_not_skipped(self):
        notion = self.orders(5, size=2)
        with mock.patch("racky.engine.worker.Context.hurry", side_effect=[True]):
            some, cursor = self.names(notion)
        notion.pages["p0"]["last_edited_time"] = notion.pages["p4"]["last_edited_time"] = minute(NOW)
        rest, cursor = self.names(notion, cursor=cursor, now=NOW + 60)
        self.assertEqual((some, rest), (["p0", "p1"], ["p2", "p3", "p4"]))
        self.assertEqual(self.names(notion, cursor=cursor, now=NOW + 900)[0], ["p0", "p4"])

    def test_a_reading_that_notion_forgot(self):
        notion = self.orders(5, size=2)
        with mock.patch("racky.engine.worker.Context.hurry", side_effect=[True]):
            _, cursor = self.names(notion)
        notion.lists.clear()
        rest, cursor = self.names(notion, cursor=cursor)
        self.assertEqual((rest, cursor), (["p1", "p2", "p3", "p4"], {"since": "2026-12-23T11:55:00Z"}))  # recomeça no minuto da última
        self.assertEqual(self.seen[3].json()["filter"], self.after("created_time", NOW - 86400 + 60))

    def test_more_pages_than_a_query_gives(self):
        notion = self.orders(11, size=2, most=5)
        found, cursor = self.names(notion)
        self.assertEqual((list(dict.fromkeys(found)), cursor), ([f"p{n}" for n in range(11)], {"since": "2026-12-23T11:55:00Z"}))
        with mock.patch("racky.engine.worker.Context.hurry", side_effect=[False, False, True]):
            some, cursor = self.names(notion)
        self.assertEqual((len(some), cursor["from"], cursor["next"]), (5, notion.pages["p4"]["created_time"], None))
        self.assertEqual(self.names(notion, cursor=cursor)[0][:2], ["p4", "p5"])

    def test_an_empty_part_does_not_lose_the_place(self):
        notion, more = self.orders(3, size=1, most=2), [True, False]

        def empty(seen):
            if more and seen.path.endswith("/query") and seen.json().get("start_cursor"):
                return 200, {"object": "list", "results": [], "has_more": more[0], "next_cursor": "next" if more.pop(0) else None}
        notion.fail = empty
        self.assertEqual(list(dict.fromkeys(self.names(notion)[0])), ["p0", "p1", "p2"])
        self.assertEqual(self.seen[5].json()["filter"], self.after("created_time", NOW - 86400))

    def test_too_many_pages_in_the_same_minute(self):
        got = self.ask(self.orders(11, size=2, most=5, apart=0), "fetch")
        self.stopped(got, "10,000 pages", '"start_from"')

    def test_reads_only_what_changed(self):
        notion = self.orders(3)
        notion.pages["p1"]["last_edited_time"] = minute(NOW - 60)
        self.assertEqual(self.names(notion, cursor={"since": minute(NOW - 600)})[0], ["p1"])
        self.assertEqual(self.seen[-1].json()["filter"], self.after("last_edited_time", NOW - 600))

    def test_nothing_new(self):
        got = self.good(self.ask(self.orders(0), "fetch", cursor={"since": minute(NOW - 600)}))
        self.assertEqual((got.raw("pages"), got.cursor), ([], {"since": "2026-12-23T11:55:00Z"}))

    def test_since_a_date(self):
        notion = self.orders(3)
        notion.pages["p0"]["last_edited_time"] = "2025-12-31T23:59:00.000Z"
        self.assertEqual(self.names(notion, config={"start_from": "2026-01-01"})[0], ["p1", "p2"])
        self.good(self.ask(notion, "fetch", config={"start_from": "2026-01-01"}, zone="America/Sao_Paulo"))
        self.assertIn("2026-01-01T03:00:00Z", str([seen.json() for seen in self.seen if seen.path.endswith("/query")]))
        self.stopped(self.ask(notion, "fetch", config={"start_from": "last week"}), '"start_from" must be days')

    def test_which_data_source(self):
        notion = self.orders(1)
        notion.sources["other"] = {**notion.source, "id": "other", "title": text("Archive")}
        notion.database["data_sources"].append({"id": "other", "name": "Archive"})
        self.stopped(self.ask(notion, "fetch"), "Orders, Archive")
        self.stopped(self.ask(notion, "fetch", config={"source": "Old"}), "Orders, Archive")
        self.assertEqual(self.names(notion, config={"source": "Archive"})[0], [])
        self.assertEqual(self.names(notion, config={"source": " Orders "})[0], ["p0"])

    def test_the_address(self):
        id = "1a44be1209534631b4989e5817518db8"
        for address in (f"https://www.notion.so/acme/{id}?v=1&p=2", f"https://acme.notion.site/Orders-{id}#top",
                        f" https://app.notion.com/p/{id}/ ", "1a44be12-0953-4631-b498-9e5817518db8", id.upper()):
            self.good(self.ask(self.orders(0), "fetch", config={"database": address}))
        for address in ("", None, "https://app.notion.com/p/Orders", f"https://app.notion.com/p/Orders?v={id}"):
            self.stopped(self.ask(self.orders(0), "fetch", config={"database": address}), '"database"')

    def test_too_many_requests(self):
        for status, code, wait in ((429, "rate_limited", 120), (529, "service_overload", 45), (409, "conflict_error", None)):
            notion, headers = self.notion(), {"Retry-After": str(wait)} if wait else {}
            notion.fail = lambda seen: refused(status, code, "Not now.", **headers) if seen.path.endswith("/query") else None
            got = self.ask(notion, "fetch")
            self.assertEqual((got.error["kind"], got.error.get("after"), got.pages), ("retry", wait, []))

    def test_what_notion_does_not_allow(self):
        for status, code, *more in ((403, "restricted_resource", "add your connection"), (404, "object_not_found", "add your connection"),
                                    (400, "validation_error")):
            notion = self.notion()
            notion.fail = lambda seen: refused(status, code, "The reason.")
            self.stopped(self.ask(notion, "fetch"), f"{code}: The reason.", *more)
        notion.fail = lambda seen: refused(401, "unauthorized", "API token is invalid.")
        self.assertEqual(self.ask(notion, "fetch").error["kind"], "sign_in")

    def test_long_lists_come_whole(self):
        ana = {"object": "user", "id": "u", "type": "person", "person": {"email": "ana@example.com"}}
        notion = self.notion({"Order": "title", "Lines": "relation", "Team": "people"}, size=20)
        notion.add("p1", Lines=[{"id": f"line{n}"} for n in range(45)], Team=[ana] * 30)
        notion.add("p2", Lines=[{"id": f"line{n}"} for n in range(24)])
        rows = self.good(self.ask(notion, "fetch")).raw("pages")
        self.assertEqual([(len(row["lines"]), len(row["team"] or ())) for row in rows], [(45, 30), (24, 0)])
        self.assertEqual((rows[0]["lines"][-1], rows[0]["team"][-1]), ("line44", "ana@example.com"))
        self.assertEqual(self.paths()[3:], ["GET pages/p1/properties/p1"] * 3 + ["GET pages/p1/properties/p2"] * 2)

    def test_the_account(self):
        self.assertEqual(self.good(self.ask(self.notion(), "test")).value, {"account": "Acme"})
        notion = self.notion()
        notion.fail = lambda seen: (200, {"object": "user", "id": "u1", "name": "Ana Souza", "type": "bot", "bot": {}})
        self.assertEqual(self.good(self.ask(notion, "test")).value, {"account": "Ana Souza"})


class Events(NotionCase):
    ID = "be633bf1-dfa0-436d-b259-571129a590e5"

    def event(self, name, **data):
        event = self.sample(f"{name}.json")
        body = event["body"]
        body["data"]["parent"].update(data)
        return {"id": body["id"], "type": body["type"], "at": NOW, "headers": {}, "query": {}, "body": body}

    def said(self, notion, event, **job):
        return self.good(self.ask(notion, "rows", event=event, **job)).raw("pages")

    def test_each_event_brings_the_page_as_it_is_now(self):
        whole = next(row for row in self.sample("pages.json") if row["page_id"] == self.ID)
        for name in ("page-created", "page-properties-updated", "page-moved", "page-undeleted"):
            self.assertEqual(self.said(self.notion(), self.event(name)), [whole], name)
        self.assertEqual(self.paths(), [f"GET pages/{self.ID}", "GET data_sources/source"])

    def test_a_deleted_page(self):
        gone, notion = [{"page_id": self.ID, "_deleted": True}], self.notion()
        notion.pages[self.ID]["in_trash"] = True
        for name in ("page-deleted", "page-properties-updated"):  # o aviso da mudança pode chegar depois do de apagar
            self.assertEqual(self.said(notion, self.event(name)), gone)
        del notion.pages[self.ID]
        self.assertEqual(self.said(notion, self.event("page-deleted")), gone)

    def test_a_page_that_moved(self):
        notion, elsewhere = self.notion(), {"id": OTHER, "type": "database"}
        self.assertEqual(self.said(notion, self.event("page-moved", **elsewhere))[0]["order"], "Order 1042")  # veio de lá para cá
        notion.pages[self.ID]["parent"] = {"type": "data_source_id", "data_source_id": "x", "database_id": OTHER}
        self.assertEqual(self.said(notion, self.event("page-moved", **elsewhere)), [{"page_id": self.ID, "_deleted": True}])
        notion.pages[self.ID]["parent"] = {"type": "page_id", "page_id": "x"}
        self.assertEqual(self.said(notion, self.event("page-moved", id="x", type="page")), [{"page_id": self.ID, "_deleted": True}])

    def test_events_of_other_places(self):
        notion = self.notion()
        self.assertEqual(self.said(notion, self.event("page-created", id=OTHER)), [])
        self.assertEqual(self.said(notion, {**self.event("page-created"), "type": "comment.created"}), [])
        self.assertEqual(self.seen, [])  # nem pergunta
        other = {"source": "Archive"}
        self.assertEqual(self.said(notion, self.event("page-created"), config=other), [])
        self.assertEqual(self.said(notion, self.event("page-moved"), config=other), [{"page_id": self.ID, "_deleted": True}])
        self.assertEqual(len(self.said(notion, self.event("page-created"), config={"source": "Orders"})), 1)

    def test_the_signature(self):
        body = json.dumps(self.sample("page-created.json")["body"]).encode()
        headers = {"x-notion-signature": f"sha256={hmac.new(b'secret_invented', body, hashlib.sha256).hexdigest()}"}
        request = types.SimpleNamespace(method="POST", query={}, headers=headers, body=body)
        signatures.verify(self.connector().receives, request, {"webhook_secret": "secret_invented"}, NOW)
        with self.assertRaises(signatures.Refused):
            signatures.verify(self.connector().receives, request, {"webhook_secret": "secret_other"}, NOW)


class Destination(NotionCase):
    TYPES = {"order_id": "text", "total": "decimal", "items": "integer", "paid": "boolean", "due": "date", "paid_at": "time",
             "lines": "json", "note": "text"}
    ROW = {"order_id": "1042", "total": Decimal("1249.90"), "items": 2, "paid": True, "due": dt.date(2026, 12, 28),
           "paid_at": dt.datetime(2026, 12, 23, 12, tzinfo=dt.timezone.utc), "lines": [{"sku": "A"}], "note": "Ring", "_v": 1000}

    def save(self, notion, rows, key=("order_id",), columns=None, **more):
        table = {"name": "Orders", "key": list(key), "how": "merge", "columns": columns or self.TYPES}
        return self.ask(notion, "write", batch=values.encode(rows), table=table, **more)

    def cells(self, notion, *names):
        """As páginas que não estão no lixo, com o que cada propriedade guarda."""
        found = []
        for page in notion.pages.values():
            if not page["in_trash"]:
                given = {name: one for name, one in page["properties"].items() if not names or name in names}
                found.append({name: told(one[one["type"]]) if one["type"] in LISTS else one[one["type"]] for name, one in given.items()})
        return found

    def prepare(self, notion, key, columns):
        return self.ask(notion, "prepare", table={"name": "Orders", "key": list(key), "how": "merge", "columns": columns})

    def test_creates_the_properties_once(self):
        notion = self.notion({"Name": "title"})
        for _ in range(2):
            self.good(self.prepare(notion, ["order_id"], self.TYPES))
        self.assertEqual(self.paths(), ["GET databases/db", "GET data_sources/source"])  # na segunda vez não falta nada
        self.assertEqual({name: one["type"] for name, one in notion.source["properties"].items()}, {
            "Name": "title", "order_id": "rich_text", "total": "number", "items": "number", "paid": "checkbox", "due": "date",
            "paid_at": "date", "lines": "rich_text", "note": "rich_text", "_v": "number"})

    def test_uses_the_properties_that_exist(self):
        percent = {"type": "number", "number": {"format": "percent"}}
        notion = self.notion({"Order ID": "title", "Total": percent, "Status": "status", "Tags": "multi_select", "Lines": "relation",
                              "Mail": "email", "Kind": "select"})
        row = {"order_id": "7", "total": Decimal("12.5"), "status": "Paid", "tags": ["Gift", "Rush"], "lines": ["a", "b"],
               "mail": "ana@example.com", "kind": "Web", "_v": 1}
        self.good(self.save(notion, [row], columns={**dict.fromkeys(row, "text"), "tags": "json", "lines": "json", "_v": "integer"}))
        self.assertEqual(self.cells(notion), [{
            "Order ID": "7", "Total": 0.125, "Status": {"name": "Paid"}, "Tags": [{"name": "Gift"}, {"name": "Rush"}],
            "Lines": [{"id": "a"}, {"id": "b"}], "Mail": "ana@example.com", "Kind": {"name": "Web"}, "_v": 1}])

    def test_the_end_of_a_date_is_a_property_of_its_own(self):
        notion, columns = self.notion({"Name": "title", "Due": "date"}), {"order_id": "text", "due": "date", "due_end": "date"}
        row = {"order_id": "1", "due": dt.date(2026, 12, 28), "due_end": dt.date(2026, 12, 30), "_v": 1}
        self.good(self.save(notion, [row], columns=columns))
        self.assertEqual([[one["due_end"]["start"], one["Due"]["start"]] for one in self.cells(notion)], [["2026-12-30", "2026-12-28"]])

    def test_writes_each_value_in_its_own_format(self):
        notion, times = self.notion({"Name": "title"}), {"end": None, "time_zone": None}
        self.good(self.save(notion, [self.ROW]))
        self.assertEqual(self.cells(notion), [{
            "Name": "1042", "order_id": "1042", "total": 1249.9, "items": 2, "paid": True, "due": {"start": "2026-12-28", **times},
            "paid_at": {"start": "2026-12-23T12:00:00Z", **times}, "lines": '[{"sku":"A"}]', "note": "Ring", "_v": 1000}])
        self.good(self.save(notion, [{**dict.fromkeys(self.ROW), "order_id": "1042", "_v": 1001}]))
        self.assertEqual(self.cells(notion), [{
            "Name": "1042", "order_id": "1042", "total": None, "items": None, "paid": False, "due": None, "paid_at": None, "lines": "",
            "note": "", "_v": 1001}])
        self.assertEqual([body["notifications"]["mode"] for _, _, body in notion.wrote], ["silent"] * 2)

    def test_a_column_that_did_not_come_stays(self):
        notion = self.notion({"Name": "title"})
        self.good(self.save(notion, [self.ROW]))
        self.good(self.save(notion, [{"order_id": "1042", "items": 3, "_v": 1001}], columns={"order_id": "text", "items": "integer"}))
        self.assertEqual(self.cells(notion, "items", "note"), [{"items": 3, "note": "Ring"}])

    def test_a_long_text(self):
        notion, long = self.notion({"Name": "title"}), "🎁 Ring the bell. " * 700
        self.good(self.save(notion, [{"order_id": "1", "note": long, "_v": 1}]))
        self.assertEqual(self.cells(notion, "note"), [{"note": long}])

    def test_writing_twice_changes_nothing(self):
        notion, rows = self.notion({"Name": "title"}), [{**self.ROW, "order_id": str(n)} for n in range(60)]
        self.good(self.save(notion, rows))
        before, count = self.cells(notion), len(notion.wrote)
        self.good(self.save(notion, rows))
        self.assertEqual((self.cells(notion), len(before), count, len(notion.wrote)), (before, 60, 60, 60))
        self.assertEqual(self.paths()[2:], ["POST data_sources/source/query"] * 2)  # 50 chaves por vez

    def test_an_older_version_never_wins(self):
        notion, columns = self.notion({"Name": "title"}), {"order_id": "text", "items": "integer"}
        self.good(self.save(notion, [{"order_id": "1", "items": 5, "_v": 200}], columns=columns))
        for old in ({"items": 4, "_v": 100}, {"items": 3, "_v": 200}, {"_v": 150, "_deleted": True}):
            self.good(self.save(notion, [{"order_id": "1", **old}], columns=columns))
        self.assertEqual((self.cells(notion, "items", "_v"), len(notion.wrote)), ([{"items": 5, "_v": 200}], 1))
        self.good(self.save(notion, [{"order_id": "1", "items": 6, "_v": 201}], columns=columns))
        self.assertEqual(self.cells(notion, "items", "_v"), [{"items": 6, "_v": 201}])

    def test_deleted_rows_go_to_the_trash(self):
        notion, columns = self.notion({"Name": "title"}), {"order_id": "text"}
        self.good(self.save(notion, [{"order_id": n, "_v": 1} for n in "123"], columns=columns))
        self.good(self.save(notion, [{"order_id": n, "_v": 2, "_deleted": True} for n in "239"], columns=columns))
        self.assertEqual(self.cells(notion, "order_id"), [{"order_id": "1"}])
        self.assertEqual(notion.wrote[3:], [("PATCH", "page-2", {"in_trash": True}), ("PATCH", "page-3", {"in_trash": True})])

    def test_the_title_of_a_new_page(self):
        notion, columns = self.notion({"Name": "title", "Order": "rich_text"}), {"order": "text", "day": "date"}
        for v in (1, 2):
            self.good(self.save(notion, [{"order": "7", "day": dt.date(2026, 12, 23), "_v": v}], key=("order", "day"), columns=columns))
            self.assertEqual(self.cells(notion, "Name"), [{"Name": "7 2026-12-23" if v == 1 else "Mine"}])
            notion.pages["page-1"]["properties"]["Name"]["title"] = text("Mine")  # a pessoa escreveu outro: fica
        self.good(self.save(notion, [{"name": "Shoes", "order": "8", "_v": 1}], key=("order",), columns={"order": "text", "name": "text"}))
        self.assertEqual(self.cells(notion, "Name")[1], {"Name": "Shoes"})

    def test_an_answer_that_was_lost_does_not_make_two_pages(self):
        notion, columns = self.notion({"Name": "title"}), {"order_id": "text"}
        self.good(self.prepare(notion, ["order_id"], columns))

        def lost(seen):
            if seen.method == "POST" and seen.path == "/v1/pages":
                notion.fail = None
                notion(seen)
                return refused(503, "service_unavailable", "Notion is unavailable.")
        notion.fail = lost
        got = self.save(notion, [{"order_id": "1", "_v": 1}], columns=columns)
        self.assertEqual((got.error["kind"], self.paths().count("POST pages")), ("retry", 1))
        self.good(self.save(notion, [{"order_id": "1", "_v": 1}], columns=columns))
        self.assertEqual((self.cells(notion, "order_id"), self.paths().count("POST pages")), ([{"order_id": "1"}], 0))

    def test_a_change_that_failed_is_repeated(self):
        notion, columns = self.notion({"Name": "title"}), {"order_id": "text"}
        self.good(self.save(notion, [{"order_id": "1", "_v": 1}], columns=columns))

        def once(seen):
            if seen.method == "PATCH":
                notion.fail = None
                return refused(502, "bad_gateway", "Again.")
        notion.fail = once
        with mock.patch("time.sleep"):
            self.good(self.save(notion, [{"order_id": "1", "_v": 2}], columns=columns))
        self.assertEqual((self.cells(notion, "_v"), notion.fail), ([{"_v": 2}], None))

    def test_the_rest_goes_in_the_next_turn(self):
        notion, columns, rows = self.notion({"Name": "title"}), {"order_id": "text"}, [{"order_id": n, "_v": 1} for n in "123"]
        with mock.patch("racky.engine.worker.Context.hurry", return_value=True):
            for turn in (1, 2):
                got = self.save(notion, rows, columns=columns)
                self.assertEqual((got.error["kind"], got.error["after"], len(notion.pages)), ("retry", 1, turn))
            self.good(self.save(notion, rows, columns=columns))
        self.assertEqual(self.cells(notion, "order_id"), [{"order_id": "1"}, {"order_id": "2"}, {"order_id": "3"}])

    def test_keys_of_every_kind(self):
        kinds = {"integer": (-1, 2), "decimal": (Decimal("5.00"), Decimal("0.10")), "text": ("SKU-a", "sku-A"), "boolean": (True, False),
                 "date": (dt.date(2026, 12, 23), dt.date(2026, 1, 2)), "json": ([1, "a"], {"b": 2}),
                 "time": (self.ROW["paid_at"], self.ROW["paid_at"].replace(hour=15))}
        for kind, both in kinds.items():
            notion, columns = self.notion({"Name": "title"}), {"items": "integer", "k": kind}
            for v in (2, 3, 1):  # a última é antiga: só perde se a chave guardada for reconhecida
                self.good(self.save(notion, [{"items": v, "k": k, "_v": v} for k in both], key=("k",), columns=columns))
            self.assertEqual(self.cells(notion, "items"), [{"items": 3}] * 2, kind)

    def test_a_key_of_three_columns(self):
        notion, columns = self.notion({"Name": "title"}), {"n": "integer", "price": "decimal", "day": "date"}
        for v in (1, 2):
            rows = [{"n": n, "price": Decimal("5.00"), "day": dt.date(2026, 12, 23), "_v": v} for n in (-1, 2)]
            self.good(self.save(notion, rows, key=("n", "price", "day"), columns=columns))
        self.assertEqual(self.cells(notion, "n", "_v"), [{"n": -1, "_v": 2}, {"n": 2, "_v": 2}])
        self.assertEqual(self.seen[2].json()["filter"]["or"][0], {"and": [
            {"property": "n", "number": {"equals": -1}}, {"property": "price", "number": {"equals": 5}},
            {"property": "day", "date": {"equals": "2026-12-23"}}]})

    def test_a_page_made_by_hand_is_filled(self):
        notion, columns = self.notion({"Name": "title", "order_id": "rich_text"}), {"order_id": "text", "items": "integer"}
        notion.add("mine", Name=text("Mine"), order_id=text("1"))
        self.good(self.save(notion, [{"order_id": "1", "items": 5, "_v": 7}], columns=columns))
        self.assertEqual(self.cells(notion), [{"Name": "Mine", "order_id": "1", "items": 5, "_v": 7}])

    def test_two_pages_with_the_same_key(self):
        """Alguém duplicou a página à mão: vale a mais nova, e a outra não faz a linha voltar."""
        notion = self.notion({"Name": "title", "order_id": "rich_text", "_v": "number"}, size=1)
        for id, version in (("a", 3), ("b", 9), ("c", None)):
            notion.add(id, order_id=text("1"), _v=version)
        self.good(self.save(notion, [{"order_id": "1", "_v": 5}], columns={"order_id": "text"}))
        self.assertEqual(notion.wrote, [])
        self.good(self.save(notion, [{"order_id": "1", "_v": 10}], columns={"order_id": "text"}))
        self.assertEqual([id for _, id, _ in notion.wrote], ["b"])

    def test_what_notion_cannot_do(self):
        for property, column in (("select", "text"), ("date", "time"), ("checkbox", "boolean")):
            notion = self.notion({"Name": "title", "order_id": property})
            self.stopped(self.prepare(notion, ["order_id"], {"order_id": column}), 'by "order_id"')
        for property, name in (("formula", "Total"), ("people", "Total"), ("files", "Total"), ("rich_text", "_v")):
            notion = self.notion({"Name": "title", name: property})
            self.stopped(self.prepare(notion, ["order_id"], {"order_id": "text", "total": "decimal"}), f'fill "{name}"')

    def test_a_value_that_notion_refuses(self):
        notion = self.notion({"Name": "title"})
        notion.fail = lambda seen: refused(400, "validation_error", "Invalid select option.") if seen.path == "/v1/pages" else None
        self.stopped(self.save(notion, [self.ROW]), "validation_error: Invalid select option.")

    def test_reads_the_newest_first(self):
        notion = self.notion({"Name": "title"}, size=2)
        self.good(self.save(notion, [{"order_id": str(n), "total": Decimal(n), "_v": n} for n in (1, 3, 2, 5, 4)]))
        got = self.good(self.ask(notion, "read", limit=3)).value
        self.assertEqual([(row["order_id"], row["total"], "_v" in row) for row in got["rows"]], [(n, n, False) for n in "543"])
        self.assertEqual(len([path for path in self.paths() if path.endswith("query")]), 2)  # não lê mais do que pediram

    def test_reads_a_database_that_never_received(self):
        notion = self.notion({"Name": "title"})
        for n in range(3):
            notion.add(f"p{n}", Name=text(f"Order {n}"), moved=NOW - 3600 + n * 60)
        got = self.good(self.ask(notion, "read", limit=2)).value
        self.assertEqual(got["rows"], [{"name": "Order 2"}, {"name": "Order 1"}])

    def test_does_not_count(self):
        self.stopped(self.ask(self.notion(), "count"), "how many")


del LibraryCase, NotionCase

if __name__ == "__main__":
    unittest.main()
