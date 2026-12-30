import RackyProtocol
import Foundation
import Synchronization
import Testing

@testable import RackyCore

private let claudeID = "0b6c1f8e-3f0a-4d57-9f0e-6f3a5a1c2d10", codexID = "01a2a890-ed80-7d30-8a54-2f4f0c9d1e22"

/// Uma casa de mentira com as conversas gravadas dos dois programas.
private struct Home: ~Copyable {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent("rk-chat-\(UUID().uuidString)", isDirectory: true)
    var claude: URL { root.appendingPathComponent("projects") }
    var codex: URL { root.appendingPathComponent("sessions") }
    var claudeFile: URL { claude.appendingPathComponent("-work-hotel-prices/\(claudeID).jsonl") }
    var codexFile: URL { codex.appendingPathComponent("2026/12/24/rollout-2026-12-24T15-00-00-\(codexID).jsonl") }

    init(claude lines: String = LaunchFixtures.text("claude-conversation.jsonl")) throws {
        for (file, text) in [(claudeFile, lines), (codexFile, LaunchFixtures.text("codex-conversation.jsonl"))] {
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
            try Data(text.utf8).write(to: file)
        }
    }
    deinit { try? FileManager.default.removeItem(at: root) }
}

private func add(_ text: String, to file: URL) throws {
    let handle = try FileHandle(forWritingTo: file)
    defer { try? handle.close() }
    try handle.seekToEnd()
    try handle.write(contentsOf: Data(text.utf8))
}

private func said(_ n: Int, _ text: String) -> String {
    #"{"type":"assistant","isSidechain":false,"uuid":"m\#(n)","timestamp":"2026-12-24T16:00:00.000Z","message":{"id":"msg_n\#(n)","role":"assistant","content":[{"type":"text","text":"\#(text)"}]}}"# + "\n"
}

@Suite(.timeLimit(.minutes(1))) struct ConversationFileTests {
    private func lines(_ page: ConversationPage) -> [String] {
        page.messages.map { one in
            guard let tool = one.tool else { return "\(one.role.rawValue): \(one.text ?? "")" }
            return "\(tool.state.rawValue): \(tool.title) | \(tool.text ?? "-") | \(tool.out ?? "-")"
        }
    }

    @Test func aClaudeConversationReadsAsThePersonSawIt() throws {
        let home = try Home()
        var file = ConversationFile(path: home.claudeFile.path, provider: .claude)
        let read1 = file.refresh()
        #expect(read1)
        #expect(lines(file.page) == [
            "user: /racky-pipelines Build hotel-prices",
            "assistant: I will read the site first.",
            "ok: Check the pipeline | racky pipeline check hotel-prices | 12 checks passed",
            "bad: Read missing.py | /work/hotel-prices/missing.py | File does not exist.",
            "assistant: The file is not there.\n\nI will **write** it.",
            "user: It should look like this\n(1 picture)",
            "running: Used boxes reserve | racky | -",
            "note: Stopped by you",
        ])
        #expect(file.page.older == nil)
        #expect(file.page.stopped)
    }

    @Test func aCodexConversationReadsAsThePersonSawIt() throws {
        let home = try Home()
        var file = ConversationFile(path: home.codexFile.path, provider: .codex)
        let read2 = file.refresh()
        #expect(read2)
        #expect(lines(file.page) == [
            "user: Fix the hotel-prices pipeline",
            "assistant: I will look at the logs.",
            "bad: Ran a command | racky pipeline logs hotel-prices | 404 for /rooms",
            "ok: Changed source.py | /work/hotel-prices/source.py | -",
            "ok: Used pipeline check | racky | 12 checks passed",
            "assistant: The address changed. It works again.",
        ])
    }

    @Test func theFileIsFollowedWhileItGrows() throws {
        let home = try Home()
        var file = ConversationFile(path: home.claudeFile.path, provider: .claude)
        let read3 = file.refresh()
        #expect(read3)
        let read4 = file.refresh()
        #expect(!read4, "nothing new")
        let line = said(1, "Written.")
        try add(String(line.prefix(60)), to: home.claudeFile)
        let read5 = file.refresh()
        #expect(!read5, "half a line is not a message")
        try add(String(line.dropFirst(60)), to: home.claudeFile)
        let read6 = file.refresh()
        #expect(read6)
        #expect(file.page.messages.last?.text == "Written.")
        #expect(!file.page.stopped, "it went on")
        try Data(said(2, "A new conversation.").utf8).write(to: home.claudeFile)
        let read7 = file.refresh()
        #expect(read7)
        #expect(lines(file.page) == ["assistant: A new conversation."])
    }

    @Test func olderPagesReachTheFirstMessageAndRepeatNothing() throws {
        let filler = String(repeating: "x", count: 6_000)  // passa da janela de 1 MB
        let home = try Home(claude: (0 ..< 520).map { said($0, "\($0) \(filler)") }.joined())
        var file = ConversationFile(path: home.claudeFile.path, provider: .claude)
        let read8 = file.refresh()
        #expect(read8)
        var seen = file.page.messages, cursor = file.page.older
        #expect(seen.last?.id == "m519")
        var pages = 1
        while let at = cursor, pages < 20 {
            #expect(at.wholeMatch(of: /[!-~]{1,200}/) != nil)
            let page = try #require(file.older(at))
            #expect(page.messages.count <= 200)
            seen = page.messages + seen
            cursor = page.older
            pages += 1
        }
        #expect(seen.map(\.id) == (0 ..< 520).map { "m\($0)" })
        #expect(file.older("\(codexID):10") == nil, "a page of another conversation")
    }

    @Test func aToolThatEndedOnTheNextPageStillShowsItsResult() throws {
        let home = try Home()
        var file = ConversationFile(path: home.claudeFile.path, provider: .claude)
        let read9 = file.refresh()
        #expect(read9)
        let text = LaunchFixtures.text("claude-conversation.jsonl")
        let answer = try #require(text.range(of: #""tool_use_id":"toolu_1""#))
        let start = text[..<answer.lowerBound].lastIndex(of: "\n").map { text.index(after: $0) } ?? text.startIndex
        let page = try #require(file.older("\(claudeID):\(text[..<start].utf8.count)"))
        #expect(lines(page).last == "ok: Check the pipeline | racky pipeline check hotel-prices | 12 checks passed")
    }

    @Test func aConversationIsFoundByItsIdOrByWhereTheAgentSaidItIs() throws {
        let home = try Home()
        func find(_ place: ConversationPlace) -> String? { ConversationFile.find(place, claudeProjects: home.claude, codexSessions: home.codex) }
        #expect(find(.init(provider: .claude, id: claudeID, folder: "/work/hotel-prices")) == home.claudeFile.path)
        #expect(find(.init(provider: .claude, id: claudeID, folder: "/moved"))?.hasSuffix("\(claudeID).jsonl") == true)
        #expect(find(.init(provider: .codex, id: codexID, folder: "/work"))?.hasSuffix("\(codexID).jsonl") == true)
        #expect(find(.init(provider: .claude, id: codexID, transcript: home.claudeFile.path, folder: "/")) == home.claudeFile.path)
        #expect(find(.init(provider: .claude, id: "../../etc/passwd", folder: "/")) == nil)
    }

    @Test func theConversationsListKnowsTheCurrentCodex() throws {
        let home = try Home()
        let history = ConversationHistory(claudeProjects: home.claude, codexSessions: home.codex)
        let codex = try #require(history.scan(cwds: nil).conversations.first { $0.provider == .codex })
        #expect(codex.title == "Fix the hotel-prices pipeline")
        #expect(history.transcript(of: codex).map(\.text) == ["Fix the hotel-prices pipeline", "I will look at the logs.", "The address changed. It works again."])
    }
}

/// A conversa que a página da web lê e escreve, com terminais de mentira.
@MainActor
@Suite(.timeLimit(.minutes(2))) struct PipelineChatsTests {
    final class Desk: PipelineChatHost {
        let notes: NotedSessions
        var place: [String: ConversationPlace] = [:]
        var question = ""
        var screens: [String: String] = [:]
        var interrupted: [String] = []
        /// Quando o agente avisou que está como está.
        var since: Date?
        init(_ notes: NotedSessions) { self.notes = notes }
        func chats() -> [PipelineChatLook] { notes.looked += 1; return place.keys.sorted().compactMap(chat) }
        func chat(_ id: String) -> PipelineChatLook? {
            guard let look = notes.all[id], let place = place[id] else { return nil }
            return PipelineChatLook(id: id, title: "hotel-prices", text: "\(look.agent), building hotel-prices", session: look, question: question, place: place, since: since)
        }
        func screen(of id: String) async -> String? { screens[id] }
        func interrupt(_ id: String) async { interrupted.append(id) }
    }
    final class Told: Sendable {
        private let kept = Mutex<[BridgePush]>([])
        var all: [BridgePush] { kept.withLock { $0 } }
        func add(_ one: BridgePush) { kept.withLock { $0.append(one) } }
    }

    private let notes = NotedSessions(), told = Told(), desk: Desk
    init() { desk = Desk(notes) }

    private func part(_ home: borrowing Home) -> PipelineChats {
        let sessions = PipelineSessions(host: notes, patience: .milliseconds(300)) { _ in }
        return PipelineChats(
            host: desk, sessions: sessions, claudeProjects: home.claude, codexSessions: home.codex, pace: .milliseconds(20),
            status: { .init(computers: 0, agents: [], rows: []) }) { [told] in told.add($0) }
    }
    private func look(_ state: BridgePush.SessionState.State, agent: String = "Claude Code", live: Bool = true) -> PipelineSessionLook {
        PipelineSessionLook(state: state, agent: agent, live: live)
    }
    private func claude(_ state: BridgePush.SessionState.State) {
        notes.all["t1"] = look(state)
        desk.place["t1"] = .init(provider: .claude, id: claudeID, folder: "/work/hotel-prices")
    }
    private func read(_ part: PipelineChats, _ id: String = "t1", before: String? = nil) async throws -> BridgeChat {
        guard case .chat(let chat)? = await part.answer(.chatRead(session: id, before: before), port: 1) else { throw Late(what: "a conversation") }
        return chat
    }

    @Test func thePageReadsTheConversation() async throws {
        let home = try Home(), part = part(home)
        claude(.idle)
        let chat = try await read(part)
        #expect(chat.messages.count == 8 && chat.mark == .logo("claude"))
        #expect(chat.state == .init(text: "Finished", tone: .neutral))
        #expect(chat.ask == .init(placeholder: "Write to Claude Code"))
        #expect(await part.answer(.chatList, port: 1) == .sessions([
            .init(id: "t1", mark: .logo("claude"), title: "hotel-prices", text: "Claude Code, building hotel-prices", state: .init(text: "Finished", tone: .neutral)),
        ]))
        #expect(await part.answer(.chatRead(session: "gone", before: nil), port: 1) == PipelineSessions.lost)
    }

    @Test func anotherAgentShowsItsTerminal() async throws {
        let home = try Home(), part = part(home)
        notes.all["t1"] = look(.working, agent: "OpenCode")
        desk.place["t1"] = .init(provider: .opencode, id: nil, folder: "/work")
        desk.screens["t1"] = "> thinking"
        let chat = try await read(part)
        #expect(chat.messages.isEmpty && chat.screen == "> thinking" && chat.mark == .icon(.terminal))
    }

    @Test func aQuestionIsAnsweredInTheTerminalOnly() async throws {
        let home = try Home(), part = part(home)
        claude(.asks)
        desk.question = "Wants to run: `make`"
        let chat = try await read(part)
        #expect(chat.asks?.text == "Claude Code wants to run: make" && chat.ask.off == "Answer the question first.")
        for operation in [BridgeRequest.Operation.chatSend(session: "t1", text: "yes"), .chatStop(session: "t1")] {
            guard case .failed(let why, let action)? = await part.answer(operation, port: 1) else { Issue.record("it went through"); return }
            #expect(why.contains("waiting for your answer") && action?.id == "ui.open")
        }
        #expect(notes.typed.isEmpty && desk.interrupted.isEmpty)
    }

    @Test func messagesAreTypedOneAtATimeAndStopInterrupts() async throws {
        let home = try Home(), part = part(home)
        claude(.working)
        async let first = part.answer(.chatSend(session: "t1", text: "one"), port: 1)
        async let second = part.answer(.chatSend(session: "T1", text: "two"), port: 1)
        #expect(await [first, second] == [.sent, .sent])
        #expect(notes.typed.sorted() == ["one", "two"])
        #expect(await part.answer(.chatStop(session: "t1"), port: 1) == .done())
        #expect(desk.interrupted == ["t1"])
        notes.all["t1"] = look(.idle)
        #expect(await part.answer(.chatStop(session: "t1"), port: 1) == .done())
        #expect(desk.interrupted == ["t1"], "nothing to stop")
        notes.all["t1"] = look(.ended, live: false)
        guard case .failed? = await part.answer(.chatSend(session: "t1", text: "three"), port: 1) else { Issue.record("it went through"); return }
        #expect(notes.resumed.isEmpty && notes.typed.count == 2)
    }

    @Test func whatTheAgentWritesReachesThePageOnce() async throws {
        let home = try Home(), part = part(home)
        claude(.working)
        #expect(await part.current().map(\.topic) == ["sessions", "status", "chat/t1"])
        part.changed()
        let looked = notes.looked
        try await until { notes.looked > looked + 4 }
        #expect(told.all.isEmpty, "nothing changed")
        try add(said(1, "Written."), to: home.claudeFile)
        let told = told
        try await eventually("the message on the page") {
            told.all.contains { if case .chat(let chat) = $0 { chat.messages.last?.text == "Written." } else { false } }
        }
        try await eventually("it went on after a stop") {
            told.all.contains { if case .sessions(let rows) = $0 { rows.first?.state.text == "Working" } else { false } }
        }
        notes.all["t1"] = look(.idle)
        part.changed()
        try await eventually("the state on the page") {
            told.all.contains { if case .sessions(let rows) = $0 { rows.first?.state.text == "Finished" } else { false } }
        }
        #expect(told.all.count { $0.topic == "status" } == 0)
    }

    /// O arquivo conta que a pessoa parou o agente; se ele avisou depois disso que trabalha, está trabalhando, por mais que o arquivo demore.
    @Test func anAgentThatWorksAgainIsNotFinished() async throws {
        let home = try Home(), part = part(home)
        claude(.working)
        #expect(try await read(part).state.text == "Finished", "it was stopped, and only the file says so")
        desk.since = .distantPast
        #expect(try await read(part).state.text == "Finished")
        desk.since = Date()
        #expect(try await read(part).state.text == "Working")
    }

    private func until(_ done: () -> Bool) async throws {
        for _ in 0 ..< 2_000 where !done() { try await Task.sleep(for: .milliseconds(10)) }
        #expect(done())
    }
}

/// Quem nunca abriu Pipelines não paga por eles: sem o serviço ouvindo, nada olha as sessões nem os arquivos delas.
@MainActor
@Suite(.timeLimit(.minutes(2))) struct PipelineQuietTests {
    private let notes = NotedSessions()

    @Test func nothingIsLookedAtUntilTheServiceListensAndAfterItLeaves() async throws {
        let home = try Home(), desk = PipelineChatsTests.Desk(notes), isUp = Mutex(false)
        let service = try await FakePipelineService { request in
            guard isUp.withLock({ $0 }) else { return .cut }
            return request.method == "GET" ? .lines([#"{"ping": 1}"#]) : .whole(#"{"ok": true}"#)
        }
        let bridge = PipelineBridgeHost(), asked = Mutex(0)
        let sessions = PipelineSessions(host: notes, pause: .milliseconds(20)) { await bridge.push($0) }
        let chats = PipelineChats(
            host: desk, sessions: sessions, claudeProjects: home.claude, codexSessions: home.codex, pace: .milliseconds(20),
            status: { asked.withLock { $0 += 1 }; return .init(computers: 0, agents: [], rows: []) }) { await bridge.push($0) }
        await bridge.use([sessions, chats])
        let port = service.port, client = PipelineClient { PipelineEndpoint(port: port, key: "k") }
        let serving = Task { await bridge.serve(client, port: port) {} }
        defer { serving.cancel(); service.stop() }

        /// O que o serviço ouviu de um assunto, por ordem.
        @Sendable func heard(_ topic: String) -> [String] {
            service.requests.filter { $0.path == "/api/bridge/push" }.map { $0.body.replacing("\\/", with: "/") }.filter { $0.contains(#""\#(topic)""#) }
        }
        func change(_ state: BridgePush.SessionState.State) {
            notes.all["t1"] = PipelineSessionLook(state: state, agent: "Claude Code", live: true)
            desk.place["t1"] = .init(provider: .claude, id: claudeID, folder: "/work/hotel-prices")
            sessions.changed()
            chats.changed()
        }
        /// Muda tudo e dá tempo de sobra para quem estivesse olhando.
        func isQuiet() async throws -> Bool {
            let looked = notes.looked, before = asked.withLock { $0 }
            for state in [BridgePush.SessionState.State.working, .asks, .idle] {
                change(state)
                try add(said(Int.random(in: 1 ... 1_000_000), "More."), to: home.claudeFile)
                try await Task.sleep(for: .milliseconds(100))
            }
            return notes.looked == looked && asked.withLock { $0 } == before
        }

        #expect(try await isQuiet(), "nobody opened Pipelines")
        #expect(notes.looked == 0)

        change(.working)
        isUp.withLock { $0 = true }
        try await eventually("it hears how things are") { heard("session/t1").last?.contains("working") == true && !heard("chat/t1").isEmpty }
        change(.idle)
        try await eventually("and what changes") { heard("session/t1").last?.contains("idle") == true }

        isUp.withLock { $0 = false }
        service.hangUp()
        try await eventually("everyone rests") { await MainActor.run { notes.rested == 1 } }
        try await eventually("nothing is left halfway") {
            let one = await MainActor.run { notes.looked }
            try? await Task.sleep(for: .milliseconds(100))
            return await MainActor.run { notes.looked } == one
        }
        #expect(try await isQuiet(), "the service left")

        let before = heard("session/t1").count
        change(.asks)
        isUp.withLock { $0 = true }
        try await eventually("it starts from what is true now") { heard("session/t1").count > before }
        #expect(heard("session/t1")[before].contains("asks"), "not from what it was when it left")
    }
}
