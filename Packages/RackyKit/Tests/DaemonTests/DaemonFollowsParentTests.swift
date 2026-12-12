@testable import RackyCore
import RackyPlatform
import RackyProtocol
import Darwin
import Foundation
import Testing

/// `rackyd --exit-with-parent` (só testes): o daemon sai quando o processo que o iniciou some, mesmo com sessões vivas.
/// Sem a flag (o produto) ele continua vivo com os terminais: a regra de que os terminais sobrevivem ao app não muda.
///
/// O "app" aqui é um `/bin/sh` que inicia o daemon em segundo plano e fica vivo até ser morto com SIGKILL, como um executor
/// de testes interrompido no meio.
@Suite(.serialized, .tags(.integration), .timeLimit(.minutes(1))) struct DaemonFollowsParentTests {
    private struct Rig {
        let home: URL
        let starter: Process
        let daemon: pid_t
        var socketPath: String { home.appendingPathComponent("run/ptyd-v1.sock").path }
    }

    private func start(followParent: Bool) async throws -> Rig {
        let home = URL(fileURLWithPath: "/tmp/abf-\(UInt32.random(in: 0 ... 0xFFFFFF))", isDirectory: true)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        let starter = Process()
        starter.executableURL = URL(fileURLWithPath: "/bin/sh")
        let flag = followParent ? ChildDaemon.exitWithParentFlag : ""
        // O daemon nasce filho do sh; o sh imprime o pid dele e dorme. `exec sleep` mantém o próprio sh como o pai.
        starter.arguments = ["-c", "\"$0\" --idle-exit 60 --home \"$1\" $2 >/dev/null 2>&1 & echo $!; exec /bin/sleep 600", rackydBinary().path, home.path, flag]
        let output = Pipe()
        starter.standardOutput = output
        starter.standardError = FileHandle.nullDevice
        try starter.run()
        let line = String(decoding: output.fileHandleForReading.availableData, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        let daemon = try #require(pid_t(line), "the starter must print the daemon pid, got \"\(line)\"")
        SpawnedDaemons.add(daemon)
        let rig = Rig(home: home, starter: starter, daemon: daemon)
        for _ in 0 ..< 100 {
            if let connection = try? await UDSClient.connect(path: rig.socketPath) {
                connection.close()
                return rig
            }
            try await Task.sleep(for: .milliseconds(50))
        }
        throw HarnessError.daemonDidNotStart
    }

    private func cleanup(_ rig: Rig) {
        if rig.starter.isRunning { Darwin.kill(rig.starter.processIdentifier, SIGKILL) }
        Darwin.kill(rig.daemon, SIGKILL)
        SpawnedDaemons.remove(rig.daemon)
        try? FileManager.default.removeItem(at: rig.home)
    }

    private func alive(_ pid: pid_t) -> Bool { Darwin.kill(pid, 0) == 0 }

    /// Uma sessão viva no daemon (sem ela o `--idle-exit` também o encerraria, mais tarde).
    private func createSession(_ rig: Rig) async throws -> pid_t {
        let client = PTYClient(configuration: PTYClientConfiguration(socketPath: rig.socketPath, build: "test"))
        try await client.start()
        let created = try await client.create(makeCreate(["/bin/sleep", "600"]))
        #expect(created.session.state == .running)
        await client.stop()
        return try #require(created.session.pid)
    }

    @Test func aDaemonStartedWithTheFlagExitsWithItsSessionsWhenTheStarterIsKilled() async throws {
        let rig = try await start(followParent: true)
        defer { cleanup(rig) }
        let child = try await createSession(rig)
        #expect(alive(rig.daemon) && alive(child))

        Darwin.kill(rig.starter.processIdentifier, SIGKILL)
        try await eventually("daemon gone after its starter died", timeout: .seconds(10)) { !alive(rig.daemon) }
        try await eventually("the session's process is gone too", timeout: .seconds(5)) { !alive(child) }
    }

    @Test func withoutTheFlagTheDaemonAndItsSessionSurviveTheStarter() async throws {
        let rig = try await start(followParent: false)
        defer { cleanup(rig) }
        let child = try await createSession(rig)

        Darwin.kill(rig.starter.processIdentifier, SIGKILL)
        try await eventually("starter gone", timeout: .seconds(5)) { !rig.starter.isRunning }
        // Várias voltas do monitor do daemon (500 ms cada): nada o faz sair, e o terminal continua vivo.
        try await Task.sleep(for: .seconds(3))
        #expect(alive(rig.daemon), "without --exit-with-parent the daemon must outlive whoever started it")
        #expect(alive(child), "and so must its terminal")
        Darwin.kill(child, SIGKILL)
    }

    @Test func theFlagDoesNotEndADaemonWhoseStarterIsAlive() async throws {
        let rig = try await start(followParent: true)
        defer { cleanup(rig) }
        let child = try await createSession(rig)
        try await Task.sleep(for: .seconds(2))
        #expect(alive(rig.daemon) && alive(child))
    }
}
