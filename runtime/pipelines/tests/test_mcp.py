"""O cliente MCP contra um servidor de mentira que segue a especificação ao pé da letra, nas duas épocas, com o login dele junto."""

from __future__ import annotations

import base64
import copy
import json
import tempfile
import threading
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from racky import http
from racky.connect import auth, mcp, oauth
from racky.engine import worker
from racky.model import Connector
from tests.helpers import FakeServer, Seen
from tests.memory_place import memory_place
from tests.test_auth import NOW, Case, Provider

META = "io.modelcontextprotocol/"
JSON, STREAM = "application/json", "text/event-stream"
RESOURCE, SERVER = "/.well-known/oauth-protected-resource", "/.well-known/oauth-authorization-server"
OPENID = "/.well-known/openid-configuration"
TOOL = {"name": "search", "description": "Finds rows", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}}}
APP = Connector("acme", "Acme", "acme")


def decoded(value: str | None) -> str | None:
    """Como o servidor lê um cabeçalho (na especificação, Value Encoding)."""
    if value and value.startswith("=?base64?") and value.endswith("?="):
        return base64.b64decode(value[9:-2], validate=True).decode()
    return value


class Remote:
    """Um servidor MCP que recusa tudo o que a especificação manda recusar."""

    url = ""

    def __init__(self, *speaks: str, stream: bool = False, sessions: bool = True) -> None:
        self.speaks, self.stream, self.sessions = speaks or (mcp.MODERN,), stream, sessions
        self.tools: list[Any] = [TOOL]
        self.per_page = 100
        self.marks: dict[str, str] = {}             # cabeçalho → caminho do valor nos argumentos, como "filter.tenant"
        self.does: Callable[[dict[str, Any]], dict[str, Any]] = lambda params: {"content": [], "structuredContent": [params["arguments"]]}
        self.refuses: tuple = (400, "Bad Request")  # o que um servidor antigo diz do que não conhece
        self.first: dict[str, list[tuple]] = {}     # método → o que responder antes de começar a funcionar
        self.open: dict[str, str] = {}              # sessão → versão combinada
        self.ready: set[str] = set()
        self.forgets = False                        # nunca reconhece uma sessão
        self.done: list[str] = []                   # os métodos que ele aceitou
        self.public: dict[str, Any] = {}            # caminho → documento
        self.door: Door | None = None

    def answer(self, seen: Seen) -> tuple:
        if seen.path in self.public:
            return 200, self.public[seen.path]
        if seen.path != "/mcp":
            return self.door.answer(seen) if self.door else (404, "")
        refused = self.door.refuses(seen) if self.door else None
        if refused:
            return refused
        if seen.method == "DELETE":
            return 200 if self.open.pop(seen.headers.get("mcp-session-id"), None) else 404, ""
        accepts = {one.strip() for one in seen.headers["accept"].split(",")}
        if (seen.method, accepts, seen.headers["content-type"]) != ("POST", {JSON, STREAM}, JSON):
            return 406, ""
        if seen.headers.get("mcp-protocol-version") != mcp.MODERN:
            return self._older(seen.json(), seen.headers)
        return self._modern(seen.json(), seen.headers) if mcp.MODERN in self.speaks else self.refuses

    def _modern(self, message: dict[str, Any], head: dict[str, str]) -> tuple:
        id, method, params = message["id"], message["method"], message["params"]
        meta = params["_meta"]
        same = meta[f"{META}protocolVersion"] == mcp.MODERN and head.get("mcp-method") == method
        if not same or (method == "tools/call" and not self._mirrored(params, head)):
            return self.no(id, -32020, "The headers are not what the body says", 400)
        if meta[f"{META}clientInfo"]["name"] != "Racky" or meta[f"{META}clientCapabilities"] != {}:
            return self.no(id, -32602, "Who is asking?", 400)
        if method not in ("server/discover", "tools/list", "tools/call"):
            return self.no(id, -32601, "Method not found", 404)
        if self.first.get(method):
            return self.first[method].pop(0)
        self.done.append(method)
        if method == "server/discover":
            return self.yes(id, {"resultType": "complete", "supportedVersions": list(self.speaks), "capabilities": {"tools": {}}})
        return self.yes(id, {"resultType": "complete", **self._made(method, params)})

    def _mirrored(self, params: dict[str, Any], head: dict[str, str]) -> bool:
        want = {}
        for name, path in self.marks.items():
            value: Any = params["arguments"]
            for step in path.split("."):
                value = value.get(step) if value else None
            if value is not None:
                want[f"mcp-param-{name.lower()}"] = value if isinstance(value, str) else json.dumps(value)
        sent = {name: decoded(value) for name, value in head.items() if name.startswith("mcp-param-")}
        return sent == want and decoded(head.get("mcp-name")) == params["name"]

    def _older(self, message: dict[str, Any], head: dict[str, str]) -> tuple:
        method, session = message["method"], head.get("mcp-session-id", "")
        if ("id" in message) == (method == "notifications/initialized"):
            return 400, "Bad Request"  # um aviso é o que não tem `id`
        if method == "initialize":
            asked, new = message["params"]["protocolVersion"], f"session-{len(self.done)}" if self.sessions else ""
            self.open[new] = asked if asked in self.speaks else self.speaks[0]
            self.done.append(method)
            said = {"protocolVersion": self.open[new], "capabilities": {"tools": {}}, "serverInfo": {"name": "Acme", "version": "1"}}
            return self.yes(message["id"], said, {"mcp-session-id": new} if new else {})
        if session not in self.open or self.forgets:
            return self.no(None, -32000, "No session", 404 if session else 400)
        if head.get("mcp-protocol-version") != self.open[session] or (method != "notifications/initialized" and session not in self.ready):
            return 400, "Bad Request"
        self.done.append(method)
        if method == "notifications/initialized":
            self.ready.add(session)
            return 202, ""
        return self.yes(message["id"], self._made(method, message["params"]))

    def _made(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "tools/call":
            return self.does(params)
        start = int(params.get("cursor") or 0)
        end = start + self.per_page
        more = {"nextCursor": str(end)} if end < len(self.tools) else {}
        return {"tools": self.tools[start:end], "ttlMs": 1, "cacheScope": "private", **more}

    def yes(self, id: Any, result: dict[str, Any], headers: dict[str, str] | None = None) -> tuple:
        message = {"jsonrpc": "2.0", "id": id, "result": result}
        if not self.stream:
            return 200, message, headers or {}
        progress = json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}})
        lines = "".join(f"data:{' ' if at else ''}{line}\r\n" for at, line in enumerate(json.dumps(message, indent=1).splitlines()))
        text = f": still here\r\n\r\nevent: message\r\ndata:{progress}\r\n\r\n:\r\nid: 7\r\n{lines}\r\n"
        return 200, text, {"content-type": f"{STREAM}; charset=utf-8", **(headers or {})}

    def no(self, id: Any, code: Any, text: str, status: int = 200, data: Any = None) -> tuple:
        return status, {"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": text, "data": data}}


class Door(Provider):
    """Quem cuida do login do servidor MCP: diz como se entra, registra apps na hora e só dá token para aquele servidor."""

    app = ""  # ninguém é conhecido até se registrar

    def __init__(self, resource: str, **options: Any) -> None:
        super().__init__(**options)
        self.resource = resource
        self.redirects: list[str] | None = []  # para onde ele devolve a pessoa; None: para qualquer lugar
        self.registered: list[dict[str, Any]] = []
        self.methods = ["none"]                # como um app pode se identificar
        self.public: dict[str, Any] = {}       # caminho → documento
        self.challenge = ""                    # o que o servidor diz junto com o 401
        self.needs: dict[str, str] = {}        # ferramenta → o acesso que ela pede
        self.granted: dict[str, str] = {}      # token → os acessos que ele dá

    def answer(self, seen: Seen) -> tuple:
        if seen.path in self.public:
            return 200, self.public[seen.path]
        does = {"/register": self._register, "/authorize": self._authorize, "/token": self._token}
        return does[seen.path](seen) if seen.path in does else (404, "")

    def refuses(self, seen: Seen) -> tuple | None:
        token = seen.headers.get("authorization", "").removeprefix("Bearer ")
        if token not in self.good:
            return 401, {"error": "invalid_token"}, {"www-authenticate": self.challenge}
        need = self.needs.get(seen.headers.get("mcp-name", ""), "")
        if not need or need in self.granted[token].split():
            return None
        return 403, "", {"www-authenticate": f'Bearer error="insufficient_scope", scope="{need}", error_description="Ask \\"again\\""'}

    def _register(self, seen: Seen) -> tuple:
        asked = seen.json()
        self.registered.append(asked)
        method = asked["token_endpoint_auth_method"]
        if asked["application_type"] != "native" or method not in self.methods:
            return 400, {"error": "invalid_client_metadata"}
        self.app, self.redirects = self._new("client"), asked["redirect_uris"]
        self.secret, self.basic = "" if method == "none" else self._new("secret"), method == "client_secret_basic"
        return 201, {**asked, "client_id": self.app, **({"client_secret": self.secret} if self.secret else {})}

    def _authorize(self, seen: Seen) -> tuple:
        asked = seen.query
        if (self.redirects is None or asked["redirect_uri"] in self.redirects) and asked.get("resource", "") == self.resource:
            return super()._authorize(seen)
        return 302, b"", {"location": f"{asked['redirect_uri']}?error=invalid_target&state={asked['state']}"}

    def _exchange(self, form: dict[str, str]) -> tuple[int, dict[str, Any]]:
        return super()._exchange(form) if form.get("resource", "") == self.resource else (400, {"error": "invalid_target"})

    def _grant(self, old: str, scope: str = "") -> tuple[int, dict[str, Any]]:
        status, said = super()._grant(old, scope)
        self.granted[said["access_token"]] = scope
        return status, said


class McpCase(Case):
    def air(self, answer: Callable[[Seen], tuple]) -> str:
        return self.enterContext(FakeServer(answer)).url

    def remote(self, *speaks: str, **options: Any) -> Remote:
        remote = Remote(*speaks, **options)
        remote.url = f"{self.air(lambda seen: remote.answer(seen))}/mcp"
        return remote

    def closed(self, *speaks: str) -> tuple[Remote, Door]:
        """Um servidor MCP que só fala com quem entrou, com o provedor de login em outro endereço."""
        remote = self.remote(*speaks)
        door = remote.door = Door(remote.url)
        door.url = self.air(door.answer)
        about = f"{remote.url.removesuffix('/mcp')}{RESOURCE}/mcp"
        door.challenge = f'Bearer realm="a \\"b\\", c", resource_metadata="{about}", scope="rows\\:read"'
        remote.public[f"{RESOURCE}/mcp"] = {
            "resource": remote.url, "authorization_servers": [door.url], "scopes_supported": ["rows:read", "rows:write"]}
        door.public[SERVER] = {
            "issuer": door.url, "authorization_endpoint": f"{door.url}/authorize", "token_endpoint": f"{door.url}/token",
            "registration_endpoint": f"{door.url}/register", "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": door.methods}
        return remote, door

    def client(self, remote: Remote) -> mcp.Client:
        return self.enterContext(mcp.Client(remote.url, self.web))

    def enter(self, remote: Remote, **options: Any) -> dict[str, Any]:
        with oauth.Loopback() as back:
            return mcp.sign_in(remote.url, back, self.browser, lambda: NOW, title="Acme", seconds=5, client=self.web, **options)

    def signed(self, connection: dict[str, Any], **options: Any) -> mcp.Client:
        """O cliente com a credencial da conexão, como o motor a entrega."""
        web = http.Client(headers=auth.access(APP, connection, None)["headers"], timeout=5, tries=1)
        self.addCleanup(web.close)
        return self.enterContext(mcp.Client(connection["fields"]["url"], web, **options))


class Talking(McpCase):
    """Servidores da versão em vigor."""

    def test_lists_and_calls_with_either_kind_of_answer(self) -> None:
        for stream in (False, True):
            with self.subTest(stream=stream):
                remote = self.remote(stream=stream)
                remote.tools, remote.per_page = [{**TOOL, "name": f"tool-{number}"} for number in range(5)] + [TOOL], 2
                client = self.client(remote)
                self.assertEqual([tool["name"] for tool in client.tools()], ["tool-0", "tool-1", "tool-2", "tool-3", "tool-4", "search"])
                self.assertEqual(mcp.data(client.call("search", {"query": "açaí\n"})), [{"query": "açaí\n"}])
                self.assertEqual(mcp.data(client.call("search")), [{}])
                self.assertEqual(remote.done, ["server/discover", *["tools/list"] * 3, "tools/call", "tools/call"])

    def test_the_content_of_an_answer(self) -> None:
        def text(*texts: str) -> dict[str, Any]:
            return {"content": [{"type": "text", "text": one} for one in texts]}

        for result, content in (
            ({"structuredContent": {"rows": []}, **text("other")}, {"rows": []}),
            ({"structuredContent": 0}, 0),
            (text('{"a": 1}'), {"a": 1}),
            (text("two", "lines"), "two\nlines"),
            ({"content": [{"type": "image", "data": "x"}, {"type": "text", "text": "a"}]}, "a"),
            ({"content": "broken"}, ""),
            ({"content": 5}, ""),
            ({}, ""),
        ):
            with self.subTest(result):
                self.assertEqual(mcp.data(result), content)

    def test_the_official_examples_of_a_value_in_a_header(self) -> None:
        for value, header in (
            ("us-west1", "us-west1"), ("Hello, 世界", "=?base64?SGVsbG8sIOS4lueVjA==?="), (" padded ", "=?base64?IHBhZGRlZCA=?="),
            ("line1\nline2", "=?base64?bGluZTEKbGluZTI=?="), ("=?base64?literal?=", "=?base64?PT9iYXNlNjQ/bGl0ZXJhbD89?="),
            (42, "42"), (-7, "-7"), (True, "true"), (False, "false"), ("", ""),
        ):
            with self.subTest(value):
                self.assertEqual(mcp._header(value), header)

    def test_marked_parameters_go_in_the_headers_too(self) -> None:
        remote = self.remote()
        remote.marks = {"Region": "region", "Deep": "filter.deep", "Tenant-Id": "filter.tenant", "Loose": "loose"}
        inside = {"deep": {"type": "boolean", "x-mcp-header": "Deep"}, "tenant": {"type": "integer", "x-mcp-header": "Tenant-Id"}}
        remote.tools = [{"name": "sql", "inputSchema": {"type": "object", "properties": {
            "region": {"type": "string", "x-mcp-header": "Region"}, "query": {"type": "string"},
            "filter": {"type": "object", "properties": inside}, "loose": {"type": ["string", "null"], "x-mcp-header": "Loose"}}}}]
        client = self.client(remote)
        for arguments in (
            {"region": "us-west1", "query": "x", "filter": {"deep": True, "tenant": 42}, "loose": "a"},
            {"region": " São Paulo"}, {}, {"region": None, "filter": {"deep": False}}, {"filter": None},
        ):
            with self.subTest(arguments):
                self.assertEqual(mcp.data(client.call("sql", arguments)), [arguments])
        remote.marks = {}  # um argumento do tipo errado é o servidor quem recusa; aqui só não pode quebrar
        self.assertEqual(mcp.data(client.call("sql", {"filter": "broken"})), [{"filter": "broken"}])

    def test_a_tool_described_wrong_is_left_out_and_the_others_stay(self) -> None:
        def tool(**properties: Any) -> dict[str, Any]:
            return {"type": "object", "properties": properties}

        def mark(name: Any = "Region", kind: Any = "string") -> dict[str, Any]:
            return {"type": kind, "x-mcp-header": name}

        cannot, invalid = "where its value cannot be read", "a name that is not valid"
        wrong = {
            "in a list": (tool(a={"type": "array", "items": mark()}), cannot),
            "in a choice": (tool(a={"oneOf": [mark()]}), cannot),
            "in a definition": ({**tool(), "$defs": {"a": mark()}}, cannot),
            "on everything": ({**tool(), "x-mcp-header": "All"}, cannot),
            "empty": (tool(a=mark("")), invalid),
            "with a space": (tool(a=mark("My Region")), invalid),
            "with a line break": (tool(a=mark("A\r\nEvil: 1")), invalid),
            "a number": (tool(a=mark(5)), invalid),
            "twice": (tool(a=mark("Region"), b=tool(c=mark("REGION"))), "the same header"),
            "a fraction": (tool(a=mark(kind="number")), "not text"),
            "an object": (tool(a=mark(kind="object")), "not text"),
            "no type": (tool(a={"x-mcp-header": "A"}), "not text"),
            "only null": (tool(a=mark(kind=["null"])), "not text"),
            "one bad type": (tool(a=mark(kind=["string", "number"])), "not text"),
            "a broken type": (tool(a=mark(kind=[{}])), "not text"),
            "no input": (None, "not described"),
        }
        good = [TOOL, {"name": "anything goes", "inputSchema": tool(a=True)}, {"name": "odd", "inputSchema": {"properties": [1]}}]
        remote = self.remote()
        remote.tools = ["broken", *({"name": name, "inputSchema": schema} for name, (schema, _) in wrong.items()), *good]
        client = self.client(remote)
        self.assertEqual(client.tools(), good)
        for name, (_, reason) in wrong.items():
            with self.subTest(name):
                self.assertIn(reason, client.skipped[name])
        self.assertIn(cannot, str(self.refused(mcp.Failed, lambda: client.call("in a list"))))
        self.assertIn("does not have it", str(self.refused(mcp.Failed, lambda: client.call("other"))))
        self.assertNotIn("tools/call", remote.done)

    def test_a_tool_that_changed_is_read_again_once(self) -> None:
        remote = self.remote()
        client = self.client(remote)
        client.tools()
        remote.marks = {"Query": "query"}
        remote.tools = [{"name": "search", "inputSchema": {"properties": {"query": {"type": "string", "x-mcp-header": "Query"}}}}]
        self.assertEqual(mcp.data(client.call("search", {"query": "x"})), [{"query": "x"}])
        self.assertEqual(remote.done, ["server/discover", "tools/list", "tools/list", "tools/call"])
        remote.marks = {"Other": "query"}  # agora a lista não diz o que o servidor cobra
        self.assertEqual(self.refused(mcp.Failed, lambda: client.call("search", {"query": "x"})).code, -32020)
        self.assertEqual(remote.done.count("tools/list"), 3)

    def test_only_what_is_safe_is_asked_again(self) -> None:
        remote = self.remote()
        client = self.client(remote)
        remote.first = {"server/discover": [(502, "")], "tools/list": [(502, "")]}
        self.assertEqual(client.tools(), [TOOL])
        for refusal, kind in (((502, ""), http.HTTPError), (remote.no(None, -32603, "Down"), mcp.Failed)):
            with self.subTest(kind):
                remote.first = {"tools/call": [refusal]}  # uma segunda chamada daria certo, e poderia fazer tudo em dobro
                self.refused(kind, lambda: client.call("search"))
                self.assertNotIn("tools/call", remote.done)

    def test_a_server_that_takes_too_long(self) -> None:
        remote, over = self.remote(), threading.Event()
        self.addCleanup(over.set)
        remote.does = lambda params: {"structuredContent": over.wait(1)}
        client = self.enterContext(mcp.Client(remote.url, self.web, timeout=0.2))
        self.refused(http.Unreachable, lambda: client.call("search"))

    def test_a_list_that_never_ends(self) -> None:
        remote = self.remote()
        remote._made = lambda method, params: {"tools": [TOOL], "nextCursor": "again"}
        self.assertEqual(self.client(remote).tools(), [TOOL])
        self.assertEqual(remote.done.count("tools/list"), 100)

    def test_what_a_tool_cannot_do(self) -> None:
        remote = self.remote()
        client = self.client(remote)
        client.tools()
        for result, words in (
            ({"isError": True, "content": [{"type": "text", "text": "x" * 5000}]}, "x"),
            ({"isError": True, "content": [{"type": "text", "text": "No such table"}]}, "No such table"),
            ({"isError": True}, '"search" failed.'),
            ({"resultType": "input_required", "inputRequests": {"name": {}}, "requestState": "s"}, "cannot answer by itself"),
            ({"resultType": "something new"}, "cannot answer by itself"),
        ):
            with self.subTest(result):
                remote.does = lambda params, now=result: now
                remote.done.clear()
                error = self.refused(mcp.Failed, lambda: client.call("search"))
                self.assertIn(words, str(error))
                self.assertLessEqual(len(str(error)), 1000)
                self.assertEqual((error.code, remote.done), (0, ["tools/call"]))

    def test_a_server_that_only_asks_to_be_called_again(self) -> None:
        remote = self.remote()
        states: list[Any] = []

        def does(params: dict[str, Any]) -> dict[str, Any]:
            states.append(params.get("requestState"))
            return {"structuredContent": "done"} if len(states) == 3 else {"resultType": "input_required", "requestState": len(states)}

        remote.does = does
        client = self.client(remote)
        self.assertEqual(mcp.data(client.call("search")), "done")
        self.assertEqual(states, [None, 1, 2])
        self.refused(mcp.Failed, lambda: client.call("search"))  # e não fica nisso para sempre
        self.assertLess(len(states), 20)

    def test_answers_that_are_not_an_answer(self) -> None:
        remote = self.remote()
        client = self.client(remote)
        client.tools()
        cut = json.dumps({"jsonrpc": "2.0", "id": 0, "result": {}})[:-3]
        for name, kind, now in (
            ("a page", mcp.Failed, lambda id: (200, "<html>", {"content-type": "text/html"})),
            ("nothing", mcp.Failed, lambda id: (202, "")),
            ("a refusal", mcp.Failed, lambda id: remote.no(id, -32603, "Down")),
            ("a refusal of nobody", mcp.Failed, lambda id: remote.no(None, 1, "No")),
            ("a broken refusal", mcp.Failed, lambda id: remote.no(id, "x", "", 400)),
            ("cut", http.Unreachable, lambda id: (200, cut, {"content-type": JSON})),
            ("a list", http.Unreachable, lambda id: (200, [1])),
            ("of another request", http.Unreachable, lambda id: remote.yes(id + 1, {})),
            ("a stream that ended early", http.Unreachable, lambda id: (200, f"data: {cut}", {"content-type": STREAM})),
            ("a gateway", http.HTTPError, lambda id: (502, "Bad gateway")),
            ("not a refusal", http.HTTPError, lambda id: (400, "What?")),
        ):
            with self.subTest(name):
                remote.answer = lambda seen, now=now: now(seen.json()["id"])
                error = self.refused(kind, client.tools)
                self.assertIsInstance(getattr(error, "code", 0), int)


class OlderServers(McpCase):
    """Servidores de antes de 2026-07-28, com aperto de mão."""

    def test_every_older_version_in_both_kinds_of_answer(self) -> None:
        for version, stream, sessions in ((one, stream, sessions) for one in mcp.OLDER for stream in (0, 1) for sessions in (0, 1)):
            with self.subTest(version, stream=stream, sessions=sessions):
                remote = self.remote(version, stream=stream, sessions=sessions)
                remote.tools, remote.per_page = [{**TOOL, "name": "other"}, TOOL], 1
                with mcp.Client(remote.url, self.web) as client:
                    self.assertEqual(len(client.tools()), 2)
                    self.assertEqual(mcp.data(client.call("search", {"query": "x"})), [{"query": "x"}])
                    self.assertEqual(len(remote.open), 1)
                self.assertEqual(remote.done, ["initialize", "notifications/initialized", "tools/list", "tools/list", "tools/call"])
                self.assertEqual(remote.open, {} if sessions else {"": version})  # quem abriu uma sessão a encerra

    def test_each_way_an_older_server_says_it_does_not_know_the_new_version(self) -> None:
        for refuses in (
            (400, "Bad Request"), (400, ""), (404, ""), (405, ""), (422, "{}"), (200, "<html>", {"content-type": "text/html"}),
            Remote.no(Remote(), None, -32000, "No session", 400), Remote.no(Remote(), 1, -32601, "Method not found"),
            Remote.no(Remote(), 1, -32022, "Unsupported", 400, {"supported": ["2025-06-18"]}),
        ):
            with self.subTest(refuses):
                remote = self.remote("2025-06-18")
                remote.refuses = refuses
                self.assertEqual(self.client(remote).tools(), [TOOL])

    def test_the_newest_way_both_know_is_the_one_used(self) -> None:
        both, older = self.remote("2025-11-25", mcp.MODERN), self.remote(*reversed(mcp.OLDER))
        self.client(both).tools()
        self.assertEqual(both.done, ["server/discover", "tools/list"])
        self.client(older).tools()
        self.assertEqual(list(older.open.values()), [mcp.OLDER[0]])

    def test_marks_mean_nothing_to_an_older_server(self) -> None:
        remote = self.remote("2025-11-25")
        self.assertEqual(mcp.data(self.client(remote).call("not in any list", {"query": "x"})), [{"query": "x"}])
        self.assertEqual(remote.done, ["initialize", "notifications/initialized", "tools/call"])

    def test_a_server_that_is_busy_or_closed_is_not_taken_for_an_older_one(self) -> None:
        for status in (401, 403, 500, 503):
            with self.subTest(status):
                remote = self.remote("2025-06-18")
                remote.refuses = (status, "")
                self.assertEqual(self.refused(http.HTTPError, self.client(remote).tools).status, status)
                self.assertEqual(remote.done, [])

    def test_an_older_server_that_looks_at_the_version_before_the_sign_in(self) -> None:
        remote, _ = self.closed("2025-06-18")
        answer = remote.answer
        remote.answer = lambda seen: remote.refuses if seen.headers.get("mcp-protocol-version") == mcp.MODERN else answer(seen)
        self.assertEqual(self.refused(http.HTTPError, self.client(remote).tools).status, 401)

    def test_a_server_that_only_speaks_newer_versions(self) -> None:
        remote = self.remote("2027-01-01")
        for refuses in (remote.no(None, -32022, "Unsupported", 400, {"supported": ["2027-01-01"]}),
                        remote.no(1, -32602, "Unsupported protocol version", 200, {"supported": ["2024-11-05"]}),
                        remote.yes(1, {"resultType": "complete", "supportedVersions": ["2027-01-01"]})):
            with self.subTest(refuses):
                remote.refuses = refuses
                self.assertIn("a version of MCP that Racky does not know", str(self.refused(mcp.Failed, self.client(remote).tools)))
                self.assertEqual(remote.done, [])

    def test_versions_nobody_shares_and_addresses_that_are_something_else(self) -> None:
        ancient, nothing = self.remote("2024-11-05"), self.remote()
        nothing.answer = lambda seen: (404, "Not here")
        for remote, words in ((ancient, "a version of MCP that Racky does not know"), (nothing, "does not answer like an MCP server")):
            with self.subTest(words):
                self.assertIn(words, str(self.refused(mcp.Failed, self.client(remote).tools)))

    def test_a_session_that_ended_starts_again_once(self) -> None:
        remote = self.remote("2025-11-25")
        client = self.client(remote)
        client.tools()
        remote.open.clear()
        self.assertEqual(mcp.data(client.call("search", {"query": "x"})), [{"query": "x"}])
        self.assertEqual(remote.done.count("initialize"), 2)
        remote.forgets = True
        self.assertEqual(self.refused(http.HTTPError, client.tools).status, 404)  # um servidor que esquece sempre não prende ninguém
        self.assertEqual(remote.done.count("initialize"), 3)
        remote = self.remote("2025-11-25", sessions=False)
        client = self.client(remote)
        client.tools()
        remote.answer = lambda seen: (404, "")  # sem sessão não há o que recomeçar: o endereço saiu do ar
        self.assertEqual(self.refused(http.HTTPError, client.tools).status, 404)

    def test_closing_never_fails(self) -> None:
        remote = self.remote("2025-11-25")
        client = self.client(remote)
        client.tools()
        remote.open.clear()
        client.close()  # a sessão já não existia
        client.tools()
        client.url = "http://127.0.0.1:1/mcp"  # o servidor saiu do ar
        client.close()


class SigningIn(McpCase):
    def test_from_the_click_to_a_call_with_a_renewed_token(self) -> None:
        remote, door = self.closed()
        connection = self.enter(remote)
        server = {
            "title": "Acme", "authorize": f"{door.url}/authorize", "token": f"{door.url}/token", "device": "", "issuer": door.url,
            "sends_issuer": False, "secret": "optional", "client_auth": "body", "separator": " ", "extra": {},
            "says": {"invalid_client": "{title} does not remember Racky anymore. Sign in again."},  # o registro na hora não dura para sempre
            "resource": remote.url, "partial": False, "keep": (), "rotates": True}
        self.assertEqual(connection, {
            "provider": "mcp", "kind": "oauth", "account": "", "client_id": "client-1-of-acme", "client_secret": "", "signed_in_at": NOW,
            "renewed_at": NOW, "access_token": "access-3-of-acme", "refresh_token": "refresh-4-of-acme", "expires_at": NOW + 3600,
            "scopes": ["rows:read"], "fields": {"url": remote.url, "host": urllib.parse.urlsplit(remote.url).netloc}, "server": server})
        self.assertEqual(door.registered[0] | {"redirect_uris": []}, {
            "client_name": "Racky", "application_type": "native", "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none", "redirect_uris": []})
        self.assertEqual(mcp.data(self.signed(connection).call("search", {"query": "x"})), [{"query": "x"}])
        place = memory_place(at=NOW)
        place.secrets.put("acme", json.loads(json.dumps(connection)))  # um cofre só guarda JSON
        later = auth.fresh("acme", place.secrets, place.state, NOW + 3400, client=self.web)
        self.assertNotEqual(later["access_token"], connection["access_token"])
        self.assertEqual((door.asked[-1]["grant_type"], door.asked[-1]["resource"]), ("refresh_token", remote.url))
        self.assertEqual(self.signed(later).tools(), [TOOL])

    def test_a_server_that_forgot_racky_says_so(self) -> None:
        remote, door = self.closed()
        connection = self.enter(remote)
        door.app = "another"
        error = self.refused(auth.SignInAgain, lambda: oauth.renew(connection, NOW, client=self.web))
        self.assertEqual(error.reason, "Acme does not remember Racky anymore. Sign in again.")

    def test_signing_in_again_keeps_what_the_person_allowed(self) -> None:
        remote, _ = self.closed()
        held = auth.allow(self.enter(remote), "orders", APP)
        self.assertEqual(self.enter(remote, old=held)["for"], held["for"])
        self.assertFalse(auth.copies(held))

    def test_an_older_server_that_is_closed(self) -> None:
        remote, _ = self.closed("2025-06-18")
        self.assertEqual(self.signed(self.enter(remote)).tools(), [TOOL])

    def test_each_way_to_be_let_in_without_an_app(self) -> None:
        for what, methods, secret, at in (
            ("no secret", ["none"], False, "body"), ("a secret in the header", ["client_secret_basic"], True, "basic"),
            ("a secret in the body", ["client_secret_post", "private_key_jwt"], True, "body"),
            ("the simplest one wins", ["client_secret_basic", "none"], False, "body"),
        ):
            with self.subTest(what):
                remote, door = self.closed()
                door.methods[:] = methods
                connection = self.enter(remote, document="https://racky.example/app.json")  # ele não diz que lê documentos
                self.assertEqual((connection["client_id"], len(door.registered)), (door.app, 1))
                self.assertEqual((bool(connection["client_secret"]), connection["server"]["client_auth"]), (secret, at))
                self.assertTrue(oauth.renew(connection, NOW, client=self.web)["access_token"])

    def test_an_app_that_the_provider_already_knows_is_not_registered(self) -> None:
        document, mine = "https://racky.example/app.json", {"client_id": "mine", "client_secret": "s3cret"}
        for what, methods, options, secret, at in (
            ("a public document", ["none", "client_secret_basic"], {"document": document}, "", "body"),
            ("an app of the person", ["client_secret_basic"], {"app": mine, "document": document}, "s3cret", "basic"),
            ("with the secret in the body", ["client_secret_post"], {"app": mine}, "s3cret", "body"),
            ("without a secret", ["none", "client_secret_basic"], {"app": {"client_id": "mine"}}, "", "body"),
        ):
            with self.subTest(what):
                remote, door = self.closed()
                door.public[SERVER]["client_id_metadata_document_supported"] = True
                door.methods[:], door.redirects = methods, None
                door.app, door.secret, door.basic = "mine" if "app" in options else document, secret, at == "basic"
                connection = self.enter(remote, **options)
                self.assertEqual((connection["client_id"], connection["client_secret"], door.registered), (door.app, secret, []))
                self.assertTrue(oauth.renew(connection, NOW, client=self.web)["access_token"])

    def test_when_the_app_does_not_let_racky_in(self) -> None:
        remote, door = self.closed()
        description = copy.deepcopy(door.public[SERVER])
        for change in ({"registration_endpoint": None}, {"token_endpoint_auth_methods_supported": ["private_key_jwt"]},
                       {"registration_endpoint": "http://acme.example/register"}):
            with self.subTest(change):
                door.public[SERVER] = {**description, **change}
                error = self.refused(auth.SignInFailed, lambda: self.enter(remote))
                self.assertEqual((error.code, error.reason), (
                    "register", "Acme only lets in apps it already knows. Create one there and use its client ID."))
        door.public[SERVER] = description
        for answer in ((403, {"error": "access_denied"}), (500, ""), (201, {"no": "id"}), (201, "not json"), (201, {"client_id": 5})):
            with self.subTest(answer):
                door._register = lambda seen, now=answer: now
                self.assertEqual(self.refused(auth.SignInFailed, lambda: self.enter(remote)).code, "register")
        self.assertEqual(door.asked, [])

    def test_what_is_asked_for(self) -> None:
        for what, challenge, usual, offline, given, asked in (
            ("what the server says now", "rows:read", ["other"], [], (), "rows:read"),
            ("what it usually needs", "", ["rows:read", "rows:write"], [], (), "rows:read rows:write"),
            ("nothing", "", None, ["offline_access"], (), None),
            ("and a way to renew", "rows:read", [], ["offline_access"], (), "rows:read offline_access"),
            ("only what the connector uses", "", ["rows:read", "rows:write"], [], ("rows:read",), "rows:read"),
            ("what it had and what was missing", "rows:read", [], [], ("rows:write", "rows:read"), "rows:write rows:read"),
        ):
            with self.subTest(what):
                remote, door = self.closed()
                door.challenge = f'Bearer scope="{challenge}"' if challenge else "Bearer"
                remote.public[f"{RESOURCE}/mcp"]["scopes_supported"] = usual
                door.public[SERVER]["scopes_supported"] = offline
                self.enter(remote, scopes=given)
                self.assertEqual(self.opened("scope"), asked)

    def browser(self, url: str) -> None:
        self.link = url
        super().browser(url)

    def opened(self, name: str) -> str | None:
        """O que foi, com este nome, no endereço que a pessoa abriu."""
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.link).query)).get(name)

    def test_a_promise_to_say_who_answers_is_checked(self) -> None:
        remote, door = self.closed()
        door.public[SERVER]["authorization_response_iss_parameter_supported"] = True
        self.assertIn("did not come from Acme", self.refused(auth.SignInFailed, lambda: self.enter(remote)).reason)
        self.assertEqual(door.asked, [])
        door.issuer = door.url
        self.assertTrue(self.enter(remote)["access_token"])

    def test_a_token_that_was_refused_is_renewed_once(self) -> None:
        for version in (mcp.MODERN, "2025-11-25"):
            with self.subTest(version):
                remote, door = self.closed(version)
                held = [self.enter(remote)]

                def renew(held: list[dict[str, Any]] = held) -> dict[str, str]:
                    held.append(oauth.renew(held[-1], NOW, client=self.web))
                    return auth.access(APP, held[-1], None)["headers"]

                client = self.signed(held[0], renew=renew)
                client.tools()
                door.good.clear()
                self.assertEqual(mcp.data(client.call("search")), [{}])
                self.assertEqual((client.tools(), len(held)), ([TOOL], 2))  # e o token novo fica valendo
                door.good.clear()
                self.assertEqual(self.refused(http.HTTPError, self.signed(held[0]).tools).status, 401)  # sem `renew`, o motor resolve
                door._grant = lambda *_: (200, {"access_token": "useless"})
                self.assertEqual(self.refused(http.HTTPError, client.tools).status, 401)
                self.assertEqual(len(held), 3)

    def test_a_tool_that_needs_more_access(self) -> None:
        remote, door = self.closed()
        door.needs = {"search": "rows:write"}
        connection = self.enter(remote)
        client = self.signed(connection)
        client.tools()
        error = self.refused(auth.SignInAgain, lambda: client.call("search"))
        self.assertEqual((error.reason, error.scopes), ("This sign-in needs more access: rows:write. Sign in again.", ("rows:write",)))
        again = self.enter(remote, scopes=[*connection["scopes"], *error.scopes])
        self.assertEqual(again["scopes"], ["rows:read", "rows:write"])
        self.assertEqual(mcp.data(self.signed(again).call("search")), [{}])


class Discovery(McpCase):
    """Como se acha quem cuida do login."""

    def test_each_place_a_description_can_be(self) -> None:
        for about, says, tenant in (
            (f"{RESOURCE}/mcp", SERVER, ""), (RESOURCE, SERVER, ""), (f"{RESOURCE}/mcp", OPENID, ""), ("/somewhere", SERVER, ""),
            (RESOURCE, f"{SERVER}/one/two", "/one/two"), (RESOURCE, f"{OPENID}/one/two", "/one/two"),
            (RESOURCE, f"/one/two{OPENID}", "/one/two"),
        ):
            with self.subTest(f"{about} {says}"):
                remote, door = self.closed()
                site = remote.url.removesuffix("/mcp")
                door.challenge = f'Bearer resource_metadata="{site}{about}"' if about == "/somewhere" else ""
                remote.public[about] = {**remote.public.pop(f"{RESOURCE}/mcp"), "authorization_servers": [door.url + tenant]}
                door.public[says] = {**door.public.pop(SERVER), "issuer": door.url + tenant}
                self.assertEqual(self.enter(remote)["server"]["issuer"], door.url + tenant)

    def test_a_server_of_the_first_days_takes_care_of_its_own_sign_in(self) -> None:
        remote, door = self.closed("2025-03-26")
        site = remote.url.removesuffix("/mcp")
        door.challenge = door.resource = ""
        remote.public = {SERVER: {
            **door.public[SERVER], "issuer": site, "authorization_endpoint": f"{site}/authorize", "token_endpoint": f"{site}/token",
            "registration_endpoint": f"{site}/register"}}
        connection = self.enter(remote)
        self.assertEqual((connection["server"]["issuer"], connection["server"]["resource"]), (site, ""))
        self.assertEqual(self.signed(connection).tools(), [TOOL])

    def test_a_server_without_a_sign_in(self) -> None:
        remote = self.remote()
        error = self.refused(auth.SignInFailed, lambda: mcp.discover(remote.url, title="Acme", client=self.web))
        self.assertEqual((error.code, error.reason), ("open", "Acme does not ask for a sign-in."))
        fields = {"url": remote.url, "host": urllib.parse.urlsplit(remote.url).netloc}
        self.assertEqual(self.signed(auth.typed("key", "mcp", fields, NOW)).tools(), [TOOL])
        for answer, reason in (((500, ""), "Acme answered with status 500."),
                               ((404, "Not here"), "Acme: This address does not answer like an MCP server.")):
            with self.subTest(reason):  # não dizer que é aberto: a pessoa ficaria com uma conexão que não funciona
                remote.answer = lambda seen, now=answer: now
                error = self.refused(auth.SignInFailed, lambda: mcp.discover(remote.url, title="Acme", client=self.web))
                self.assertEqual((error.code, error.reason), ("", reason))

    def test_a_server_that_describes_a_sign_in_but_does_not_ask_for_it(self) -> None:
        remote, door = self.closed()
        for what, answer in (("anyone can see the list", None), ("it breaks", (500, "")), ("it shows a page", (404, "Not here"))):
            with self.subTest(what):
                door.refuses = lambda seen, now=answer: now
                self.assertEqual(mcp.discover(remote.url, client=self.web).server.issuer, door.url)

    def test_a_server_on_the_web_cannot_send_racky_to_this_computer(self) -> None:
        site, near = "https://acme.example", "http://127.0.0.1:8080"
        about = {"resource": site, "authorization_servers": [site]}
        says = {"issuer": site, "code_challenge_methods_supported": ["S256"], "authorization_endpoint": f"{site}/authorize",
                "token_endpoint": f"{site}/token"}
        for what, challenge, documents, words in (
            ("to read about it", f'Bearer resource_metadata="{near}/about"', {}, "does not say how to sign in"),
            ("by a redirect", "", {RESOURCE: f"{near}/about"}, "does not say how to sign in"),
            ("to sign in", "", {RESOURCE: {**about, "authorization_servers": [near]}}, "does not say how to sign in"),
            ("to open a page", "", {RESOURCE: about, SERVER: {**says, "authorization_endpoint": f"{near}/authorize"}}, "not safe"),
            ("to give the code", "", {RESOURCE: about, SERVER: {**says, "token_endpoint": f"{near}/token"}}, "not safe"),
        ):
            with self.subTest(what):
                web = Recorded(f"{site}/mcp", challenge, {site + path: document for path, document in documents.items()})
                self.assertIn(words, self.refused(auth.SignInFailed, lambda: mcp.discover(f"{site}/mcp", client=web)).reason)
                self.assertEqual([url for url in web.asked if not url.startswith(site)], [])

    def test_a_server_on_the_web_cannot_send_racky_into_the_network_of_the_person(self) -> None:
        here, inside = "http://127.0.0.1:47231/callback", "https://mcp.corp.internal/mcp"
        for page in ("https://router/x", "https://printer.local/x", "https://metadata.google.internal/x", "https://nas.lan./x",
                     "https://127.0.0.%31/x", "https://10.0.0.5/x"):
            with self.subTest(page):
                self.assertFalse(oauth.safe(page, by="https://mcp.example.com/mcp"))
                self.assertFalse(oauth.safe(page))
        self.assertTrue(oauth.safe("https://sso.corp.internal/authorize", by=inside))  # quem já está na rede dela pode
        self.assertTrue(oauth.safe("https://sso.corp.internal/authorize", by=here))
        for page in ("https://10.0.0.5/x", "https://localhost/x", "https://x.localhost/x"):
            self.assertFalse(oauth.safe(page, by=inside))

    def test_descriptions_that_are_refused(self) -> None:
        remote, door = self.closed()
        about, says = copy.deepcopy(remote.public[f"{RESOURCE}/mcp"]), copy.deepcopy(door.public[SERVER])
        another, nothing = "describes the sign-in of another server", "does not say how to sign in"
        unsafe, no_pkce = "an address that is not safe", "PKCE"
        for name, change, words in (
            ("another site", {"resource": "https://evil.example/mcp"}, another),
            ("another path", {"resource": f"{remote.url}/other"}, another),
            ("a path that only starts the same", {"resource": remote.url[:-1]}, another),
            ("a resource that is not text", {"resource": 5}, another),
            ("another provider answers", {"issuer": "https://evil.example"}, nothing),
            ("almost the same provider", {"issuer": f"{door.url}/"}, nothing),
            ("a provider without a name", {"issuer": None}, nothing),
            ("a provider on the open web without https", {"authorization_servers": ["http://acme.example"]}, nothing),
            ("a provider that is a file", {"authorization_servers": ["file:///etc/passwd"]}, nothing),
            ("no PKCE", {"code_challenge_methods_supported": None}, no_pkce),
            ("weak PKCE", {"code_challenge_methods_supported": ["plain"]}, no_pkce),
            ("a page without https", {"authorization_endpoint": "http://acme.example/authorize"}, unsafe),
            ("a page that is a command", {"authorization_endpoint": "https://acme.example/$(open -a Calculator)"}, unsafe),
            ("a page that is a script", {"authorization_endpoint": "javascript:alert(1)"}, unsafe),
            ("a name in the address", {"token_endpoint": "https://user@acme.example/token"}, unsafe),
            ("a broken port", {"token_endpoint": "https://acme.example:99999/token"}, unsafe),
            ("no address for the token", {"token_endpoint": None}, unsafe),
        ):
            with self.subTest(name):
                remote.public[f"{RESOURCE}/mcp"] = {**about, **change}
                door.public[SERVER] = {**says, **change}
                self.assertIn(words, self.refused(auth.SignInFailed, lambda: mcp.discover(remote.url, client=self.web)).reason)

    def test_addresses_a_person_can_type(self) -> None:
        for address in ("http://mcp.example.com/mcp", "mcp.example.com", "", "ftp://127.0.0.1/mcp", "https://", "https://a b/mcp"):
            with self.subTest(address):
                self.assertIn("starts with https", self.refused(auth.SignInFailed, lambda: mcp.discover(address, client=self.web)).reason)
        error = self.refused(auth.SignInFailed, lambda: mcp.discover("http://127.0.0.1:1/mcp?key=s3cret", client=self.web))
        self.assertEqual(error.reason, "127.0.0.1 did not answer (the connection was refused).")


class Recorded(http.Client):
    """Responde sem rede: o 401 do servidor MCP e os documentos públicos. Um texto no lugar do documento manda para outro endereço."""

    def __init__(self, url: str, challenge: str, documents: dict[str, Any]) -> None:
        super().__init__(tries=1)
        self.address, self.challenge, self.documents = url, challenge, documents
        self.asked: list[str] = []

    def _send(self, request: http.Request, timeout: float) -> http.Response:
        self.asked.append(request.url)
        if request.url == self.address:
            return http.Response(401, {"www-authenticate": self.challenge}, b"")
        found = self.documents.get(request.url)
        if isinstance(found, str):
            return http.Response(302, {"location": found}, b"")
        return http.Response(200 if found else 404, {}, json.dumps(found).encode())


class AsTheRealOnesAnswer(McpCase):
    """O que servidores de verdade responderam a `discover`, sem conta, em 24 de dezembro de 2026. Cada um é diferente num ponto."""

    # servidor; onde está o documento dele; de que recurso ele fala; quem cuida do login; onde este se descreve, onde registra apps e como
    # eles se identificam
    SEEN = (
        ("https://mcp.airtable.com/mcp", f"https://mcp.airtable.com{RESOURCE}", "https://mcp.airtable.com",
         "https://airtable.com/oauth2/v1", f"https://airtable.com{SERVER}/oauth2/v1", "https://airtable.com/oauth2/v1/register",
         ("none", "client_secret_basic")),
        ("https://mcp.supabase.com/mcp", f"https://mcp.supabase.com{RESOURCE}/mcp", "https://mcp.supabase.com/mcp",
         "https://api.supabase.com", f"https://api.supabase.com{SERVER}", "https://api.supabase.com/platform/oauth/apps/register",
         ("client_secret_basic", "client_secret_post")),
        ("https://mcp.atlassian.com/v1/mcp", "", "",
         "https://mcp.atlassian.com", f"https://mcp.atlassian.com{SERVER}", "https://mcp.atlassian.com/v1/register",
         ("none", "client_secret_basic", "client_secret_post")),
        ("https://mcp.calendly.com", f"https://mcp.calendly.com{RESOURCE}", "https://mcp.calendly.com/",
         "https://calendly.com/", f"https://calendly.com{SERVER}", "https://calendly.com/oauth/register", ("none",)),
        ("https://api.githubcopilot.com/mcp/", f"https://api.githubcopilot.com{RESOURCE}/mcp/", "https://api.githubcopilot.com/mcp/",
         "https://github.com/login/oauth", f"https://github.com{SERVER}/login/oauth", "", ("none",)),
    )

    def test_replayed(self) -> None:
        for url, about, resource, issuer, says, register, methods in self.SEEN:
            with self.subTest(url):
                challenge = 'Bearer realm="OAuth", error="invalid_token", error_description="Missing or invalid access token"'
                documents: dict[str, Any] = {says: {
                    "issuer": issuer, "registration_endpoint": register, "code_challenge_methods_supported": ["plain", "S256"],
                    "authorization_endpoint": "https://acme.example/authorize", "token_endpoint": "https://acme.example/token",
                    "token_endpoint_auth_methods_supported": list(reversed(methods))}}
                if about:
                    challenge += f', resource_metadata="{about}"'
                    documents[about] = {"resource": resource, "authorization_servers": [issuer]}
                found = mcp.discover(url, client=Recorded(url, challenge, documents))
                self.assertEqual((found.server.resource, found.server.issuer), (resource, issuer))
                self.assertEqual((found.register, found.methods), (register, methods))


class InAConnector(McpCase):
    """O código de um conector, rodado pelo motor de verdade."""

    CODE = """
from racky.connect import mcp

def fetch(ctx):
    try:
        with mcp.Client(ctx.values["url"], ctx.http) as server:
            return {"rows": mcp.data(server.call("search", {"query": ctx.config["query"]}))}
    except mcp.Failed as error:
        ctx.stop(str(error))
    except mcp.SignInAgain as error:
        ctx.sign_in(error.reason)
"""

    def fetch(self, access: dict[str, Any], *hosts: str) -> list[dict[str, Any]]:
        folder = self.enterContext(tempfile.TemporaryDirectory())
        (Path(folder) / "connector.py").write_text(self.CODE)
        return list(worker.execute({
            "do": "fetch", "folder": folder, "file": "connector.py", "node": {"id": "one", "config": {"query": "orders"}}, "access": access,
            "hosts": hosts, "gives": ["rows"], "deadline": NOW + 1e9}))

    def test_rows_come_out_and_each_problem_is_told_apart(self) -> None:
        def problem(*hosts: str) -> tuple[str, str]:
            error = self.fetch(access, *hosts)[-1]["error"]
            return error["kind"], error["text"]

        remote, door = self.closed()
        access = auth.access(APP, self.enter(remote), None)
        first, last = self.fetch(access, "{host}")
        self.assertEqual(first["page"]["tables"]["rows"]["rows"], [{"query": "orders"}])
        self.assertIn("done", last)
        self.assertEqual(problem("acme.example")[0], "stop")
        remote.does = lambda params: {"isError": True, "content": [{"type": "text", "text": "No such table"}]}
        self.assertEqual(problem("{host}"), ("stop", "No such table"))
        door.needs = {"search": "rows:write"}
        self.assertEqual(problem("{host}"), ("sign_in", "This sign-in needs more access: rows:write. Sign in again."))
        door.good.clear()
        self.assertEqual(problem("{host}")[0], "sign_in")
