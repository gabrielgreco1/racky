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
    /// O serviço acabou de ligar: volta quando `looks()` já diz a verdade.
    func wake() async
    /// Ninguém mais ouve: nada fica lendo nem esperando.
    func rest()
    func type(_ text: String, into id: String) async -> PipelineTyping
    /// O agente aceita uma mensagem agora: ninguém está escrevendo e a tela não mostra uma pergunta.
    func isFree(_ id: String) async -> Bool
    /// Retoma a conversa de um terminal fechado com o recado como argumento.
    func resume(_ id: String, with text: String)
    func show(_ id: String) -> Bool
    /// O agente está parado perguntando se a pasta é de confiança.
    func asksTrust(_ id: String) async -> Bool
    /// A pessoa disse sim. `false` = a pergunta já não estava lá.
    func trust(_ id: String) async -> Bool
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
    private let pause: Duration
    private let pushes: AsyncStream<BridgePush>.Continuation
    private let sending: Task<Void, Never>
    private var told: [String: BridgePush.SessionState] = [:]
    /// O serviço está ouvindo. Sem ele, uma mudança nas sessões não olha nada.
    private var isHeard = false
    /// Conta as ligações e as quedas: um retrato que ficou para trás não religa nada.
    private var round = 0
    /// Abriram e não deram sinal: quase sempre o agente está perguntando algo que só o terminal mostra.
    private var silent: Set<String> = []
    /// Destes já se sabe o que é: a pergunta se a pasta é de confiança, que a pessoa responde no Racky.
    private var trusting: Set<String> = []
    /// O serviço guarda um recado para estes terminais. O texto diz à pessoa o que o segura.
    private var held: [String: String] = [:]
    /// Um recado por vez em cada terminal.
    private var turns: [String: Task<BridgeAnswer, Never>] = [:]

    /// - Parameters:
    ///   - patience: quanto se espera por um sinal do agente. Menos que os 20 s do serviço.
    ///   - pause: de quanto em quanto se olha um terminal ocupado que tem um recado esperando.
    public init(host: any PipelineSessionHost, patience: Duration = .seconds(15), pause: Duration = .seconds(1), push: @escaping @Sendable @concurrent (BridgePush) async -> Void) {
        self.host = host
        self.patience = patience
        self.pause = pause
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
        case .sessionTrust(let session):
            let id = session.lowercased()
            guard let look = host?.look(id) else { return Self.lost }
            guard look.ours else { return .failed("This session is yours. Answer it in its terminal.") }
            let said = await host?.trust(id) == true
            trusting.remove(id)
            if said { silent.remove(id) }
            changed()
            return .done()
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
        round += 1
        let mine = round
        await host?.wake()
        guard mine == round else { return [] }
        isHeard = true
        return (host?.looks() ?? [:]).sorted { $0.key < $1.key }.map { id, look in
            let state = said(id, look)
            told[id] = state
            return .session(id, state)
        }
    }

    @MainActor public func rest() async {
        round += 1
        isHeard = false
        held = [:]  // quem guarda os recados é o serviço, e ele manda de novo
        host?.rest()
    }

    /// Alguma coisa mudou nas sessões: conta só o que ficou diferente.
    public func changed() {
        guard isHeard else { return }
        let looks = host?.looks() ?? [:]
        for (id, look) in looks {
            if look.state != .starting { silent.remove(id); trusting.remove(id) }
            let state = said(id, look), last = told[id]
            guard last != state else { continue }
            told[id] = state
            // Trabalhou e parou entre dois olhares: quem espera o fim da vez precisa saber que ela começou.
            if let last, last.state != .working, state.state == .idle, !state.said.isEmpty, state.said != last.said {
                pushes.yield(.session(id, .init(state: .working, text: "", said: last.said, terminal: id)))
            }
            pushes.yield(.session(id, state))
        }
        for (id, last) in told where looks[id] == nil {
            told[id] = nil
            held[id] = nil
            silent.remove(id)
            trusting.remove(id)
            if last.state != .ended { pushes.yield(.session(id, .init(state: .ended, text: "", said: last.said, terminal: id))) }
        }
    }

    private func said(_ id: String, _ look: PipelineSessionLook) -> BridgePush.SessionState {
        if let why = held[id], look.live { return .init(state: .asks, text: why, said: look.said, terminal: id) }
        let waits = look.state == .asks || silent.contains(id) && look.state == .starting
        return .init(state: waits ? .asks : look.state, text: waits ? trusting.contains(id) ? Self.trust(look.agent) : Self.waiting(look.agent) : look.text, said: look.said, terminal: id)
    }

    /// O serviço conhece esta frase pelo fim, e põe ao lado dela o botão que manda `session.trust`.
    static func trust(_ agent: String) -> String { "\(agent) asks if it can work in this folder" }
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
        case .asks?, .starting?, .idle?:
            let agent = look?.agent ?? "The agent"
            return .session(id, terminal: id, state: .asks, text: trusting.contains(id) ? Self.trust(agent) : Self.waiting(agent))
        }
    }

    /// Espera o agente começar, perguntar, falhar ou sair. Com um pedido na mão, parado também é silêncio.
    private func sign(from id: String, until end: ContinuousClock.Instant) async -> PipelineSessionLook? {
        var next = ContinuousClock.now + pause
        while ContinuousClock.now < end, !Task.isCancelled {
            guard let look = host?.look(id) else { return nil }
            if look.state == .starting, ContinuousClock.now >= next {      // ela não avisa ninguém: só a tela a mostra
                if await host?.asksTrust(id) == true {
                    silent.insert(id)
                    trusting.insert(id)
                    changed()
                    return look
                }
                next = .now + pause
            }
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
            switch await self.tell(id, text) {
            case .done(.failed(let why, nil)), .busy(let why): return .failed(why, action: open)
            case .done: return .sent
            }
        }
    }

    private func queue(_ session: String, _ text: String, _ work: ((String, String) async -> BridgeAnswer)? = nil) async -> BridgeAnswer {
        let id = session.lowercased(), before = turns[id]
        let turn = Task {
            _ = await before?.value
            if let work { return await work(id, text) }
            switch await tell(id, text) {
            case .done(let answer): return answer
            case .busy(let why): return Task.isCancelled ? .told(.waits) : hold(id, why)  // cancelado = o serviço já não espera
            }
        }
        turns[id] = turn
        let answer = await withTaskCancellationHandler { await turn.value } onCancel: { turn.cancel() }
        if turns[id] == turn { turns[id] = nil }
        return answer
    }

    /// O serviço guarda o recado e manda de novo quando o terminal ficar livre: só o app vê isso, então é ele que avisa.
    private func hold(_ id: String, _ why: String) -> BridgeAnswer {
        let isNew = held.updateValue(why, forKey: id) == nil
        changed()
        if isNew {
            Task { [weak self, pause] in
                repeat { try? await Task.sleep(for: pause) } while await self?.isStillBusy(id) == true
            }
        }
        return .told(.waits)
    }

    private func isStillBusy(_ id: String) async -> Bool {
        guard let host, held[id] != nil, host.look(id)?.live == true, await !host.isFree(id) else {
            held[id] = nil
            changed()
            return false
        }
        return true
    }

    private enum Delivery {
        case done(BridgeAnswer)
        /// Nada foi escrito, e só a pessoa libera o terminal.
        case busy(String)
    }

    /// Dizer que chegou sem ter chegado perderia o recado.
    private func tell(_ id: String, _ text: String) async -> Delivery {
        let end = ContinuousClock.now + patience
        var last: PipelineSessionLook?
        while ContinuousClock.now < end, !Task.isCancelled {
            guard let host, let look = host.look(id) else { return .done(Self.lost) }
            last = look
            if !look.live {
                host.resume(id, with: text)
                let now = await sign(from: id, until: end)
                if let now, now.state == .failed || now.state == .ended { return .done(.failed(now.text.isEmpty ? "\(look.agent) did not open again." : now.text)) }
                return .done(now == nil ? Self.lost : .told(.resumed))
            }
            if look.state == .asks { return .busy("\(look.agent) is waiting for your answer in its terminal. Answer it first.") }
            if look.writing { return .busy("There is a message you did not finish in the terminal of \(look.agent). Send it or clear it first.") }
            if look.state != .starting {
                switch await host.type(text, into: id) {
                case .sent: return .done(.told(.typed))
                case .left: return .done(.failed("The message is in the terminal of \(look.agent), not sent. Read it and press Return."))
                case .busy: break
                }
            }
            try? await Task.sleep(for: .milliseconds(100))
        }
        return last.map { .busy("\($0.agent) is not ready for a message yet. Open its terminal to see why.") } ?? .done(Self.lost)
    }
}
