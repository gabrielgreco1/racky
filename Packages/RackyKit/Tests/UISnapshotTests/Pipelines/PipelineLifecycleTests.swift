import RackyCore
import RackyPlatform
import RackyProtocol
import AppKit
import Foundation
import Synchronization
import Testing

@testable import RackyUI

/// Um pipeline deste Mac só roda com o Racky aberto: fechar a janela, sair, abrir com o Mac e clicar numa notificação.
@MainActor
@Suite(.serialized, .offscreenAppKit, .tags(.integration), .timeLimit(.minutes(2))) struct PipelineLifecycleTests {
    /// Os Itens de Início de mentira: nenhum teste registra o app de verdade.
    private final class LoginItem: BackgroundAgentService {
        struct State { var status = BackgroundAgentStatus.notFound; var after = BackgroundAgentStatus.enabled; var registered = 0; var opened = 0 }
        let state = Mutex(State())
        var status: BackgroundAgentStatus { state.withLock { $0.status } }
        func register() throws { state.withLock { $0.registered += 1; $0.status = $0.after } }
        func unregister() throws {}
        func openLoginItemsSettings() { state.withLock { $0.opened += 1 } }
    }

    private func open() async throws -> (env: AppEnvironment, window: MainWindowController, home: URL) {
        let home = URL(fileURLWithPath: "/tmp/rk-sessions-\(UUID().uuidString.prefix(8).lowercased())", isDirectory: true)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        let env = AppEnvironment(environment: [
            "RACKY_SKIP_ONBOARDING": "1", "RACKY_HOME": home.path, "RACKY_USER_HOME": home.path, "RACKY_AGENTS_ROOT": home.appending(path: "agents").path,
            "RACKY_TEST_HEADLESS": "1", "RACKY_LAUNCHD": "0",
        ])
        env.lifecycle.applyActivationPolicy = { _ in }
        return (env, await EmptyWindowTreeTests.host(env, size: NSSize(width: 1180, height: 760)), home)
    }

    private func here(_ names: String...) throws -> PipelineStream.Event {
        var doc = try PipelineExample.read("home") as HomeDoc
        doc.here = names
        return .document(.home, .home(doc))
    }

    private func wait(_ what: String, _ condition: () -> Bool) async throws {
        for _ in 0..<400 where !condition() { try await Task.sleep(for: .milliseconds(25)) }
        #expect(condition(), "\(what)")
    }

    @Test func rackyStaysAndQuitAsksWhilePipelinesRunHere() async throws {
        let (env, window, home) = try await open()
        defer { window.window?.close(); try? FileManager.default.removeItem(at: home) }
        #expect(!env.lifecycle.shouldStayAfterLastWindowClosed)
        env.pipelines.hear(try here("orders-sync", "ads-spend"), isHome: true)
        env.lifecycle.update(terminals: [])
        #expect(env.lifecycle.shouldStayAfterLastWindowClosed, "a new snapshot of the terminals does not forget the pipelines")

        env.lifecycle.dependencies.showWindow = {}
        env.lifecycle.dependencies.hideWindow = {}
        var replies: [Bool] = []
        func quit() async throws {
            env.lifecycle.shouldTerminate { replies.append($0) }
            try await wait("asked") { env.lifecycle.hasPendingPrompt }
        }
        try await quit()
        let shown = try #require(env.overlays.top)
        #expect(shown.spec.id == .overlayConfirmQuit)
        await VisualBatchTests.settle(400)
        capture(window.window, "quit")
        let texts = env.elements.snapshot()
        for id in [A11yID.overlayConfirmQuitKeepRunning, .overlayConfirmQuitQuit, .overlayConfirmQuitCancel] { #expect(texts.find(id)?.frame != nil, "\(id)") }
        #expect(texts.find(.overlayConfirmQuitDontAsk) == nil)
        _ = try await env.registry.perform(.dialogQuitCancel, .press)
        try await quit()
        _ = try await env.registry.perform(.dialogQuitKeepRunning, .press)
        #expect(replies == [false, false] && env.lifecycle.isBackgroundOnly)
        env.lifecycle.leaveBackground()
        try await quit()
        _ = try await env.registry.perform(.dialogQuitNow, .press)
        try await wait("quit") { replies.count == 3 }
        #expect(replies.last == true)
        await env.stop()
    }

    /// "Quit Racky Completely" sai sem perguntar pelos agentes, que seguem; um pipeline deste Mac para, e a pessoa lê qual.
    @Test func quittingCompletelySaysWhichPipelinesStop() async throws {
        let (env, window, home) = try await open()
        defer { window.window?.close(); try? FileManager.default.removeItem(at: home) }
        env.lifecycle.dependencies.showWindow = {}
        env.lifecycle.dependencies.hideWindow = {}
        var replies: [Bool] = []
        env.lifecycle.dependencies.terminate = { env.lifecycle.shouldTerminate { replies.append($0) } }
        env.pipelines.hear(try here("orders-sync", "ads-spend"), isHome: true)

        env.lifecycle.quitCompletely()
        try await wait("asked") { env.lifecycle.hasPendingPrompt }
        await VisualBatchTests.settle(400)
        #expect(env.elements.snapshot().find(.overlayConfirmQuitQuit)?.frame != nil)
        #expect(env.lifecycle.cachedCounts.pipelines == ["orders-sync", "ads-spend"])
        capture(window.window, "quit-completely")
        #expect(replies.isEmpty && env.lifecycle.menuBar.state.isVisible)
        _ = try await env.registry.perform(.dialogQuitCancel, .press)
        #expect(replies == [false])

        env.lifecycle.quitCompletely()
        try await wait("asked again") { env.lifecycle.hasPendingPrompt }
        _ = try await env.registry.perform(.dialogQuitNow, .press)
        try await wait("quit") { replies == [false, true] }
        await env.stop()
    }

    @Test func theSentenceNamesThePipelinesAndSaysWhatHappensToTheRest() {
        func text(_ agents: Int, _ pipelines: String..., keep: Bool = true) -> String {
            ConfirmationModel.quitWithPipelines(prompt: QuitPrompt(counts: .init(agents: agents, pipelines: pipelines), keepAgentsRunning: keep, dontAskPreChecked: false)).message
        }
        #expect(text(0, "a", "b") == "a and b run on this Mac. They stop when Racky quits.")
        #expect(text(0, "a", "b", "c", "d") == "a, b, c and d run on this Mac. They stop when Racky quits.")
        #expect(text(0, "a", "b", "c", "d", "e") == "a, b, c and 2 others run on this Mac. They stop when Racky quits.")
        #expect(text(3, "a") == "a runs on this Mac. It stops when Racky quits. 3 agents are still running. What is in the terminals keeps running.")
        #expect(text(1, "a", keep: false) == "a runs on this Mac. It stops when Racky quits. 1 agent is still running. Quitting stops them too.")
        #expect(ConfirmationModel.stopAllAndQuit(counts: .init(agents: 1, pipelines: ["a"])).message == "Unsaved work in those terminals is lost. a runs on this Mac. It stops when Racky quits.")
    }

    @Test func openingWithTheMacIsOfferedOnceAndOnlyAYesTurnsItOn() async throws {
        let (env, window, home) = try await open()
        defer { window.window?.close(); try? FileManager.default.removeItem(at: home) }
        #expect(env.loginItem == nil, "a test copy never touches the login items")
        let item = LoginItem()
        env.loginItem = item
        await env.start()
        env.pipelines.hear(try here(), isHome: true)
        env.pipelines.hear(try here("orders-sync"), isHome: true)
        try await wait("offered") { env.overlays.top?.spec.id == .overlayOpenAtLogin }
        await VisualBatchTests.settle(400)
        capture(window.window, "login")
        #expect(item.state.withLock { $0.registered } == 0)
        _ = try await env.registry.perform(.dialogOpenAtLoginConfirm, .press)
        #expect(item.state.withLock { $0.registered } == 1 && env.overlays.live.isEmpty)

        item.state.withLock { $0.status = .notRegistered }
        env.pipelines.hear(try here("orders-sync", "ads-spend"), isHome: true)
        try await Task.sleep(for: .milliseconds(300))
        #expect(!env.overlays.isPresenting, "once in a lifetime")
        await env.stop()
    }

    @Test func aNotificationOpensWhereItHappened() async throws {
        let (env, window, home) = try await open()
        defer { window.window?.close(); try? FileManager.default.removeItem(at: home) }
        let click = try #require(env.attention?.openPipeline)
        click(.panel("hotel-prices", view: "steps", node: "clean-prices", tab: "fix"))
        #expect(env.computers.page == .pipeline("hotel-prices"))
        #expect(env.pipelines.page("hotel-prices").selection?.node == "clean-prices")
        // Numa janela baixa o painel é uma folha: a notificação a abre.
        let page = env.pipelines.page("hotel-prices")
        page.isPanelOpen = false
        click(.panel("hotel-prices", view: "steps", node: "hotels", tab: "held:i-9"))
        #expect(page.selection?.node == "hotels" && page.selection?.tab == "held:i-9" && page.isPanelOpen)
        click(.connections)
        #expect(env.computers.page == .connections)
        click(.signIn("s-1"))
        #expect(env.pipelines.sheet.kind == .signIn("s-1"))
        env.pipelines.leaveSheet()
        click(.agent("bookings"))
        #expect(env.computers.page == .pipeline("bookings") && env.pipelines.page("bookings").isAgentOpen)
        await env.stop()
    }

    /// `RACKY_SESSIONS_PICTURES=<pasta>`: a tela como a pessoa a vê, para olhar.
    private func capture(_ window: NSWindow?, _ name: String) {
        guard let folder = ProcessInfo.processInfo.environment["RACKY_SESSIONS_PICTURES"], let view = window?.contentView,
              let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
        view.cacheDisplay(in: view.bounds, to: bitmap)
        try? bitmap.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: folder).appendingPathComponent("\(name).png"))
    }
}
