"""Outlook contra uma conta de mentira que responde nas formas da documentação do Microsoft Graph.

`EveryMailbox` é o que toda caixa faz igual.
"""

from __future__ import annotations

import email
import email.policy
import re
import unittest
import urllib.parse
from collections.abc import Iterator
from typing import Any

from tests.fake_imap import letter
from tests.helpers import FakeServer, Seen
from tests.library_case import Got, LibraryCase
from tests.test_library_imap import CSV, NOW, EveryMailbox

URL = "https://graph.microsoft.com/v1.0/me"
MIME = email.policy.default


def no(code: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": "No.", "innerError": {"date": "2026-12-23T12:00:00", "request-id": "b2f1"}}}


def pieces(message: Any) -> Iterator[Any]:
    """As partes de um e-mail, sem entrar no que foi encaminhado como anexo."""
    if message.get_content_maintype() != "multipart":
        yield message
        return
    for one in message.iter_parts():
        yield from pieces(one)


class FakeOutlook:
    """Cada mudança de uma pasta entra numa fila, e o link diz até onde dela já se viu. As listas vêm de 2 em 2, com páginas de verdade."""

    def __init__(self) -> None:
        self.mails: dict[str, dict[str, Any]] = {}
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.folders = {"inbox": ("Inbox", ""), "AAMk+S1=": ("Suppliers", "inbox"), "AAMk+Y1=": ("2026", "AAMk+S1="),
                        "AAMk+T1=": ("Team", "")}
        self.links = 1                       # muda quando a Microsoft esquece os links que já deu
        self.gone = (410, no("syncStateNotFound"))
        self.instead: dict[str, tuple] = {}  # caminho → a resposta que vai no lugar
        self.during: list[Any] = []          # o que acontece logo depois de cada página da lista de e-mails, uma vez cada
        self.wrong: list[str] = []

    def arrive(self, raw: bytes, at: str, folder: str = "inbox") -> str:
        id = f"AAkALgAA{len(self.mails)}="
        message = email.message_from_bytes(raw, policy=MIME)
        shown = {"@odata.type": "#microsoft.graph.message", "@odata.etag": 'W/"CQAAABYA"', "id": id,
                 "subject": str(message["subject"] or ""), "receivedDateTime": at.replace("+00:00", "Z")}
        if message["from"]:
            sender = message["from"].addresses[0]
            shown["from"] = {"emailAddress": {"name": sender.display_name or sender.addr_spec, "address": sender.addr_spec}}
        body = message.get_body(("html", "plain"))
        text = {"contentType": "text", "content": body.get_content() if body else ""}
        if body and body.get_content_subtype() == "html":
            text["contentType"] = "html"
        files = [self._file(part, f"AAkFile{number}=") for number, part in enumerate(pieces(message))
                 if part.get_filename() or part.get_content_type() == "message/rfc822"]
        self.mails[id] = {"folder": folder, "shown": shown, "body": text, "files": files}
        self.events.append((folder, shown))
        return id

    def leave(self, id: str) -> None:
        """Apagado, ou levado para outra pasta."""
        gone = {"@odata.type": "#microsoft.graph.message", "id": id, "@removed": {"reason": "deleted"}}
        self.events.append((self.mails.pop(id)["folder"], gone))

    def _file(self, part: Any, id: str) -> tuple[dict[str, Any], bytes]:
        about = {"id": id, "name": part.get_filename(), "contentType": part.get_content_type(),
                 "isInline": part.get_content_disposition() == "inline"}
        if part.get_content_type() == "message/rfc822":
            data = bytes(part.get_payload(0))
            about |= {"@odata.type": "#microsoft.graph.itemAttachment", "name": part.get_payload(0)["subject"], "contentType": None}
        else:
            data = part.get_payload(decode=True)
            about |= {"@odata.type": "#microsoft.graph.fileAttachment"}
        return {**about, "size": len(data)}, data

    def answer(self, seen: Seen) -> tuple:
        if seen.headers.get("prefer") != 'IdType="ImmutableId"':
            self.wrong.append(seen.path)
        path = seen.path.removeprefix("/v1.0/me").strip("/")
        given = next((answer for place, answer in self.instead.items() if re.fullmatch(place, path)), None)
        return given or self._answer(path.split("/"), seen.query)

    def _answer(self, path: list[str], query: dict[str, str]) -> tuple:
        if path == [""]:
            return 200, {"mail": None, "userPrincipalName": "ana@example.com"}
        if path[0] == "mailFolders":
            inside = path[1] if len(path) > 1 else ""
            if len(path) == 2:
                return 200, {"id": inside, "displayName": self.folders[inside][0]}
            if path[-1] == "delta":
                return self._delta(inside, query)
            if path[-1] == "messages":
                return self._list(inside, query)
            found = [{"id": id, "displayName": name} for id, (name, parent) in self.folders.items() if parent == inside]
            return self._page("/".join(path), found, query)
        mail = self.mails.get(path[1])
        if mail is None:
            return 404, no("ErrorItemNotFound")
        if len(path) == 2:
            return 200, {"id": path[1], "body": mail["body"]}
        if len(path) == 3:
            return self._page("/".join(path), [about for about, _ in mail["files"]], query)
        return 200, next(data for about, data in mail["files"] if about["id"] == path[3])

    def _page(self, path: str, found: list[Any], query: dict[str, str]) -> tuple:
        start = int(query.get("$skip") or 0)
        again = urllib.parse.urlencode({**query, "$skip": start + 2})
        rest = {"@odata.nextLink": f"{URL}/{urllib.parse.quote(path)}?{again}"} if len(found) > start + 2 else {}
        return 200, {"value": found[start:start + 2], **rest}

    def _list(self, folder: str, query: dict[str, str]) -> tuple:
        """As páginas são contadas por posição (`$skip`), como a documentação diz: quem sai da pasta puxa os outros para trás."""
        assert query["$orderby"].split()[0] == "receivedDateTime"
        side, when = re.fullmatch(r"receivedDateTime (ge|lt) (\S+Z)", query.get("$filter", "receivedDateTime ge 0000Z")).groups()
        inside = [one["shown"] for one in self.mails.values() if one["folder"] == folder]
        found = [one for one in inside if (one["receivedDateTime"] >= when) == (side == "ge")]
        found.sort(key=lambda one: one["receivedDateTime"], reverse=query["$orderby"].endswith(" desc"))
        page = self._page(f"mailFolders/{folder}/messages", found[:1] if query["$top"] == "1" else found, query)
        if query["$top"] != "1" and self.during:
            self.during.pop(0)()
        return page

    def _delta(self, folder: str, query: dict[str, str]) -> tuple:
        """O link guarda (qual geração, a data do filtro, até onde da fila). O filtro só vale para o que é novo, como a Microsoft avisa."""
        token = query.get("$skiptoken") or query.get("$deltatoken")
        if token:
            links, after, start = token.split("_")
        else:
            assert (query["changeType"], query["$select"]) == ("created", "id,subject,from,receivedDateTime")
            links, after, start = self.links, re.fullmatch(r"receivedDateTime gt (\S+Z)", query["$filter"])[1], 0
        if int(links) != self.links:
            return self.gone
        found, at = [], int(start)
        while at < len(self.events) and len(found) < 2:
            place, one = self.events[at]
            if place == folder and (one.get("receivedDateTime", "") > after or (token and ("@removed" in one or "isRead" in one))):
                found.append(one)
            at += 1
        name = ("@odata.nextLink", "$skiptoken") if at < len(self.events) else ("@odata.deltaLink", "$deltatoken")
        link = f"{URL}/mailFolders/{urllib.parse.quote(folder)}/messages/delta?{name[1]}={self.links}_{after}_{at}"
        return 200, {"@odata.context": f"{URL}/$metadata#Collection(message)", name[0]: link, "value": found}


class OutlookTests(EveryMailbox, LibraryCase):
    app = "outlook"

    def setUp(self) -> None:
        self.outlook = FakeOutlook()
        self.server = self.enterContext(FakeServer(self.outlook.answer))
        self.enterContext(self.at({"graph.microsoft.com": self.server}))

    def tearDown(self) -> None:
        self.assertEqual(self.outlook.wrong, [])  # sem o cabeçalho em todo pedido, o mesmo e-mail teria dois ids

    def arrive(self, raw: bytes, at: str = "2026-12-23T12:05:00+00:00", **more: Any) -> str:
        return self.outlook.arrive(raw, at, **more)

    def forget(self) -> None:
        self.outlook.links += 1

    def ask(self, cursor: Any = None, now: int = NOW, do: str = "fetch", job: dict[str, Any] | None = None, **config: Any) -> Got:
        self.server.seen.clear()
        return self.call(do, config=config, cursor=cursor, now=now, **job or {})

    def files_read(self) -> int:
        return sum("/attachments/" in one.path for one in self.server.seen)

    # O que é só do Outlook ---------------------------------------------------------------------------------------------------------
    def test_a_visit_with_nothing_new_is_one_request(self):
        cursor = self.started()
        self.good(self.ask(cursor))
        self.assertEqual([one.path for one in self.server.seen], ["/v1.0/me/mailFolders/inbox/messages/delta"])

    def test_our_clock_can_be_wrong(self):
        for hours in (-2, 2):
            with self.subTest(hours):
                cursor = self.good(self.ask(None, now=NOW + hours * 3600)).cursor
                self.numbered(1, minute=30 + hours)
                self.assertEqual(self.subjects(self.good(self.ask(cursor, now=NOW + hours * 3600))), [f"Stock {31 + hours}"])

    def test_another_folder(self):
        for asked, folder in (("suppliers", "AAMk+S1="), ("Inbox/Suppliers/2026", "AAMk+Y1="), ("Team", "AAMk+T1="), ("Inbox", "inbox")):
            with self.subTest(asked):
                cursor = self.started(folder=asked)
                self.arrive(letter(Subject=asked), at="2026-12-23T12:59:00+00:00", folder=folder)
                self.assertEqual(self.subjects(self.good(self.ask(cursor, folder=asked))), [asked])
        self.good(self.ask(folder="Junk Email"))
        self.assertIn("/v1.0/me/mailFolders/junkemail/messages/delta", [one.path for one in self.server.seen])
        for asked, has in (("Clients", "Suppliers, Inbox, Team"), ("Inbox/Clients", "Suppliers"), ("Inbox/Suppliers/2026/Clients", "none")):
            self.assertEqual(self.ask(folder=asked).error["text"], f'There is no folder "Clients" in this mailbox. It has: {has}.')

    def test_what_microsoft_shows_without_being_asked(self):
        old = self.arrive(letter(Subject="Old"), at="2026-12-20T10:00:00+00:00")
        cursor = self.started()
        self.outlook.events += [("inbox", {"@odata.type": "#microsoft.graph.message", "id": "AAkGone=", "@removed": {"reason": "deleted"}}),
                                ("inbox", {**self.outlook.mails[old]["shown"], "isRead": True})]  # alguém leu o velho
        self.numbered(1)
        self.assertEqual(self.subjects(self.good(self.ask(cursor))), ["Stock 1"])

    def test_a_link_near_its_limit_gives_place_to_another(self):
        cursor = self.started()
        self.numbered(3)
        got = self.good(self.ask({**cursor, "seen": 3999}, now=NOW + 3600))
        self.assertEqual((self.subjects(got), got.cursor["seen"]), (["Stock 1", "Stock 2", "Stock 3"], 0))
        self.assertNotEqual(got.cursor["after"], cursor["after"])
        self.numbered(1, minute=3)
        self.assertEqual(self.subjects(self.good(self.ask(got.cursor))), ["Stock 4"])

    def test_every_way_microsoft_says_the_link_is_old(self):
        nested = {"error": {"code": "badRequest", "innerError": {"code": "syncStateNotFound"}}}
        for gone in ((410, ""), (404, no("SyncStateNotFound")), (400, nested)):
            with self.subTest(gone[0]):
                self.outlook.gone = gone
                cursor = self.good(self.ask()).cursor
                self.forget()
                self.assertEqual(self.good(self.ask(cursor)).raw("emails"), [])

    def test_what_leaves_the_folder_does_not_hide_the_next_one(self):
        for gone in (0, 1, 2):
            with self.subTest(gone):
                self.outlook.__init__()
                self.numbered(6)
                self.outlook.during = [lambda: self.outlook.leave(list(self.outlook.mails)[gone])]  # logo depois da primeira página
                wanted = [f"Stock {number}" for number in range(1, 7) if number != gone + 1]
                self.assertEqual(self.subjects(self.good(self.ask(None, start_from="1d"))), wanted)

    def test_many_emails_in_the_same_second(self):
        for number in range(1, 8):
            self.arrive(letter(Subject=f"Stock {number}"), at="2026-12-23T11:00:00+00:00")
        self.numbered(1, minute=7)
        whole, wanted = self.good(self.ask(None, start_from="1d")), [f"Stock {number}" for number in range(1, 9)]
        self.assertEqual(self.subjects(whole), wanted)
        for before, after in self.from_each_page(whole):
            self.assertEqual(self.subjects(before, after), wanted)

    def test_a_position_lost_twice_does_not_start_all_over(self):
        cursor, later = self.started(), NOW + 9 * 86400
        self.numbered(3)
        self.forget()
        middle = self.good(self.ask(cursor, now=later)).pages[2]["cursor"]  # parou no fim da busca por data, e perdeu a posição de novo
        self.forget()
        self.assertEqual(self.subjects(self.good(self.ask({**middle, "recent": []}, now=later))), ["Stock 3"])

    def test_an_email_from_the_future_does_not_hide_the_new_ones(self):
        self.arrive(letter(Subject="Imported"), at="2036-01-01T00:00:00+00:00")  # uma caixa que mudou de lugar traz datas erradas
        self.arrive(letter(Subject="Old"), at="2026-12-23T11:00:00+00:00")
        cursor = self.started()
        self.numbered(1)
        self.assertEqual(self.subjects(self.good(self.ask(cursor))), ["Stock 1"])

    def test_files_that_are_not_files(self):
        cursor = self.started()
        id = self.arrive(letter(("stock.csv", CSV)))
        for kind, name, type, loose in (("reference", "stock.xlsx", None, False), ("file", "logo.png", "image/png", True)):
            self.outlook.mails[id]["files"].append(({"@odata.type": f"#microsoft.graph.{kind}Attachment", "id": f"AAk{kind}=", "name": name,
                                                     "contentType": type, "size": 382, "isInline": loose}, b""))
        got = self.good(self.ask(cursor))
        self.assertEqual(self.rows(got)[0]["attachments"], [
            {"file": "stock.csv", "size": len(CSV), "rows": 2},
            {"file": "stock.xlsx", "size": None, "rows": 0, "problem": "is a link to a file in the cloud, not a file."}])

    def test_what_can_be_missing_is_missing(self):
        cursor = self.started()
        for shown, body in (({"subject": None, "from": None}, None), ({"from": {}}, {}),
                            ({"from": {"emailAddress": None}}, {"content": None}),
                            ({"from": {"emailAddress": {"name": None, "address": None}}}, {"contentType": "text", "content": None})):
            mail = self.outlook.mails[self.arrive(letter(Subject=None))]
            mail["shown"].update(shown)
            mail.update(body=body, files=[({"id": "AAk=", "name": None, "contentType": None, "size": None, "isInline": None}, b"")])
        rows = self.rows(self.good(self.ask(cursor)))
        self.assertEqual([(row["subject"], row["from_email"], row["text"], row["attachments"]) for row in rows],
                         [(None, None, None, [{"file": "file", "size": 0}])] * 4)

    def test_an_email_deleted_on_the_way(self):
        cursor = self.started()
        self.numbered(3)
        gone = (404, no("ErrorItemNotFound"))
        self.outlook.instead = {"messages/AAkALgAA0=": gone, "messages/AAkALgAA1=/attachments/.*": gone}
        got = self.good(self.ask(cursor))
        self.assertEqual([(row["subject"], row["attachments"][0].get("problem")) for row in self.rows(got)],
                         [("Stock 2", "was deleted before Racky could read it."), ("Stock 3", None)])

    def test_what_microsoft_refuses(self):
        cursor = self.started()
        for answer, kind, after, text in (
                ((429, no("TooManyRequests"), {"Retry-After": "120"}), "retry", 120, "429"),
                ((503, no("serviceNotAvailable"), {"Retry-After": "300"}), "retry", 300, "503"),
                ((401, no("InvalidAuthenticationToken")), "sign_in", None, "401"),
                ((403, no("ErrorAccessDenied")), "sign_in", None, "administrator")):
            with self.subTest(text):
                self.outlook.instead = {".*delta": answer}
                got = self.ask(cursor)
                self.assertEqual((got.error["kind"], got.error["after"], len(self.server.seen)), (kind, after, 1))
                self.assertIn(text, got.error["text"])

    def test_a_limit_in_the_middle_keeps_what_already_came(self):
        slow = (429, no("TooManyRequests"), {"Retry-After": "120"})
        for minute, place in enumerate(("", "/attachments", "/attachments/.*/.value")):  # no e-mail, na lista de arquivos ou num arquivo
            with self.subTest(place):
                cursor = self.good(self.ask()).cursor
                self.numbered(2, minute=2 * minute)
                self.outlook.instead = {f"messages/{list(self.outlook.mails)[-1]}{place}": slow}
                got = self.ask(cursor)
                self.assertEqual((got.error["kind"], got.error["after"], self.subjects(got)), ("retry", 120, [f"Stock {2 * minute + 1}"]))
                self.outlook.instead = {}
                self.assertEqual(self.subjects(self.good(self.ask(got.cursor))), [f"Stock {2 * minute + 2}"])

    def test_the_answers_in_the_documentation(self):
        cursor, page = self.started(), self.sample("delta.json")
        mail = f"messages/{page['value'][0]['id']}"
        self.outlook.instead = {".*delta": (200, page), mail: (200, self.sample("message.json")),
                                f"{mail}/attachments": (200, self.sample("files.json")),
                                f"{mail}/attachments/.*/.value": (200, (self.folder / "samples/stock.csv").read_bytes())}
        got = self.good(self.ask(cursor))
        self.assertEqual(got.cursor["link"], page["@odata.deltaLink"])
        self.gives_the_samples(got)


if __name__ == "__main__":
    unittest.main()
