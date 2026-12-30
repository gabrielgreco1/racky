import Foundation

/// O que muda de um agente para outro nas contas: a pasta de sempre, a pasta das outras contas, a variável que escolhe a pasta e o que
/// as contas dividem. Hoje só o Claude; um agente novo é outra constante aqui.
public struct AccountKind: Sendable, Equatable {
    /// Pasta que o CLI usa sem variável nenhuma, relativa à home.
    public var mainFolder: String
    /// Pasta do registro e das outras contas, relativa à home.
    public var registryFolder: String
    /// Arquivo de estado da conta principal, relativo à home (nas outras contas ele fica dentro da pasta da conta).
    public var stateFile: String
    /// Variável de ambiente que aponta a pasta da conta (caminho absoluto).
    public var environmentVariable: String
    /// Comando no terminal.
    public var command: String
    /// O que é da pessoa e não da conta: entra na conta nova por link simbólico.
    public var sharedItems: [String]
    /// Pastas de `sharedItems` que precisam existir na principal: um link quebrado aqui faria o CLI não gravar a conversa.
    public var requiredFolders: [String]

    /// Claude Code, com `CLAUDE_CONFIG_DIR` (code.claude.com, "Log in with multiple accounts"). O login de cada pasta fica no Keychain, numa
    /// entrada própria que só o Claude lê. Conferido com o 2.1.358: `settings.json`, skills, agentes, comandos, regras, plugins e
    /// conversas são achados pelos links, e o Claude grava o `settings.json` através do link, sem trocá-lo por um arquivo.
    /// `file-history`, `tasks` e `plans` são da conversa: com eles, ela segue inteira na outra conta.
    public static let claude = AccountKind(
        mainFolder: ".claude", registryFolder: ".claude-accounts", stateFile: ".claude.json", environmentVariable: "CLAUDE_CONFIG_DIR", command: "claude",
        sharedItems: [
            "settings.json", "CLAUDE.md", "rules", "skills", "agents", "agent-memory", "commands", "workflows", "output-styles", "themes",
            "keybindings.json", "plugins", "projects", "file-history", "tasks", "plans",
        ],
        requiredFolders: ["projects"])
}
