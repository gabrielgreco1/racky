import Foundation

/// Onde o serviço de pipelines responde e a chave do app, que vale até ele parar. Só neste Mac: não há como apontar para outro endereço.
public struct PipelineEndpoint: Equatable, Sendable, CustomStringConvertible {
    public var port: Int
    public var key: String

    public init(port: Int, key: String) { self.port = port; self.key = key }

    /// A chave nunca vai a log.
    public var description: String { "127.0.0.1:\(port)" }
}

/// Por que um pedido não deu certo, na frase que a tela mostra. `refused` é um não do serviço, com as palavras dele e às vezes um botão; os
/// outros são a ligação.
public struct PipelineProblem: Error, Equatable, Sendable {
    public enum Kind: Equatable, Sendable {
        case refused(status: Int)
        /// Ninguém respondeu na porta, ou a ligação caiu no meio.
        case stopped
        case slow
        /// A resposta não é o que este Racky espera.
        case unreadable
    }
    public var kind: Kind
    public var text: String
    public var action: DocAction?

    public init(_ kind: Kind, text: String? = nil, action: DocAction? = nil) {
        self.kind = kind
        self.text = text ?? Self.sentence(kind)
        self.action = action
    }

    private static func sentence(_ kind: Kind) -> String {
        switch kind {
        case .refused(let status): "Pipelines could not do that (error \(status)). Try again."
        case .stopped: "Pipelines stopped answering. Try again in a moment."
        case .slow: "Pipelines took too long to answer. Try again."
        case .unreadable: "Racky could not read the answer from Pipelines. Quit and reopen Racky, then try again."
        }
    }

    init(_ error: any Error) {
        switch error {
        case let problem as PipelineProblem: self = problem
        case let error as URLError where error.code == .timedOut: self.init(.slow)
        case is DecodingError: self.init(.unreadable)
        default: self.init(.stopped)
        }
    }

    /// `{"error": {"text", "action"?}}`
    init(status: Int, body: Data) {
        struct Refusal: Decodable {
            let error: DocOffer
        }
        let said = try? JSONDecoder().decode(Refusal.self, from: body).error
        self.init(.refused(status: status), text: said?.text, action: said?.action)
    }
}

/// O que o serviço respondeu a um clique: `say` aparece por 4 s, `open` é a tela ou folha que abre.
public struct ActionReply: Decodable, Equatable, Sendable {
    public var say: String?
    public var open: PipelineTopic?

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        say = doc.maybe("say")
        open = doc.maybe("open", as: String.self).flatMap(PipelineTopic.init)
    }
}

/// O que a folha "New pipeline" manda.
public struct NewPipeline: Encodable, Equatable, Sendable {
    public var ask: String
    public var place: String
    public var client: String
    public var name: String
    public var agent: String

    public init(ask: String, place: String, client: String = "", name: String = "", agent: String = "claude") {
        self.ask = ask; self.place = place; self.client = client; self.name = name; self.agent = agent
    }
}

/// Os pedidos ao serviço local (docs/pipelines/spec/06-servico.md, "Pedidos"). `endpoint` é perguntado a cada pedido: a chave e às vezes a porta
/// mudam quando o serviço liga de novo.
///
/// Todo erro que sai daqui é `PipelineProblem`, menos o cancelamento da própria tarefa (`CancellationError`).
public struct PipelineClient: Sendable {
    public typealias EndpointSource = @Sendable @concurrent () async throws -> PipelineEndpoint

    private let endpoint: EndpointSource
    /// O serviço responde qualquer pedido em até 45 s; o que demora mais continua lá e aparece num documento.
    private let patience: Duration

    public init(patience: Duration = .seconds(50), endpoint: @escaping EndpointSource) {
        self.endpoint = endpoint
        self.patience = patience
    }

    // MARK: Ler

    /// O que muda o que um painel mostra, sem mudar de painel: a linha escolhida, o arquivo aberto, de onde continuar, a corrida.
    public struct PanelQuery: Equatable, Sendable {
        public var row: String?
        public var file: String?
        public var after: String?
        public var run: Int?
        /// O conserto ou plano que está na tela. Enquanto ele ainda espera, volta ele, sem o botão de aprovar e com o aviso do novo.
        public var shown: String?

        public init(row: String? = nil, file: String? = nil, after: String? = nil, run: Int? = nil, shown: String? = nil) {
            self.row = row; self.file = file; self.after = after; self.run = run; self.shown = shown
        }
    }

    public func home() async throws -> HomeDoc { try await read(PipelineTopic.home.parts) }
    public func pipeline(_ name: String, view: String) async throws -> PipelineDoc { try await read(PipelineTopic.pipeline(name, view: view).parts) }
    public func agent(_ name: String) async throws -> AgentDoc { try await read(PipelineTopic.agent(name).parts) }
    public func connections() async throws -> ConnectionsDoc { try await read(PipelineTopic.connections.parts) }
    public func signIn(_ id: String) async throws -> SignInDoc { try await read(PipelineTopic.signIn(id).parts) }
    public func library() async throws -> LibraryDoc { try await read(PipelineTopic.library.parts) }
    public func newPipeline() async throws -> NewDoc { try await read(["new"]) }
    public func build(_ name: String) async throws -> BuildDoc { try await read(["pipelines", name, "build"]) }

    public func panel(_ name: String, view: String, node: String, tab: String, query: PanelQuery = PanelQuery()) async throws -> PanelDoc {
        try await read(
            PipelineTopic.panel(name, view: view, node: node, tab: tab).parts,
            query: [("row", query.row), ("file", query.file), ("after", query.after), ("run", query.run.map(String.init)), ("shown", query.shown)])
    }

    /// `kind`: `source` ou `step`. `words`: o que a pessoa digitou na busca.
    public func add(_ name: String, kind: String, after: String? = nil, words: String? = nil) async throws -> AddDoc {
        try await read(["pipelines", name, "add"], query: [("kind", kind), ("after", after), ("q", words)])
    }

    /// O SVG de um logo. `@<pipeline>/<conector>` é o que está salvo na pasta do pipeline; os de marca o app já tem.
    @concurrent public func logo(_ id: String, dark: Bool = false) async throws -> Data {
        let parts = id.split(separator: "/", omittingEmptySubsequences: false).map(String.init)
        return try await send("GET", ["logos"] + parts.dropLast() + [(parts.last ?? "") + ".svg"], query: [("dark", dark ? "1" : nil)])
    }

    // MARK: Fazer

    /// Para quem vai uma ação que não é `ui.*`.
    public enum Target: Equatable, Sendable {
        case pipeline(String)
        case connections
        case signIn(String)

        var parts: [String] {
            switch self {
            case .pipeline(let name): ["pipelines", name, "actions"]
            case .connections: ["connections", "actions"]
            case .signIn(let id): ["sign-ins", id]
            }
        }
    }

    /// Um clique num botão de documento. `values` são os campos digitados na folha de login: vão direto ao serviço, e dele para o cofre.
    public func act(_ action: DocAction, on target: Target, values: [String: DocValue]? = nil) async throws -> ActionReply {
        try await act(action.id, args: action.args, on: target, values: values)
    }

    /// Uma ação que nasce na tela, sem botão no documento: arrastar uma caixa (`move`), responder (`answer`), pedir uma mudança (`ask`).
    public func act(_ id: String, args: [String: DocValue] = [:], on target: Target, values: [String: DocValue]? = nil) async throws -> ActionReply {
        struct Body: Encodable { let id: String; let args: [String: DocValue]; let values: [String: DocValue]? }
        return try await post(target.parts, Body(id: id, args: args, values: values))
    }

    /// Cria a pasta e abre a sessão que constrói. Devolve o nome: `pipeline/<nome>/steps` e `agent/<nome>` já existem quando isto volta.
    public func create(_ new: NewPipeline) async throws -> String {
        struct Made: Decodable { let name: String }
        let made: Made = try await post(["pipelines"], new)
        return made.name
    }

    /// O endereço de um pipeline na página web, como o serviço os conhece (`gate.is_page`): a vista dos passos não tem nome.
    public static func address(of name: String, view: String) -> String { view == "where" ? "\(name)/where" : name }

    /// O endereço que abre a página web já como a pessoa, uma vez e em até 60 s. `path`: `""`, `hotel-prices/where`, `connections`...
    @concurrent public func page(_ path: String = "") async throws -> URL {
        struct Code: Decodable { let code: String }
        let place = try await locate()
        let code: Code = try Self.decode(try await send("POST", ["session", "code"], body: Data("{}".utf8), at: place))
        // `localhost`, e não o número, porque é o nome que a pessoa vê no navegador; o código vai depois do `#`, que o navegador não manda.
        guard let url = URL(string: "http://localhost:\(place.port)/\(path.split(separator: "/").map { Self.escaped(String($0)) }.joined(separator: "/"))#code=\(Self.escaped(code.code))")
        else { throw PipelineProblem(.unreadable) }
        return url
    }

    // MARK: Por baixo

    /// Fora do ator de quem chama: ler um documento de 35 apps não pode parar a tela.
    @concurrent private func read<T: Decodable & Sendable>(_ parts: [String], query: [(String, String?)] = []) async throws -> T {
        try Self.decode(try await send("GET", parts, query: query))
    }

    @concurrent func post<T: Decodable & Sendable>(_ parts: [String], _ body: some Encodable & Sendable) async throws -> T {
        try Self.decode(try await send("POST", parts, body: try JSONEncoder().encode(body)))
    }

    private static func decode<T: Decodable>(_ data: Data) throws -> T {
        do { return try JSONDecoder().decode(T.self, from: data) } catch { throw PipelineProblem(.unreadable) }
    }

    private func locate() async throws -> PipelineEndpoint {
        do { return try await endpoint() } catch is CancellationError { throw CancellationError() } catch { throw PipelineProblem(error) }
    }

    @concurrent private func send(_ method: String, _ parts: [String], query: [(String, String?)] = [], body: Data? = nil, at place: PipelineEndpoint? = nil) async throws -> Data {
        let place = if let place { place } else { try await locate() }
        let request = try Self.request(method, parts, query: query, body: body, at: place, patience: patience)
        do {
            let (data, response) = try await Self.asking.data(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard status == 200 else { throw PipelineProblem(status: status, body: data) }
            return data
        } catch {
            throw Self.cancelled(error) ? CancellationError() : PipelineProblem(error)
        }
    }

    /// Uma ligação que fica aberta, com um JSON por linha: o fluxo das telas e a ponte. Cai sozinha com `silence` sem chegar nada: o serviço manda
    /// `{"ping"}` a cada 15 s, então silêncio é serviço preso. Quem usa cancela com `task.cancel()`.
    @concurrent func listen(_ parts: [String], query: [(String, String?)] = [], silence: Duration) async throws -> URLSession.AsyncBytes {
        let request = try Self.request("GET", parts, query: query, body: nil, at: try await locate(), patience: silence)
        do {
            let (bytes, response) = try await Self.listening.bytes(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard status == 200 else {
                var body = Data()
                for try await byte in bytes.prefix(64 * 1024) { body.append(byte) }
                throw PipelineProblem(status: status, body: body)
            }
            return bytes
        } catch {
            throw Self.cancelled(error) ? CancellationError() : PipelineProblem(error)
        }
    }

    static func cancelled(_ error: any Error) -> Bool { error is CancellationError || (error as? URLError)?.code == .cancelled || Task.isCancelled }

    static func request(_ method: String, _ parts: [String], query: [(String, String?)], body: Data?, at place: PipelineEndpoint, patience: Duration) throws -> URLRequest {
        let asked = query.compactMap { name, value in value.map { "\(name)=\(escaped($0))" } }.joined(separator: "&")
        let text = "http://127.0.0.1:\(place.port)/api/" + parts.map(escaped).joined(separator: "/") + (asked.isEmpty ? "" : "?" + asked)
        guard let url = URL(string: text) else { throw PipelineProblem(.unreadable) }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = patience / .seconds(1)  // conta desde o último byte que chegou, não desde o começo
        request.setValue("Bearer \(place.key)", forHTTPHeaderField: "Authorization")
        if let body {
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return request
    }

    /// Um nome ou um texto da pessoa dentro de um endereço: só letra, número e `-._~:@` passam como estão.
    static func escaped(_ text: String) -> String { text.addingPercentEncoding(withAllowedCharacters: plain) ?? "" }
    private static let plain = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~:@")

    /// Duas sessões porque o macOS limita as ligações por endereço: com os fluxos abertos na mesma, um clique esperaria uma vaga.
    private static let asking = session()
    private static let listening = session(connections: 32)

    static func session(connections: Int = 6) -> URLSession {
        let rules = URLSessionConfiguration.ephemeral
        rules.httpCookieStorage = nil
        rules.httpShouldSetCookies = false
        rules.httpCookieAcceptPolicy = .never
        rules.urlCache = nil
        rules.requestCachePolicy = .reloadIgnoringLocalCacheData
        rules.urlCredentialStorage = nil
        rules.connectionProxyDictionary = [:]  // nem pelo proxy do Mac: é daqui para aqui
        rules.httpMaximumConnectionsPerHost = connections
        return URLSession(configuration: rules, delegate: NoRedirects(), delegateQueue: nil)
    }
}

/// O serviço nunca manda ir a outro endereço. Se algo mandar, a chave não vai junto: a resposta 3xx vira uma recusa.
private final class NoRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(
        _ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
        completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) { completionHandler(nil) }
}
