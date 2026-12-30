import RackyCore
import RackyDesignSystem
import RackyPlatform
import RackyProtocol
import Foundation
import SwiftUI
import Testing

@testable import RackyUI

/// O chip, o menu e as ações das contas (03 §5.1), com um registro numa pasta temporária e nenhum `claude` no caminho.
@MainActor
struct AccountsControllerTests {
    private final class World {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("rk-ui-\(UUID().uuidString)").resolvingSymlinksInPath()
        let controller: AccountsController
        let registry = ActionRegistry(flags: SliceFlags(current: .slice4), surface: FakeSurface())
        var folder: String?
        var focused: Terminal?
        var busy = false
        var moved: [(UUID, String)] = []
        var signedIn: [String] = []
        var settingsOpened = 0

        init(names: [String] = []) throws {
            let repo = home.appendingPathComponent("repo")
            try FileManager.default.createDirectory(at: repo, withIntermediateDirectories: true)
            let accounts = AccountRegistry(home: home)
            for name in names { _ = try accounts.add(name: name) }
            controller = AccountsController(
                probe: AccountProbe(registry: accounts, searchHome: nil, loginEnvironment: { ["PATH": "/nonexistent"] }), overlays: OverlayRouter(),
                elements: UIElementStore(), toasts: ToastCenter())
            folder = repo.path
            controller.currentFolder = { [weak self] in self?.folder }
            controller.focusedTerminal = { [weak self] in self?.focused }
            controller.terminal = { [weak self] id in self?.focused?.id == id ? self?.focused : nil }
            controller.openTerminals = { [weak self] in self?.focused.map { [$0] } ?? [] }
            controller.isBusy = { [weak self] _ in self?.busy ?? false }
            controller.relaunch = { [weak self] id, account in self?.moved.append((id, account)) }
            controller.openSignIn = { [weak self] account in self?.signedIn.append(account.id); return nil }
            controller.openSettings = { [weak self] in self?.settingsOpened += 1 }
            try controller.register(in: registry)
        }

        deinit { try? FileManager.default.removeItem(at: home) }

        func claude(account: String?, state: TerminalProcessState = .running) -> Terminal {
            Terminal(tabID: UUID(), provider: .claude, title: "Claude", cwd: folder ?? "/", launchSpec: LaunchSpec(provider: .claude, accountID: account), state: state)
        }

        /// A recusa de uma ação, ou `nil` quando ela passou.
        func refusal(_ action: ActionID, _ argument: ActionArgument) async -> String? {
            do { _ = try await registry.perform(action, argument); return nil } catch ActionError.failed(_, let message) { return message } catch { return "\(error)" }
        }

        func items() -> [DSMenuItem] { controller.menuEntries().compactMap { if case .item(let item) = $0 { item } else { nil } } }
    }

    @Test func withOneAccountThereIsNoChipAndNoSwitch() async throws {
        let world = try World()
        #expect(!world.controller.isVisible && world.controller.usageOverride == nil && world.controller.movable == nil)
        #expect(world.registry.availability(of: .accountMenu) == .disabled(reason: "Add a second Claude account first."))
        #expect(!FileManager.default.fileExists(atPath: world.controller.registry.root.path))
        #expect(try await world.registry.perform(.accountAdd, .press).message == "name")
        #expect(world.controller.adding && world.settingsOpened == 1)
        #expect(try await world.registry.perform(.accountAdd, .set("Work")).message == "work")
        #expect(world.signedIn == ["work"] && world.controller.isVisible && !world.controller.adding)
        #expect(world.controller.inUse.account.isMain, "criar não troca: só a pessoa troca")
        #expect(await world.refusal(.accountAdd, .set("work")) == "There is already an account called Work.")
    }

    @Test func theAccountIsCalledByTheEmailClaudeSays() async throws {
        let world = try World()
        let main = world.controller.snapshot.main
        #expect(world.controller.title(of: main) == "Default" && world.controller.detail(of: main) == nil)
        world.controller.statuses["default"] = AccountStatus(loggedIn: true, email: "me@example.com", plan: "Max")
        #expect(world.controller.title(of: main) == "me@example.com" && world.controller.detail(of: main) == "Max")
        #expect(await world.refusal(.accountAdd, .set("Me@example.com")) == "You're already logged in to this account.")
        #expect(!world.controller.registry.isPresent)
        _ = try await world.registry.perform(.accountAdd, .set("me@company.example"))
        await world.controller.refreshStatuses()
        #expect(world.items().map(\.title).prefix(2) == ["me@example.com", "me@company.example"], "guardado: vale também sem perguntar de novo")
        #expect(world.controller.registry.load().main.email == "me@example.com")
    }

    /// O navegador ainda estava na primeira conta: a tela diz, e o próximo Log In ainda leva o e-mail que a pessoa digitou.
    @Test func theSameLoginTwiceIsSaid() async throws {
        let world = try World(names: ["me@company.example"])
        world.controller.statuses = [
            "default": AccountStatus(loggedIn: true, email: "me@example.com", plan: "Max"),
            "me-company-example": AccountStatus(loggedIn: true, email: "ME@example.com", plan: "Max"),
        ]
        await world.controller.refreshStatuses()
        let second = try #require(world.controller.snapshot.accounts.last)
        #expect(world.controller.twin(of: second)?.isMain == true && world.controller.twin(of: world.controller.snapshot.main) == nil)
        #expect(second.email == "me@company.example")
    }

    @Test func oneClickSwitchesEverywhereOrOnlyInTheFolder() async throws {
        let world = try World(names: ["Work"])
        #expect(world.items().map(\.title) == ["Default", "Work", "Use only in repo", "Add Account…"])
        #expect(world.items().map(\.checked) == [true, false, false, false])
        _ = try await world.registry.perform(.accountUse, .select("work"))
        #expect(world.controller.inUse.account.id == "work")
        #expect(try await world.registry.perform(.accountUseOnlyHere, .press).message == "on")
        _ = try await world.registry.perform(.accountUse, .select("default"))
        #expect(world.controller.inUse.account.isMain && world.controller.snapshot.currentID == "work", "com escolha própria, só a pasta muda")
        #expect(world.items().map(\.checked) == [true, false, true, false])
        world.folder = world.home.path
        #expect(world.controller.inUse.account.id == "work")
        world.folder = world.home.appendingPathComponent("repo").path
        #expect(try await world.registry.perform(.accountUseOnlyHere, .press).message == "off")
        #expect(world.controller.inUse.account.id == "work")
        #expect(await world.refusal(.accountUse, .select("x")) == "No such account.")
    }

    @Test func theFocusedSessionCanMoveAndAsksOnlyWhenBusy() async throws {
        let world = try World(names: ["Work"])
        world.focused = world.claude(account: nil)
        #expect(world.controller.movable == nil, "sem conta gravada = a principal, a mesma em uso")
        _ = try await world.registry.perform(.accountUse, .select("work"))
        #expect(world.controller.movable?.to.id == "work" && world.items().contains { $0.title == "Move this session to Work" })
        _ = try await world.registry.perform(.accountMoveSession, .press)
        #expect(world.moved.map(\.1) == ["work"])
        world.busy = true
        #expect(try await world.registry.perform(.accountMoveSession, .press).message == "confirming")
        #expect(world.moved.count == 1)
        _ = try await world.registry.perform(.dialogMoveSessionConfirm, .press)
        #expect(world.moved.count == 2)
        world.focused = world.claude(account: "work")
        #expect(world.controller.movable == nil)
        var other = world.claude(account: nil)
        other.launchSpec.envOverrides = ["CLAUDE_CONFIG_DIR": "/mine"]
        world.focused = other
        #expect(world.controller.movable == nil, "um perfil com pasta própria venceria a conta")
    }

    @Test func removingAsksAndRefusesWithOpenSessions() async throws {
        let world = try World(names: ["Work"])
        world.focused = world.claude(account: "work")
        #expect(await world.refusal(.accountRemove, .select("work")) == "Close its sessions first.")
        world.focused = world.claude(account: "work", state: .exited)
        #expect(try await world.registry.perform(.accountRemove, .select("work")).message == "confirming")
        #expect(world.controller.snapshot.hasChoice)
        _ = try await world.registry.perform(.dialogRemoveAccountConfirm, .press)
        #expect(!world.controller.snapshot.hasChoice)
        #expect(FileManager.default.fileExists(atPath: world.home.appendingPathComponent(".Trash").path), "home trocada: o Lixo dela")
        #expect(await world.refusal(.accountRemove, .select("default")) != nil)
    }

    @Test func theShellFileIsOnlyWrittenAfterTheConfirmation() async throws {
        let world = try World(names: ["Work"])
        #expect(world.registry.availability(of: .accountShell) != .enabled)
        world.controller.helperPath = "/Applications/Racky.app/Contents/MacOS/racky"
        let rc = world.home.appendingPathComponent(".zshrc")
        #expect(try await world.registry.perform(.accountShell, .press).message == "confirming")
        #expect(!FileManager.default.fileExists(atPath: rc.path))
        _ = try await world.registry.perform(.dialogAccountShellConfirm, .press)
        #expect(AccountShell.isInstalled(in: rc))
        #expect(AccountsController.shellFile(environment: ["SHELL": "/bin/bash"], home: world.home)?.lastPathComponent == ".bash_profile")
        #expect(AccountsController.shellFile(environment: ["SHELL": "/opt/homebrew/bin/fish"], home: world.home) == nil)
    }

    @Test func theBarNeverShowsTheUsageOfAnotherAccount() async throws {
        let world = try World(names: ["Work"])
        let bar = StatusBarController(preview: StatusBarContent(claude: StatusBarUsage(provider: .claude, windows: [StatusBarWindow(label: "5h", fraction: 0.6)], source: "x")))
        bar.accounts = world.controller
        #expect(bar.claudeUsage?.text == "5h 60%")
        _ = try await world.registry.perform(.accountUse, .select("work"))
        #expect(bar.claudeUsage == nil && !bar.shows(.claude))
        #expect(AccountUsageOverride(usage: AccountUsage(session: 0.1, week: 0.2)).statusBar?.text == "5h 10% · 7d 20%")
    }

    /// `racky account use` num terminal: o chip acompanha sem ninguém pedir.
    @Test func aChangeMadeByTheCLIShowsUp() async throws {
        let world = try World(names: ["Work"])
        try AccountRegistry(home: world.home).use(id: "work")
        for _ in 0 ..< 200 where world.controller.snapshot.currentID != "work" { try await Task.sleep(for: .milliseconds(20)) }
        #expect(world.controller.inUse.account.id == "work")
    }

    // MARK: Telas

    @Test func chipWithTheOfferToMove() async throws {
        let world = try World(names: ["Work"])
        world.focused = world.claude(account: nil)
        _ = try await world.registry.perform(.accountUse, .select("work"))
        let bar = StatusBarController(preview: StatusBarContent())
        bar.accounts = world.controller
        StatusBarUITests().render(
            StatusBarUITests().environment(StatusBarView(controller: bar), registry: world.registry), size: CGSize(width: 1000, height: DS.Layout.statusBarHeight), name: "accounts")
    }

    /// As imagens vão para um repositório público: a tela de demonstração nunca pergunta ao `claude` de quem roda.
    @Test func theDemoScreenNeverShowsARealLogin() async {
        let accounts = SettingsSnapshotTests.demoEnv().accounts
        await accounts.refreshStatuses()
        #expect(accounts.statuses == ["default": AccountStatus(loggedIn: true, email: "me@example.com", plan: "Max")])
        #expect(await accounts.probe.status(accounts.snapshot.main) == nil)
    }

    @Test func settingsWithOneAccount() async throws {
        let world = try World()
        world.controller.statuses = ["default": AccountStatus(loggedIn: true, email: "me@example.com", plan: "Max")]
        _ = try await world.registry.perform(.accountAdd, .press)
        await snapSettings(world, "agents-one-account")
    }

    @Test func settingsWithTwoAccounts() async throws {
        let world = try World(names: ["me@company.example", "Client", "again@example.com"])
        world.controller.statuses = [
            "default": AccountStatus(loggedIn: true, email: "me@example.com", plan: "Max"),
            "me-company-example": AccountStatus(loggedIn: true, email: "me@company.example", plan: "Team"), "client": AccountStatus(loggedIn: false),
            "again-example-com": AccountStatus(loggedIn: true, email: "me@example.com", plan: "Max"),
        ]
        await snapSettings(world, "agents-accounts")
    }

    private func snapSettings(_ world: World, _ name: String) async {
        let env = SettingsSnapshotTests.demoEnv()
        await env.settings.refreshAgents(force: false)
        env.settings.accounts = world.controller
        env.settings.select("agents")
        env.settings.open()
        SettingsSnapshotTests().snap(SettingsView(model: env.settings), env: env, size: CGSize(width: 1440, height: 1000), name: name)
    }
}
