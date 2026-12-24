import hashlib
import hmac
import json
import types
import unittest
from decimal import Decimal
from unittest import mock

from racky import clean, values
from racky.connect import signatures
from tests.helpers import FakeServer
from tests.library_case import LibraryCase

NOW = 1798027200
START = 1795392000  # trinta dias antes, desde a meia-noite
CHANNEL = "C0ACME00001"
ORDER = {"order_id": "1042", "name": "Ana Souza", "order_total": Decimal("249.90"), "_v": (NOW - 5) * 1000}


class FakeSlack:
    """O canal de mentira: guarda o que foi escrito e devolve o histórico do mais novo para o mais velho, em páginas."""

    def __init__(self, messages=(), page=2):
        self.messages, self.page, self.now = [dict(one) for one in messages], page, NOW
        self.posts, self.fail = [], None

    def __call__(self, seen):
        name = seen.path.removeprefix("/api/")
        if self.fail:
            found = self.fail(name, seen)
            if found:
                return found
        return getattr(self, name.replace(".", "_"))(seen)

    def auth_test(self, seen):
        return 200, {"ok": True, "url": "https://acme.slack.com/", "team": "Acme", "user": "racky", "team_id": "T0ACME00001",
                     "user_id": "U0ACMEBOT1", "bot_id": "B0ACMEBOT1", "is_enterprise_install": False}

    def users_conversations(self, seen):
        first = {"id": "C0ACME00009", "name": "general", "is_channel": True, "is_private": False}
        second = {"id": CHANNEL, "name": "sales", "is_channel": True, "is_private": False}
        if not seen.query.get("cursor"):
            return 200, {"ok": True, "channels": [first], "response_metadata": {"next_cursor": "dGVhbTpD"}}
        return 200, {"ok": True, "channels": [second], "response_metadata": {"next_cursor": ""}}

    def conversations_history(self, seen):
        oldest, start = float(seen.query["oldest"]), int(seen.query.get("cursor") or 0)
        found = sorted((m for m in self.messages if float(m["ts"]) > oldest), key=lambda m: float(m["ts"]), reverse=True)
        after = start + self.page if start + self.page < len(found) else None
        return 200, {"ok": True, "messages": found[start:start + self.page], "has_more": after is not None, "pin_count": 0,
                     **({"response_metadata": {"next_cursor": str(after)}} if after else {})}

    def chat_postMessage(self, seen):
        said = seen.json()
        self.now += 0.01
        message = {"type": "message", "bot_id": "B0ACMEBOT1", "text": said["text"], "ts": f"{self.now:.6f}", "blocks": said["blocks"]}
        self.messages.append(message)
        self.posts.append(said)
        return 200, {"ok": True, "channel": said["channel"], "ts": message["ts"], "message": message}


def person(ts, text="Hello", **more):
    return {"type": "message", "user": "U0ACMEANA1", "text": text, "ts": f"{ts:.6f}", **more}


class SlackTests(LibraryCase):
    app = "slack"
    access = {"headers": {"Authorization": "Bearer xoxb-test"}}

    def ask(self, slack, do, *, config=None, **job):
        config = {"channel": CHANNEL, "text": "{name} bought {order_total:money}", **(config or {})}
        with FakeServer(slack) as server, self.at({"slack.com": server}):
            got = self.call(do, access=self.access, config=config, **job)
        self.seen = server.seen
        return got

    def write(self, slack, rows, ids=None, **more):
        """`ids` é o nome que o motor dá a cada linha: o mesmo quando ela vem de novo."""
        table = {"name": "sales", "key": [], "how": "append", "ids": ids or [f"row{row['order_id']}" for row in rows]}
        return self.ask(slack, "write", batch=values.encode(rows), table=table, **more)

    # Fonte -----------------------------------------------------------------------------------------------------------------------
    def test_pages_and_goes_on_after_a_stop_in_the_middle(self):
        slack = FakeSlack([person(NOW - minutes * 60, f"m{minutes}") for minutes in (1, 2, 3, 4, 5)])
        with mock.patch("racky.engine.worker.Context.hurry", side_effect=[True]):
            first = self.good(self.ask(slack, "fetch"))
        self.assertEqual([row["text"] for row in first.rows("messages")], ["m1", "m2"])
        asked = self.seen[0].query["oldest"]
        slack.messages.append(person(NOW + 5, "m0"))  # chega uma no meio da leitura
        rest = self.good(self.ask(slack, "fetch", cursor=first.cursor, now=NOW + 60))
        self.assertEqual({seen.query["oldest"] for seen in self.seen}, {asked})  # a página só vale para a mesma pergunta
        self.assertEqual({row["text"] for row in first.rows("messages") + rest.rows("messages")}, {"m1", "m2", "m3", "m4", "m5"})
        self.assertEqual(rest.cursor["newest"], first.cursor["newest"])  # a que chegou no meio ainda não conta como lida
        after = self.good(self.ask(slack, "fetch", cursor=rest.cursor))
        self.assertIn("m0", [row["text"] for row in after.rows("messages")])
        self.assertEqual(self.good(self.ask(slack, "fetch", cursor=after.cursor)).cursor, after.cursor)

    def test_first_time_brings_thirty_days_or_the_date_asked(self):
        slack = FakeSlack([person(NOW - 86400), person(NOW - 20 * 86400), person(NOW - 40 * 86400)], page=9)
        self.assertEqual(len(self.good(self.ask(slack, "fetch")).rows("messages")), 2)
        self.assertEqual(len(self.good(self.ask(slack, "fetch", config={"start_from": "2026-12-20"})).rows("messages")), 1)
        self.assertEqual(float(self.seen[0].query["oldest"]), 1797724800)  # meia-noite no fuso do pipeline, em qualquer computador
        self.good(self.ask(slack, "fetch", config={"start_from": "3d"}, zone="America/Sao_Paulo"))
        self.assertEqual(float(self.seen[0].query["oldest"]), 1797724800 + 3 * 3600)
        got = self.good(self.ask(slack, "fetch", config={"start_from": "2000-01-01"}))
        self.assertEqual((len(got.rows("messages")), float(got.cursor["newest"])), (3, NOW - 86400))
        self.assertEqual(self.ask(slack, "fetch", config={"start_from": "last week"}).error["kind"], "stop")

    def test_reads_the_last_day_again_so_an_edit_is_not_lost(self):
        edited = person(NOW - 3600, "typo", edited={"user": "U0ACMEANA1", "ts": f"{NOW - 60:.6f}"})
        slack = FakeSlack([edited, person(NOW - 3 * 86400)], page=9)
        got = self.good(self.ask(slack, "fetch", cursor={"newest": f"{NOW - 1800:.6f}"}))
        self.assertEqual([row["text"] for row in got.rows("messages")], ["typo"])
        self.assertEqual(got.cursor, {"newest": f"{NOW - 1800:.6f}"})

    def test_empty_channel(self):
        got = self.good(self.ask(FakeSlack(), "fetch"))
        self.assertEqual((got.rows("messages"), len(got.pages)), ([], 1))
        self.assertEqual(float(got.cursor["newest"]), START)

    def test_columns(self):
        fields = self.connector().gives["messages"]["fields"]
        rows = [clean.item(raw, fields)[0] for raw in self.sample("messages.json")]
        self.assertEqual(rows[0]["text"], "Order 1042 needs a new label & a call to Bruno")
        typed = self.good(self.ask(FakeSlack([person(NOW - 60, "write &amp;lt; for &lt;")]), "fetch")).rows("messages")
        self.assertEqual(typed[0]["text"], "write &lt; for <")
        self.assertEqual((rows[0]["replies"], rows[0]["thread_id"], rows[0]["message_id"]), (2, "1798020300.000219", "1798020300.000219"))
        self.assertEqual(rows[0]["sent_at"].isoformat()[:19], "2026-12-23T10:05:00")
        self.assertEqual((rows[1]["bot"], rows[1].get("user_id"), rows[1].get("edited_at")), ("Status", None, None))  # faltam campos
        self.assertEqual((rows[2]["files"], rows[3]["kind"]), (["orders.csv"], "channel_join"))

    def test_our_own_messages_are_not_data(self):
        others = [{"type": "divider"}, {"type": "section", "block_id": "racky:row1:row1:1:x"}]
        slack = FakeSlack([person(NOW - 60, "from a person"), person(NOW - 90, "from another app", blocks=others)])
        self.good(self.write(slack, [ORDER]))
        rows = self.good(self.ask(slack, "fetch")).rows("messages")
        self.assertEqual([row["text"] for row in rows], ["from a person", "from another app"])

    # Webhook ---------------------------------------------------------------------------------------------------------------------
    def event(self, change=None, team="T0ACME00001", **config):
        body = {**self.sample("message.json")["body"], "team_id": team}
        if change:
            body["event"] = change
        event = {"id": body["event_id"], "type": body["event"]["type"], "at": body["event_time"], "body": body}
        return self.ask(FakeSlack(), "rows", config=config, event=event)

    def test_new_message(self):
        [row] = self.good(self.event()).rows("messages")
        self.assertEqual((row["channel_id"], row["message_id"], row["user_id"]), (CHANNEL, "1798027195.412559", "U0ACMEANA1"))
        self.assertEqual(row["text"], "Ana & Bruno closed the <big> order")
        self.assertEqual(self.seen, [])  # com o id do canal não pergunta nada
        same = {name: value for name, value in self.sample("message.json")["body"]["event"].items() if name not in ("channel", "event_ts")}
        same["files"] = [{"id": "F0ACME00001", "name": "orders.csv", "url_private": "https://files.slack.com/files-pri/orders.csv"}]
        [polled] = self.good(self.ask(FakeSlack([same]), "fetch")).rows("messages")
        self.assertEqual({**row, "files": ["orders.csv"], "replies": 0}, polled)  # a pergunta e o aviso dão a mesma linha

    def test_changed_message_keeps_its_id(self):
        message = {"type": "message", "user": "U0ACMEANA1", "text": "Fixed", "ts": "1798027195.412559",
                   "edited": {"user": "U0ACMEANA1", "ts": "1798027300.000001"}}
        change = {"type": "message", "subtype": "message_changed", "hidden": True, "channel": CHANNEL, "ts": "1798027300.000001",
                  "message": message}
        [row] = self.good(self.event(change)).rows("messages")
        self.assertEqual((row["message_id"], row["text"], row["channel_id"]), ("1798027195.412559", "Fixed", CHANNEL))
        self.assertIsNotNone(row["edited_at"])

    def test_deleted_message(self):
        change = {"type": "message", "subtype": "message_deleted", "hidden": True, "channel": CHANNEL, "ts": "1798027300.000001",
                  "deleted_ts": "1798027195.412559"}
        got = self.good(self.event(change))
        self.assertEqual((got.raw("messages")[0]["_deleted"], got.rows("messages")[0]["message_id"]), (True, "1798027195.412559"))

    def test_other_channels_and_our_own_messages_are_left_out(self):
        slack = FakeSlack()
        self.good(self.write(slack, [ORDER]))
        ours = {**slack.messages[0], "channel": CHANNEL, "channel_type": "channel"}
        person = {**ours, "blocks": [{"type": "section", "block_id": "b1Xy", "text": {"type": "mrkdwn", "text": "x"}}]}
        changed = {"type": "message", "subtype": "message_changed", "channel": CHANNEL, "ts": ours["ts"], "message": ours}
        for change, rows in ((ours, 0), (changed, 0), (person, 1), ({**person, "channel": "C0ACME00009"}, 0),
                             ({"type": "team_join", "user": {"id": "U0ACMEANA2"}}, 0)):
            self.assertEqual(len(self.good(self.event(change)).rows("messages")), rows)

    def test_a_channel_by_name_is_looked_up_once(self):
        self.assertEqual(len(self.good(self.event(channel="#sales")).rows("messages")), 1)
        self.assertEqual([seen.path for seen in self.seen], ["/api/users.conversations"] * 2)
        self.good(self.event(channel="#sales"))
        self.assertEqual(self.seen, [])
        self.good(self.event(channel="#sales", team="T0ACME00002"))  # outra empresa pode ter um canal com o mesmo nome
        self.assertEqual(len(self.seen), 2)

    def test_signature_and_handshake(self):
        receives, secret = self.connector().receives, "8f742231b10e8888abcd99yyyzzz85a5"
        body = json.dumps(self.sample("message.json")["body"]).encode()

        def request(body, at=NOW, key=secret):
            proof = "v0=" + hmac.new(key.encode(), f"v0:{at}:".encode() + body, hashlib.sha256).hexdigest()
            headers = {"x-slack-request-timestamp": str(at), "x-slack-signature": proof}
            return types.SimpleNamespace(method="POST", query={}, headers=headers, body=body)
        signatures.verify(receives, request(body), {"webhook_secret": secret}, NOW)
        for wrong in (request(body, key="other"), request(body, at=NOW - 3600)):
            with self.assertRaises(signatures.Refused):
                signatures.verify(receives, wrong, {"webhook_secret": secret}, NOW)
        first = request(b'{"type":"url_verification","token":"x","challenge":"3eZbrw1a"}')
        self.assertIn("3eZbrw1a", str(signatures.hello(receives, first, {"webhook_secret": secret}, NOW).body))

    # Destino ---------------------------------------------------------------------------------------------------------------------
    def test_one_message_for_each_row_with_a_link(self):
        slack, shown = FakeSlack(), clean.show(ORDER["order_total"], "money")
        self.good(self.write(slack, [ORDER, {**ORDER, "order_id": "1043", "name": "Bruno Lima"}],
                             config={"link": "https://app.example.com/orders/{order_id}"}))
        self.assertEqual([post["text"].split(" <")[0] for post in slack.posts], [f"Ana Souza bought {shown}", f"Bruno Lima bought {shown}"])
        self.assertTrue(slack.posts[0]["text"].endswith(" <https://app.example.com/orders/1042|Open>"))
        self.assertEqual((slack.posts[0]["channel"], slack.posts[0]["unfurl_links"]), (CHANNEL, False))

    def test_writing_twice_changes_nothing(self):
        slack, rows = FakeSlack(), [ORDER, {**ORDER, "order_id": "1043"}]
        self.good(self.write(slack, rows))
        self.good(self.write(slack, rows, now=NOW + 3600))
        self.good(self.write(slack, [{**ORDER, "_v": NOW * 1000}]))  # o motor pode refazer a linha com outra hora: o nome é o mesmo
        self.assertEqual(len(slack.posts), 2)
        self.good(self.write(slack, [ORDER], ids=["another"]))  # a mesma pessoa comprou a mesma coisa de novo
        self.assertEqual(len(slack.posts), 3)

    def test_rows_without_a_name_are_told_apart_by_what_they_say(self):
        slack = FakeSlack()
        for _ in range(2):
            self.good(self.ask(slack, "write", batch=values.encode([ORDER, {**ORDER, "name": "Bruno Lima"}])))
        self.assertEqual(len(slack.posts), 2)

    def test_what_was_sent_is_found_behind_many_other_messages(self):
        slack = FakeSlack()
        self.good(self.write(slack, [ORDER]))
        slack.messages += [person(NOW + 10 + n) for n in range(5)]
        self.good(self.write(slack, [ORDER], now=NOW + 20))
        self.assertEqual(len(slack.posts), 1)

    def test_reads_the_channel_only_from_when_the_rows_changed(self):
        for v, ago in (((NOW - 3600) * 1000, 3660), (NOW * 1000, 60), ((NOW + 3600) * 1000, 60),  # uma hora que ainda vai chegar
                       (7, 86460)):  # 7 é o número de uma corrida, não uma hora
            self.good(self.write(FakeSlack(), [{**ORDER, "_v": v}]))
            self.assertEqual(float(self.seen[0].query["oldest"]), NOW - ago)

    def test_goes_on_after_a_stop_in_the_middle(self):
        slack, rows = FakeSlack(), [{**ORDER, "order_id": str(n)} for n in range(4)]
        slack.fail = lambda name, seen: (500, "") if name == "chat.postMessage" and len(slack.posts) == 2 else None
        self.assertEqual(self.write(slack, rows).error["kind"], "retry")
        slack.fail = None
        self.good(self.write(slack, rows))
        self.assertEqual(len(slack.posts), 4)
        self.assertEqual(len({post["blocks"][0]["block_id"] for post in slack.posts}), 4)

    def test_many_rows_become_one_message(self):
        slack, rows = FakeSlack(), [{**ORDER, "order_id": str(n), "name": f"Person {n}"} for n in range(25)]
        self.good(self.write(slack, rows))
        self.good(self.write(slack, rows))
        [post] = slack.posts
        self.assertTrue(post["text"].startswith("*25 new rows*\n• Person 0 bought"))
        self.assertTrue(post["text"].endswith("\nand 15 more"))
        self.assertEqual(post["text"].count("\n"), 11)
        self.assertEqual((post["blocks"][0]["text"]["text"], post["blocks"][0]["text"]["verbatim"]), (post["text"], True))

    def test_a_summary_after_some_were_sent_still_counts_every_row(self):
        slack, rows = FakeSlack(), [{**ORDER, "order_id": str(n)} for n in range(25)]
        self.good(self.write(slack, rows[3:4]))
        for _ in range(2):
            self.good(self.write(slack, rows))
        self.assertEqual([post["blocks"][0]["block_id"] for post in slack.posts], ["racky:row3:row3:1", "racky:row0:row24:24"])

    def test_a_summary_of_other_rows_does_not_count_for_these(self):
        """Na dúvida repete: uma linha pode aparecer duas vezes, nunca nenhuma."""
        rows = [{**ORDER, "order_id": str(n)} for n in range(4)]
        for some in (rows[1:], rows[:-1]):
            slack = FakeSlack()
            self.good(self.write(slack, rows, config={"per_minute": 2}))
            self.good(self.write(slack, some, config={"per_minute": 2}))
            self.assertEqual([post["text"].split("\n")[0] for post in slack.posts], ["*4 new rows*", "*3 new rows*"])
            self.assertNotIn("more", slack.posts[0]["text"])

    def test_no_more_than_the_limit_in_a_minute(self):
        slack = FakeSlack()
        self.good(self.write(slack, [{**ORDER, "order_id": str(n)} for n in range(2)], config={"per_minute": 3}))
        more = [{**ORDER, "order_id": str(n)} for n in range(10, 13)]
        waiting = self.write(slack, more, config={"per_minute": 3})
        self.assertEqual((waiting.error["kind"], waiting.error["after"], len(slack.posts)), ("retry", 61, 3))
        self.good(self.write(slack, more, config={"per_minute": 3}, now=NOW + 62))
        self.assertEqual(len(slack.posts), 5)
        self.good(self.write(FakeSlack(), [ORDER], config={"per_minute": -1}))

    def test_what_comes_in_a_row_cannot_call_the_channel(self):
        slack = FakeSlack()
        self.good(self.write(slack, [{**ORDER, "name": "<!channel> & <https://bad.example.com|you>", "order_id": "1|2> <!here>"}],
                             config={"link": "https://app.example.com/orders/{order_id}", "text": "*{name}*"}))
        self.assertEqual(slack.posts[0]["text"], "*&lt;!channel&gt; &amp; &lt;https://bad.example.com|you&gt;* "
                                                 "<https://app.example.com/orders/1%7C2%3E%20%3C!here%3E|Open>")
        self.good(self.write(slack, [{**ORDER, "name": {"note": "<!channel>"}}], ids=["json"], config={"text": "{name}"}))
        self.assertEqual(slack.posts[1]["text"], '{"note":"&lt;!channel&gt;"}')

    def test_a_link_from_the_row_is_used_only_when_it_is_an_address(self):
        slack = FakeSlack()
        rows = [{**ORDER, "page": "javascript:alert(1)"}, {**ORDER, "page": "https://shop.example.com/?a=1&b=2"}]
        self.good(self.write(slack, rows, ids=["row1", "row2"], config={"link": "{page}", "text": "{name}"}))
        self.assertEqual([post["text"] for post in slack.posts], ["Ana Souza", "Ana Souza <https://shop.example.com/?a=1&amp;b=2|Open>"])

    def test_deleted_rows_and_empty_texts(self):
        slack = FakeSlack()
        self.good(self.write(slack, [{**ORDER, "_deleted": True}]))
        self.assertEqual(slack.posts, [])
        self.good(self.write(slack, [{**ORDER, "name": None}], config={"text": "{name}"}))
        self.assertEqual(slack.posts[0]["text"], "(empty)")

    def test_long_texts_fit_in_a_message(self):
        slack, link = FakeSlack(), {"link": "https://app.example.com/orders/{order_id}", "text": "{name}"}
        rows = [{**ORDER, "order_id": str(n), "name": "&" * 5000} for n in range(30)]
        self.good(self.write(slack, rows[:1], config=link))
        self.good(self.write(slack, rows[1:], config=link))
        self.assertTrue(all(2500 < len(post["text"]) <= 3000 for post in slack.posts))
        self.assertEqual([post["text"].count("|Open>") for post in slack.posts], [1, 10])
        self.good(self.write(slack, [{**ORDER, "order_id": "x" * 3000}], ids=["long"], config=link))
        self.assertEqual(slack.posts[2]["text"], "Ana Souza")  # cortado ao meio, o endereço levaria a outro lugar

    def test_an_alert_can_use_it(self):
        """O motor só envia um aviso por um destino que acrescenta e tem `text`, e marca cada linha antes de falar com gente."""
        writes = self.connector().writes
        self.assertEqual((writes["how"], writes["once"]), (["append"], True))
        self.assertIn("text", [setting["name"] for setting in self.connector().settings])

    def test_prepare(self):
        self.good(self.ask(FakeSlack(), "prepare", config={"channel": "#Sales"}))
        self.assertEqual(self.ask(FakeSlack(), "prepare", config={"text": " "}).error["kind"], "stop")
        missing = self.ask(FakeSlack(), "prepare", config={"channel": "#secret"})
        self.assertEqual(missing.error["kind"], "stop")
        self.assertIn("/invite", missing.error["text"])

    def test_the_channel_can_be_a_link(self):
        slack = FakeSlack()
        for before, after in (("", ""), ("https://acme.slack.com/archives/", ""), ("https://app.slack.com/client/T0CACME00001/", "/files")):
            self.good(self.ask(slack, "fetch", config={"channel": before + CHANNEL + after}))
            self.assertEqual([seen.query.get("channel") for seen in self.seen], [CHANNEL])  # sem perguntar pelo nome

    def test_read_shows_what_was_sent(self):
        slack = FakeSlack([person(NOW - 60)])
        self.good(self.write(slack, [ORDER, {**ORDER, "order_id": "1043", "name": "Bruno Lima"}], config={"text": "{name}"}))
        rows = values.decode(self.good(self.ask(slack, "read", limit=1)).value)
        self.assertEqual([(row["rows"], row["text"]) for row in rows], [(1, "Bruno Lima")])
        self.assertEqual((rows[0]["sent_at"].year, float(self.seen[0].query["oldest"])), (2026, NOW - 7 * 86400))
        self.assertEqual(self.ask(slack, "count").error["kind"], "stop")  # o Slack não conta: a tela mostra quantas linhas nós gravamos

    # Recusas ---------------------------------------------------------------------------------------------------------------------
    def test_rate_limit(self):
        slack = FakeSlack()
        slack.fail = lambda name, seen: (429, {"ok": False, "error": "ratelimited"}, {"Retry-After": "90"})
        for do, job in (("fetch", {}), ("write", {"batch": values.encode([ORDER])})):
            got = self.ask(slack, do, **job)
            self.assertEqual((got.error["kind"], got.error["after"]), ("retry", 90))

    def test_what_slack_refuses(self):
        for error, kind, said in (("invalid_auth", "sign_in", "sign-in"), ("token_revoked", "sign_in", "sign-in"),
                                  ("internal_error", "retry", "internal_error"), ("not_in_channel", "stop", "/invite"),
                                  ("missing_scope", "stop", "channels:history"), ("is_archived", "stop", "is_archived"),
                                  (None, "stop", "no answer")):
            slack = FakeSlack()
            slack.fail = lambda name, seen, error=error: (200, {"ok": False, "error": error, "needed": "channels:history"})
            got = self.ask(slack, "fetch")
            self.assertEqual(got.error["kind"], kind, error)
            self.assertIn(said, got.error["text"])

    def test_the_account_has_a_name(self):
        self.assertEqual(self.good(self.ask(FakeSlack(), "test")).value, {"account": "Acme"})
        self.assertEqual(self.seen[0].headers["authorization"], "Bearer xoxb-test")


if __name__ == "__main__":
    unittest.main()
