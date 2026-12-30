import Foundation

// O que o serviço pede ao app e o que o app responde e empurra: as tabelas `OPS` e `PUSHES` de `runtime/pipelines/racky/control/bridge.py`, que
// mandam nestes tipos. Aqui a leitura é exigente: um pedido incompleto não vira um pedido parecido.

/// Uma linha de `GET /api/bridge`.
public struct BridgeRequest: Decodable, Equatable, Sendable, CustomStringConvertible {
    public enum Operation: Equatable, Sendable {
        /// Só `vaultUnlock` pode abrir um diálogo do macOS: a pessoa clicou em "Unlock". Os outros três respondem `locked` e pronto.
        case vaultGet(name: String)
        case vaultPut(name: String, value: String, label: String)
        case vaultDelete(name: String)
        case vaultUnlock
        case sessionStart(SessionStart)
        case sessionTell(session: String, text: String)
        case sessionShow(session: String)
        case sessionTrust(session: String)
        case sessionEnd(session: String)
        case chatList
        case chatRead(session: String, before: String?)
        case chatSend(session: String, text: String)
        case chatStop(session: String)
        case computersStart(ComputerStart)
        /// `after`: quantos bytes de `out` (UTF-8) já foram.
        case computersPoll(run: String, after: Int)
        case computersStop(run: String)
        case computersList
        case computersPicture(id: String)
        case windowSignIn(title: String, address: URL, hosts: [String])
        case terminalOpen(title: String, program: CloudProgram, args: [String])
        /// Um site, ou uma página deste Mac (`http://localhost:<porta>`). Quem abre confere que a porta é a do serviço; `*.localhost` só em
        /// desenvolvimento. O mesmo vale para `windowSignIn`.
        case openPage(URL)
        case openFile(path: String, line: Int?)
        case notify(title: String, text: String, open: PipelineTopic?)
        case personConfirm(title: String, lines: [String])
        /// Não dá para fazer: pedido novo demais ou incompleto. Responda com `BridgeAnswer.unknown`.
        case unknown
    }

    public struct SessionStart: Decodable, Equatable, Sendable {
        /// `build` constrói, `repair` conserta numa cópia, `worker` é um trabalhador de outro agente (07-agentes.md).
        public enum Mode: String, Decodable, Sendable { case build, repair, worker }
        public var pipeline: String
        public var mode: Mode
        public var folder: String
        public var title: String
        public var provider: DocAgent
        public var prompt: String
    }

    public struct ComputerStart: Decodable, Equatable, Sendable {
        public var pipeline: String
        public var folder: String
        public var argv: [String]
        public var hosts: [String]
        public var seconds: Double
        /// Credenciais do trabalho, que entram no computador pelo ambiente e nunca por `argv`.
        public var secretEnv: [String: String]?
    }

    /// Os únicos programas que o serviço pode abrir num terminal: cada um faz o login oficial da nuvem dele.
    public enum CloudProgram: String, Decodable, Sendable { case aws, gcloud, az }

    public var id: String
    public var name: String
    public var operation: Operation

    public init(from decoder: any Decoder) throws {
        let line = try DocReader(decoder)
        id = try line.need("id")
        name = try line.need("op")
        operation = (try? Self.operation(name, line)) ?? .unknown
    }

    /// O nome e nada mais: `vault.put` leva um segredo.
    public var description: String { "\(name) \(id)" }

    private static func operation(_ name: String, _ line: DocReader) throws -> Operation {
        switch name {
        case "chat.list": return .chatList
        case "computers.list": return .computersList
        case "vault.unlock": return .vaultUnlock
        case "session.start": return .sessionStart(try line.need("args"))
        case "computers.start": return .computersStart(try line.need("args"))
        default: break
        }
        let args = try line.inside("args")
        switch name {
        case "vault.get": return .vaultGet(name: try args.need("name"))
        case "vault.put": return .vaultPut(name: try args.need("name"), value: try args.need("value"), label: try args.need("label"))
        case "vault.delete": return .vaultDelete(name: try args.need("name"))
        case "session.tell": return .sessionTell(session: try args.need("session"), text: try args.need("text"))
        case "session.show": return .sessionShow(session: try args.need("session"))
        case "session.trust": return .sessionTrust(session: try args.need("session"))
        case "session.end": return .sessionEnd(session: try args.need("session"))
        case "chat.read": return .chatRead(session: try args.need("session"), before: try args.sure("before"))
        case "chat.send": return .chatSend(session: try args.need("session"), text: try args.need("text"))
        case "chat.stop": return .chatStop(session: try args.need("session"))
        case "computers.poll": return .computersPoll(run: try args.need("run"), after: try args.need("after"))
        case "computers.stop": return .computersStop(run: try args.need("run"))
        case "computers.picture": return .computersPicture(id: try args.need("id"))
        case "window.sign_in":
            return .windowSignIn(title: try args.need("title"), address: try page("address", args), hosts: try args.need("hosts"))
        case "terminal.open": return .terminalOpen(title: try args.need("title"), program: try args.need("program"), args: try args.need("args"))
        case "open":
            if let path = try args.sure("path", as: String.self) { return .openFile(path: path, line: try args.sure("line")) }
            return .openPage(try page("url", args))
        case "notify": return .notify(title: try args.need("title"), text: try args.need("text"), open: args.maybe("open", as: String.self).flatMap(PipelineTopic.init))
        case "person.confirm": return .personConfirm(title: try args.need("title"), lines: try args.need("lines"))
        default: return .unknown
        }
    }

    private static func page(_ key: DocKey, _ args: DocReader) throws -> URL {
        let text: String = try args.need(key)
        if let site = URL(webPage: text) { return site }
        guard let url = URL(string: text), url.scheme == "http", let host = url.host(), host.wholeMatch(of: /localhost|127\.0\.0\.1|\[?::1\]?|[a-z0-9.-]+\.localhost/) != nil
        else { throw args.wrong(key, "only a site, or a page of this Mac") }
        return url
    }
}

/// O que o app responde a um pedido, uma vez só: `{"ok": true, "value"}` ou `{"ok": false, "error"}`. O serviço confere o formato: uma resposta de
/// outro pedido é recusada, então cada pedido tem a sua aqui embaixo. `done()` serve aos que só querem saber que deu certo.
public enum BridgeAnswer: Encodable, Equatable, Sendable {
    case done(DocValue = .null)
    /// Resposta de `chat.list`, `computers.list` e `chat.read`.
    case sessions([SessionsDoc.Row])
    case computers([ComputersDoc.Item])
    case chat(BridgeChat)
    case cookies([BridgeCookie], agent: String, at: String)
    /// A frase vai para a tela, com o botão se houver.
    case failed(String, action: DocAction? = nil)

    public static let unknown = Self.failed("Update Racky to do this.")

    /// `vault.get`.
    public static func secret(_ value: String) -> Self { .done(.object(["value": .text(value)])) }
    /// `vault.get` sem o segredo. `missing` = não existe. `locked` = o Keychain ainda não foi lido e ninguém clicou. `denied` = a pessoa disse não
    /// ao macOS.
    public enum Unread: String, Sendable { case missing, locked, denied }
    public static func noSecret(_ why: Unread) -> Self { state(why.rawValue) }
    /// `vault.put`, `vault.delete` (`ok` também quando não existia) e `vault.unlock`.
    public enum Vault: String, Sendable { case ok, locked, denied }
    public static func vault(_ state: Vault) -> Self { Self.state(state.rawValue) }

    /// `session.start`. `asks` = o agente está esperando a pessoa no terminal, ou não deu sinal em 15 s.
    public enum Started: String, Sendable { case working, asks }
    public static func session(_ id: String, terminal: String, state: Started, text: String? = nil) -> Self {
        .done(.object(["session": .text(id), "terminal": .text(terminal), "state": .text(state.rawValue), "text": text.map(DocValue.text) ?? .null]))
    }
    public static func sessionFailed(_ text: String) -> Self { .done(.object(["state": .text("failed"), "text": .text(text)])) }

    /// `session.tell`. `waits` = o terminal está ocupado e nada foi escrito: `session/<id>` diz por quê, e quando ele ficar livre o serviço manda de novo.
    public enum Told: String, Sendable { case typed, resumed, waits }
    public static func told(_ how: Told) -> Self { .done(.object(["how": .text(how.rawValue)])) }
    /// `chat.send`.
    public static let sent = Self.done(.object(["sent": .flag(true)]))
    /// `person.confirm`.
    public static func confirmed(_ yes: Bool) -> Self { .done(.object(["ok": .flag(yes)])) }

    /// `computers.start`.
    public static func run(_ id: String) -> Self { .done(.object(["run": .text(id)])) }
    /// `computers.poll`. `gone` = este Mac não sabe mais dessa corrida.
    public enum Run: String, Sendable { case starting, running, done, failed, gone }
    public static func run(_ state: Run, out: String, code: Int? = nil) -> Self {
        .done(.object(["state": .text(state.rawValue), "out": .text(out), "code": code.map(DocValue.whole) ?? .null]))
    }
    /// `computers.picture`: o nome de um PNG ou JPEG em `$RACKY_HOME/pipelines/tmp/`, nunca um caminho. Quem apaga é o serviço.
    public static func picture(_ file: String) -> Self { .done(.object(["file": .text(file)])) }

    /// `window.sign_in`: a pessoa fechou a janela sem entrar. Quando entrou, `cookies`: só os dos `hosts` pedidos, o nome com que a janela se
    /// apresentou ao site, e a página em que a pessoa estava no fim.
    public static let closed = state("closed")

    private static func state(_ word: String) -> Self { .done(.object(["state": .text(word)])) }

    public func encode(to encoder: any Encoder) throws {
        struct Signed: Encodable { let cookies: [BridgeCookie]; let agent, at: String }
        struct Refusal: Encodable { let text: String; let action: DocAction }
        var box = encoder.container(keyedBy: DocKey.self)
        if case .failed(let text, let action) = self {
            try box.encode(false, forKey: "ok")
            if let action { try box.encode(Refusal(text: text, action: action), forKey: "error") } else { try box.encode(text, forKey: "error") }
            return
        }
        try box.encode(true, forKey: "ok")
        switch self {
        case .done(let value): try box.encode(value, forKey: "value")
        case .sessions(let rows): try box.encode(["rows": rows], forKey: "value")
        case .computers(let items): try box.encode(["items": items], forKey: "value")
        case .chat(let chat): try box.encode(chat, forKey: "value")
        case .cookies(let cookies, let agent, let at): try box.encode(Signed(cookies: cookies, agent: agent, at: at), forKey: "value")
        case .failed: break
        }
    }
}

/// Um cookie como o Playwright o guarda (`storage_state`).
public struct BridgeCookie: Encodable, Equatable, Sendable {
    public enum SameSite: String, Encodable, Sendable { case strict = "Strict", lax = "Lax", none = "None" }
    public var name: String
    public var value: String
    public var domain: String
    public var path: String
    /// Segundos desde 1970; -1 = até fechar o navegador.
    public var expires: Double
    public var httpOnly: Bool
    public var secure: Bool
    public var sameSite: SameSite

    public init(name: String, value: String, domain: String, path: String, expires: Date?, httpOnly: Bool, secure: Bool, sameSite: SameSite) {
        self.name = name; self.value = value; self.domain = domain; self.path = path; self.expires = expires?.timeIntervalSince1970 ?? -1
        self.httpOnly = httpOnly; self.secure = secure; self.sameSite = sameSite
    }

    public init(_ cookie: HTTPCookie) {
        // Sem regra escrita, o WebKit manda o cookie em qualquer pedido.
        let rule: SameSite = cookie.sameSitePolicy == .sameSiteStrict ? .strict : cookie.sameSitePolicy == .sameSiteLax || !cookie.isSecure ? .lax : .none
        self.init(
            name: cookie.name, value: cookie.value, domain: cookie.domain, path: cookie.path, expires: cookie.isSessionOnly ? nil : cookie.expiresDate, httpOnly: cookie.isHTTPOnly,
            secure: cookie.isSecure, sameSite: rule)
    }

    /// Um navegador mandaria este cookie a algum destes endereços? A mesma regra de `racky/connect/cookies.py`: `*.` vale para o que vem antes do domínio.
    public func reaches(_ hosts: [String]) -> Bool {
        let whole = domain.hasPrefix("."), domain = (whole ? String(domain.dropFirst()) : domain).lowercased()
        /// Um número de IP não tem subdomínio.
        func under(_ host: String, _ base: String) -> Bool { host.hasSuffix(".\(base)") && host.last?.isNumber == false }
        return !domain.isEmpty && hosts.contains { one in
            let host = one.lowercased().replacing(/:\d+$/, with: "")
            guard host.hasPrefix("*.") else { return host == domain || whole && under(host, domain) }
            let base = String(host.dropFirst(2))
            return under(domain, base) || whole && (base == domain || under(base, domain))
        }
    }
}

/// Uma conversa como o app a manda. A página a recebe como `ChatDoc`: quem escreve "14:02" é o serviço.
/// Até 200 mensagens, a mais antiga primeiro, e menos de 2 MB. O texto da pessoa vai como ela o mandou, com o `/comando` na frente.
public struct BridgeChat: Encodable, Equatable, Sendable {
    public struct Message: Encodable, Equatable, Sendable {
        public var id: String
        public var role: ChatDoc.Message.Role
        public var text: String?
        public var tool: ChatDoc.Message.Tool?
        /// Segundos desde 1970.
        public private(set) var at: Double

        public init(id: String, role: ChatDoc.Message.Role, text: String? = nil, tool: ChatDoc.Message.Tool? = nil, at: Date) {
            self.id = id; self.role = role; self.text = text; self.tool = tool; self.at = at.timeIntervalSince1970
        }
    }

    public var id: String
    public var title: String
    public var mark: DocMark
    public var state: DocBadge
    public var messages: [Message]
    /// O `before` do pedido que traz as falas de antes; nil = é o começo.
    public var older: String?
    public var asks: ChatDoc.Asks?
    public var ask: DocPrompt
    /// O que o terminal mostra, de um agente sem conversa em arquivo: aí `messages` fica vazio.
    public var screen: String?

    public init(id: String, title: String, mark: DocMark, state: DocBadge, messages: [Message], older: String? = nil, asks: ChatDoc.Asks? = nil, ask: DocPrompt, screen: String? = nil) {
        self.id = id; self.title = title; self.mark = mark; self.state = state; self.messages = messages; self.older = older
        self.asks = asks; self.ask = ask; self.screen = screen
    }
}

/// O que o app conta sem ninguém pedir, a cada mudança: `{"topic", "doc"}`. Depois de ligar a ponte, tudo de novo: o serviço pode ter reiniciado.
public enum BridgePush: Encodable, Equatable, Sendable {
    /// Toda sessão aberta no app.
    case chat(BridgeChat)
    case sessions([SessionsDoc.Row])
    case computers([ComputersDoc.Item])
    case status(AppStatus)
    case session(String, SessionState)

    public struct AppStatus: Encodable, Equatable, Sendable {
        /// Um agente deste Mac.
        public struct Agent: Encodable, Equatable, Sendable {
            /// O login: feito, por fazer, ou o programa não está instalado.
            public enum Login: String, Encodable, Sendable { case `in`, out, missing }
            public var id: DocAgent
            public var title: String
            public var text: String
            public var state: Login

            public init(id: DocAgent, title: String, text: String, state: Login) {
                self.id = id; self.title = title; self.text = text; self.state = state
            }
        }
        /// Uma sessão fora de pipeline, para "Agents" na lateral.
        public struct Row: Encodable, Equatable, Sendable {
            public var id: String
            public var mark: DocMark
            public var title: String

            public init(id: String, mark: DocMark, title: String) { self.id = id; self.mark = mark; self.title = title }
        }
        /// Computadores ligados agora na nuvem.
        public var computers: Int
        public var agents: [Agent]
        public var rows: [Row]

        public init(computers: Int, agents: [Agent], rows: [Row]) { self.computers = computers; self.agents = agents; self.rows = rows }
    }

    /// Como vai uma sessão que o serviço abriu.
    public struct SessionState: Encodable, Equatable, Sendable {
        public enum State: String, Encodable, Sendable { case starting, working, idle, asks, failed, ended }
        public var state: State
        public var text: String
        /// A última fala do agente.
        public var said: String
        /// O id do terminal, quando não é o mesmo da sessão: quem só conhece o terminal a acha.
        public var terminal: String?

        public init(state: State, text: String, said: String, terminal: String? = nil) { self.state = state; self.text = text; self.said = said; self.terminal = terminal }
    }

    /// Do que se trata: um aviso novo toma o lugar do que ainda não saiu com o mesmo tópico.
    var topic: String {
        switch self {
        case .chat(let doc): "chat/\(doc.id)"
        case .sessions: "sessions"
        case .computers: "computers"
        case .status: "status"
        case .session(let id, _): "session/\(id)"
        }
    }

    public func encode(to encoder: any Encoder) throws {
        var box = encoder.container(keyedBy: DocKey.self)
        try box.encode(topic, forKey: "topic")
        switch self {
        case .chat(let doc): try box.encode(doc, forKey: "doc")
        case .sessions(let rows): try box.encode(["rows": rows], forKey: "doc")
        case .computers(let items): try box.encode(["items": items], forKey: "doc")
        case .status(let status): try box.encode(status, forKey: "doc")
        case .session(_, let state): try box.encode(state, forKey: "doc")
        }
    }
}

extension PipelineClient {
    /// Liga o app na ponte e entrega cada pedido uma vez, em ordem. Termina quando a ligação cai (com `PipelineProblem`), quando outra ponte toma o
    /// lugar desta (sem erro) ou quando quem lê para. Religar é de quem chama; o que ficou sem resposta o serviço já deu por perdido.
    /// `linked` roda uma vez, antes do primeiro pedido, com o serviço já contando com o app: é quando empurrar tudo de novo.
    public func bridge(silence: Duration = .seconds(35), linked: @escaping @Sendable @concurrent () async -> Void = {}) -> AsyncThrowingStream<BridgeRequest, any Error> {
        let (requests, out) = AsyncThrowingStream<BridgeRequest, any Error>.makeStream()
        let loop = Task {
            do {
                let bytes = try await listen(["bridge"], silence: silence)
                defer { bytes.task.cancel() }
                var first = true
                for try await line in bytes.lines {
                    if first { first = false; await linked() }
                    if let request = try? JSONDecoder().decode(BridgeRequest.self, from: Data(line.utf8)) { out.yield(request) }
                }
                out.finish()
            } catch {
                out.finish(throwing: Self.cancelled(error) ? CancellationError() : PipelineProblem(error))
            }
        }
        out.onTermination = { _ in loop.cancel() }
        return requests
    }

    private struct Done: Decodable {}

    public func answer(_ request: BridgeRequest, _ answer: BridgeAnswer) async throws {
        let _: Done = try await post(["bridge", request.id], answer)
    }

    public func push(_ push: BridgePush) async throws {
        let _: Done = try await post(["bridge", "push"], push)
    }
}
