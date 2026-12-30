import RackyCore
import RackyDesignSystem
import RackyPlatform
import RackyProtocol
import AppKit
import Foundation
import Observation
import SwiftUI

/// Contas do Claude na UI (03 §5.1): o chip da status bar, o menu dele, mover a sessão e a lista em Settings › Agents. A regra mora no
/// `AccountRegistry`, o mesmo do `racky account`; aqui só a tela dele. Com uma conta nada aparece fora do Settings.
@MainActor
@Observable
final class AccountsController {
    private(set) var snapshot: AccountSnapshot
    /// O que `claude auth status` disse de cada conta (só o que já foi perguntado).
    var statuses: [String: AccountStatus] = [:]
    private(set) var checking: Set<String> = []
    /// Uso das contas além da principal (a principal é a do Insights, como sempre foi).
    private(set) var usage: [String: AccountUsage] = [:]
    /// Settings: o campo da conta nova está aberto.
    private(set) var adding = false
    var newName = ""
    private(set) var addError: String?
    private(set) var editingID: String?
    private(set) var renameError: String?

    @ObservationIgnored let registry: AccountRegistry
    @ObservationIgnored let probe: AccountProbe
    @ObservationIgnored private let overlays: OverlayRouter
    @ObservationIgnored private let elements: UIElementStore
    @ObservationIgnored private let toasts: ToastCenter
    @ObservationIgnored private weak var actions: ActionRegistry?
    @ObservationIgnored private var watcher: (any DispatchSourceFileSystemObject)?
    @ObservationIgnored private var resolved: [String: AccountResolution] = [:]
    @ObservationIgnored private var usageReadAt: [String: Date] = [:]
    @ObservationIgnored private var statusesReadAt: Date?
    /// Logins abertos num terminal, à espera do fim dele: terminal → conta.
    @ObservationIgnored private var signIns: [UUID: String] = [:]
    @ObservationIgnored private var pendingRemoval: String?
    @ObservationIgnored private var pendingMove: UUID?
    @ObservationIgnored private var pendingShell: (lines: String, file: URL)?

    /// Pasta da sessão selecionada.
    @ObservationIgnored var currentFolder: @MainActor () -> String? = { nil }
    @ObservationIgnored var focusedTerminal: @MainActor () -> Terminal? = { nil }
    @ObservationIgnored var terminal: @MainActor (UUID) -> Terminal? = { _ in nil }
    @ObservationIgnored var openTerminals: @MainActor () -> [Terminal] = { [] }
    @ObservationIgnored var profiles: @MainActor () -> ProfileCatalog = { ProfileCatalog() }
    /// O agente está no meio de um turno ou esperando uma resposta.
    @ObservationIgnored var isBusy: @MainActor (Terminal) -> Bool = { _ in false }
    @ObservationIgnored var relaunch: @MainActor (UUID, _ accountID: String) async -> Void = { _, _ in }
    /// Abre um terminal com o login oficial na pasta da conta e devolve o terminal.
    @ObservationIgnored var openSignIn: @MainActor (AgentAccount) async throws -> UUID? = { _ in nil }
    /// Login feito: o terminal dele não tem mais o que mostrar.
    @ObservationIgnored var closeSignIn: @MainActor (UUID) -> Void = { _ in }
    @ObservationIgnored var openSettings: @MainActor () -> Void = {}
    @ObservationIgnored var helperPath: String?

    init(probe: AccountProbe, overlays: OverlayRouter, elements: UIElementStore, toasts: ToastCenter) {
        self.probe = probe
        registry = probe.registry
        snapshot = probe.registry.load()
        self.overlays = overlays
        self.elements = elements
        self.toasts = toasts
        watch()
    }

    // MARK: Consultas

    /// Só com duas contas há o que trocar.
    var isVisible: Bool { snapshot.hasChoice }

    /// A conta que uma sessão nova do Claude usa agora, na pasta da sessão selecionada.
    var inUse: AccountResolution {
        let folder = currentFolder() ?? registry.home.path
        let snapshot = snapshot
        if let known = resolved[folder] { return known }
        let resolution = snapshot.resolve(directory: folder)
        resolved[folder] = resolution
        return resolution
    }

    /// A conta de um terminal do Claude. `nil` quando ela não é daqui: outro agente, ou um perfil que aponta a própria pasta.
    func account(of terminal: Terminal) -> AgentAccount? {
        guard terminal.provider == .claude else { return nil }
        let spec = terminal.launchSpec
        let variable = registry.kind.environmentVariable
        let profile = profiles().resolve(provider: .claude, explicitID: spec.profileID, projectID: nil)
        guard spec.envOverrides[variable] == nil, profile?.env[variable] == nil else { return nil }
        return snapshot.account(id: spec.accountID ?? AgentAccount.mainID)
    }

    /// A sessão do Claude em foco, quando ela está em outra conta que não a em uso.
    var movable: (terminal: Terminal, from: AgentAccount, to: AgentAccount)? {
        guard isVisible, let terminal = focusedTerminal(), terminal.state == .running, let from = account(of: terminal) else { return nil }
        let to = inUse.account
        return from.id == to.id ? nil : (terminal, from, to)
    }

    /// Uso a mostrar na barra. `nil` = o da conta principal, que o Insights já lê.
    var usageOverride: AccountUsageOverride? {
        guard isVisible else { return nil }
        let account = inUse.account
        return account.isMain ? nil : AccountUsageOverride(usage: usage[account.id])
    }

    /// Como a conta se chama. O que o Claude acabou de dizer vence o que estava guardado; com uma conta só não há nada guardado.
    func title(of account: AgentAccount) -> String {
        if let name = account.givenName { return name }
        if let email = statuses[account.id]?.email { return email }
        if account.email == nil, checking.contains(account.id) { return String(localized: "Checking…", bundle: .module) }
        return account.name
    }

    /// Outra conta da lista que está no mesmo login: a pessoa autorizou no navegador a conta que já usava.
    func twin(of account: AgentAccount) -> AgentAccount? {
        guard let email = statuses[account.id]?.email else { return nil }
        return snapshot.accounts.prefix { $0.id != account.id }.first { statuses[$0.id]?.email?.caseInsensitiveCompare(email) == .orderedSame }
    }

    // MARK: Leitura

    func refresh() {
        let next = registry.load()
        resolved = [:]
        if next != snapshot { snapshot = next }
        if watcher == nil { watch() }
        refreshUsage()
    }

    /// `racky account use` num terminal aparece no chip na hora. Sem a pasta do registro (uma conta só) não há o que olhar.
    private func watch() {
        let fd = open(registry.root.path, O_EVTONLY | O_CLOEXEC)
        guard fd >= 0 else { return }
        let source = DispatchSource.makeFileSystemObjectSource(fileDescriptor: fd, eventMask: [.write, .delete, .rename], queue: .main)
        source.setEventHandler { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                if !self.registry.isPresent {
                    self.watcher?.cancel()
                    self.watcher = nil
                }
                self.refresh()
            }
        }
        source.setCancelHandler { close(fd) }
        source.resume()
        watcher = source
    }

    /// Pergunta ao Claude de cada conta quem está nela. Sem resposta, fica o que já se sabia.
    func refreshStatuses(only id: String? = nil) async {
        if id == nil { statusesReadAt = Date() }
        for account in snapshot.accounts where id == nil || account.id == id {
            guard checking.insert(account.id).inserted else { continue }
            let status = await probe.status(account)
            checking.remove(account.id)
            if let status { statuses[account.id] = status }
        }
        // Um login repetido não vira o e-mail da conta: o próximo Log In ainda precisa do que a pessoa digitou.
        let repeated = snapshot.accounts.filter { twin(of: $0) != nil }.map(\.id)
        try? registry.remember(emails: statuses.compactMapValues(\.email).filter { !repeated.contains($0.key) })
        refresh()
    }

    /// Ao abrir o app e ao voltar para ele: um `/login` feito numa sessão troca a conta por baixo. Com uma conta só não pergunta nada.
    func refreshStatusesIfOld() {
        guard isVisible, statusesReadAt.map({ Date().timeIntervalSince($0) > 300 }) ?? true else { return }
        Task { await refreshStatuses() }
    }

    /// No máximo uma leitura a cada 5 min por conta, e só da conta em uso.
    func refreshUsage(force: Bool = false) {
        let account = inUse.account
        guard isVisible, !account.isMain else { return }
        if !force, let last = usageReadAt[account.id], Date().timeIntervalSince(last) < 300 { return }
        usageReadAt[account.id] = Date()
        Task {
            let read = await probe.usage(account)
            usage[account.id] = read
        }
    }

    /// Um terminal de login terminou: pergunta ao Claude se a conta entrou e diz.
    func terminalsChanged() {
        refreshUsage()
        for (terminalID, accountID) in signIns {
            let current = terminal(terminalID)
            if let current, [.notStarted, .launching, .running].contains(current.state) { continue }
            signIns[terminalID] = nil
            confirmSignIn(accountID, terminalID: terminalID)
        }
    }

    private func confirmSignIn(_ id: String, terminalID: UUID) {
        guard let account = snapshot.account(id: id) else { return }
        Task {
            await refreshStatuses(only: id)
            guard let status = statuses[id] else { return }
            let name = title(of: account)
            if status.loggedIn, let twin = twin(of: account) {
                closeSignIn(terminalID)
                toasts.show(
                    kind: .error, title: String(localized: "That's the account you already had: \(title(of: twin)).", bundle: .module),
                    detail: String(localized: "Your browser was still in it. Switch accounts at claude.ai, then log in again.", bundle: .module))
                openSettings()
            } else if status.loggedIn {
                closeSignIn(terminalID)
                toasts.show(kind: .success, title: String(localized: "Signed in to \(name).", bundle: .module), detail: status.email)
                refreshUsage(force: true)
            } else {
                toasts.show(
                    kind: .info, title: String(localized: "\(name) isn't signed in yet.", bundle: .module),
                    detail: String(localized: "Sign in from Settings › Agents.", bundle: .module))
            }
        }
    }

    // MARK: Ações

    func register(in actions: ActionRegistry) throws {
        self.actions = actions
        func attempt<T>(_ id: ActionID, _ body: () throws -> T) throws -> T {
            do { return try body() } catch let error as AccountError {
                throw ActionError.failed(id, message: error.errorDescription ?? "\(error)")
            }
        }
        func account(_ arg: ActionArgument, _ id: ActionID) throws -> AgentAccount {
            guard let account = arg.value.flatMap({ snapshot.account(id: $0) }) else {
                throw ActionError.failed(id, message: String(localized: "No such account.", bundle: .module))
            }
            return account
        }
        let needsTwo: @MainActor () -> ActionAvailability = { [unowned self] in
            isVisible ? .enabled : .disabled(reason: String(localized: "Add a second Claude account first.", bundle: .module))
        }
        try actions.register(.accountMenu, enablement: needsTwo) { [unowned self] _ in
            refresh()
            return presentMenu() ? "menu" : "settings"
        }
        try actions.register(.accountUse, enablement: needsTwo) { [unowned self] arg in
            let chosen = try account(arg, .accountUse)
            try attempt(.accountUse) {
                if let folder = inUse.localFolder { try registry.use(id: chosen.id, inFolder: folder) } else { try registry.use(id: chosen.id) }
            }
            refresh()
            if overlays.popoverIsOpen { overlays.dismissPopover() }
            return chosen.id
        }
        try actions.register(
            .accountUseOnlyHere,
            enablement: { [unowned self] in
                guard isVisible else { return needsTwo() }
                return currentFolder() == nil ? .disabled(reason: String(localized: "Select a session first.", bundle: .module)) : .enabled
            }
        ) { [unowned self] _ in
            guard let folder = currentFolder() else { throw ActionError.failed(.accountUseOnlyHere, message: String(localized: "Select a session first.", bundle: .module)) }
            let now = inUse
            try attempt(.accountUseOnlyHere) {
                if let local = now.localFolder { try registry.use(id: nil, inFolder: local) } else {
                    try registry.use(id: now.account.id, inFolder: registry.choiceFolder(for: folder))
                }
            }
            refresh()
            return now.localFolder == nil ? "on" : "off"
        }
        try registerMove(in: actions)
        try actions.register(.accountAdd) { [unowned self] arg in
            if arg.kind != .set, !adding {
                newName = ""
                addError = nil
                adding = true
                openSettings()
                return "name"
            }
            let name = arg.kind == .set ? arg.value ?? "" : newName
            let typed = name.trimmingCharacters(in: .whitespacesAndNewlines)
            if statuses.contains(where: { $0.value.email?.caseInsensitiveCompare(typed) == .orderedSame }) {
                addError = String(localized: "You're already logged in to this account.", bundle: .module)
                throw ActionError.failed(.accountAdd, message: addError ?? "")
            }
            let (created, report): (AgentAccount, AccountFolder.Report)
            do { (created, report) = try registry.add(name: name) } catch let error as AccountError {
                addError = error.errorDescription
                throw ActionError.failed(.accountAdd, message: error.errorDescription ?? "\(error)")
            }
            adding = false
            newName = ""
            addError = nil
            refresh()
            try await signIn(created)
            tell(report)
            return created.id
        }
        try actions.register(.accountCancelAdd) { [unowned self] _ in
            adding = false
            addError = nil
            return nil
        }
        try actions.register(.accountSignIn) { [unowned self] arg in
            let chosen = try account(arg, .accountSignIn)
            try await signIn(chosen)
            return chosen.id
        }
        try actions.register(.accountEdit) { [unowned self] arg in
            let chosen = try account(arg, .accountEdit)
            renameError = nil
            editingID = editingID == chosen.id ? nil : chosen.id
            return editingID == nil ? "closed" : "open"
        }
        try actions.register(.accountRename) { [unowned self] arg in
            guard let id = editingID, let name = arg.value else {
                throw ActionError.failed(.accountRename, message: String(localized: "No such account.", bundle: .module))
            }
            do { try registry.rename(id: id, to: name) } catch let error as AccountError {
                renameError = error.errorDescription
                throw ActionError.failed(.accountRename, message: error.errorDescription ?? "\(error)")
            }
            renameError = nil
            editingID = nil
            refresh()
            return name
        }
        try registerRemove(in: actions, account: account)
        try registerShell(in: actions)
    }

    private func signIn(_ account: AgentAccount) async throws {
        if let terminal = try await openSignIn(account) { signIns[terminal] = account.id }
    }

    /// O que a conta nova não recebeu, ou recebeu e surpreende.
    private func tell(_ report: AccountFolder.Report) {
        if !report.skippedMCPServers.isEmpty {
            toasts.show(
                kind: .info, title: String(localized: "Some MCP servers were left out.", bundle: .module),
                detail: String(localized: "They carry a secret. Add them again in this account: \(report.skippedMCPServers.joined(separator: ", ")).", bundle: .module))
        }
        if !report.sharedSignIn.isEmpty {
            toasts.show(
                kind: .error, title: String(localized: "Your settings.json decides the sign-in of every account.", bundle: .module),
                detail: report.sharedSignIn.joined(separator: ", "))
        }
    }

    // MARK: Menu

    func menuEntries() -> [DSMenuEntry] {
        let now = inUse
        let header = now.localFolder.map { String(localized: "New sessions in \(Self.folderName($0))", bundle: .module) }
            ?? String(localized: "New sessions", bundle: .module)
        var entries: [DSMenuEntry] = [.header(header)]
        entries += snapshot.accounts.map { account in
            .item(DSMenuItem(
                "account.\(account.id)", title(of: account), detail: detail(of: account), checked: account.id == now.account.id, action: .accountUse,
                argument: .select(account.id)))
        }
        entries.append(.separator("scope"))
        if let folder = now.localFolder ?? currentFolder().map({ registry.choiceFolder(for: $0) }) {
            entries.append(.item(DSMenuItem(
                "onlyHere", String(localized: "Use only in \(Self.folderName(folder))", bundle: .module), checked: now.localFolder != nil,
                action: .accountUseOnlyHere)))
        }
        if let movable {
            entries.append(.item(DSMenuItem(
                "move", String(localized: "Move this session to \(title(of: movable.to))", bundle: .module), icon: .symbol("arrow.right.arrow.left"),
                action: .accountMoveSession, argument: .select(movable.terminal.id.uuidString))))
        }
        entries.append(.item(DSMenuItem("add", String(localized: "Add Account…", bundle: .module), icon: .symbol("plus"), action: .accountAdd)))
        return entries
    }

    /// O que o nome não diz: o e-mail de uma conta com nome próprio, o plano, ou que falta entrar.
    func detail(of account: AgentAccount) -> String? {
        guard let status = statuses[account.id] else { return account.givenName == nil ? nil : account.email }
        guard status.loggedIn else { return String(localized: "Not signed in", bundle: .module) }
        let parts = [account.givenName == nil ? nil : status.email, status.plan].compactMap { $0 }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    static func folderName(_ path: String) -> String { URL(fileURLWithPath: path).lastPathComponent }

    /// Sem o chip na tela (barra escondida) o menu não tem onde abrir: vai para Settings › Agents.
    private func presentMenu() -> Bool {
        guard let anchor = elements.frame(of: .statusBarAccount), anchor.width > 0 else {
            openSettings()
            return false
        }
        if statuses.isEmpty { Task { await refreshStatuses() } } else { refreshStatusesIfOld() }
        DSMenuPanel.present(
            router: overlays, registry: actions, name: "claudeAccounts", anchor: anchor, width: AccountMetrics.menuWidth, entries: menuEntries(), alignment: .leading)
        return true
    }

    // MARK: Mover a sessão

    private func registerMove(in actions: ActionRegistry) throws {
        try actions.register(
            .accountMoveSession,
            enablement: { [unowned self] in
                movable != nil || openTerminals().contains(where: { canMove($0) })
                    ? .enabled : .disabled(reason: String(localized: "This session already uses it.", bundle: .module))
            }
        ) { [unowned self] arg in
            let target = arg.value.flatMap(UUID.init(uuidString:)).flatMap { terminal($0) } ?? focusedTerminal()
            guard let target, canMove(target) else {
                throw ActionError.failed(.accountMoveSession, message: String(localized: "This session already uses it.", bundle: .module))
            }
            guard isBusy(target) else {
                await relaunch(target.id, inUse.account.id)
                return inUse.account.id
            }
            pendingMove = target.id
            if overlays.present(.confirmation(.moveSession(to: title(of: inUse.account))), from: .statusBarAccountMove) { return "confirming" }
            pendingMove = nil
            return "busy"
        }
        try actions.register(.dialogMoveSessionCancel) { [unowned self] _ in
            pendingMove = nil
            overlays.dismiss(.action)
            return nil
        }
        try actions.register(.dialogMoveSessionConfirm) { [unowned self] _ in
            let id = pendingMove
            pendingMove = nil
            overlays.dismiss(.action)
            guard let id else { return nil }
            await relaunch(id, inUse.account.id)
            return inUse.account.id
        }
    }

    private func canMove(_ terminal: Terminal) -> Bool {
        guard isVisible, terminal.state == .running, let from = account(of: terminal) else { return false }
        return from.id != inUse.account.id
    }

    // MARK: Remover

    private func registerRemove(in actions: ActionRegistry, account: @escaping (ActionArgument, ActionID) throws -> AgentAccount) throws {
        try actions.register(.accountRemove) { [unowned self] arg in
            let chosen = try account(arg, .accountRemove)
            guard !chosen.isMain else { throw ActionError.failed(.accountRemove, message: AccountError.mainCannotBeRemoved.errorDescription ?? "") }
            guard !openTerminals().contains(where: { $0.launchSpec.accountID == chosen.id && ($0.state == .running || $0.state == .launching) }) else {
                throw ActionError.failed(.accountRemove, message: String(localized: "Close its sessions first.", bundle: .module))
            }
            pendingRemoval = chosen.id
            if overlays.present(.confirmation(.removeAccount(name: title(of: chosen))), from: nil) { return "confirming" }
            pendingRemoval = nil
            return "busy"
        }
        try actions.register(.dialogRemoveAccountCancel) { [unowned self] _ in
            pendingRemoval = nil
            overlays.dismiss(.action)
            return nil
        }
        try actions.register(.dialogRemoveAccountConfirm) { [unowned self] _ in
            let id = pendingRemoval
            pendingRemoval = nil
            overlays.dismiss(.action)
            guard let id else { return nil }
            do {
                try registry.remove(id: id) { try registry.moveToTrash($0) }
            } catch let error as AccountError {
                throw ActionError.failed(.dialogRemoveAccountConfirm, message: error.errorDescription ?? "\(error)")
            }
            statuses[id] = nil
            usage[id] = nil
            refresh()
            return id
        }
    }

    // MARK: Qualquer terminal

    /// Arquivo de início do shell da pessoa; `nil` = um shell em que a função não serve (fish).
    static func shellFile(environment: [String: String], home: URL) -> URL? {
        switch URL(fileURLWithPath: environment["SHELL"] ?? "/bin/zsh").lastPathComponent {
        case "zsh":
            let folder = environment["ZDOTDIR"].flatMap { $0.hasPrefix("/") ? URL(fileURLWithPath: $0, isDirectory: true) : nil } ?? home
            return folder.appendingPathComponent(".zshrc")
        case "bash": return home.appendingPathComponent(".bash_profile")
        default: return nil
        }
    }

    private func registerShell(in actions: ActionRegistry) throws {
        try actions.register(
            .accountShell,
            enablement: { [unowned self] in
                helperPath == nil ? .disabled(reason: String(localized: "The racky command isn't available in this build.", bundle: .module)) : .enabled
            }
        ) { [unowned self] _ in
            guard let helperPath else { return nil }
            let environment = await probe.loginEnvironment()
            guard let file = Self.shellFile(environment: environment, home: registry.home) else {
                throw ActionError.failed(.accountShell, message: String(localized: "Only zsh and bash are supported.", bundle: .module))
            }
            let lines = AccountShell.function(helper: helperPath)
            pendingShell = (lines, file)
            if overlays.present(.confirmation(.accountShell(lines: lines, file: "~/" + file.lastPathComponent)), from: nil) { return "confirming" }
            pendingShell = nil
            return "busy"
        }
        try actions.register(.dialogAccountShellCancel) { [unowned self] _ in
            pendingShell = nil
            overlays.dismiss(.action)
            return nil
        }
        try actions.register(.dialogAccountShellConfirm) { [unowned self] _ in
            let pending = pendingShell
            pendingShell = nil
            overlays.dismiss(.action)
            guard let pending else { return nil }
            do { try AccountShell.install(pending.lines, in: pending.file) } catch {
                throw ActionError.failed(.dialogAccountShellConfirm, message: String(localized: "Couldn't write \(pending.file.path).", bundle: .module))
            }
            toasts.show(kind: .success, title: String(localized: "Open a new terminal to use it.", bundle: .module))
            return pending.file.path
        }
    }
}

/// Uso de uma conta que não é a principal: sem leitura não há número (nunca o da outra conta).
struct AccountUsageOverride: Equatable {
    var usage: AccountUsage?

    var statusBar: StatusBarUsage? {
        guard let usage else { return nil }
        var windows: [StatusBarWindow] = []
        if let session = usage.session { windows.append(StatusBarWindow(label: "5h", fraction: session, resetsAt: nil)) }
        if let week = usage.week { windows.append(StatusBarWindow(label: "7d", fraction: week, resetsAt: nil)) }
        return windows.isEmpty ? nil : StatusBarUsage(provider: .claude, windows: windows, source: "From Claude Code /usage")
    }
}

enum AccountMetrics {
    static let menuWidth: CGFloat = 300
    static let chipIcon: CGFloat = 9
    /// Nome longo não empurra a barra: corta no fim (o nome inteiro fica no tooltip).
    static let chipName: CGFloat = 200
    /// Até aqui o nome cabe inteiro.
    static let chipLetters = 26
    static let nameField: CGFloat = 280
}

extension ConfirmationModel {
    static func moveSession(to name: String) -> ConfirmationModel {
        ConfirmationModel(
            name: "confirmMoveSession", rootID: .overlayConfirmMoveSession, title: String(localized: "Restart this session in \(name)?", bundle: .module),
            message: String(localized: "Claude is still working. It stops, restarts in \(name) and continues the same conversation.", bundle: .module),
            confirmTitle: "Move Session", confirmAction: .dialogMoveSessionConfirm, confirmID: .overlayConfirmMoveSessionConfirm,
            cancelAction: .dialogMoveSessionCancel, cancelID: .overlayConfirmMoveSessionCancel, destructive: false, symbol: "arrow.right.arrow.left")
    }

    static func removeAccount(name: String) -> ConfirmationModel {
        ConfirmationModel(
            name: "confirmRemoveAccount", rootID: .overlayConfirmRemoveAccount, title: String(localized: "Remove \(name)?", bundle: .module),
            message: String(localized: "Its folder goes to the Trash. Conversations, settings and skills stay in your other accounts. Claude keeps its sign-in in the Keychain unless you log out first.", bundle: .module),
            confirmTitle: "Remove Account", confirmAction: .dialogRemoveAccountConfirm, confirmID: .overlayConfirmRemoveAccountConfirm,
            cancelAction: .dialogRemoveAccountCancel, cancelID: .overlayConfirmRemoveAccountCancel, symbol: "trash")
    }

    static func accountShell(lines: String, file: String) -> ConfirmationModel {
        var model = ConfirmationModel(
            name: "confirmAccountShell", rootID: .overlayConfirmAccountShell, title: String(localized: "Add these lines to \(file)?", bundle: .module),
            message: String(localized: "claude in any terminal then uses the account you chose.", bundle: .module), confirmTitle: "Add Lines",
            confirmAction: .dialogAccountShellConfirm, confirmID: .overlayConfirmAccountShellConfirm, cancelAction: .dialogAccountShellCancel,
            cancelID: .overlayConfirmAccountShellCancel, destructive: false, symbol: "terminal")
        model.code = lines
        return model
    }
}
