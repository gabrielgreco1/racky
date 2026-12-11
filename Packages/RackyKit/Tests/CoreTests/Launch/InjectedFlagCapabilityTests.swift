import RackyProtocol
import Foundation
import Testing

@testable import RackyCore

/// As injeções do app passam pelas capacidades sondadas do CLI instalado, no terminal, no worker de app e no pai com subagentes
/// (todos chegam ao adapter pelo mesmo plano). Um CLI cujo `--help` não lista a flag não a recebe e o plano avisa; sem `--help`
/// utilizável nada muda.
@Suite struct InjectedFlagCapabilityTests {
    private let helper = "/Applications/Racky.app/Contents/MacOS/racky"

    private var full: LaunchInjection {
        var injection = LaunchInjection(
            helperPath: helper, claudeMCPConfig: Data(#"{"mcpServers":{"racky":{"command":"racky","args":["mcp"]}}}"#.utf8),
            claudePluginFiles: [LaunchFile(name: "plugin/.claude-plugin/plugin.json", contents: Data(#"{"name":"racky-run"}"#.utf8))])
        injection.claudeAgentsJSON = Data(#"{"reviewer":{"description":"d","prompt":"p"}}"#.utf8)
        return injection
    }

    private func flags(_ plan: LaunchPlan) -> [String] { plan.argv.injected.filter { $0.hasPrefix("-") } }

    @Test func aClaudeWhoseHelpListsEveryInjectionGetsThemAll() throws {
        let plan = try LaunchSamples.plan(
            LaunchSpec(provider: .claude, initialPrompt: "hello"), capabilities: LaunchSamples.helpCapabilities(.claude), slice: .slice2, injection: full)
        #expect(flags(plan) == ["--settings", "--mcp-config", "--plugin-dir", "--agents"])
        #expect(!plan.warnings.contains { $0.code == .unsupportedFlag })
    }

    @Test func anOlderClaudeDoesNotGetAnInjectionItsHelpDoesNotList() throws {
        let caps = LaunchSamples.helpCapabilities(.claude, removing: ["--plugin-dir", "--agents"])
        let plan = try LaunchSamples.plan(LaunchSpec(provider: .claude, initialPrompt: "hello"), capabilities: caps, slice: .slice2, injection: full)
        #expect(flags(plan) == ["--settings", "--mcp-config"], "the unknown options and their values are gone; the rest stays")
        #expect(plan.argv.injected.count == 4)
        #expect(!plan.argv.flattened.contains { $0.contains("reviewer") || $0.hasSuffix("/plugin") })
        let messages = plan.warnings.filter { $0.code == .unsupportedFlag }.map(\.message)
        #expect(messages == [
            "Racky plugin and session skills not applied: Not supported by this version of Claude Code",
            "Session agents not applied: Not supported by this version of Claude Code",
        ])
        // O prompt continua sendo o último argumento, protegido do `--mcp-config` variádico.
        #expect(plan.argv.flattened.suffix(2) == ["--", "hello"])
    }

    /// O worker de app do Claude só leva o `--mcp-config` do próprio filho: num CLI sem a flag ele sobe sem ela, com o aviso,
    /// em vez de morrer com "unknown option".
    @Test func aClaudeWorkerOnACLIWithoutMCPConfigStartsWithoutItAndSaysSo() throws {
        let worker = WorkerLaunch(parentID: "parent-aaaaaaaa", childID: "parent-a-a1", capability: "cap-worker-1", harness: .claude, helperPath: helper)
        let injection = worker.applied(to: LaunchInjection(helperPath: helper))
        let spec = LaunchSpec(provider: .claude, initialPrompt: "WORKER PROMPT", workerChildID: "parent-a-a1")

        let modern = try LaunchSamples.plan(spec, capabilities: LaunchSamples.helpCapabilities(.claude), slice: .slice2, injection: injection)
        #expect(flags(modern) == ["--settings", "--mcp-config"])

        let old = try LaunchSamples.plan(spec, capabilities: LaunchSamples.helpCapabilities(.claude, removing: ["--mcp-config"]), slice: .slice2, injection: injection)
        #expect(flags(old) == ["--settings"])
        #expect(old.warnings.map(\.message).contains("Racky tools not applied: Not supported by this version of Claude Code"))
        #expect(old.argv.flattened.last == "WORKER PROMPT")
    }

    @Test func aCodexWhoseHelpHasNoConfigOverrideGetsNoInjection() throws {
        let worker = WorkerLaunch(parentID: "parent-aaaaaaaa", childID: "parent-a-a1", capability: "cap-worker-1", harness: .codex, helperPath: helper)
        let injection = worker.applied(to: nil)
        let spec = LaunchSpec(provider: .codex, initialPrompt: "WORKER PROMPT", workerChildID: "parent-a-a1")
        let modern = try LaunchSamples.plan(spec, capabilities: LaunchSamples.helpCapabilities(.codex), slice: .slice2, injection: injection)
        #expect(modern.argv.injected.first == "-c" && modern.argv.injected.contains { $0.hasPrefix("mcp_servers.") })

        let old = try LaunchSamples.plan(spec, capabilities: LaunchSamples.helpCapabilities(.codex, removing: ["-c", "--config"]), slice: .slice2, injection: injection)
        #expect(old.argv.injected.isEmpty)
        #expect(old.warnings.map(\.message).contains("Racky hooks, tools and agents not applied: Not supported by this version of Codex CLI"))
    }

    /// Sem `--help` utilizável (CLI novo demais, saída ilegível) vale a tabela por versão, que não lista as injeções: tudo segue
    /// como antes, e também sem sonda nenhuma.
    @Test func withoutAReadableHelpEveryInjectionIsKept() throws {
        let spec = LaunchSpec(provider: .claude, initialPrompt: "hello")
        let table = CLICapabilities.resolve(version: CLIVersion(2, 1, 302), help: nil, adapter: ClaudeAdapter())
        #expect(table.source == .versionTable && !table.supports("--settings"))
        for caps in [table, CLICapabilities.resolve(version: nil, help: ParsedHelp(flags: ["--help"], subcommands: []), adapter: ClaudeAdapter()), nil] {
            let plan = try LaunchSamples.plan(spec, capabilities: caps, slice: .slice2, injection: full)
            #expect(flags(plan) == ["--settings", "--mcp-config", "--plugin-dir", "--agents"])
        }
    }
}
