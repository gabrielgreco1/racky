import Foundation

/// Origem de uma skill instalada pelo CLI `skills` (skills.sh): o que `~/.agents/.skill-lock.json` diz dela. Só leitura.
public struct SkillProvenance: Sendable, Equatable, Codable {
    /// `owner/repo` (ou o que o lock guardar).
    public var source: String?
    /// `github`, `git`, `local`…
    public var sourceType: String?
    public var sourceURL: String?
    public var skillPath: String?
    public var folderHash: String?
    public var installedAt: String?
    public var updatedAt: String?

    public init(source: String? = nil, sourceType: String? = nil, sourceURL: String? = nil, skillPath: String? = nil, folderHash: String? = nil,
                installedAt: String? = nil, updatedAt: String? = nil) {
        self.source = source; self.sourceType = sourceType; self.sourceURL = sourceURL; self.skillPath = skillPath
        self.folderHash = folderHash; self.installedAt = installedAt; self.updatedAt = updatedAt
    }

    public var json: String? {
        guard let data = try? JSONEncoder.sorted.encode(self) else { return nil }
        return String(decoding: data, as: UTF8.self)
    }

    public init?(json: String?) {
        guard let json, let value = try? JSONDecoder().decode(SkillProvenance.self, from: Data(json.utf8)) else { return nil }
        self = value
    }

    /// `owner/repo on GitHub`, ou só a origem.
    public var summary: String? {
        guard let source, !source.isEmpty else { return sourceURL }
        return sourceType?.lowercased() == "github" ? "\(source) on GitHub" : source
    }
}

private extension JSONEncoder {
    static var sorted: JSONEncoder {
        let e = JSONEncoder()
        e.outputFormatting = [.sortedKeys]
        return e
    }
}

/// Lê o lock do CLI `skills` (versão 3: `{"version":3,"skills":{"<nome>":{source, sourceType, sourceUrl, skillPath,
/// skillFolderHash, installedAt, updatedAt}}}`). Tolerante: arquivo ausente, outra versão ou campo estranho dão vazio, nunca erro.
public enum SkillLock {
    public static func url(home: URL) -> URL { home.appendingPathComponent(".agents/.skill-lock.json") }

    /// Origem por nome de pasta da skill em `~/.agents/skills`.
    public static func read(home: URL) -> [String: SkillProvenance] {
        guard let data = try? Data(contentsOf: url(home: home)) else { return [:] }
        return parse(data)
    }

    static func parse(_ data: Data) -> [String: SkillProvenance] {
        guard let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let skills = root["skills"] as? [String: Any] else { return [:] }
        var out: [String: SkillProvenance] = [:]
        for (name, value) in skills {
            guard let entry = value as? [String: Any] else { continue }
            func text(_ key: String) -> String? { (entry[key] as? String).flatMap { $0.isEmpty ? nil : $0 } }
            out[name] = SkillProvenance(
                source: text("source"), sourceType: text("sourceType"), sourceURL: text("sourceUrl"), skillPath: text("skillPath"),
                folderHash: text("skillFolderHash"), installedAt: text("installedAt"), updatedAt: text("updatedAt"))
        }
        return out
    }
}
