"""Uma API qualquer descrita só em config: cada jeito de virar página chega ao fim, sem repetir para sempre e sem parar antes da hora."""
from __future__ import annotations

import base64
import datetime as dt
import itertools
import json
import unittest
from decimal import Decimal
from unittest import mock

from racky import clean, model, values
from racky.engine import worker
from tests.helpers import FakeServer, Seen
from tests.library_case import LibraryCase

HOST = "api.example.com"
NOW = 1798027200  # 23/12/2026, 12:00 UTC
ITEMS = [{"id": n, "updated_at": f"2026-12-23T0{n}:00:00Z"} for n in range(1, 8)]


def undone(ask, change, key) -> tuple[int, list]:
    """Uma mudança é lida, o processo cai depois de uma página (com a posição dela guardada ou não), e a pessoa desfaz a mudança. Passa por todas as
    páginas, e devolve em quantas caiu e em quais o destino ficou diferente do app.

    Do motor fica só o que ele promete: a página que saiu chega, e a linha idêntica a outra passa uma vez.
    """
    wrong = []
    for cut in itertools.count():
        page, saved = divmod(cut, 2)
        there, passed, cursor = {}, set(), None

        def take(pages, there=there, passed=passed):
            for one in pages:
                for row in (row for batch in one["tables"].values() for row in values.decode(batch)):
                    text = values.dumps(values.plain(row))
                    if text not in passed:
                        there[row[key]] = {name: value for name, value in row.items() if not name.startswith("_")}
                    passed.add(text)
            return pages[-1]["cursor"]
        change(False)
        cursor = take(ask(None).pages)
        change(True)
        pages = ask(cursor).pages
        if page == len(pages):
            return cut, wrong
        places = [cursor, *(one["cursor"] for one in pages)]
        take(pages[:page + 1])
        cursor, right = places[page + saved], change(False)
        for _ in range(3):
            cursor = take(ask(cursor).pages)
        if there != right:
            wrong.append((page, bool(saved)))


class HttpApi(LibraryCase):
    app = "http_api"

    def setUp(self):
        self.server = self.enterContext(FakeServer(lambda seen: self.answer(seen)))

    def ask(self, answer, cursor=None, access=None, hosts=(HOST,), run=None, most=10 ** 6, now=NOW, job=None, **config):
        """`most`: quantos pedidos cabem no tempo desta chamada."""
        self.answer, before = answer, len(self.server.seen)
        with self.at(dict.fromkeys(hosts, self.server)), \
                mock.patch.object(worker.Context, "hurry", lambda ctx: len(self.server.seen) - before >= most):
            got = self.call("fetch", config={"host": HOST, "path": "/v1/orders", **config}, access=access, cursor=cursor, run=run, now=now, **(job or {}))
        self.seen = self.server.seen[before:]
        return got

    def round(self, most, answer, cursor=None, **ask):
        """Como o motor: enquanto o tempo acabar antes, pergunta de novo a partir do cursor. Devolve tudo que veio."""
        found = []
        for _ in range(50):
            found.append(self.good(self.ask(answer, cursor, most=most, **ask)))
            if len(self.seen) < most or found[-1].cursor == cursor:
                return found
            cursor = found[-1].cursor
        self.fail("this round never ends")

    def ids(self, got) -> list[int]:
        return [item["id"] for item in self.good(got).raw("items")]

    def place(self, got) -> dict:
        """O cursor sem a memória do que já seguiu."""
        return {name: value for name, value in got.cursor.items() if name not in ("reading", "known", "here")}

    def plain(self, got) -> list[dict]:
        return [{name: value for name, value in row.items() if name != "_reading"} for row in self.good(got).raw("items")]

    def stopped(self, got) -> str:
        self.assertIsNotNone(got.error)
        self.assertEqual(got.error["kind"], "stop", got.error)
        return got.error["text"]

    # Uma página ------------------------------------------------------------------------------------------------------------------
    def test_the_answer_is_the_list(self):
        got = self.ask(lambda seen: (200, ITEMS), params={"status": "paid", "open": True}, headers={"X-Version": 3})
        self.assertEqual(self.ids(got), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual((self.seen[0].method, self.seen[0].path, self.seen[0].query), ("GET", "/v1/orders", {"status": "paid", "open": "true"}))
        self.assertEqual((self.seen[0].headers["x-version"], self.seen[0].headers["accept"]), ("3", "application/json"))
        self.assertEqual(len(self.seen), 1)

    def test_the_list_is_inside_the_answer(self):
        self.assertEqual(self.ids(self.ask(lambda seen: (200, {"data": {"items": ITEMS[:2]}}), list="data.items")), [1, 2])
        self.assertEqual(self.ids(self.ask(lambda seen: (200, {"data": {"items": None}}), list="data.items")), [])

    def test_a_missing_list_says_where_the_lists_are(self):
        body = {"meta": {"count": 2}, "result": {"orders": ITEMS, "refunds": []}, "tags": ["a"]}
        self.assertEqual(self.stopped(self.ask(lambda seen: (200, body))), 'Say in "list" where the rows are. Lists here: result.orders, result.refunds.')
        self.assertEqual(self.stopped(self.ask(lambda seen: (200, body), list="data")),
                         'There is no "data" in the answer. Lists here: result.orders, result.refunds.')
        text = self.stopped(self.ask(lambda seen: (200, {"errors": [{"message": "Unknown field total"}]}), list="data.orders"))
        self.assertEqual(text, 'There is no "data.orders" in the answer. The API says: Unknown field total')

    def test_one_object_is_one_row_and_a_loose_value_too(self):
        self.assertEqual(self.plain(self.ask(lambda seen: (200, {"date": "2026-12-23", "rate": 5.66}))), [{"date": "2026-12-23", "rate": "5.66"}])
        self.assertEqual(self.plain(self.ask(lambda seen: (200, ["BRL", "EUR"]))), [{"value": "BRL"}, {"value": "EUR"}])

    # Páginas ---------------------------------------------------------------------------------------------------------------------
    def test_pages_by_link_in_the_header(self):
        def answer(seen: Seen):
            page = int(seen.query.get("page") or 1)
            link = f'<https://{HOST}/v1/orders?page={page - 1}>; rel="prev", <https://{HOST}/v1/orders?page={page + 1}&size=3>; rel="next"'
            return 200, ITEMS[(page - 1) * 3:page * 3], {"link": link if page < 3 else f'<https://{HOST}/v1/orders?page=2>; rel="prev"'}
        self.assertEqual(self.ids(self.ask(answer, paging="next", params={"size": 3})), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual([one.query for one in self.seen], [{"size": "3"}, {"page": "2", "size": "3"}, {"page": "3", "size": "3"}])

    def test_pages_by_link_in_the_answer(self):
        """O link pode vir pela metade ou sem o `s` do https, de uma API atrás de um proxy."""
        links = {"": "/v1/orders?after=3", "3": f"http://{HOST}/v1/orders?after=6", "6": None}

        def answer(seen: Seen):
            after = seen.query.get("after", "")
            return 200, {"data": ITEMS[int(after or 0):int(after or 0) + 3], "links": {"next": links[after]}}
        self.assertEqual(self.ids(self.ask(answer, paging="next", list="data", page_at="links.next")), [1, 2, 3, 4, 5, 6, 7])

    def test_a_link_to_another_site_is_not_followed(self):
        got = self.ask(lambda seen: (200, {"data": ITEMS, "next": "https://evil.example.net/v1/orders"}), paging="next", list="data", page_at="next")
        self.assertIn("The next page is at evil.example.net", self.stopped(got))
        self.assertEqual(len(self.seen), 1)

    def test_pages_by_number_end_in_every_way_an_api_ends(self):
        def pages(after_the_end):
            def answer(seen: Seen):
                page = int(seen.query["page"])
                return (200, ITEMS[(page - 1) * 3:page * 3]) if page <= 3 else after_the_end
            return answer
        for name, answer, config, requests in (
                ("a short page and a refusal", pages((400, {"message": "Invalid page"})), {"size_param": "per_page", "page_size": 3}, 4),
                ("an empty page", pages((200, [])), {}, 4),
                ("not found", pages((404, {"detail": "Invalid page."})), {}, 4),
                ("the last page again", pages((200, ITEMS[6:])), {}, 4)):
            with self.subTest(name):
                got = self.ask(answer, paging="page", **config)
                self.assertEqual(sorted(set(self.ids(got))), [1, 2, 3, 4, 5, 6, 7])
                self.assertEqual([one.query["page"] for one in self.seen], [str(n + 1) for n in range(requests)])

    def test_an_api_that_sends_less_than_asked_is_read_to_the_end(self):
        """Pedir 100 por página a quem só manda até 3 não pode acabar na primeira: a página veio curta, e ainda havia mais."""
        for paging, first in (("page", 1), ("offset", 0)):
            def answer(seen: Seen, paging=paging):
                at = int(seen.query[paging])
                found = ITEMS[at:][:3] if paging == "offset" else ITEMS[at * 3 - 3:][:3]
                return (200, found) if found else (status, {"message": "rest_post_invalid_page_number"})
            for status in (400, 404, 422):
                for most in (1, 2, 3, 10 ** 6):
                    with self.subTest(paging, status=status, most=most):
                        found = self.round(most, answer, paging=paging, size_param="per_page", page_size=100)
                        self.assertEqual([id for got in found for id in self.ids(got)], [1, 2, 3, 4, 5, 6, 7])

    def test_what_was_read_before_a_refusal_is_not_read_again(self):
        """60 pedidos por hora e páginas de 10: recomeçar do zero a cada recusa gastaria a hora sempre nas mesmas páginas, para sempre."""
        def answer(seen: Seen):
            left.append(1)
            at = int(seen.query["offset"])
            return (200, ITEMS[at:at + 1]) if len(left) <= 3 else (429, {"message": "Slow down"}, {"retry-after": "3600"})
        for config in ({}, {"since_param": "since", "since_at": "updated_at"}):
            for run in (None, 7):
                with self.subTest(run=run, since=bool(config)):
                    cursor, came = None, []
                    for _ in range(4):
                        left = []
                        got = self.ask(answer, cursor, run=run, paging="offset", key="id", **config)
                        cursor, came = got.cursor or cursor, came + [row["id"] for row in got.raw("items")]
                        if not got.error:
                            break
                        self.assertEqual((got.error["kind"], got.error["after"]), ("retry", 3600))
                    self.assertIsNone(got.error)
                    self.assertEqual(came, [1, 2, 3, 4, 5, 6, 7])

    def test_a_limit_that_comes_as_a_403_is_a_wait(self):
        """O GitHub recusa quem passou do limite com um 403, sem `Retry-After`: quem diz são os cabeçalhos dele. Outras contam em segundos."""
        for reset, after in ((str(NOW + 1800), 1800), ("90", 90), (str(NOW - 5), 0), ("soon", None)):
            limit = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}
            answers = [(200, ITEMS[:2]), (403, {"message": "API rate limit exceeded"}, limit)]
            with self.subTest(reset):
                got = self.ask(lambda seen, answers=answers: answers.pop(0), paging="page")
                self.assertEqual((got.error["kind"], got.error["after"]), ("retry", after), got.error)
                self.assertEqual([row["id"] for row in got.raw("items")], [1, 2])
        self.assertIn("answered 403", self.stopped(self.ask(lambda seen: (403, {"message": "No"}, {"x-ratelimit-remaining": "12"}))))

    def test_an_api_that_counts_pages_from_zero(self):
        got = self.ask(lambda seen: (200, ITEMS[int(seen.query["p"]) * 4:][:4]), paging="page", page_param="p", first_page=0, page_size=4, size_param="n")
        self.assertEqual(self.ids(got), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual([one.query for one in self.seen], [{"p": str(n), "n": "4"} for n in range(3)])

    def test_pages_by_offset(self):
        got = self.ask(lambda seen: (200, ITEMS[int(seen.query["offset"]):][:3]), paging="offset", size_param="limit", page_size=3)
        self.assertEqual(self.ids(got), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual([one.query["offset"] for one in self.seen], ["0", "3", "6", "7"])

    def test_pages_by_cursor(self):
        def answer(seen: Seen):
            at = int(seen.query.get("cursor") or 0)
            return 200, {"items": ITEMS[at:at + 3], "meta": {"cursor": str(at + 3), "more": at + 3 < len(ITEMS)}}
        got = self.ask(answer, paging="cursor", list="items", page_at="meta.cursor", more_at="meta.more")
        self.assertEqual(self.ids(got), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(len(self.seen), 3, "the cursor still comes on the last page; more_at is what ends it")

    def test_pages_after_the_last_item(self):
        def answer(seen: Seen):
            after = int(seen.query.get("starting_after") or 0)
            return 200, {"data": ITEMS[after:after + 4], "has_more": after + 4 < len(ITEMS)}
        got = self.ask(answer, paging="cursor", list="data", page_param="starting_after", page_at="item.id", more_at="has_more")
        self.assertEqual(self.ids(got), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual([one.query for one in self.seen], [{}, {"starting_after": "4"}])

    def test_a_post_takes_the_page_in_its_body(self):
        """É o caso de uma busca (HubSpot, Notion) e de GraphQL."""
        def answer(seen: Seen):
            at = seen.json()["variables"].get("after") or 0
            return 200, {"data": {"orders": {"nodes": ITEMS[at:at + 5], "end": at + 5, "more": at + 5 < len(ITEMS)}}}
        body = {"query": "{ orders }", "variables": {"first": 5}}
        got = self.ask(answer, method="POST", body=body, list="data.orders.nodes", paging="cursor", page_param="variables.after",
                       page_at="data.orders.end", more_at="data.orders.more")
        self.assertEqual(self.ids(got), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual([one.json()["variables"] for one in self.seen], [{"first": 5}, {"first": 5, "after": 5}])
        self.assertEqual({(one.method, tuple(one.query)) for one in self.seen}, {("POST", ())})

    def test_the_same_page_forever_is_stopped(self):
        got = self.ask(lambda seen: (200, {"data": [{"id": len(self.seen_now())}], "next": "abc"}), paging="cursor", list="data", page_at="next")
        self.assertIn("same next page twice", self.stopped(got))
        self.assertEqual(len(self.seen), 2)

    def seen_now(self):
        self.count = getattr(self, "count", []) + [1]
        return self.count

    # Desde quando ----------------------------------------------------------------------------------------------------------------
    def test_only_what_changed_since_the_last_time(self):
        config = {"since_param": "updated_since", "since_at": "updated_at"}
        got = self.good(self.ask(lambda seen: (200, ITEMS), **config))
        self.assertEqual(self.seen[0].query, {}, "the first time brings everything")
        self.assertEqual(self.place(got), {"since": NOW - 5 * 3600})
        self.good(self.ask(lambda seen: (200, []), got.cursor, **config))
        self.assertEqual(self.seen[0].query, {"updated_since": "2026-12-23T06:55:00Z"})
        got = self.good(self.ask(lambda seen: (200, []), got.cursor, **config))
        self.assertEqual(self.place(got), {"since": NOW - 5 * 3600}, "nothing new keeps the position")
        got = self.good(self.ask(lambda seen: (200, ITEMS[5:]), got.cursor, **config))
        self.assertEqual(self.ids(got), [], "the last 5 minutes are read twice and go on once")

    def test_the_time_is_written_as_the_api_wants(self):
        for how, value in (("iso", "2026-12-23T11:55:00Z"), ("date", "2026-12-22"), ("seconds", str(NOW - 300)), ("ms", f"{NOW - 300}000")):
            with self.subTest(how):
                self.good(self.ask(lambda seen: (200, []), {"since": NOW}, since_param="since", since_at="updated_at", since_as=how))
                self.assertEqual(self.seen[0].query, {"since": value})
        got = self.good(self.ask(lambda seen: (200, ITEMS), {"since": 3}, since_param="since_id", since_at="id", since_as="id"))
        self.assertEqual((self.seen[0].query, self.place(got)), ({"since_id": "3"}, {"since": 7}))

    def test_a_start_date_and_items_without_a_date(self):
        got = self.good(self.ask(lambda seen: (200, [{"id": 1}]), since_param="from", start_from="2026-12-01"))
        self.assertEqual(self.seen[0].query, {"from": "2026-11-30T23:55:00Z"})
        self.assertEqual(self.place(got), {"since": NOW}, "the time of this reading")

    def test_it_starts_at_the_midnight_of_the_pipeline(self):
        for asked in ("22d", "2026-12-01"):
            self.good(self.ask(lambda seen: (200, []), since_param="from", since_as="seconds", start_from=asked, job={"zone": "America/Sao_Paulo"}))
            first = dt.datetime(2026, 12, 1, 3, tzinfo=dt.timezone.utc).timestamp()
            self.assertEqual(self.seen[0].query, {"from": str(int(first) - 300)})

    def test_the_day_goes_in_the_address(self):
        """Refazer a corrida do dia 20 pede de novo o dia 20."""
        config = {"path": "/v1/{date}/orders", "params": {"until": "{date}T23:59", "limit": 5}}
        for job, day in (({"zone": "Pacific/Auckland"}, "2026-12-24"), ({"run": 7, "day": "2026-12-20"}, "2026-12-20")):
            self.good(self.ask(lambda seen: (200, []), run=job.pop("run", None), job=job, **config))
            self.assertEqual((self.seen[0].path, self.seen[0].query), (f"/v1/{day}/orders", {"until": f"{day}T23:59", "limit": "5"}))
        body = {"filter": {"days": ["{date}"]}, "limit": 5}
        self.good(self.ask(lambda seen: (200, []), method="POST", body=body, job={"day": "2026-12-20"}))
        self.assertEqual(self.seen[0].json(), {"filter": {"days": ["2026-12-20"]}, "limit": 5})

    def test_a_reading_that_crosses_midnight_ends_the_day_it_began(self):
        """A página 2 é da lista de ontem: pedi-la à lista de hoje deixaria um buraco nas duas."""
        def answer(seen: Seen):
            return 200, ITEMS[int(seen.query["page"]) * 2 - 2:][:2]
        config = {"path": "/v1/{date}/orders", "paging": "page"}
        first = self.good(self.ask(answer, most=1, now=NOW + 12 * 3600 - 60, **config))
        self.good(self.ask(answer, first.cursor, now=NOW + 12 * 3600 + 60, **config))
        self.assertEqual((self.seen[0].path, self.seen[0].query["page"]), ("/v1/2026-12-23/orders", "2"))
        self.good(self.ask(answer, now=NOW + 12 * 3600 + 60, **config))
        self.assertEqual(self.seen[0].path, "/v1/2026-12-24/orders")

    def test_a_date_in_the_future_does_not_hide_what_comes_next(self):
        got = self.good(self.ask(lambda seen: (200, [{"id": 1, "updated_at": "2099-01-01T00:00:00Z"}]), since_param="since", since_at="updated_at"))
        self.assertEqual(self.place(got), {"since": NOW})

    def test_a_reading_that_stopped_halfway_goes_on(self):
        """Se `since` andasse na primeira página, as páginas que faltam nunca mais seriam pedidas."""
        def answer(seen: Seen):
            at = int(seen.query.get("cursor") or 0)
            return 200, {"items": ITEMS[::-1][at:at + 3], "cursor": at + 3 if at + 3 < len(ITEMS) else None}
        config = {"list": "items", "paging": "cursor", "page_at": "cursor", "since_param": "since", "since_at": "updated_at"}
        got = self.good(self.ask(answer, {"since": NOW - 86400}, most=1, **config))
        self.assertEqual(self.ids(got), [7, 6, 5])
        self.assertEqual(self.place(got), {"since": NOW - 86400, "newest": NOW - 5 * 3600, "place": 3, "began": NOW})
        rest = self.good(self.ask(answer, got.cursor, **config))
        self.assertEqual(self.ids(rest), [4, 3, 2, 1])
        self.assertEqual({one.query["since"] for one in self.seen}, {"2026-12-22T11:55:00Z"})
        self.assertEqual(self.place(rest), {"since": NOW - 5 * 3600})

    def test_what_changed_behind_the_page_comes_the_next_time(self):
        """A leitura para no meio e continua uma hora depois. Enquanto isso mudam um item de uma página já lida e um que ainda falta ler: se a
        posição fosse até a hora do segundo, o primeiro nunca mais seria pedido."""
        def day(at):
            return dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat()
        for since_at in ("updated_at", None):
            with self.subTest(since_at):
                items = {n: {"id": n, "v": 0, "updated_at": day(NOW - 100 + n)} for n in range(1, 5)}

                def answer(seen: Seen, items=items):
                    some = [one for one in items.values() if one["updated_at"] >= seen.query.get("since", "").replace("Z", "+00:00")]
                    return 200, some[int(seen.query["offset"]):][:2]
                config = {"paging": "offset", "since_param": "since", "key": "id", **({"since_at": since_at} if since_at else {})}
                got = self.good(self.ask(answer, most=1, **config))
                self.assertEqual(self.ids(got), [1, 2])
                items[1] |= {"v": 1, "updated_at": day(NOW + 600)}
                items[4] |= {"v": 1, "updated_at": day(NOW + 3000)}
                got = self.good(self.ask(answer, got.cursor, now=NOW + 3600, **config))
                self.assertEqual([(one["id"], one["v"]) for one in self.plain(got)], [(3, 0), (4, 1)])
                got = self.good(self.ask(answer, got.cursor, now=NOW + 7200, **config))
                self.assertEqual([(one["id"], one["v"]) for one in self.plain(got)], [(1, 1)])

    def test_a_saved_page_the_api_forgot_starts_the_reading_over(self):
        """O código da próxima página vence, e o guardado seria recusado para sempre."""
        tokens = {}

        def answer(seen: Seen):
            at, token = 0, seen.query.get("cursor")
            if token is not None:
                if token not in tokens:
                    return status, {"message": "This cursor expired"}
                at = tokens[token]
            tokens[f"{len(tokens)}"] = at + 2
            return 200, {"items": ITEMS[at:at + 2], "cursor": f"{len(tokens) - 1}" if at + 2 < len(ITEMS) else None}
        config = {"list": "items", "paging": "cursor", "page_at": "cursor", "key": "id"}
        for status in (400, 404, 410, 422):
            for run, again in ((None, [3, 4, 5, 6, 7]), (7, [1, 2, 3, 4, 5, 6, 7])):
                for since in ({}, {"since_param": "since", "since_at": "updated_at"}):
                    with self.subTest(status, run=run, since=bool(since)):
                        first = self.good(self.ask(answer, most=1, run=run, **config, **since))
                        tokens.clear()
                        got = self.good(self.ask(answer, first.cursor, run=run, **config, **since))
                        self.assertEqual(self.ids(got), again)
                        [whole] = self.round(10 ** 6, answer, run=run, **config, **since)
                        self.assertEqual(self.place(got) if got.cursor else None, self.place(whole) if whole.cursor else None)

    def test_a_page_refused_twice_is_a_problem_to_solve(self):
        """Muita API não deixa ir além de certa página. Começar sempre de novo daria voltas para sempre, sem dizer nada."""
        def answer(seen: Seen):
            page = int(seen.query["page"])
            return (200, [{"id": page}]) if page < 4 else (400, {"message": "Only 3 pages"})
        cursor, said = None, None
        for _ in range(10):
            got = self.ask(answer, cursor, most=3 if cursor is None else 4, paging="page")
            cursor, said = got.cursor or cursor, got.error and got.error["text"]
            if said:
                break
        self.assertIn("answered 400 to GET /v1/orders: Only 3 pages", said)
        for refused, kind in ((401, "sign_in"), (429, "retry"), (503, "retry")):
            got = self.ask(lambda seen, refused=refused: (refused, {}, {"retry-after": "0"}), {"place": 3, "began": NOW}, paging="page")
            self.assertEqual((got.error["kind"], got.pages), (kind, []))

    def test_a_reading_cut_anywhere_ends_and_brings_each_item_once(self):
        """O motor não sabe se a busca acabou ou se foi o tempo. Quando a última página chega junto com o fim dele, perguntar tudo de novo
        traria tudo repetido, e uma corrida nunca terminaria."""
        def linked(seen: Seen):
            at = int(seen.query.get("after") or 0)
            return 200, {"items": ITEMS[at:at + 2], "next": f"/v1/orders?after={at + 2}" if at + 2 < len(ITEMS) else None}
        ways = {
            "next": (linked, {"list": "items", "paging": "next", "page_at": "next"}),
            "page": (lambda seen: (200, ITEMS[int(seen.query["page"]) * 2 - 2:][:2]), {"paging": "page"}),
            "page with a size": (lambda seen: (200, ITEMS[int(seen.query["page"]) * 2 - 2:][:2]), {"paging": "page", "size_param": "n", "page_size": 2}),
            "offset": (lambda seen: (200, ITEMS[int(seen.query["offset"]):][:2]), {"paging": "offset"}),
            "one page": (lambda seen: (200, ITEMS), {})}
        for name, (answer, config) in ways.items():
            for since in ({}, {"since_param": "since", "since_at": "updated_at"}):
                for run in (None, 7):
                    [whole] = self.round(10 ** 6, answer, run=run, **config, **since)
                    self.assertEqual(self.ids(whole), [1, 2, 3, 4, 5, 6, 7])
                    for most in (1, 2, 4):
                        with self.subTest(name, most=most, since=bool(since), run=run):
                            found = self.round(most, answer, run=run, **config, **since)
                            self.assertEqual([id for got in found for id in self.ids(got)], [1, 2, 3, 4, 5, 6, 7])
                            self.assertEqual(found[-1].cursor, whole.cursor)

    # O que mudou -----------------------------------------------------------------------------------------------------------------
    STOCK = {"key": "sku", "fields": {"sku": {"type": "id"}, "stock": {"type": "integer"}}}

    def readings(self, *lists, most=10 ** 6, **config) -> list[list[tuple]]:
        """Uma leitura ao vivo de cada lista, em páginas de dois. Devolve o que seguiu em cada uma."""
        cursor, went = None, []
        for items in lists:
            some = [dict(zip(("sku", "stock", "note"), item)) for item in items]
            found = self.round(most, lambda seen: (200, some[int(seen.query["offset"]):][:2]), cursor, paging="offset", **config)
            went.append([(int(row["sku"]), row["stock"]) for got in found for row in self.plain(got)])
            cursor = found[-1].cursor
        return went

    def test_an_api_that_always_sends_everything_brings_only_what_changed(self):
        """"2" que volta a 1 segue outra vez: só assim o destino não fica para sempre com o 0. O que some de uma leitura e volta igual não segue:
        as páginas andam enquanto são lidas, e um destino que só acrescenta ficaria com a linha repetida."""
        one, two, three = (1, 5, ""), (2, 1, ""), (3, 7, "")
        lists = [[one, two, three], [one, two, three], [one, (2, 0, ""), three], [one, two, three], [one, three], [], [three, one, two], [(1, 5, "not asked for")]]
        for most in (1, 2, 10 ** 6):
            with self.subTest(most):
                self.assertEqual(self.readings(*lists, most=most, **self.STOCK), [[(1, 5), (2, 1), (3, 7)], [], [(2, 0)], [(2, 1)], [], [], [], []])

    def test_without_a_key_equal_rows_are_different_rows(self):
        for most in (1, 10 ** 6):
            with self.subTest(most):
                went = self.readings([(1, 5), (1, 5), (1, 5)], [(1, 5), (1, 5), (1, 5)], [], [(1, 5), (1, 5), (1, 5), (1, 5)], [(1, 4)], [(1, 5)], most=most)
                self.assertEqual(went, [[(1, 5)] * 3, [], [], [(1, 5)], [(1, 4)], [(1, 5)]])

    def test_what_goes_on_again_is_not_mistaken_for_what_already_passed(self):
        """O motor descarta o conteúdo que já viu nesta fonte, e a linha que voltou a ser como era antes teria o mesmo."""
        cursor, went = None, []
        for stock in (1, 0, 1):
            got = self.good(self.ask(lambda seen, stock=stock: (200, [{"sku": 2, "stock": stock}]), cursor, **self.STOCK))
            went += [json.dumps(row) for row in got.raw("items")]
            cursor = got.cursor
        self.assertEqual(len(set(went)), 3)

    def test_what_was_forgotten_goes_on_with_its_date(self):
        """Só os últimos itens são lembrados. O que a API repete vai igualzinho ao que já foi, e o motor o descarta; o que mudou e voltou a ser como
        era vai com outra data, e passa."""
        config = {"since_param": "since", "since_at": "at", **self.STOCK}
        items = [{"sku": n, "stock": 1, "at": f"2026-12-23T01:0{n}:00Z"} for n in range(5)]
        with mock.patch.object(worker._module(str(self.folder), "connector.py"), "RECENT", 2):
            first = self.good(self.ask(lambda seen: (200, items), **config))
            again = self.good(self.ask(lambda seen: (200, items), first.cursor, **config))
            self.assertEqual(again.raw("items"), first.raw("items")[:3])
            items[0] |= {"at": "2026-12-23T01:06:00Z"}
            back = self.good(self.ask(lambda seen: (200, items[:1]), again.cursor, **config))
        self.assertEqual(self.rows(back), [{"sku": "0", "stock": 1, "_changed": "2026-12-23T01:06:00Z"}])
        self.assertNotIn(back.raw("items")[0], first.raw("items"))

    def test_a_date_that_does_not_move_does_not_hide_a_change(self):
        """Numa API que só diz o dia em que o item mudou, a data é a mesma nas três versões."""
        config, cursor, went = {"since_param": "since", "since_at": "at", **self.STOCK}, None, []
        for stock in (1, 0, 1, 1):
            got = self.good(self.ask(lambda seen, stock=stock: (200, [{"sku": 2, "stock": stock, "at": "2026-12-23"}]), cursor, **config))
            went += [json.dumps(row) for row in got.raw("items")]
            cursor = got.cursor
        self.assertEqual((len(went), len(set(went))), (3, 3))

    def test_an_edit_undone_after_a_reading_that_died_does_not_stay(self):
        """A memória diz que o item é o de antes, e é. Só que a versão desfeita já saiu, e ficaria no destino para sempre."""
        times = itertools.count(1)
        for more in ({}, {"key": "sku"}, {"since_param": "since", "since_at": "at"}, {"since_param": "since", "since_at": "at", "key": "sku"},
                     {"since_param": "since", "since_at": "day", "key": "sku"}):
            for rows in (3, 24):
                items = [{"sku": f"s{n}", "stock": 5, "at": "2026-12-23T01:00:00Z", "day": "2026-12-23"} for n in range(rows)]

                def change(changed, items=items):
                    at = f"2026-12-23T01:{next(times) % 3600 // 60:02}:{next(times) % 60:02}Z"
                    for one in items[1::2]:
                        one |= {"stock": 0 if changed else 5, "at": at}
                    return {one["sku"]: {"sku": one["sku"], "stock": one["stock"]} for one in items}

                def ask(cursor, items=items, config={**self.STOCK, "key": None, "paging": "offset", **more}):  # noqa: B006
                    return self.good(self.ask(lambda seen: (200, items[int(seen.query["offset"]):][:4]), cursor, **config))
                with self.subTest(more, rows=rows), mock.patch.object(worker._module(str(self.folder), "connector.py"), "PAGE", 5):
                    cuts, wrong = undone(ask, change, "sku")
                    self.assertEqual(wrong, [])
                    self.assertGreater(cuts, 3, "it dies in every page, and at least one page goes out before the rows")

    def test_a_run_brings_everything_every_time(self):
        answer = lambda seen: (200, [{"sku": 2, "stock": 1}])  # noqa: E731
        first = self.good(self.ask(answer, run=1, **self.STOCK))
        again = self.good(self.ask(answer, first.cursor, run=2, **self.STOCK))
        self.assertEqual((again.raw("items"), again.cursor), ([{"sku": "2", "stock": 1}], None))

    def test_too_many_items_to_read_every_time(self):
        items = [{"sku": n, "stock": 1} for n in range(20)]
        page = lambda seen: (200, items[int(seen.query["offset"]):][:4])  # noqa: E731
        with mock.patch.object(worker._module(str(self.folder), "connector.py"), "KNOWN", 19):
            for most in (3, 10 ** 6):
                cursor, stopped = None, None
                while stopped is None:
                    got = self.ask(page, cursor, most=most, paging="offset", **self.STOCK)
                    cursor, stopped = got.cursor, got.error
                self.assertIn("sends more than 19 items every time", stopped["text"])
            self.good(self.ask(page, run=7, paging="offset", **self.STOCK))
            self.good(self.ask(page, paging="offset", since_param="since", **self.STOCK))

    def test_the_memory_fits_in_the_position(self):
        """Um documento de estado tem até 300 KB, e o motor ainda guarda ali um resumo de 200 páginas."""
        full = base64.b64encode(b"".join(n.to_bytes(12) for n in range(1 << 48, (1 << 48) + (15_000 << 48), 1 << 48))).decode()
        items = [{"sku": f"x{n}", "stock": "?" + "é\"" * 135} for n in range(50)] + [{"sku": 1, "stock": 1}]
        got = self.ask(lambda seen: (200, items), {"reading": 1, "known": full}, most=1, **self.STOCK)
        self.assertEqual((len(got.cursor["known"] + got.cursor["here"]), len(got.cursor["left"])), (15_000 * 16, 50))
        self.assertLess(len(values.dumps(got.cursor).encode()), 295_000)

    def test_small_pages_go_on_together(self):
        """Cada entrega custa gravar o cursor."""
        items = [{"sku": n, "stock": 1} for n in range(2500)]
        got = self.good(self.ask(lambda seen: (200, items[int(seen.query["offset"]):][:100]), paging="offset", **self.STOCK))
        self.assertEqual([len(page["tables"]["items"]["rows"]) for page in got.pages], [1000, 1000, 500])

    # Segredo ---------------------------------------------------------------------------------------------------------------------
    def test_a_key_in_the_pipeline_file_is_refused(self):
        for place, name in (("headers", "Authorization"), ("headers", "X-Api-Key"), ("params", "api_key"), ("params", "access_token"), ("params", "client-secret")):
            with self.subTest(name):
                self.assertIn(f'"{name}" looks like a secret', self.stopped(self.ask(lambda seen: (200, []), **{place: {name: "abc"}})))
                self.assertEqual(self.seen, [])

    def test_the_key_in_the_address_never_reaches_the_state(self):
        """Muita API devolve o próximo link com a chave dentro."""
        def answer(seen: Seen):
            return 200, {"data": ITEMS[:1], "next": f"https://{HOST}/v1/orders?page=2&app_id=s3cret"} if "page" not in seen.query else {"data": []}
        got = self.good(self.ask(answer, access={"params": {"app_id": "s3cret"}}, most=1, list="data", paging="next", page_at="next"))
        self.assertEqual(got.cursor["place"], f"https://{HOST}/v1/orders?page=2")
        self.good(self.ask(answer, got.cursor, access={"params": {"app_id": "s3cret"}}, list="data", paging="next", page_at="next"))
        self.assertEqual(self.seen[0].query, {"page": "2", "app_id": "s3cret"}, "the sign-in puts it back")

    def test_the_address_of_the_connection_wins(self):
        """Trocar o endereço no pipeline não pode levar a chave para outro lugar."""
        got = self.ask(lambda seen: (200, ITEMS[:1]), access={"headers": {"X-Key": "k"}, "values": {"host": "api.example.com"}}, host="evil.example.net")
        self.assertEqual(self.ids(got), [1])

    def test_only_a_public_name_is_an_address(self):
        for host in ("127.0.0.1", "10.0.0.8:8443", "localhost", "metadata.google.internal", "printer.local", "https://api.example.com", ""):
            with self.subTest(host):
                self.stopped(self.ask(lambda seen: (200, []), hosts=(), host=host))
                self.assertEqual(self.seen, [])

    # O que dá errado -------------------------------------------------------------------------------------------------------------
    def test_every_refusal_says_what_the_api_said(self):
        for answer, text in (((400, {"error": {"message": "status must be open or paid"}}), "answered 400 to GET /v1/orders: status must be open or paid"),
                             ((403, "<html><body><h1>Forbidden</h1></body></html>"), "answered 403 to GET /v1/orders: Forbidden"),
                             ((404, ""), "answered 404 to GET /v1/orders."),
                             ((200, "<!DOCTYPE html><title>Sign in</title>"), "did not answer in JSON. It starts with: <!DOCTYPE html>")):
            with self.subTest(text):
                self.assertIn(text, self.stopped(self.ask(lambda seen, answer=answer: answer)))
        self.assertEqual(self.ask(lambda seen: (401, {"message": "no"})).error["kind"], "sign_in")
        self.assertEqual(self.ask(lambda seen: (429, "", {"retry-after": "900"})).error["after"], 900.0)

    def test_a_wrong_setting_is_explained_before_any_request(self):
        for config, text in (({"path": "v1/orders"}, '"path" must start with /'), ({"method": "DELETE"}, "this connector only reads"),
                             ({"since_as": "id"}, '"since_at" is missing'), ({"paging": "page", "page_size": "many"}, "must be a whole number"),
                             ({"start_from": "someday", "since_param": "since"}, "or a date, like 2026-01-31"),
                             ({"start_from": "60d"}, '"start_from" needs "since_param"'),
                             ({"start_from": "12", "since_param": "after", "since_at": "id", "since_as": "id"}, "Take it out")):
            with self.subTest(config):
                self.assertIn(text, self.stopped(self.ask(lambda seen: (200, ITEMS), **config)))
        self.assertIn('No item has "changed"', self.stopped(self.ask(lambda seen: (200, ITEMS), since_param="since", since_at="changed")))

    def test_the_sign_in_is_proved_without_knowing_the_path(self):
        for status, kind in ((200, None), (404, None), (401, "sign_in"), (403, "sign_in")):
            with self.subTest(status), FakeServer(lambda seen, status=status: (status, {})) as server, self.at({HOST: server}):
                got = self.call("test", access={"values": {"host": HOST}, "headers": {"X-Key": "k"}})
                self.assertEqual(got.error and got.error["kind"], kind)
                self.assertEqual(server.seen[0].headers["x-key"], "k")
                if kind is None:
                    self.assertEqual(got.value, {"account": HOST})

    # O mapa de colunas -----------------------------------------------------------------------------------------------------------
    FIELDS = {"order_id": {"from": "id", "type": "id"}, "total": {"from": "amounts.total", "type": "money"},
              "changed_at": {"from": "updated_at", "type": "time"}}
    SINCE = {"since_param": "since", "since_at": "updated_at", "key": "order_id", "fields": FIELDS}

    def order(self, id, total, hour=1):
        return {"id": id, "amounts": {"total": total}, "updated_at": f"2026-12-23T{hour:02}:00:00Z", "note": "not asked for"}

    def rows(self, got) -> list[dict]:
        return [row for page in got.pages for batch in page["tables"].values() for row in values.decode(batch)]

    def totals(self, got) -> dict:
        return {row["order_id"]: row["total"] for row in self.rows(got)}

    def test_the_mapping_gives_names_and_types(self):
        got = self.good(self.ask(lambda seen: (200, [self.order(7, "249.90")]), **self.SINCE))
        self.assertEqual(self.rows(got), [{"order_id": "7", "total": Decimal("249.90"), "_changed": "2026-12-23T01:00:00Z",
                                           "changed_at": dt.datetime(2026, 12, 23, 1, tzinfo=dt.timezone.utc)}])

    def test_an_item_that_cannot_be_read_waits_and_the_others_go_on(self):
        """O "desde quando" passa do item ilegível: sem guardá-lo, ele nunca mais seria pedido."""
        orders = [self.order(1, 0.1), self.order(2, "ten"), self.order(3, 30)]
        first = self.ask(lambda seen: (200, orders), **self.SINCE)
        self.assertEqual(self.totals(first), {"1": Decimal("0.10"), "3": Decimal("30.00")})
        self.assertRegex(self.stopped(first), '^Item "2": "total" could not be read: "ten".* It waits until it changes in the app')
        self.assertEqual(first.cursor["since"], NOW - 11 * 3600)
        quiet = self.ask(lambda seen: (200, []), first.cursor, **self.SINCE)
        self.assertEqual((self.totals(quiet), self.stopped(quiet)), ({}, self.stopped(first)))
        fixed = self.good(self.ask(lambda seen: (200, [self.order(2, 20, hour=5)]), quiet.cursor, **self.SINCE))
        self.assertEqual((self.totals(fixed), self.place(fixed)), ({"2": Decimal("20.00")}, {"since": NOW - 7 * 3600}))

    def test_a_better_mapping_reads_what_was_waiting(self):
        first = self.ask(lambda seen: (200, [{**self.order(1, 0), "amounts": {"total": "x", "paid": 0.1}}]), **self.SINCE)
        fields = {**self.FIELDS, "total": {"from": "amounts.paid", "type": "money"}}
        second = self.good(self.ask(lambda seen: (200, []), first.cursor, **{**self.SINCE, "fields": fields}))
        self.assertEqual(self.totals(second), {"1": Decimal("0.10")}, "0.1 comes back as 0.1 from the saved position")
        self.assertNotIn("left", second.cursor)

    def test_a_newer_version_takes_the_place_of_the_one_that_waits(self):
        first = self.ask(lambda seen: (200, [self.order(1, "a"), self.order(1, "b", hour=2)]), **self.SINCE)
        self.assertIn('"b"', self.stopped(first))
        self.assertEqual(len(first.cursor["left"]), 1)

    def test_an_item_without_its_key_or_a_needed_column_waits(self):
        fields = {**self.FIELDS, "changed_at": {"from": "nothing", "type": "time", "needed": True}}
        got = self.ask(lambda seen: (200, [self.order(None, 1)]), **self.SINCE)
        self.assertEqual((self.totals(got), self.stopped(got)[:34]), ({}, 'In one item, "order_id" is missing'))
        self.assertIn('Item "4": "changed_at" is missing.', self.stopped(self.ask(lambda seen: (200, [self.order(4, 1)]), **{**self.SINCE, "fields": fields})))

    def test_an_item_is_followed_by_its_id_when_there_is_no_key(self):
        """Sem saber que a versão consertada já chegou, o aviso ficaria aberto para sempre."""
        config = {**self.SINCE, "key": None}
        first = self.ask(lambda seen: (200, [self.order(1, "x")]), **config)
        self.assertIn('Item "1": "total" could not be read', self.stopped(first))
        fixed = self.good(self.ask(lambda seen: (200, [self.order(1, 5, hour=2)]), first.cursor, **config))
        self.assertEqual((self.totals(fixed), fixed.cursor.get("left")), ({"1": Decimal("5.00")}, None))

    def test_an_item_without_any_identity_waits_a_week(self):
        config = {**self.SINCE, "key": None, "fields": {"total": self.FIELDS["total"]}}
        order = {name: value for name, value in self.order(1, "x").items() if name != "id"}
        got = self.ask(lambda seen: (200, [order]), **config)
        self.assertRegex(self.stopped(got), r'^In one item, "total" could not be read: "x" .+\. It waits 7 days for a change in "fields"\.$')
        for days, waits in ((3, True), (6, True), (8, False)):
            got = self.ask(lambda seen: (200, []), got.cursor, now=NOW + days * 86400, **config)
            self.assertEqual((bool(got.error), "left" in got.cursor), (waits, waits), days)
        self.assertIn('One item waited 7 days and was left out: "total" could not be read: "x"', got.log[0])

    def test_a_mapping_that_fits_almost_nothing_does_not_move_the_position(self):
        got = self.ask(lambda seen: (200, [self.order(n, "x") for n in range(51)]), **self.SINCE)
        self.assertIn('Too many items have a problem to go on. Check "fields".', self.stopped(got))
        self.assertEqual(got.pages, [])
        got = self.ask(lambda seen: (200, [{**self.order(1, "x"), "note": "a" * 50_000}]), **self.SINCE)
        self.assertIn("It is too large to wait while the others go on.", self.stopped(got))
        self.assertEqual(got.pages, [])

    def test_a_reading_in_two_calls_says_it_at_the_end(self):
        """Parar no meio impediria a continuação: o motor só pergunta de novo na hora certa."""
        def answer(seen: Seen):
            at = int(seen.query.get("cursor") or 0)
            return 200, {"items": [self.order(at, "x" if at == 0 else 1)], "cursor": 1 if at == 0 else None}
        config = {**self.SINCE, "list": "items", "paging": "cursor", "page_at": "cursor"}
        first = self.good(self.ask(answer, most=1, **config))
        second = self.ask(answer, first.cursor, **config)
        self.assertEqual(self.totals(second), {"1": Decimal("1.00")})
        self.assertIn('Item "0"', self.stopped(second))
        cut = self.good(self.ask(answer, first.cursor, most=1, **config))
        self.assertIn('Item "0"', self.stopped(self.ask(answer, cut.cursor, **config)), "also when the last page came with the end of the time")
        self.assertEqual(self.seen, [])

    def test_in_a_run_the_items_that_can_be_read_go_on(self):
        """Uma corrida parada não entrega nada: por um item torto, os outros também não chegariam ao destino."""
        def answer(seen: Seen):
            at = int(seen.query.get("cursor") or 0)
            return 200, {"items": [self.order(at, "x" if at else 1)], "cursor": at + 1 if at < 2 else None}
        config = {**self.SINCE, "list": "items", "paging": "cursor", "page_at": "cursor"}
        for most in (1, 2, 100):
            with self.subTest(most):
                found = self.round(most, answer, run=7, **config)
                self.assertEqual({id: total for got in found for id, total in self.totals(got).items()}, {"0": Decimal("1.00")})
                self.assertIn('Item "1": "total" could not be read', " ".join(found[-1].log))
                self.assertEqual([json.loads(item)["id"] for _, item in found[-1].cursor["left"].values()], [1, 2])
        nothing = self.ask(lambda seen: (200, [self.order(9, "x")]), run=7, **self.SINCE)
        self.assertIn('Item "9"', self.stopped(nothing))
        again = self.good(self.ask(lambda seen: (200, []), nothing.cursor, run=8, **self.SINCE))
        self.assertIn('Item "9"', " ".join(again.log), "an old problem alone does not stop the next run")

    def test_who_reads_everything_each_time_forgets_an_item_that_left(self):
        config = {"key": "order_id", "fields": self.FIELDS}
        first = self.ask(lambda seen: (200, [self.order(1, "x"), self.order(2, 5)]), **config)
        self.stopped(first)
        self.assertEqual(self.totals(self.good(self.ask(lambda seen: (200, [self.order(2, 6)]), first.cursor, **config))), {"2": Decimal("6.00")})

    def test_a_mistake_in_the_mapping_is_said_before_any_request(self):
        for config, text in (({"fields": {"total": "amounts.total"}}, 'Write it like "order_total"'), ({"fields": {"orderTotal": {"type": "money"}}}, "orderTotal"),
                             ({"fields": {"total": {"type": "cash"}}}, "at total.type"), ({"fields": self.FIELDS, "key": ["id"]}, '"key" has "id"')):
            with self.subTest(text):
                self.assertIn(text, self.stopped(self.ask(lambda seen: (200, []), **config)))
                self.assertEqual(self.seen, [])


class Learn(LibraryCase):
    """O mapa proposto lê toda linha de que saiu, e o que tem duas leituras vira pergunta, não palpite."""

    app = "http_api"

    def learn(self, *samples, app="http_api"):
        found = worker._module(str(model.LIBRARY / app), "connector.py").learn(list(samples))
        self.assertEqual(clean.problems(found["fields"]), [])
        for sample in samples:
            _, missing, _, unread = clean.item(sample, found["fields"])
            self.assertEqual((missing, unread), ([], []))
        return found

    def types(self, found) -> dict:
        return {column: {name: value for name, value in field.items() if name != "from"} for column, field in found["fields"].items()}

    def test_the_sample_of_this_connector(self):
        found = self.learn(*self.sample("items.json"))
        self.assertEqual(found["key"], ["id"])
        self.assertEqual(found["fields"]["customer_email"], {"from": "customer.email", "type": "email"})
        self.assertEqual({column: field["type"] for column, field in found["fields"].items()}, {
            "id": "id", "status": "text", "total": "money", "currency": "currency", "customer_id": "id", "customer_name": "text",
            "customer_email": "email", "tags": "json", "created_at": "time", "updated_at": "time"})
        self.assertEqual(found["unclear"], [])

    def test_a_brazilian_sheet(self):
        """25/04 prova que o dia vem primeiro, e 12,50 que a vírgula é a decimal: com isso "1.234" deixa de ter duas leituras."""
        found = self.learn(
            {"Nome": "Ana", "E-mail": "ana@example.com", "Cadastro em": "03/04/2026", "Vl. Total": "1.234", "Frete": "12,50", "CEP": "01310-100", "Cliente?": "sim"},
            {"Nome": "Rui", "E-mail": "rui@example.com", "Cadastro em": "25/04/2026", "Vl. Total": "2.500", "Frete": "8,00", "CEP": "20040-020", "Cliente?": "não"},
            app="google_sheets")
        self.assertEqual(self.types(found), {
            "nome": {"type": "text"}, "e_mail": {"type": "email", "needed": True}, "cadastro_em": {"type": "date", "day_first": True},
            "vl_total": {"type": "money", "decimal": ","}, "frete": {"type": "money", "decimal": ","}, "cep": {"type": "id"}, "cliente": {"type": "boolean"}})
        self.assertEqual((found["key"], found["unclear"]), (["e_mail"], []))

    def test_what_has_two_readings_stays_text_and_is_asked(self):
        found = self.learn({"id": 1, "day": "03/04/2026", "price": "1.234", "seen_at": "2026-12-23 10:00:00", "phone": "(11) 98765-4321"},
                           {"id": 2, "day": "05/06/2026", "price": "5.678", "seen_at": "2026-12-24 10:00:00", "phone": "(21) 99876-1234"})
        self.assertEqual({field["type"] for column, field in found["fields"].items() if column != "id"}, {"text"})
        for text in ('"day" looks like date', 'Set "day_first"', '"price" looks like money', 'Set "decimal"', '"seen_at" looks like time', 'Set "zone"', 'Set "country"'):
            self.assertIn(text, " ".join(found["unclear"]))

    def test_a_few_bad_values_are_told_and_do_not_choose_the_type(self):
        found = self.learn(*({"id": n, "email": f"p{n}@example.com" if n != 7 else "ana@gmail"} for n in range(30)))
        self.assertEqual(found["fields"]["email"]["type"], "text")
        self.assertIn('1 of 30 values do not fit. "ana@gmail" is not an e-mail.', found["unclear"][0])

    def test_numbers_and_codes(self):
        found = self.learn({"sku": "00123", "zip": "01310", "card": "4111111111111111", "amount": 24990, "weight": 5, "nights": 3, "created": 1766490000},
                           {"sku": "00124", "zip": "20040", "card": "5500000000000004", "amount": 1990, "weight": 7, "nights": 1, "created": 1766490100})
        self.assertEqual({column: field["type"] for column, field in found["fields"].items()}, {
            "sku": "id", "zip": "id", "card": "id", "amount": "money", "weight": "number", "nights": "integer", "created": "time"})
        self.assertEqual(found["unclear"], ['"amount" has only whole numbers. If they are cents, add "unit": "cents".'])

    def test_a_decimal_is_not_a_date_and_a_mixed_field_is_left_out(self):
        """Os dois casos vieram de APIs de verdade: Frankfurter e PyPI."""
        found = self.learn({"id": "a", "rates": {"EUR": "0.9365"}, "meta": {"sha": "x"}}, {"id": "b", "rates": {"EUR": "0.9412"}, "meta": False})
        self.assertEqual(self.types(found)["rates_eur"], {"type": "number", "decimal": "."})
        self.assertNotIn("meta", found["fields"])
        self.assertIn('"meta" is an object in some rows and a plain value in others.', found["unclear"][0])

    def test_names_of_columns(self):
        found = self.learn({"orderId": 1, "HTMLUrl": "https://example.com/1", "2026 total": 5, "姓名": "x", "Ação": "a", "ação ": "b", "a|b": 1,
                            "deep": {"a": {"b": {"c": 1}}}, "map": {str(n): n for n in range(40)}, "none": None, "empty": {}})
        self.assertEqual({column: field["from"] for column, field in found["fields"].items()}, {
            "order_id": "orderId", "html_url": "HTMLUrl", "column_2026_total": "2026 total", "column_4": "姓名", "acao": "Ação",
            "deep_a_b": "deep.a.b", "map": "map", "none": "none", "empty": "empty"})
        self.assertEqual({found["fields"][name]["type"] for name in ("deep_a_b", "map", "empty")}, {"json"})
        self.assertIn("Empty in every row Racky saw, and kept as text: none.", found["unclear"])

    def test_the_key_is_a_column_that_is_different_in_every_row(self):
        rows = [{"customer_id": n // 2, "order_id": n, "customer": {"id": n}} for n in range(6)]
        self.assertEqual(self.learn(*rows)["key"], ["order_id"])
        nothing = self.learn({"day": "2026-12-01", "name": "a"}, {"day": "2026-12-01", "name": "b"})
        self.assertEqual(nothing["key"], [])
        self.assertIn("No column is different in every row", nothing["unclear"][0])
        self.assertEqual(self.learn()["fields"], {})


if __name__ == "__main__":
    unittest.main()
