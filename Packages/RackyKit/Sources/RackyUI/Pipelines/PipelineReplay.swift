import RackyCore

/// O que "Watch it being built" mostra agora, por cima do desenho e no lugar da conversa.
struct PipelineReplay: Equatable {
    private(set) var nodes: [String: BuildDoc.Look] = [:]
    private(set) var badge: DocBadge?
    private(set) var messages: [DocMessage] = []

    mutating func add(_ frame: BuildDoc.Frame) {
        nodes.merge(frame.nodes) { $1 }
        if let badge = frame.badge { self.badge = badge }
        if let message = frame.message { messages.append(message) }
    }
}
