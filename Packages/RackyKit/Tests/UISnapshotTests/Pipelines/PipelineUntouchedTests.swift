import RackyCore
import RackyPlatform
import RackyProtocol
import RackyStore
import AppKit
import Foundation
import Synchronization
import Testing

@testable import RackyUI

/// Quem usa o Racky e nunca abriu Pipelines: para ele esta versão só tem duas linhas a mais na lateral.
@MainActor
@Suite(.serialized, .offscreenAppKit, .tags(.integration), .timeLimit(.minutes(2))) struct PipelineUntouchedTests {
    private final class LoginItem: BackgroundAgentService {
        let registered = Mutex(0)
        var status: BackgroundAgentStatus { .notRegistered }
        func register() throws { registered.withLock { $0 += 1 } }
        func unregister() throws {}
        func openLoginItemsSettings() {}
    }

    private func open() async throws -> (env: AppEnvironment, window: MainWindowController, home: URL, login: LoginItem) {
        let home = URL(fileURLWithPath: "/tmp/rk-untouched-\(UUID().uuidString.prefix(8).lowercased())", isDirectory: true)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        let env = AppEnvironment(environment: [
            "RACKY_SKIP_ONBOARDING": "1", "RACKY_HOME": home.path, "RACKY_USER_HOME": home.path, "RACKY_AGENTS_ROOT": home.appending(path: "agents").path,
            "RACKY_TEST_HEADLESS": "1", "RACKY_LAUNCHD": "0", "RACKY_REPO_ROOT": URL(fileURLWithPath: #filePath).pathComponents.dropLast(6).joined(separator: "/").replacing("//", with: "/"),
        ])
        env.lifecycle.applyActivationPolicy = { _ in }
        let login = LoginItem()
        env.loginItem = login
        return (env, await EmptyWindowTreeTests.host(env, size: NSSize(width: 1180, height: 760)), home, login)
    }

    private func isOff(_ env: AppEnvironment) async -> Bool {
        for await state in await env.pipelineServer.states() { return state == .off }
        return false
    }

    /// Os programas que este processo abriu e ainda rodam.
    private func children() async throws -> [String] {
        let all = try await ProcessRunner.run(ProcessRequest(executable: URL(fileURLWithPath: "/bin/ps"), arguments: ["-axo", "ppid=,command="])).stdoutString
        let mine = "\(ProcessInfo.processInfo.processIdentifier) "
        return all.split(separator: "\n").map { $0.trimmingCharacters(in: CharacterSet.whitespaces) }.filter { $0.hasPrefix(mine) }
    }

    @Test func aHomeWithoutPipelinesStaysWithoutThem() async throws {
        let (env, window, home, login) = try await open()
        defer { window.window?.close(); try? FileManager.default.removeItem(at: home) }
        await env.start()
        for page in [ActionID.pageLibrary, .pageComputers] { _ = try? await env.registry.perform(page, .press) }
        await VisualBatchTests.settle(1_500)
        #expect(env.elements.snapshot().find(.sidebarNavPipelines)?.frame != nil, "the row is there")
        #expect(await isOff(env))
        #expect(env.fakeNotifier?.requestCount == 0, "macOS asks nothing")
        #expect(env.pipelineSessionWindow != nil, "the app did open its data")
        #expect(try await children().filter { $0.contains(home.path) && ($0.lowercased().contains("python") || $0.contains("start.py")) } == [])
        await env.stop()
        for name in ["pipelines", "python"] { #expect(!FileManager.default.fileExists(atPath: home.appending(path: name).path), "\(name)") }
        #expect(!FileManager.default.fileExists(atPath: home.appending(path: "Racky/pipelines").path))
        #expect(env.overlays.live.isEmpty && login.registered.withLock { $0 } == 0)
        #expect(try await env.store?.uiState("openAtLogin.offered", as: Bool.self) != true)
    }

    /// Um Codex trabalhando: só um serviço que ouve faz alguém ler a conversa dele, ou ligar o serviço.
    @Test func aRunningCodexIsNotRead() async throws {
        let (env, window, home, _) = try await open()
        defer { window.window?.close(); try? FileManager.default.removeItem(at: home) }
        await env.start()
        let talk = UUID.v7().uuidString.lowercased(), day = Calendar.current.dateComponents([.year, .month, .day], from: Date())
        let folder = home.appending(path: ".codex/sessions/" + String(format: "%04d/%02d/%02d", day.year ?? 0, day.month ?? 0, day.day ?? 0))
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try Data("{\"type\":\"event_msg\",\"payload\":{\"type\":\"task_started\"}}\n".utf8).write(to: folder.appending(path: "rollout-2026-12-25T10-00-00-\(talk).jsonl"))
        let session = Session(kind: .folder, folderPath: "/tmp/shop", title: "shop"), tabID = UUID()
        let terminal = Terminal(
            tabID: tabID, provider: .codex, title: "Codex", cwd: "/tmp/shop", launchSpec: LaunchSpec(provider: .codex), nativeConversationID: talk, state: .running)
        let tab = RackyProtocol.Tab(id: tabID, sessionID: session.id, title: "t", layout: .leaf(Pane(content: .terminal(terminal.id))))
        env.workspace.ingest(StoreSnapshot(sessions: [session], tabs: [tab], terminals: [terminal]))
        await VisualBatchTests.settle(800)

        let seen = try #require(env.pipelineSessionWindow), id = terminal.id.uuidString.lowercased()
        #expect(env.workspace.agentTerminals.map(\.id) == [terminal.id] && env.workspace.agentTerminals.first?.state == .running)
        #expect(await isOff(env))
        #expect(!seen.isReading, "nobody asked")

        await seen.wake()
        #expect(seen.looks()[id]?.state == .working, "the first picture is already the truth")
        #expect(seen.isReading)
        seen.rest()
        #expect(!seen.isReading)
        await env.stop()
    }
}
