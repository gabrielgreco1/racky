import RackyPlatform
import RackyProtocol
import Foundation

/// O terminal de um agente como a página da conversa precisa dele.
public struct PipelineChatLook: Equatable, Sendable {
    public var id: String
    public var title: String
    /// O que ele faz e onde: "Claude Code, building hotel-prices".
    public var text: String
    public var session: PipelineSessionLook
    /// O que ele pergunta, nas palavras do aviso dele; "" = só o terminal mostra.
    public var question: String
    public var place: ConversationPlace
    /// Quando ele avisou que está como está.
    public var since: Date?

    public init(id: String, title: String, text: String, session: PipelineSessionLook, question: String = "", place: ConversationPlace, since: Date? = nil) {
        self.id = id; self.title = title; self.text = text; self.session = session; self.question = question; self.place = place; self.since = since
    }

    public static func text(agent: String, launch: PipelineLaunch?, folder: String) -> String {
        switch launch?.mode {
        case .build: "\(agent), building \(launch?.pipeline ?? "")"
        case .repair: "\(agent), fixing \(launch?.pipeline ?? "")"
        case .worker: "\(agent), helping with \(launch?.pipeline ?? "")"
        case nil: "\(agent) in \((folder as NSString).lastPathComponent)"
        }
    }
}

@MainActor
public protocol PipelineChatHost: AnyObject, Sendable {
    /// Os agentes rodando, o mais novo primeiro.
    func chats() -> [PipelineChatLook]
    /// Qualquer sessão de agente, também a que já acabou.
    func chat(_ id: String) -> PipelineChatLook?
    func screen(of id: String) async -> String?
    /// Para o que o agente está fazendo, como o Esc no terminal dele.
    func interrupt(_ id: String) async
}

/// `chat.*` e o que o app conta das conversas: `chat/<id>`, `sessions` e `status` (`docs/pipelines/spec/06-servico.md`).
/// A conversa é a do arquivo que o Claude Code e o Codex escrevem; dos outros agentes vai o que o terminal mostra.
@MainActor
public final class PipelineChats: PipelineBridgePart {
    private weak var host: (any PipelineChatHost)?
    private let sessions: PipelineSessions
    private let claudeProjects: URL, codexSessions: URL
    private let pace: Duration
    private let status: @MainActor () async -> BridgePush.AppStatus
    private let push: @Sendable @concurrent (BridgePush) async -> Void
    private let teller: PipelineTeller
    private var files: [String: (place: ConversationPlace, file: ConversationFile)] = [:]
    private var looks: [String: PipelineChatLook] = [:]
    /// Olha os arquivos enquanto o serviço ouve.
    private var reading: Task<Void, Never>?
    private var isHeard = false

    /// - Parameter sessions: quem escreve nos terminais; uma fila só para cada um.
    public init(
        host: any PipelineChatHost, sessions: PipelineSessions, claudeProjects: URL, codexSessions: URL, pace: Duration = .milliseconds(500),
        status: @escaping @MainActor () async -> BridgePush.AppStatus, push: @escaping @Sendable @concurrent (BridgePush) async -> Void
    ) {
        self.host = host; self.sessions = sessions; self.claudeProjects = claudeProjects; self.codexSessions = codexSessions; self.pace = pace; self.status = status
        self.push = push
        teller = PipelineTeller(push: push)
    }

    isolated deinit { reading?.cancel() }

    @MainActor public func answer(_ operation: BridgeRequest.Operation, port: Int) async -> BridgeAnswer? {
        switch operation {
        case .chatList: return .sessions(await rows())
        case .chatRead(let session, let before):
            guard let look = host?.chat(session.lowercased()) else { return PipelineSessions.lost }
            guard let before else { return .chat(await document(look)) }
            guard let page = await older(look, before) else { return .failed("There is nothing here.") }
            return .chat(document(look, page, screen: nil))
        case .chatSend(let session, let text): return await sessions.send(text, to: session)
        case .chatStop(let session):
            guard let look = host?.chat(session.lowercased()) else { return PipelineSessions.lost }
            if look.session.state == .asks { return .failed("\(look.session.agent) is waiting for your answer. Answer it in its terminal first.", action: PipelineSessions.open(look.id)) }
            if look.session.state == .working { await host?.interrupt(look.id) }
            return .done()
        default: return nil
        }
    }

    @MainActor public func current() async -> [BridgePush] {
        isHeard = true
        var all: [BridgePush] = [.sessions(await rows()), .status(await status())]
        for look in host?.chats() ?? [] {
            looks[look.id] = look
            all.append(.chat(await document(look)))
        }
        for one in all { await teller.told(one) }
        reading?.cancel()
        // Só depois do retrato, para nenhuma leitura contar o que ele já conta; e só se ninguém foi embora enquanto ele era feito.
        reading = !isHeard ? nil : Task { [weak self, pace] in
            for beat in 0... {
                try? await Task.sleep(for: pace)
                if Task.isCancelled { return }
                await self?.look(again: beat % 4 == 0)
            }
        }
        return all
    }

    @MainActor public func rest() async {
        isHeard = false
        reading?.cancel()
        reading = nil
        files = [:]
        looks = [:]
        await teller.rest()
    }

    /// Alguma coisa mudou nas sessões, nos computadores ou nos logins.
    public func changed() {
        guard isHeard else { return }
        let now = Dictionary((host?.chats() ?? []).map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
        for (id, look) in now where looks[id] != look { tell(id) }
        for id in looks.keys where now[id] == nil {
            // Quem estava com a página aberta vê que a sessão fechou.
            Task {
                if let look = host?.chat(id) { await push(.chat(await document(look))) }
                files[id] = nil
                await teller.forget("chat/\(id)")
            }
        }
        looks = now
        tellRows()
        Task {
            await teller.changed("status") { [weak self] in (await self?.status()).map(BridgePush.status) }
        }
    }

    // MARK: Contar

    private func tellRows() {
        Task { await teller.changed("sessions") { [weak self] in (await self?.rows()).map(BridgePush.sessions) } }
    }

    private func tell(_ id: String) {
        Task {
            await teller.changed("chat/\(id)") { [weak self] in
                guard let self, let look = await host?.chat(id) else { return nil }
                return .chat(await document(look))
            }
        }
    }

    /// Um arquivo que cresce não avisa ninguém; e a tela de quem não tem arquivo, também não.
    private func look(again screens: Bool) async {
        for look in host?.chats() ?? [] {
            let before = files[look.id]?.file.page
            let page = await page(of: look)
            if page != before || page == nil && screens { tell(look.id) }
            if page?.stopped != before?.stopped { tellRows() }
        }
    }

    private func rows() async -> [SessionsDoc.Row] {
        // Um Claude Code interrompido só conta isso no arquivo.
        for look in host?.chats() ?? [] where files[look.id] == nil { _ = await page(of: look) }
        return (host?.chats() ?? []).map {
            .init(id: $0.id, mark: Self.mark($0.place.provider), title: $0.title, text: $0.text, state: badge($0, files[$0.id]?.file.page))
        }
    }

    // MARK: A conversa

    private func document(_ look: PipelineChatLook) async -> BridgeChat {
        let page = await page(of: look)
        // Sem arquivo ainda, o agente pode estar pedindo login ou se confia na pasta: só a tela conta.
        let screen = page == nil && look.session.live ? await host?.screen(of: look.id) : nil
        return document(look, page ?? ConversationPage(), screen: screen)
    }

    private func document(_ look: PipelineChatLook, _ page: ConversationPage, screen: String?) -> BridgeChat {
        let agent = look.session.agent, asks = look.session.state == .asks
        let off: String? = switch look.session.state {
        case .asks: "Answer the question first."
        case .starting: "\(agent) is starting."
        case _ where !look.session.live: "This session ended. Open it in Racky to continue."
        case .working, .idle, .failed, .ended: nil
        }
        return BridgeChat(
            id: look.id, title: look.title, mark: Self.mark(look.place.provider), state: badge(look, page), messages: page.messages, older: page.older,
            asks: asks ? .init(text: Self.question(look), where: "Answer in Racky") : nil, ask: .init(placeholder: "Write to \(agent)", off: off),
            screen: screen.map { String($0.suffix(ConversationParser.longest)) })
    }

    /// nil = este agente não tem conversa em arquivo, ou ela ainda não começou.
    private func page(of look: PipelineChatLook) async -> ConversationPage? {
        guard [.claude, .codex].contains(look.place.provider) else { return nil }
        let place = look.place, claude = claudeProjects, codex = codexSessions
        let known = files[look.id].flatMap { $0.place == place ? $0.file : nil }
        let now = await BlockingIOBridge.run {
            var file = known ?? ConversationFile.find(place, claudeProjects: claude, codexSessions: codex).map { ConversationFile(path: $0, provider: place.provider) }
            _ = file?.refresh()
            return file
        }
        files[look.id] = now.map { (place, $0) }
        return now?.page
    }

    private func older(_ look: PipelineChatLook, _ cursor: String) async -> ConversationPage? {
        _ = await page(of: look)
        guard let file = files[look.id]?.file else { return nil }
        return await BlockingIOBridge.run { file.older(cursor) }
    }

    // MARK: Palavras

    /// O Claude Code interrompido não avisa que parou: quem conta é o arquivo dele.
    private func badge(_ look: PipelineChatLook, _ page: ConversationPage?) -> DocBadge {
        // Voltou a trabalhar depois disso: o arquivo é que ainda não foi lido.
        let stopped = page?.stopped == true && look.since.map { $0.timeIntervalSince1970 <= page?.messages.last?.at ?? 0 } ?? true
        return switch look.session.state {
        case .working where !stopped: .init(text: "Working", tone: .ai)
        case .asks: .init(text: "Waiting for you", tone: .info)
        case .starting: .init(text: "Starting", tone: .neutral)
        case .failed: .init(text: "Something went wrong", tone: .bad)
        case .ended: .init(text: "Closed", tone: .neutral)
        case .working, .idle: .init(text: "Finished", tone: .neutral)
        }
    }

    public static func mark(_ provider: TerminalProvider) -> DocMark {
        switch provider {
        case .claude: .logo("claude")
        case .codex: .logo("codex")
        case .opencode, .shell, .custom: .icon(.terminal)
        }
    }

    /// "Wants to run: `make`" vira "Claude Code wants to run: make".
    static func question(_ look: PipelineChatLook) -> String {
        let said = look.question.replacing("`", with: "")
        guard !said.isEmpty else { return "\(look.session.agent) is asking you something in its terminal." }
        return said.hasPrefix("Wants to ") ? "\(look.session.agent) w\(said.dropFirst())" : said
    }
}

extension BridgePush.AppStatus.Agent {
    /// O que se sabe do login de um agente neste Mac.
    public init(_ id: DocAgent, _ state: Login) {
        self.init(id: id, title: id == .claude ? "Claude Code" : "Codex", text: id == .claude ? "Your Claude plan" : "Your ChatGPT plan", state: state)
    }
}
