import RackyCore
import RackyDesignSystem
import RackyProtocol
import AppKit
import Foundation
import SnapshotTesting
import SwiftUI
import Testing

@testable import RackyUI

// Aviso de versão nova: o item do rodapé da sidebar, o sheet, `Check for Updates…`, "Skip This Version", o toggle de Settings e o
// relógio. O GitHub é um closure com respostas fixture: nenhum teste vai à rede.

/// Respostas de mentira da lista de releases; guarda os pedidos.
private nonisolated final class FakeReleases: @unchecked Sendable {
    private let lock = NSLock()
    private var _requests: [URLRequest] = []
    private var body: String
    private var offline = false

    init(_ tags: String...) { body = Self.list(tags) }

    static func list(_ tags: [String]) -> String {
        let items = tags.map { tag -> [String: Any] in
            ["tag_name": tag, "name": "Racky \(tag.dropFirst())", "body": "## What's Changed\n* Terminals reconnect after sleep\n* Faster first paint", "draft": false, "prerelease": false]
        }
        return String(decoding: (try? JSONSerialization.data(withJSONObject: items)) ?? Data(), as: UTF8.self)
    }

    var requests: [URLRequest] { lock.withLock { _requests } }
    func publish(_ tags: String...) { lock.withLock { body = Self.list(tags) } }
    func setOffline(_ on: Bool) { lock.withLock { offline = on } }

    var transport: UpdateTransport {
        { [self] request in
            let answer: String? = lock.withLock {
                _requests.append(request)
                return offline ? nil : body
            }
            guard let answer, let url = request.url,
                  let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["ETag": "\"\(answer.hashValue)\""])
            else { throw URLError(.notConnectedToInternet) }
            return (Data(answer.utf8), response)
        }
    }
}

private nonisolated final class TestClock: @unchecked Sendable {
    private let lock = NSLock()
    private var value = Date(timeIntervalSince1970: 1_800_000_000)
    var now: Date { lock.withLock { value } }
    func advance(_ seconds: TimeInterval) { lock.withLock { value += seconds } }
}

/// Espera de mentira do relógio do controlador: cada espera anda o relógio de parede e volta na hora; na última, avisa e fica
/// parada até o `stop()` cancelar a tarefa.
private actor ClockSteps {
    private(set) var waits: [Duration] = []
    private let limit: Int
    private let clock: TestClock
    private let finished: AsyncStream<Void>.Continuation

    init(limit: Int, clock: TestClock, finished: AsyncStream<Void>.Continuation) {
        self.limit = limit; self.clock = clock; self.finished = finished
    }

    func wait(_ duration: Duration) async {
        waits.append(duration)
        clock.advance(TimeInterval(duration.components.seconds))
        guard waits.count >= limit else { return }
        finished.yield()
        try? await Task.sleep(for: .seconds(600))
    }
}

@MainActor
private final class Recorder {
    var copied: [String] = []
    var opened: [URL] = []
    /// O que o controlador lê do resto do app (Settings e agentes vivos).
    var automatic = true
    var keepsAgentsRunning = true
    var runningAgents = 0
}

@MainActor
private struct Rig {
    let github: FakeReleases
    let clock: TestClock
    let store: UpdateStateStore
    let controller: UpdateController
    let registry: ActionRegistry
    let overlays: OverlayRouter
    let toasts: ToastCenter
    let recorder: Recorder

    var sheetIsOpen: Bool { overlays.top?.spec.name == UpdateController.overlayName }
}

@MainActor
private func rig(installed: String? = "0.2.0", releases: FakeReleases = FakeReleases("runtime-0.4.0", "v0.2.1", "v0.2.0")) throws -> Rig {
    let clock = TestClock()
    let store = UpdateStateStore(url: FileManager.default.temporaryDirectory.appendingPathComponent("racky-update-ui-\(UUID().uuidString)/update-check.json"))
    let checker = UpdateChecker(installed: InstalledVersion(bundleVersion: installed), store: store, transport: releases.transport, now: { clock.now })
    let overlays = OverlayRouter()
    let toasts = ToastCenter()
    let controller = UpdateController(checker: checker, overlays: overlays, toasts: toasts)
    let recorder = Recorder()
    controller.copyText = { recorder.copied.append($0) }
    controller.openURL = { recorder.opened.append($0) }
    controller.automaticEnabled = { recorder.automatic }
    controller.keepsAgentsRunning = { recorder.keepsAgentsRunning }
    controller.runningAgents = { recorder.runningAgents }
    let registry = ActionRegistry(flags: SliceFlags(current: .slice4, restricted: false), surface: FakeSurface())
    try controller.register(in: registry)
    return Rig(github: releases, clock: clock, store: store, controller: controller, registry: registry, overlays: overlays, toasts: toasts, recorder: recorder)
}

private func reason(_ availability: ActionAvailability) -> String? {
    if case .disabled(let reason) = availability { return reason }
    return nil
}

@MainActor
@Suite("Update notice", .serialized, .offscreenAppKit)
struct UpdateNoticeTests {
    // MARK: Aviso

    /// A checagem automática só acende o item do rodapé: nenhum overlay, nenhum toast.
    @Test func anAutomaticCheckOnlyLightsTheQuietNotice() async throws {
        let r = try rig()
        #expect(r.controller.notice == nil)
        await r.controller.automaticCheck(minimumAge: UpdateChecker.launchFloor)
        #expect(r.controller.notice?.version == AppVersion(0, 2, 1))
        #expect(!r.overlays.isPresenting && !r.overlays.popoverIsOpen, "o aviso nunca é modal")
        #expect(r.toasts.items.isEmpty)
        #expect(r.registry.availability(of: .appShowUpdate).isEnabled)
    }

    @Test func clickingTheNoticeOpensTheSheetWithoutAskingGitHubAgain() async throws {
        let r = try rig()
        await r.controller.automaticCheck(minimumAge: 0)
        let before = r.github.requests.count
        #expect(try await r.registry.perform(.appShowUpdate, .press).message == "0.2.1")
        #expect(r.sheetIsOpen)
        #expect(r.github.requests.count == before)
        let sheet = try #require(r.controller.sheet)
        #expect(sheet.release.title == "Racky 0.2.1" && sheet.installed == "0.2.0")
        #expect(sheet.release.notes == "What's Changed\n• Terminals reconnect after sleep\n• Faster first paint")
        _ = try await r.registry.perform(.dialogUpdateClose, .press)
        #expect(!r.sheetIsOpen && r.controller.notice != nil, "Not Now fecha o sheet e deixa o aviso")
    }

    @Test func escapeClosesTheSheetThroughItsCancelAction() async throws {
        let r = try rig()
        r.overlays.performAction = { [registry = r.registry] id in
            guard registry.availability(of: id).isEnabled else { return false }
            Task { _ = try? await registry.perform(id, .press) }
            return true
        }
        _ = try await r.registry.perform(.appCheckForUpdates, .press)
        #expect(r.overlays.top?.spec.cancelAction == .dialogUpdateClose)
        r.overlays.escapePressed()
        for _ in 0..<20 where r.sheetIsOpen { await Task.yield() }
        #expect(!r.sheetIsOpen)
    }

    // MARK: Check for Updates…

    @Test func theMenuCheckShowsTheSheetOrSaysYouAreUpToDate() async throws {
        let r = try rig()
        #expect(try await r.registry.perform(.appCheckForUpdates, .press).message == "update 0.2.1")
        #expect(r.sheetIsOpen && r.toasts.items.isEmpty)
        #expect(r.controller.notice?.version == AppVersion(0, 2, 1))

        let current = try rig(installed: "0.2.1")
        #expect(try await current.registry.perform(.appCheckForUpdates, .press).message == "upToDate")
        #expect(!current.overlays.isPresenting && current.controller.notice == nil)
        let toast = try #require(current.toasts.items.first)
        #expect(toast.kind == .success && toast.title == "You're up to date" && toast.detail == "Racky 0.2.1 is the newest version.")
    }

    /// `v0.10.0` é mais novo que `0.9.9`; a release do runtime e a de pré-lançamento não contam.
    @Test func versionsCompareByNumberInTheWholeFlow() async throws {
        let r = try rig(installed: "0.9.9", releases: FakeReleases("runtime-9.9.9", "v0.10.0", "v0.9.9", "v1.0.0-rc1"))
        #expect(try await r.registry.perform(.appCheckForUpdates, .press).message == "update 0.10.0")
        let newer = try rig(installed: "0.10.0", releases: FakeReleases("runtime-9.9.9", "v0.9.9", "v1.0.0-rc1"))
        #expect(try await newer.registry.perform(.appCheckForUpdates, .press).message == "upToDate")
    }

    /// Falha da checagem automática: nada aparece. Falha da checagem pedida pelo menu: um aviso, sem sheet.
    @Test func automaticFailuresAreSilentAndManualFailuresSaySo() async throws {
        let r = try rig()
        r.github.setOffline(true)
        await r.controller.automaticCheck(minimumAge: 0)
        #expect(r.github.requests.count == 1)
        #expect(r.toasts.items.isEmpty && !r.overlays.isPresenting && r.controller.notice == nil)
        #expect(try await r.registry.perform(.appCheckForUpdates, .press).message == "failed")
        let toast = try #require(r.toasts.items.first)
        #expect(toast.kind == .warning && toast.title == "Couldn't check for updates" && !r.overlays.isPresenting)
        // A rede volta: a tentativa seguinte (depois do prazo de nova tentativa) acende o aviso.
        r.github.setOffline(false)
        r.clock.advance(UpdateChecker.retryAfterFailure + 1)
        await r.controller.automaticCheck(minimumAge: UpdateChecker.interval)
        #expect(r.controller.notice?.version == AppVersion(0, 2, 1))
    }

    // MARK: Skip This Version

    @Test func skipThisVersionHidesTheNoticeUntilANewerOneAppears() async throws {
        let r = try rig()
        _ = try await r.registry.perform(.appCheckForUpdates, .press)
        #expect(try await r.registry.perform(.dialogUpdateSkip, .press).message == "skipped 0.2.1")
        #expect(!r.sheetIsOpen && r.controller.notice == nil)
        #expect(reason(r.registry.availability(of: .appShowUpdate)) == "No update is known.")
        #expect(r.store.load().skipped == AppVersion(0, 2, 1), "a escolha fica gravada")
        // As checagens automáticas seguintes continuam caladas sobre a versão pulada.
        r.clock.advance(UpdateChecker.interval)
        await r.controller.automaticCheck(minimumAge: UpdateChecker.interval)
        #expect(r.controller.notice == nil)
        // O menu ainda mostra: quem pede vê.
        #expect(try await r.registry.perform(.appCheckForUpdates, .press).message == "update 0.2.1")
        #expect(r.sheetIsOpen && r.controller.notice == nil)
        _ = try await r.registry.perform(.dialogUpdateClose, .press)
        // Uma versão maior sai: o aviso volta.
        r.github.publish("v0.2.2", "v0.2.1")
        r.clock.advance(UpdateChecker.interval)
        await r.controller.automaticCheck(minimumAge: UpdateChecker.interval)
        #expect(r.controller.notice?.version == AppVersion(0, 2, 2))
    }

    // MARK: Toggle

    /// "Check for updates automatically" desligado: o relógio não pergunta nada; só o item do menu.
    @Test func withTheToggleOffOnlyTheMenuItemChecks() async throws {
        let r = try rig()
        r.recorder.automatic = false
        await r.controller.automaticCheck(minimumAge: 0)
        await r.controller.automaticCheck(minimumAge: UpdateChecker.interval)
        #expect(r.github.requests.isEmpty && r.controller.notice == nil)
        _ = try await r.registry.perform(.appCheckForUpdates, .press)
        #expect(r.github.requests.count == 1 && r.sheetIsOpen)
        r.recorder.automatic = true
        r.clock.advance(UpdateChecker.interval)
        await r.controller.automaticCheck(minimumAge: UpdateChecker.interval)
        #expect(r.github.requests.count == 2)
    }

    @Test func theSettingIsOnByDefaultAndTheSwitchTurnsItOff() async throws {
        #expect(AppSettings().general.checkForUpdates)
        // Um banco gravado antes da chave existir abre com o padrão.
        let old = try JSONDecoder().decode(AppSettings.self, from: Data(#"{"general":{"keepAgentsRunning":false}}"#.utf8))
        #expect(old.general.checkForUpdates && !old.general.keepAgentsRunning)
        let flags = SliceFlags(current: .slice4, restricted: false)
        let model = SettingsModel(flags: flags, probe: SettingsModelTests.stub())
        let registry = ActionRegistry(flags: flags, surface: FakeSurface())
        try model.registerActions(in: registry)
        #expect(try await registry.perform(.settingsGeneralCheckForUpdates, .set("off")).message == "off")
        #expect(!model.settings.general.checkForUpdates)
        let saved = try JSONDecoder().decode(AppSettings.self, from: JSONEncoder().encode(model.settings))
        #expect(!saved.general.checkForUpdates)
        #expect(try await registry.perform(.settingsGeneralCheckForUpdates, .press).message == "on")
    }

    // MARK: Build de desenvolvimento

    /// Sem versão de verdade: nenhum pedido, nenhum aviso, e o item do menu diz por quê.
    @Test func aDevelopmentBuildNeverAsksAndTheMenuItemSaysWhy() async throws {
        for version in [nil, "dev", "1.0 (dev)"] as [String?] {
            let r = try rig(installed: version)
            r.store.save(UpdateCheckState(latest: AppRelease(version: AppVersion(9, 0, 0), title: "Racky 9.0.0", notes: "")))
            #expect(!r.controller.isAvailable)
            r.controller.start()
            await r.controller.automaticCheck(minimumAge: 0)
            await r.controller.refreshNotice()
            #expect(r.controller.notice == nil)
            #expect(reason(r.registry.availability(of: .appCheckForUpdates)) == "This build has no version to compare.")
            await #expect(throws: ActionError.self) { _ = try await r.registry.perform(.appCheckForUpdates, .press) }
            #expect(await r.controller.checkNow() == "unavailable")
            #expect(r.github.requests.isEmpty && r.toasts.items.isEmpty && !r.overlays.isPresenting)
            r.controller.stop()
        }
    }

    /// O app montado nos testes (fora de um `.app`, ou numa tela de fixture) nasce sem versão: nunca fala com o GitHub.
    @Test func theAppBuiltInTestsHasNoVersionToCompare() {
        let env = AppEnvironment(environment: ["RACKY_SCREEN": SidebarFixtures.screenID, "RACKY_SLICE": "4"])
        #expect(!env.updates.isAvailable && env.updates.notice == nil)
        #expect(reason(env.registry.availability(of: .appCheckForUpdates)) == "This build has no version to compare.")
        #expect(env.sidebar.updates === env.updates)
    }

    // MARK: Relógio

    /// Pouco depois de abrir e depois uma vez por dia, com o app aberto por dias.
    @Test func theClockChecksShortlyAfterLaunchAndThenOnceADay() async throws {
        let r = try rig()
        let (finished, signal) = AsyncStream<Void>.makeStream()
        // 1 espera do lançamento + 24 voltas de uma hora (segunda checagem) + 24 voltas (terceira) + a espera seguinte.
        let steps = ClockSteps(limit: 50, clock: r.clock, finished: signal)
        r.controller.pause = { await steps.wait($0) }
        r.controller.start()
        for await _ in finished { break }
        r.controller.stop()
        let waits = await steps.waits
        #expect(waits.first == r.controller.launchDelay && waits.dropFirst().allSatisfy { $0 == r.controller.tick })
        #expect(r.github.requests.count == 3, "uma ao abrir e uma por dia em dois dias, não uma por volta do relógio")
        #expect(r.github.requests.dropFirst().allSatisfy { $0.value(forHTTPHeaderField: "If-None-Match") != nil }, "as seguintes são condicionais")
        #expect(r.controller.notice?.version == AppVersion(0, 2, 1))
        #expect(!r.overlays.isPresenting && r.toasts.items.isEmpty)
    }

    /// Em automação, pasta de dados de teste e builds descartáveis o relógio não roda; o aviso já conhecido ainda aparece.
    @Test func withoutScheduleTheClockNeverAsks() async throws {
        let r = try rig()
        r.store.save(UpdateCheckState(etag: "\"e\"", latest: AppRelease(version: AppVersion(0, 3, 0), title: "Racky 0.3.0", notes: ""), lastCheckedAt: r.clock.now))
        r.controller.schedules = false
        r.controller.pause = { _ in Issue.record("the clock must not run") }
        r.controller.start()
        for _ in 0..<200 where r.controller.notice == nil { await Task.yield() }
        #expect(r.controller.notice?.version == AppVersion(0, 3, 0))
        #expect(r.github.requests.isEmpty)
        r.controller.stop()
    }

    // MARK: Sheet

    @Test func copyCopiesTheInstallerCommandAndTheReleasePageOpensInTheBrowser() async throws {
        let r = try rig()
        _ = try await r.registry.perform(.appCheckForUpdates, .press)
        #expect(try await r.registry.perform(.dialogUpdateCopyCommand, .press).message == "copied")
        #expect(r.recorder.copied == ["curl -fsSL https://github.com/gabrielgreco1/racky/releases/latest/download/install.sh | bash"])
        #expect(r.toasts.items.last?.title == "Install command copied")
        #expect(r.sheetIsOpen, "copiar não fecha o sheet")
        _ = try await r.registry.perform(.dialogUpdateOpenRelease, .press)
        #expect(r.recorder.opened.map(\.absoluteString) == ["https://github.com/gabrielgreco1/racky/releases/tag/v0.2.1"])
        #expect(!r.sheetIsOpen)
    }

    /// O que o sheet promete segue o que o Quit faz: com "Keep agents running" os terminais seguem; com agentes vivos, o Quit comum
    /// não encerra o processo e o sheet manda usar Quit Racky Completely.
    @Test func theSheetSaysWhatHappensToRunningAgents() async throws {
        let r = try rig()
        let release = AppRelease(version: AppVersion(0, 2, 1), title: "Racky 0.2.1", notes: "")
        #expect(r.controller.sheetModel(for: release) == UpdateSheetModel(release: release, installed: "0.2.0", keepsAgentsRunning: true, runningAgents: 0))
        #expect(UpdateExpectation.sentence(keepsAgentsRunning: true).hasPrefix("Agents and terminals keep running in the background during the update"))
        #expect(UpdateExpectation.sentence(keepsAgentsRunning: true).hasSuffix("computers stop when Racky quits."))
        #expect(UpdateExpectation.quitStep(keepsAgentsRunning: true, runningAgents: 0) == nil)
        r.recorder.runningAgents = 3
        let busy = r.controller.sheetModel(for: release)
        let step = try #require(UpdateExpectation.quitStep(keepsAgentsRunning: busy.keepsAgentsRunning, runningAgents: busy.runningAgents))
        #expect(step.hasPrefix("3 agents are running: first choose Quit Racky Completely") && step.contains("\"Racky is still open\""))
        #expect(UpdateExpectation.quitStep(keepsAgentsRunning: true, runningAgents: 1)?.hasPrefix("1 agent is running:") == true)
        // A promessa do sheet e a política do Quit dizem a mesma coisa.
        #expect(QuitPolicy.decide(reason: .user, counts: LiveProcessCounts(agents: 3), preferences: QuitPreferences(keepAgentsRunning: true, askBeforeQuit: false)) == .keepRunning)
        #expect(QuitPolicy.decide(reason: .completely, counts: LiveProcessCounts(agents: 3), preferences: QuitPreferences()) == .quitNow)
        #expect(QuitPolicy.decide(reason: .user, counts: LiveProcessCounts(shells: 2), preferences: QuitPreferences()) == .quitNow)
        r.recorder.keepsAgentsRunning = false
        let stops = r.controller.sheetModel(for: release)
        #expect(UpdateExpectation.sentence(keepsAgentsRunning: stops.keepsAgentsRunning).contains("stops your agents and terminals"))
        #expect(UpdateExpectation.quitStep(keepsAgentsRunning: false, runningAgents: 3) == nil)
        #expect(QuitPolicy.decide(reason: .user, counts: LiveProcessCounts(agents: 3), preferences: QuitPreferences(keepAgentsRunning: false, askBeforeQuit: false)) == .stopAllAndQuit)
    }

    // MARK: Menu

    @Test func theAppMenuHasCheckForUpdatesRightAfterAbout() throws {
        let r = try rig()
        let menu = MainMenu.build(registry: r.registry)
        let app = try #require(menu.items.first?.submenu)
        let index = try #require(app.items.firstIndex { $0.title == "Check for Updates…" })
        #expect(app.items[index - 1].title == "About Racky")
        let item = try #require(app.items[index] as? ActionMenuItem)
        #expect(item.actionID == .appCheckForUpdates && item.isEnabled)
        #expect(item.accessibilityIdentifier() == "menu.racky.checkForUpdates")
        let dev = try rig(installed: nil)
        let devMenu = MainMenu.build(registry: dev.registry)
        let devItem = try #require(devMenu.items.first?.submenu?.items.first { $0.title == "Check for Updates…" })
        #expect(!devItem.isEnabled && devItem.toolTip == "This build has no version to compare.")
    }

    // MARK: Snapshots

    func render(_ view: some View, size: CGSize, name: String, line: UInt = #line) {
        DSFonts.registerIfNeeded()
        let previous = MotionPolicy.shared.preference
        MotionPolicy.shared.preference = .on
        defer { MotionPolicy.shared.preference = previous }
        let host = NSHostingView(rootView: view.frame(width: size.width, height: size.height).environment(\.colorScheme, .dark))
        host.frame = NSRect(origin: .zero, size: size)
        host.appearance = NSAppearance(named: .darkAqua)
        host.layoutSubtreeIfNeeded()
        withSnapshotTesting(record: ComponentSnapshotTests.recording) {
            assertPixelSnapshot(of: host, as: .image(precision: 0.98, perceptualPrecision: 0.97), named: name, testName: "update", line: line)
        }
    }

    /// O aviso no rodapé da sidebar de verdade, na largura padrão e na mínima.
    @Test func noticeSitsQuietlyInTheSidebarFooter() {
        for (name, width) in [("sidebarNotice", DS.Layout.sidebarWidth), ("sidebarNoticeNarrow", DS.Layout.sidebarMinWidth)] {
            let env = AppEnvironment(environment: ["RACKY_SLICE": "4", "RACKY_SCREEN": SidebarFixtures.screenID])
            env.sidebar.clock = { SidebarSnapshotTests.now }
            env.updates.preview(notice: AppRelease(version: AppVersion(0, 2, 1), title: "Racky 0.2.1", notes: ""))
            let size = CGSize(width: width, height: 360)
            let view = SidebarView(model: env.sidebar)
                .environment(\.actionRegistry, env.registry)
                .environment(\.elementStore, env.elements)
            render(view, size: size, name: name)
        }
    }

    @Test func sheetShowsVersionNotesCommandAndWhatToExpect() throws {
        let r = try rig()
        func sheet(_ model: UpdateSheetModel) -> some View {
            UpdateSheetContent(model: model)
                .frame(width: DS.Layout.dialogWidth)
                .background(RoundedRectangle(cornerRadius: DS.Radius.card).fill(DS.Color.overlaySolid))
                .padding(DS.Space.s4)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                .background(DS.Color.canvas)
                .environment(\.actionRegistry, r.registry)
                .environment(\.elementStore, UIElementStore())
        }
        let notes = """
            What's Changed
            • Terminals reconnect after the Mac sleeps
            • The first computer of a session starts in about two seconds
            • Fixed: the sidebar lost its selection after archiving a session

            Full Changelog: https://github.com/gabrielgreco1/racky/compare/v0.2.0...v0.2.1
            """
        let release = AppRelease(version: AppVersion(0, 2, 1), title: "Racky 0.2.1", notes: notes)
        let width = DS.Layout.dialogWidth + 2 * DS.Space.s4
        render(sheet(UpdateSheetModel(release: release, installed: "0.2.0")), size: CGSize(width: width, height: 520), name: "sheet")
        render(
            sheet(UpdateSheetModel(release: release, installed: "0.2.0", keepsAgentsRunning: true, runningAgents: 3)),
            size: CGSize(width: width, height: 580), name: "sheetAgentsRunning")
        let bare = AppRelease(version: AppVersion(0, 10, 0), title: "Racky 0.10.0", notes: "")
        render(
            sheet(UpdateSheetModel(release: bare, installed: "0.9.9", keepsAgentsRunning: false, runningAgents: 2)),
            size: CGSize(width: width, height: 400), name: "sheetNoNotes")
    }
}
