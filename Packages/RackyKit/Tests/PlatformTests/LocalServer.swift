import Foundation
import Network
import Synchronization

/// Um arquivo por HTTP em 127.0.0.1, com `Range`, para os testes de download.
final class LocalServer: Sendable {
    struct Answer: Sendable {
        var status = 200
        var body = Data()
        /// Manda só isto do corpo e segura a conexão aberta (o meio de um download).
        var holdAfter: Int?
        /// Responde sempre a mesma coisa inteira, como a página de login de um Wi-Fi.
        var ignoresRange = false
    }

    private let listener: NWListener
    private let queue = DispatchQueue(label: "test.local-server")
    private let answer: Mutex<Answer>
    private let asked = Mutex<[String]>([])
    private let open = Mutex<[NWConnection]>([])

    init(_ answer: Answer) throws {
        self.answer = Mutex(answer)
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: .any)
        listener = try NWListener(using: parameters)
    }

    /// O cabeçalho `Range` de cada pedido (`""` = o arquivo todo).
    var ranges: [String] { asked.withLock { $0 } }
    func set(_ new: Answer) { answer.withLock { $0 = new } }

    func start() async throws -> URL {
        listener.newConnectionHandler = { [self] in handle($0) }
        let states = AsyncStream<NWListener.State> { stream in
            listener.stateUpdateHandler = { stream.yield($0) }
            listener.start(queue: queue)
        }
        for await state in states {
            if case .ready = state, let port = listener.port { return URL(string: "http://127.0.0.1:\(port.rawValue)/python.tar.gz")! }
            if case .failed(let error) = state { throw error }
        }
        throw CancellationError()
    }

    func stop() {
        listener.cancel()
        for connection in open.withLock({ $0 }) { connection.cancel() }
    }

    private func handle(_ connection: NWConnection) {
        open.withLock { $0.append(connection) }
        connection.start(queue: queue)
        connection.receive(minimumIncompleteLength: 1, maximumLength: 16 << 10) { [self] data, _, _, _ in
            let lines = String(decoding: data ?? Data(), as: UTF8.self).components(separatedBy: "\r\n")
            let range = lines.first { $0.lowercased().hasPrefix("range: ") }.map { String($0.dropFirst(7)) } ?? ""
            asked.withLock { $0.append(range) }
            let answer = answer.withLock { $0 }
            let start = answer.ignoresRange ? 0 : min(answer.body.count, Int(range.dropFirst("bytes=".count).dropLast()) ?? 0)
            let body = answer.body.dropFirst(start)
            let status = answer.status == 200 && start > 0 ? 206 : answer.status
            // Sem o tipo, o `URLSession` segura os primeiros 512 bytes para adivinhá-lo.
            let head = Data("HTTP/1.1 \(status) OK\r\nContent-Type: application/octet-stream\r\nContent-Length: \(body.count)\r\nConnection: close\r\n\r\n".utf8)
            if let hold = answer.holdAfter {
                connection.send(content: head + body.prefix(hold), completion: .contentProcessed { _ in })
            } else {
                connection.send(content: head + body, completion: .contentProcessed { _ in connection.cancel() })
            }
        }
    }
}
