import RackyProtocol
import Darwin
import Foundation
import Synchronization
import Testing

@testable import RackyCore
@testable import RackyPlatform

/// `PTYClient.start()` com uma conexão em andamento (a reconexão automática, outro `start()`) espera por ela. Antes, as duas
/// passavam no handshake e a segunda trocava o socket e as tasks sem fechar os da primeira: um socket e duas tasks vazados no
/// app e um cliente fantasma no daemon (que por isso nunca ficava ocioso).
@Suite(.tags(.integration), .timeLimit(.minutes(1))) struct PTYClientConnectTests {
    /// Daemon de mentira (sem PTY): conta as conexões aceitas, demora no handshake e responde `list` vazio.
    private final class SlowDaemon: Sendable {
        let directory: URL
        let socketPath: String
        private let accepted = Mutex(0)
        private let state = Mutex<(listener: UDSListener?, server: Task<Void, Never>?)>((nil, nil))

        init() throws {
            directory = URL(fileURLWithPath: "/tmp/abc-\(UInt32.random(in: 0 ... 0xFFFFFF))", isDirectory: true)
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
            socketPath = directory.appendingPathComponent("d.sock").path
        }

        var connections: Int { accepted.withLock { $0 } }

        func start(handshakeDelay: Duration) async throws {
            let listener = try await UDSListener.listen(path: socketPath)
            let server = Task { [self] in
                await withTaskGroup(of: Void.self) { group in
                    for await connection in listener.connections {
                        accepted.withLock { $0 += 1 }
                        group.addTask { await Self.serve(connection, delay: handshakeDelay) }
                    }
                }
            }
            state.withLock { $0 = (listener, server) }
        }

        private static func serve(_ connection: UDSConnection, delay: Duration) async {
            let framed = FramedConnection(connection)
            try? await Task.sleep(for: delay)
            let info = DaemonInfo(build: "test (1)", pid: 1, startedAt: Date(), binary: "/test/rackyd")
            guard (try? await framed.acceptHandshake(ServerHandshake(daemon: info), sessions: 0)) != nil else { return }
            while let frame = try? await framed.receive() {
                guard case .control(.request(let request)) = frame, case .list = request.command else { continue }
                try? await framed.send(.control(.reply(.ok(id: request.id, .list(ListResult(sessions: []))))))
            }
            await framed.close()
        }

        func stop() {
            let (listener, server) = state.withLock { current in
                defer { current = (nil, nil) }
                return current
            }
            listener?.close()
            server?.cancel()
            try? FileManager.default.removeItem(at: directory)
        }
    }

    @Test func simultaneousStartsShareOneConnection() async throws {
        let daemon = try SlowDaemon()
        try await daemon.start(handshakeDelay: .milliseconds(300))
        defer { daemon.stop() }
        let client = PTYClient(configuration: PTYClientConfiguration(socketPath: daemon.socketPath, build: "test"))
        async let first: Void = client.start()
        async let second: Void = client.start()
        async let third: Void = client.start()
        _ = try await (first, second, third)
        #expect(try await client.list().isEmpty, "a conexão que ficou responde")
        try await client.start()  // já conectado: não abre outra
        try await Task.sleep(for: .milliseconds(200))
        #expect(daemon.connections == 1, "\(daemon.connections) conexões para um cliente só")
        await client.stop()
    }

    /// O caso do app: o daemon caiu, a reconexão automática está no meio do handshake e o usuário abre um terminal
    /// (`TerminalRuntime.connect()` chama `client.start()`).
    @Test func startWhileTheAutomaticReconnectIsConnectingJoinsIt() async throws {
        let daemon = try SlowDaemon()
        try await daemon.start(handshakeDelay: .milliseconds(400))
        defer { daemon.stop() }
        let client = PTYClient(configuration: PTYClientConfiguration(socketPath: daemon.socketPath, build: "test"))
        try await client.start()
        #expect(daemon.connections == 1)
        await client.dropConnectionForTesting()
        // Espera a reconexão automática abrir o socket dela (o handshake ainda leva 400 ms).
        let deadline = ContinuousClock.now + .seconds(10)
        while daemon.connections < 2, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(5)) }
        #expect(daemon.connections == 2)
        try await client.start()
        #expect(try await client.list().isEmpty)
        try await Task.sleep(for: .milliseconds(300))
        #expect(daemon.connections == 2, "o start() esperou a reconexão em vez de abrir uma terceira conexão")
        await client.stop()
    }

    /// `stop()` no meio do handshake não deixa uma conexão instalada que ninguém mais fecha.
    @Test func stopDuringTheHandshakeLeavesNothingConnected() async throws {
        let daemon = try SlowDaemon()
        try await daemon.start(handshakeDelay: .milliseconds(300))
        defer { daemon.stop() }
        let client = PTYClient(configuration: PTYClientConfiguration(socketPath: daemon.socketPath, build: "test"))
        let starting = Task { try await client.start() }
        let deadline = ContinuousClock.now + .seconds(10)
        while daemon.connections < 1, ContinuousClock.now < deadline { try await Task.sleep(for: .milliseconds(5)) }
        await client.stop()
        await #expect(throws: PTYClientError.self) { try await starting.value }
        await #expect(throws: PTYClientError.notConnected) { _ = try await client.list() }
    }

    /// `PTYClient.sessions(atSocket:)`: `nil` sem ninguém no socket (nunca sobe um daemon), a lista quando há.
    @Test func sessionsAtSocketAnswersWithoutStartingAnything() async throws {
        let daemon = try SlowDaemon()
        #expect(await PTYClient.sessions(atSocket: daemon.socketPath, build: "test") == nil, "socket que não existe")
        try await daemon.start(handshakeDelay: .zero)
        defer { daemon.stop() }
        #expect(await PTYClient.sessions(atSocket: daemon.socketPath, build: "test") == [])
    }
}
