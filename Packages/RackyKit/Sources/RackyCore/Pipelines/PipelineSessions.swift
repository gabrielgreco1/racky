import RackyProtocol
import Foundation

/// Uma sessão de agente como o app a vê agora.
public struct PipelineSessionLook: Equatable, Sendable {
    public var state: BridgePush.SessionState.State
    /// Por que está assim: o pedido que espera a pessoa, ou o que deu errado.
    public var text: String
    public var said: String
    public var agent: String
    /// O programa está rodando. Sem ele, um recado retoma a conversa.
    public var live: Bool
    /// Há texto pela metade no campo do agente.
    public var writing: Bool
    /// Foi o serviço que a abriu.
    public var ours: Bool

    public init(state: BridgePush.SessionState.State, text: String = "", said: String = "", agent: String, live: Bool, writing: Bool = false, ours: Bool = true) {
        self.state = state; self.text = text; self.said = said; self.agent = agent; self.live = live; self.writing = writing; self.ours = ours
    }

    /// Do que os avisos do agente e o processo dizem.
    public static func state(process: TerminalProcessState, activity: AgentActivity?) -> BridgePush.SessionState.State {
        switch process {
        case .exited, .killed, .interrupted, .containerStopped: return .ended
        case .failedToStart: return .failed
        case .notStarted, .launching, .running: break
        }
        switch activity {
        case nil, .starting, .unknown: return .starting
        case .idle, .done: return .idle
        case .working, .waitingOnSubagents: return .working
        case .needsInput, .blocked: return .asks
        case .failed: return .failed
        case .interrupted: return .ended
        }
    }
}

/// O que `session.*` precisa da janela. O id é o do terminal, em minúsculas: o mesmo que `RACKY_PANE_ID` diz ao comando `racky`.
@MainActor
public protocol PipelineSessionHost: AnyObject, Sendable {
    /// Abre em segundo plano e devolve o id.
    func open(_ start: BridgeRequest.SessionStart) async throws -> String
    func look(_ id: String) -> PipelineSessionLook?
    func looks() -> [String: PipelineSessionLook]
    func type(_ text: String, into id: String) async -> PipelineTyping
    /// Retoma a conversa de um terminal fechado com o recado como argumento.
    func resume(_ id: String, with text: String)
    func show(_ id: String) -> Bool
    func end(_ id: String) async
}

public enum PipelineTyping: Sendable, Equatable {
    case sent
    /// Nada foi escrito: tente de novo.
    case busy
    /// O texto está no campo, mas a pessoa mexeu ali ou ele não apareceu: ninguém aperta Enter por ela.
    case left
}

/// `session.start`, `tell`, `show` e `end` (`docs/pipelines/spec/06-servico.md`, "Ponte com o app") e o aviso `session/<id>` a cada mudança.
@MainActor
public final class PipelineSessions: PipelineBridgePart {
    private weak var host: (any PipelineSessionHost)?
    private let patience: Duration
    private let pushes: AsyncStream<BridgePush>.Continuation
    private let sending: Task<Void, Never>
    private var told: [String: BridgePush.SessionState] = [:]
    /// Abriram e não deram sinal: quase sempre o agente está perguntando algo que só o terminal mostra.
    private var silent: Set<String> = []
    /// Um recado por vez em cada terminal.
    private var turns: [String: Task<BridgeAnswer, Never>] = [:]

    /// - Parameter patience: quanto se espera por um sinal do agente. Menos que os 20 s do serviço.
    public init(host: any PipelineSessionHost, patience: Duration = .seconds(15), push: @escaping @Sendable @concurrent (BridgePush) async -> Void) {
        self.host = host
        self.patience = patience
        let (stream, continuation) = AsyncStream.makeStream(of: BridgePush.self)
        pushes = continuation
        sending = Task { for await one in stream { await push(one) } }
    }

    isolated deinit { sending.cancel() }

    @MainActor public func answer(_ operation: BridgeRequest.Operation, port: Int) async -> BridgeAnswer? {
        switch operation {
        case .sessionStart(let start): return await begin(start)
        case .sessionTell(let session, let text): return await queue(session, text)
        case .sessionShow(let session): return host?.show(session.lowercased()) == true ? .done() : Self.lost
        case .sessionEnd(let session):
            let id = session.lowercased()
            guard let look = host?.look(id) else { return .done() }  // já não existe: era isso que se queria
            guard look.ours else { return .failed("This session is yours. Only you can close it.") }
            await host?.end(id)
            return .done()
        default: return nil
        }
    }

    @MainActor public func current() async -> [BridgePush] {
        (host?.looks() ?? [:]).sorted { $0.key < $1.key }.map { id, look in
            let state = said(id, look)
            told[id] = state
            return .session(id, state)
        }
    }

    /// Alguma coisa mudou nas sessões: conta só o que ficou diferente.
    public func changed() {
        let looks = host?.looks() ?? [:]
        for (id, look) in looks {
            if look.state != .starting { silent.remove(id) }
            let state = said(id, look)
            guard told[id] != state else { continue }
            told[id] = state
            pushes.yield(.session(id, state))
        }
        for (id, last) in told where looks[id] == nil {
            told[id] = nil
            silent.remove(id)
            if last.state != .ended { pushes.yield(.session(id, .init(state: .ended, text: "", said: last.said, terminal: id))) }
        }
    }

    private func said(_ id: String, _ look: PipelineSessionLook) -> BridgePush.SessionState {
        let waits = look.state == .asks || silent.contains(id) && look.state == .starting
        return .init(state: waits ? .asks : look.state, text: waits ? Self.waiting(look.agent) : look.text, said: look.said, terminal: id)
    }

    static func waiting(_ agent: String) -> String { "\(agent) is waiting for you" }
    /// No Racky, a conversa de uma sessão é o terminal dela.
    static func open(_ id: String) -> DocAction { DocAction(id: "ui.open", label: "Open the session", args: ["topic": .text("chat/\(id)")]) }
    static let lost = BridgeAnswer.failed("This session is not in Racky any more.")

    // MARK: Abrir

    private func begin(_ start: BridgeRequest.SessionStart) async -> BridgeAnswer {
        guard let host else { return Self.lost }
        let id: String
        do { id = try await host.open(start) } catch let refusal as PipelineMac.Refusal { return .sessionFailed(refusal.text) } catch {
            return .sessionFailed(error.localizedDescription)
        }
        let look = await sign(from: id, until: .now + patience)
        switch look?.state {
        case .failed?, .ended?, nil: return .sessionFailed(look.map { $0.text.isEmpty ? "\($0.agent) closed before it began." : $0.text } ?? "The session was closed before it began.")
        case .working?: return .session(id, terminal: id, state: .working)
        case .idle? where look?.said.isEmpty == false: return .session(id, terminal: id, state: .working)  // já respondeu: o aviso que veio antes diz o resto
        case .asks?, .starting?, .idle?: return .session(id, terminal: id, state: .asks, text: Self.waiting(look?.agent ?? "The agent"))
        }
    }

    /// Espera o agente começar, perguntar, falhar ou sair. Com um pedido na mão, parado também é silêncio.
    private func sign(from id: String, until end: ContinuousClock.Instant) async -> PipelineSessionLook? {
        while ContinuousClock.now < end, !Task.isCancelled {
            guard let look = host?.look(id) else { return nil }
            if ![.starting, .idle].contains(look.state) || look.state == .idle && !look.said.isEmpty { return look }
            try? await Task.sleep(for: .milliseconds(50))
        }
        if host?.look(id)?.state == .starting {
            silent.insert(id)
            changed()
        }
        return host?.look(id)
    }

    // MARK: Falar

    /// Uma mensagem que a pessoa mandou pela página da conversa. Diferente do recado do serviço, não espera nem retoma nada sozinha: ela está olhando.
    public func send(_ text: String, to session: String) async -> BridgeAnswer {
        await queue(session, text) { id, text in
            guard let host = self.host, let look = host.look(id) else { return Self.lost }
            let open = Self.open(id)
            guard look.live else { return .failed("This session ended. Open it in Racky to continue.", action: open) }
            switch look.state {
            case .asks: return .failed("\(look.agent) is waiting for your answer. Answer it in its terminal first.", action: open)
            case .starting: return .failed("\(look.agent) is still starting. Try again in a moment.", action: open)
            case .ended: return .failed("This session ended. Open it in Racky to continue.", action: open)
            case .working, .idle, .failed: break
            }
            let answer = await self.tell(id, text)
            if case .failed(let why, nil) = answer { return .failed(why, action: open) }
            return .sent
        }
    }

    private func queue(_ session: String, _ text: String, _ work: ((String, String) async -> BridgeAnswer)? = nil) async -> BridgeAnswer {
        let id = session.lowercased(), before = turns[id]
        let turn = Task {
            _ = await before?.value
            if let work { return await work(id, text) }
            return await tell(id, text)
        }
        turns[id] = turn
        let answer = await withTaskCancellationHandler { await turn.value } onCancel: { turn.cancel() }
        if turns[id] == turn { turns[id] = nil }
        return answer
    }

    /// Espera o terminal ficar livre. O serviço guarda o recado que não chegou: dizer que chegou sem ter chegado o perderia.
    private func tell(_ id: String, _ text: String) async -> BridgeAnswer {
        let end = ContinuousClock.now + patience
        var last: PipelineSessionLook?
        while ContinuousClock.now < end, !Task.isCancelled {
            guard let host, let look = host.look(id) else { return Self.lost }
            last = look
            if !look.live {
                host.resume(id, with: text)
                let now = await sign(from: id, until: end)
                if let now, now.state == .failed || now.state == .ended { return .failed(now.text.isEmpty ? "\(look.agent) did not open again." : now.text) }
                return now == nil ? Self.lost : .told(.resumed)
            }
            if [.idle, .working, .failed].contains(look.state), !look.writing {
                switch await host.type(text, into: id) {
                case .sent: return .told(.typed)
                case .left: return .failed("The message is in the terminal of \(look.agent), not sent. Read it and press Return.")
                case .busy: break
                }
            }
            try? await Task.sleep(for: .milliseconds(100))
        }
        guard let last else { return Self.lost }
        if last.state == .asks { return .failed("\(last.agent) is waiting for your answer in its terminal. Answer it first.") }
        if last.writing { return .failed("There is a message you did not finish in the terminal of \(last.agent). Send it or clear it first.") }
        return .failed("\(last.agent) is not ready for a message yet. Open its terminal to see why.")
    }
}
