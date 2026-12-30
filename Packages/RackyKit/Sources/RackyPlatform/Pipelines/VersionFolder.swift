import Foundation

/// `<raiz>/<versão>/`, montada ao lado e trocada de nome: ou a versão está inteira, ou não está lá. Uma casa do Racky tem um app só
/// (`InstanceLock`), então sobra de montagem é sempre de uma queda.
struct VersionFolder: Sendable {
    let root: URL
    let current: URL

    /// `nil`: a versão não serve de nome de pasta. Começar por número é o que separa as nossas de qualquer outra coisa em `removeOthers`.
    init?(root: URL, version: String) {
        guard version.wholeMatch(of: /[0-9][0-9A-Za-z.+_-]*/) != nil else { return nil }
        self.root = root
        current = root.appendingPathComponent(version, isDirectory: true)
    }

    /// Uma pasta vazia ao lado, para montar a versão.
    func draft() throws -> URL {
        removeAll { $0.hasPrefix(Self.draftPrefix) }
        let folder = root.appendingPathComponent(Self.draftPrefix + UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        return folder
    }

    /// Põe `folder` (montada dentro do rascunho) no lugar da versão, trocando a que houver.
    func install(_ folder: URL) throws {
        let fm = FileManager.default
        let old = root.appendingPathComponent(Self.draftPrefix + UUID().uuidString, isDirectory: true)
        let replaces = fm.fileExists(atPath: current.path)
        if replaces { try fm.moveItem(at: current, to: old) }
        do { try fm.moveItem(at: folder, to: current) } catch {
            if replaces { try? fm.moveItem(at: old, to: current) }
            throw error
        }
        try? fm.removeItem(at: old)
    }

    /// Só as outras versões e as sobras. Um arquivo ou pasta que não é nosso fica.
    func removeOthers() {
        removeAll { $0 != current.lastPathComponent && ($0.hasPrefix(Self.draftPrefix) || $0.first?.isNumber == true) }
    }

    private static let draftPrefix = ".new-"

    private func removeAll(where matches: (String) -> Bool) {
        let fm = FileManager.default
        for name in ((try? fm.contentsOfDirectory(atPath: root.path)) ?? []) where matches(name) {
            try? fm.removeItem(at: root.appendingPathComponent(name))
        }
    }
}
