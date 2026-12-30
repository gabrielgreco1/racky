import RackyCore
import RackyProtocol
import RackyStore
import Foundation
import Testing

@testable import RackyUI

/// Os primeiros minutos de um usuário novo com o `AppEnvironment` de produção (sem injetar nada além da sonda dos CLIs): `Log In`
/// sem sessão nenhuma, a tela inicial num Mac só com o Codex, o agente instalado depois de o onboarding fechar e o Store que não abre.
@MainActor
@Suite(.serialized, .offscreenAppKit) struct FirstRunTests {
    /// Estado de instalação que os testes trocam no meio do caminho (na main, como o modelo).
    @MainActor final class Installed {
        private var value: Set<TerminalProvider>
        init(_ value: Set<TerminalProvider>) { self.value = value }
        func contains(_ p: TerminalProvider) -> Bool { value.contains(p) }
        func insert(_ p: TerminalProvider) { value.insert(p) }
    }

    static func probe(_ installed: Installed, loggedIn: Bool = true) -> AgentProbe {
        { provider, _ in
            guard await installed.contains(provider) else { return CLIProbeResult(provider: provider, executable: nil, login: .unknown("not installed")) }
            return CLIProbeResult(
                provider: provider, executable: "/bin/\(provider.rawValue)", version: CLIVersion(1, 0, 0), login: loggedIn ? .loggedIn : .loggedOut)
        }
    }

    struct Rig {
        let env: AppEnvironment
        let root: URL
        var registry: ActionRegistry { env.registry }
    }

    func make(installed: Installed, loggedIn: Bool = true, onboarding: Bool = false, breakStore: Bool = false) async throws -> Rig {
        let root = URL(fileURLWithPath: "/tmp/abf-\(UInt32.random(in: 0 ... 0xFFFFFF))", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        // Um arquivo no lugar da pasta `db`: o Store não consegue criar a pasta e a abertura falha.
        if breakStore { try Data("x".utf8).write(to: root.appendingPathComponent("db")) }
        var environment = ["RACKY_HOME": root.path, "RACKY_AUTOMATION": "1", "RACKY_TEST_HEADLESS": "1"]
        if !onboarding { environment["RACKY_SKIP_ONBOARDING"] = "1" }
        let env = AppEnvironment(environment: environment)
        env.settings.probe = Self.probe(installed, loggedIn: loggedIn)
        await env.start()
        await env.settings.refreshAgents(force: false)
        return Rig(env: env, root: root)
    }

    func cleanup(_ rig: Rig) async {
        await rig.env.workspace.settlePersistence()
        try? await rig.env.workspace.store?.close()
        try? FileManager.default.removeItem(at: rig.root)
    }

    func waitFor(_ condition: () -> Bool) async throws {
        for _ in 0 ..< 250 where !condition() { try await Task.sleep(for: .milliseconds(20)) }
    }

    // MARK: Log In

    /// Primeira abertura: o onboarding está na tela, não existe sessão nem pane. `Log In` abre uma sessão com o comando oficial.
    @Test func logInOnTheFirstRunOpensATerminalWithTheOfficialCommand() async throws {
        let rig = try await make(installed: Installed([.claude]), loggedIn: false, onboarding: true)
        defer { Task { await cleanup(rig) } }
        try await waitFor { rig.env.onboarding.isVisible }
        #expect(rig.env.onboarding.isVisible, "sem registro de onboarding, ele abre sozinho")
        #expect(!rig.env.workspace.isLoaded, "primeira abertura: nenhuma sessão")
        #expect(rig.registry.availability(of: .accountLogIn) == .enabled, "o Log In não pode nascer desabilitado em produção")
        #expect(rig.env.onboarding.items.first { $0.provider == .claude }?.isLoggedOut == true)

        _ = try await rig.registry.perform(.accountLogIn, .select("claude"))

        let store = try #require(rig.env.workspace.store)
        let sessions = try await store.sessions()
        let session = try #require(sessions.first)
        #expect(sessions.count == 1 && session.kind == .clean && session.title == "Log in to Claude Code")
        let tabs = try await store.tabs(sessionID: session.id)
        let terminalID = try #require(tabs.first?.layout.terminalIDs.first)
        let terminal = try #require(try await store.terminal(id: terminalID))
        #expect(terminal.provider == .custom)
        #expect(terminal.launchSpec.customArgv == ["claude", "/login"])
        #expect(!rig.env.onboarding.isVisible, "o onboarding sai da frente do terminal")
        #expect(rig.env.onboarding.record == nil, "sem ficar registrado como concluído: volta na próxima abertura")
        try await waitFor { rig.env.workspace.isLoaded }
        #expect(rig.env.workspace.focusedTerminalID == terminalID, "a sessão do login fica selecionada")
        #expect(rig.env.toasts.items.contains { $0.title == "Finish logging in to Claude Code in the terminal." })
    }

    /// Com uma sessão aberta (Settings › Agents), o login é uma tab nela, e o Settings sai da frente.
    @Test func logInWithASessionOpenAddsATabAndClosesSettings() async throws {
        let rig = try await make(installed: Installed([.claude, .codex]), loggedIn: false)
        defer { Task { await cleanup(rig) } }
        _ = try await rig.registry.perform(.sessionNewClean, .press)
        try await waitFor { rig.env.workspace.isLoaded }
        let before = rig.env.workspace.tabs.count
        rig.env.settings.open(section: "agents")
        _ = try await rig.registry.perform(.accountLogIn, .select("codex"))
        #expect(rig.env.workspace.tabs.count == before + 1)
        let terminal = try #require(rig.env.workspace.focusedTerminalID.flatMap { rig.env.workspace.terminal($0) })
        #expect(terminal.provider == .custom && terminal.launchSpec.customArgv == ["codex", "login"])
        #expect(!rig.env.settings.isOpen, "o terminal do login não fica escondido atrás do Settings")
        let sessions = try await #require(rig.env.workspace.store).sessions()
        #expect(sessions.count == 1, "nenhuma sessão extra")
    }

    /// Sem Store não há onde abrir terminal: o clique não some, o comando vai para a área de transferência e o erro diz o que fazer.
    @Test func logInWithoutAStoreCopiesTheCommandAndSaysSo() async throws {
        let rig = try await make(installed: Installed([.codex]), loggedIn: false, breakStore: true)
        defer { Task { await cleanup(rig) } }
        var copied: [String] = []
        rig.env.onboarding.copyToPasteboard = { copied.append($0) }
        await #expect(throws: ActionError.failed(
            .accountLogIn, message: "Racky couldn't open a terminal. \"codex login\" was copied: paste it into Terminal, then choose Check Again.")
        ) {
            _ = try await rig.registry.perform(.accountLogIn, .select("codex"))
        }
        #expect(copied == ["codex login"])
    }

    // MARK: Tela inicial num Mac só com o Codex

    @Test func aMacWithOnlyCodexStartsCodexFromItsTileAndFromTheDefaultShortcut() async throws {
        let rig = try await make(installed: Installed([.codex]))
        defer { Task { await cleanup(rig) } }
        #expect(rig.env.settings.settings.agents.defaultAgent == .claude, "o padrão de fábrica continua gravado")
        #expect(rig.env.settings.effectiveDefaultAgent == .codex, "mas vale o agente que existe")
        #expect(rig.registry.availability(of: .sessionNewClean) == .enabled, "o card do Codex não depende do Claude Code")

        // O card do Codex.
        _ = try await rig.registry.perform(.sessionNewClean, .set(#"{"provider":"codex"}"#))
        try await waitFor { rig.env.workspace.isLoaded }
        #expect(rig.env.workspace.focusedTerminalID.flatMap { rig.env.workspace.terminal($0) }?.provider == .codex)

        // ⇧⌘N (sem agente no pedido) e ⌥⌘T usam o agente instalado.
        let first = rig.env.workspace.focusedTerminalID
        _ = try await rig.registry.perform(.sessionNewClean, .press)
        try await waitFor { rig.env.workspace.focusedTerminalID != first && rig.env.workspace.isLoaded }
        #expect(rig.env.workspace.focusedTerminalID.flatMap { rig.env.workspace.terminal($0) }?.provider == .codex)
        #expect(rig.registry.availability(of: .tabNewAgent) == .enabled)
        _ = try await rig.registry.perform(.tabNewAgent, .press)
        #expect(rig.env.workspace.focusedTerminalID.flatMap { rig.env.workspace.terminal($0) }?.provider == .codex)

        // Um agente que não está instalado é recusado com o motivo, sem criar sessão.
        let count = try await #require(rig.env.workspace.store).sessions().count
        await #expect(throws: ActionError.failed(.sessionNewClean, message: "Claude Code isn't installed.")) {
            _ = try await rig.registry.perform(.sessionNewClean, .set(#"{"provider":"claude"}"#))
        }
        #expect(try await #require(rig.env.workspace.store).sessions().count == count)
    }

    @Test func withNoAgentInstalledTheDefaultActionsSayWhatToInstall() async throws {
        let rig = try await make(installed: Installed([]))
        defer { Task { await cleanup(rig) } }
        #expect(rig.env.settings.effectiveDefaultAgent == .claude)
        #expect(rig.registry.availability(of: .sessionNewClean) == .disabled(reason: "Install Claude Code or choose another default agent."))
    }

    /// Um clique num controle desabilitado que mesmo assim chega ao registro (atalho, menu aberto antes da mudança) explica a recusa.
    @Test func aRefusedClickTellsTheUserWhy() async throws {
        let rig = try await make(installed: Installed([]))
        defer { Task { await cleanup(rig) } }
        var failures: [String] = []
        rig.registry.onUIFailure = { _, _, message in failures.append(message) }
        await rig.registry.performFromUI(.sessionNewClean, .press)
        #expect(failures.isEmpty, "campos de texto disparam a cada tecla: o padrão continua calado")
        await rig.registry.performFromUI(.sessionNewClean, .press, explainingRefusal: true)
        #expect(failures == ["Install Claude Code or choose another default agent."])
    }

    // MARK: Agente instalado depois

    @Test func anAgentInstalledAfterSetupIsNoticedWhenTheAppComesBack() async throws {
        let installed = Installed([])
        let rig = try await make(installed: installed)
        defer { Task { await cleanup(rig) } }
        #expect(rig.env.settings.agent(.claude)?.installedState == false)
        installed.insert(.claude)
        await rig.env.settings.refreshMissingAgents()  // o que o AppDelegate chama em `applicationDidBecomeActive`
        #expect(rig.env.settings.agent(.claude)?.installedState == true)
        #expect(rig.registry.availability(of: .sessionNewClean) == .enabled)
    }

    @Test func withEveryAgentInstalledComingBackProbesNothing() async throws {
        let rig = try await make(installed: Installed([.claude, .codex, .opencode]))
        defer { Task { await cleanup(rig) } }
        let calls = Installed([])
        rig.env.settings.probe = { provider, _ in
            await calls.insert(provider)
            return CLIProbeResult(provider: provider, executable: nil, login: .unknown("not installed"))
        }
        await rig.env.settings.refreshMissingAgents()
        #expect(AgentCatalog.providers.allSatisfy { !calls.contains($0) })
    }

    // MARK: Store que não abre

    @Test func aStoreThatFailsToOpenShowsABlockingErrorWithTheWayOut() async throws {
        let rig = try await make(installed: Installed([.claude]), breakStore: true)
        defer { Task { await cleanup(rig) } }
        #expect(rig.env.workspace.store == nil)
        let top = try #require(rig.env.overlays.top)
        #expect(top.spec.name == AppEnvironment.storeFailedOverlay)
        #expect(top.spec.cancelAction == .helpRevealLogs)
        rig.env.overlays.scrimClicked()
        #expect(rig.env.overlays.top?.spec.name == AppEnvironment.storeFailedOverlay, "clicar fora não some com o aviso")
        #expect(rig.registry.availability(of: .helpRevealLogs) == .enabled && rig.registry.availability(of: .appQuit) == .enabled)
    }

    /// O composer criava a linha "Preparing…" e ela ficava para sempre quando o launcher ainda não tinha Store.
    @Test func aSessionSubmittedBeforeTheStoreOpensFailsItsPendingRow() async throws {
        let rig = try await make(installed: Installed([.claude]), breakStore: true)
        defer { Task { await cleanup(rig) } }
        let launcher = SessionLauncher(
            sidebar: rig.env.sidebar, workspace: rig.env.workspace, elements: rig.env.elements, sessionsRoot: { rig.root })
        let request = SessionCreationRequest(
            title: "demo", target: .cleanFolder(path: rig.root.path, managed: false), spec: LaunchSpec(provider: .claude))
        let pending = launcher.begin(request, projectID: nil)
        let row = try #require(rig.env.sidebar.pending(pending))
        #expect(row.failure == "The store isn't open yet")
        #expect(row.recoveries == [.tryAgain])
    }
}
