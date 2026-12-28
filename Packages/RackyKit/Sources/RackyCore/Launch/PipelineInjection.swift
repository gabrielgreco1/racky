import RackyProtocol
import Foundation

/// O que a sessão de um pipeline recebe, e o que ela não pode (`docs/pipelines/spec/07-agentes.md`, "O que a sessão recebe"). Montado a cada partida e a
/// cada retomada; tudo vai por argumento e por arquivo da pasta do lançamento, nada em `~/.claude` nem em `~/.codex`.
public struct PipelineInjection: Sendable, Equatable {
    /// Um subagente de `runtime/pipelines/agents/types`.
    public struct AgentType: Sendable, Equatable {
        public var name: String
        public var description: String
        public var instructions: String
    }

    public var mode: PipelineLaunch.Mode
    public var folder: String
    /// A pasta foi criada pelo Racky: só nela o Codex é avisado de que é de confiança.
    public var ownFolder: Bool
    public var helperPath: String
    /// Onde o serviço põe os consertos deste pipeline: `racky pipeline fix start` manda o agente ler o que houve ali e mudar só a cópia do código.
    public var repairs: String
    /// `SKILL.md` e `reference/*.md`, por caminho relativo.
    public var skill: [LaunchFile]
    public var types: [AgentType]
    /// Servidores MCP que a pessoa tem no Codex: num conserto cada um é desligado pelo nome.
    public var codexServers: [String]

    public init(
        mode: PipelineLaunch.Mode, folder: String, ownFolder: Bool, helperPath: String, repairs: String, skill: [LaunchFile] = [], types: [AgentType] = [], codexServers: [String] = []
    ) {
        self.mode = mode; self.folder = folder; self.ownFolder = ownFolder; self.helperPath = helperPath; self.repairs = repairs
        self.skill = skill; self.types = types; self.codexServers = codexServers
    }

    public enum Failure: Error, Equatable, LocalizedError {
        case notFound
        case unreadableCodexConfig
        case cannotLock(String)

        public var errorDescription: String? {
            switch self {
            case .notFound: "Racky's own files for building pipelines are missing. Install Racky again."
            case .unreadableCodexConfig: "Racky could not read the list of tools in ~/.codex/config.toml, so it cannot turn them off for this fix. Check that file, then try again."
            case .cannotLock(let agent): "This version of \(agent) cannot be kept inside the folder of a fix. Update it, then try again."
            }
        }
    }

    static let pluginName = "racky-pipelines"
    static let pluginDirectory = "plugin-pipelines"

    /// Uma sessão de pipeline não carrega login de nuvem: quem fala com a nuvem é o serviço, depois do sim da pessoa.
    static let cloudSignIns = [
        "AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN", "AWS_ROLE_ARN",
        "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "AWS_CONTAINER_CREDENTIALS_FULL_URI",
        "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CREDENTIALS", "GOOGLE_OAUTH_ACCESS_TOKEN", "CLOUDSDK_AUTH_ACCESS_TOKEN", "CLOUDSDK_AUTH_ACCESS_TOKEN_FILE",
        "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE", "AZURE_CLIENT_SECRET", "AZURE_CLIENT_CERTIFICATE_PATH", "AZURE_FEDERATED_TOKEN_FILE", "ARM_CLIENT_SECRET", "ARM_ACCESS_KEY",
    ]

    /// Os programas da nuvem olham para uma pasta vazia desta sessão, e o `racky` deste app vem primeiro no `PATH`.
    func environment(path: String?, launchDirectory: URL) -> [String: String] {
        let empty = launchDirectory.standardizedFileURL.path + "/cloud"
        let helper = (helperPath as NSString).deletingLastPathComponent
        let rest = (path ?? "/usr/bin:/bin:/usr/sbin:/sbin").split(separator: ":").map(String.init).filter { $0 != helper }
        return [
            "PATH": ([helper] + rest).joined(separator: ":"),
            "AWS_CONFIG_FILE": empty + "/aws/config", "AWS_SHARED_CREDENTIALS_FILE": empty + "/aws/credentials", "CLOUDSDK_CONFIG": empty + "/gcloud",
            "AZURE_CONFIG_DIR": empty + "/azure",
        ]
    }

    // MARK: Claude Code

    /// `permissions` de `--settings`. Num conserto as regras só repetem o que as opções já tiram: uma ferramenta nova do Claude Code ainda cai no `--tools`.
    var claudeRules: (allow: [String], deny: [String]) {
        switch mode {
        case .build: (Self.building(folder) + ["Read(/\(repairs)/**)", "Edit(/\(repairs)/*/code/**)"], Self.clouds)
        case .worker: (Self.building(folder), Self.clouds + ["Skill", "Agent", "Task"])
        case .repair: ([], ["Bash", "WebFetch", "WebSearch", "Agent", "Task", "Skill", "NotebookEdit", "mcp__*"])
        }
    }

    private static let clouds = ["Bash(aws *)", "Bash(gcloud *)", "Bash(az *)"]
    /// `//` = caminho absoluto numa regra do Claude Code.
    private static func building(_ folder: String) -> [String] { ["Bash(racky pipeline *)", "Edit(/\(folder)/**)", "WebFetch", "WebSearch"] }

    /// Conserto: só ferramentas de arquivo, presas à pasta, sem os servidores, plugins e ajustes da pessoa. O conjunto vem do `--help` da 2.1.345.
    static let claudeLock = [
        "--restricted", "--strict-mcp-config", "--disable-slash-commands", "--no-chrome", "--permission-mode", "acceptEdits", "--tools", "Read,Edit,Write,Glob,Grep",
    ]

    var claudePlugin: [LaunchFile] {
        guard mode == .build, !skill.isEmpty else { return [] }
        let manifest = #"{"name": "\#(Self.pluginName)", "version": "1.0.0", "description": "Build and change Racky pipelines."}"#
        return [LaunchFile(name: "\(Self.pluginDirectory)/.claude-plugin/plugin.json", contents: Data(manifest.utf8))]
            + skill.map { LaunchFile(name: "\(Self.pluginDirectory)/skills/\(Self.pluginName)/\($0.name)", contents: $0.contents) }
    }

    /// Os tipos somados aos agentes que a sessão já leva. O nome é nosso: um agente da pessoa com o mesmo nome não toma o lugar.
    func claudeAgents(into base: Data?) throws -> Data? {
        guard mode == .build, !types.isEmpty else { return base }
        var merged = try base.flatMap { $0.isEmpty ? nil : try JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        for type in types {
            merged[type.name] = ["description": type.description, "prompt": type.instructions, "disallowedTools": ["Skill", "Agent"]] as [String: Any]
        }
        return try JSONSerialization.data(withJSONObject: merged, options: [.sortedKeys, .withoutEscapingSlashes])
    }

    // MARK: Codex

    /// O Codex sem terminal não lê arquivo: num conserto ele recebe as ferramentas de arquivo do `racky`, presas à pasta.
    static let codexFilesServer = "racky-files"

    /// O que dá ao Codex terminal, rede, navegador ou outras ferramentas (`codex features list` da 0.162.1).
    static let codexFeaturesOff = [
        "shell_tool", "unified_exec", "code_mode", "apps", "plugins", "remote_plugin", "hooks", "multi_agent", "multi_agent_v2", "browser_use", "browser_use_external",
        "in_app_browser", "computer_use", "image_generation", "view_image", "standalone_web_search", "skill_mcp_dependency_install", "memories", "worktrees",
    ]
    static let codexLock = ["--sandbox", "read-only", "--ask-for-approval", "never"]

    func codexArguments(launchDirectory: URL) throws -> (arguments: [String], files: [LaunchFile]) {
        let quoted = CodexAdapter.tomlString
        // Sem shell de login: o `.zprofile` da pessoa devolveria o login da nuvem que saiu do ambiente.
        var pairs = ["allow_login_shell=false"]
        var files: [LaunchFile] = []
        switch mode {
        case .repair:
            pairs += Self.codexFeaturesOff.map { "features.\($0)=false" }
            pairs.append(#"web_search="disabled""#)
            pairs += codexServers.filter { $0 != Self.codexFilesServer }.map { "mcp_servers.\($0).enabled=false" }
            let arguments = ["files", "--folder", folder].map(quoted).joined(separator: ",")
            pairs.append("mcp_servers.\(Self.codexFilesServer)={command=\(quoted(helperPath)),args=[\(arguments)],enabled=true,default_tools_approval_mode=\"approve\"}")
            // Decidido, e contra: sem diálogo, e um `.codex/config.toml` escrito ali não é lido.
            pairs.append("projects={\(quoted(folder))={trust_level=\"untrusted\"}}")
            pairs.append("check_for_update_on_startup=false")
        case .build, .worker:
            pairs.append("sandbox_workspace_write.network_access=true")
            if ownFolder {
                pairs.append("projects={\(quoted(folder))={trust_level=\"trusted\"}}")
                pairs.append("check_for_update_on_startup=false")
            }
            for type in mode == .build ? types : [] {
                let file = "pipelines-codex/\(type.name).toml"
                files.append(LaunchFile(name: file, contents: Data("developer_instructions = \(quoted(type.instructions))\n".utf8)))
                pairs.append("agents.\(type.name).description=\(quoted(type.description))")
                pairs.append("agents.\(type.name).config_file=\(quoted("\(launchDirectory.standardizedFileURL.path)/\(file)"))")
            }
        }
        return (pairs.flatMap { ["-c", $0] }, files)
    }

    /// A habilidade como instrução: o Codex só aceita uma `developer_instructions` por lançamento, então ela se junta às que o Racky já manda.
    func codexInstructions(_ others: String?) -> String? {
        guard mode == .build, let page = skill.first(where: { $0.name == "SKILL.md" }) else { return others }
        return [others, PipelineAgentFiles.frontMatter(String(decoding: page.contents, as: UTF8.self)).body].compactMap { $0 }.joined(separator: "\n\n")
    }
}

/// `runtime/pipelines/agents`, lido do app.
public enum PipelineAgentFiles {
    /// - Parameters:
    ///   - root: a pasta `agents`; a do conserto não é lida, porque ele não leva habilidade nem tipos.
    ///   - home: `$RACKY_HOME`. As pastas que o Racky cria para pipelines moram em `pipelines/`.
    public static func injection(
        for launch: PipelineLaunch, root: URL?, home: URL, codexConfigs: [URL], helperPath: String, provider: TerminalProvider
    ) throws -> PipelineInjection {
        let own = home.appendingPathComponent("pipelines", isDirectory: true).resolvingSymlinksInPath().path + "/"
        var made = PipelineInjection(
            mode: launch.mode, folder: launch.folder, ownFolder: URL(fileURLWithPath: launch.folder).resolvingSymlinksInPath().path.hasPrefix(own), helperPath: helperPath,
            repairs: "\(own)\(launch.pipeline)/repairs")
        switch launch.mode {
        case .repair:
            if provider == .codex { made.codexServers = try codexServers(in: codexConfigs) }
        case .worker: break
        case .build:
            guard let root else { throw PipelineInjection.Failure.notFound }
            made.skill = try skill(root.appendingPathComponent("skill", isDirectory: true))
            made.types = try types(root.appendingPathComponent("types", isDirectory: true))
            guard !made.types.isEmpty else { throw PipelineInjection.Failure.notFound }
        }
        return made
    }

    static func skill(_ folder: URL) throws -> [LaunchFile] {
        let pages = try names(folder.appendingPathComponent("reference", isDirectory: true)).map { "reference/\($0)" }
        return try (["SKILL.md"] + pages).map { LaunchFile(name: $0, contents: try read(folder.appendingPathComponent($0))) }
    }

    static func types(_ folder: URL) throws -> [PipelineInjection.AgentType] {
        try names(folder).map { name in
            let page = frontMatter(String(decoding: try read(folder.appendingPathComponent(name)), as: UTF8.self))
            return .init(name: String(name.dropLast(3)), description: page.fields["description"] ?? "", instructions: page.body)
        }
    }

    private static func names(_ folder: URL) throws -> [String] {
        guard let all = try? FileManager.default.contentsOfDirectory(atPath: folder.path) else { throw PipelineInjection.Failure.notFound }
        return all.filter { $0.hasSuffix(".md") && !$0.hasPrefix(".") }.sorted()
    }

    private static func read(_ file: URL) throws -> Data {
        guard let data = try? Data(contentsOf: file) else { throw PipelineInjection.Failure.notFound }
        return data
    }

    static func frontMatter(_ text: String) -> (fields: [String: String], body: String) {
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        guard lines.first == "---", let end = lines.dropFirst().firstIndex(of: "---") else { return ([:], text) }
        var fields: [String: String] = [:]
        for line in lines[1..<end] {
            guard let colon = line.firstIndex(of: ":") else { continue }
            fields[String(line[..<colon])] = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
        }
        return (fields, lines[(end + 1)...].joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines))
    }

    /// Os nomes dos servidores MCP do Codex, só lendo. Uma forma que não dá para ler com certeza é erro: um servidor esquecido ficaria ligado no conserto.
    static func codexServers(in files: [URL]) throws -> [String] {
        var found: Set<String> = []
        for file in files where FileManager.default.fileExists(atPath: file.path) {
            guard let text = try? String(contentsOf: file, encoding: .utf8) else { throw PipelineInjection.Failure.unreadableCodexConfig }
            for raw in text.split(whereSeparator: \.isNewline) {
                let line = raw.trimmingCharacters(in: .whitespaces)
                guard !line.hasPrefix("#"), line.contains("mcp_servers") else { continue }
                guard let match = line.firstMatch(of: /^\[\s*(?:profiles\s*\.\s*[^.\]]+\.\s*)?mcp_servers\s*\.\s*(?:"([A-Za-z0-9_-]+)"|'([A-Za-z0-9_-]+)'|([A-Za-z0-9_-]+))\s*[.\]]/),
                      let name = match.1 ?? match.2 ?? match.3
                else {
                    // Uma tabela vazia, ou a palavra dentro de um texto, não declara servidor nenhum.
                    if line.firstMatch(of: /^\[\s*mcp_servers\s*\]\s*(#.*)?$/) == nil, line.firstMatch(of: /^\[|^["']?mcp_servers|^["']?profiles/) != nil {
                        throw PipelineInjection.Failure.unreadableCodexConfig
                    }
                    continue
                }
                found.insert(String(name))
            }
            // `[mcp_servers]` seguido de `nome = { … }`: a forma existe no TOML e escaparia da busca acima.
            if let table = text.firstMatch(of: /(?m)^\s*\[\s*mcp_servers\s*\][^\n]*\n([^\[]*)/),
               table.1.split(whereSeparator: \.isNewline).contains(where: { let l = $0.trimmingCharacters(in: .whitespaces); return !l.isEmpty && !l.hasPrefix("#") }) {
                throw PipelineInjection.Failure.unreadableCodexConfig
            }
        }
        return found.sorted()
    }
}
