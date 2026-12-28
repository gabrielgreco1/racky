import RackyProtocol
import RackyStore
import AppKit
import Foundation
import Synchronization
import Testing

@testable import RackyCore
@testable import RackyPlatform
@testable import RackyUI

/// As sessões dos pipelines num terminal de verdade, com um agente de mentira que desenha o campo dele e grava o que recebeu.
/// Os avisos de estado, que no app vêm dos hooks, quem dá é o teste.
@MainActor
@Suite(.serialized, .tags(.integration), .timeLimit(.minutes(2)), .offscreenAppKit) struct PipelineSessionWindowTests {
    /// O que o serviço ouviu das sessões.
    private nonisolated final class Told: Sendable {
        private let kept = Mutex<[BridgePush.SessionState]>([])
        var last: BridgePush.SessionState? { kept.withLock { $0.last } }
        func add(_ one: BridgePush) { if case .session(_, let state) = one { kept.withLock { $0.append(state) } } }
    }

    @MainActor private final class Rig {
        let harness: DaemonHarness
        let root: URL
        let store: RackyStore
        let runtime: TerminalRuntime
        let workspace: WorkspaceModel
        let sidebar = SidebarModel()
        let attention: AttentionCoordinator
        let window: PipelineSessionWindow
        let part: PipelineSessions
        let told = Told()
        var clicked = false
        var forward = 0

        init(patience: Duration = .seconds(60)) async throws {
            root = URL(fileURLWithPath: "/tmp/rk-sessions-\(UUID().uuidString.prefix(8).lowercased())", isDirectory: true).resolvingSymlinksInPath()
            for folder in ["bin", "work", "home"] { try FileManager.default.createDirectory(at: root.appendingPathComponent(folder), withIntermediateDirectories: true) }
            let program = root.appendingPathComponent("bin/claude")
            try Data(Self.agent(log: root.appendingPathComponent("log").path).utf8).write(to: program)
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: program.path)
            harness = try DaemonHarness()
            try await harness.start()
            let root = root
            var setup = TerminalRuntime.Configuration(
                daemonHome: harness.home, daemonExecutable: rackydBinary(), stopDaemonOnQuit: false, appSocketPath: "/tmp/none.sock",
                loginEnvironment: { ["PATH": "\(root.path)/bin:/usr/bin:/bin", "HOME": root.path + "/home", "LANG": "en_US.UTF-8"] }, daemonFollowsApp: true)
            setup.pipeline = { launch, _, _ in PipelineInjection(mode: launch.mode, folder: launch.folder, ownFolder: true, helperPath: root.path + "/app/racky", repairs: root.path + "/repairs") }
            runtime = TerminalRuntime(configuration: setup, registry: nil, elements: nil)
            workspace = WorkspaceModel(runtime: runtime)
            store = try await RackyStore.open(paths: StorePaths(root: root.appendingPathComponent("store")))
            attention = AttentionCoordinator(notifier: RecordingNotificationCenter())
            window = PipelineSessionWindow(workspace: workspace, sidebar: sidebar, store: store, attention: attention)
            part = PipelineSessions(host: window, patience: patience, pause: .milliseconds(100)) { [told] in told.add($0) }
            window.bringForward = { [weak self] in self?.forward += 1 }
            window.wasClicked = { [weak self] _ in self?.clicked ?? false }
            workspace.sessionLookup = { [sidebar] in sidebar.session($0) }
            sidebar.onSelectionChange = { [workspace] in workspace.setSession($0) }
            sidebar.onSnapshot = { [workspace] in workspace.ingest($0) }
            workspace.addListener { [part] in part.changed() }
            attention.addListener { [part] in part.changed() }
            await workspace.attach(store: store)
            await sidebar.attach(store: store)
            _ = await part.current()  // o serviço ouve
        }

        var log: [String] { ((try? String(contentsOf: root.appendingPathComponent("log"), encoding: .utf8)) ?? "").split(separator: "\n").map(String.init) }

        func start(_ prompt: String = "Build it", mode: BridgeRequest.SessionStart.Mode = .build) async -> (answer: BridgeAnswer?, id: String) {
            let begin = BridgeRequest.SessionStart(pipeline: "hotel-prices", mode: mode, folder: root.path + "/work", title: "hotel-prices", provider: .claude, prompt: prompt)
            async let answer = part.answer(.sessionStart(begin), port: 1)
            try? await eventually("the agent started", timeout: .seconds(30)) { self.workspace.agentTerminals.contains { $0.currentRunID != nil } && !self.log.isEmpty }
            say(.working)
            return (await answer, workspace.agentTerminals.first?.id.uuidString.lowercased() ?? "")
        }

        /// O que um hook contaria.
        func say(_ activity: AgentActivity, _ last: String? = nil, reason: String? = nil, transcript: String? = nil) {
            guard let terminal = workspace.agentTerminals.first, let run = terminal.currentRunID else { Issue.record("no terminal"); return }
            attention.handle(.init(runID: run, terminalID: terminal.id, activity: activity, lastMessage: last, statusReason: reason, transcript: transcript))
        }

        func key(_ text: String) { runtime.existingEntry(for: workspace.agentTerminals[0].id)?.binding?.send(Array(text.utf8), origin: .key) }

        func finish() async {
            sidebar.detach()
            await runtime.client.stop()
            await harness.stop()
            try? FileManager.default.removeItem(at: root)
        }

        /// Desenha `❯ texto`, aceita colagem marcada, e grava cada mensagem mandada com Enter. `/ask` abre uma pergunta; `/bye` sai.
        private static func agent(log: String) -> String {
            """
            #!/usr/bin/python3 -I
            import os, sys, termios, tty
            if sys.argv[1:2] == ["--version"]: print("2.1.345 (Claude Code)"); sys.exit()
            if sys.argv[1:2] == ["--help"]: sys.exit()
            def note(text):
                with open(\(log.debugDescription), "a") as out: out.write(text.replace("\\n", "|") + "\\n")
            note("start " + sys.argv[-1])
            tty.setraw(0)
            os.write(1, b"\\x1b[?2004h")
            field, pasted, asking, data = "", False, False, b""
            def draw():
                text = "1. Yes" if asking else field.replace("\\n", "\\r\\n  ")
                os.write(1, ("\\x1b[2J\\x1b[H\\u276f " + text).encode())
            draw()
            while True:
                data += os.read(0, 4096)
                while data:
                    if data.startswith(b"\\x1b[200~"): pasted, data = True, data[6:]; continue
                    if data.startswith(b"\\x1b[201~"): pasted, data = False, data[6:]; continue
                    if data == b"\\x1b": note("stopped"); data = b""; continue
                    if data.startswith(b"\\x1b") and len(data) < 6: break
                    one, data = data[:1], data[1:]
                    if one == b"\\r" and not pasted:
                        note(("answered " if asking else "sent ") + field)
                        if field == "/bye": sys.exit()
                        asking, field = field == "/ask", ""
                    elif one == b"\\x15": field = ""
                    else: field += one.decode("latin1").replace("\\r", "\\n")
                draw()
            """
        }
    }

    private func tell(_ rig: Rig, _ id: String, _ text: String) async -> BridgeAnswer? { await rig.part.answer(.sessionTell(session: id, text: text), port: 1) }

    @Test func aSessionIsBornBehindAndAMessageIsTypedAndSent() async throws {
        let rig = try await Rig()
        let (answer, id) = await rig.start()
        #expect(answer == .session(id, terminal: id, state: .working))
        #expect(rig.log == ["start Build it"])
        #expect(rig.sidebar.selectedSession == nil && rig.forward == 0, "the person stays where they are")
        #expect(rig.window.look(id)?.ours == true)

        rig.say(.done, "The plan is ready.")
        #expect(rig.window.look(id) == PipelineSessionLook(state: .idle, said: "The plan is ready.", agent: "Claude Code", live: true))
        #expect(await tell(rig, id, "Add Slack\nand run it") == .told(.typed))
        try await eventually("sent once") { rig.log.last == "sent Add Slack|and run it" }

        #expect(await rig.part.answer(.sessionShow(session: id), port: 1) == .done())
        #expect(rig.sidebar.selectedSession != nil && rig.forward == 1)
        #expect(await rig.part.answer(.sessionEnd(session: id), port: 1) == .done())
        try await eventually("closed", timeout: .seconds(20)) { rig.window.look(id)?.state == .ended }
        await rig.finish()
    }

    @Test func aClickInTheAppBringsItToTheFront() async throws {
        let rig = try await Rig()
        rig.clicked = true
        _ = await rig.start(mode: .worker)
        #expect(rig.sidebar.selectedSession != nil && rig.forward == 1)
        await rig.finish()
    }

    /// Criou um pipeline: a página dele fica, com a conversa ao lado, e o terminal é o que aparece quando ela sai.
    @Test func theSessionOfANewPipelineIsChosenBehindItsPage() async throws {
        let rig = try await Rig()
        var left = 0
        rig.sidebar.onSelected = { _ in left += 1 }
        rig.window.uncover = { left += 1 }
        rig.clicked = true
        let (_, id) = await rig.start()
        #expect(rig.sidebar.selectedSession.map { rig.workspace.sessionID(of: rig.workspace.agentTerminals[0]) == $0 } == true)
        #expect(left == 0 && rig.forward == 0, "the page stays")
        #expect(rig.window.look(id)?.state == .working)
        await rig.finish()
    }

    @Test func whatThePersonIsWritingStaysTheirs() async throws {
        let rig = try await Rig(patience: .seconds(2))
        let (_, id) = await rig.start()
        rig.say(.done)
        rig.key("my half")
        #expect(await tell(rig, id, "From the service") == .told(.waits))
        try await eventually("the screen says why") { rig.told.last?.text.hasPrefix("There is a message you did not finish") == true }
        #expect(rig.told.last?.state == .asks)
        rig.key("\r")
        try await eventually("theirs, whole") { rig.log.last == "sent my half" }
        try await eventually("free again, and nobody asked") { rig.told.last?.state == .idle }
        #expect(await tell(rig, id, "From the service") == .told(.typed))
        try await eventually("ours, after") { rig.log.last == "sent From the service" }
        await rig.finish()
    }

    /// A pergunta aberta não avisou ninguém: só a tela a mostra, e o Enter do recado a responderia.
    @Test func anOpenQuestionIsNotAnswered() async throws {
        let rig = try await Rig(patience: .seconds(2))
        let (_, id) = await rig.start()
        rig.say(.working)
        rig.key("/ask\r")
        try await eventually("asking") { rig.log.last == "sent /ask" }
        try await Task.sleep(for: .milliseconds(300))
        #expect(await tell(rig, id, "From the service") == .told(.waits))
        try await Task.sleep(for: .milliseconds(500))
        #expect(rig.log.last == "sent /ask", "nobody answered for the person")
        #expect(rig.told.last?.state == .asks, "it still waits, though the agent never said that it asks")
        rig.key("\r")
        try await eventually("the person answered") { rig.told.last?.state == .working }
        await rig.finish()
    }

    /// A página da conversa: lê o arquivo que o agente disse que é o dele, escreve no terminal e para a resposta.
    @Test func thePageOfTheConversationReadsWritesAndStops() async throws {
        let rig = try await Rig()
        let (_, id) = await rig.start(), file = rig.root.appendingPathComponent("now.jsonl")
        try Data((#"{"type":"user","uuid":"u1","timestamp":"2026-12-24T14:00:00.000Z","message":{"role":"user","content":"Build it"}}"# + "\n").utf8).write(to: file)
        let chats = PipelineChats(
            host: rig.window, sessions: rig.part, claudeProjects: rig.root.appendingPathComponent("projects"), codexSessions: rig.root.appendingPathComponent("sessions"),
            status: { .init(computers: 0, agents: [], rows: []) }, push: { _ in })
        func read() async -> BridgeChat? {
            guard case .chat(let chat)? = await chats.answer(.chatRead(session: id, before: nil), port: 1) else { return nil }
            return chat
        }
        rig.say(.working)
        let early = await read()
        #expect(early?.messages.isEmpty == true && early?.screen?.contains("\u{276f}") == true, "no conversation yet: the terminal")
        rig.say(.working, transcript: file.path)
        let chat = await read()
        #expect(chat?.messages.map(\.text) == ["Build it"] && chat?.screen == nil && chat?.title == "hotel-prices")
        #expect(await chats.answer(.chatList, port: 1) == .sessions([
            .init(id: id, mark: .logo("claude"), title: "hotel-prices", text: "Claude Code, building hotel-prices", state: .init(text: "Working", tone: .ai)),
        ]))

        #expect(await chats.answer(.chatSend(session: id, text: "Add Slack\nand run it"), port: 1) == .sent)
        try await eventually("typed and sent") { rig.log.last == "sent Add Slack|and run it" }
        #expect(await chats.answer(.chatStop(session: id), port: 1) == .done())
        try await eventually("stopped") { rig.log.last == "stopped" }

        rig.key("/ask\r")
        try await eventually("asking") { rig.log.last == "sent /ask" }
        try await Task.sleep(for: .milliseconds(300))
        #expect(await chats.answer(.chatStop(session: id), port: 1) == .done())
        try await Task.sleep(for: .milliseconds(300))
        #expect(rig.log.last == "sent /ask", "an Esc would answer the question")
        rig.say(.needsInput(.permission), reason: "Wants to run: `make`")
        #expect(await read()?.asks?.text == "Claude Code wants to run: make")
        await rig.finish()
    }

    @Test func aClosedTerminalOpensAgainWithTheMessage() async throws {
        let rig = try await Rig()
        let (_, id) = await rig.start()
        rig.say(.done, "Done.")
        rig.key("/bye\r")
        try await eventually("closed", timeout: .seconds(20)) { rig.window.look(id)?.live == false }
        async let answer = tell(rig, id, "The test failed again")
        try await eventually("opened again", timeout: .seconds(30)) { rig.log.last == "start The test failed again" }
        try await eventually("a new run", timeout: .seconds(10)) { rig.window.look(id)?.state == .starting }
        rig.say(.working)
        #expect(await answer == .told(.resumed))
        await rig.finish()
    }
}
