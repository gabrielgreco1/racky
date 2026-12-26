"""O conector MCP contra o servidor de mentira dos testes do cliente, que segue a especificação nas duas épocas. Os dados têm a forma da
ferramenta `list_issues` do servidor oficial do GitHub."""

import json

from racky.connect import auth
from racky.engine import worker
from tests.helpers import FakeServer
from tests.library_case import LibraryCase
from tests.test_mcp import Remote

HOST = "mcp.example.com"
FIELDS = {"number": {"type": "id"}, "title": {"type": "text", "needed": True}, "author": {"from": "user.login", "type": "text"},
          "comments": {"type": "integer"}, "updated_at": {"type": "time"}}
CONFIG = {"host": HOST, "tool": "list_issues", "arguments": {"owner": "acme", "repo": "shop", "perPage": 2}, "list": "issues",
          "page_param": "after", "page_at": "pageInfo.endCursor", "more_at": "pageInfo.hasNextPage", "key": "number", "fields": FIELDS}


class McpTests(LibraryCase):
    app = "mcp"

    def setUp(self) -> None:
        self.asked: list[dict] = []
        self.issues = [{"number": number, "title": f"Issue {number}", "user": {"login": "ana-souza"}, "comments": 0,
                        "updated_at": "2026-12-23T11:58:40Z"} for number in (45, 44, 43, 42, 41)]
        self.talk(Remote())
        self.server = self.enterContext(FakeServer(lambda seen: self.remote.answer(seen)))
        self.enterContext(self.at({HOST: self.server}))

    def talk(self, remote: Remote) -> None:
        self.remote = remote
        remote.tools, remote.does = self.sample("tools-list.json")["tools"], self.page

    def silent(self, **more) -> None:
        """A ferramenta não descreve nada: nem os argumentos, nem se só lê. Quem escolheu foi a pessoa."""
        self.remote.tools = [{"name": "list_issues", "inputSchema": {"type": "object", **more}}]

    def paged(self, name: str, pages: dict) -> None:
        """`pages`: o que veio no argumento `name` → (linhas, onde está a próxima, há mais?)."""
        self.remote.does = lambda params: self.said(dict(zip(("issues", "next", "more"), pages[params["arguments"].get(name)])))

    def page(self, params: dict) -> dict:
        """Uma página de `issues`, do jeito que o GitHub responde."""
        asked = params["arguments"]
        self.asked.append(asked)
        start = int(asked.get("after", "c0")[1:])
        some, end = self.issues[start:start + asked["perPage"]], start + asked["perPage"]
        return self.said({"issues": some, "totalCount": len(self.issues), "pageInfo": {
            "hasNextPage": end < len(self.issues), "hasPreviousPage": start > 0, **({"endCursor": f"c{end}"} if some else {})}})

    def said(self, data, *, structured: bool = True) -> dict:
        return {"content": [{"type": "text", "text": json.dumps(data)}], **({"structuredContent": data} if structured else {})}

    def answers(self, result: dict) -> None:
        self.remote.does = lambda params: self.asked.append(params["arguments"]) or result

    def read(self, *, access: dict | None = None, cursor=None, run: int | None = None, deadline: float = 4e9, **config):
        return self.call("fetch", config={**CONFIG, **config}, access=access, cursor=cursor, run=run, deadline=deadline)

    def numbers(self, got) -> list[str]:
        return [row["number"] for row in self.good(got).raw("rows")]

    def stopped(self, got, *parts: str) -> None:
        self.assertEqual((got.error or {}).get("kind"), "stop", got.error)
        for part in parts:
            self.assertIn(part, got.error["text"])

    # As páginas ------------------------------------------------------------------------------------------------------------------
    def test_every_page_and_the_cursor_between_them(self) -> None:
        got = self.good(self.read())
        self.assertEqual([page["cursor"] for page in got.pages], ["c2", "c4", None])
        self.assertEqual(got.raw("rows")[0], {"number": "45", "title": "Issue 45", "author": "ana-souza", "comments": 0,
                                              "updated_at": "2026-12-23T11:58:40Z"})
        self.assertEqual(self.numbers(got), ["45", "44", "43", "42", "41"])
        self.assertEqual(self.asked, [{**CONFIG["arguments"], **page} for page in ({}, {"after": "c2"}, {"after": "c4"})])

    def test_a_stop_in_the_middle_goes_on_from_there(self) -> None:
        got = self.good(self.read(deadline=0))
        self.assertEqual((self.numbers(got), got.cursor), (["45", "44"], "c2"))
        self.assertEqual(self.numbers(self.read(cursor=got.cursor)), ["43", "42", "41"])

    def test_a_page_the_server_forgot_starts_again(self) -> None:
        def forgets(params: dict) -> dict:
            if params["arguments"].get("after") == "old":
                return {"isError": True, "content": [{"type": "text", "text": "Cursor expired"}]}
            return self.page(params)
        self.remote.does = forgets
        self.assertEqual(self.numbers(self.read(cursor="old")), ["45", "44", "43", "42", "41"])
        self.assertEqual(self.numbers(self.read(cursor="c2", page_param="")), ["45", "44"])  # quem tirou as páginas de `config`
        self.assertEqual(self.asked[-1], CONFIG["arguments"])

    def test_pages_that_are_counted(self) -> None:
        def numbered(params: dict) -> dict:
            self.asked.append(params["arguments"])
            start = (params["arguments"].get("page", 1) - 1) * 2
            return self.said(self.issues[start:start + 2])
        self.silent()
        self.remote.does = numbered
        counted = {"list": "", "page_param": "page", "page_at": "", "more_at": ""}
        got = self.read(**counted)
        self.assertEqual((self.numbers(got), [page["cursor"] for page in got.pages]), (["45", "44", "43", "42", "41"], [2, 3, 4, None]))
        self.assertEqual([asked.get("page") for asked in self.asked], [None, 2, 3, 4])
        self.assertEqual([page["cursor"] for page in self.good(self.read(cursor=2, **counted)).pages], [3, 4, None])

    def test_the_same_page_again_and_again(self) -> None:
        self.silent()
        self.answers(self.said(self.issues[:2]))
        self.assertEqual(len(self.good(self.read(list="", page_param="page", page_at="", more_at="")).pages), 2)
        self.answers(self.said({"issues": self.issues[:2], "next": "b"}))
        got = self.read(page_at="next", more_at="", page_param="cursr")
        self.stopped(got, "same page twice", '"page_param"')
        self.assertEqual(len(got.pages), 1)

    def test_an_empty_page_in_the_middle_is_not_the_end(self) -> None:
        for first, second, more in (("a", "b", False), (1, 2, True)):
            self.paged("after", {None: ([], first, more), first: ([], second, more), second: (self.issues[:1], None, False)})
            with self.subTest(first):
                self.assertEqual(self.numbers(self.read(page_at="next", more_at="more" if more else "")), ["45"])

    def test_the_ways_a_list_ends(self) -> None:
        some = self.issues[:1]
        for pages in ({None: (some, None)}, {None: (some, "")}, {None: (some, "a"), "a": ([], "a")}, {None: (some, "a"), "a": ([], None)}):
            self.paged("after", pages)
            with self.subTest(pages):
                got = self.read(page_at="next", more_at="")
                self.assertEqual((self.numbers(got), len(got.pages), got.cursor), (["45"], len(pages), None))

    def test_a_place_that_is_a_number_ends_in_an_empty_page(self) -> None:
        self.silent()
        for step in (0, 2):  # no fim o número fica igual, ou continua crescendo
            self.remote.does = lambda params: self.said({"results": self.issues[(at := params["arguments"].get("offset", 0)):at + 2],
                                                         "offset": at + (2 if at < 6 else step)})
            with self.subTest(step):
                self.assertEqual(len(self.numbers(self.read(list="results", page_param="offset", page_at="offset", more_at=""))), 5)

    def test_a_wrong_name_never_passes_as_one_page_only(self) -> None:
        self.stopped(self.read(page_at="pageInfo.next"), "there is more", '"pageInfo.next"')
        self.stopped(self.read(page_param="afer"), '"list_issues" does not take "afer". It takes: after, owner, perPage, repo, since.')
        self.stopped(self.read(arguments={"owner": "acme", "rep": "shop"}), 'does not take "rep"')
        self.assertEqual(len(self.numbers(self.read(more_at="pageInfo.more"))), 5)

    # As linhas -------------------------------------------------------------------------------------------------------------------
    def test_the_sample_answer(self) -> None:
        self.answers(self.sample("tools-call.json"))
        rows = self.good(self.read(page_param="")).raw("rows")
        self.assertEqual([row["title"] for row in rows], ["Checkout does not load on Safari", "Add Pix to the payment page"])
        self.assertNotIn("comments", rows[1])
        self.assertEqual(self.good(self.read(page_param="", fields={})).raw("rows"), self.sample("rows.json"))

    def test_nothing_new_is_an_empty_page(self) -> None:
        empty = {"pageInfo": {"hasNextPage": False}}
        for result in (self.said({"issues": [], **empty}), self.said({"issues": None, **empty}), self.said([]),
                       self.said(None, structured=False), {"content": []}, {}):
            with self.subTest(result):
                self.answers(result)
                got = self.good(self.read())
                self.assertEqual((got.raw("rows"), got.cursor, len(got.pages)), ([], None, 1))

    def test_an_item_without_a_needed_field_waits_and_the_others_go_on(self) -> None:
        self.issues[1].pop("title")
        self.issues[2]["number"] = None
        got = self.read()
        self.assertEqual([row["number"] for row in got.raw("rows")], ["45", "42", "41"])
        self.stopped(got, 'Item 44 was left out: "title" is missing. In all, 2 items were left out.')
        self.assertIsNone(got.cursor)
        run = self.good(self.read(run=7))  # numa corrida, parar deixaria os bons sem chegar ao destino
        self.assertEqual((len(run.raw("rows")), [line for line in run.log if "Item 44" in line] != []), (3, True))
        self.issues = [{"title": "No number"}]
        error = self.read(run=7).error
        self.assertEqual((error["kind"], error["text"]), ("stop", 'One item was left out: "number" is missing.'))

    def test_a_problem_does_not_hold_the_pages_that_are_left(self) -> None:
        self.issues[0].pop("title")
        got = self.good(self.read(deadline=0))
        self.assertEqual((self.numbers(got), got.cursor), (["44"], "c2"))
        self.assertIn('Item 45 was left out: "title" is missing.', got.log)

    def test_a_strange_value_that_can_be_missing_only_stays_out(self) -> None:
        for issue in self.issues[:3]:
            issue["updated_at"] = "yesterday"
        got = self.good(self.read())
        self.assertEqual(["updated_at" in row for row in got.raw("rows")], [False, False, False, True, True])
        self.assertEqual(len([line for line in got.log if '"updated_at" was left out of some rows' in line]), 1)
        self.stopped(self.read(fields={**FIELDS, "updated_at": {"type": "time", "needed": True}}), '"updated_at" could not be read')

    def test_the_ways_a_server_sends_rows(self) -> None:
        rows = self.issues[:3]
        each = {"content": [{"type": "text", "text": json.dumps(row, indent=2)} for row in rows]}  # o SDK de Python, sem estrutura
        for result, path in ((self.said(rows, structured=False), ""), (each, ""), (self.said({"result": rows}), "result"),
                             (self.said({"data": {"orders": rows}}, structured=False), "data.orders")):
            with self.subTest(path):
                self.answers(result)
                self.assertEqual(self.numbers(self.read(list=path, page_param="")), ["45", "44", "43"])

    def test_one_object_is_one_row(self) -> None:
        plain = {"list": "", "page_param": "", "fields": {}, "key": ""}
        self.answers(self.said({**self.issues[0], "labels": ["bug"]}))
        self.assertEqual(self.numbers(self.read(list="", page_param="")), ["45"])
        self.stopped(self.read(**plain), 'Say in "list"', "labels")
        self.answers(self.said({"count": 3}))
        self.assertEqual(self.good(self.read(**plain)).raw("rows"), [{"count": 3}])
        self.answers(self.said({"issue": {"number": 45, "labels": ["bug"]}}))
        self.assertEqual(self.good(self.read(**{**plain, "list": "issue"})).raw("rows"), [{"number": 45, "labels": ["bug"]}])
        self.answers(self.said(["bug", "checkout"]))
        self.assertEqual(self.good(self.read(**plain)).raw("rows"), [{"value": "bug"}, {"value": "checkout"}])

    def test_an_answer_that_is_not_what_was_said(self) -> None:
        self.answers({"content": [{"type": "text", "text": "I found\n two issues."}]})
        self.stopped(self.read(), '"list_issues" answered with text, not with data: I found two issues.')
        words, image = {"type": "text", "text": "Here it is"}, {"type": "image", "data": "AA==", "mimeType": "image/png"}
        for content in ([words, image], [image, words], [7, words]):
            self.answers({"content": content})
            self.stopped(self.read(), "answered with text, not with data: Here it is")
        self.answers(self.said({"error": "Not found"}))
        self.stopped(self.read(), 'There is no "issues" in the answer', "Not found")
        for path, body in (("issues", self.issues), ("data.orders", {"issues": []}), ("data.orders", {"data": {"issues": []}})):
            self.answers(self.said(body))
            self.stopped(self.read(list=path), f'There is no "{path}" in the answer')
        self.answers(self.said({"data": {"orders": None}}))
        self.assertEqual(self.good(self.read(list="data.orders", more_at="")).raw("rows"), [])

    def test_learn(self) -> None:
        found = worker._module(str(self.folder), "connector.py").learn(self.sample("rows.json"))
        self.assertEqual((found["key"], len(found["unclear"])), ([], 1))  # não adivinha que é `number`: pergunta
        self.assertEqual({name: found["fields"][name]["type"] for name in ("title", "user_login", "updated_at", "labels")},
                         {"title": "text", "user_login": "text", "updated_at": "time", "labels": "json"})
        self.answers(self.sample("tools-call.json"))
        self.assertEqual(len(self.good(self.read(page_param="", fields=found["fields"])).raw("rows")), 2)

    def test_the_map_is_checked_before_anything_is_asked(self) -> None:
        for fields, part in (({"Issue": {"type": "id"}}, '"Issue"'), ({"number": "id"}, '"number"'),
                             ({"number": {"type": "code"}}, "number.type"), ({"title": {"type": "text"}}, '"key" has "number"')):
            with self.subTest(part):
                self.stopped(self.read(fields=fields), part)
        self.stopped(self.read(key="number, repo"), '"key" has "repo"')
        self.assertEqual(self.server.seen, [])

    # O servidor ------------------------------------------------------------------------------------------------------------------
    def test_the_older_servers_too(self) -> None:
        for remote in (Remote("2025-06-18"), Remote("2025-03-26", sessions=False), Remote("2025-11-25", stream=True), Remote(stream=True)):
            with self.subTest(remote.speaks):
                self.talk(remote)
                self.assertEqual(self.numbers(self.read()), ["45", "44", "43", "42", "41"])
                self.assertEqual([one for one in remote.open if one], [])  # a sessão foi fechada

    def test_a_busy_server_and_one_that_is_down(self) -> None:
        for answer, after in (((429, "", {"retry-after": "120"}), 120), ((503, "", {"retry-after": "90"}), 90)):
            for method in ("server/discover", "tools/list", "tools/call"):
                with self.subTest(answer=answer, method=method):
                    self.remote.first = {method: [answer]}
                    error = self.read().error
                    self.assertEqual((error["kind"], error["after"]), ("retry", after))
        self.assertEqual(self.asked, [])

    def test_the_sign_in_goes_only_to_its_own_server(self) -> None:
        connection = auth.typed("key", "mcp", {"access_token": "secret", "url": f"https://{HOST}/mcp", "host": HOST}, 1798027200)
        access = auth.access(self.connector(), connection, None)
        self.assertEqual(len(self.numbers(self.read(access=access, host="other.example.com", path="/other"))), 5)
        self.assertEqual({seen.headers["authorization"] for seen in self.server.seen}, {"Bearer secret"})
        self.assertEqual({seen.path for seen in self.server.seen}, {"/mcp"})
        self.assertNotIn("secret", json.dumps(self.read(access=access, tool="no").error))

    def test_a_server_without_a_sign_in(self) -> None:
        open = auth.access(self.connector(), auth.typed("key", "mcp", {"url": f"https://{HOST}/mcp", "host": HOST}, 1798027200), None)
        for access, config in ((None, {}), (open, {"host": ""})):
            self.assertEqual(len(self.numbers(self.read(access=access, **config))), 5)
        self.assertEqual({"authorization" in seen.headers for seen in self.server.seen}, {False})
        self.stopped(self.read(host=""), '"host"')
        self.stopped(self.read(path="/mcp/readonly"), "does not answer like an MCP server")
        self.assertEqual(self.server.seen[-1].path, "/mcp/readonly")

    def test_a_refused_sign_in(self) -> None:
        scope = 'Bearer error="insufficient_scope", scope="issues:read"'
        for answer, kind, text in (((401, ""), "sign_in", "401"), ((403, "", {"www-authenticate": scope}), "sign_in", "issues:read"),
                                   ((403, "Not for you"), "stop", f"{HOST} does not allow this.")):
            for method in ("server/discover", "tools/call"):
                with self.subTest(answer=answer, method=method):
                    self.remote.first = {method: [answer]}
                    error = self.read().error
                    self.assertEqual(error["kind"], kind)
                    self.assertIn(text, error["text"])

    # A ferramenta ----------------------------------------------------------------------------------------------------------------
    def test_a_tool_that_fails_says_why(self) -> None:
        self.answers({"isError": True, "content": [{"type": "text", "text": "Repository acme/shop was not found"}]})
        self.stopped(self.read(), "Repository acme/shop was not found")
        self.stopped(self.read(cursor="c2"), "Repository acme/shop was not found")

    def test_a_tool_that_is_not_there_or_that_writes(self) -> None:
        self.remote.tools.append({"name": "broken", "inputSchema": None})
        self.stopped(self.read(tool="list_isues"), '"list_isues": this server does not have it. The tools are: issue_write, list_issues.')
        self.stopped(self.read(tool="broken"), '"broken": its input is not described.')
        self.stopped(self.read(tool="issue_write"), '"issue_write" changes things')
        self.stopped(self.read(arguments="owner=acme"), '"arguments" is not right')
        self.assertEqual(self.asked, [])
        for more in ({}, {"properties": {}}, {"properties": "after"}):
            self.silent(**more)
            self.assertEqual(len(self.numbers(self.read())), 5)

    def test_a_tool_that_does_not_say_it_writes(self) -> None:
        """A especificação trata quem não diz nada como quem pode apagar. Muitos servidores não dizem nada nem das que só leem."""
        for name, hints, reads in (("create_issue", {}, False), ("sendMessage", {}, False), ("issues-delete", {}, False), ("Update Order", {}, False),
                                   ("sync", {"destructiveHint": True}, False), ("create_report", {"readOnlyHint": True}, True),
                                   ("list_updates", {}, True), ("get_post", {}, True), ("sync", {"destructiveHint": False}, True)):
            with self.subTest(name, **hints):
                self.asked.clear()
                self.remote.tools = [{"name": name, "inputSchema": {"type": "object"}, "annotations": hints}]
                got = self.read(tool=name)
                if reads:
                    self.assertEqual(len(self.numbers(got)), 5)
                else:
                    self.stopped(got, f'"{name}" changes things')
                    self.assertEqual(self.asked, [])

    def test_test_names_the_server(self) -> None:
        self.assertEqual(self.good(self.call("test", config={"host": HOST})).value, {"account": HOST})
        self.assertEqual(self.good(self.call("test", config=CONFIG)).value, {"account": HOST})
        access = {"values": {"url": f"https://{HOST}/mcp", "host": HOST}}
        self.assertEqual(self.good(self.call("test", access=access)).value, {"account": HOST})
        self.stopped(self.call("test", config={**CONFIG, "tool": "issue_write"}), "changes things")
        self.assertEqual((self.asked, set(self.remote.done)), ([], {"server/discover", "tools/list"}))
        self.remote.first = {"tools/list": [(401, "")]}
        self.assertEqual(self.call("test", config={"host": HOST}).error["kind"], "sign_in")
