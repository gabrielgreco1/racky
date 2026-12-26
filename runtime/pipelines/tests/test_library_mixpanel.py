"""Mixpanel: nenhum evento atrasado se perde, nenhum dia fechado é pedido de novo, e o limite de pedidos da conta é respeitado."""
from __future__ import annotations

import base64
import collections
import datetime as dt
import json
import random
import unittest
from unittest import mock

from racky import http
from racky.engine import worker
from tests.helpers import FakeServer, Seen
from tests.library_case import LibraryCase

NOW = 1798027200  # 23/12/2026, 12:00 UTC
HOUR = 3600
DAY = 86400
ACCESS = {"headers": {"Authorization": "Basic " + base64.b64encode(b"racky.1:secret").decode()}, "values": {"project": "12345"}}


def day_of(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).date().isoformat()


class Mixpanel:
    """A exportação de verdade em miniatura: devolve os eventos do dia pedido que já tinham chegado, uma linha de JSON por evento."""

    def __init__(self, now: float = NOW):
        self.now = now
        self.events: list[dict] = []
        self.people: list[dict] = []
        self.pages = 2
        self.sessions = 0
        self.refuse: tuple | None = None

    def add(self, name: str, at: float, arrived: float | None = None, **properties) -> str:
        id = f"id-{len(self.events)}"
        arrived = int((at if arrived is None else arrived) * 1000)
        self.events.append({"event": name, "properties": {"time": int(at), "distinct_id": "ana", "$insert_id": id, "mp_processing_time_ms": arrived,
                                                          **properties}})
        return id

    def answer(self, seen: Seen) -> tuple:
        if self.refuse:
            return self.refuse
        if seen.path == "/api/2.0/export":
            first, last = seen.query["from_date"], seen.query["to_date"]
            lines = [json.dumps(one) for one in self.events if first <= day_of(one["properties"]["time"]) <= last
                     and one["properties"]["mp_processing_time_ms"] <= self.now * 1000]
            return 200, "".join(line + "\n" for line in lines), {"content-type": "text/plain"}
        form = seen.form()
        page = int(form.get("page") or 0)
        if page and form["session_id"] != f"session-{self.sessions}":
            return 400, {"status": "error", "error": "request for page in uncached query for params"}
        if not page:
            self.sessions += 1
        found = self.people[page * self.pages:(page + 1) * self.pages]
        return 200, {"page": page, "page_size": self.pages, "session_id": f"session-{self.sessions}", "status": "ok", "results": found}


class MixpanelTests(LibraryCase):
    app = "mixpanel"

    def setUp(self):
        self.app_ = Mixpanel()
        self.server = self.enterContext(FakeServer(self.app_.answer))

    def ask(self, cursor=None, now=None, access=ACCESS, hosts=("data.mixpanel.com", "mixpanel.com"), run=None, most=10 ** 6, tables=("events",), zone="UTC", **config):
        """`most`: quantos pedidos cabem no tempo desta chamada."""
        self.app_.now = now or self.app_.now
        before = len(self.server.seen)
        with self.at(dict.fromkeys(hosts, self.server)), \
                mock.patch.object(worker.Context, "hurry", lambda ctx: len(self.server.seen) - before >= most):
            got = self.call("fetch", config=config, access=access, cursor=cursor, now=self.app_.now, run=run, tables=list(tables), zone=zone)
        self.seen = self.server.seen[before:]
        return got

    def round(self, most, cursor=None, **ask):
        """Como o motor: enquanto o tempo acabar antes, pergunta de novo a partir do cursor. Devolve tudo que veio e o que foi pedido."""
        found, asked = [], []
        for _ in range(100):
            got = self.good(self.ask(cursor, most=most, **ask))
            found.append(got)
            asked += self.days() + [one.form() for one in self.seen if one.path != "/api/2.0/export"]
            if len(self.seen) < most or got.cursor == cursor:
                return found, asked
            cursor = got.cursor
        self.fail("this round never ends")

    def days(self) -> list[str]:
        """O que foi pedido: "2026-12-23", ou "2026-12-01 2026-12-08" quando os dias vieram juntos."""
        pairs = [(one.query["from_date"], one.query["to_date"]) for one in self.seen if one.path == "/api/2.0/export"]
        return [first if first == last else f"{first} {last}" for first, last in pairs]

    def module(self, **values):
        return mock.patch.multiple(worker._module(str(self.folder), "connector.py"), **values)

    # Eventos ---------------------------------------------------------------------------------------------------------------------
    def test_the_first_time_brings_the_last_week(self):
        self.app_.add("Signed up", NOW - 60, **{"mp_country_code": "BR", "plan": "Pro"})
        self.app_.add("Purchase", NOW - 7 * DAY)
        got = self.good(self.ask())
        self.assertEqual(self.days(), ["2026-12-23", "2026-12-22", "2026-12-16 2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20", "2026-12-21"])
        self.assertEqual({one.query["project_id"] for one in self.seen}, {"12345"})
        self.assertEqual(self.seen[0].headers["authorization"], ACCESS["headers"]["Authorization"])
        row = got.rows("events")[0]
        self.assertEqual([row[name] for name in ("event_id", "name", "person_id", "country")], ["id-0", "Signed up", "ana", "BR"])
        self.assertEqual(row["properties"]["plan"], "Pro")
        self.assertEqual(row["happened_at"], dt.datetime(2026, 12, 23, 11, 59, tzinfo=dt.timezone.utc))
        self.assertEqual({one["name"] for one in got.rows("events")}, {"Signed up", "Purchase"})

    def test_the_next_time_reads_two_days_and_sends_only_what_arrived_since(self):
        self.app_.add("Old", NOW - 5 * HOUR)
        last = self.app_.add("Last", NOW - 60)
        cursor = self.good(self.ask()).cursor
        new = self.app_.add("New", NOW + 30 * 60)
        got = self.good(self.ask(cursor, NOW + HOUR))
        self.assertEqual(self.days(), ["2026-12-23", "2026-12-22"])
        self.assertEqual([row["id"] for row in got.raw("events")], [last, new], "only the 15 minutes of margin come again")

    def test_an_event_that_arrives_days_later_is_found(self):
        cursor = self.good(self.ask()).cursor
        late = self.app_.add("Offline purchase", NOW - 4 * DAY, arrived=NOW + HOUR)
        got = self.good(self.ask(cursor, NOW + 2 * HOUR))
        self.assertEqual(got.raw("events"), [], "the late days are read every 6 hours, not every time")
        got = self.good(self.ask(got.cursor, NOW + 7 * HOUR))
        self.assertEqual([row["id"] for row in got.raw("events")], [late])

    def test_nothing_is_lost_in_two_weeks_of_late_events(self):
        """O teste que importa: aparelhos que mandam com até 5 dias de atraso, relógio andando, e no fim tudo chegou."""
        dice = random.Random(7)
        for _ in range(400):
            at = NOW + dice.uniform(-6 * DAY, 9 * DAY)
            self.app_.add("Tap", at, arrived=at + dice.choice((1, 60, HOUR, dice.uniform(0, 4.9 * DAY))))
        found, asked, cursor = set(), collections.Counter(), None
        for step in range(0, 15 * 24, 3):
            now = NOW + step * HOUR
            got = self.good(self.ask(cursor, now))
            found |= {row["id"] for row in got.raw("events")}
            cursor = got.cursor if got.pages else cursor
            asked.update(self.days())
            self.assertLessEqual(len(cursor["marks"]), 8)
        self.assertEqual(found, {one["properties"]["$insert_id"] for one in self.app_.events})
        self.assertLess(asked["2026-12-24"], 45)
        self.assertEqual(cursor["day"], "2027-01-02", "a day closes five days after it ends")

    def test_a_long_past_comes_in_larger_and_larger_pieces(self):
        """Um ano dia por dia passaria do limite de pedidos por muitas horas. Os dias que ainda recebem evento continuam sozinhos."""
        for n in range(400):
            self.app_.add("Tap", NOW - n * DAY)
        got = self.good(self.ask(start_from="2026-01-01"))
        self.assertEqual(self.days()[:8], ["2026-12-23", "2026-12-22", "2026-01-01 2026-01-04", "2026-01-05 2026-01-12", "2026-01-13 2026-01-28",
                                           "2026-01-29 2026-02-28", "2026-03-01 2026-03-31", "2026-04-01 2026-05-01"])
        self.assertEqual(self.days()[-5:], ["2026-12-05 2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20", "2026-12-21"])
        self.assertEqual(len(got.raw("events")), 357)
        self.assertEqual(len({row["id"] for row in got.raw("events")}), 357)

    def test_pieces_follow_the_size_of_the_answers(self):
        """O projeto cresceu em novembro: os pedaços que cabiam 16 dias passam a caber 2."""
        for n in range(150):
            for _ in range(6 if day_of(NOW - n * DAY) >= "2026-11-01" else 1):
                self.app_.add("Tap", NOW - n * DAY, text="x" * 300)
        with self.module(PART=9000):
            got = self.good(self.ask(start_from="2026-08-10"))
        pieces = [list(map(dt.date.fromisoformat, one.split())) for one in self.days()]
        self.assertEqual([(one[-1] - one[0]).days + 1 for one in pieces][:12], [1, 1, 4, 8, 16, 16, 16, 16, 16, 8, 4, 2])
        self.assertEqual(self.days()[7], "2026-10-09 2026-10-24")
        ids = [row["id"] for row in got.raw("events")]
        self.assertEqual((len(ids), len(set(ids))), (83 + 53 * 6, 83 + 53 * 6))

    def test_a_piece_too_large_to_read_is_asked_again_day_by_day(self):
        for n in range(20):
            self.app_.add("Tap", NOW - n * DAY, text="x" * (100 if n != 10 else 3000))
        real = http.Client.__post_init__

        def small(client):
            real(client)
            client.max_body = 3500
        with mock.patch.object(http.Client, "__post_init__", small), mock.patch.object(worker.Context, "_sleep", lambda *_: None):
            got = self.good(self.ask(start_from="2026-12-05"))
            self.assertEqual(len({row["id"] for row in got.raw("events")}), 19)
            self.assertEqual(list(dict.fromkeys(self.days()))[2:7], ["2026-12-05 2026-12-08", "2026-12-09 2026-12-16", "2026-12-09",
                                                                     "2026-12-10 2026-12-11", "2026-12-12 2026-12-15"])
            self.app_.add("Tap", NOW - 60, text="x" * 4000)
            self.assertIn("One day of events is too large", self.ask(start_from="2026-12-23").error["text"])

    def test_the_hourly_limit_of_the_project_is_respected(self):
        """Dias grandes não podem vir juntos: 114 deles são 114 pedidos, e o limite é por hora corrida, não por hora do relógio."""
        read, times, cursor = [], [], None
        with self.module(PART=0):
            for minute in range(0, 400, 25):
                got = self.good(self.ask(cursor, NOW + minute * 60, start_from="2026-09-01"))
                read += self.days()
                times += [minute] * len(self.days())
                cursor = got.cursor
                self.assertLessEqual(sum(minute - 60 < at for at in times), 45)
        self.assertEqual(read[:2], ["2026-12-23", "2026-12-22"], "today does not wait for the past")
        first = dt.date(2026, 9, 1)
        self.assertEqual(set(read), {(first + dt.timedelta(days=n)).isoformat() for n in range(114)})
        self.assertLess(times[read.index("2026-12-21")], 180, "three hours are enough")

    def test_a_run_waits_for_the_limit_instead_of_leaving_a_hole(self):
        with self.module(PART=0):
            got = self.ask(run=7, start_from="2026-09-01")
            self.assertEqual((got.error["kind"], got.error["after"], len(self.seen)), ("retry", 3600, 45))
            again = self.ask(got.cursor, NOW + 1800, run=7, start_from="2026-09-01")
            self.assertEqual((again.error["after"], self.seen), (1800, []))
            read = set()
            for hour in range(1, 4):
                got = self.ask(got.cursor, NOW + hour * HOUR, run=7, start_from="2026-09-01")
                read |= set(self.days())
        self.good(got)
        self.assertIn("2026-12-21", read)

    def test_a_round_cut_anywhere_ends_and_brings_each_row_once(self):
        """Hoje e ontem de um projeto grande já gastam o tempo de uma chamada. Relê-los a cada continuação nunca chegaria ao resto."""
        for n in range(40):
            self.app_.add("Tap", NOW - n * DAY)
        self.app_.people = [{"$distinct_id": str(n), "$properties": {}} for n in range(7)]
        [whole], asked = self.round(10 ** 6, tables=["events", "people"], start_from="2026-11-15")
        self.assertEqual((len(whole.raw("events")), len(whole.raw("people"))), (39, 7))
        for most in range(1, 16):
            with self.subTest(most):
                found, asked = self.round(most, tables=["events", "people"], start_from="2026-11-15")
                for table, key in (("events", "id"), ("people", "$distinct_id")):
                    self.assertEqual(sorted(row[key] for got in found for row in got.raw(table)), sorted(row[key] for row in whole.raw(table)))
                self.assertEqual(asked.count("2026-12-23"), 1)
                self.assertNotIn("round", found[-1].cursor)

    def test_a_long_past_does_not_keep_today_waiting(self):
        """Uma volta que ainda não acabou continua de onde parou, mas depois de uma hora hoje vem primeiro outra vez."""
        self.app_.add("Tap", NOW - 60)
        cursor = self.good(self.ask(most=1, start_from="2026-01-01")).cursor
        self.good(self.ask(cursor, NOW + 1800, most=1))
        self.assertEqual(self.days(), ["2026-12-22"])
        new = self.app_.add("Tap", NOW + HOUR)
        got = self.good(self.ask(cursor, NOW + 2 * HOUR, most=1))
        self.assertEqual(self.days(), ["2026-12-23"])
        self.assertIn(new, [row["id"] for row in got.raw("events")])

    def test_a_large_day_comes_in_pages_and_the_position_moves_only_at_the_end(self):
        for n in range(2500):
            self.app_.add("Tap", NOW - 60)
        got = self.good(self.ask(start_from="2026-12-23"))
        self.assertEqual([len(page["tables"].get("events", {}).get("rows", ())) for page in got.pages], [1000, 1000, 500, 0])
        self.assertEqual([page["cursor"].get("day") for page in got.pages], [None, None, "2026-12-23", "2026-12-23"])

    def test_an_old_project_keeps_its_own_time_zone(self):
        """23/12 às 22:00 em São Paulo já é 24/12 em UTC. Pedir o dia 24 a um projeto antigo daria erro, e a hora viria 3 horas errada."""
        nine_at_night = NOW + 9 * HOUR  # 21:00 no relógio de lá, gravado como se fosse UTC
        self.app_.events.append({"event": "Tap", "properties": {"time": nine_at_night, "mp_processing_time_ms": NOW * 1000}})
        access = {"values": {"project": "12345", "zone": "America/Sao_Paulo"}}
        got = self.good(self.ask(now=NOW + 13 * HOUR, access=access, start_from="2026-12-23", zone="America/Sao_Paulo"))
        self.assertEqual(self.days(), ["2026-12-23"])
        row = got.rows("events")[0]
        self.assertEqual(row["happened_at"], dt.datetime(2026, 12, 24, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(len(row["event_id"]), 32, "an event without an id gets one from its own content")

    def test_it_starts_at_the_midnight_of_the_pipeline(self):
        """Meia-noite de 23/12 em Tóquio ainda é 22/12 em UTC, que é como a Mixpanel corta os dias."""
        for zone, first in (("Asia/Tokyo", "2026-12-22"), ("America/Sao_Paulo", "2026-12-23")):
            for asked in ("0d", "2026-12-23"):
                self.good(self.ask(start_from=asked, zone=zone))
                self.assertEqual(min(self.days()), first)

    def test_only_the_chosen_events_in_the_chosen_region(self):
        access = {"values": {"project": "12345", "region": "EU"}}
        self.good(self.ask(access=access, hosts=("data-eu.mixpanel.com",), events="Signed up, Compra é", start_from="2026-12-23"))
        self.assertEqual(json.loads(self.seen[0].query["event"]), ["Signed up", "Compra é"])

    # Pessoas ---------------------------------------------------------------------------------------------------------------------
    def test_people_come_once_a_day_page_by_page(self):
        self.app_.people = [{"$distinct_id": str(n), "$properties": {"$name": f"P{n}", "$email": f"p{n}@example.com"}} for n in range(5)]
        got = self.good(self.ask(tables=["people"]))
        self.assertEqual([one.form() for one in self.seen], [{}, *({"session_id": "session-1", "page": page} for page in "12")])
        self.assertEqual({one.query["project_id"] for one in self.seen}, {"12345"})
        self.assertEqual([row["person_id"] for row in got.rows("people")], ["0", "1", "2", "3", "4"])
        self.assertEqual(got.rows("people")[1]["email"], "p1@example.com")
        self.good(self.ask(got.cursor, NOW + HOUR, tables=["people"]))
        self.assertEqual(self.seen, [])
        self.good(self.ask(got.cursor, NOW + DAY, tables=["people"]))
        self.assertEqual(len(self.seen), 3)

    def test_people_go_on_from_where_they_stopped(self):
        self.app_.people = [{"$distinct_id": str(n), "$properties": {}} for n in range(5)]
        got = self.good(self.ask(tables=["people"], most=1))
        self.assertEqual(got.cursor["people"], {"session": "session-1", "page": 1})
        rest = self.good(self.ask(got.cursor, tables=["people"]))
        self.assertEqual([row["person_id"] for row in rest.rows("people")], ["2", "3", "4"])
        self.app_.sessions = 9  # a sessão antiga venceu
        again = self.good(self.ask(got.cursor, tables=["people"]))
        self.assertEqual([row["person_id"] for row in again.rows("people")], ["0", "1", "2", "3", "4"])

    def test_an_export_mixpanel_cut_short_is_asked_again(self):
        """Ela já respondeu 200 quando para no meio: só a última linha diz. Seguir assim fecharia o dia sem os eventos que faltaram."""
        self.app_.add("Tap", NOW - 60)
        whole = self.app_.answer
        for cut, text in (("terminated early\n", "before the end"), ('{"event": "Tap", "prop', "before the end"), (None, "data region")):
            def answer(seen, cut=cut):
                status, body, headers = whole(seen)
                return status, "terminated early" if cut is None else body + cut, headers
            with self.subTest(cut), mock.patch.object(self.app_, "answer", answer):
                self.server.answer = answer
                got = self.ask()
                self.assertEqual((got.error["kind"], got.pages), ("retry", []), got.error)
                self.assertIn(text, got.error["text"])
        with self.at({"data.mixpanel.com": self.server}):
            self.assertIn("data region", self.call("test", access=ACCESS).error["text"])

    # O que dá errado -------------------------------------------------------------------------------------------------------------
    def test_every_refusal_says_what_to_do(self):
        for refuse, kind, text in (
                ((401, "Invalid service account credentials"), "sign_in", "did not accept this service account"),
                ((403, {"error": "forbidden", "status": "error"}), "stop", "cannot read project 12345"),
                ((400, "to_date cannot be later than today"), "stop", "needs its time zone"),
                ((402, {"error": "Your plan does not support raw data export"}), "stop", "Your plan does not support raw data export."),
                ((429, {"error": "too many"}, {"retry-after": "300"}), "retry", "429")):
            with self.subTest(refuse[0]):
                self.app_.refuse = refuse
                got = self.ask()
                self.assertEqual(got.error["kind"], kind)
                self.assertIn(text, got.error["text"])

    def test_a_wrong_setting_is_explained_before_any_request(self):
        for values, config, text in (({}, {}, "project ID is missing"), ({"region": "br"}, {}, "Use us, eu or in"),
                                     ({"project": "1", "zone": "Brazil/Nowhere"}, {}, "is not a time zone"),
                                     ({"project": "1"}, {"start_from": "yesterday"}, "or a date, like 2026-01-31")):
            with self.subTest(text):
                got = self.ask(access={"values": values}, **config)
                self.assertEqual((got.error["kind"], self.seen), ("stop", []))
                self.assertIn(text, got.error["text"])

    def test_the_sign_in_is_proved_with_one_event(self):
        with self.at({"data.mixpanel.com": self.server}):
            got = self.good(self.call("test", access=ACCESS))
        self.assertEqual(got.value, {"account": "Project 12345"})
        asked = {"project_id": "12345", "from_date": "2026-12-22", "to_date": "2026-12-22", "limit": "1"}
        self.assertEqual(self.server.seen[0].query, asked)


if __name__ == "__main__":
    unittest.main()
