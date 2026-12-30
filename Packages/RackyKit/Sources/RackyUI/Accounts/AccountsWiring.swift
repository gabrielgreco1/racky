import RackyCore
import RackyPlatform
import RackyProtocol
import AppKit
import Foundation

/// Liga as contas do Claude: a pasta da sessão, o terminal em foco, o login num terminal, o Settings e a palette.
extension AppEnvironment {
    func wireAccounts() {
        accounts.helperPath = workspace.runtime.configuration.helperPath
        accounts.currentFolder = { [sidebar] in sidebar.selectedSession.flatMap { sidebar.session($0)?.folderPath } }
        accounts.terminal = { [workspace] in workspace.terminal($0) }
        accounts.focusedTerminal = { [workspace] in workspace.focusedTerminalID.flatMap { workspace.terminal($0) } }
        accounts.openTerminals = { [sidebar] in sidebar.snapshot.terminals }
        accounts.profiles = { [settings] in settings.catalog }
        accounts.isBusy = { [workspace] terminal in
            let glyph = workspace.status(of: terminal).glyph
            return glyph == .working || glyph == .needsInput
        }
        accounts.relaunch = { [workspace] id, account in await workspace.move(id, toAccount: account) }
        accounts.openSettings = { [settings] in settings.open(section: "agents") }
        accounts.openSignIn = { [weak self] account in
            try await self?.openLoginTerminal(.claude, ["claude", "auth", "login"] + (account.email.map { ["--email", $0] } ?? []), account: account)
        }
        // Só quando o login abriu ao lado de outra tab: fechar a única deixaria a sessão vazia.
        accounts.closeSignIn = { [workspace] id in if workspace.tabs.count > 1 { workspace.perform(close: [id]) } }
        workspace.addListener { [accounts] in accounts.terminalsChanged() }
        statusBar.accounts = accounts
        settings.accounts = accounts
        palette.accounts = accounts
        NotificationCenter.default.addObserver(forName: NSApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak accounts] _ in
            MainActor.assumeIsolated {
                accounts?.refresh()
                accounts?.refreshStatusesIfOld()
            }
        }
        do { try accounts.register(in: registry) } catch { LogFacade(.app, category: "accounts").publicError("duplicate account registration") }
    }
}
