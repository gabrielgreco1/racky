import Foundation
import RackyPlatform

/// Uma ligação ao vivo com o serviço de pipelines: assina tópicos e entrega cada documento quando ele muda. O serviço não deixa trocar os
/// tópicos de uma ligação aberta, então a tela usa três: uma para `home`, uma para a página aberta e uma para o painel. Trocar de aba reabre só a
/// pequena.
///
/// Enquanto está fora do ar, `documents` guarda o último desenho e a ligação tenta de novo em 1, 2, 4, 8 e 15 s. Sem tópicos não há ligação nem
/// relógio: é assim que uma tela que ninguém vê fica quieta.
public actor PipelineStream {
    public enum Link: Equatable, Sendable {
        /// Ninguém olhando.
        case idle
        /// A primeira ligação destes tópicos.
        case opening
        case open
        /// Caiu, e continua tentando. A tela fica com o último desenho e diz isto.
        case down(PipelineProblem)
    }

    public enum Event: Equatable, Sendable {
        case link(Link)
        /// Só chega o que é diferente do que já tinha chegado.
        case document(PipelineTopic, TopicDocument)
        /// Este documento não existe, ou deixou de existir.
        case gone(PipelineTopic)
        /// O serviço não conseguiu montar este documento, com as palavras dele. Os outros tópicos seguem.
        case refused(PipelineTopic, PipelineProblem)
        case pulse(pipeline: String, PulseDoc)
    }

    /// Tudo que acontece, em ordem, para UM leitor. Parar de ler (cancelar a tarefa do `for await`) fecha a ligação de vez.
    public nonisolated let events: AsyncStream<Event>
    /// O último documento de cada tópico assinado.
    public private(set) var documents: [PipelineTopic: TopicDocument] = [:]
    public private(set) var link = Link.idle

    public static let retries: [Duration] = [.seconds(1), .seconds(2), .seconds(4), .seconds(8), .seconds(15)]

    private let client: PipelineClient
    private let retries: [Duration]
    private let silence: Duration
    private let out: AsyncStream<Event>.Continuation
    private var topics: [PipelineTopic] = []
    private var loop: Task<Void, Never>?
    /// Conta as trocas de tópicos: o que ainda chegar da ligação antiga não entra na nova.
    private var turn = 0
    private let log = LogFacade(.app, category: "pipelines")

    /// `silence`: dois `ping` perdidos (o serviço manda um a cada 15 s) e uma folga.
    public init(client: PipelineClient, retries: [Duration] = PipelineStream.retries, silence: Duration = .seconds(35)) {
        self.client = client
        self.retries = retries
        self.silence = silence
        (events, out) = AsyncStream.makeStream()
        out.onTermination = { [weak self] _ in Task { await self?.watch([]) } }
    }

    deinit {
        loop?.cancel()
        out.finish()
    }

    /// O que a tela mostra agora. O documento de um tópico que continua fica; o dos outros é esquecido. Lista vazia fecha tudo.
    public func watch(_ wanted: [PipelineTopic]) {
        guard wanted != topics else { return }
        topics = wanted
        documents = documents.filter { wanted.contains($0.key) }
        connect()
    }

    /// Tenta agora, sem esperar a vez: a pessoa clicou em "Try again" ou o serviço acabou de voltar.
    public func retry() {
        if case .down = link { connect() }
    }

    private func connect() {
        turn += 1
        loop?.cancel()
        loop = nil
        guard !topics.isEmpty else { return now(.idle) }
        if case .down = link {} else { now(.opening) }  // na volta de uma queda a tela só muda quando a ligação abrir
        let query = topics.map { ("topic", $0.text) }
        loop = Task { [weak self, client, retries, silence, turn] in
            var failures = 0
            while !Task.isCancelled {
                let problem: PipelineProblem
                do {
                    let bytes = try await client.listen(["stream"], query: query, silence: silence)
                    defer { bytes.task.cancel() }
                    guard await self?.opened(turn) == true else { return }
                    for try await line in bytes.lines {
                        failures = 0
                        guard await self?.take(line, turn) == true else { return }
                    }
                    problem = PipelineProblem(.stopped)
                } catch {
                    if PipelineClient.cancelled(error) { return }
                    problem = PipelineProblem(error)
                }
                guard await self?.fell(problem, turn) == true else { return }
                try? await Task.sleep(for: retries[min(failures, retries.count - 1)])
                failures += 1
            }
        }
    }

    // Os três dizem se a ligação que chamou ainda é a de agora: a antiga para sozinha e não entrega mais nada.

    private func opened(_ mine: Int) -> Bool {
        guard mine == turn else { return false }
        now(.open)
        return true
    }

    private func fell(_ problem: PipelineProblem, _ mine: Int) -> Bool {
        guard mine == turn else { return false }
        now(.down(problem))
        return true
    }

    private func take(_ text: String, _ mine: Int) -> Bool {
        guard mine == turn else { return false }
        // Uma linha que este Racky não entende não derruba as outras telas da mesma ligação.
        guard let line = try? JSONDecoder().decode(StreamLine.self, from: Data(text.utf8)) else {
            log.publicError("a line of the pipelines stream could not be read")
            return true
        }
        switch line {
        case .document(let topic, let document):
            guard documents[topic] != document else { break }  // ao religar, o serviço manda tudo de novo
            documents[topic] = document
            out.yield(.document(topic, document))
        case .gone(let topic):
            documents[topic] = nil
            out.yield(.gone(topic))
        case .refused(let topic, let why): out.yield(.refused(topic, PipelineProblem(.refused(status: 0), text: why.text, action: why.action)))
        case .pulse(let pipeline, let pulse): out.yield(.pulse(pipeline: pipeline, pulse))
        case .ping: break
        }
        return true
    }

    private func now(_ state: Link) {
        guard link != state else { return }
        link = state
        out.yield(.link(state))
    }
}
