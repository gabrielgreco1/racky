"""O conector do BigQuery contra um BigQuery de mentira que roda o SQL de verdade (`tests/fakes/bigquery.py`)."""

from __future__ import annotations

import datetime as dt
import json
import random
import unittest
from decimal import Decimal
from typing import Any
from unittest import mock

from racky import model, values
from racky.connect import auth
from racky.engine import worker
from tests.fakes.bigquery import BigQuery
from tests.helpers import FakeServer
from tests.library_case import LibraryCase

HOST = "bigquery.googleapis.com"
NOW = 1798027200  # 23 de dezembro de 2026, 12:00 UTC
DAY, GB = 86400, 2 ** 30
UTC = dt.timezone.utc


def at(seconds: float = 0) -> str:
    """Uma hora como a tabela de mentira a guarda."""
    return dt.datetime.fromtimestamp(NOW + seconds, UTC).isoformat(" ", "microseconds")[:-3]


class Case(LibraryCase):
    app = "bigquery"

    def setUp(self):
        self.google = BigQuery()

    def ask(self, do, *, config=None, now=NOW, **job):
        self.google.now = float(now)
        with FakeServer(self.google.answer) as server, self.at({HOST: server}), mock.patch("random.random", lambda: 0.0):
            got = self.call(do, config=config, access={"headers": {"Authorization": "Bearer token"}}, connection="google-acme", now=now, **job)
        self.seen = server.seen
        return got

    def said(self, *given, **more):
        error = self.ask(*given, **more).error
        self.assertIsNotNone(error)
        return error["kind"], error["text"]


class Writing(Case):
    TYPES = {"id": "integer", "name": "text", "total": "decimal", "paid": "boolean", "day": "date", "ordered_at": "time", "items": "json"}
    ANA = {"id": 1, "name": 'Ana "A" `x`\n', "total": Decimal("249.90"), "paid": True, "day": dt.date(2026, 12, 23),
           "ordered_at": dt.datetime(2026, 12, 23, 9, 14, 2, 518204, UTC), "items": [{"sku": "A-1", "qty": 2}]}

    def table(self, columns=None, how="merge", key=("id",), name="orders", **more):
        return {"name": name, "key": list(key) if how == "merge" else [], "how": how, "columns": columns or {"id": "integer", "name": "text"}, **more}

    def send(self, *rows, config=None, now=NOW, run=None, **table):
        given = [{"_v": 1, **row} for row in rows]
        return self.ask("write", config={"dataset": "shop", **(config or {})}, now=now, run=run, table=self.table(**table), batch=values.encode(given))

    def kept(self, columns="id, name", name="shop.orders"):
        return self.google.rows(name, columns)

    def said_by(self, got):
        return got.error["kind"], got.error["text"]

    def merges(self):
        return [job for job in self.google.ran if job.statement == "MERGE"]

    def test_the_first_rows_make_the_table(self):
        table = self.table(self.TYPES)
        self.good(self.ask("prepare", config={"dataset": "shop"}, table=table))
        empty = {**dict.fromkeys(self.TYPES), "id": 2}
        self.good(self.send(self.ANA, {**empty, "_v": 2}, columns=self.TYPES))
        made = self.google.tables["acme-data.shop.orders"]
        self.assertEqual(made.types, {"id": "INT64", "name": "STRING", "total": "NUMERIC", "paid": "BOOL", "day": "DATE", "ordered_at": "TIMESTAMP",
                                      "items": "JSON", "_v": "INT64"})
        self.assertEqual((made.about["timePartitioning"], made.about["clustering"]), ({"type": "MONTH", "field": "ordered_at"}, {"fields": ["id"]}))
        read = self.good(self.ask("read", config={"dataset": "shop"}, table=table, limit=10))
        self.assertEqual(values.decode(read.value), [empty, self.ANA])
        self.assertEqual(self.good(self.ask("count", config={"dataset": "shop"}, table=table)).value, 2)
        self.assertEqual([name for name in self.google.tables if "_racky_in_" in name], [], "nothing is left behind")

    def test_the_same_thing_twice_and_out_of_order(self):
        self.good(self.send({"id": 1, "name": "new", "_v": 5}, {"id": 2, "name": "b", "_v": 5}))
        self.good(self.send({"id": 1, "name": "new", "_v": 5}, {"id": 2, "name": "b", "_v": 5}))
        self.assertEqual(len(self.merges()), 1, "the batch that was already written costs nothing")
        self.good(self.send({"id": 1, "name": "old", "_v": 4}, {"id": 2, "_deleted": True, "_v": 4}, {"id": 3, "name": "c", "_v": 1}))
        self.assertEqual(self.kept(), [(1, "new"), (2, "b"), (3, "c")])
        self.good(self.send({"id": 2, "_deleted": True, "_v": 6}, {"id": 9, "_deleted": True, "_v": 6}))
        self.assertEqual(self.kept(), [(1, "new"), (3, "c")])

    def test_of_the_same_key_the_newest_wins(self):
        self.good(self.send({"id": 1, "name": "b", "_v": 7}, {"id": 1, "name": "a", "_v": 3}, {"id": 2, "name": "x", "_v": 1}, {"id": 2, "name": "y", "_v": 1}))
        self.assertEqual(self.kept(), [(1, "b"), (2, "y")])

    def test_an_empty_key_stops_before_it_costs(self):
        self.assertEqual(self.said_by(self.send({"id": None, "name": "x"})), ("stop", '"id" is empty in a row, and it is what tells one row from another.'))
        self.assertEqual(self.google.ran, [])

    def test_a_table_that_only_grows(self):
        columns = {"n": "integer"}
        for ids in (["a", "b"], ["b", "c"], ["a", "b", "c"]):
            self.good(self.send(*({"n": 7} for _ in ids), how="append", columns=columns, ids=ids))
        self.assertEqual(self.kept("_row, n"), [("a", 7), ("b", 7), ("c", 7)])
        for run in (45, 45, 46):  # sem o id do motor: a mesma corrida de novo não repete, e duas linhas iguais continuam duas
            self.good(self.send({"n": 1}, {"n": 1}, how="append", columns=columns, name="log", run=run))
        self.assertEqual(len(self.kept("n", "shop.log")), 4)

    def test_columns_that_come_later_or_get_wider(self):
        self.good(self.send({"id": 1, "total": 2}, columns={"id": "integer", "total": "integer"}))
        self.good(self.send({"id": 2, "total": Decimal("1.5"), "city": "Rio"}, columns={"id": "integer", "total": "decimal", "city": "text"}))
        self.good(self.send({"id": 3, "total": Decimal("0.123456789012")}, columns={"id": "integer", "total": "decimal"}))
        self.assertEqual(self.google.tables["acme-data.shop.orders"].types["total"], "BIGNUMERIC")
        self.good(self.send({"id": 4, "total": "about 7"}, columns={"id": "integer", "total": "text"}))
        self.assertEqual(self.kept("id, total, city"), [(1, "2", None), (2, "1.5", "Rio"), (3, "0.123456789012", None), (4, "about 7", None)])
        self.assertEqual(self.google.tables["acme-data.shop.orders"].about["labels"], {"made_by": "racky"})

    def test_a_table_of_the_person_keeps_its_shape(self):
        self.google.table("shop.orders", {"ID": "STRING", "Name": "STRING", "note": "STRING"}, [("1", "a", "mine")])
        self.good(self.send({"id": 1, "name": "b"}, {"id": 2, "name": "c"}))
        self.assertEqual(self.kept("ID, Name, note, _v"), [("1", "b", "mine", 1), ("2", "c", None, 1)])
        self.google.table("shop.days", {"id": "INT64", "name": "DATE"})
        self.assertEqual(self.said_by(self.send({"id": 1, "name": "Ana"}, name="days")), ("stop", '"name" is DATE in BigQuery, and a row has "Ana" in it.'))
        self.google.table("shop.lists", {"id": "INT64", "name": {"type": "STRING", "mode": "REPEATED"}})
        self.assertIn("Racky cannot write to it", self.said_by(self.send({"id": 1, "name": "Ana"}, name="lists"))[1])

    def test_names_never_become_part_of_the_command(self):
        self.good(self.send({"id": 1, "name": "a"}, name="acme-data.shop.order-lines"))
        self.assertEqual(self.kept(name="shop.order-lines"), [(1, "a")])
        for name in ("orders`; DROP TABLE x", "a.b.c.d", "", "orders)"):
            self.assertIn("is not a table. Write it like orders", self.said_by(self.send({"id": 1}, name=name))[1])
        self.assertEqual(worker._module(str(self.folder), "connector.py")._quoted("a`b\\"), "`a\\`b\\\\`")

    def test_capital_letters_in_a_column(self):
        """O BigQuery guarda o nome como veio e o compara sem olhar maiúsculas."""
        self.good(self.send({"id": 1, "Total": 2}, columns={"id": "integer", "Total": "integer"}))
        ran = len(self.google.jobs)
        self.good(self.send({"id": 2, "total": 3}, columns={"id": "integer", "total": "integer"}))
        self.assertEqual(len(self.google.jobs), ran + 2, "a load and a merge: no column is added again")
        self.good(self.send({"id": 3, "TOTAL": Decimal("1.5")}, columns={"id": "integer", "TOTAL": "decimal"}))
        self.good(self.send({"id": 4, "Total": "about 7"}, columns={"id": "integer", "Total": "text"}))
        self.assertEqual(self.kept("id, total"), [(1, "2"), (2, "3"), (3, "1.5"), (4, "about 7")])
        self.assertEqual(self.said_by(self.send({"id": 5, "Name": "a", "name": "b"}, columns={"id": "integer", "Name": "text", "name": "text"})),
                         ("stop", 'BigQuery sees "Name" and "name" as the same column. Rename one of them in the pipeline.'))

    def test_a_number_bigger_than_bigquery_takes(self):
        kind, text = self.said_by(self.send({"id": 1, "total": Decimal("1E+50")}, columns={"id": "integer", "total": "decimal"}))
        self.assertEqual(kind, "stop")
        self.assertIn('"total" is BIGNUMERIC in BigQuery, and a row has', text)
        self.good(self.send({"id": 1, "total": Decimal("9E+37")}, columns={"id": "integer", "total": "decimal"}))

    def test_names_of_columns(self):
        columns = {"id": "integer", "select": "text", "a b": "text", "ação": "text", "c" * 200: "text"}
        self.good(self.send({"id": 1}))
        for turn in (1, 2):
            self.good(self.send({"id": 1, **{name: str(turn) for name in [*columns][1:]}, "_v": turn + 1}, columns=columns))
        self.assertEqual(self.kept("*"), [(1, None, 3, "2", "2", "2", "2")])
        kind, text = self.said_by(self.send({"id": 1, "price ($)": "9"}, columns={"id": "integer", "price ($)": "text"}))
        self.assertEqual(kind, "stop")
        self.assertIn('Invalid field name "price ($)"', text)

    def test_a_dataset_that_cannot_exist(self):
        for name in ("my data", "ação", "a/b", "../x", "shop?x=1"):
            self.assertEqual(self.said_by(self.send({"id": 1}, config={"dataset": name})),
                             ("stop", f'"{name}" is not the name of a dataset. It has only letters, numbers and _, like shop.'))
            self.assertEqual(self.google.jobs, {})
        self.google.projects = ["example.com:acme"]
        for name, config in (("orders", {}), ("shop.orders", {}), ("example.com:acme.shop.orders", {}), ("orders", {"project": "example.com:acme"})):
            self.good(self.send({"id": 1, "name": "a"}, name=name, config=config))
        self.assertEqual([name for name in self.google.tables if "racky" not in name], ["example.com:acme.shop.orders"])

    def test_a_dataset_that_does_not_exist(self):
        self.google.datasets.clear()
        kind, text = self.said_by(self.send({"id": 1, "name": "a"}))
        self.assertEqual(kind, "stop")
        self.assertIn('There is no dataset "shop" in acme-data.', text)
        self.good(self.send({"id": 1, "name": "a"}, config={"location": "southamerica-east1"}))
        self.assertEqual((self.google.datasets, self.kept()), ({"shop": "southamerica-east1"}, [(1, "a")]))

    def test_the_date_that_splits_the_table(self):
        for config, field in (({}, "created_on"), ({"partition": "updated_at"}, "updated_at")):
            self.google = BigQuery()
            columns = {"id": "integer", "updated_at": "time", "created_on": "date"}
            self.good(self.send({"id": 1}, columns=columns, config=config))
            self.assertEqual(self.google.tables["acme-data.shop.orders"].about["timePartitioning"]["field"], field)
        self.google = BigQuery()
        self.assertIn("is not a column with a date or a time", self.said_by(self.send({"id": 1}, config={"partition": "name"}))[1])

    def test_a_big_table_waits_for_its_share_of_the_month(self):
        """Uma tabela de 30 GB: cada gravação lê 60. Três cabem na semana adiantada; depois disso, cada uma espera o que custou."""
        self.good(self.send({"id": 0, "name": "a"}))
        self.google.tables["acme-data.shop.orders"].size = 30 * GB
        done, wait = 0, None
        for n in range(1, 20):
            got = self.send({"id": n, "name": "a"})
            if got.error:
                wait = got.error
                break
            done += 1
        self.assertEqual((done, wait["kind"]), (3, "retry"))
        self.assertIn('raise "Monthly budget"', wait["text"])
        self.assertTrue(DAY < wait["after"] < 3 * DAY, wait["after"])
        self.assertEqual(self.said_by(self.send({"id": 99, "name": "a"}, now=NOW + wait["after"] - 60))[0], "retry")
        self.good(self.send({"id": 99, "name": "a"}, now=NOW + wait["after"] + 60))
        self.good(self.send({"id": 100, "name": "a"}, config={"monthly_usd": 100}))
        self.assertLess(self.google.billed(), 2 ** 40)

    def test_tables_side_by_side_share_the_free_part(self):
        """O TiB de graça é um só: três tabelas de 50 GB, gravadas sempre que o conector deixa, cabem nele juntas."""
        names, ready = ("one", "two", "three"), {}
        for name in names:
            self.good(self.send({"id": 0, "name": "a"}, name=name))
            self.google.tables[f"acme-data.shop.{name}"].size, ready[name] = 50 * GB, NOW
        for turn in range(1, 200):
            name = min(names, key=ready.__getitem__)
            if ready[name] > NOW + 30 * DAY:
                break
            got = self.send({"id": turn, "name": "a"}, name=name, now=ready[name])
            ready[name] += got.error["after"] + 1 if got.error else 60
        self.assertGreater(ready[name], NOW + 30 * DAY)
        self.assertTrue(0.5 < self.google.billed() / 2 ** 40 <= 1, self.google.billed() / 2 ** 40)

    def test_a_table_too_big_for_one_write_is_refused_without_a_charge(self):
        self.good(self.send({"id": 1, "name": "a"}))
        self.google.tables["acme-data.shop.orders"].size, before = 500 * GB, self.google.billed()
        kind, text = self.said_by(self.send({"id": 2, "name": "b"}))
        self.assertEqual(kind, "stop")
        self.assertIn("reads 1,000.0 GB, about $6.10 each time", text)
        self.assertEqual(self.google.billed(), before)
        self.assertIn('"monthly_usd" must be a number', self.said_by(self.send({"id": 2}, config={"monthly_usd": -5}))[1])

    def test_an_answer_that_gets_lost_does_not_write_twice(self):
        for what in ("MERGE", "PATCH", "upload"):
            with self.subTest(what):
                self.google = BigQuery()
                lost = iter([True])
                self.google.lost = lambda seen: (what.encode() in seen.body or what in (seen.method, seen.path.split("/")[1])) and next(lost, False)
                with mock.patch("time.sleep"):
                    self.good(self.send({"n": 1}, {"n": 2}, how="append", columns={"n": "integer"}, ids=["a", "b"]))
                self.assertIsNone(next(lost, None), "something was lost")
                self.assertEqual((self.kept("n"), len(self.merges())), ([(1,), (2,)], 1))

    def test_two_that_write_at_once_do_not_make_two_rows(self):
        """O primeiro morreu esperando a resposta e o motor mandou de novo: o segundo espera o trabalho do primeiro terminar."""
        self.google.slow = 3
        first = self.send({"id": 1, "name": "a"}, now=NOW)
        self.good(first)
        self.google.slow = 1000
        clock = mock.patch.object(worker.time, "time", lambda: NOW)
        with clock, mock.patch("time.sleep", side_effect=[None, None, KeyboardInterrupt]):
            self.assertIsNotNone(self.send({"id": 2, "name": "b"}).error)
        running = next(job for job in self.google.jobs.values() if job.left)
        running.left = 2
        with mock.patch("time.sleep"):
            self.good(self.send({"id": 2, "name": "b"}))
        self.assertEqual((self.kept(), len(self.merges())), ([(1, "a"), (2, "b")], 2))

    def test_a_job_that_was_announced_and_never_started_cannot_wake_up_later(self):
        self.google.before = lambda seen: (500, "") if seen.method == "POST" and seen.path.endswith("/jobs") and b"MERGE" in seen.body else None
        with mock.patch("time.sleep"):
            self.assertEqual(self.send({"id": 1, "name": "a"}).error["kind"], "retry")
        late = next(one for one in self.seen if b"MERGE" in one.body)
        self.google.before = lambda seen: None
        self.good(self.send({"id": 1, "name": "a"}))
        self.assertEqual(self.google.answer(late)[0], 409)
        self.assertEqual((self.kept(), len(self.merges())), ([(1, "a")], 1))

    def test_each_refusal_says_what_to_do(self):
        def refuse(status, reason, message="It failed"):
            return status, {"error": {"code": status, "message": message, "errors": [{"reason": reason}], "details": [{"reason": reason}]}}
        for answer, kind, text in (
                (refuse(401, "authError"), "sign_in", "no longer valid"),
                (refuse(403, "ACCESS_TOKEN_SCOPE_INSUFFICIENT"), "sign_in", "leave that box checked"),
                (refuse(403, "accessNotConfigured"), "stop", "BigQuery is off"),
                (refuse(403, "billingNotEnabled"), "stop", "Turn billing on"),
                (refuse(400, "invalidQuery", "UPDATE would affect rows in the streaming buffer"), "retry", "streamed in the last minutes"),
                (refuse(403, "quotaExceeded"), "retry", "BigQuery answered: It failed."),
                (refuse(403, "accessDenied"), "stop", "BigQuery answered: It failed.")):
            self.google.before = lambda seen: answer
            with mock.patch("time.sleep"):
                got = self.said_by(self.send({"id": 1, "name": "a"}))
            self.assertEqual(got[0], kind, got)
            self.assertIn(text, got[1])

    def test_before_the_first_row(self):
        table = self.table()
        self.assertEqual(self.good(self.ask("read", config={"dataset": "shop"}, table=table, limit=5)).value["rows"], [])
        self.assertEqual(self.good(self.ask("count", config={"dataset": "shop"}, table=table)).value, 0)
        self.assertEqual(self.google.jobs, {})

    def test_the_end_of_a_big_table_is_read_for_free(self):
        self.good(self.send(*({"id": n, "name": str(n)} for n in range(5))))
        self.google.tables["acme-data.shop.orders"].size, before = 5 * GB, self.google.billed()
        got = self.good(self.ask("read", config={"dataset": "shop"}, table=self.table(), limit=2))
        self.assertEqual((values.decode(got.value), self.google.billed()), ([{"id": 4, "name": "4"}, {"id": 3, "name": "3"}], before))


class Reading(Case):
    FIELDS = {"id": "INT64", "name": "STRING", "updated_at": "TIMESTAMP"}
    CONFIG: dict[str, Any] = {"dataset": "shop", "table": "orders", "cursor": "updated_at"}

    def make(self, *rows):
        return self.google.table("shop.orders", self.FIELDS, list(rows))

    def fetch(self, position=None, *, now=NOW, **config):
        return self.ask("fetch", config={**self.CONFIG, **config}, cursor=position, now=now)

    def ids(self, got):
        return sorted(row["id"] for row in self.good(got).raw("rows"))

    def test_rows_come_with_their_types(self):
        fields = {"id": "INT64", "total": "NUMERIC", "rate": "FLOAT64", "paid": "BOOL", "day": "DATE", "at": "TIMESTAMP", "local": "DATETIME", "raw": "BYTES",
                  "more": "JSON", "tags": {"type": "STRING", "mode": "REPEATED"},
                  "address": {"type": "RECORD", "fields": [{"name": "city", "type": "STRING"}, {"name": "zip", "type": "INTEGER"}]}}
        self.google.table("shop.orders", fields, [(1, 249.9, 0.5, 1, "2026-12-23", at(), "2026-12-23 09:00:00.000000", b"\0\xff", 'JSON{"a":[1.5]}',
                                                   'JSON["x","y"]', 'JSON{"city":"Rio","zip":7}'), (2, *[None] * 10)])
        for config in ({"table": "orders"}, {"table": "acme-data.shop.orders"}, {"table": "", "query": "select * from shop.orders;"}):
            got = self.good(self.fetch(**{"cursor": "", **config}))
            self.assertEqual(got.raw("rows")[0], {
                "id": 1, "total": "249.9", "rate": "0.5", "paid": True, "day": "2026-12-23", "at": "2026-12-23T12:00:00Z", "local": "2026-12-23T09:00:00Z",
                "raw": "AP8=", "more": {"a": ["1.5"]}, "tags": ["x", "y"], "address": {"city": "Rio", "zip": 7}})
            self.assertEqual((got.raw("rows")[1]["id"], got.raw("rows")[1]["tags"], got.cursor), (2, [], None))

    def test_only_what_changed_comes_again_and_nothing_new_is_free(self):
        self.make((1, "a", at(-30 * DAY)), (2, "b", at(-DAY)), (3, "c", at(-60)))
        first = self.fetch()
        self.assertEqual(self.ids(first), [1, 2, 3])
        second = self.fetch(first.cursor)
        self.assertEqual(self.ids(second), [2, 3], "the last week is read once more, and the engine drops what it knows")
        spent = self.google.billed()
        third = self.fetch(second.cursor, now=NOW + 3600)
        self.assertEqual((third.pages, self.google.billed()), ([], spent))
        self.google.do("shop.orders", "UPDATE {} SET name = 'B', updated_at = ? WHERE id = 2", at(60))
        self.google.insert("shop.orders", (4, "late", at(-3 * DAY)), (5, "same time", at(-60)))
        self.assertEqual(self.ids(self.fetch(second.cursor)), [2, 3, 4, 5], "3 is in the same hour as 5")

    def test_a_row_without_a_date_and_one_from_the_future(self):
        self.make((1, "a", at(-60)), (2, "empty", None), (3, "future", at(4 * 365 * DAY)))
        first = self.fetch()
        self.assertEqual(self.ids(first), [1, 2, 3])
        self.google.insert("shop.orders", (4, "today", at(-30)))
        self.google.do("shop.orders", "UPDATE {} SET name = 'still empty' WHERE id = 2")
        found = self.ids(self.fetch(first.cursor))
        self.assertTrue({2, 4} <= set(found), found)

    def test_a_table_made_again_starts_over(self):
        self.make((1, "a", at(-60)))
        first = self.good(self.fetch())
        self.google.do("shop.orders", "UPDATE {} SET updated_at = ?", at(-90 * DAY))
        self.assertEqual(self.ids(self.fetch(first.cursor)), [1])
        self.google.table("shop.others", self.FIELDS, [(9, "z", at(-90 * DAY))])
        self.assertEqual(self.ids(self.fetch(first.cursor, table="others")), [9], "another table does not use the position of this one")

    def test_a_number_that_grows(self):
        self.make((1, "a", None), (5000, "b", None))
        first = self.fetch(cursor="ID")
        self.assertEqual(self.ids(first), [1, 5000])
        self.google.insert("shop.orders", (5001, "c", None))
        again = self.fetch(first.cursor, cursor="ID")
        self.assertIn(5001, self.ids(again))
        self.assertNotIn(1, self.ids(again))

    def test_the_permission_to_read_is_enough(self):
        self.make((1, "a", at(-60)), (2, "b", at(-30)))
        self.google.only_reads = True
        first = self.fetch()
        self.assertEqual(self.ids(first), [1, 2])
        self.google.insert("shop.orders", (3, "c", at(-10)))
        self.assertIn(3, self.ids(self.fetch(first.cursor)))
        self.assertEqual(self.ids(self.fetch(table="", query="select id, updated_at from shop.orders")), [1, 2, 3])
        connector = model.connector(json.loads((self.folder / "connector.json").read_text()), self.folder)
        self.assertEqual([auth.scopes(connector, tables) for tables in (("rows",), ("write",))],
                         [["https://www.googleapis.com/auth/bigquery.readonly"], ["https://www.googleapis.com/auth/bigquery"]])

    def test_an_answer_that_gets_lost_does_not_ask_twice(self):
        self.make((1, "a", at(-60)))
        lost = []
        self.google.lost = lambda seen: seen.path.endswith("/queries") and b"dryRun" not in seen.body and not lost and not lost.append(1)
        with mock.patch("time.sleep"):
            self.assertEqual(self.ids(self.fetch()), [1])
        self.assertEqual((len(lost), len(self.google.ran)), (1, 1))

    def test_a_long_result_goes_on_from_where_it_stopped(self):
        self.make(*((n, "x", at(-n)) for n in range(25)))
        module, found, cursor = worker._module(str(self.folder), "connector.py"), [], None
        with mock.patch.object(module, "PAGE", 10), mock.patch.object(worker.Context, "hurry", lambda ctx: True):
            for turn in range(3):
                got = self.good(self.fetch(cursor))
                found, cursor = found + self.ids(got), got.cursor
                self.assertEqual("job" in cursor, turn < 2)
                if turn == 0:
                    self.google.insert("shop.orders", (99, "new", at(5)))  # o resultado que está sendo lido não muda
        self.assertEqual(sorted(found), [*range(25)])
        self.assertIn(99, self.ids(self.fetch(cursor)))

    def test_a_result_that_google_already_threw_away(self):
        self.make(*((n, "x", at(-n)) for n in range(25)))
        with mock.patch.object(worker._module(str(self.folder), "connector.py"), "PAGE", 10), mock.patch.object(worker.Context, "hurry", lambda ctx: True):
            first = self.good(self.fetch())
        self.google.jobs.clear()
        lost = self.good(self.fetch(first.cursor))
        self.assertEqual(lost.raw("rows"), [])
        self.assertEqual(self.ids(self.fetch(lost.cursor)), [*range(25)])

    def test_a_reading_that_costs_too_much_is_refused(self):
        self.make((1, "a", at())).size = 3 * GB
        kind, text = self.said("fetch", config=self.CONFIG)
        self.assertEqual((kind, text), ("stop", 'This reads 3.0 GB, about $0.02 each time. Raise "Most to read" to allow it, or read fewer columns.'))
        self.assertEqual(self.google.billed(), 0)
        self.assertEqual(self.said("fetch", config={**self.CONFIG, "max_gb": 0})[0], "stop", "zero is not without a limit")
        self.assertEqual(self.ids(self.fetch(max_gb=4)), [1])

    def test_what_people_get_wrong(self):
        self.make((1, "a", at()))
        for config, text in (({"table": ""}, "Choose a table or write a query"), ({"query": "select 1"}, "Choose a table or write a query"),
                             ({"cursor": "changed"}, 'There is no column "changed" here. The columns are: id, name, updated_at.'),
                             ({"cursor": "name"}, '"name" is STRING, so Racky cannot tell what is new by it.'),
                             ({"project": "acme data"}, '"acme data" is not the ID of a project.')):
            kind, said = self.said("fetch", config={**self.CONFIG, **config})
            self.assertEqual(kind, "stop")
            self.assertIn(text, said)
        self.google.projects.append("acme-other")
        self.assertIn('Fill in "Project". This sign-in can use acme-data, acme-other.', self.said("fetch", config=self.CONFIG)[1])
        self.assertEqual(self.ids(self.fetch(project="acme-data")), [1])

    def test_a_query_cannot_change_anything(self):
        self.make((1, "a", at()))
        for query in ("select 1 as id) as t; DELETE FROM shop.orders WHERE true; select * from (select 1 as id", "select 1 as id; DROP TABLE shop.orders"):
            for cursor in ("", "id"):
                self.assertEqual(self.said("fetch", config={"dataset": "shop", "query": query, "cursor": cursor}),
                                 ("stop", "This query does more than read. Use one query that starts with select."))
        self.assertEqual((self.google.jobs, len(self.google.rows("shop.orders"))), ({}, 1))

    def test_the_sign_in_is_proved(self):
        self.assertEqual(self.good(self.ask("test")).value, {"account": "acme-data"})
        self.google.projects = []
        self.assertIn("sees no Google Cloud project", self.said("test")[1])

    def test_nothing_is_lost(self):
        """Um programa grava, muda e atrasa linhas enquanto lemos, às vezes parando no meio. No fim temos a última versão de todas."""
        module = worker._module(str(self.folder), "connector.py")
        for seed in range(6):
            dice, now, cursor, have, truth = random.Random(seed), NOW, None, {}, {}
            self.google = BigQuery()
            self.make()
            for step in range(25):
                now += dice.choice((60, 3600, DAY))
                for _ in range(dice.randrange(4)):
                    id, moment = dice.randrange(30), at(now - NOW - dice.choice((0, 0, 60, 5 * DAY)))
                    if id in truth and moment < truth[id][2]:
                        continue  # a linha antiga que muda sem mudar a hora fica de fora: está dito no topo do conector
                    if id in truth:
                        self.google.do("shop.orders", "DELETE FROM {} WHERE id = ?", id)
                    truth[id] = (id, f"{seed}.{step}", moment)
                    self.google.insert("shop.orders", truth[id])
                with mock.patch.object(module, "PAGE", 3), mock.patch.object(worker.Context, "hurry", lambda ctx: dice.random() < 0.3):
                    got = self.good(self.fetch(cursor, now=now))
                have |= {row["id"]: row["name"] for row in got.raw("rows")}
                cursor = got.cursor
            for _ in range(2):
                got = self.good(self.fetch(cursor, now=now))
                have |= {row["id"]: row["name"] for row in got.raw("rows")}
                cursor = got.cursor
            self.assertEqual(have, {id: row[1] for id, row in truth.items()}, seed)


if __name__ == "__main__":
    unittest.main()
