"""Gmail contra uma caixa de mentira que responde nas formas da documentação da API. `EveryMailbox` é o que toda caixa faz igual."""

from __future__ import annotations

import base64
import datetime as dt
import email
import email.policy
import re
import unittest
from email.message import EmailMessage
from typing import Any

from tests.fake_imap import letter
from tests.helpers import FakeServer, Seen
from tests.library_case import Got, LibraryCase
from tests.test_library_imap import CSV, NOW, EveryMailbox

GONE = (404, {"error": {"code": 404, "message": "Requested entity was not found.", "status": "NOT_FOUND",
                        "errors": [{"message": "Requested entity was not found.", "domain": "global", "reason": "notFound"}]}})


class FakeGmail:
    """Cada mudança da caixa ganha um número no histórico. As listas vêm de 2 em 2, para as páginas serem de verdade."""

    def __init__(self) -> None:
        self.mails: dict[str, dict[str, Any]] = {}
        self.files: dict[str, bytes] = {}
        self.history: list[dict[str, Any]] = []
        self.number, self.forgotten = 5000, 0  # o número de agora, e até onde a Google já esqueceu
        self.labels = {"INBOX": "INBOX", "SPAM": "SPAM", "Label_7": "Suppliers", "Label_8": "Clients/Acme"}
        self.nested = False                    # um e-mail encaminhado vem aberto em partes, ou só com o `attachmentId`
        self.instead: dict[str, tuple] = {}    # caminho → a resposta que vai no lugar
        self.during: list[Any] = []            # o que acontece logo depois do próximo pedido

    def arrive(self, raw: bytes, at: str, labels: tuple[str, ...] = ("UNREAD", "INBOX")) -> str:
        id = f"19b4c2f0a1d3{len(self.mails):04x}"
        message = email.message_from_bytes(raw, policy=email.policy.default)
        self.mails[id] = {"id": id, "threadId": id, "labelIds": [*labels], "snippet": "", "historyId": str(self.number + 1),
                          "sizeEstimate": len(raw), "internalDate": str(int(dt.datetime.fromisoformat(at).timestamp() * 1000)),
                          "payload": self._part(message, "", id)}
        self._note(id, "messagesAdded")
        return id

    def label(self, id: str, label: str) -> None:
        self.mails[id]["labelIds"].append(label)
        self._note(id, "labelsAdded", labelIds=[label])

    def _note(self, id: str, what: str, **more: Any) -> None:
        self.number += 7  # os números sobem, com buracos
        message = {name: self.mails[id][name] for name in ("id", "threadId", "labelIds")}
        self.history.append({"id": str(self.number), "messages": [{"id": id, "threadId": id}], what: [{"message": message, **more}]})

    def _part(self, message: Any, number: str, id: str) -> dict[str, Any]:
        """O texto vai junto da resposta; um arquivo, só com o `attachmentId` dele."""
        name, kind = message.get_filename() or "", message.get_content_type()
        made = {"partId": number, "mimeType": kind, "filename": name,
                "headers": [{"name": key, "value": str(value)} for key, value in message.items()]}
        if message.is_multipart() and (kind != "message/rfc822" or self.nested):
            inside = [self._part(one, f"{number}.{at}".strip("."), id) for at, one in enumerate(message.get_payload())]
            return {**made, "body": {"size": 0}, "parts": inside}
        data = bytes(message.get_payload(0)) if message.is_multipart() else message.get_payload(decode=True) or b""
        if name or kind == "message/rfc822":
            self.files[file := f"ANGjdJ-{id}-{number}"] = data
            return {**made, "body": {"attachmentId": file, "size": len(data)}}
        return {**made, "body": {"size": len(data), "data": base64.urlsafe_b64encode(data).decode()}}

    def answer(self, seen: Seen) -> tuple:
        path = seen.path.removeprefix("/gmail/v1/users/me/")
        given = next((answer for place, answer in self.instead.items() if re.fullmatch(place, path)), None)
        given = given or self._answer(path.split("/"), seen.query)
        while self.during:
            self.during.pop()()
        return given

    def _answer(self, path: list[str], query: dict[str, str]) -> tuple:
        count = len(self.mails)
        if path == ["profile"]:
            return 200, {"emailAddress": "ana@example.com", "messagesTotal": count, "threadsTotal": count, "historyId": str(self.number)}
        if path == ["labels"]:
            return 200, {"labels": [{"id": id, "name": name, "type": "user" if "_" in id else "system"}
                                    for id, name in self.labels.items()]}
        if path == ["history"]:
            start, label = int(query["startHistoryId"]), query["labelId"]
            if start < self.forgotten:
                return GONE
            until = int(query.get("pageToken", "").partition(".")[2] or self.number)  # as páginas são de um momento só: o da primeira
            found = [one for one in self.history if start < int(one["id"]) <= until
                     and label in self.mails[one["messages"][0]["id"]]["labelIds"]]
            return self._page("history", found, query, until, historyId=str(self.number))
        if path == ["messages"]:
            return self._page("messages", [{"id": id, "threadId": id} for id in self._search(**query)], query, resultSizeEstimate=count)
        if path[1] not in self.mails:
            return GONE
        if len(path) == 2:
            message = self.mails[path[1]]
            if query["format"] == "metadata":  # "Returns only email message ID, labels, and email headers."
                asked = [one for one in (message["payload"] or {}).get("headers") or () if one.get("name") in ("From", "Subject")]
                message = {**{name: message[name] for name in ("id", "threadId", "labelIds")}, "payload": {"headers": asked}}
            return 200, message
        data = self.files[path[3]]
        return 200, {"attachmentId": path[3], "size": len(data), "data": base64.urlsafe_b64encode(data).decode()}

    def _page(self, name: str, found: list[Any], query: dict[str, str], until: int = 0, **more: Any) -> tuple:
        start = int(query.get("pageToken", "0").partition(".")[0])
        rest = {"nextPageToken": f"{start + 2}.{until}"} if len(found) > start + 2 else {}
        return 200, {**({name: found[start:start + 2]} if found else {}), **rest, **more}

    def _search(self, q: str, labelIds: str, includeSpamTrash: str, **_: str) -> list[str]:
        """Do mais novo ao mais velho, como a Google devolve."""
        after, before, senders = re.fullmatch(r"after:(\d+)(?: before:(\d+))?(?: \{(from:[^ {}]+(?: from:[^ {}]+)*)\})?", q).groups()
        self.asked = senders
        words = [one.removeprefix("from:") for one in (senders or "").split()]
        assert (includeSpamTrash == "true") == (labelIds in ("SPAM", "TRASH"))
        found = [id for id, one in self.mails.items() if labelIds in one["labelIds"]
                 and int(after) < int(one["internalDate"]) / 1000 < int(before or 1e10)
                 and (not words or any(word in str(one["payload"]["headers"]).lower() for word in words))]
        return found[::-1]


class GmailTests(EveryMailbox, LibraryCase):
    app = "gmail"

    def setUp(self) -> None:
        self.gmail = FakeGmail()
        self.server = self.enterContext(FakeServer(self.gmail.answer))
        self.enterContext(self.at({"gmail.googleapis.com": self.server}))

    def arrive(self, raw: bytes, at: str = "2026-12-23T12:05:00+00:00", **more: Any) -> str:
        return self.gmail.arrive(raw, at, **more)

    def forget(self) -> None:
        self.gmail.number += 7  # algo mudou em outra pasta: o número de agora vale, e os de antes não valem mais
        self.gmail.forgotten = self.gmail.number

    def ask(self, cursor: Any = None, now: int = NOW, do: str = "fetch", job: dict[str, Any] | None = None, **config: Any) -> Got:
        self.server.seen.clear()
        return self.call(do, config=config, cursor=cursor, now=now, **job or {})

    def files_read(self) -> int:
        return sum("/attachments/" in one.path for one in self.server.seen)

    def asked(self) -> list[str]:
        """Os pedidos da última visita: `history`, `messages metadata`, `messages full`, `messages` (um arquivo ou uma lista)."""
        return [f"{one.path.split('/')[5]} {one.query.get('format', '')}".strip() for one in self.server.seen]

    # O que é só do Gmail -----------------------------------------------------------------------------------------------------------
    def test_a_visit_with_nothing_new_is_one_request(self):
        cursor = self.started()
        self.gmail.arrive(letter(), "2026-12-23T12:05:00+00:00", labels=("SENT",))  # a caixa mudou, mas não esta pasta
        got = self.good(self.ask(cursor))
        self.assertEqual((self.asked(), got.cursor["history"]), (["history"], str(self.gmail.number)))

    def test_with_a_filter_only_the_header_comes_first(self):
        cursor = self.started()
        self.numbered(2)
        self.good(self.ask(cursor, subject="stock 2"))
        self.assertEqual(self.asked(), ["history", "messages metadata", "messages metadata", "messages full", "messages"])
        self.good(self.ask(cursor, has="stock 2"))
        self.assertEqual(self.asked(), ["history", "messages full", "messages full", "messages"])

    def test_the_sender_goes_in_the_search_never_narrower_than_the_filter(self):
        self.numbered(1)
        for sender, asked in (
                ("stock@supplier.example", "from:stock@supplier.example"), ("st*@supplier.example", "from:supplier.example"),
                ("a} OR {b@supplier.example", "from:supplier.example"), ("*@*.example", None), ("x@a} OR {b.example", None)):
            with self.subTest(sender):
                self.ask(None, now=NOW + 3600, start_from="1d", **{"from": [sender]})
                self.assertEqual(self.gmail.asked, asked)

    def test_a_label_brings_what_enters_it(self):
        old = self.arrive(letter(Subject="Contract"), at="2026-01-05T10:00:00+00:00")
        there = self.arrive(letter(Subject="Already there"), at="2026-01-06T10:00:00+00:00", labels=("Label_7",))
        cursor = self.started(folder="suppliers")
        self.arrive(letter(Subject="Not this one"))
        self.gmail.label(old, "Label_7")  # alguém pôs o marcador agora, num e-mail velho
        self.gmail.label(there, "STARRED")
        self.arrive(letter(Subject="Prices"), labels=("Label_7",))
        self.assertEqual(self.subjects(self.good(self.ask(cursor, folder="Suppliers"))), ["Contract", "Prices"])
        self.assertEqual(self.ask(folder="Clients").error["text"],
                         'There is no label "Clients" in this mailbox. It has: INBOX, SPAM, Suppliers, Clients/Acme.')

    def test_what_arrives_while_the_pages_are_read_is_not_lost(self):
        cursor = self.started()
        self.numbered(3)
        self.gmail.during.append(lambda: self.numbered(1, minute=3))  # logo depois da primeira página
        got = self.good(self.ask(cursor))
        rest = self.good(self.ask(got.cursor))
        self.assertEqual(self.subjects(got, rest), ["Stock 1", "Stock 2", "Stock 3", "Stock 4"])

    def test_our_clock_can_be_behind(self):
        self.numbered(2)  # para a Google são 12:02; para nós ainda é meio-dia
        for before, after in self.from_each_page(self.good(self.ask(None, start_from="1d"))):
            self.assertEqual(self.subjects(before, after), ["Stock 1", "Stock 2"])

    def test_a_position_lost_twice_does_not_start_all_over(self):
        cursor, later = self.started(), NOW + 9 * 86400
        self.numbered(3)
        self.forget()
        middle = self.good(self.ask(cursor, now=later)).pages[2]["cursor"]  # parou no fim da busca por data, e perdeu a posição de novo
        self.forget()
        self.assertEqual(self.subjects(self.good(self.ask({**middle, "recent": []}, now=later))), [])

    def test_two_emails_in_one_change(self):
        cursor = self.started()
        self.numbered(2)
        self.gmail.history[0]["messagesAdded"] += self.gmail.history.pop()["messagesAdded"]
        whole = self.good(self.ask(cursor))
        for before, after in self.from_each_page(whole):
            self.assertEqual(self.subjects(before, after), ["Stock 1", "Stock 2"])

    def test_an_email_deleted_on_the_way(self):
        cursor = self.started()
        self.numbered(3)
        self.gmail.instead = {f"messages/{list(self.gmail.mails)[0]}": GONE, f"messages/{list(self.gmail.mails)[1]}/attachments/.*": GONE}
        got = self.good(self.ask(cursor))
        self.assertEqual([(row["subject"], row["attachments"][0].get("problem")) for row in self.rows(got)],
                         [("Stock 2", "was deleted before Racky could read it."), ("Stock 3", None)])

    def test_a_forwarded_email_that_comes_open(self):
        self.gmail.nested = True
        self.test_a_sheet_inside_a_forwarded_email()

    def test_a_long_text_comes_apart(self):
        cursor = self.started()
        id = self.arrive(letter(text="A long text."))
        body = self.gmail.mails[id]["payload"]["body"]
        self.gmail.files["ANGjdJ-text"] = base64.urlsafe_b64decode(body.pop("data"))
        body["attachmentId"] = "ANGjdJ-text"
        self.assertEqual(self.rows(self.good(self.ask(cursor)))[0]["text"], "A long text.")

    def test_an_email_deleted_before_its_long_text(self):
        cursor = self.started()
        self.numbered(2)
        first = list(self.gmail.mails.values())[0]
        first["payload"]["parts"][0]["body"] = {"attachmentId": "ANGjdJ-text", "size": 9}
        self.gmail.instead = {f"messages/{first['id']}/attachments/ANGjdJ-text": GONE}
        self.assertEqual(self.subjects(self.good(self.ask(cursor))), ["Stock 2"])

    def test_the_sender_is_the_address_at_the_end(self):
        cursor = self.started()  # a Google dá o nome já decifrado: ele pode ter vírgula, e até o endereço de outra pessoa
        for value in ("Souza, José <jose@example.com>", "ceo@acme.example, <evil@example.com>", "stock@acme.example <stock@acme.example>"):
            headers = self.gmail.mails[self.arrive(letter())]["payload"]["headers"]
            next(one for one in headers if one["name"] == "From")["value"] = value
        self.assertEqual([(row["from_name"], row["from_email"]) for row in self.good(self.ask(cursor)).raw("emails")],
                         [("Souza, José", "jose@example.com"), ("ceo@acme.example,", "evil@example.com"),
                          ("stock@acme.example", "stock@acme.example")])
        [mail] = self.good(self.ask(cursor, **{"from": "*@acme.example"})).raw("emails")
        self.assertEqual(mail["from_email"], "stock@acme.example")

    def test_what_can_be_missing_is_missing(self):
        cursor, empty = self.started(), {"mimeType": None, "filename": None, "headers": None, "body": None, "parts": None}
        for payload in (None, {}, empty, {"headers": [{"name": "Subject"}, {"name": "From", "value": None}, {"value": "x"}, {}]},
                        {"mimeType": "multipart/mixed", "parts": [{}, empty, {"mimeType": "text/plain"}, {"mimeType": "message/rfc822"},
                                                                  {"mimeType": "text/csv", "body": {"size": None, "data": None}}]}):
            self.gmail.mails[self.arrive(letter())]["payload"] = payload
        rows = self.rows(self.good(self.ask(cursor)))
        self.assertEqual({(row["subject"], row["from_email"], row["text"]) for row in rows}, {(None, None, None)})
        self.assertEqual([[one["file"] for one in row["attachments"]] for row in rows], [[], [], [], [], ["forwarded.eml", "file.csv"]])
        self.assertEqual(len(self.good(self.ask(cursor, subject="x")).raw("emails")), 0)

    def test_letters_google_did_not_convert(self):
        cursor, texts = self.started(), {"iso-8859-1": "Olá, João", "windows-1251": "Привет", "shift_jis": "在庫", "iso-2022-jp": "在庫"}
        for charset, text in texts.items():
            mail = EmailMessage()
            mail.set_content(text, charset=charset)
            self.arrive(bytes(mail))
        self.assertEqual([row["text"] for row in self.rows(self.good(self.ask(cursor)))], [*texts.values()])

    def test_what_google_refuses(self):
        def no(reason: str) -> dict[str, Any]:
            return {"error": {"errors": [{"domain": "global", "reason": reason, "message": "No"}], "code": 403, "message": "No"}}
        cursor = self.started()
        for answer, kind, after, text in (
                ((429, no("rateLimitExceeded"), {"Retry-After": "90"}), "retry", 90, "429"),
                ((403, no("rateLimitExceeded")), "retry", 60, "slower"), ((403, no("userRateLimitExceeded")), "retry", 60, "slower"),
                ((403, no("dailyLimitExceeded")), "retry", 3600, "today"), ((401, no("authError")), "sign_in", None, "401"),
                ((403, no("insufficientPermissions")), "sign_in", None, "Sign in again"),
                ((403, no("domainPolicy")), "stop", None, "Google Workspace admin"),
                ((403, no("accessNotConfigured")), "stop", None, "Gmail API is off"),
                ((403, {"error": {"code": 403, "details": [{"reason": "SERVICE_DISABLED"}]}}), "stop", None, "Gmail API is off")):
            with self.subTest(text):
                self.gmail.instead = {"history": answer}
                got = self.ask(cursor)
                self.assertEqual((got.error["kind"], got.error["after"], len(self.server.seen)), (kind, after, 1))
                self.assertIn(text, got.error["text"])

    def test_a_limit_in_the_middle_keeps_what_already_came(self):
        for place in ("", "/attachments/.*"):  # no e-mail, ou só no arquivo dele
            with self.subTest(place):
                cursor = self.started()
                self.numbered(3)
                self.gmail.instead = {f"messages/{list(self.gmail.mails)[-1]}{place}": (429, {}, {"Retry-After": "120"})}
                got = self.ask(cursor)
                self.assertEqual((got.error["kind"], got.error["after"], self.subjects(got)), ("retry", 120, ["Stock 1", "Stock 2"]))
                self.gmail.instead = {}
                self.assertEqual(self.subjects(self.good(self.ask(got.cursor))), ["Stock 3"])

    def test_the_answers_in_the_documentation(self):
        self.gmail.instead = {place: (200, self.sample(f"{name}.json")) for place, name in {
            "profile": "profile", "labels": "labels", "history": "history", "messages/19b4c2f0a1d3e5b7": "message",
            "messages/19b4c2f0a1d3e5b7/attachments/ANGjdJ8xQ2mS4kV7tPz0bYw3nRc6LhEf": "attachment"}.items()}
        self.assertEqual(self.good(self.ask(do="test")).value, {"account": "ana@example.com"})
        got = self.good(self.ask(folder="Suppliers"))  # o e-mail chega entre a primeira pergunta e a segunda
        self.assertEqual((self.server.seen[2].query["startHistoryId"], got.cursor["history"]), ("9845120", "9845190"))
        self.gives_the_samples(got)


if __name__ == "__main__":
    unittest.main()
