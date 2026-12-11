import Foundation

// Uma linha por skill ou agente, por mais ferramentas que tenham uma cópia (docs/design/library.md §2.2):
// - chave: tipo + `name` do frontmatter (sem ele, o nome da pasta ou do arquivo), em minúsculas. Itens de projeto ficam por
//   repositório, plugins mantêm o prefixo e as skills que as ferramentas trazem (`builtin`) ficam à parte;
// - cópia: um caminho real. Symlinks para a mesma pasta são a mesma cópia ("linked");
// - estado: árvores iguais = `inSync`; mesmo corpo com frontmatter, arquivos de apoio ou só espaço diferentes = `metaDiffers`;
//   corpo diferente com metade ou mais das linhas em comum = `differs` (ponto azul); menos da metade = `clash`, e as cópias viram
//   itens separados que brigam pelo nome;
// - cópia principal: a do Racky; senão a que o usuário escolheu; senão (se diferem) a mais nova; empate `~/.agents` > `~/.claude`.

public enum LibraryCopyState: String, Sendable, Equatable, Comparable {
    case inSync, metaDiffers, differs, clash

    private var rank: Int {
        switch self {
        case .inSync: 0
        case .metaDiffers: 1
        case .differs: 2
        case .clash: 3
        }
    }

    public static func < (a: LibraryCopyState, b: LibraryCopyState) -> Bool { a.rank < b.rank }
}

/// Uma cópia física (um caminho real) e os caminhos que levam a ela.
public struct LibraryCopy: Identifiable, Sendable, Equatable {
    public var id: String { realPath }
    public var realPath: String
    /// Caminhos que levam a esta cópia; o primeiro é a pasta de verdade quando ela está numa pasta da tabela.
    public var locations: [LibraryEntry]
    /// Caminhos de `locations` que são symlinks.
    public var linkedPaths: Set<String>
    /// Comparada com a cópia principal do item (a principal é `inSync`).
    public var state: LibraryCopyState
    public var isPrimary: Bool

    public var representative: LibraryEntry { locations[0] }
    public var mtime: Date? { locations.compactMap(\.mtime).max() }
    /// Ferramentas que chegam a esta cópia por algum dos caminhos.
    public var readers: [LibraryTool] { Array(Set(locations.flatMap(\.reach))).sorted() }
    public func isLinked(_ entry: LibraryEntry) -> Bool { linkedPaths.contains(entry.path) }
}

public struct LibraryEntity: Identifiable, Sendable, Equatable {
    /// `tipo:nome` (mais o repositório, `builtin:<ferramenta>` ou o prefixo do plugin). Dois itens em `clash` têm a mesma chave.
    public var key: String
    /// A cópia principal, com `clients`/`reach` somados de todas as cópias e `otherPaths` com os outros caminhos.
    public var primary: LibraryEntry
    public var copies: [LibraryCopy]
    /// Pior estado entre as cópias do item (`clash` nunca aparece aqui: vira outro item).
    public var state: LibraryCopyState
    /// IDs dos outros itens com a mesma chave e conteúdo que briga com este.
    public var clashesWith: [String] = []
    /// Fontes onde o item tem alguma cópia (o filtro de fonte casa com qualquer uma).
    public var categories: Set<LibraryCategory>
    /// Nome, descrição e fontes em minúsculas, montado uma vez: a busca por tecla é uma passada de `contains`.
    public var searchText: String

    public var id: String { primary.id }
    public var kind: LibraryKind { primary.kind }
    public var name: String { primary.name }
    public var summary: String? { primary.summary }
    public var category: LibraryCategory { primary.category }
    public var reach: [LibraryTool] { primary.reach }
    public var provenance: SkillProvenance? { primary.provenance ?? copies.lazy.flatMap(\.locations).compactMap(\.provenance).first }
    public var primaryCopy: LibraryCopy? { copies.first(where: \.isPrimary) }
    /// Ponto azul: as instruções diferem entre as cópias ou outra cópia briga pelo nome.
    public var needsAttention: Bool { state == .differs || !clashesWith.isEmpty }

    /// Cópias físicas que a ferramenta lê (mais de uma = "Sees N copies").
    public func copies(readBy tool: LibraryTool) -> [LibraryCopy] { copies.filter { $0.readers.contains(tool) } }
}

/// Corpo de uma skill ou agente como a comparação o vê: fim de linha `\n`, espaço final de cada linha fora, sem linhas vazias nas pontas.
public enum LibraryBody {
    public static func lines(_ body: String) -> [String] {
        var lines = body.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
            .split(separator: "\n", omittingEmptySubsequences: false)
            .map { line -> String in
                var s = line
                while let last = s.last, last == " " || last == "\t" { s = s.dropLast() }
                return String(s)
            }
        while lines.first?.isEmpty == true { lines.removeFirst() }
        while lines.last?.isEmpty == true { lines.removeLast() }
        return lines
    }

    public static func normalized(_ body: String) -> String { lines(body).joined(separator: "\n") }

    /// Linhas do corpo do arquivo da cópia (até 2 MB): `SKILL.md`/`.md` sem frontmatter, ou `developer_instructions` do `.toml`.
    public static func lines(of entry: LibraryEntry) -> [String]? {
        guard let handle = try? FileHandle(forReadingFrom: entry.url) else { return nil }
        defer { try? handle.close() }
        guard let data = try? handle.read(upToCount: Int(CatalogScanner.treeHashLimit)) else { return nil }
        let text = String(decoding: data, as: UTF8.self)
        if entry.url.pathExtension.lowercased() == "toml" { return lines(AgentTOML.parse(text).fields["developer_instructions"] ?? "") }
        return lines(FrontmatterParser.body(of: text))
    }

    /// Fração de linhas em comum (maior subsequência comum sobre a maior das duas). Dois corpos vazios = 1.
    public static func sharedRatio(_ a: [String], _ b: [String]) -> Double {
        if a.isEmpty, b.isEmpty { return 1 }
        var removed = 0
        for change in b.difference(from: a) { if case .remove = change { removed += 1 } }
        return Double(a.count - removed) / Double(max(a.count, b.count))
    }
}

public enum LibraryIdentity {
    /// Abaixo disto de linhas em comum, duas cópias com o mesmo nome são skills diferentes (`clash`).
    public static let clashThreshold = 0.5

    /// Chave do item: tipo + nome em minúsculas; projeto por repositório, `builtin` por ferramenta, plugin pelo prefixo do nome.
    public static func key(of entry: LibraryEntry) -> String {
        let name = entry.name.lowercased()
        switch entry.scope {
        case "project": return "\(entry.kind.rawValue):project:\(entry.projectRoot ?? ""):\(name)"
        case "builtin": return "\(entry.kind.rawValue):builtin:\(entry.source):\(name)"
        default: return "\(entry.kind.rawValue):\(name)"
        }
    }

    /// Um item por chave (dois ou mais em `clash`). `choices`: chave → id do caminho escolhido pelo usuário. `lines` lê o corpo de
    /// uma cópia; só é chamado quando dois corpos diferem. `isLink` diz se o caminho é um symlink (só estado visual).
    public static func items(
        from entries: [LibraryEntry], choices: [String: String] = [:], lines: (LibraryEntry) -> [String]? = LibraryBody.lines(of:),
        isLink: (LibraryEntry) -> Bool = LibraryIdentity.isSymlinkLocation
    ) -> [LibraryEntity] {
        var groups: [String: [LibraryEntry]] = [:]
        var order: [String] = []
        for entry in entries {
            let k = key(of: entry)
            if groups[k] == nil { order.append(k) }
            groups[k, default: []].append(entry)
        }
        var out: [LibraryEntity] = []
        for k in order {
            out += build(key: k, entries: groups[k] ?? [], chosen: choices[k], lines: lines, isLink: isLink)
        }
        return out.sorted { ($0.name.lowercased(), $0.primary.path) < ($1.name.lowercased(), $1.primary.path) }
    }

    /// A cópia com hashes: as do catálogo já vêm com eles; as do Racky (`~/Racky/agents`, `~/Racky/skills`) são lidas aqui.
    public static func fingerprinted(_ entry: LibraryEntry) -> LibraryEntry {
        guard entry.treeHash == nil, entry.kind == .agent || entry.kind == .skill, FileManager.default.fileExists(atPath: entry.path) else { return entry }
        let fp = CatalogScanner.fingerprint(file: entry.url, skillFolder: entry.isSkillFolder)
        var out = entry
        out.realPath = fp.realPath; out.mtime = out.mtime ?? fp.mtime; out.size = fp.content.size
        out.treeHash = fp.content.treeHash; out.bodyHash = fp.content.bodyHash; out.metaHash = fp.content.metaHash
        if out.reach.isEmpty { out.reach = out.clients.compactMap { LibraryTool(rawValue: $0.rawValue) } }
        return out
    }

    /// O caminho é um symlink: o último componente, resolvido a partir da pasta-mãe já resolvida, não é ele mesmo.
    public static func isSymlinkLocation(_ entry: LibraryEntry) -> Bool {
        guard let real = entry.realPath else { return false }
        let location = entry.isSkillFolder ? entry.folderURL : entry.url
        let parent = location.deletingLastPathComponent().resolvingSymlinksInPath()
        return parent.appendingPathComponent(location.lastPathComponent).standardizedFileURL.path != real
    }

    /// Ordem de preferência entre pastas no empate: `~/.agents` > `~/.claude` > o resto.
    private static func folderRank(_ e: LibraryEntry) -> Int {
        switch e.category {
        case .racky: 0
        case .agents: 1
        case .claude: 2
        default: 3
        }
    }

    private struct Cluster {
        var copies: [LibraryCopy]
        var representative: LibraryCopy { copies[0] }
        var hasRacky: Bool { copies.contains { $0.representative.category == .racky } }
    }

    private static func build(key: String, entries: [LibraryEntry], chosen: String?, lines: (LibraryEntry) -> [String]?,
                              isLink: (LibraryEntry) -> Bool) -> [LibraryEntity] {
        // Cópias físicas: um caminho real, os caminhos que levam a ele (a pasta de verdade primeiro).
        var byReal: [String: [LibraryEntry]] = [:]
        var realOrder: [String] = []
        var links = Set<String>()
        for entry in entries {
            let real = entry.realPath ?? entry.path
            if byReal[real] == nil { realOrder.append(real) }
            byReal[real, default: []].append(entry)
            if isLink(entry) { links.insert(entry.path) }
        }
        var copies: [LibraryCopy] = realOrder.map { real in
            let locs = (byReal[real] ?? []).sorted {
                (links.contains($0.path) ? 1 : 0, folderRank($0), $0.path) < (links.contains($1.path) ? 1 : 0, folderRank($1), $1.path)
            }
            return LibraryCopy(realPath: real, locations: locs, linkedPaths: links.intersection(locs.map(\.path)), state: .inSync, isPrimary: false)
        }
        let treesDiffer = Set(copies.map { $0.representative.treeHash ?? $0.realPath }).count > 1
        copies.sort { a, b in
            func rank(_ c: LibraryCopy) -> (Int, Int, Double, Int, String) {
                let racky = c.locations.contains { $0.category == .racky } ? 0 : 1
                let picked = chosen.map { id in c.locations.contains { $0.id == id } } == true ? 0 : 1
                let age = treesDiffer ? -(c.mtime?.timeIntervalSince1970 ?? 0) : 0
                return (racky, picked, age, folderRank(c.representative), c.representative.path)
            }
            return rank(a) < rank(b)
        }
        // Agrupa por corpo; cada grupo que não for o principal é comparado linha a linha com ele.
        func bodyKey(_ c: LibraryCopy) -> String { c.representative.bodyHash ?? "tree:\(c.representative.treeHash ?? c.realPath)" }
        var clusters: [Cluster] = []
        for copy in copies {
            if let i = clusters.firstIndex(where: { bodyKey($0.representative) == bodyKey(copy) }) {
                clusters[i].copies.append(copy)
            } else {
                clusters.append(Cluster(copies: [copy]))
            }
        }
        var groups: [[Cluster]] = []
        var cachedLines: [String: [String]] = [:]
        func body(_ c: Cluster) -> [String] {
            let e = c.representative.representative
            if let hit = cachedLines[e.path] { return hit }
            let value = lines(e) ?? []
            cachedLines[e.path] = value
            return value
        }
        for cluster in clusters {
            if groups.isEmpty { groups.append([cluster]); continue }
            // O agente do Racky com o mesmo nome é a cópia principal do item: nunca vira outro item.
            if cluster.hasRacky || groups[0][0].hasRacky || LibraryBody.sharedRatio(body(groups[0][0]), body(cluster)) >= clashThreshold {
                groups[0].append(cluster)
            } else if let i = groups.indices.dropFirst().first(where: { LibraryBody.sharedRatio(body(groups[$0][0]), body(cluster)) >= clashThreshold }) {
                groups[i].append(cluster)
            } else {
                groups.append([cluster])
            }
        }
        var items = groups.map { item(key: key, copies: $0.flatMap(\.copies)) }
        if items.count > 1 {
            let ids = items.map(\.id)
            for i in items.indices { items[i].clashesWith = ids.filter { $0 != items[i].id } }
        }
        return items
    }

    private static func item(key: String, copies input: [LibraryCopy]) -> LibraryEntity {
        var copies = input
        let main = copies[0].representative
        for i in copies.indices {
            let e = copies[i].representative
            copies[i].isPrimary = i == 0
            copies[i].state = i == 0 || (e.treeHash != nil && e.treeHash == main.treeHash) ? .inSync
                : (e.bodyHash != nil && e.bodyHash == main.bodyHash) ? .metaDiffers : .differs
        }
        let all = copies.flatMap(\.locations)
        var primary = main
        primary.clients = LibraryClient.allCases.filter { c in all.contains { $0.clients.contains(c) } }
        primary.reach = Array(Set(all.flatMap(\.reach))).sorted()
        primary.otherPaths = all.map(\.path).filter { $0 != main.path }
        if primary.summary == nil { primary.summary = all.compactMap(\.summary).first }
        // Só fica "shadowed" se todas as cópias perderam (uma cópia que vale basta para o item valer).
        if all.contains(where: { $0.shadowedBy == nil }) { primary.shadowedBy = nil }
        let categories = Set(all.map(\.category))
        let search = ([primary.name, primary.summary ?? ""] + categories.map(\.label)).joined(separator: "\n").lowercased()
        return LibraryEntity(key: key, primary: primary, copies: copies, state: copies.map(\.state).max() ?? .inSync, categories: categories,
                           searchText: search)
    }
}

extension LibraryIndex {
    /// Itens de uma seção, de uma fonte e que casam com a busca: uma passada sobre o texto já em minúsculas.
    public static func visible(_ items: [LibraryEntity], kind: LibraryKind, category: LibraryCategory?, query: String) -> [LibraryEntity] {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return items.filter { item in
            item.kind == kind && (category.map { item.categories.contains($0) } ?? true) && (needle.isEmpty || item.searchText.contains(needle))
        }
    }

    /// Quantos itens têm alguma cópia em cada fonte, numa seção.
    public static func counts(_ items: [LibraryEntity], kind: LibraryKind) -> [LibraryCategory: Int] {
        var out: [LibraryCategory: Int] = [:]
        for item in items where item.kind == kind { for c in item.categories { out[c, default: 0] += 1 } }
        return out
    }
}
