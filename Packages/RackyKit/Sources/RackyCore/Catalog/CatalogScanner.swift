import RackyStore
import CryptoKit
import Foundation

// Catálogo de agentes e skills por referência (06 §4.1, 01 §5.11; docs/design/library.md §2.2). Só leitura: indexa as pastas
// nativas das ferramentas (tabela em `ToolFolders`), nunca copia conteúdo e nunca escreve em `~/.claude`, `~/.codex`, `~/.agents`,
// `~/.cursor` ou `~/.config/opencode`.

public struct CatalogRoots: Sendable, Equatable {
    public var home: URL
    /// Repositórios abertos: entram as pastas de projeto da tabela de `ToolFolders` (`.claude/`, `.agents/`, `.cursor/`, `.opencode/`),
    /// `CLAUDE.md` e `AGENTS.md`.
    public var projectRoots: [URL]

    public init(home: URL, projectRoots: [URL] = []) { self.home = home; self.projectRoots = projectRoots }

    public static func current(projectRoots: [URL] = []) -> CatalogRoots {
        CatalogRoots(home: FileManager.default.homeDirectoryForCurrentUser, projectRoots: projectRoots)
    }

    /// Caminhos que o watch observa: só as pastas de skill e agente da tabela (nunca `~/.claude` ou `~/.codex` inteiros).
    public var watchedPaths: [String] { ToolFolders.watchedPaths(for: self) }
}

public struct CatalogSourceReport: Sendable, Equatable, Codable {
    public var label: String
    public var present: Bool
    public var count: Int
    public var invalid: Int
}

public struct CatalogConflict: Sendable, Equatable {
    public var kind: String
    public var name: String
    public var client: String
    public var winnerID: String
    public var shadowedIDs: [String]
}

public struct CatalogScan: Sendable, Equatable {
    public var items: [CatalogRow]
    public var conflicts: [CatalogConflict]
    /// Agentes com o mesmo nome em `.md` (Claude) e `.toml` (Codex) mas descrição diferente ("Out of sync with Codex agent").
    public var outOfSync: [String]
    public var sources: [CatalogSourceReport]
}

public enum CatalogScanner {
    private typealias Spec = ToolFolders.Folder

    static let frontmatterReadLimit = 256 * 1024
    static let descriptionLimit = 500
    /// Acima disto a árvore (ou o arquivo) não é lida para hash: vale tamanho + mtime de cada arquivo.
    static let treeHashLimit: Int64 = 2 * 1024 * 1024

    /// Varre as pastas da tabela. `previous` (as linhas da varredura anterior) evita reler o que não mudou: uma linha com o mesmo
    /// caminho real e o mesmo carimbo de árvore é reaproveitada sem abrir nenhum arquivo.
    public static func scan(_ roots: CatalogRoots, now: Date = Date(), previous: [CatalogRow] = []) -> CatalogScan {
        var context = ScanContext(previous: Dictionary(previous.map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a }),
                                  lock: SkillLock.read(home: roots.home))
        var items: [CatalogRow] = []
        var reports: [CatalogSourceReport] = []
        for spec in ToolFolders.folders(for: roots) {
            let found = collect(spec, now: now, context: &context)
            reports.append(CatalogSourceReport(label: spec.label, present: found.present, count: found.items.count,
                                               invalid: found.items.filter { $0.parseError != nil }.count))
            items += found.items
        }
        var seenIDs = Set<String>()
        items = items.filter { seenIDs.insert($0.id).inserted }
        let (resolved, conflicts) = resolveConflicts(items)
        return CatalogScan(items: resolved.sorted { ($0.kind, $0.name, $0.path) < ($1.kind, $1.name, $1.path) },
                           conflicts: conflicts, outOfSync: outOfSync(resolved), sources: reports)
    }

    struct InstalledPlugin { var name: String; var path: URL }

    /// `~/.claude/plugins/installed_plugins.json`: `{"plugins": {"<nome>@<marketplace>": [{"installPath": …}]}}`. Tolerante.
    static func installedPlugins(home: URL) -> [InstalledPlugin] {
        let file = home.appendingPathComponent(".claude/plugins/installed_plugins.json")
        guard let data = try? Data(contentsOf: file),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let plugins = root["plugins"] as? [String: Any] else { return [] }
        var out: [InstalledPlugin] = []
        for (key, value) in plugins.sorted(by: { $0.key < $1.key }) {
            let name = String(key.split(separator: "@", maxSplits: 1).first ?? Substring(key))
            let entries = (value as? [[String: Any]]) ?? []
            if let path = entries.compactMap({ $0["installPath"] as? String }).first {
                out.append(InstalledPlugin(name: name, path: URL(fileURLWithPath: path, isDirectory: true)))
            }
        }
        return out
    }

    // MARK: Coleta

    /// Estado de uma varredura: linhas anteriores por id, conteúdo já lido nesta varredura por caminho real (symlinks para a mesma
    /// pasta leem uma vez só) e o lock do CLI `skills`.
    struct ScanContext {
        var previous: [String: CatalogRow]
        var lock: [String: SkillProvenance]
        var byRealPath: [String: Content] = [:]
    }

    /// O que se lê de uma cópia física. `frontName` é o `name` do frontmatter (sem prefixo nem nome da pasta).
    struct Content {
        var stamp: String
        var size: Int64
        var frontName: String?
        var description: String?
        var frontmatterJSON: String?
        var parseError: String?
        var contentHash: String?
        var treeHash: String?
        var bodyHash: String?
        var metaHash: String?
    }

    private enum Shape { case markdown, toml, zip, single }

    private static func collect(_ spec: Spec, now: Date, context: inout ScanContext) -> (present: Bool, items: [CatalogRow]) {
        let fm = FileManager.default
        var isDir: ObjCBool = false
        guard fm.fileExists(atPath: spec.url.path, isDirectory: &isDir) else { return (false, []) }
        switch spec.layout {
        case .singleFile:
            guard !isDir.boolValue else { return (false, []) }
            return (true, [row(spec, file: spec.url, folder: nil, fallbackName: spec.url.lastPathComponent, shape: .single, now: now, context: &context)])
        case .markdownFiles:
            guard isDir.boolValue else { return (false, []) }
            let out = recursiveFiles(spec.url, ext: "md").map {
                row(spec, file: $0, folder: nil, fallbackName: $0.deletingPathExtension().lastPathComponent, shape: .markdown, now: now, context: &context)
            }
            return (true, out)
        case .tomlAgents:
            guard isDir.boolValue else { return (false, []) }
            let out = recursiveFiles(spec.url, ext: "toml").map {
                row(spec, file: $0, folder: nil, fallbackName: $0.deletingPathExtension().lastPathComponent, shape: .toml, now: now, context: &context)
            }
            return (true, out)
        case .skillFolders:
            guard isDir.boolValue else { return (false, []) }
            var out: [CatalogRow] = []
            let children = ((try? fm.contentsOfDirectory(at: spec.url, includingPropertiesForKeys: nil)) ?? [])
                .filter { !$0.lastPathComponent.hasPrefix(".") }.sorted { $0.path < $1.path }
            for child in children {
                var childIsDir: ObjCBool = false
                _ = fm.fileExists(atPath: child.path, isDirectory: &childIsDir)   // segue symlink
                if childIsDir.boolValue {
                    let skill = child.appendingPathComponent("SKILL.md")
                    if fm.fileExists(atPath: skill.path) {
                        out.append(row(spec, file: skill, folder: child, fallbackName: child.lastPathComponent, shape: .markdown, now: now, context: &context))
                    }
                } else if child.pathExtension.lowercased() == "zip" {
                    out.append(row(spec, file: child, folder: nil, fallbackName: child.deletingPathExtension().lastPathComponent, shape: .zip, now: now, context: &context))
                }
            }
            return (true, out)
        }
    }

    private static func recursiveFiles(_ dir: URL, ext: String) -> [URL] {
        guard let e = FileManager.default.enumerator(at: dir, includingPropertiesForKeys: [.isRegularFileKey],
                                                     options: [.skipsHiddenFiles]) else { return [] }
        var out: [URL] = []
        for case let url as URL in e where url.pathExtension.lowercased() == ext { out.append(url) }
        return out.sorted { $0.path < $1.path }
    }

    /// SHA-256 em blocos: nunca carrega o arquivo inteiro.
    static func sha256(of file: URL) -> String? {
        guard let h = try? FileHandle(forReadingFrom: file) else { return nil }
        defer { try? h.close() }
        var hasher = SHA256()
        while let chunk = try? h.read(upToCount: 64 * 1024), !chunk.isEmpty { hasher.update(data: chunk) }
        return hex(hasher.finalize())
    }

    static func sha256(_ text: String) -> String { hex(SHA256.hash(data: Data(text.utf8))) }

    private static func hex(_ digest: some Sequence<UInt8>) -> String {
        var out = ""
        out.reserveCapacity(64)
        for byte in digest {
            out.append(Character(Unicode.Scalar(UInt8(ascii: "0") &+ (byte >> 4) &+ (byte >> 4 > 9 ? 39 : 0))))
            out.append(Character(Unicode.Scalar(UInt8(ascii: "0") &+ (byte & 15) &+ (byte & 15 > 9 ? 39 : 0))))
        }
        return out
    }

    private static func itemID(_ spec: Spec, path: String) -> String {
        let digest = SHA256.hash(data: Data("\(spec.source)|\(spec.kind)|\(path)".utf8))
        return hex(digest.prefix(16))
    }

    /// Uma linha do catálogo para um caminho: reaproveita o conteúdo já lido (mesma cópia física nesta varredura, ou a linha
    /// anterior com o mesmo carimbo) e só lê os arquivos quando a árvore mudou.
    private static func row(_ spec: Spec, file: URL, folder: URL?, fallbackName: String, shape: Shape, now: Date,
                            context: inout ScanContext) -> CatalogRow {
        // `stat`, enumerador e `Data` do Foundation soltam objetos autorelease; fora do main thread nada os drena, e 1.000 pastas
        // viravam ~45 MB a cada varredura. Um pool por linha devolve a memória na hora.
        autoreleasepool { makeRow(spec, file: file, folder: folder, fallbackName: fallbackName, shape: shape, now: now, context: &context) }
    }

    private static func makeRow(_ spec: Spec, file: URL, folder: URL?, fallbackName: String, shape: Shape, now: Date,
                                context: inout ScanContext) -> CatalogRow {
        let id = itemID(spec, path: file.path)
        let real = (folder ?? file).resolvingSymlinksInPath().path
        let realFile = folder == nil ? URL(fileURLWithPath: real) : URL(fileURLWithPath: real, isDirectory: true).appendingPathComponent(file.lastPathComponent)
        let stamp = treeStamp(folder: folder == nil ? nil : URL(fileURLWithPath: real, isDirectory: true), file: realFile)
        let content: Content
        if let cached = context.byRealPath[real], cached.stamp == stamp.text {
            content = cached
        } else if let old = context.previous[id], old.realPath == real, old.treeStamp == stamp.text, old.missingAt == nil {
            content = Content(stamp: stamp.text, size: old.size ?? stamp.size, frontName: frontName(of: old.frontmatterJSON), description: old.description,
                              frontmatterJSON: old.frontmatterJSON, parseError: old.parseError, contentHash: old.contentHash,
                              treeHash: old.treeHash, bodyHash: old.bodyHash, metaHash: old.metaHash)
        } else {
            content = read(file: realFile, folder: folder == nil ? nil : URL(fileURLWithPath: real, isDirectory: true), shape: shape, stamp: stamp)
        }
        context.byRealPath[real] = content
        let name = (spec.namePrefix.map { "\($0):" } ?? "") + (content.frontName ?? fallbackName)
        var provenance: String?
        if spec.source == "agents", spec.scope == "user", folder != nil, let entry = context.lock[folder?.lastPathComponent ?? ""] { provenance = entry.json }
        return CatalogRow(
            id: id, source: spec.source, kind: spec.kind, scope: spec.scope, path: file.path, name: name, description: content.description,
            contentHash: content.contentHash, clients: spec.readers.map(\.rawValue), mtime: stamp.mtime, frontmatterJSON: content.frontmatterJSON,
            parseError: content.parseError, discoveredAt: now, realPath: real, size: content.size, treeStamp: content.stamp,
            treeHash: content.treeHash, bodyHash: content.bodyHash, metaHash: content.metaHash, provenanceJSON: provenance)
    }

    /// Hashes de uma cópia fora das pastas da tabela (agentes e skills do Racky): caminho real, carimbo e conteúdo.
    static func fingerprint(file: URL, skillFolder: Bool) -> (realPath: String, mtime: Date?, content: Content) {
        let folder = skillFolder ? file.deletingLastPathComponent() : nil
        let real = (folder ?? file).resolvingSymlinksInPath().path
        let realFolder = folder == nil ? nil : URL(fileURLWithPath: real, isDirectory: true)
        let realFile = realFolder?.appendingPathComponent(file.lastPathComponent) ?? URL(fileURLWithPath: real)
        let shape: Shape = file.pathExtension.lowercased() == "toml" ? .toml : .markdown
        return autoreleasepool {
            let stamp = treeStamp(folder: realFolder, file: realFile)
            return (real, stamp.mtime, read(file: realFile, folder: realFolder, shape: shape, stamp: stamp))
        }
    }

    private static func frontName(of json: String?) -> String? {
        guard let json, let object = try? JSONSerialization.jsonObject(with: Data(json.utf8)) as? [String: Any] else { return nil }
        return clean(object["name"] as? String)
    }

    struct TreeStamp { var text: String; var size: Int64; var mtime: Date?; var files: [(relative: String, url: URL, size: Int64, mtime: Double)] }

    /// `contagem:tamanho:mtime` só com `stat`. Para pasta de skill: todos os arquivos não ocultos e a própria pasta (apagar um
    /// arquivo muda a pasta). `mtime` da linha continua sendo o do arquivo principal.
    static func treeStamp(folder: URL?, file: URL) -> TreeStamp {
        let keys: Set<URLResourceKey> = [.isRegularFileKey, .fileSizeKey, .contentModificationDateKey]
        let main = try? file.resourceValues(forKeys: keys)
        guard let folder else {
            let size = Int64(main?.fileSize ?? 0), mtime = main?.contentModificationDate?.timeIntervalSince1970 ?? 0
            return TreeStamp(text: "1:\(size):\(mtime)", size: size, mtime: main?.contentModificationDate,
                             files: [(file.lastPathComponent, file, size, mtime)])
        }
        var files: [(relative: String, url: URL, size: Int64, mtime: Double)] = []
        var total: Int64 = 0
        var newest = (try? folder.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate?.timeIntervalSince1970 ?? 0
        let base = folder.standardizedFileURL.path
        if let e = FileManager.default.enumerator(at: folder, includingPropertiesForKeys: Array(keys), options: [.skipsHiddenFiles]) {
            for case let url as URL in e {
                guard let v = try? url.resourceValues(forKeys: keys), v.isRegularFile == true else { continue }
                let size = Int64(v.fileSize ?? 0), mtime = v.contentModificationDate?.timeIntervalSince1970 ?? 0
                let full = url.standardizedFileURL.path
                let relative = full.hasPrefix(base + "/") ? String(full.dropFirst(base.count + 1)) : url.lastPathComponent
                files.append((relative, url, size, mtime))
                total += size
                newest = max(newest, mtime)
            }
        }
        files.sort { $0.relative < $1.relative }
        return TreeStamp(text: "\(files.count):\(total):\(newest)", size: total, mtime: main?.contentModificationDate, files: files)
    }

    /// Lê a cópia: frontmatter, hashes do arquivo, da árvore, do corpo normalizado e do frontmatter interpretado.
    private static func read(file: URL, folder: URL?, shape: Shape, stamp: TreeStamp) -> Content {
        var content = Content(stamp: stamp.text, size: stamp.size)
        let mainSize = Int64((try? file.resourceValues(forKeys: [.fileSizeKey]))?.fileSize ?? 0)
        switch shape {
        case .single, .zip:
            content.contentHash = sha256(of: file)
            content.treeHash = content.contentHash
            if shape == .zip {
                content.description = "Packaged skill (.zip)"
                content.frontmatterJSON = json(["packaged": true])
            }
            return content
        case .markdown, .toml:
            // Arquivo pequeno: uma leitura dá o hash, o frontmatter e o corpo. Grande: hash em blocos e só o começo.
            let data: Data
            if mainSize <= treeHashLimit, let whole = try? Data(contentsOf: file) {
                data = whole
                content.contentHash = hex(SHA256.hash(data: whole))
            } else {
                data = head(file) ?? Data()
                content.contentHash = sha256(of: file)
            }
            let text = String(decoding: data, as: UTF8.self)
            if shape == .toml { parseTOML(text, into: &content) } else { parseMarkdown(text, into: &content) }
            if mainSize > treeHashLimit { content.bodyHash = nil }
        }
        content.treeHash = folder == nil ? content.contentHash : treeHash(stamp, mainFile: file.lastPathComponent, mainHash: content.contentHash)
        return content
    }

    private static func head(_ file: URL) -> Data? {
        guard let h = try? FileHandle(forReadingFrom: file) else { return nil }
        defer { try? h.close() }
        return try? h.read(upToCount: frontmatterReadLimit)
    }

    /// Hash da pasta: caminho relativo + hash de cada arquivo, em ordem. Acima do teto, caminho + tamanho + mtime de cada um.
    private static func treeHash(_ stamp: TreeStamp, mainFile: String, mainHash: String?) -> String {
        var hasher = SHA256()
        let big = stamp.size > treeHashLimit
        hasher.update(data: Data((big ? "stat\n" : "content\n").utf8))
        for f in stamp.files {
            let digest = big ? "\(f.size):\(f.mtime)" : (f.relative == mainFile ? mainHash : sha256(of: f.url)) ?? "unreadable"
            hasher.update(data: Data("\(f.relative)\u{0}\(digest)\n".utf8))
        }
        return hex(hasher.finalize())
    }

    private static func parseMarkdown(_ text: String, into content: inout Content) {
        let result = FrontmatterParser.parse(text)
        content.frontName = clean(result.fields["name"]?.text)
        content.description = clean(result.fields["description"]?.text).map { String($0.prefix(descriptionLimit)) }
        content.parseError = result.error?.summary
        var reduced: [String: Any] = [:]
        for key in ["name", "description", "model", "tools", "skills", "mcpServers"] {
            guard let v = result.fields[key] else { continue }
            switch v {
            case .string(let s): reduced[key] = String(s.prefix(descriptionLimit))
            case .list(let l): reduced[key] = l
            case .raw(let s): reduced[key] = String(s.prefix(descriptionLimit))
            }
        }
        content.frontmatterJSON = reduced.isEmpty ? nil : json(reduced)
        content.bodyHash = sha256(LibraryBody.normalized(FrontmatterParser.body(of: text)))
        content.metaHash = sha256(result.fields.keys.sorted().map { "\($0)=\(result.fields[$0]?.text ?? "")" }.joined(separator: "\n"))
    }

    /// Agente do Codex: o corpo são as `developer_instructions`; o resto dos campos é o "frontmatter".
    private static func parseTOML(_ text: String, into content: inout Content) {
        let result = AgentTOML.parse(text)
        content.frontName = clean(result.fields["name"])
        content.description = clean(result.fields["description"]).map { String($0.prefix(descriptionLimit)) }
        if let err = result.error { content.parseError = err.summary.replacingOccurrences(of: "Invalid frontmatter", with: "Invalid TOML") }
        var reduced: [String: Any] = [:]
        if let n = content.frontName { reduced["name"] = n }
        if let d = content.description { reduced["description"] = d }
        content.frontmatterJSON = reduced.isEmpty ? nil : json(reduced)
        content.bodyHash = sha256(LibraryBody.normalized(result.fields["developer_instructions"] ?? ""))
        content.metaHash = sha256(result.fields.keys.sorted().filter { $0 != "developer_instructions" }.map { "\($0)=\(result.fields[$0] ?? "")" }.joined(separator: "\n"))
    }

    private static func clean(_ s: String?) -> String? {
        guard let t = s?.trimmingCharacters(in: .whitespacesAndNewlines), !t.isEmpty else { return nil }
        return t
    }

    private static func json(_ object: [String: Any]) -> String? {
        guard let d = try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]) else { return nil }
        return String(decoding: d, as: UTF8.self)
    }

    // MARK: Conflitos (06 §4.4)

    private static func rank(_ scope: String) -> Int { scope == "project" ? 0 : scope == "user" ? 1 : 2 }
    /// Desempate no mesmo escopo: `~/.codex/skills` é o formato legado e perde para `~/.agents/skills`.
    private static func sourceRank(_ source: String) -> Int { source == "codex" ? 1 : 0 }

    /// Mesmo nome em mais de uma fonte do mesmo cliente: vence project > user > plugin; as outras ganham `shadowedBy`.
    static func resolveConflicts(_ items: [CatalogRow]) -> ([CatalogRow], [CatalogConflict]) {
        var shadow: [String: String] = [:]
        var conflicts: [CatalogConflict] = []
        for client in ["claude", "codex"] {
            let groups = Dictionary(grouping: items.filter { $0.clients.contains(client) && ($0.kind == "agent" || $0.kind == "skill") },
                                    by: { "\($0.kind)|\($0.name)" })
            for key in groups.keys.sorted() {
                let group = groups[key]!.sorted { (rank($0.scope), sourceRank($0.source), $0.path) < (rank($1.scope), sourceRank($1.source), $1.path) }
                guard group.count > 1, let winner = group.first else { continue }
                // Um symlink para a mesma pasta é a mesma cópia: a ferramenta carrega uma vez, não há quem perca.
                let rivals = group.dropFirst().filter { $0.realPath == nil || $0.realPath != winner.realPath }
                guard !rivals.isEmpty else { continue }
                conflicts.append(CatalogConflict(kind: winner.kind, name: winner.name, client: client, winnerID: winner.id, shadowedIDs: rivals.map(\.id)))
                for loser in rivals where shadow[loser.id] == nil { shadow[loser.id] = winner.id }
            }
        }
        // Só fica "shadowed" quem perdeu em todos os clientes em que existe.
        let result = items.map { row -> CatalogRow in
            var r = row
            if let w = shadow[row.id] {
                let lostEverywhere = row.clients.allSatisfy { client in
                    conflicts.contains { $0.client == client && $0.shadowedIDs.contains(row.id) } || !["claude", "codex"].contains(client)
                }
                if lostEverywhere { r.shadowedBy = w }
            }
            return r
        }
        return (result, conflicts)
    }

    static func outOfSync(_ items: [CatalogRow]) -> [String] {
        let md = Dictionary(items.filter { $0.kind == "agent" && $0.source == "claude" && $0.scope == "user" }.map { ($0.name, $0.description ?? "") },
                            uniquingKeysWith: { a, _ in a })
        var out: [String] = []
        for toml in items where toml.kind == "agent" && toml.source == "codex" {
            if let d = md[toml.name], d != (toml.description ?? "") { out.append(toml.name) }
        }
        return out.sorted()
    }
}
