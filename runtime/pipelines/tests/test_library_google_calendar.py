"""Google Calendar: páginas, retomada, token de sincronia, 410, limite, aviso, canal aberto uma vez só e renovado. Sem rede."""
import datetime as dt
import unittest
from types import SimpleNamespace
from unittest import mock

from racky.connect import signatures
from tests.helpers import FakeServer
from tests.library_case import LibraryCase

NOW = 1798027200  # 2026-12-23T12:00:00Z
ADDRESS = "https://in.example.com/in/calendar/k3y"
EVENTS = "/calendar/v3/calendars/primary/events"


def refusal(status, reason, text="No."):
    return status, {"error": {"code": status, "message": text, "errors": [{"domain": "global", "reason": reason, "message": text}]}}


class Calendar:
    """Um Google de mentira: cada mudança ganha um número, e o `syncToken` é o número da última já entregue."""

    def __init__(self, *events, size=2, taken=(400, "channelIdNotUnique")):
        self.events, self.size, self.last, self.oldest, self.taken = {}, size, 0, 0, taken
        self.channels, self.used, self.refuse = {}, set(), []
        for event in events:
            self.put(event)

    def put(self, event):
        self.last += 1
        self.events.pop(event["id"], None)
        self.events[event["id"]] = {**event, "number": self.last}

    def __call__(self, seen):
        if self.refuse and seen.query.get("pageToken") == self.refuse[0]:
            return self.refuse.pop(0) and self.refuse.pop(0)
        if seen.path.endswith("/events/watch"):
            return self.watch(**seen.json())
        if seen.path == "/calendar/v3/channels/stop":
            return (204, "") if self.channels.pop(seen.json()["id"], None) == seen.json()["resourceId"] else refusal(404, "notFound")
        if seen.path != EVENTS:
            return refusal(404, "notFound", "Not Found")
        since, start = int(seen.query.get("syncToken", 0)), int(seen.query.get("pageToken", 0))
        if since < self.oldest and "syncToken" in seen.query:
            return refusal(410, "fullSyncRequired", "Sync token is no longer valid, a full sync is required.")
        changed = seen.query.get("updatedMin", "")
        found = [event for event in self.events.values() if event["number"] > since and event.get("updated", "9") >= changed]
        more = start + self.size < len(found)
        items = [{name: value for name, value in event.items() if name != "number"} for event in found[start:start + self.size]]
        return 200, {"kind": "calendar#events", "summary": "ana@example.com", "timeZone": "America/Sao_Paulo", "items": items,
                     **({"nextPageToken": str(start + self.size)} if more else {"nextSyncToken": str(self.last)})}

    def watch(self, id, type, address, token):
        if id in self.used:
            return refusal(*self.taken, f"Channel id {id} not unique")
        self.used.add(id)
        self.channels[id] = "res1"
        return 200, {"kind": "api#channel", "id": id, "resourceId": "res1", "token": token, "expiration": str((NOW + 604800) * 1000)}


class CalendarTests(LibraryCase):
    app = "google_calendar"

    def setUp(self):
        self.meeting, self.closed, self.daily, self.gone = self.sample("events.json")

    def ask(self, calendar, do="fetch", **job):
        with FakeServer(calendar) as server, self.at({"www.googleapis.com": server}):
            got = self.call(do, access={"headers": {"Authorization": "Bearer x"}}, **job)
        self.seen = server.seen
        return got

    def ids(self, got):
        return [row["event_id"][:2] for row in got.rows("events")]

    # Perguntar -------------------------------------------------------------------------------------------------------------------
    def test_reads_every_page_and_goes_on_from_where_it_stopped(self):
        calendar = Calendar(self.meeting, self.closed, self.daily, self.gone, {**self.closed, "id": "zz"})
        calendar.refuse = ["2", (429, "", {"Retry-After": "120"})]
        got = self.ask(calendar)
        self.assertEqual((self.ids(got), got.error["kind"], got.error["after"]), (["4k", "7p"], "retry", 120))
        rest = self.good(self.ask(calendar, cursor=got.cursor))
        self.assertEqual((self.ids(rest), rest.cursor), (["5h", "2r", "zz"], {"syncToken": "5"}))
        self.assertEqual([seen.query.get("pageToken") for seen in self.seen], ["2", "4"])  # a primeira página não foi pedida de novo

    def test_stops_when_the_time_is_over_and_goes_on(self):
        calendar = Calendar(self.meeting, self.closed, self.daily)
        with mock.patch("racky.engine.worker.Context.hurry", side_effect=[True]):
            got = self.good(self.ask(calendar))
        self.assertEqual((self.ids(got), "syncToken" in got.cursor), (["4k", "7p"], False))
        self.assertEqual(self.ids(self.good(self.ask(calendar, cursor=got.cursor))), ["5h"])

    def test_after_the_first_time_only_what_changed_comes(self):
        calendar = Calendar(self.meeting, self.closed)
        first = self.good(self.ask(calendar))
        nothing = self.good(self.ask(calendar, cursor=first.cursor))
        self.assertEqual((nothing.rows("events"), len(self.seen)), ([], 1))
        calendar.put({**self.gone, "id": self.closed["id"]})
        calendar.put({**self.meeting, "summary": "Moved"})
        got = self.good(self.ask(calendar, cursor=nothing.cursor))
        self.assertEqual([(raw["id"][:2], raw["_deleted"]) for raw in got.raw("events")], [("7p", True), ("4k", False)])
        self.assertNotIn("timeMin", self.seen[0].query)  # o Google recusa os dois juntos
        self.assertEqual((self.seen[0].query["singleEvents"], self.seen[0].query["showDeleted"]), ("true", "true"))

    def test_starts_again_when_google_forgot_the_place(self):
        calendar = Calendar(self.meeting, self.closed, self.daily)
        calendar.oldest = 3
        got = self.good(self.ask(calendar, cursor={"syncToken": "1"}))
        self.assertEqual((self.ids(got), got.cursor), (["4k", "7p", "5h"], {"syncToken": "3"}))
        self.assertEqual(["timeMin" in seen.query for seen in self.seen], [False, True, True])
        calendar.refuse = ["2", refusal(400, "invalid", "Invalid page token value.")]
        got = self.good(self.ask(calendar, cursor={"timeMin": "2026-11-01T00:00:00Z", "pageToken": "2"}))
        self.assertEqual(self.ids(got), ["4k", "7p", "5h"])

    def test_forgetting_in_the_middle_never_goes_round_forever(self):
        calendar = Calendar(self.meeting, self.closed, self.daily)
        for answer, kind in ((refusal(410, "fullSyncRequired"), "retry"), (refusal(400, "invalid", "Invalid page token value."), "stop")):
            calendar.refuse = ["2", answer]
            got = self.ask(calendar)
            self.assertEqual((got.error["kind"], len(self.seen), self.ids(got)), (kind, 2, ["4k", "7p"]))

    def test_first_time_brings_thirty_days_or_the_date_asked(self):
        self.good(self.ask(Calendar()))
        self.assertEqual(self.seen[0].query["timeMin"], "2026-11-23T00:00:00Z")
        self.good(self.ask(Calendar(), config={"start_from": "2026-01-01"}))
        self.assertEqual(self.seen[0].query["timeMin"], "2026-01-01T00:00:00Z")
        self.good(self.ask(Calendar(), config={"start_from": "7d"}, zone="America/Sao_Paulo"))
        self.assertEqual(self.seen[0].query["timeMin"], "2026-12-16T03:00:00Z")
        self.assertEqual(self.ask(Calendar(), config={"start_from": "last week"}).error["kind"], "stop")

    def test_empty_calendar(self):
        got = self.good(self.ask(Calendar()))
        self.assertEqual((got.rows("events"), len(got.pages), got.cursor), ([], 1, {"syncToken": "0"}))

    def test_columns(self):
        rows = self.good(self.ask(Calendar(self.meeting, self.closed, self.daily, size=9))).rows("events")
        meeting, closed, daily = rows
        self.assertEqual((meeting["title"], meeting["all_day"]), ("Review the December orders", False))
        self.assertEqual((meeting["calendar"], meeting["organizer_email"]), ("ana@example.com", "ana@example.com"))
        self.assertEqual(meeting["starts_at"], dt.datetime(2026, 12, 24, 1, 30, tzinfo=dt.timezone.utc))
        self.assertEqual(meeting["date"], dt.date(2026, 12, 23))  # o dia de quem marcou, não o de Londres
        self.assertEqual([guest["responseStatus"] for guest in meeting["guests"]], ["accepted", "needsAction"])
        self.assertEqual(meeting["meeting_link"], "https://meet.google.com/abc-defg-hij")
        self.assertEqual((closed["all_day"], closed["date"], closed.get("starts_at")), (True, dt.date(2026, 12, 25), None))
        self.assertEqual((daily["series_id"], daily["meeting_link"]), ("5h3j1k9l7m2n4b6v8c0x3z5q7w", "https://calls.example.com/j/8001"))

    def test_missing_fields(self):
        """O calendário de outra pessoa que só mostra livre ou ocupado não traz título nem convidados."""
        busy = {"id": "busy1", "status": "confirmed", "start": {"dateTime": "2026-12-23T10:00:00Z"}}
        [row] = self.good(self.ask(Calendar(busy))).rows("events")
        self.assertEqual((row["event_id"], row.get("title"), row.get("guests"), row["all_day"]), ("busy1", None, None, False))

    def test_limits_and_refusals(self):
        said = {"rateLimitExceeded": "retry", "userRateLimitExceeded": "retry", "quotaExceeded": "retry", "insufficientPermissions": "stop"}
        for reason, kind in said.items():
            got = self.ask(lambda seen, reason=reason: refusal(403, reason))
            self.assertEqual((got.error["kind"], len(self.seen)), (kind, 1))
        self.assertEqual(self.ask(lambda seen: refusal(401, "authError")).error["kind"], "sign_in")
        holidays = "en.brazilian#holiday@group.v.calendar.google.com"  # o # tem de ir escapado, senão o endereço acaba nele
        missing = self.ask(Calendar(), config={"calendar": holidays})
        self.assertEqual((missing.error["kind"], self.seen[0].path), ("stop", EVENTS.replace("primary", holidays)))
        self.assertIn(holidays, missing.error["text"])

    # Aviso -----------------------------------------------------------------------------------------------------------------------
    def notice(self, calendar, at=NOW):
        sample = self.sample("exists.json")
        headers = {name.lower(): value for name, value in sample["headers"].items()}
        said = {"id": f"{headers['x-goog-channel-id']}-{headers['x-goog-message-number']}", "type": headers["x-goog-resource-state"], "headers": headers}
        return self.ask(calendar, "rows", event={**said, "at": at, "body": sample["body"]})

    def test_a_notice_asks_what_changed(self):
        old, gone = {**self.closed, "updated": "2026-12-20T10:00:00.000Z"}, [{**self.gone, "id": id} for id in ("x1", "x2")]
        calendar = Calendar(old, self.meeting, *gone)
        got = self.good(self.notice(calendar))
        self.assertEqual(self.ids(got), ["4k", "x1", "x2"])  # duas páginas, e o que mudou há três dias ficou de fora
        self.assertEqual([raw["_deleted"] for raw in got.raw("events")], [False, True, True])
        asked = self.seen[0].query
        self.assertEqual((asked["updatedMin"], asked["timeMin"]), ("2026-12-23T11:50:00Z", "2026-11-23T00:00:00Z"))
        [polled] = self.good(self.ask(Calendar(self.meeting))).rows("events")
        self.assertEqual(got.rows("events")[0], polled)  # a pergunta e o aviso dão a mesma linha

    def test_an_old_notice_brings_nothing(self):
        got = self.good(self.notice(lambda seen: refusal(410, "updatedMinTooLongAgo"), at=NOW - 60 * 86400))
        self.assertEqual((got.rows("events"), len(self.seen)), ([], 1))

    def test_signature_and_handshake(self):
        receives = self.connector().receives
        headers = {name.lower(): value for name, value in self.sample("exists.json")["headers"].items()}

        def request(**change):
            return SimpleNamespace(method="POST", query={}, headers={**headers, **change}, body=b"")
        secret = {"webhook_secret": headers["x-goog-channel-token"]}
        signatures.verify(receives, request(), secret, NOW)
        with self.assertRaises(signatures.Refused):
            signatures.verify(receives, request(**{"x-goog-channel-token": "guess"}), secret, NOW)
        self.assertIsNone(signatures.hello(receives, request(), secret, NOW))
        self.assertEqual(signatures.hello(receives, request(**{"x-goog-resource-state": "sync"}), secret, NOW).status // 100, 2)

    # Canal -----------------------------------------------------------------------------------------------------------------------
    def register(self, calendar, now=NOW):
        return self.good(self.ask(calendar, "register", address=ADDRESS, now=now)).value

    def test_register_twice_leaves_one_channel(self):
        for calendar in Calendar(taken=(409, "duplicate")), Calendar():  # a página de erros diz 409, e há relatos de 400
            first, again = self.register(calendar), self.register(calendar)
            self.assertEqual(list(calendar.channels), [again["id"]])
        self.assertNotEqual(first["id"], again["id"])
        self.assertNotEqual(first["secret"], again["secret"])  # quem descobre o endereço não descobre a prova
        asked = self.seen[1].json()
        self.assertEqual((asked["address"], asked["type"], asked["token"]), (ADDRESS, "web_hook", again["secret"]))
        self.assertEqual((again["expires_at"], again["resource"]), (NOW + 604800, "res1"))
        self.assertTrue(len(again["secret"]) >= 32 and len(again["id"]) <= 64)

    def test_register_after_a_stop_in_the_middle_closes_all_the_others(self):
        calendar = Calendar()
        for _ in range(3):
            self.register(calendar)
        calendar.channels = dict.fromkeys(calendar.used, "res1")  # como se nenhum tivesse sido fechado
        self.assertEqual((self.register(calendar)["id"], len(calendar.channels)), (next(iter(calendar.channels)), 1))

    def test_renewing_opens_the_new_one_before_closing_the_old(self):
        calendar = Calendar()
        old, new = self.register(calendar), self.register(calendar, now=NOW + 6 * 86400)
        self.assertEqual(set(calendar.channels), {old["id"], new["id"]})
        for _ in range(2):  # fechar o que já fechou não é erro
            self.good(self.ask(calendar, "unregister", registered=old))
        self.assertEqual(set(calendar.channels), {new["id"]})

    def test_register_refused_for_another_reason(self):
        refused = refusal(400, "push.webhookUrlNotHttps", "WebHook callback must be HTTPS")
        got = self.ask(lambda seen: refused, "register", address=ADDRESS)
        self.assertEqual((got.error["kind"], "must be HTTPS" in got.error["text"]), ("stop", True))

    def test_names_the_account(self):
        self.assertEqual(self.good(self.ask(Calendar(), "test")).value, {"account": "ana@example.com"})
        self.assertEqual((len(self.seen), self.seen[0].query["maxResults"]), (1, "1"))


if __name__ == "__main__":
    unittest.main()
