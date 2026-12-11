import Foundation

// Tabela de pastas que cada ferramenta lê (docs/design/library.md §1.1 e §4, passo 1). Decide os logos acesos de cada linha da
// Library: aceso quer dizer "essa ferramenta carrega o item", não "existe uma pasta dela lá". Conferido em dez/2026:
// - Claude Code: `~/.claude/skills`, `.claude/skills` do projeto e plugins; segue symlink de pasta de skill e carrega uma vez só
//   quando vários lugares apontam para o mesmo alvo (documentação de skills).
// - Codex 0.162: `~/.agents/skills`, `.agents/skills` do projeto, `~/.codex/skills` (legado) e `~/.codex/skills/.system` (as que
//   ele traz); segue symlink e junta dois caminhos para a mesma pasta; não junta duas pastas com o mesmo nome (as duas aparecem).
//   Visto com `codex debug prompt-input` num HOME temporário.
// - Cursor (cursor-agent 2026.04.17, código do pacote): `~/.cursor/skills`, `~/.agents/skills`, `~/.claude/skills`,
//   `~/.codex/skills` (as duas últimas com "third-party" ligado, que é o padrão), `~/.cursor/skills-cursor` (as dele), e no projeto
//   `.cursor/skills`, `.agents/skills`, `.claude/skills`, `.codex/skills`; segue symlink (`stat` no link). Agentes:
//   `.cursor/agents` e `.claude/agents` do projeto.
// - OpenCode (OpenCode.app de mai/2026, código do pacote): `~/.config/opencode/skill(s)`, `~/.claude/skills`, `~/.agents/skills`,
//   e no projeto `.opencode/skill(s)`, `.claude/skills`, `.agents/skills`; glob com `symlink: true`; o nome do frontmatter é a
//   chave e a fonte registrada depois vence.

/// Ferramenta que carrega skills ou agentes. Diferente de `LibraryClient` (os CLIs que o Racky lança), inclui o Cursor.
public enum LibraryTool: String, Sendable, CaseIterable, Codable, Comparable {
    case claude, codex, cursor, opencode

    public var displayName: String {
        switch self {
        case .claude: "Claude Code"
        case .codex: "Codex"
        case .cursor: "Cursor"
        case .opencode: "OpenCode"
        }
    }

    /// O CLI que o Racky lança com o mesmo nome (o Cursor não é lançado pelo Racky).
    public var client: LibraryClient? { LibraryClient(rawValue: rawValue) }

    private var rank: Int {
        switch self {
        case .claude: 0
        case .codex: 1
        case .cursor: 2
        case .opencode: 3
        }
    }

    public static func < (a: LibraryTool, b: LibraryTool) -> Bool { a.rank < b.rank }
}

public enum ToolFolders {
    public enum Layout: Sendable { case markdownFiles, skillFolders, tomlAgents, singleFile }

    /// Uma pasta da tabela: onde fica, o que guarda e quem a lê.
    public struct Folder: Sendable, Equatable {
        public var label: String
        public var url: URL
        /// Fonte gravada no catálogo (`claude`, `codex`, `agents`, `cursor`, `opencode`, `plugin`).
        public var source: String
        public var kind: String
        /// `user`, `project`, `plugin` ou `builtin` (skills que a própria ferramenta traz).
        public var scope: String
        public var readers: [LibraryTool]
        public var layout: Layout
        public var namePrefix: String?

        public static func == (a: Folder, b: Folder) -> Bool { a.url == b.url && a.kind == b.kind && a.namePrefix == b.namePrefix }
    }

    /// Todas as pastas que o catálogo lê, na ordem de varredura. Pastas ausentes entram também (o relatório diz "absent").
    public static func folders(for roots: CatalogRoots) -> [Folder] {
        let h = roots.home
        func dir(_ p: String) -> URL { h.appendingPathComponent(p, isDirectory: true) }
        func f(_ label: String, _ url: URL, _ source: String, _ kind: String, _ scope: String, _ readers: [LibraryTool], _ layout: Layout,
               prefix: String? = nil) -> Folder {
            Folder(label: label, url: url, source: source, kind: kind, scope: scope, readers: readers, layout: layout, namePrefix: prefix)
        }
        var list: [Folder] = [
            f("~/.claude/agents", dir(".claude/agents"), "claude", "agent", "user", [.claude], .markdownFiles),
            f("~/.claude/skills", dir(".claude/skills"), "claude", "skill", "user", [.claude, .cursor, .opencode], .skillFolders),
            f("~/.agents/skills", dir(".agents/skills"), "agents", "skill", "user", [.codex, .cursor, .opencode], .skillFolders),
            f("~/.codex/agents", dir(".codex/agents"), "codex", "agent", "user", [.codex], .tomlAgents),
            f("~/.codex/skills", dir(".codex/skills"), "codex", "skill", "user", [.codex, .cursor], .skillFolders),
            f("~/.codex/skills/.system", dir(".codex/skills/.system"), "codex", "skill", "builtin", [.codex], .skillFolders),
            // Prompts do Codex (`/prompts:<nome>`): entram como skills da fonte `codex`, sem ativação por sessão.
            f("~/.codex/prompts", dir(".codex/prompts"), "codex", "skill", "user", [.codex], .markdownFiles, prefix: "prompts"),
            f("~/.cursor/skills", dir(".cursor/skills"), "cursor", "skill", "user", [.cursor], .skillFolders),
            f("~/.cursor/skills-cursor", dir(".cursor/skills-cursor"), "cursor", "skill", "builtin", [.cursor], .skillFolders),
            f("~/.cursor/agents", dir(".cursor/agents"), "cursor", "agent", "user", [.cursor], .markdownFiles),
            f("~/.config/opencode/skills", dir(".config/opencode/skills"), "opencode", "skill", "user", [.opencode], .skillFolders),
            f("~/.config/opencode/skill", dir(".config/opencode/skill"), "opencode", "skill", "user", [.opencode], .skillFolders),
            f("~/.config/opencode/agent", dir(".config/opencode/agent"), "opencode", "agent", "user", [.opencode], .markdownFiles),
            f("~/.config/opencode/agents", dir(".config/opencode/agents"), "opencode", "agent", "user", [.opencode], .markdownFiles),
            f("~/.claude/CLAUDE.md", h.appendingPathComponent(".claude/CLAUDE.md"), "claude", "instructions", "user", [.claude], .singleFile),
            f("~/.codex/AGENTS.md", h.appendingPathComponent(".codex/AGENTS.md"), "codex", "instructions", "user", [.codex], .singleFile),
        ]
        for plugin in CatalogScanner.installedPlugins(home: h) {
            let base = plugin.path
            list.append(f("plugin \(plugin.name) agents", base.appendingPathComponent("agents", isDirectory: true), "plugin", "agent", "plugin", [.claude], .markdownFiles, prefix: plugin.name))
            list.append(f("plugin \(plugin.name) skills", base.appendingPathComponent("skills", isDirectory: true), "plugin", "skill", "plugin", [.claude], .skillFolders, prefix: plugin.name))
        }
        for root in roots.projectRoots {
            let tag = root.lastPathComponent
            func p(_ rel: String) -> URL { root.appendingPathComponent(rel, isDirectory: true) }
            list += [
                f("\(tag)/.claude/agents", p(".claude/agents"), "claude", "agent", "project", [.claude, .cursor], .markdownFiles),
                f("\(tag)/.claude/skills", p(".claude/skills"), "claude", "skill", "project", [.claude, .cursor, .opencode], .skillFolders),
                f("\(tag)/.agents/skills", p(".agents/skills"), "agents", "skill", "project", [.codex, .cursor, .opencode], .skillFolders),
                f("\(tag)/.cursor/skills", p(".cursor/skills"), "cursor", "skill", "project", [.cursor], .skillFolders),
                f("\(tag)/.cursor/agents", p(".cursor/agents"), "cursor", "agent", "project", [.cursor], .markdownFiles),
                f("\(tag)/.opencode/skills", p(".opencode/skills"), "opencode", "skill", "project", [.opencode], .skillFolders),
                f("\(tag)/.opencode/skill", p(".opencode/skill"), "opencode", "skill", "project", [.opencode], .skillFolders),
                f("\(tag)/.opencode/agent", p(".opencode/agent"), "opencode", "agent", "project", [.opencode], .markdownFiles),
                f("\(tag)/.opencode/agents", p(".opencode/agents"), "opencode", "agent", "project", [.opencode], .markdownFiles),
                f("\(tag)/CLAUDE.md", root.appendingPathComponent("CLAUDE.md"), "claude", "instructions", "project", [.claude], .singleFile),
                f("\(tag)/AGENTS.md", root.appendingPathComponent("AGENTS.md"), "agents", "instructions", "project", [.codex], .singleFile),
            ]
        }
        return list
    }

    /// Ferramentas que leem o item no caminho dado: as da pasta da tabela que o contém (a mais específica). Vazio fora da tabela.
    public static func reach(of path: String, roots: CatalogRoots) -> Set<LibraryTool> {
        let target = URL(fileURLWithPath: path).standardizedFileURL.path
        var best: (length: Int, readers: [LibraryTool])?
        for folder in folders(for: roots) where folder.layout != .singleFile {
            let base = folder.url.standardizedFileURL.path
            guard target.hasPrefix(base + "/"), base.count > (best?.length ?? -1) else { continue }
            best = (base.count, folder.readers)
        }
        return Set(best?.readers ?? [])
    }

    /// As pastas de skill e agente que o watch observa (nunca `~/.claude` ou `~/.codex` inteiros), mais o arquivo de plugins
    /// instalados e o lock do CLI `skills`.
    public static func watchedPaths(for roots: CatalogRoots) -> [String] {
        var out = folders(for: roots).filter { $0.layout != .singleFile }.map(\.url.standardizedFileURL.path)
        out.append(roots.home.appendingPathComponent(".claude/plugins/installed_plugins.json").standardizedFileURL.path)
        out.append(SkillLock.url(home: roots.home).standardizedFileURL.path)
        return Array(NSOrderedSet(array: out)) as? [String] ?? out
    }
}
