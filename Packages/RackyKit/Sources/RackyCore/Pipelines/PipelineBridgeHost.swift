import RackyPlatform
import Foundation

/// Uma parte do app que responde a pedidos do serviço: o cofre, o Mac, as sessões, os computadores. Cada agente traz a sua e a põe na lista de
/// `PipelineServer.attach`; ninguém mexe nas outras.
public protocol PipelineBridgePart: Sendable {
    /// nil = este pedido não é meu. `port` é a do serviço: a única página deste Mac que alguém pode abrir. A tarefa é cancelada quando o serviço
    /// deixa de esperar (o prazo dele passou, a ligação caiu): feche o que abriu.
    func answer(_ operation: BridgeRequest.Operation, port: Int) async -> BridgeAnswer?
    /// O que o serviço precisa saber agora. Perguntado a cada ligação: ele pode ter reiniciado, e não guarda nada disso. Só daqui até `rest()` uma
    /// parte olha, lê ou espera alguma coisa por conta própria: quem nunca abriu Pipelines não paga nada por eles.
    func current() async -> [BridgePush]
    /// O serviço foi embora: ninguém mais ouve.
    func rest() async
}

extension PipelineBridgePart {
    public func current() async -> [BridgePush] { [] }
    public func rest() async {}
}

/// O lado do app na ponte: entrega cada pedido à parte que o conhece, responde, e manda o que mudou.
public actor PipelineBridgeHost {
    private struct Link {
        let id = UUID()
        let client: PipelineClient
        let port: Int
        var work: [UUID: Task<Void, Never>] = [:]
        var sending: Task<Void, Never>?
        /// O que já foi contado nesta ligação: um retrato pedido no começo dela não passa por cima do que mudou depois.
        var told: Set<String> = []
    }

    private var parts: [any PipelineBridgePart] = []
    private var link: Link?
    /// Um por tópico, na ordem em que mudaram. De uma sessão vão todos: trabalhar e parar logo é diferente de não ter começado.
    private var waiting: [BridgePush] = []
    private let log = LogFacade(.app, category: "pipelines")

    /// O serviço está ouvindo agora.
    public var linked: Bool { link != nil }

    func use(_ parts: [any PipelineBridgePart]) { self.parts = parts }

    /// O estado de alguma coisa mudou. Sem serviço de pé não há a quem contar: a próxima ligação pergunta tudo.
    public func push(_ push: BridgePush) {
        guard link != nil else { return }
        if case .session = push {} else { waiting.removeAll { $0.topic == push.topic } }
        waiting.append(push)
        link?.told.insert(push.topic)
        send()
    }

    /// Segura a ponte até a tarefa ser cancelada, ligando de novo quando cai. `linked`: o serviço conta com o app.
    func serve(_ client: PipelineClient, port: Int, linked: @escaping @Sendable @concurrent () async -> Void) async {
        while !Task.isCancelled {
            let new = Link(client: client, port: port)
            do {
                for try await request in client.bridge(linked: { [weak self] in
                    await self?.begin(new)
                    await linked()
                }) {
                    take(request, new.id)
                }
            } catch is CancellationError {
            } catch { log.error("bridge: \(error)") }
            await end(new.id)
            try? await Task.sleep(for: .seconds(1))
        }
    }

    private func begin(_ new: Link) {
        guard !Task.isCancelled else { return }
        waiting = []
        link = new
        // À parte: um retrato demorado não segura os pedidos nem o "está ligado".
        for part in parts {
            Task {
                guard link?.id == new.id else { return }
                let now = await part.current()
                guard link != nil else { return await part.rest() }  // caiu enquanto ela olhava
                for push in now where link?.id == new.id && link?.told.contains(push.topic) == false { self.push(push) }
            }
        }
    }

    private func end(_ id: UUID) async {
        guard let old = link, old.id == id else { return }
        old.work.values.forEach { $0.cancel() }
        old.sending?.cancel()
        link = nil
        for part in parts { await part.rest() }
    }

    private func take(_ request: BridgeRequest, _ id: UUID) {
        guard let now = link, now.id == id else { return }
        let work = UUID()
        link?.work[work] = Task {
            let answer = await answer(request, now.port)
            if link?.id == id {
                do { try await now.client.answer(request, answer) } catch { log.error("answer to \(request) was lost: \(error)") }
                link?.work[work] = nil
            }
        }
    }

    private func answer(_ request: BridgeRequest, _ port: Int) async -> BridgeAnswer {
        for part in parts {
            if let answer = await part.answer(request.operation, port: port) { return answer }
        }
        log.info("nobody answers \(request.name)")
        return .unknown
    }

    private func send() {
        guard let now = link, now.sending == nil else { return }
        link?.sending = Task {
            while !Task.isCancelled, link?.id == now.id, !waiting.isEmpty {
                let next = waiting.removeFirst()
                do { try await now.client.push(next) } catch { log.error("push \(next.topic) was lost: \(error)") }
            }
            if link?.id == now.id { link?.sending = nil }
        }
    }
}
