import RackyCore
import RackyProtocol
import Darwin
import Foundation
import Synchronization
import Testing

@testable import RackyPlatform
@testable import RackyUI

/// LaunchAgent falso para o `TerminalRuntime`: sem `SMAppService` nem launchd reais.
private final class StubAgentService: BackgroundAgentService, @unchecked Sendable {  // SAFETY: estado sob `lock`.
    private let lock = Mutex((status: BackgroundAgentStatus.notRegistered, after: BackgroundAgentStatus.enabled, opened: 0))
    init(after: BackgroundAgentStatus) { lock.withLock { $0.after = after } }
    var status: BackgroundAgentStatus { lock.withLock { $0.status } }
    var opened: Int { lock.withLock { $0.opened } }
    func register() throws { lock.withLock { $0.status = $0.after } }
    func unregister() throws { lock.withLock { $0.status = .notRegistered } }
    func openLoginItemsSettings() { lock.withLock { $0.opened += 1 } }
}

private struct StubLaunchd: LaunchdQuerying {
    var path: String?
    func socketPath(forKey key: String) async -> String? { path }
    func jobState(label: String) async -> LaunchdJobState { .idle }
}

/// Onde o daemon roda (T1-24): LaunchAgent quando aprovado; daemon filho (modo atual) quando exige aprovação ou não responde.
@MainActor
@Suite(.serialized, .tags(.integration), .timeLimit(.minutes(1)), .offscreenAppKit) struct DaemonHostingTests {
    private func makeHost(
        home: URL, after: BackgroundAgentStatus, socket: String?
    ) throws -> (BackgroundAgentHost, StubAgentService) {
        let bundle = home.appendingPathComponent("Racky.app")
        let agents = bundle.appendingPathComponent("Contents/Library/LaunchAgents")
        try FileManager.default.createDirectory(at: agents, withIntermediateDirectories: true)
        let identity = BackgroundAgentIdentity.test(suffix: "surface")
        try Data("<plist/>".utf8).write(to: agents.appendingPathComponent(identity.plistName))
        let service = StubAgentService(after: after)
        let host = BackgroundAgentHost(
            identity: identity, service: service, launchd: StubLaunchd(path: socket), bundleURL: bundle, daemonExecutable: nil,
            stateFile: home.appendingPathComponent("run/ptyd-registration.json"), pause: { _ in })
        return (host, service)
    }

    private func makeRuntime(home: URL, host: BackgroundAgentHost?) -> TerminalRuntime {
        TerminalRuntime(
            configuration: .init(
                daemonHome: home, daemonExecutable: rackydBinary(), stopDaemonOnQuit: false, appSocketPath: "/tmp/none.sock",
                backgroundAgent: host, loginEnvironment: { ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": NSHomeDirectory()] }, daemonFollowsApp: true),
            registry: nil, elements: nil)
    }

    private func temporaryHome() throws -> URL {
        let home = URL(fileURLWithPath: "/tmp/abr-\(UInt32.random(in: 0 ... 0xFFFFFF))", isDirectory: true)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        return home
    }

    private func alive(_ pid: Int32) -> Bool { pid > 0 && kill(pid, 0) == 0 }

    @Test func approvalPendingFallsBackToTheChildDaemonAndStillWorks() async throws {
        let home = try temporaryHome()
        defer { DaemonReaper.reap(home: home); try? FileManager.default.removeItem(at: home) }  // F34: o filho ignora SIGTERM
        let (host, service) = try makeHost(home: home, after: .requiresApproval, socket: nil)
        let runtime = makeRuntime(home: home, host: host)
        var changes: [DaemonHostMode] = []
        runtime.onHostModeChange = { changes.append($0) }

        #expect(await runtime.connect())
        #expect(runtime.hostMode == .childProcess(reason: .requiresApproval))
        #expect(runtime.needsLoginItemApproval, "Settings › General mostra \"Background agents need approval\"")
        #expect(changes == [.childProcess(reason: .requiresApproval)])
        #expect(service.opened == 0, "o app nunca abre os Itens de Início sozinho")
        let pid = runtime.daemonPID
        #expect(alive(pid), "o fallback é o daemon filho de sempre")

        // Funciona: cria um PTY no daemon filho.
        let create = makeCreate(["/bin/sh", "-c", "echo fallback-ok; sleep 60"])
        let created = try await runtime.client.create(create)
        #expect(created.session.state == .running)

        // "⌘Q" no fallback: o app some e o daemon (reparentado) mantém o PTY; a reabertura o reencontra (T1-23).
        runtime.shutdown()
        await runtime.client.stop()
        #expect(alive(pid))
        let reopened = makeRuntime(home: home, host: host)
        let sessions = try #require(await reopened.probeDaemon())
        #expect(sessions.contains { $0.sessionID == create.sessionID && $0.state == .running })
        try await reopened.client.kill(sessionID: create.sessionID, mode: .force)
        await reopened.client.stop()
        kill(pid, SIGKILL)
    }

    @Test func approvedAgentUsesTheLaunchdSocketAndSpawnsNoChild() async throws {
        let harness = try DaemonHarness()  // faz o papel do daemon que o launchd subiu
        try await harness.start()
        let home = try temporaryHome()
        defer { DaemonReaper.reap(home: home); try? FileManager.default.removeItem(at: home) }
        let (host, _) = try makeHost(home: home, after: .enabled, socket: harness.socketPath)
        let runtime = makeRuntime(home: home, host: host)
        #expect(await runtime.connect())
        #expect(runtime.hostMode == .launchAgent(socketPath: harness.socketPath))
        #expect(!runtime.needsLoginItemApproval)
        #expect(runtime.daemonPID == 0, "com o LaunchAgent o app não cria processo filho")
        let create = makeCreate(["/bin/sh", "-c", "sleep 60"])
        _ = try await runtime.client.create(create)
        let listed = try await runtime.client.list()
        #expect(listed.contains { $0.sessionID == create.sessionID })
        try await runtime.client.kill(sessionID: create.sessionID, mode: .force)
        await runtime.client.stop()
        await harness.stop()
    }

    @Test func silentLaunchdSocketFallsBackToTheChildDaemon() async throws {
        let home = try temporaryHome()
        defer { DaemonReaper.reap(home: home); try? FileManager.default.removeItem(at: home) }  // F34: o filho ignora SIGTERM
        let (host, _) = try makeHost(home: home, after: .enabled, socket: "/tmp/abr-nobody-listens-here.sock")
        let runtime = makeRuntime(home: home, host: host)
        #expect(await runtime.connect())
        #expect(runtime.hostMode == .childProcess(reason: .daemonUnreachable))
        #expect(!runtime.needsLoginItemApproval)
        let pid = runtime.daemonPID
        #expect(alive(pid))
        await runtime.client.stop()
        kill(pid, SIGKILL)
    }

    /// O caminho de todo usuário novo: começa a trabalhar com o Login Item por aprovar (daemon filho), aprova, e o app sai com
    /// terminais vivos. Na reabertura o LaunchAgent está pronto, mas com um daemon novo e vazio: trocar para ele marcava todo
    /// terminal vivo como `interrupted` e deixava o daemon antigo rodando para sempre. A execução fica no daemon que tem os
    /// terminais e só passa para o LaunchAgent numa abertura em que ele já esteja vazio.
    @Test func terminalsAliveInTheChildDaemonKeepTheRunOnItAfterTheLoginItemIsApproved() async throws {
        let home = try temporaryHome()
        defer { DaemonReaper.reap(home: home); try? FileManager.default.removeItem(at: home) }  // F34: o filho ignora SIGTERM
        let (pendingHost, _) = try makeHost(home: home, after: .requiresApproval, socket: nil)
        let first = makeRuntime(home: home, host: pendingHost)
        #expect(await first.connect())
        #expect(first.hostMode == .childProcess(reason: .requiresApproval))
        let childPID = first.daemonPID
        let create = makeCreate(["/bin/sh", "-c", "echo still-here; sleep 120"])
        _ = try await first.client.create(create)
        await first.client.stop()  // o app sai (⌘Q com Keep Running, atualização, crash); o terminal continua no daemon filho

        // Login Item aprovado: o launchd tem o daemon dele, vazio (o cliente extra só o impede de sair ocioso durante o teste).
        let launchd = try DaemonHarness()
        try await launchd.start()
        let keepAlive = launchd.makeClient()
        try await keepAlive.start()
        let (approvedHost, _) = try makeHost(home: home, after: .enabled, socket: launchd.socketPath)
        let reopened = makeRuntime(home: home, host: approvedHost)
        var changes: [DaemonHostMode] = []
        reopened.onHostModeChange = { changes.append($0) }
        let sessions = try #require(await reopened.probeDaemon())
        #expect(sessions.contains { $0.sessionID == create.sessionID && $0.state == .running }, "o terminal vivo é encontrado, não dado como perdido")
        #expect(reopened.hostMode == .childProcess(reason: .childDaemonBusy))
        #expect(changes == [.childProcess(reason: .childDaemonBusy)])
        #expect(!reopened.needsLoginItemApproval)
        #expect(reopened.daemonPID == 0 && alive(childPID), "nenhum daemon novo: é o da execução anterior")
        #expect(try await keepAlive.list().isEmpty, "o daemon do launchd não recebeu nada")
        // Um terminal novo desta execução vai para o mesmo daemon.
        let second = makeCreate(["/bin/sh", "-c", "sleep 120"])
        _ = try await reopened.client.create(second)
        #expect(try await keepAlive.list().isEmpty)
        try await reopened.client.kill(sessionID: create.sessionID, mode: .force)
        try await reopened.client.kill(sessionID: second.sessionID, mode: .force)
        try await eventually("child daemon empty", timeout: .seconds(15)) {
            try await reopened.client.list().allSatisfy { $0.state != .running }
        }
        await reopened.client.stop()

        // Daemon filho sem terminais: a abertura seguinte passa para o LaunchAgent.
        let later = makeRuntime(home: home, host: approvedHost)
        #expect(await later.connect())
        #expect(later.hostMode == .launchAgent(socketPath: launchd.socketPath))
        #expect(later.daemonPID == 0)
        await later.client.stop()
        await keepAlive.stop()
        await launchd.stop()
        kill(childPID, SIGKILL)
    }

    /// Uma única tentativa de handshake que falha na reabertura (máquina carregada) não pode dar todos os terminais como
    /// perdidos: a sonda tenta de novo, como o `establish()`. O daemon de mentira derruba a primeira conexão.
    @Test func probeTriesAgainWhenTheFirstHandshakeFails() async throws {
        let home = try temporaryHome()
        defer { DaemonReaper.reap(home: home); try? FileManager.default.removeItem(at: home) }
        let run = home.appendingPathComponent("run", isDirectory: true)
        try FileManager.default.createDirectory(at: run, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let listener = try await UDSListener.listen(path: run.appendingPathComponent("ptyd-v1.sock").path)
        let attempts = Mutex(0)
        let server = Task {
            await withTaskGroup(of: Void.self) { group in
                for await connection in listener.connections {
                    if attempts.withLock({ $0 += 1; return $0 }) == 1 {
                        connection.close()
                        continue
                    }
                    group.addTask {
                        let framed = FramedConnection(connection)
                        let info = DaemonInfo(build: "test (1)", pid: 1, startedAt: Date(), binary: "/test/rackyd")
                        guard (try? await framed.acceptHandshake(ServerHandshake(daemon: info), sessions: 0)) != nil else { return }
                        while let frame = try? await framed.receive() {
                            guard case .control(.request(let request)) = frame, case .list = request.command else { continue }
                            try? await framed.send(.control(.reply(.ok(id: request.id, .list(ListResult(sessions: []))))))
                        }
                    }
                }
            }
        }
        let runtime = makeRuntime(home: home, host: nil)
        let sessions = await runtime.probeDaemon()
        #expect(sessions == [], "a sonda alcança o daemon na segunda tentativa em vez de devolver nil")
        #expect(runtime.connection == .connected)
        #expect(attempts.withLock { $0 } == 2)
        #expect(runtime.daemonPID == 0, "a sonda nunca sobe um daemon")
        await runtime.client.stop()
        listener.close()
        server.cancel()
    }

    /// Sem ninguém no socket a sonda continua respondendo `nil` na hora, sem subir daemon.
    @Test func probeWithNoDaemonAnswersNilWithoutStartingOne() async throws {
        let home = try temporaryHome()
        defer { DaemonReaper.reap(home: home); try? FileManager.default.removeItem(at: home) }
        let runtime = makeRuntime(home: home, host: nil)
        let clock = ContinuousClock()
        let started = clock.now
        #expect(await runtime.probeDaemon() == nil)
        #expect(clock.now - started < .seconds(2))
        #expect(runtime.daemonPID == 0 && DaemonReaper.children(home: home).isEmpty)
    }

    /// Saída com "parar o daemon" (automação, `RACKY_STOP_DAEMON_ON_QUIT=1`, os testes): o monitor via a queda que o próprio
    /// app causou e, 2 s depois, subia outro daemon, que ficava para trás. Era o que deixava um `rackyd --idle-exit 60` vivo por
    /// teste nas suítes que montam o app inteiro.
    @Test func stoppingOnPurposeNeverStartsAnotherDaemon() async throws {
        let home = try temporaryHome()
        defer { DaemonReaper.reap(home: home); try? FileManager.default.removeItem(at: home) }
        let runtime = TerminalRuntime(
            configuration: .init(
                daemonHome: home, daemonExecutable: rackydBinary(), stopDaemonOnQuit: true, appSocketPath: "/tmp/none.sock",
                loginEnvironment: { ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": NSHomeDirectory()] }, daemonFollowsApp: true),
            registry: nil, elements: nil)
        #expect(await runtime.connect())
        let pid = runtime.daemonPID
        #expect(alive(pid))
        runtime.shutdown()
        try await eventually("daemon stopped", timeout: .seconds(10)) { !alive(pid) }
        try await Task.sleep(for: .milliseconds(3500))  // o monitor espera 2 s pela reconexão antes de subir outro
        #expect(DaemonReaper.children(home: home).isEmpty, "um daemon novo subiu depois da parada pedida")
        await runtime.client.stop()
    }

    @Test func noBackgroundAgentConfiguredKeepsTheChildDaemon() async throws {
        let home = try temporaryHome()
        defer { DaemonReaper.reap(home: home); try? FileManager.default.removeItem(at: home) }  // F34: o filho ignora SIGTERM
        let runtime = makeRuntime(home: home, host: nil)
        #expect(await runtime.connect())
        #expect(runtime.hostMode == .childProcess(reason: nil))
        let pid = runtime.daemonPID
        #expect(alive(pid))
        await runtime.client.stop()
        kill(pid, SIGKILL)
    }
}
