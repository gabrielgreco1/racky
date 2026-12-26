import Foundation

/// O que o app conta ao serviço sem ele pedir: só o que mudou, e cada assunto no máximo 4 vezes por segundo.
actor PipelineTeller {
    typealias Make = @Sendable @concurrent () async -> BridgePush?

    private let pause: Duration
    private let push: @Sendable @concurrent (BridgePush) async -> Void
    private var last: [String: BridgePush] = [:]
    private var waiting: [String: Make] = [:]
    private var telling: [String: Task<Void, Never>] = [:]

    init(pause: Duration = .milliseconds(250), push: @escaping @Sendable @concurrent (BridgePush) async -> Void) { self.pause = pause; self.push = push }

    deinit { telling.values.forEach { $0.cancel() } }

    /// Alguma coisa pode ter mudado neste assunto. `make` só roda na vez dele, e vê o estado daquela hora.
    func changed(_ topic: String, _ make: @escaping Make) {
        waiting[topic] = make
        guard telling[topic] == nil else { return }
        telling[topic] = Task { [weak self, pause] in
            while !Task.isCancelled, await self?.tell(topic) == true { try? await Task.sleep(for: pause) }
        }
    }

    private func tell(_ topic: String) async -> Bool {
        guard let make = waiting.removeValue(forKey: topic) else {
            telling[topic] = nil
            return false
        }
        if let next = await make(), last[topic] != next {
            last[topic] = next
            await push(next)
        }
        return true
    }

    /// O serviço acabou de ligar e recebe isto por outro caminho. O que mudou enquanto o retrato era feito já foi contado, e vale mais.
    func told(_ push: BridgePush) { if last[push.topic] == nil { last[push.topic] = push } }
    func forget(_ topic: String) { last[topic] = nil; waiting[topic] = nil }
    /// Ninguém mais ouve: a próxima ligação começa do zero.
    func rest() { last = [:]; waiting = [:] }
}
