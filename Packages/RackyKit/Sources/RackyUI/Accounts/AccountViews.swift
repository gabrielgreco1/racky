import RackyCore
import RackyDesignSystem
import RackyPlatform
import RackyProtocol
import SwiftUI

/// Chip da status bar: logo do Claude, a conta que as sessões novas usam e, com a sessão em foco em outra conta, mover para esta.
struct AccountChip: View {
    let accounts: AccountsController

    var body: some View {
        let name = accounts.title(of: accounts.inUse.account)
        HStack(spacing: DS.Space.s2) {
            ActionButton(.accountMenu, id: .statusBarAccount, tooltip: tooltip) {
                HStack(spacing: DS.Space.s1_5) {
                    DSAgentLogo(DSAgentKind.claude, size: StatusBarMetrics.logo)
                    Text(verbatim: name).dsFont(DS.Font.label).foregroundStyle(DS.Color.textPrimary).lineLimit(1).truncationMode(.middle)
                        .frame(maxWidth: AccountMetrics.chipName, alignment: .leading)
                        .fixedSize(horizontal: name.count <= AccountMetrics.chipLetters, vertical: false)
                    Image(systemName: "chevron.up.chevron.down").font(.system(size: AccountMetrics.chipIcon)).foregroundStyle(DS.Color.textTertiary)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(Text("Claude account: \(name)", bundle: .module))
            if let movable = accounts.movable {
                ActionButton(
                    .accountMoveSession, id: .statusBarAccountMove, argument: .select(movable.terminal.id.uuidString),
                    tooltip: String(localized: "This session is in \(accounts.title(of: movable.from)). It restarts in \(accounts.title(of: movable.to)) and continues the conversation.", bundle: .module)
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
                if !accounts.adding { DSButton(.accountAdd, id: .settings("agents", "accountAdd"), "Add Account…", variant: .outline, symbol: "plus") }
            }
            if accounts.snapshot.isDamaged {
                Text(verbatim: AccountError.damaged(accounts.registry.file.path).errorDescription ?? "").dsFont(DS.Font.small).foregroundStyle(DS.Color.destructive)
            } else {
                VStack(spacing: .zero) {
                    ForEach(accounts.snapshot.accounts) { account in
                        AccountRow(accounts: accounts, account: account)
                        if accounts.editingID == account.id { rename(account) }
                    }
                }
                .background(RoundedRectangle(cornerRadius: DS.Radius.card).fill(DS.Color.panel))
                .overlay(RoundedRectangle(cornerRadius: DS.Radius.card).strokeBorder(DS.Color.border, lineWidth: DSMetrics.hairline))
            }
            if accounts.adding { newAccount }
            if accounts.isVisible {
                SettingsRow(title: "Use in any terminal", help: "claude typed in any terminal uses the chosen account.") {
                    DSButton(.accountShell, id: .settings("agents", "accountShell"), "Show Lines…", variant: .outline)
                }
            }
        }
        .task { await accounts.refreshStatuses() }
    }

    private var newAccount: some View {
        VStack(alignment: .leading, spacing: DS.Space.s1) {
            HStack(spacing: DS.Space.s2) {
                ZStack(alignment: .leading) {
                    if accounts.newName.isEmpty {
                        Text("Email of the other account", bundle: .module).foregroundStyle(DS.Color.textQuaternary).allowsHitTesting(false).accessibilityHidden(true)
                    }
                    TextField(text: $accounts.newName) { EmptyView() }.textFieldStyle(.plain).focused($nameFocused)
                        .onSubmit { Task { _ = try? await registry?.perform(.accountAdd, .press) } }
                }
                .dsFont(DS.Font.inputCompact)
                .foregroundStyle(DS.Color.textPrimary)
                .dsFieldChrome(focused: nameFocused, invalid: accounts.addError != nil, disabled: false, height: DSMetrics.fieldHeightComposer)
                .frame(width: AccountMetrics.nameField)
                .a11y(.settings("agents", "accountName"), kind: "textfield", value: accounts.newName)
                DSButton(.accountAdd, id: .settings("agents", "accountCreate"), "Log In", variant: .primary)
                DSButton(.accountCancelAdd, id: .settings("agents", "accountCancel"), "Cancel", variant: .outline)
            }
            if let error = accounts.addError {
                Text(verbatim: error).dsFont(DS.Font.small).foregroundStyle(DS.Color.destructive)
            } else {
                Text("Your browser opens to log in. If it shows the account above, switch to the other one there.", bundle: .module).dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary)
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
        let status = accounts.statuses[account.id], twin = accounts.twin(of: account)
        HStack(spacing: DS.Space.s2) {
            Text(verbatim: accounts.title(of: account)).dsFont(DS.Font.body).foregroundStyle(DS.Color.textPrimary).lineLimit(1).truncationMode(.middle)
            if accounts.inUse.account.id == account.id { DSBadge(String(localized: "In use", bundle: .module), variant: .mono) }
            Spacer(minLength: DS.Space.s2)
            let detail = twin == nil ? accounts.detail(of: account) ?? "" : String(localized: "Same login as the account above", bundle: .module)
            Text(verbatim: detail).dsFont(DS.Font.small).foregroundStyle(twin == nil ? DS.Color.textSecondary : DS.Color.warning).lineLimit(1).truncationMode(.middle)
                .a11y(id("Status"), kind: "text", value: detail)
            if status?.loggedIn == false || twin != nil {
                DSButton(.accountSignIn, id: id("SignIn"), "Log In", variant: .outline, size: .xs, argument: .select(account.id))
            }
            if accounts.isVisible { controls }
        }
        .padding(.horizontal, DS.Space.s3)
        .frame(minHeight: SettingsMetrics.profileRowHeight)
        .a11y(id("Row"), kind: "row", label: accounts.title(of: account))
    }

    @ViewBuilder private var controls: some View {
        iconButton(.accountEdit, id("Edit"), "pencil", String(localized: "Rename…", bundle: .module), active: accounts.editingID == account.id)
        if account.isMain {
            DisabledControl(symbol: "trash", reason: String(localized: "The first account is your normal Claude folder.", bundle: .module))
        } else {
            iconButton(.accountRemove, id("Remove"), "trash", String(localized: "Remove", bundle: .module), destructive: true)
        }
    }

    private func iconButton(_ action: ActionID, _ id: A11yID, _ symbol: String, _ name: String, destructive: Bool = false, active: Bool = false) -> some View {
        ActionButton(action, id: id, argument: .select(account.id), tooltip: name) { Image(systemName: symbol) }
            .buttonStyle(DSIconButtonStyle(.header, destructive: destructive, active: active))
            .accessibilityLabel(Text(verbatim: name))
    }
}
