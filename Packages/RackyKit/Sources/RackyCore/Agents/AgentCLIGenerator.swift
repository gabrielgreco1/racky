import Foundation

/// O que o lançamento de um agente produz para um CLI: arquivos no diretório do lançamento (`AB/run/launch/<runID>/…`) e,
/// para o Claude Code, a definição de `--agents`. Nada é escrito em `~/.claude`, `~/.codex` nem `~/.config/opencode`.
public struct AgentLaunchArtifacts: Sendable, Equatable {
    public var client: LibraryClient
    public var files: [LaunchFile]
    public var claudeAgents: [String: [String: LibraryJSON]]
}

public enum AgentCLIGenerator {
    /// As variáveis do cofre (`agent.variables`) e o computador pronto (`agent.computer`) ainda não chegam a computador nenhum:
    /// `AgentEnvironment.resolve` não tem quem o chame no lançamento. Enquanto for assim o prompt não cita variáveis (dizer ao agente
    /// que uma variável existe quando não existe é pior do que não ter o recurso) e a página do agente esconde os dois blocos.
    /// Vira `true` junto com a ligação no ambiente do computador.
    public static let variablesReachComputers = false

    /// Prompt final: instruções, jeito de falar, anexos fixos e o índice curto da memória. Valores de variáveis nunca entram aqui
    /// (só os nomes, para o agente saber o que existe no computador).
    public static func prompt(
        for agent: AgentDefinition, attachments: AgentAttachmentManifest = AgentAttachmentManifest(), memoryIndex: String = "", memoryHelper: String? = nil,
        fileExists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }
    ) -> String {
        var parts = [agent.instructions.trimmingCharacters(in: .whitespacesAndNewlines)]
        let tone = agent.tone.trimmingCharacters(in: .whitespacesAndNewlines)
        if !tone.isEmpty { parts.append("Voice and tone for summaries and the diary: \(tone)") }
        let att = attachments.promptSection(fileExists: fileExists)
        if !att.isEmpty { parts.append(att) }
        if variablesReachComputers, !agent.variables.isEmpty {
            parts.append("Environment variables set in your computer (values are not shown): " + agent.variables.map(\.envName).sorted().joined(separator: ", "))
        }
        let mem = memoryIndex.trimmingCharacters(in: .whitespacesAndNewlines)
        if let helper = memoryHelper {
            let cmd = "\(HookCommandLine.shellQuote(helper)) memory"
            let n = HookCommandLine.shellQuote(agent.name)
            parts.append("""
                Your memory, kept between tasks. Index (newest first):
                \(mem.isEmpty ? "(empty)" : mem)
                memory_search: run `\(cmd) search --agent \(n) "<words>"`. memory_read: run `\(cmd) read --agent \(n) <id>`.
                When the task is done, save ONE short entry for the next task (decisions, gotchas, paths; terse, no filler, URLs and code unchanged): `\(cmd) add --agent \(n) --title "<few words>" --body "<what to remember>"`.
                """)
        } else if !mem.isEmpty {
            parts.append("Memory index (use memory_search and memory_read for details):\n\(mem)")
        }
        return parts.filter { !$0.isEmpty }.joined(separator: "\n\n")
    }

    public static func generate(
        _ agent: AgentDefinition, for client: LibraryClient, attachments: AgentAttachmentManifest = AgentAttachmentManifest(), memoryIndex: String = "",
        memoryHelper: String? = nil, fileExists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }
    ) -> AgentLaunchArtifacts {
        let body = prompt(for: agent, attachments: attachments, memoryIndex: memoryIndex, memoryHelper: memoryHelper, fileExists: fileExists)
        let safe = agent.name
        // Descrição vazia não passa em nenhum dos três: o Claude Code recusa `"description": ""` em `--agents` e o Codex ignora o papel
        // ("description cannot be blank", conferido na 0.162.1). O nome do agente entra no lugar.
        let trimmed = agent.description.trimmingCharacters(in: .whitespacesAndNewlines)
        let description = trimmed.isEmpty ? agent.name : trimmed
        // O modelo só vai para o CLI que o entende (`sonnet` não existe no Codex; o OpenCode quer `provider/modelo`).
        let model = agent.model.flatMap { modelClient($0) == client ? $0.trimmingCharacters(in: .whitespacesAndNewlines) : nil }
        switch client {
        case .claude:
            var def: [String: LibraryJSON] = ["description": .string(description), "prompt": .string(body)]
            if !agent.tools.isEmpty { def["tools"] = .strings(agent.tools) }
            if let model { def["model"] = .string(model) }
            if !agent.skills.isEmpty { def["skills"] = .strings(agent.skills) }
            return AgentLaunchArtifacts(client: client, files: [], claudeAgents: [safe: def])
        case .codex:
            var toml = "name = \(tomlString(agent.name))\ndescription = \(tomlString(description))\n"
            if let model { toml += "model = \(tomlString(model))\n" }
            toml += "developer_instructions = \"\"\"\n\(escapeMultiline(body))\n\"\"\"\n"
            return AgentLaunchArtifacts(
                client: client, files: [LaunchFile(name: "agents-codex/agents/\(safe).toml", contents: Data(toml.utf8))], claudeAgents: [:])
        case .opencode:
            var md = "---\ndescription: \(AgentStore.quoted(description))\nmode: subagent\n"
            if let model { md += "model: \(AgentStore.quoted(model))\n" }
            md += "---\n\n\(body)\n"
            return AgentLaunchArtifacts(
                client: client, files: [LaunchFile(name: "agents-opencode/agent/\(safe).md", contents: Data(md.utf8))], claudeAgents: [:])
        }
    }

    /// De qual CLI é o modelo escrito no agente (o campo é um só e vem do `.md`/`.toml` importado). `nil` = não dá para dizer: o
    /// modelo fica de fora e o agente herda o da sessão, que sempre existe.
    static func modelClient(_ raw: String) -> LibraryClient? {
        let m = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !m.isEmpty else { return nil }
        // ARN de inference profile do Bedrock (Claude Code) também tem barra.
        if m.hasPrefix("arn:") { return m.contains("anthropic") || m.contains("claude") ? .claude : nil }
        if m.contains("/") { return .opencode }  // `provider/modelo`
        if m == "inherit" || m.contains("claude") || ["sonnet", "opus", "haiku", "fable"].contains(where: m.hasPrefix) { return .claude }
        if m.hasPrefix("gpt") || m.hasPrefix("codex") || m.range(of: "^o[0-9]", options: .regularExpression) != nil { return .codex }
        return nil
    }

    static func tomlString(_ s: String) -> String { CodexAdapter.tomlString(s) }

    static func escapeMultiline(_ s: String) -> String {
        s.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"\"\"", with: "\\\"\\\"\\\"")
    }
}
