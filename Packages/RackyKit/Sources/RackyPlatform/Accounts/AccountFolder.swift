import Foundation

/// A pasta de uma conta: links para o que é da pessoa (`AccountKind.sharedItems`) e, na criação, os servidores MCP do usuário.
/// Nada da pasta principal é movido nem mudado.
public struct AccountFolder: Sendable {
    public struct Report: Sendable, Equatable {
        /// Servidores MCP copiados.
        public var mcpServers: [String] = []
        /// Servidores MCP que ficaram de fora por carregar algo que parece segredo: a pessoa os adiciona na conta nova.
        public var skippedMCPServers: [String] = []
        /// O que em `settings.json` decide o login de todas as contas (`apiKeyHelper`, `ANTHROPIC_API_KEY`...). Só nomes.
        public var sharedSignIn: [String] = []
    }

    let registry: AccountRegistry
    private var fm: FileManager { .default }

    public init(registry: AccountRegistry) { self.registry = registry }

    func create(_ account: AgentAccount) throws -> Report {
        do {
            for folder in registry.kind.requiredFolders {
                try fm.createDirectory(at: registry.mainFolder.appendingPathComponent(folder), withIntermediateDirectories: true)
            }
            try fm.createDirectory(at: account.folder, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        } catch { throw AccountError.io("Couldn't create \(account.folder.path).") }
        do {
            repairLinks(account.folder)
            var report = try copyMCPServers(to: account.folder)
            report.sharedSignIn = Self.signInKeys(settings: registry.mainFolder.appendingPathComponent("settings.json"))
            return report
        } catch {
            try? fm.removeItem(at: account.folder)
            throw AccountError.io("Couldn't set up \(account.folder.path).")
        }
    }

    /// Cria os links que faltam (a pessoa criou `skills` depois da conta) e refaz os quebrados. O que existe de verdade no lugar do
    /// link, ou um link que a pessoa apontou para outro lugar, é escolha dela e fica.
    public func repairLinks(_ folder: URL) {
        for item in registry.kind.sharedItems {
            let source = registry.mainFolder.appendingPathComponent(item).path
            let link = folder.appendingPathComponent(item).path
            if fm.fileExists(atPath: link) { continue }
            if registry.kind.requiredFolders.contains(item) { try? fm.createDirectory(atPath: source, withIntermediateDirectories: true) }
            guard fm.fileExists(atPath: source) else { continue }
            if (try? fm.destinationOfSymbolicLink(atPath: link)) != nil { try? fm.removeItem(atPath: link) }
            try? fm.createSymbolicLink(atPath: link, withDestinationPath: source)
        }
    }

    /// Itens divididos que nesta conta são um arquivo próprio, e não o link.
    public func ownItems(_ folder: URL) -> [String] {
        registry.kind.sharedItems.filter { item in
            let path = folder.appendingPathComponent(item).path
            return fm.fileExists(atPath: path) && (try? fm.destinationOfSymbolicLink(atPath: path)) == nil
        }
    }

    // MARK: MCP

    /// Leva só `mcpServers` do arquivo de estado da principal. Entrada com `env`, `headers`, argumento ou endereço que parece segredo fica.
    private func copyMCPServers(to folder: URL) throws -> Report {
        var report = Report()
        guard let data = fm.contents(atPath: registry.home.appendingPathComponent(registry.kind.stateFile).path),
              let servers = ((try? JSONSerialization.jsonObject(with: data)) as? [String: Any])?["mcpServers"] as? [String: Any] else { return report }
        var kept: [String: Any] = [:]
        for (name, value) in servers {
            guard let entry = value as? [String: Any], !SecretShapes.carriesSecret(entry) else {
                report.skippedMCPServers.append(name)
                continue
            }
            kept[name] = entry
        }
        report.mcpServers = kept.keys.sorted()
        report.skippedMCPServers.sort()
        guard !kept.isEmpty else { return report }
        let out = try JSONSerialization.data(withJSONObject: ["mcpServers": kept], options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
        let file = folder.appendingPathComponent(registry.kind.stateFile)
        try out.write(to: file, options: .atomic)
        try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
        return report
    }

    /// Nomes das chaves de `settings.json` que fixam o login (valem para todas as contas, porque o arquivo é o mesmo). Nunca os valores.
    static func signInKeys(settings: URL) -> [String] {
        guard let data = FileManager.default.contents(atPath: settings.path),
              let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return [] }
        let environment = object["env"] as? [String: Any] ?? [:]
        return ["apiKeyHelper"].filter { object[$0] != nil }
            + ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"].filter { environment[$0] != nil }
    }
}

/// O que parece segredo numa entrada de servidor MCP. Na dúvida, parece: a pessoa adiciona o servidor de novo na conta nova.
enum SecretShapes {
    private static let words = ["KEY", "TOKEN", "SECRET", "PASS", "AUTH", "CREDENTIAL", "COOKIE", "PWD", "SESSION", "BEARER", "DSN"]

    static func carriesSecret(_ entry: [String: Any]) -> Bool {
        for section in ["env", "headers"] {
            guard let value = entry[section] else { continue }
            guard let pairs = value as? [String: Any] else { return true }
            for (name, value) in pairs {
                let text = value as? String ?? "\(value)"
                if isReference(text) || text.isEmpty { continue }
                if named(name) || looksSecret(text) { return true }
            }
        }
        if let url = entry["url"] as? String, looksSecret(url) { return true }
        if let command = entry["command"] as? String, looksSecret(command) { return true }
        let args = (entry["args"] as? [Any] ?? []).map { "\($0)" }
        for (index, arg) in args.enumerated() where !isReference(arg) {
            if looksSecret(arg) { return true }
            // `--api-key valor`
            if index > 0, args[index - 1].hasPrefix("-"), !args[index - 1].contains("="), !arg.hasPrefix("-"), named(args[index - 1]) { return true }
        }
        return false
    }

    private static func named(_ name: String) -> Bool { words.contains { name.uppercased().contains($0) } }

    /// `${NOME}`: o valor vem do ambiente, não está no arquivo.
    private static func isReference(_ text: String) -> Bool { text.range(of: #"^(Bearer )?\$\{[^}]+\}$"#, options: .regularExpression) != nil }

    static func looksSecret(_ text: String) -> Bool {
        let patterns = [
            #"://[^/@\s]+:[^/@\s]+@"#, // usuário:senha@
            #"(?i)(key|token|secret|password|passwd|pwd|auth|credential|signature|sig)[a-z_-]*[=:]\s*[^\s$&]"#,
            #"(?i)\b(bearer|basic)\s+[A-Za-z0-9]"#,
            #"\b(sk|pk|rk|ghp|gho|ghs|github_pat|xox[a-z]|glpat|AKIA|ASIA|AIza|eyJ)[-_A-Za-z0-9]{8,}"#,
            #"(?<![A-Za-z0-9/._-])(?=[A-Za-z0-9_-]*[0-9])(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}(?![A-Za-z0-9/._-])"#, // sequência longa
        ]
        return patterns.contains { text.range(of: $0, options: .regularExpression) != nil }
    }
}
