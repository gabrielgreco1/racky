@testable import RackyCore
import RackyPlatform
import RackyStore
import Foundation
import Testing

@testable import RackyUI

/// Um `AppEnvironment` fora do `.app` (todo teste) nunca alcança os dados de quem o roda: nem `~/Library/Application Support/Racky`,
/// nem `~/.claude`, `~/.codex`, `~/Racky`, nem o shell de login, nem o Keychain. Dentro do `.app` nada muda.
@Suite(.offscreenAppKit) struct AppEnvironmentContainmentTests {
    private let realHome = FileManager.default.homeDirectoryForCurrentUser.standardizedFileURL.path
    private let realSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].standardizedFileURL.path

    private func outsideRealHome(_ url: URL) -> Bool {
        let path = url.standardizedFileURL.path
        return path != realHome && !path.hasPrefix(realHome + "/")
    }

    @Test func outsideTheAppAnEnvironmentWithoutAHomeGetsATemporaryOne() {
        let env = AppEnvironment.contained([:], bundled: false)
        let home = env["RACKY_HOME"]
        #expect(home?.hasPrefix("/tmp/") == true)
        #expect(env[UserHome.environmentKey] == home, "the user home mirrors RACKY_HOME, as <RACKY_HOME>/Racky already mirrored ~/Racky")
        #expect(env[AppEnvironment.daemonFollowsAppKey] == "1")
        // Dois ambientes sem home não dividem pasta.
        #expect(AppEnvironment.contained([:], bundled: false)["RACKY_HOME"] != home)
    }

    @Test func outsideTheAppWhatTheTestPassedIsKept() {
        let env = AppEnvironment.contained(
            ["RACKY_HOME": "/tmp/given", UserHome.environmentKey: "/tmp/other-home", AppEnvironment.daemonFollowsAppKey: "0", "RACKY_SLICE": "2"], bundled: false)
        #expect(env["RACKY_HOME"] == "/tmp/given" && env[UserHome.environmentKey] == "/tmp/other-home")
        #expect(env[AppEnvironment.daemonFollowsAppKey] == "0" && env["RACKY_SLICE"] == "2")
        #expect(AppEnvironment.contained(["RACKY_HOME": "/tmp/given"], bundled: false)[UserHome.environmentKey] == "/tmp/given")
    }

    @Test func insideTheAppNothingChanges() {
        #expect(AppEnvironment.contained([:], bundled: true) == [:])
        #expect(AppEnvironment.contained(["RACKY_HOME": "/tmp/x"], bundled: true) == ["RACKY_HOME": "/tmp/x"])
        // Sem `RACKY_USER_HOME` o produto usa a home de verdade, o shell do usuário e o Keychain.
        let product = UserHome.resolve(environment: [:])
        #expect(!product.isRedirected && product.url.standardizedFileURL.path == realHome)
        #expect(product.cliSearchHome == product.url.path && product.keyring === VaultKeyring.system)
    }

    @Test func aRedirectedHomeHasAFixedEnvironmentItsOwnVaultAndNoKnownCLIFolders() throws {
        let home = UserHome.resolve(environment: [UserHome.environmentKey: "/tmp/some-home"])
        #expect(home.isRedirected && home.url.path == "/tmp/some-home")
        #expect(home.fixedEnvironment["PATH"] == "/tmp/some-home/bin:/usr/bin:/bin:/usr/sbin:/sbin" && home.fixedEnvironment["HOME"] == "/tmp/some-home")
        #expect(home.keyring !== VaultKeyring.system, "a redirected home never opens the login Keychain")
        #expect(home.keyring === UserHome.resolve(environment: [UserHome.environmentKey: "/tmp/another"]).keyring, "one key per process, like one Keychain")
        #expect(home.cliSearchHome == nil)

        // Um CLI em `~/.local/bin` só é achado com a home; com a home trocada vale só o PATH dado.
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("containment-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: root) }
        let bin = root.appendingPathComponent(".local/bin")
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        let tool = bin.appendingPathComponent("racky-test-tool")
        try Data("#!/bin/sh\n".utf8).write(to: tool)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: tool.path)
        #expect(CLIExecutableResolver.resolve(name: "racky-test-tool", searchPath: "/usr/bin", home: root.path) == tool.path)
        #expect(CLIExecutableResolver.resolve(name: "racky-test-tool", searchPath: "/usr/bin", home: nil) == nil)
        #expect(CLIExecutableResolver.resolve(name: "racky-test-tool", searchPath: bin.path, home: nil) == tool.path)
    }

    /// O caso que abria o banco de verdade: `AppEnvironment(environment: [:])`, sem `RACKY_HOME`.
    @Test func anEnvironmentBuiltWithNothingKeepsEveryFolderOutOfTheRealHome() async throws {
        let env = AppEnvironment(environment: [:])
        defer { try? FileManager.default.removeItem(at: StorePaths.default(environment: env.environmentVariables).root) }
        #expect(env.userHome.isRedirected)
        let store = StorePaths.default(environment: env.environmentVariables).root
        #expect(outsideRealHome(store) && store.standardizedFileURL.path != realSupport + "/Racky")
        #expect(outsideRealHome(URL(fileURLWithPath: env.socketPath)))
        #expect(outsideRealHome(env.userHome.url))
        #expect(outsideRealHome(env.agents.home) && outsideRealHome(env.agents.store.root))
        #expect(try outsideRealHome(#require(env.settings.cliEnvFile)))
        #expect(env.settings.keyring !== VaultKeyring.system)
        let config = try #require(env.insights.service?.config)
        for url in [config.claudeProjects, config.codexSessions, config.ledgerURL, config.claudeRateLimitsURL, config.exactLimitsConsentURL] {
            #expect(outsideRealHome(url), "\(url.path) is inside the real home")
        }
    }

    /// A leitura de uso lê as conversas da home do ambiente (a pasta do teste), não as do Mac.
    @Test func insightsScansTheTranscriptsOfTheEnvironmentHome() async throws {
        let root = URL(fileURLWithPath: "/tmp/rkc-\(UInt32.random(in: 0 ... 0xFFFFFF))", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let projects = root.appendingPathComponent(".claude/projects/-tmp-demo", isDirectory: true)
        try FileManager.default.createDirectory(at: projects, withIntermediateDirectories: true)
        try Data("{\"type\":\"summary\"}\n".utf8).write(to: projects.appendingPathComponent("11111111-2222-3333-4444-555555555555.jsonl"))
        try FileManager.default.createDirectory(at: root.appendingPathComponent(".codex/sessions/2026/01/01"), withIntermediateDirectories: true)
        try Data("{}\n".utf8).write(to: root.appendingPathComponent(".codex/sessions/2026/01/01/rollout-2026-01-01T00-00-00-aaaa.jsonl"))

        let env = AppEnvironment(environment: ["RACKY_HOME": root.path])
        let service = try #require(env.insights.service)
        #expect(service.config.claudeProjects.path == root.appendingPathComponent(".claude/projects").path)
        let report = await service.refreshUsage()
        #expect(report.filesSeen == 2, "exactly the two transcripts of the test home, got \(report.filesSeen)")
    }

    /// Centenas de ambientes num processo só: cada um que acaba solta as pastas que vigiava. Acima de 10.240 arquivos abertos o macOS nem abre outro programa.
    @Test func anEnvironmentThatEndsLetsGoOfTheFoldersItWatched() async throws {
        let ours = "/rkc-\(UInt32.random(in: 0 ... 0xFFFFFF))-"
        defer { for n in 0 ..< 3 { try? FileManager.default.removeItem(atPath: "/tmp\(ours)\(n)") } }
        // Só as pastas daqui: as outras suítes rodam no mesmo processo, e abrem e fecham as delas.
        func watched() -> [String] {
            (0 ..< Int32(20_000)).compactMap {
                var path = [CChar](repeating: 0, count: Int(MAXPATHLEN))
                guard fcntl($0, F_GETPATH, &path) != -1 else { return nil }
                let name = String(decoding: path.prefix { $0 != 0 }.map(UInt8.init(bitPattern:)), as: UTF8.self)
                return name.contains(ours) ? name : nil
            }
        }
        var most = 0
        for n in 0 ..< 3 {
            let env = AppEnvironment(environment: [
                "RACKY_HOME": "/tmp\(ours)\(n)", "RACKY_USER_HOME": "/tmp\(ours)\(n)/user", "RACKY_SKIP_ONBOARDING": "1",
                "RACKY_APP_SOCK": "/dev/null/none",  // sem o servidor: ele refaz o socket apagado, e com ele a pasta, até o processo acabar
            ])
            await env.start()
            most = max(most, watched().count)
            try await env.workspace.store?.close()
        }
        #expect(most > 6, "an environment holds its folders while it lives")
        // O registro e a fila dos hooks de cada um ficam até o processo acabar.
        for _ in 0 ..< 200 where watched().count > 6 { try await Task.sleep(for: .milliseconds(50)) }
        #expect(watched().count <= 6, "\(watched())")
    }
}
