import RackyCore
import RackyDesignSystem
import RackyPlatform
import RackyProtocol
import SwiftUI

/// Chip da status bar: logo do Claude, a conta que as sessões novas usam e, com a sessão em foco em outra conta, mover para esta.
struct AccountChip: View {
    let accounts: AccountsController

    var body: some View {
        let account = accounts.inUse.account
        HStack(spacing: DS.Space.s2) {
            ActionButton(.accountMenu, id: .statusBarAccount, tooltip: tooltip) {
                HStack(spacing: DS.Space.s1_5) {
                    DSAgentLogo(DSAgentKind.claude, size: StatusBarMetrics.logo)
                    Text(verbatim: account.name).dsFont(DS.Font.label).foregroundStyle(DS.Color.textPrimary).lineLimit(1).truncationMode(.tail)
                        .frame(maxWidth: AccountMetrics.chipName, alignment: .leading)
                        .fixedSize(horizontal: account.name.count <= 18, vertical: false)
                    Image(systemName: "chevron.up.chevron.down").font(.system(size: AccountMetrics.chipIcon)).foregroundStyle(DS.Color.textTertiary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(Text("Claude account: \(account.name)", bundle: .module))
            if let movable = accounts.movable {
                ActionButton(
                    .accountMoveSession, id: .statusBarAccountMove, argument: .select(movable.terminal.id.uuidString),
                    tooltip: String(localized: "This session is in \(movable.from.name). It restarts in \(movable.to.name) and continues the conversation.", bundle: .module)
                ) {
                    Text("Move this session", bundle: .module).dsFont(DS.Font.label).foregroundStyle(DS.Color.textSecondary).underline()
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }
        .lineLimit(1)
        .fixedSize()
    }

    private var tooltip: String {
        if let folder = accounts.inUse.localFolder {
            return String(localized: "Claude account in \(AccountsController.folderName(folder))", bundle: .module)
        }
        return String(localized: "Claude account", bundle: .module)
    }
}

/// Settings › Agents › Claude Code: as contas, entrar, renomear, remover, adicionar e usar em qualquer terminal.
struct AccountList: View {
    @Bindable var accounts: AccountsController
    @Environment(\.actionRegistry) private var registry
    @FocusState private var nameFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: DS.Space.s2) {
            HStack {
                Text("Accounts", bundle: .module).dsFont(DS.Font.label).foregroundStyle(DS.Color.textSecondary)
                Spacer(minLength: DS.Space.s2)
                DSButton(.accountAdd, id: .settings("agents", "accountAdd"), "Add Account…", variant: .outline, symbol: "plus")
            }
            if accounts.adding { newAccount }
            if accounts.isVisible {
                VStack(spacing: .zero) {
                    ForEach(accounts.snapshot.accounts) { account in
                        AccountRow(accounts: accounts, account: account)
                        if accounts.editingID == account.id { rename(account) }
                    }
                }
                .background(RoundedRectangle(cornerRadius: DS.Radius.card).fill(DS.Color.panel))
                .overlay(RoundedRectangle(cornerRadius: DS.Radius.card).strokeBorder(DS.Color.border, lineWidth: DSMetrics.hairline))
                SettingsRow(title: "Use in any terminal", help: "claude typed in any terminal uses the chosen account.") {
                    DSButton(.accountShell, id: .settings("agents", "accountShell"), "Show Lines…", variant: .outline)
                }
            } else if accounts.snapshot.isDamaged {
                Text(verbatim: AccountError.damaged(accounts.registry.file.path).errorDescription ?? "").dsFont(DS.Font.small).foregroundStyle(DS.Color.destructive)
            }
        }
        .task { await accounts.refreshStatuses() }
    }

    private var newAccount: some View {
        VStack(alignment: .leading, spacing: DS.Space.s1) {
            HStack(spacing: DS.Space.s2) {
                ZStack(alignment: .leading) {
                    if accounts.newName.isEmpty {
                        Text("Account name, like Work", bundle: .module).foregroundStyle(DS.Color.textQuaternary).allowsHitTesting(false).accessibilityHidden(true)
                    }
                    TextField(text: $accounts.newName) { EmptyView() }.textFieldStyle(.plain).focused($nameFocused)
                        .onSubmit { Task { _ = try? await registry?.perform(.accountAdd, .press) } }
                }
                .dsFont(DS.Font.inputCompact)
                .foregroundStyle(DS.Color.textPrimary)
                .dsFieldChrome(focused: nameFocused, invalid: accounts.addError != nil, disabled: false, height: DSMetrics.fieldHeightComposer)
                .frame(width: AccountMetrics.nameField)
                .a11y(.settings("agents", "accountName"), kind: "textfield", value: accounts.newName)
                DSButton(.accountAdd, id: .settings("agents", "accountCreate"), "Sign In", variant: .primary)
                DSButton(.accountCancelAdd, id: .settings("agents", "accountCancel"), "Cancel", variant: .outline)
            }
            if let error = accounts.addError {
                Text(verbatim: error).dsFont(DS.Font.small).foregroundStyle(DS.Color.destructive)
            } else {
                Text("Claude opens in a terminal for you to sign in.", bundle: .module).dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary)
            }
        }
        .onAppear { nameFocused = true }
    }

    private func rename(_ account: AgentAccount) -> some View {
        SettingsRow(title: "Name", help: nil) {
            SettingsTextField(id: .settings("agents", "accountRename"), action: .accountRename, saved: account.name, error: accounts.renameError)
        }
        .padding(DS.Space.s3)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DS.Color.fg5)
    }
}

private struct AccountRow: View {
    let accounts: AccountsController
    let account: AgentAccount

    private func id(_ name: String) -> A11yID { .settings("agents", "account\(name)-\(account.id)") }

    var body: some View {
        let status = accounts.statuses[account.id]
        HStack(spacing: DS.Space.s2) {
            Text(verbatim: account.name).dsFont(DS.Font.body).foregroundStyle(DS.Color.textPrimary).lineLimit(1).truncationMode(.tail)
            if accounts.inUse.account.id == account.id { DSBadge(String(localized: "In use", bundle: .module), variant: .mono) }
            Spacer(minLength: DS.Space.s2)
            Text(verbatim: detail(status)).dsFont(DS.Font.small).foregroundStyle(DS.Color.textSecondary).lineLimit(1).truncationMode(.middle)
                .a11y(id("Status"), kind: "text", value: detail(status))
            if status?.loggedIn == false {
                DSButton(.accountSignIn, id: id("SignIn"), "Sign In", variant: .outline, size: .xs, argument: .select(account.id))
            }
            iconButton(.accountEdit, id("Edit"), "pencil", String(localized: "Rename…", bundle: .module), active: accounts.editingID == account.id)
            if account.isMain {
                DisabledControl(symbol: "trash", reason: String(localized: "The first account is your normal Claude folder.", bundle: .module))
            } else {
                iconButton(.accountRemove, id("Remove"), "trash", String(localized: "Remove", bundle: .module), destructive: true)
            }
        }
        .padding(.horizontal, DS.Space.s3)
        .frame(minHeight: SettingsMetrics.profileRowHeight)
        .a11y(id("Row"), kind: "row", label: account.name)
    }

    private func detail(_ status: AccountStatus?) -> String {
        guard let status else {
            return accounts.checking.contains(account.id) ? String(localized: "Checking…", bundle: .module) : ""
        }
        guard status.loggedIn else { return String(localized: "Not signed in", bundle: .module) }
        let parts = [status.email, status.plan].compactMap { $0 }
        return parts.isEmpty ? String(localized: "Signed in", bundle: .module) : parts.joined(separator: " · ")
    }

    private func iconButton(_ action: ActionID, _ id: A11yID, _ symbol: String, _ name: String, destructive: Bool = false, active: Bool = false) -> some View {
        ActionButton(action, id: id, argument: .select(account.id), tooltip: name) { Image(systemName: symbol) }
            .buttonStyle(DSIconButtonStyle(.header, destructive: destructive, active: active))
            .accessibilityLabel(Text(verbatim: name))
    }
}
