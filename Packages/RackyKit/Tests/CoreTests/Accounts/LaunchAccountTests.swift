import RackyPlatform
import RackyProtocol
import Foundation
import Testing

@testable import RackyCore

/// A conta no lançamento: com uma só, nada muda; com duas, sessão > pasta > todo lugar, e a sessão guarda a dela.
struct LaunchAccountTests {
    private final class World {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("rk-la-\(UUID().uuidString)").resolvingSymlinksInPath()
        var registry: AccountRegistry { AccountRegistry(home: home) }
        init() throws { try FileManager.default.createDirectory(at: home.appendingPathComponent("repo"), withIntermediateDirectories: true) }
        deinit { try? FileManager.default.removeItem(at: home) }
        var repo: String { home.appendingPathComponent("repo").path }

        func transcript(_ id: String, in folder: String = ".claude") throws {
            let url = home.appendingPathComponent("\(folder)/projects/-repo/\(id).jsonl")
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try Data("{}\n".utf8).write(to: url)
        }

        func plan(_ spec: LaunchSpec, continues: Bool = false, login: [String: String] = [:], profiles: [LaunchProfile] = []) throws -> LaunchPlan {
            var input = LaunchSamples.input(spec, catalog: ProfileCatalog(userProfiles: profiles))
            input.loginEnvironment = LaunchSamples.loginEnvironment.merging(["HOME": home.path]) { $1 }.merging(login) { $1 }
            input.account = registry.launchAccount(for: spec, cwd: repo, continues: continues)
            return try LaunchPlanner.plan(input, newUUID: { LaunchSamples.fixedID })
        }
    }

    private let variable = "CLAUDE_CONFIG_DIR"

    @Test func withOneAccountThePlanIsTheSameAndNothingIsCreated() throws {
        let world = try World()
        for provider in [TerminalProvider.claude, .codex, .opencode, .shell] {
            for login in [[:], [variable: "/mine"]] {
                let spec = LaunchSpec(provider: provider, initialPrompt: "hi")
                var before = LaunchSamples.input(spec)
                before.loginEnvironment = LaunchSamples.loginEnvironment.merging(["HOME": world.home.path]) { $1 }.merging(login) { $1 }
                let today = try LaunchPlanner.plan(before, newUUID: { LaunchSamples.fixedID })
                #expect(try world.plan(spec, login: login) == today)
                #expect(today.environment[variable] == login[variable] && today.spec.accountID == nil)
                #expect(try !String(decoding: JSONEncoder().encode(today.spec), as: UTF8.self).contains("accountID"))
            }
        }
        #expect(try FileManager.default.contentsOfDirectory(atPath: world.home.path) == ["repo"])
    }

    @Test func sessionThenFolderThenEverywhere() throws {
        let world = try World()
        let work = try world.registry.add(name: "Work").account, client = try world.registry.add(name: "Client").account
        let claude = LaunchSpec(provider: .claude)
        // Todo lugar = a principal: sem a variável, mesmo que o shell a traga.
        let main = try world.plan(claude, login: [variable: "/mine"])
        #expect(main.environment[variable] == nil && main.spec.accountID == AgentAccount.mainID)
        try world.registry.use(id: work.id)
        #expect(try world.plan(claude).environment[variable] == work.folder.path)
        #expect(try world.plan(claude).spec.accountID == work.id)
        try world.registry.use(id: client.id, inFolder: world.repo)
        #expect(try world.plan(claude).environment[variable] == client.folder.path)
        #expect(try world.plan(LaunchSpec(provider: .claude, accountID: work.id)).environment[variable] == work.folder.path)
        #expect(try world.plan(LaunchSpec(provider: .claude, accountID: AgentAccount.mainID)).environment[variable] == nil)
        for other in [TerminalProvider.codex, .opencode, .shell] {
            let plan = try world.plan(LaunchSpec(provider: other))
            #expect(plan.environment[variable] == nil && plan.spec.accountID == nil)
        }
    }

    @Test func aProfileThatSetsTheFolderWins() throws {
        let world = try World()
        try world.registry.use(id: world.registry.add(name: "Work").account.id)
        let profile = LaunchProfile(name: "Own", provider: .claude, env: [variable: "/profile"])
        let plan = try world.plan(LaunchSpec(provider: .claude, profileID: profile.id), profiles: [profile])
        #expect(plan.environment[variable] == "/profile" && plan.spec.accountID == nil)
    }

    @Test func aConversationKeepsItsAccountWhenTheChoiceChanges() throws {
        let world = try World()
        let work = try world.registry.add(name: "Work").account
        // Começou antes de haver contas: segue sem conta, com o env que tinha.
        try world.registry.use(id: work.id)
        let old = LaunchSpec(provider: .claude, nativeSessionID: "old")
        #expect(try world.plan(old, continues: true, login: [variable: "/mine"]).environment[variable] == "/mine")
        #expect(try world.plan(old, continues: true).spec.accountID == nil)
        // Começou na Work: trocar a global, retomar ou reabrir não a tira de lá.
        var terminal = Terminal(tabID: UUID(), provider: .claude, title: "t", cwd: world.repo, launchSpec: try world.plan(LaunchSpec(provider: .claude)).spec)
        terminal.nativeConversationID = terminal.launchSpec.nativeSessionID
        try world.registry.use(id: AgentAccount.mainID)
        let stored = try JSONDecoder().decode(LaunchSpec.self, from: JSONEncoder().encode(terminal.launchSpec))
        #expect(stored.accountID == work.id)
        #expect(try world.plan(RestorePlanner.resume(terminal).spec, continues: true).environment[variable] == work.folder.path)
        // Conversa nova no mesmo pane: a conta de agora.
        #expect(try world.plan(RestorePlanner.startFresh(terminal)).environment[variable] == nil)
        // Arquivo ilegível: a sessão continua na pasta dela.
        try Data("{".utf8).write(to: world.registry.file)
        #expect(try world.plan(terminal.launchSpec, continues: true).environment[variable] == work.folder.path)
        #expect(try world.plan(LaunchSpec(provider: .claude), login: [variable: "/mine"]).environment[variable] == "/mine")
    }

    @Test func aRemovedAccountFallsBackToTheOneInUse() throws {
        let world = try World()
        let work = try world.registry.add(name: "Work").account, client = try world.registry.add(name: "Client").account
        try world.registry.use(id: client.id)
        try world.registry.remove(id: work.id) { try FileManager.default.removeItem(at: $0) }
        let plan = try world.plan(LaunchSpec(provider: .claude, accountID: work.id), continues: true)
        #expect(plan.environment[variable] == client.folder.path && plan.spec.accountID == client.id)
        try world.registry.remove(id: client.id) { try FileManager.default.removeItem(at: $0) }
        #expect(try world.plan(LaunchSpec(provider: .claude, accountID: work.id), continues: true).environment[variable] == nil)
    }

    @Test func aSavedConversationIsFoundThroughTheAccountFolder() throws {
        let world = try World()
        let work = try world.registry.add(name: "Work").account
        try world.transcript("saved")
        let known = try world.plan(LaunchSpec(provider: .claude, nativeSessionID: "saved", accountID: work.id), continues: true)
        #expect(known.flattenedArgv.contains("--resume") && !known.flattenedArgv.contains("--session-id"))
        let unsaved = try world.plan(LaunchSpec(provider: .claude, nativeSessionID: "never", accountID: work.id), continues: true)
        #expect(unsaved.flattenedArgv.contains("--session-id"))
        #expect(ClaudeTranscripts.exists(id: "saved", folder: work.folder.path))
        // Uma pasta própria escolhida pelo shell também é olhada.
        try world.transcript("own", in: "mine")
        #expect(ClaudeTranscripts.exists(id: "own", folder: ClaudeTranscripts.folder(environment: [variable: world.home.path + "/mine"])))
        #expect(ClaudeTranscripts.folder(environment: ["HOME": "/h"]) == "/h/.claude")
    }

    @Test func theCoordinatorAppliesTheAccount() async throws {
        let world = try World()
        let work = try world.registry.add(name: "Work").account
        try world.registry.use(id: work.id)
        let gateway = FakeGateway()
        let home = world.home
        let coordinator = LaunchCoordinator(
            daemon: gateway,
            configuration: .init(
                launchRoot: home.appendingPathComponent("launch"), appSocketPath: "/tmp/app.sock",
                loginEnvironment: { ["PATH": "/usr/bin:/bin", "HOME": home.path] }, resolveExecutable: { _, _ in "/usr/local/bin/claude" },
                accounts: world.registry))
        let first = try await coordinator.launch(LaunchJob(terminalID: UUID(), spec: LaunchSpec(provider: .claude), cwd: world.repo), onEvent: { _ in })
        #expect(gateway.requests.last?.env[variable] == work.folder.path && first.plan.spec.accountID == work.id)
        _ = try await coordinator.launch(
            LaunchJob(terminalID: UUID(), spec: LaunchSpec(provider: .claude), cwd: world.repo, continuesConversation: true), onEvent: { _ in })
        #expect(gateway.requests.last?.env[variable] == nil)
    }
}

struct AccountProbeTests {
    @Test func readsWhatClaudeSaysAboutTheSignIn() {
        func parse(_ text: String) -> AccountStatus? { AccountStatus.parse(Data(text.utf8)) }
        #expect(parse(#"{"loggedIn":true,"authMethod":"claude.ai","email":"a@example.com","subscriptionType":"max"}"#)
            == AccountStatus(loggedIn: true, email: "a@example.com", plan: "Max"))
        #expect(parse(#"{"loggedIn":true,"authMethod":"api_key"}"#) == AccountStatus(loggedIn: true, plan: "API key"))
        #expect(parse(#"{"loggedIn":false,"authMethod":"none"}"#) == AccountStatus(loggedIn: false))
        #expect(parse("Not logged in") == nil)
    }

    @Test func usageKeepsOnlyKnownNumbers() {
        #expect(AccountUsage.parse("Current session: 42% used · resets 3pm\nCurrent week (all models): 7.5% used\nCurrent week (Opus): 90% used")
            == AccountUsage(session: 0.42, week: 0.075))
        #expect(AccountUsage.parse("Current session\n  ██░░ 12% used\n") == AccountUsage(session: 0.12))
        #expect(AccountUsage.parse("Current session: unavailable\nCurrent week (all models): 30% used") == AccountUsage(week: 0.3))
        #expect(AccountUsage.parse("You are using an API key. 80% used of nothing") == nil)
        #expect(AccountUsage.parse("Current session: 400% used") == nil)
    }

    /// Um `claude` falso que conta a pasta que recebeu: cada conta é perguntada com a dela, e a principal sem nenhuma.
    @Test func eachAccountIsAskedWithItsOwnFolder() async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("rk-pr-\(UUID().uuidString)").resolvingSymlinksInPath()
        defer { try? FileManager.default.removeItem(at: home) }
        let bin = home.appendingPathComponent("bin")
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        let script = bin.appendingPathComponent("claude")
        try Data("""
        #!/bin/sh
        case "$1" in
          auth) echo "{\\"loggedIn\\":true,\\"authMethod\\":\\"claude.ai\\",\\"email\\":\\"${CLAUDE_CONFIG_DIR-unset}\\"}" ;;
          *) echo '{"result":"Current session: 10% used"}' ;;
        esac
        """.utf8).write(to: script)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: script.path)
        let registry = AccountRegistry(home: home)
        let work = try registry.add(name: "Work").account
        let environment = ["PATH": bin.path + ":/usr/bin:/bin", "HOME": home.path, "CLAUDE_CONFIG_DIR": "/shell"]
        let probe = AccountProbe(registry: registry, searchHome: nil, loginEnvironment: { environment })
        #expect(await probe.status(work)?.email == work.folder.path)
        #expect(await probe.status(registry.load().main)?.email == "unset")
        #expect(await probe.usage(work) == AccountUsage(session: 0.1))
    }
}
