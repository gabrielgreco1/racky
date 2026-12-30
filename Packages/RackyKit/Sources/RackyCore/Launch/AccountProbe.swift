import RackyPlatform
import RackyProtocol
import Foundation

/// O que o próprio Claude conta de uma conta: `claude auth status` (login, e-mail, plano) e `/usage` (percentuais do plano), rodados
/// com a pasta dela. O Racky só lê a saída; login, token e Keychain são assunto do `claude`.
public struct AccountStatus: Sendable, Equatable {
    public var loggedIn: Bool
    public var email: String?
    public var plan: String?

    public init(loggedIn: Bool, email: String? = nil, plan: String? = nil) {
        self.loggedIn = loggedIn; self.email = email; self.plan = plan
    }

    public static func parse(_ output: Data) -> AccountStatus? {
        guard let object = (try? JSONSerialization.jsonObject(with: output)) as? [String: Any], let logged = object["loggedIn"] as? Bool else { return nil }
        guard logged else { return AccountStatus(loggedIn: false) }
        func text(_ key: String) -> String? { (object[key] as? String).flatMap { $0.isEmpty ? nil : $0 } }
        let plan = text("subscriptionType")?.capitalized ?? (text("authMethod") == "claude.ai" ? nil : "API key")
        return AccountStatus(loggedIn: true, email: text("email"), plan: plan)
    }
}

/// Percentuais do plano (0…1) ditos pelo `/usage`.
public struct AccountUsage: Sendable, Equatable {
    public var session: Double?
    public var week: Double?

    public init(session: Double? = nil, week: Double? = nil) {
        self.session = session; self.week = week
    }

    /// O texto do `/usage` não é um formato documentado: só vale um rótulo conhecido seguido do próprio percentual. Fora disso, nenhum número.
    public static func parse(_ text: String) -> AccountUsage? {
        func percent(after label: String) -> Double? {
            guard let start = text.range(of: label, options: .caseInsensitive) else { return nil }
            var rest = text[start.upperBound...].prefix(200)
            // Não atravessa para o bloco seguinte ("Current week…").
            if let next = rest.range(of: "Current ", options: .caseInsensitive) { rest = rest[..<next.lowerBound] }
            guard let match = rest.range(of: #"\d{1,3}(\.\d+)?\s?% used"#, options: .regularExpression),
                  let value = Double(rest[match].prefix { $0.isNumber || $0 == "." }), value <= 100 else { return nil }
            return value / 100
        }
        let usage = AccountUsage(session: percent(after: "Current session"), week: percent(after: "Current week (all models)"))
        return usage.session == nil && usage.week == nil ? nil : usage
    }
}

public struct AccountProbe: Sendable {
    public var registry: AccountRegistry
    public var loginEnvironment: @Sendable () async -> [String: String]
    /// Home onde procurar o CLI além do `PATH` (`UserHome.cliSearchHome`).
    public var searchHome: String?

    public init(registry: AccountRegistry, searchHome: String?, loginEnvironment: @escaping @Sendable () async -> [String: String]) {
        self.registry = registry; self.searchHome = searchHome; self.loginEnvironment = loginEnvironment
    }

    /// `nil` = não deu para saber (CLI ausente, saída estranha).
    public func status(_ account: AgentAccount) async -> AccountStatus? {
        await run(account, ["auth", "status", "--json"]).flatMap { AccountStatus.parse($0) }
    }

    /// `/usage` é respondido pelo próprio CLI, sem conversa e sem gastar o plano; sem servidores MCP nem configurações para sair rápido.
    public func usage(_ account: AgentAccount) async -> AccountUsage? {
        let arguments = [
            "-p", "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence", "--output-format", "json", "/usage",
        ]
        guard let data = await run(account, arguments), let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let text = object["result"] as? String else { return nil }
        return AccountUsage.parse(text)
    }

    private func run(_ account: AgentAccount, _ arguments: [String]) async -> Data? {
        let login = EnvFilter.default.apply(to: await loginEnvironment())
        guard let path = CLIExecutableResolver.resolve(name: registry.kind.command, searchPath: login["PATH"], home: searchHome) else { return nil }
        let launch = LaunchAccount(id: account.id, variable: registry.kind.environmentVariable, folder: account.isMain ? nil : account.folder.path)
        var request = ProcessRequest(
            executable: URL(fileURLWithPath: path), arguments: arguments, environment: launch.applied(to: login),
            currentDirectory: FileManager.default.temporaryDirectory, timeout: .seconds(20), maxOutputBytes: 256 * 1024)
        request.inheritsEnvironment = false
        return try? await ProcessRunner.run(request).stdout
    }
}
