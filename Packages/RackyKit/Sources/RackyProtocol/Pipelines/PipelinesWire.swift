import Foundation

// O serviço `pipelines` de `app.sock`: o comando `racky pipeline` pede que o serviço local esteja de pé. Um pedido, uma resposta.

public struct PipelinesRequest: Codable, Sendable, Equatable {
    public var ensure: Bool
    public init(ensure: Bool = true) { self.ensure = ensure }
}

public struct PipelinesReply: Codable, Sendable, Equatable {
    public enum State: String, Codable, Sendable {
        case ready
        /// Ainda preparando: `text` diz o quê, e o comando pede para rodar de novo.
        case preparing
        case failed
    }
    public var state: State
    public var text: String?
    /// `$RACKY_HOME` deste app. O comando acha ali a porta e a chave dos agentes: uma chave nunca passa por aqui.
    public var home: String

    public init(state: State, text: String? = nil, home: String) { self.state = state; self.text = text; self.home = home }
}
