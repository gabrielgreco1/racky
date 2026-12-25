import Foundation

/// O endereço de um documento, igual no fluxo (`?topic=`), no `GET /api/<tópico>`, no `open` de uma resposta e no de uma notificação.
public enum PipelineTopic: Hashable, Sendable {
    case home, connections, sessions, computers, data, library
    case pipeline(String, view: String)
    case agent(String)
    case panel(String, view: String, node: String, tab: String)
    /// Os eventos que passam por um pipeline ao vivo. Só existe no fluxo: não tem documento.
    case pulse(String)
    case signIn(String)
    case chat(String)

    public init?(_ text: String) {
        let parts = text.split(separator: "/", omittingEmptySubsequences: false).map(String.init)
        guard parts.allSatisfy({ !$0.isEmpty }) else { return nil }
        switch (parts[0], parts.count) {
        case ("home", 1): self = .home
        case ("connections", 1): self = .connections
        case ("sessions", 1): self = .sessions
        case ("computers", 1): self = .computers
        case ("data", 1): self = .data
        case ("library", 1): self = .library
        case ("pipeline", 3): self = .pipeline(parts[1], view: parts[2])
        case ("agent", 2): self = .agent(parts[1])
        case ("panel", 5): self = .panel(parts[1], view: parts[2], node: parts[3], tab: parts[4])
        case ("pulse", 2): self = .pulse(parts[1])
        case ("sign-in", 2): self = .signIn(parts[1])
        case ("chat", 2): self = .chat(parts[1])
        default: return nil
        }
    }

    var parts: [String] {
        switch self {
        case .home: ["home"]
        case .connections: ["connections"]
        case .sessions: ["sessions"]
        case .computers: ["computers"]
        case .data: ["data"]
        case .library: ["library"]
        case .pipeline(let name, let view): ["pipeline", name, view]
        case .agent(let name): ["agent", name]
        case .panel(let name, let view, let node, let tab): ["panel", name, view, node, tab]
        case .pulse(let name): ["pulse", name]
        case .signIn(let id): ["sign-in", id]
        case .chat(let id): ["chat", id]
        }
    }

    public var text: String { parts.joined(separator: "/") }

    /// O pipeline de que se trata, se é de um.
    public var pipeline: String? {
        switch self {
        case .pipeline(let name, _), .agent(let name), .panel(let name, _, _, _), .pulse(let name): name
        default: nil
        }
    }
}

/// O documento de um tópico, já no tipo dele.
public enum TopicDocument: Equatable, Sendable {
    case home(HomeDoc)
    case pipeline(PipelineDoc)
    case panel(PanelDoc)
    case agent(AgentDoc)
    case connections(ConnectionsDoc)
    case signIn(SignInDoc)
    case sessions(SessionsDoc)
    case chat(ChatDoc)
    case computers(ComputersDoc)
    case data(DataDoc)
    case library(LibraryDoc)
}

/// Uma linha do fluxo ao vivo (`GET /api/stream`).
enum StreamLine: Decodable, Equatable {
    case document(PipelineTopic, TopicDocument)
    case gone(PipelineTopic)
    case refused(PipelineTopic, DocOffer)
    case pulse(pipeline: String, PulseDoc)
    case ping

    init(from decoder: any Decoder) throws {
        let line = try DocReader(decoder)
        guard let name = line.maybe("topic", as: String.self) else {
            _ = try line.need("ping", as: DocValue.self)
            self = .ping
            return
        }
        guard let topic = PipelineTopic(name) else { throw line.wrong("topic", "this Racky does not know \(name)") }
        if line.flag("gone") { self = .gone(topic); return }
        if let why = line.maybe("error", as: DocOffer.self) { self = .refused(topic, why); return }
        func doc<T: Decodable>(_ type: T.Type = T.self) throws -> T { try line.need("doc") }
        switch topic {
        case .pulse(let pipeline): self = .pulse(pipeline: pipeline, try line.need("pulse"))
        case .home: self = .document(topic, .home(try doc()))
        case .pipeline: self = .document(topic, .pipeline(try doc()))
        case .panel: self = .document(topic, .panel(try doc()))
        case .agent: self = .document(topic, .agent(try doc()))
        case .connections: self = .document(topic, .connections(try doc()))
        case .signIn: self = .document(topic, .signIn(try doc()))
        case .sessions: self = .document(topic, .sessions(try doc()))
        case .chat: self = .document(topic, .chat(try doc()))
        case .computers: self = .document(topic, .computers(try doc()))
        case .data: self = .document(topic, .data(try doc()))
        case .library: self = .document(topic, .library(try doc()))
        }
    }
}
