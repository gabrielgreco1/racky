import AppKit
import RackyCore
import RackyPlatform
import RackyProtocol
import RackyStore
import Foundation

extension AppEnvironment {
    /// O ambiente do serviço dos pipelines. O login da nuvem roda com o mesmo `PATH`, para achar o mesmo programa.
    static func pipelineEnvironment(
        _ environment: [String: String], userHome: UserHome, login: @escaping @Sendable () async -> [String: String]
    ) -> @Sendable @concurrent () async -> [String: String] {
        let helper = helperPath(environment), home = userHome.url, contained = userHome.isRedirected
        return {
            let shell = await login()
            let git = await BlockingIOBridge.run { GitProcessRunner.findExecutable() }
            return PipelineEnvironment.make(app: environment, login: shell, userHome: home, contained: contained, helper: helper, git: git)
        }
    }

    static func makePipelineServer(
        environment: [String: String], storeRoot: URL, automation: Bool, service: @escaping @Sendable @concurrent () async -> [String: String]
    ) -> PipelineServer {
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0-dev"
        var setup = PipelineServer.Setup(
            home: storeRoot, source: RuntimeContextLocator.root(environment: environment, bundleURL: Bundle.main.bundleURL)?.appendingPathComponent("pipelines", isDirectory: true),
            version: version, automation: automation, environment: service)
        if let python = PinnedPython.replacement(in: environment) { setup.python = { _ in python } }
        return PipelineServer(setup)
    }

    /// Com o canal de automação ligado ninguém aprova pela pessoa. Exceção: o desenvolvimento, numa casa de mentira, onde o "sim" também é de mentira.
    static func makePipelineWindow(environment: [String: String], userHome: UserHome, overlays: OverlayRouter, automated: Bool) -> PipelineWindow {
        let rehearsal = isRehearsal(environment, automation: automated, userHome: userHome)
        let window = PipelineWindow(overlays: overlays, refusesApprovals: automated && !rehearsal, owner: rehearsal ? OwnerCheck { _ in .yes } : .system)
        if automated {
            window.bringForward = {}
            window.opensInFront = false
        }
        return window
    }

    /// Antes de o Store abrir: a tela já pode pedir, e espera.
    func wirePipelineServer() {
        pipelines.attach(pipelineServer)
        if !automationEnabled, !headless { pipelineWindow.bringForward = { [weak self] in self?.comeForward() } }
        attention?.openPipeline = { [weak self] topic in
            guard let self else { return }
            pipelineWindow.bringForward()
            if settings.isOpen { settings.close() }
            // Uma conversa daqui é o terminal dela.
            if case .chat(let id) = topic, pipelineSessionWindow?.show(id) == true { return }
            pipelines.open(topic: topic)
        }
        do { try pipelineWindow.register(in: registry) } catch { LogFacade(.app, category: "pipelines").publicError("duplicate confirm registration") }
    }

    /// Quem responde aos pedidos do serviço. Cada parte do app que o serviço usa entra nesta lista, na sua linha.
    func attachPipelineServer(store: RackyStore) async {
        pipelineWindow.app = self
        let home = StorePaths.default(environment: environmentVariables).root, sessions = makePipelineSessions(store: store)
        let vault = PipelineVault(SecretVault(store: store, keyring: userHome.keyring))
        pipelines.visited = { Task { await vault.personIsHere() } }
        if pipelines.place != nil { await vault.personIsHere() }
        await pipelineServer.attach([
            vault,
            PipelineMac(host: pipelineWindow, home: home, environment: pipelineServiceEnvironment),
            sessions,
            makePipelineComputers(home: home),
        ] + makePipelineChats(sessions: sessions))
    }
}

/// O que o serviço pede e só a janela faz.
@MainActor
final class PipelineWindow: PipelineMacHost {
    /// Trocados nos testes: nenhum deles abre um site.
    var openURL: (URL) -> Bool = { NSWorkspace.shared.open($0) }
    var bringForward: () -> Void = { NSApp?.activate() }
    weak var app: AppEnvironment?

    let confirmation: MacConfirmation
    let signInWindow = SignInWindow()
    /// Falso com o app sendo testado: a janela abre atrás de quem está trabalhando.
    var opensInFront = true
    /// Um agente que testa o app não aprova por uma pessoa.
    var refusesApprovals: Bool
    private static let textEdit = "com.apple.TextEdit"

    init(overlays: OverlayRouter, refusesApprovals: Bool, owner: OwnerCheck = .system) {
        confirmation = MacConfirmation(overlays: overlays, owner: owner)
        self.refusesApprovals = refusesApprovals
    }

    func register(in registry: ActionRegistry) throws {
        try confirmation.register(in: registry)
        try signInWindow.register(in: registry)
    }

    func signIn(title: String, address: URL, hosts: [String]) async throws -> (cookies: [BridgeCookie], agent: String, at: String)? {
        // Um agente que testa o app não leva o login de uma pessoa.
        guard !refusesApprovals else {
            throw PipelineMac.Refusal(String(localized: "Sign-in windows are off while Racky is being automated. Sign in from a normal Racky window.", bundle: .module))
        }
        bringForward()
        return try await signInWindow.ask(title: title, address: address, hosts: hosts, inFront: opensInFront)
    }

    func openPage(_ url: URL) async throws {
        guard openURL(url) else { throw PipelineMac.Refusal(String(localized: "No browser opened this address. Choose a default browser in System Settings.", bundle: .module)) }
    }

    func openFile(_ file: URL, line: Int?) async throws {
        guard let openIn = app?.openIn else { throw PipelineMac.Refusal(String(localized: "Racky is still opening. Try again in a moment.", bundle: .module)) }
        do {
            if let editor = openIn.preferredEditor() {
                _ = try await openIn.openFile(file, target: editor.id, line: line)
            } else if let editor = openIn.system.applicationURL(Self.textEdit) {
                try await openIn.system.open(file, editor)
            } else {
                throw PipelineMac.Refusal(String(localized: "There is no editor on this Mac to open this file.", bundle: .module))
            }
        } catch let refusal as PipelineMac.Refusal { throw refusal } catch {
            throw PipelineMac.Refusal(String(localized: "The editor did not open this file. Open it once by hand, then try again.", bundle: .module))
        }
    }

    func openTerminal(title: String, argv: [String]) async throws {
        do {
            guard let app else { throw CancellationError() }
            try await app.openTerminal(named: title, argv)
        } catch { throw PipelineMac.Refusal(String(localized: "Racky could not open a terminal. Try again.", bundle: .module)) }
        bringForward()
    }

    func notify(title: String, text: String, open: PipelineTopic?) async {
        await app?.attention?.notifyPipeline(title: title, text: text, open: open)
    }

    func confirm(title: String, lines: [String]) async throws -> Bool {
        guard !refusesApprovals else {
            throw PipelineMac.Refusal(String(localized: "Approvals are off while Racky is being automated. Approve it in a normal Racky window.", bundle: .module))
        }
        bringForward()
        do {
            return try await confirmation.ask(title: title, lines: lines)
        } catch MacConfirmation.Trouble.busy {
            throw PipelineMac.Refusal(String(localized: "Racky is showing something else that needs you. Close it, then try again.", bundle: .module))
        } catch MacConfirmation.Trouble.noPassword {
            throw PipelineMac.Refusal(String(localized: "This Mac has no password, so Racky cannot check that it is you. Approve this in Racky instead.", bundle: .module))
        }
    }
}
