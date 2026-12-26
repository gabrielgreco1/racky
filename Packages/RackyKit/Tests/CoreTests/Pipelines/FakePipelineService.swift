import Foundation
import Network
import Synchronization

@testable import RackyCore

/// Um serviço de mentira em 127.0.0.1 para o que o de verdade nunca faz: cair no meio, ficar mudo, mandar ir a outro lugar.
final class FakePipelineService: Sendable {
    struct Request: Sendable {
        var method: String
        var path: String
        var headers: [String: String]
        var body: String
    }
    enum Answer: Sendable {
        case whole(status: Int = 200, headers: [String: String] = [:], String)
        /// Linhas de um fluxo; depois a ligação fica aberta até `send` ou `hangUp`.
        case lines([String])
        /// Corta sem dizer nada.
        case cut
        /// Aceita e nunca responde.
        case silence
    }

    private struct State {
        var requests: [Request] = []
        var open: [ObjectIdentifier: NWConnection] = [:]
    }
    private let listener: NWListener
    private let queue = DispatchQueue(label: "test.pipelines")
    private let state = Mutex(State())
    private let answer: @Sendable (Request) -> Answer
    let port: Int

    init(_ answer: @escaping @Sendable (Request) -> Answer) async throws {
        self.answer = answer
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = NWEndpoint.hostPort(host: "127.0.0.1", port: .any)
        let listener = try NWListener(using: parameters)
        self.listener = listener
        let (ready, out) = AsyncStream<Int>.makeStream()
        listener.stateUpdateHandler = { [weak listener] state in
            if case .ready = state, let port = listener?.port?.rawValue { out.yield(Int(port)) }
            if case .failed = state { out.finish() }
        }
        listener.newConnectionHandler = { $0.cancel() }  // exigido antes de ouvir; ninguém sabe a porta ainda
        listener.start(queue: queue)
        var ports = ready.makeAsyncIterator()
        guard let port = await ports.next() else { throw URLError(.cannotConnectToHost) }
        self.port = port
        listener.newConnectionHandler = { [weak self] in self?.receive($0) }
    }

    deinit { stop() }

    func stop() {
        listener.cancel()
        hangUp()
    }

    var requests: [Request] { state.withLock { $0.requests } }
    /// Quantos fluxos estão abertos agora.
    var listening: Int { state.withLock { $0.open.count } }

    /// Mais uma linha para todos os fluxos abertos.
    func send(_ line: String) { for connection in state.withLock({ Array($0.open.values) }) { connection.send(content: Self.chunk(line), completion: .idempotent) } }

    /// Fecha todos os fluxos, como um serviço que caiu.
    func hangUp() {
        let open = state.withLock { state in defer { state.open = [:] }; return Array(state.open.values) }
        for connection in open { connection.forceCancel() }
    }

    private func receive(_ connection: NWConnection) {
        connection.start(queue: queue)
        more(connection, Data())
    }

    private func more(_ connection: NWConnection, _ before: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 1 << 20) { [weak self] data, _, done, error in
            guard let self else { return connection.cancel() }
            let all = before + (data ?? Data())
            guard error == nil, !done || !all.isEmpty else { return left(connection) }
            guard let end = all.range(of: Data("\r\n\r\n".utf8)) else { return done ? left(connection) : more(connection, all) }
            let head = String(decoding: all[..<end.lowerBound], as: UTF8.self).components(separatedBy: "\r\n")
            var headers: [String: String] = [:]
            for line in head.dropFirst() {
                let parts = line.split(separator: ":", maxSplits: 1).map { $0.trimmingCharacters(in: .whitespaces) }
                if parts.count == 2 { headers[parts[0].lowercased()] = parts[1] }
            }
            guard all.count - end.upperBound >= Int(headers["content-length"] ?? "0") ?? 0 else { return more(connection, all) }
            let first = head[0].split(separator: " ").map(String.init)
            let request = Request(method: first[0], path: first[1], headers: headers, body: String(decoding: all[end.upperBound...], as: UTF8.self))
            state.withLock { $0.requests.append(request) }
            respond(connection, answer(request))
        }
    }

    private func respond(_ connection: NWConnection, _ answer: Answer) {
        switch answer {
        case .whole(let status, let headers, let body):
            let extra = headers.map { "\($0.key): \($0.value)\r\n" }.joined()
            let text = "HTTP/1.1 \(status) X\r\ncontent-type: application/json\r\ncontent-length: \(body.utf8.count)\r\nconnection: close\r\n\(extra)\r\n\(body)"
            connection.send(content: Data(text.utf8), contentContext: .finalMessage, isComplete: true, completion: .contentProcessed { _ in connection.cancel() })
        case .lines(let lines):
            state.withLock { $0.open[ObjectIdentifier(connection)] = connection }
            var data = Data("HTTP/1.1 200 OK\r\ncontent-type: application/x-ndjson\r\ntransfer-encoding: chunked\r\n\r\n".utf8)
            for line in lines { data.append(Self.chunk(line)) }
            connection.send(content: data, completion: .idempotent)
            wait(connection)
        case .cut: connection.forceCancel()
        case .silence:
            state.withLock { $0.open[ObjectIdentifier(connection)] = connection }
            wait(connection)
        }
    }

    /// Só para saber quando o cliente desligou.
    private func wait(_ connection: NWConnection) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 1024) { [weak self] _, _, done, error in
            if done || error != nil { self?.left(connection) } else { self?.wait(connection) }
        }
    }

    private func left(_ connection: NWConnection) {
        state.withLock { $0.open[ObjectIdentifier(connection)] = nil }
        connection.cancel()
    }

    private static func chunk(_ line: String) -> Data {
        let body = Data((line + "\n").utf8)
        return Data("\(String(body.count, radix: 16))\r\n".utf8) + body + Data("\r\n".utf8)
    }
}

/// Espera uma coisa acontecer, sem prazo apertado: o limite só existe para um teste que nunca passaria.
func eventually(_ what: String, within limit: Duration = .seconds(20), _ check: @Sendable () async -> Bool) async throws {
    let deadline = ContinuousClock.now + limit
    while await !check() {
        guard ContinuousClock.now < deadline else { throw Late(what: what) }
        try await Task.sleep(for: .milliseconds(10))
    }
}
struct Late: Error, CustomStringConvertible {
    let what: String
    var description: String { "never happened: \(what)" }
}
