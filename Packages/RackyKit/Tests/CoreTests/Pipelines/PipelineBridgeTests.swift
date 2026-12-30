import Foundation
import Testing

@testable import RackyCore

/// A ponte: o serviço pede, o app responde e conta o que mudou. A tabela dos dois lados é `runtime/pipelines/racky/control/bridge.py`.
@Suite(.timeLimit(.minutes(1))) struct PipelineBridgeTests {
    private func client(_ service: FakePipelineService) -> PipelineClient {
        let port = service.port
        return PipelineClient { PipelineEndpoint(port: port, key: "the-key") }
    }

    @Test(arguments: BridgeTable.requests.keys.sorted())
    func aRequestIsUnderstood(op: String) throws {
        let line = DocValue.object(["id": .text("b-1"), "op": .text(op), "args": BridgeTable.requests[op] ?? .null])
        let request = try JSONDecoder().decode(BridgeRequest.self, from: JSONEncoder().encode(line))
        #expect(request.id == "b-1" && request.name == op && request.operation != .unknown)
    }

    private func ask(_ op: String, _ args: String) throws -> BridgeRequest.Operation {
        try JSONDecoder().decode(BridgeRequest.self, from: Data(#"{"id": "b-1", "op": "\#(op)", "args": \#(args)}"#.utf8)).operation
    }

    /// Meio pedido não vira um pedido parecido: guardar um segredo vazio apagaria o de verdade.
    @Test func halfARequestIsNotDone() throws {
        #expect(try ask("vault.put", #"{"name": "pipeline:stripe"}"#) == .unknown)
        #expect(try ask("vault.put", #"{"name": "pipeline:stripe", "value": "rk", "label": "Stripe"}"#) == .vaultPut(name: "pipeline:stripe", value: "rk", label: "Stripe"))
        #expect(try ask("terminal.open", #"{"title": "x", "program": "bash", "args": ["-c", "true"]}"#) == .unknown, "only the three cloud programs")
        #expect(try ask("terminal.open", #"{"title": "Sign in", "program": "aws", "args": ["login"]}"#) == .terminalOpen(title: "Sign in", program: .aws, args: ["login"]))
        for url in ["file:///etc/passwd", "http://example.com", "http://localhost@example.com", "http://localhost.example.com", "javascript:alert(1)", "racky://x"] { #expect(try ask("open", #"{"url": "\#(url)"}"#) == .unknown, "\(url)") }
        #expect(try ask("open", #"{"url": "http://localhost:5123/hotel-prices"}"#) == .openPage(try #require(URL(string: "http://localhost:5123/hotel-prices"))))
        for url in ["http://127.0.0.1:5123/x", "http://[::1]:5123/", "http://shop.localhost:8080/login", "http://portal.shop.localhost:8080/login", "https://portal.example/login"] {
            #expect(try ask("window.sign_in", #"{"title": "T", "address": "\#(url)", "hosts": []}"#) == .windowSignIn(title: "T", address: try #require(URL(string: url)), hosts: []))
        }
        #expect(try ask("open", #"{"path": "/x/steps/clean.py", "line": 3}"#) == .openFile(path: "/x/steps/clean.py", line: 3))
        #expect(try ask("window.sign_in", #"{"title": "T", "address": "http://portal.example", "hosts": []}"#) == .unknown)
        #expect(try ask("notify", #"{"title": "Fix ready", "text": "hotel-prices", "open": "pipeline/hotel-prices/steps"}"#) == .notify(title: "Fix ready", text: "hotel-prices", open: .pipeline("hotel-prices", view: "steps")))
        #expect(try ask("rocket.launch", "{}") == .unknown)
        let secret = try JSONDecoder().decode(BridgeRequest.self, from: Data(#"{"id": "b-7", "op": "vault.put", "args": {"name": "pipeline:stripe", "value": "rk_live_1", "label": "Stripe"}}"#.utf8))
        #expect("\(secret)" == "vault.put b-7", "a secret never goes to a log")
    }

    @Test func theAppAnswersEachRequestAndPushesWhatChanges() async throws {
        let service = try await FakePipelineService { request in
            request.method == "GET" ? .lines([#"{"ping": 1}"#, #"{"id": "b-1", "op": "vault.get", "args": {"name": "pipeline:stripe"}}"#, #"{"id": "b-2", "op": "chat.list"}"#]) : .whole(#"{"ok": true}"#)
        }
        defer { service.stop() }
        let client = client(service)
        var asked: [BridgeRequest] = []
        for try await request in client.bridge() {
            asked.append(request)
            try await client.answer(request, request.name == "vault.get" ? .noSecret(.locked) : .failed("Open Racky to use this."))
            if asked.count == 2 { break }
        }
        #expect(asked.map(\.operation) == [.vaultGet(name: "pipeline:stripe"), .chatList])
        let row = SessionsDoc.Row(id: "s-1", mark: .logo("claude"), title: "hotel-prices", text: "Claude Code", state: DocBadge(text: "Working", tone: .ai))
        try await client.push(.sessions([row]))
        try await client.push(.session("s-1", .init(state: .asks, text: "Claude is waiting for you", said: "")))
        let sent = service.requests.filter { $0.method == "POST" }
        #expect(sent.map(\.path) == ["/api/bridge/b-1", "/api/bridge/b-2", "/api/bridge/push", "/api/bridge/push"])
        let bodies = try sent.map { try JSONDecoder().decode(DocValue.self, from: Data($0.body.utf8)) }
        #expect(bodies[0] == .object(["ok": .flag(true), "value": .object(["state": .text("locked")])]))
        #expect(bodies[1] == .object(["ok": .flag(false), "error": .text("Open Racky to use this.")]))
        #expect(bodies[2] == .object(["topic": .text("sessions"), "doc": .object(["rows": .list([.object([
            "id": .text("s-1"), "mark": .object(["logo": .text("claude")]), "title": .text("hotel-prices"), "text": .text("Claude Code"),
            "state": .object(["text": .text("Working"), "tone": .text("ai")]),
        ])])])]))
        #expect(bodies[3] == .object(["topic": .text("session/s-1"), "doc": .object(["state": .text("asks"), "text": .text("Claude is waiting for you"), "said": .text("")])]))
        try await eventually("the bridge closes when nobody reads it") { service.listening == 0 }
    }

    @Test func aBridgeThatFallsSaysSo() async throws {
        let service = try await FakePipelineService { _ in .lines([#"{"ping": 1}"#]) }
        let client = client(service)
        // Só depois da primeira linha: antes dela o `URLSession` refaz sozinho o pedido que caiu.
        let (linked, out) = AsyncStream<Void>.makeStream()
        let reading = Task { for try await _ in client.bridge(linked: { out.yield() }) {} }
        for await _ in linked { break }
        service.hangUp()
        await #expect(throws: PipelineProblem(.stopped)) { try await reading.value }
        service.stop()
    }
}

/// O que o serviço pede e o que o app diz, um de cada linha das tabelas, conferido pelo próprio serviço.
@Suite(.tags(.integration), .timeLimit(.minutes(1)), .enabled(if: ExampleService.python != nil, "needs Python 3.11 or newer"))
struct PipelineBridgeTableTests {
    @Test func bothSidesSpeakTheSameTable() async throws {
        let said = try await BridgeTable.check()
        #expect(said.ops == BridgeTable.requests.keys.sorted(), "an op was added or left the table: PipelineBridge.swift follows it")
        #expect(said.pushes == ["chat/<id>", "computers", "session/<id>", "sessions", "status"])
        #expect(said.wrong.isEmpty, "\(said.wrong.joined(separator: "\n"))")
        #expect(said.refusals == ["Claude is asking something.", "Claude is asking something. chat.show"], "the sentence and its button arrive")
    }
}

enum BridgeTable {
    private static let name = DocValue.text("pipeline:stripe"), session = DocValue.text("s-1")

    static let requests: [String: DocValue] = [
        "vault.get": .object(["name": name]),
        "vault.put": .object(["name": name, "value": .text("rk"), "label": .text("Stripe")]),
        "vault.delete": .object(["name": name]),
        "vault.unlock": .object([:]),
        "session.start": .object([
            "pipeline": .text("hotel-prices"), "mode": .text("build"), "folder": .text("/x/hotel-prices"), "title": .text("hotel-prices"), "provider": .text("claude"), "prompt": .text("Build it"),
        ]),
        "session.tell": .object(["session": session, "text": .text("Racky: approved.")]),
        "session.show": .object(["session": session]),
        "session.trust": .object(["session": session]),
        "session.end": .object(["session": session]),
        "chat.list": .object([:]),
        "chat.read": .object(["session": session, "before": .null]),
        "chat.send": .object(["session": session, "text": .text("hi")]),
        "chat.stop": .object(["session": session]),
        "computers.start": .object([
            "pipeline": .text("hotel-prices"), "folder": .text("/x/job"), "argv": .list([.text("python"), .text("main.py")]), "hosts": .list([.text("hotels.example")]), "seconds": .whole(900),
            "secretEnv": .object(["TOKEN": .text("t")]),
        ]),
        "computers.poll": .object(["run": .text("r-1"), "after": .whole(0)]),
        "computers.stop": .object(["run": .text("r-1")]),
        "computers.list": .object([:]),
        "computers.picture": .object(["id": .text("c-1")]),
        "window.sign_in": .object(["title": .text("Portal"), "address": .text("https://portal.example/login"), "hosts": .list([.text("portal.example")])]),
        "terminal.open": .object(["title": .text("Sign in to AWS"), "program": .text("aws"), "args": .list([.text("login")])]),
        "open": .object(["path": .text("/x/steps/clean.py"), "line": .whole(3)]),
        "notify": .object(["title": .text("Fix ready"), "text": .text("hotel-prices"), "open": .text("pipeline/hotel-prices/steps")]),
        "person.confirm": .object(["title": .text("Create 9 things in AWS"), "lines": .list([.text("1 queue")])]),
    ]

    private static let badge = DocBadge(text: "Working", tone: .ai)
    private static let rows = [SessionsDoc.Row(id: "s-1", mark: .logo("claude"), title: "hotel-prices", text: "Claude Code", state: badge)]
    private static let items = [ComputersDoc.Item(id: "c-1", title: "hotel-prices", text: "Linux", where: "This Mac", state: badge, session: "s-1", picture: "12"), .init(id: "c-2", title: "x", text: "", where: "This Mac", state: badge)]
    private static let chat = BridgeChat(
        id: "s-1", title: "hotel-prices", mark: .letters("HP"), state: badge,
        messages: [
            .init(id: "m-1", role: .user, text: "/plan go", at: Date(timeIntervalSince1970: 1_766_570_000)),
            .init(id: "m-2", role: .tool, tool: .init(name: "Bash", title: "Run the tests", text: "swift test", state: .running), at: Date(timeIntervalSince1970: 1_766_570_001.5)),
        ],
        older: "c-9", asks: .init(text: "May I run this?", options: [DocChoice(id: "1", label: "Yes")], where: "Answer in Racky"), ask: DocPrompt(placeholder: "Write to Claude", off: "Answer first"))
    private static let screen = BridgeChat(id: "s-2", title: "x", mark: .icon(.terminal), state: badge, messages: [], ask: DocPrompt(placeholder: "Write"), screen: "$ opencode")
    private static let cookie = BridgeCookie(name: "sid", value: "1", domain: ".portal.example", path: "/", expires: nil, httpOnly: true, secure: true, sameSite: .lax)

    /// Todo jeito de responder que `BridgeAnswer` tem.
    private static let answers: [(String, BridgeAnswer)] = [
        ("vault.get", .secret("rk")), ("vault.get", .noSecret(.missing)), ("vault.get", .noSecret(.locked)), ("vault.get", .noSecret(.denied)),
        ("vault.put", .vault(.ok)), ("vault.delete", .vault(.locked)), ("vault.unlock", .vault(.denied)),
        ("session.start", .session("s-1", terminal: "t-1", state: .working)), ("session.start", .session("s-1", terminal: "t-1", state: .asks, text: "Claude is waiting for you")),
        ("session.start", .sessionFailed("Claude Code is not installed.")),
        ("session.tell", .told(.typed)), ("session.tell", .told(.resumed)), ("session.tell", .told(.waits)), ("session.show", .done()), ("session.trust", .done()), ("session.end", .done()),
        ("chat.list", .sessions(rows)), ("chat.read", .chat(chat)), ("chat.read", .chat(screen)), ("chat.send", .sent), ("chat.stop", .done()),
        ("computers.start", .run("r-1")), ("computers.poll", .run(.starting, out: "")), ("computers.poll", .run(.running, out: "a\n")), ("computers.poll", .run(.done, out: "", code: 0)),
        ("computers.poll", .run(.failed, out: "", code: 1)), ("computers.poll", .run(.gone, out: "")), ("computers.stop", .done()), ("computers.list", .computers(items)), ("computers.picture", .picture("c-1.png")),
        ("window.sign_in", .cookies([cookie], agent: "Mozilla/5.0", at: "https://hotels.example/home")), ("window.sign_in", .closed), ("terminal.open", .done()), ("open", .done()), ("notify", .done()),
        ("person.confirm", .confirmed(true)), ("person.confirm", .confirmed(false)),
        ("chat.send", .failed("Claude is asking something.")), ("chat.send", .failed("Claude is asking something.", action: DocAction(id: "chat.show", label: "Open", icon: .terminal, args: ["session": session]))),
    ]

    private static let pushes: [BridgePush] = [
        .chat(chat), .chat(screen), .sessions(rows), .sessions([]), .computers(items),
        .status(.init(
            computers: 1,
            agents: [.init(id: .claude, title: "Claude Code", text: "Your Claude plan", state: .in), .init(id: .codex, title: "Codex", text: "Not installed", state: .missing)],
            rows: [.init(id: "s-1", mark: .logo("claude"), title: "Fix the tests")])),
        .session("s-1", .init(state: .working, text: "", said: "Done.")), .session("s-1", .init(state: .asks, text: "Claude is waiting for you", said: "", terminal: "t-1")),
    ]

    struct Said: Decodable { var ops: [String]; var pushes: [String]; var wrong: [String]; var refusals: [String] }

    /// Quem confere é o código do serviço, com as funções que ele usa de verdade.
    private static let program = """
        import json, logging, sys, types
        from racky.control import bridge
        from racky.control.server import Problem
        said, wrong, refusals = json.load(sys.stdin), [], []
        service = types.SimpleNamespace(_parts=types.SimpleNamespace(log=logging.getLogger("x")))
        logging.disable()
        for op, args in said["requests"].items():
            wrong.append(bridge._wrong(bridge.OPS[op].args, args, op) if op in bridge.OPS else f"{op}: not in the table")
        for op, body in said["answers"]:
            try:
                bridge.Bridge._value(service, op, body)
            except Problem as no:
                if body["ok"]:
                    wrong.append(f"{op} {body}: {bridge._wrong(bridge.OPS[op].value, body.get('value'), op)}")
                else:
                    refusals.append(" ".join([no.text, *([no.action["id"]] if no.action else [])]))
        for push in said["pushes"]:
            about = bridge._TOPIC.fullmatch(push["topic"])
            wrong.append(bridge._wrong(bridge.PUSHES[f"{about[1]}/<id>" if about else push["topic"]], push["doc"], push["topic"]))
        print(json.dumps({"ops": sorted(bridge.OPS), "pushes": sorted(bridge.PUSHES), "wrong": [one for one in wrong if one], "refusals": refusals}))
        """

    static func check() async throws -> Said {
        struct Asked: Encodable { let requests: [String: DocValue]; let answers: [[DocValue]]; let pushes: [BridgePush] }
        func value(_ one: some Encodable) throws -> DocValue { try JSONDecoder().decode(DocValue.self, from: JSONEncoder().encode(one)) }
        let asked = Asked(requests: requests, answers: try answers.map { [.text($0.0), try value($0.1)] }, pushes: pushes)
        let out = try await ExampleService.run(program, input: JSONEncoder().encode(asked))
        return try JSONDecoder().decode(Said.self, from: out)
    }
}
