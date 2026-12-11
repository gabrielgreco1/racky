@testable import RackyPlatform
import RackyProtocol
import Foundation
import Testing

@testable import RackyCore

/// O que o CLI instalado aceita chega ao lançamento (`CLIProber.capabilities`): um CLI antigo não recebe flag que não conhece,
/// um CLI mais novo que a tabela não perde nenhuma, e uma sonda sem resposta deixa o lançamento como era (tabela inteira).
@Suite struct LaunchCapabilitiesTests {
    private func prober(_ replies: [String: FakeCommandRunner.Reply]) -> (CLIProber, FakeCommandRunner) {
        let runner = FakeCommandRunner(replies)
        return (CLIProber(runner: runner, environment: { [:] }, stamp: { _ in Date(timeIntervalSince1970: 1) }), runner)
    }

    private static func adapter(_ name: String) -> any ProviderAdapter {
        switch name {
        case "claude": ClaudeAdapter()
        case "codex": CodexAdapter()
        default: OpenCodeAdapter()
        }
    }

    private func argv(_ spec: LaunchSpec, _ capabilities: CLICapabilities?) throws -> [String] {
        try LaunchPlanner.plan(LaunchSamples.input(spec, capabilities: capabilities), newUUID: { LaunchSamples.fixedID }).flattenedArgv
    }

    // MARK: CLI mais antigo que o piso da flag

    @Test func codexOlderThanNoDaemonIsLaunchedWithoutIt() async throws {
        let (prober, _) = prober(["codex --version": .init(stdout: "codex-cli 0.150.0"), "codex --help": .init(stdout: "error: unrecognized")])
        let capabilities = await prober.capabilities(CodexAdapter(), executable: "/opt/bin/codex")
        #expect(capabilities?.source == .versionTable)
        #expect(capabilities?.supports("--no-daemon") == false)
        #expect(capabilities?.supports("--model") == true)
        let line = try argv(LaunchSpec(provider: .codex, model: "gpt-5", initialPrompt: "hi"), capabilities)
        #expect(!line.contains("--no-daemon"), "um Codex anterior à 0.160.0 sai com `unknown option` e o terminal morre na largada")
        #expect(line.contains("--model"))
        // Sem a sonda (o que todo lançamento fazia): a flag ia de qualquer jeito.
        #expect(try argv(LaunchSpec(provider: .codex, initialPrompt: "hi"), nil).contains("--no-daemon"))
    }

    @Test func claudeOlderThanEffortIsLaunchedWithoutIt() async throws {
        let (prober, _) = prober(["claude --version": .init(stdout: "2.0.14 (Claude Code)"), "claude --help": .init(error: .timedOut)])
        let capabilities = await prober.capabilities(ClaudeAdapter(), executable: "/opt/bin/claude")
        let line = try argv(LaunchSpec(provider: .claude, effort: "high", initialPrompt: "hi"), capabilities)
        #expect(!line.contains("--effort"))
        #expect(line.contains("--session-id"), "as flags antigas e estáveis continuam indo")
    }

    @Test func openCodeOlderThanAutoIsLaunchedWithoutIt() async throws {
        let (prober, _) = prober(["opencode --version": .init(stdout: "1.10.2"), "opencode --help": .init(stdout: "")])
        let capabilities = await prober.capabilities(OpenCodeAdapter(), executable: "/opt/bin/opencode")
        let line = try argv(LaunchSpec(provider: .opencode, permissionMode: "auto", initialPrompt: "hi"), capabilities)
        #expect(!line.contains("--auto"))
        #expect(line.contains("--prompt"))
    }

    /// O `--help` do binário vence a tabela: uma flag que o CLI instalado não lista não é passada, seja qual for a versão.
    @Test func helpOfTheInstalledBinaryDecidesWhenItIsUsable() async throws {
        let help = LaunchFixtures.text("codex-0.163.0.help.txt").replacingOccurrences(of: "--no-daemon", with: "--without-server")
        let (prober, _) = prober(["codex --version": .init(stdout: "codex-cli 9.4.0"), "codex --help": .init(stdout: help)])
        let capabilities = await prober.capabilities(CodexAdapter(), executable: "/opt/bin/codex")
        #expect(capabilities?.source == .help)
        #expect(try !argv(LaunchSpec(provider: .codex, initialPrompt: "hi"), capabilities).contains("--no-daemon"))
    }

    // MARK: CLI mais novo que tudo que foi testado

    @Test(arguments: [
        ("claude", "2.1.345 (Claude Code)", CLIVersion(2, 1, 345)),  // o `claude --version` deste Mac
        ("codex", "codex-cli 0.162.1", CLIVersion(0, 162, 1)),  // o `codex --version` deste Mac
        ("claude", "3.0.0 (Claude Code)", CLIVersion(3, 0, 0)),
        ("claude", "2.2 (Claude Code)", CLIVersion(2, 2, 0)),
        ("codex", "codex-cli 1.0.0-rc.2", CLIVersion(1, 0, 0)),
        ("codex", "codex-cli 2027.1.15", CLIVersion(2027, 1, 15)),
        ("opencode", "opencode v2.0.0", CLIVersion(2, 0, 0)),
        ("opencode", "1.19.0\n(node:4122) ExperimentalWarning: something 0.1", CLIVersion(1, 19, 0)),
    ])
    func aNewerVersionNeverLosesAFlag(name: String, text: String, expected: CLIVersion) async throws {
        #expect(CLIVersion.parse(text) == expected)
        let adapter = Self.adapter(name)
        // Sem `--help` utilizável decide a tabela: toda regra com piso tem de valer numa versão mais nova que o piso.
        let (prober, _) = prober(["\(name) --version": .init(stdout: text), "\(name) --help": .init(stdout: "")])
        let capabilities = try #require(await prober.capabilities(adapter, executable: "/opt/bin/\(name)"))
        #expect(capabilities.version == expected)
        for rule in adapter.flagRules { #expect(capabilities.supports(rule.flag), "\(rule.flag) sumiu em \(text)") }
        for rule in adapter.subcommandRules { #expect(capabilities.supports(subcommand: rule.flag)) }
    }

    /// O `--help` real dos CLIs instalados neste Mac (Claude Code 2.1.345, Codex 0.162.1) lista tudo o que o adapter consulta:
    /// trocar a tabela inteira pelo `--help` não tira nenhuma flag de um lançamento que já funcionava.
    @Test(arguments: [("claude", "claude-2.1.345.help.txt", "2.1.345 (Claude Code)"), ("codex", "codex-0.162.1.help.txt", "codex-cli 0.162.1")])
    func realHelpOfTheInstalledCLIsKeepsEveryFlagTheAdapterUses(name: String, fixture: String, version: String) async throws {
        let adapter = Self.adapter(name)
        let (prober, _) = prober(["\(name) --version": .init(stdout: version), "\(name) --help": .init(stdout: LaunchFixtures.text(fixture))])
        let capabilities = try #require(await prober.capabilities(adapter, executable: "/opt/bin/\(name)"))
        #expect(capabilities.source == .help)
        let consulted: [String] = name == "claude"
            ? ["--session-id", "--resume", "--continue", "--model", "--effort", "--permission-mode", "--dangerously-skip-permissions", "--add-dir"]
            : ["--no-daemon", "--model", "-c", "--dangerously-bypass-approvals-and-sandbox", "--sandbox", "--ask-for-approval", "--add-dir"]
        for flag in consulted { #expect(capabilities.supports(flag), "\(flag) não foi lido do --help real") }
        if name == "codex" { #expect(capabilities.supports(subcommand: "resume")) }
        // O argv com a sonda é o mesmo de antes (tabela inteira) para um lançamento com tudo ligado.
        let spec = name == "claude"
            ? LaunchSpec(provider: .claude, model: "opus", permissionMode: "acceptEdits", effort: "high", initialPrompt: "hi")
            : LaunchSpec(provider: .codex, model: "gpt-5", permissionMode: "workspace-write", effort: "high", initialPrompt: "hi")
        #expect(try argv(spec, capabilities) == argv(spec, nil))
    }

    // MARK: Sonda sem resposta

    @Test(arguments: ["", "OK", "command not found: claude", "zsh: permission denied", "version unknown (dev build)"])
    func unreadableVersionAndHelpKeepTheLaunchAsItWas(text: String) async throws {
        let (prober, _) = prober(["claude --version": .init(stdout: text), "claude --help": .init(stdout: text)])
        let capabilities = await prober.capabilities(ClaudeAdapter(), executable: "/opt/bin/claude")
        #expect(capabilities == nil, "sem versão e sem --help o lançamento fica com a tabela inteira, não sem flag nenhuma")
        let line = try argv(LaunchSpec(provider: .claude, effort: "high", initialPrompt: "hi"), capabilities)
        #expect(line.contains("--session-id") && line.contains("--effort"))
    }

    @Test func failingProbeCommandsKeepTheLaunchAsItWas() async throws {
        let (prober, _) = prober(["codex --version": .init(error: .timedOut), "codex --help": .init(error: .launchFailed("gone"))])
        #expect(await prober.capabilities(CodexAdapter(), executable: "/opt/bin/codex") == nil)
    }

    /// Versão ilegível com `--help` bom: o `--help` basta.
    @Test func unreadableVersionWithUsableHelpUsesTheHelp() async throws {
        let (prober, _) = prober([
            "claude --version": .init(stdout: "nightly"), "claude --help": .init(stdout: LaunchFixtures.text("claude-2.1.302.help.txt")),
        ])
        let capabilities = try #require(await prober.capabilities(ClaudeAdapter(), executable: "/opt/bin/claude"))
        #expect(capabilities.source == .help && capabilities.version == nil)
        #expect(capabilities.supports("--effort") && capabilities.supports("--session-id"))
    }

    // MARK: Uma sonda por binário

    @Test func probesOncePerBinaryAndNeverRunsShellsOrCustomCommands() async throws {
        let (prober, runner) = prober([
            "codex --version": .init(stdout: "codex-cli 0.163.0"), "codex --help": .init(stdout: LaunchFixtures.text("codex-0.163.0.help.txt")),
        ])
        async let first = prober.capabilities(CodexAdapter(), executable: "/opt/bin/codex")
        async let second = prober.capabilities(CodexAdapter(), executable: "/opt/bin/codex")
        #expect(await first == second)
        _ = await prober.capabilities(CodexAdapter(), executable: "/opt/bin/codex")
        #expect(await runner.commands().sorted() == ["codex --help", "codex --version"], "lançamentos simultâneos esperam a mesma sonda")
        #expect(await prober.capabilities(ShellAdapter(), executable: "/bin/zsh") == nil)
        #expect(await prober.capabilities(CustomCommandAdapter(), executable: "/usr/bin/vim") == nil)
        #expect(await runner.commands().count == 2, "shell e comando livre nunca são executados com --help")
    }
}
