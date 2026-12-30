import RackyProtocol
import Foundation
import Synchronization
import Testing

@testable import RackyCore

/// Os terminais que o teste muda à mão.
@MainActor final class NotedSessions: PipelineSessionHost {
    var all: [String: PipelineSessionLook] = [:]
    var opened: [BridgeRequest.SessionStart] = []
    var typed: [String] = []
    var resumed: [String] = []
    var shown: [String] = []
    var ended: [String] = []
    var refusal: PipelineMac.Refusal?
    var typing = PipelineTyping.sent
    /// Quantas vezes alguém olhou uma sessão, e quantas vezes o serviço foi embora.
    var looked = 0, rested = 0
    /// O que o terminal vira ao abrir e ao retomar.
    var next = PipelineSessionLook(state: .working, agent: "Claude Code", live: true)

    func open(_ start: BridgeRequest.SessionStart) async throws -> String {
        if let refusal { throw refusal }
        opened.append(start)
        all["t1"] = next
        return "t1"
    }
    func look(_ id: String) -> PipelineSessionLook? { all[id] }
    func looks() -> [String: PipelineSessionLook] { looked += 1; return all }
    func wake() async { looked += 1 }
    func rest() { rested += 1 }
    func type(_ text: String, into id: String) async -> PipelineTyping {
        if typing == .sent { typed.append(text) }
        return typing
    }
    func isFree(_ id: String) async -> Bool { all[id].map { [.idle, .working, .failed].contains($0.state) && !$0.writing } ?? false && typing == .sent }
    func resume(_ id: String, with text: String) { resumed.append(text); all[id] = next }
    func show(_ id: String) -> Bool { shown.append(id); return all[id] != nil }
    /// Os terminais parados na pergunta sobre a pasta.
    var trusting: Set<String> = []
    func asksTrust(_ id: String) async -> Bool { trusting.contains(id) }
    func trust(_ id: String) async -> Bool {
        guard trusting.remove(id) != nil else { return false }
        all[id]?.state = .working
        return true
    }
    func end(_ id: String) async { ended.append(id); all[id]?.state = .ended }
}

/// As sessões que o serviço abre e com quem fala, com uma janela de mentira.
@MainActor
@Suite(.timeLimit(.minutes(2))) struct PipelineSessionsTests {
    private final class Told: Sendable {
        private let kept = Mutex<[BridgePush]>([])
        var all: [BridgePush] { kept.withLock { $0 } }
        func add(_ one: BridgePush) { kept.withLock { $0.append(one) } }
    }

    private let desk = NotedSessions()
    private let told = Told()
    private func sessions(patience: Duration = .milliseconds(400)) -> PipelineSessions {
        PipelineSessions(host: desk, patience: patience, pause: .milliseconds(20)) { [told] in told.add($0) }
    }
    /// Com o serviço ouvindo.
    private func heard() async -> PipelineSessions {
        let part = sessions()
        _ = await part.current()
        return part
    }
    private let start = BridgeRequest.Operation.sessionStart(.init(pipeline: "hotel-prices", mode: .build, folder: "/tmp/x", title: "hotel-prices", provider: .claude, prompt: "Build it"))
    private func look(_ state: BridgePush.SessionState.State, live: Bool = true, writing: Bool = false, ours: Bool = true) -> PipelineSessionLook {
        PipelineSessionLook(state: state, agent: "Claude Code", live: live, writing: writing, ours: ours)
    }

    @Test func aSessionThatStartsWorkingSaysSo() async {
        #expect(await sessions().answer(start, port: 1) == .session("t1", terminal: "t1", state: .working))
        #expect(desk.opened.map(\.prompt) == ["Build it"] && desk.shown.isEmpty, "it is born in the background")
    }

    @Test func theFolderQuestionIsSaidAtOnceAndAnsweredWithoutTheTerminal() async {
        let part = sessions(patience: .seconds(20))
        _ = await part.current()
        desk.next = look(.starting)
        desk.trusting = ["t1"]
        let words = "Claude Code asks if it can work in this folder"
        #expect(await part.answer(start, port: 1) == .session("t1", terminal: "t1", state: .asks, text: words))
        #expect(await part.answer(.sessionTrust(session: "T1"), port: 1) == .done())
        #expect(desk.trusting.isEmpty && desk.shown.isEmpty)
        #expect(await part.current() == [.session("t1", .init(state: .working, text: "", said: "", terminal: "t1"))])
        desk.all["mine"] = look(.starting, ours: false)
        desk.trusting = ["mine"]
        #expect(await part.answer(.sessionTrust(session: "mine"), port: 1) == .failed("This session is yours. Answer it in its terminal."))
        #expect(desk.trusting == ["mine"])
    }

    @Test func silenceAndAQuestionBothWaitForThePerson() async throws {
        let part = sessions()
        desk.next = look(.starting)
        #expect(await part.answer(start, port: 1) == .session("t1", terminal: "t1", state: .asks, text: "Claude Code is waiting for you"))
        #expect(await part.current() == [.session("t1", .init(state: .asks, text: "Claude Code is waiting for you", said: "", terminal: "t1"))])
        desk.all["t1"] = look(.working)
        part.changed()
        try await until { told.all.last == .session("t1", .init(state: .working, text: "", said: "", terminal: "t1")) }
        desk.next = look(.asks)
        #expect(await part.answer(start, port: 1) == .session("t1", terminal: "t1", state: .asks, text: "Claude Code is waiting for you"))
    }

    @Test func aSessionThatDoesNotOpenSaysWhy() async {
        desk.next = PipelineSessionLook(state: .failed, text: "Claude Code is not installed.", agent: "Claude Code", live: false)
        #expect(await sessions().answer(start, port: 1) == .sessionFailed("Claude Code is not installed."))
        desk.next = look(.ended, live: false)
        #expect(await sessions().answer(start, port: 1) == .sessionFailed("Claude Code closed before it began."))
        desk.refusal = .init("Racky could not open a terminal. Try again.")
        #expect(await sessions().answer(start, port: 1) == .sessionFailed("Racky could not open a terminal. Try again."))
    }

    @Test func eachChangeIsToldOnceWithTheLastWords() async throws {
        let part = await heard()
        desk.all["t1"] = look(.working)
        part.changed()
        part.changed()
        desk.all["t1"] = PipelineSessionLook(state: .idle, said: "The plan is ready.", agent: "Claude Code", live: true)
        part.changed()
        desk.all["t1"] = nil
        part.changed()
        try await until { told.all.count == 3 }
        #expect(told.all == [
            .session("t1", .init(state: .working, text: "", said: "", terminal: "t1")), .session("t1", .init(state: .idle, text: "", said: "The plan is ready.", terminal: "t1")),
            .session("t1", .init(state: .ended, text: "", said: "The plan is ready.", terminal: "t1")),
        ])
    }

    @Test func aMessageIsTypedOrGoesWithTheConversationReopened() async {
        let part = sessions()
        desk.all["t1"] = look(.idle)
        #expect(await part.answer(.sessionTell(session: "T1", text: "Add Slack"), port: 1) == .told(.typed))
        desk.all["t1"] = look(.ended, live: false)
        #expect(await part.answer(.sessionTell(session: "t1", text: "Try again"), port: 1) == .told(.resumed))
        #expect(desk.typed == ["Add Slack"] && desk.resumed == ["Try again"])
        #expect(await part.answer(.sessionTell(session: "gone", text: "x"), port: 1) == .failed("This session is not in Racky any more."))
    }

    private enum Hold: CaseIterable { case writing, asks, starting, hidden }

    /// Nem por cima do que a pessoa escreve, nem no lugar da resposta dela. O recado não falha: a tela diz o que o segura, e quando o terminal fica livre o
    /// serviço ouve, e manda de novo.
    @Test(arguments: Hold.allCases) private func aBusyTerminalHoldsTheMessageUntilItIsFree(_ hold: Hold) async throws {
        let part = await heard()
        desk.all["t1"] = look(.idle)
        part.changed()
        var why = "There is a message you did not finish in the terminal of Claude Code. Send it or clear it first."
        switch hold {
        case .writing: desk.all["t1"] = look(.idle, writing: true)
        case .asks: desk.all["t1"] = look(.asks); why = "Claude Code is waiting for your answer in its terminal. Answer it first."
        case .starting: desk.all["t1"] = look(.starting); why = "Claude Code is not ready for a message yet. Open its terminal to see why."
        // Uma pergunta que só a tela mostra: o estado diz que está livre.
        case .hidden: desk.typing = .busy; why = "Claude Code is not ready for a message yet. Open its terminal to see why."
        }
        #expect(await part.answer(.sessionTell(session: "t1", text: "x"), port: 1) == .told(.waits))
        try await until { told.all.last == .session("t1", .init(state: .asks, text: why, said: "", terminal: "t1")) }
        try await Task.sleep(for: .milliseconds(100))
        part.changed()
        #expect(told.all.count == 2 && desk.typed.isEmpty && desk.resumed.isEmpty, "it waits, and says so once")
        #expect(await part.current() == [.session("t1", .init(state: .asks, text: why, said: "", terminal: "t1"))], "a service that opens now also knows")
        desk.all["t1"] = look(.idle)
        desk.typing = .sent
        try await until { told.all.last == .session("t1", .init(state: .idle, text: "", said: "", terminal: "t1")) }
        #expect(await part.answer(.sessionTell(session: "t1", text: "x"), port: 1) == .told(.typed))
        #expect(desk.typed == ["x"])
    }

    @Test func aMessageThatWasLeftInTheFieldIsNotSentAgain() async {
        let part = sessions()
        desk.all["t1"] = look(.idle)
        desk.typing = .left
        #expect(await part.answer(.sessionTell(session: "t1", text: "x"), port: 1) == .failed("The message is in the terminal of Claude Code, not sent. Read it and press Return."))
    }

    /// Quem espera o fim da vez, como um conserto, só conta o fim depois do começo.
    @Test func aTurnThatIsOverBeforeAnyoneLooksStillBegan() async throws {
        let part = await heard()
        desk.all["t1"] = look(.starting)
        part.changed()
        desk.all["t1"] = PipelineSessionLook(state: .idle, said: "Fixed.", agent: "Claude Code", live: true)
        part.changed()
        try await until { told.all.count == 3 }
        #expect(told.all.suffix(2) == [
            .session("t1", .init(state: .working, text: "", said: "", terminal: "t1")), .session("t1", .init(state: .idle, text: "", said: "Fixed.", terminal: "t1")),
        ])
    }

    @Test func onlySessionsOfTheServiceAreClosed() async {
        let part = sessions()
        desk.all = ["t1": look(.idle), "mine": look(.idle, ours: false)]
        #expect(await part.answer(.sessionEnd(session: "mine"), port: 1) == .failed("This session is yours. Only you can close it."))
        #expect(await part.answer(.sessionEnd(session: "t1"), port: 1) == .done())
        #expect(await part.answer(.sessionEnd(session: "gone"), port: 1) == .done())
        #expect(desk.ended == ["t1"])
        #expect(await part.answer(.sessionShow(session: "mine"), port: 1) == .done())
        #expect(await part.answer(.sessionShow(session: "gone"), port: 1) == .failed("This session is not in Racky any more."))
    }

    private func until(_ done: () -> Bool) async throws {
        for _ in 0 ..< 500 where !done() { try await Task.sleep(for: .milliseconds(10)) }
        #expect(done())
    }
}

// Folga para a máquina do GitHub, onde a suíte inteira divide três núcleos e um teste curto já esperou mais de um minuto.
@Suite(.timeLimit(.minutes(4))) struct CodexTurnTests {
    private func read(_ lines: [String]) -> CodexTurn {
        var turn = CodexTurn()
        for line in lines { turn.read(Data(line.utf8)) }
        return turn
    }

    @Test func theFileSaysWhoIsWorkingAndWhatWasSaid() {
        let started = #"{"type":"event_msg","payload":{"type":"task_started"}}"#
        let said = #"{"type":"event_msg","payload":{"type":"item_completed","item":{"type":"AgentMessage","content":[{"type":"Text","text":"Reading the site."}]}}}"#
        #expect(read([started, said]) == turn(true, "Reading the site."))
        #expect(read([started, said, #"{"type":"event_msg","payload":{"type":"task_complete","last_agent_message":"Done."}}"#]) == turn(false, "Done."))
        let limit = #"{"type":"event_msg","payload":{"type":"task_complete","last_agent_message":null,"error":{"message":"You’ve hit your usage limit.","codex_error_info":"usage_limit_exceeded"}}}"#
        let stopped = read([started, said, limit])
        #expect(!stopped.working && stopped.trouble == "You’ve hit your usage limit.")
        #expect(read([started, limit, started]).trouble.isEmpty)
        #expect(read([started, said, #"{"type":"event_msg","payload":{"type":"turn_aborted"}}"#]) == turn(false, "Reading the site."))
        #expect(read([#"{"type":"event_msg","payload":{"type":"user_message","message":"go"}}"#, #"{"type":"event_msg","payload":{"type":"agent_message","message":"Old."}}"#]) == turn(true, "Old."))
        #expect(read([#"{"type":"response_item","payload":{"type":"event_msg"}}"#, #"{"type":"event_msg","payload":{"type":"item_completed","item":{"type":"Reasoning"}}}"#, "{", "null"]) == CodexTurn())
    }

    @Test func theConversationIsFollowedInItsFile() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("rk-sessions-\(UUID())"), id = UUID.v7().uuidString.lowercased()
        defer { try? FileManager.default.removeItem(at: root) }
        let day = Calendar.current.dateComponents([.year, .month, .day], from: Date())
        let folder = root.appendingPathComponent(String(format: "%04d/%02d/%02d", day.year ?? 0, day.month ?? 0, day.day ?? 0))
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let file = folder.appendingPathComponent("rollout-2026-12-24T10-00-00-\(id).jsonl")
        try Data("{\"type\":\"event_msg\",\"payload\":{\"type\":\"task_started\"}}\n".utf8).write(to: file)
        var reader = CodexTurn.Reader(id, in: root)
        var turns = CodexTurn.follow(reader, every: .milliseconds(20)).makeAsyncIterator()
        #expect(await turns.next() == turn(true, ""))
        let isNew = reader.read()
        #expect(isNew && reader.hasRead && reader.turn == turn(true, ""))
        var rest = CodexTurn.follow(reader, every: .milliseconds(20)).makeAsyncIterator()
        let handle = try FileHandle(forWritingTo: file)
        try handle.seekToEnd()
        try handle.write(contentsOf: Data("{\"type\":\"event_msg\",\"payload\":{\"type\":\"task_complete\",\"last_agent_message\":\"Done.\"}}\n".utf8))
        try handle.close()
        #expect(await turns.next() == turn(false, "Done."))
        #expect(await rest.next() == turn(false, "Done."), "what was read before is not told again")
    }

    private func turn(_ working: Bool, _ said: String) -> CodexTurn {
        var turn = CodexTurn()
        turn.working = working; turn.said = said
        return turn
    }
}
