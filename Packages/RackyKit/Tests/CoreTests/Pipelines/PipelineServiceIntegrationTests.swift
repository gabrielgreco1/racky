import RackyPlatform
import Foundation
import Testing

@testable import RackyCore

/// O serviço de verdade (`runtime/pipelines/start.py`) do começo ao fim: o app o liga, responde a cada pedido dele com o cofre e a janela de
/// mentira, o `racky pipeline` de verdade conversa com ele, e o app o encerra.
@Suite(.serialized, .tags(.integration), .timeLimit(.minutes(3)), .enabled(if: ExampleService.python != nil, "needs Python 3.11 or newer"))
struct PipelineServiceIntegrationTests {
    @Test func fromStartToFinish() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try RealService.copy(to: house.source)
        let window = NotedMac(), environment = house.environment.filter { $0.key != "RACKY_CONTROL_DEV" }
        let server = PipelineServer(try house.setup())
        let hub = AppSockHub(socketPath: house.home.path + "/run/app.sock", providers: [PipelineServiceProvider(server: server, home: house.home)])
        try await hub.start()
        let desk = NotedSessions()
        let sessions = await PipelineSessions(host: desk) { await server.bridge.push($0) }
        let page = await PipelineChatsTests.Desk(desk), projects = house.home.appendingPathComponent("claude/-tmp-x", isDirectory: true)
        try FileManager.default.createDirectory(at: projects, withIntermediateDirectories: true)
        try Data(LaunchFixtures.text("claude-conversation.jsonl").utf8).write(to: projects.appendingPathComponent("0b6c1f8e-3f0a-4d57-9f0e-6f3a5a1c2d10.jsonl"))
        await MainActor.run { page.place["t1"] = .init(provider: .claude, id: "0b6c1f8e-3f0a-4d57-9f0e-6f3a5a1c2d10", folder: "/tmp/x") }
        let chats = await PipelineChats(
            host: page, sessions: sessions, claudeProjects: projects.deletingLastPathComponent(), codexSessions: house.home.appendingPathComponent("codex"),
            status: { .init(computers: 1, agents: [.init(.claude, .in), .init(.codex, .missing)], rows: []) }) { await server.bridge.push($0) }
        let seen = ComputerRow(snapshot: .init(name: "hotels-1", state: .inUse, display: "on_demand", control: .agent, proxy: "direct", url: "https://hotels.example/rooms"), thumbnail: Data([1, 2, 3]))
        let computers = PipelineComputers(home: house.home, scheduler: { nil }, agents: { [PipelineComputerLook(seen, agent: "Codex", inCloud: false, session: "t1")].compactMap { $0 } }) { await server.bridge.push($0) }
        await server.attach([PipelineVault(try await house.vault()), PipelineMac(host: window, home: house.home) { environment }, sessions, computers, chats])
        #expect(!FileManager.default.fileExists(atPath: house.home.path + "/pipelines/service.json"), "nothing runs before someone asks")

        // O comando de um agente liga o serviço pelo app, e o seguinte fala direto com ele.
        let help = try await RealService.command(["--help"], house)
        #expect(help.code == 0 && help.out.contains("racky pipeline") && help.err.isEmpty, "\(help)")
        #expect(PipelineServiceDoor.find(home: house.home) != nil)
        let home = try await server.client.home()
        for path in ["", "connections", PipelineClient.address(of: "hotel-prices", view: "steps"), PipelineClient.address(of: "hotel-prices", view: "where")] {
            let (page, answer) = try await URLSession.shared.data(from: try await server.client.page(path))
            #expect((answer as? HTTPURLResponse)?.statusCode == 200 && String(decoding: page.prefix(15), as: UTF8.self).lowercased() == "<!doctype html>", "\(path)")
        }
        #expect(home.needs.isEmpty)

        // Cada linha da tabela, pedida pelo próprio serviço.
        func ask(_ op: String, _ args: String = "{}") async throws -> String { try await RealService.command(["ask-app", op, args], house).out.trimmingCharacters(in: .newlines) }
        let secret = #"{"name": "pipeline:stripe"}"#
        #expect(try await ask("vault.get", secret) == #"{"state": "missing"}"#)
        #expect(try await ask("vault.put", #"{"name": "pipeline:stripe", "value": "rk_1", "label": "Stripe"}"#) == #"{"state": "locked"}"#)
        #expect(await house.keychain.loadCount == 0)
        #expect(try await ask("vault.unlock") == #"{"state": "ok"}"#)
        #expect(try await ask("vault.put", #"{"name": "pipeline:stripe", "value": "rk_1", "label": "Stripe"}"#) == #"{"state": "ok"}"#)
        #expect(try await ask("vault.get", secret) == #"{"value": "rk_1"}"#)
        #expect(try await ask("vault.delete", secret) == #"{"state": "ok"}"#)
        #expect(try await ask("person.confirm", #"{"title": "Create 9 things in AWS", "lines": ["1 queue"]}"#) == #"{"ok": true}"#)
        #expect(try await ask("open", #"{"url": "https://hotels.example/"}"#) == "null")
        #expect(try await ask("open", #"{"url": "http://localhost:1/"}"#) == "Racky does not open this address.")
        #expect(try await ask("open", #"{"path": "/etc/hosts", "line": 1}"#) == "Racky only opens files of your pipelines.")
        #expect(try await ask("notify", #"{"title": "Fix ready", "text": "hotel-prices", "open": "home"}"#) == "null")
        #expect(try await ask("terminal.open", #"{"title": "Sign in to Azure", "program": "az", "args": ["login"]}"#).contains("is not on this Mac"))
        let begin = #"{"pipeline": "hotel-prices", "mode": "build", "folder": "/tmp/x", "title": "hotel-prices", "provider": "claude", "prompt": "Build it"}"#
        let born = try await ask("session.start", begin)
        #expect(born.contains(#""session": "t1""#) && born.contains(#""state": "working""#), "\(born)")
        #expect(try await ask("session.tell", #"{"session": "t1", "text": "Add Slack"}"#) == #"{"how": "typed"}"#)
        let talk = try await ask("chat.read", #"{"session": "t1"}"#)
        #expect(talk.contains(#""text": "/racky-pipelines Build hotel-prices""#) && talk.contains(#""out": "12 checks passed""#), "\(talk)")
        #expect(try await ask("chat.list").contains(#""text": "Claude Code, building hotel-prices""#))
        #expect(try await ask("chat.send", #"{"session": "t1", "text": "And Slack"}"#) == #"{"sent": true}"#)
        #expect(try await ask("chat.stop", #"{"session": "t1"}"#) == "null")
        #expect(try await ask("session.show", #"{"session": "t1"}"#) == "null")
        #expect(try await ask("session.end", #"{"session": "t1"}"#) == "null")
        #expect(try await ask("session.show", #"{"session": "gone"}"#) == "This session is not in Racky any more.")
        await #expect(desk.opened.map(\.prompt) == ["Build it"])
        let list = try await ask("computers.list")
        #expect(list.contains(#""text": "Codex, opening hotels.example""#) && list.contains(#""where": "This Mac""#), "\(list)")
        #expect(try await ask("computers.start", #"{"pipeline": "hotel-prices", "folder": "/etc", "argv": ["ls"], "hosts": [], "seconds": 5}"#) == "Racky could not open the folder of this step.")
        let enter = #"{"title": "Sign in to Hotels", "address": "https://hotels.example/", "hosts": ["hotels.example"]}"#
        #expect(try await ask("window.sign_in", enter) == #"{"state": "closed"}"#)
        await window.set(signed: ([.init(name: "sid", value: "v", domain: "hotels.example", path: "/", expires: nil, httpOnly: true, secure: true, sameSite: .lax)], agent: "Racky", at: ""))
        #expect(try await ask("window.sign_in", enter).contains(#""agent": "Racky""#))
        await #expect(window.pages.map(\.absoluteString) == ["https://hotels.example/"])
        await #expect(window.asked.map { $0.prefix(16) } == ["Create 9 things ", "Sign in to Hotel", "Sign in to Hotel"])
        await #expect(window.notices == ["Fix ready | hotel-prices | home"])

        let place = try await server.endpoint(), log = try String(contentsOf: house.home.appendingPathComponent("pipelines/service.log"), encoding: .utf8)
        #expect(!log.contains(place.key) && !log.contains("rk_1"))
        await server.stop()
        #expect(PipelineServiceDoor.find(home: house.home) == nil, "the lock is free: the next Racky can start")
        await hub.stop()
    }
}

/// `runtime/pipelines` como o app o leva, com um comando a mais: `ask-app <op> <json>` pede pela ponte e imprime a resposta. Uma peça que ainda
/// não foi escrita entra vazia, só nesta cópia.
private enum RealService {
    static func copy(to source: URL) throws {
        let files = FileManager.default, runtime = PipelineExamples.runtime
        for name in ["racky", "web"] { try files.copyItem(at: runtime.appendingPathComponent(name), to: source.appendingPathComponent(name)) }
        for (name, kind) in ["harness": "Harness", "fix": "Fix"] {
            let file = source.appendingPathComponent("racky/control/\(name).py")
            if !files.fileExists(atPath: file.path) { try Data("class \(kind):\n    def __init__(self, parts):\n        pass\n".utf8).write(to: file) }
        }
        try files.copyItem(at: runtime.appendingPathComponent("start.py"), to: source.appendingPathComponent("real.py"))
        try Data(#"""
            import json, runpy, sys
            from pathlib import Path
            here = Path(__file__).resolve().parent
            sys.path.insert(0, str(here))
            from racky.control.cli import Cli
            from racky.control.server import Problem
            run = Cli.run
            def more(self, args, cwd, terminal, who):
                if args[:1] != ["ask-app"]:
                    return run(self, args, cwd, terminal, who)
                try:
                    return {"out": json.dumps(self.parts.bridge.ask(args[1], json.loads(args[2]))) + "\n", "err": "", "code": 0}
                except Problem as problem:
                    return {"out": problem.text + "\n", "err": "", "code": 1}
            Cli.run = more
            runpy.run_path(str(here / "real.py"), run_name="__main__")
            """#.utf8).write(to: source.appendingPathComponent("start.py"))
    }

    static func command(_ arguments: [String], _ house: PipelineHouse) async throws -> RackyPipelineCommand { try await RackyPipelineCommand.run(arguments, home: house.home) }
}
