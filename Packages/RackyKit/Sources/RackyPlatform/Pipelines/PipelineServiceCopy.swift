import Foundation

/// A cópia do serviço dos pipelines que roda: `Contents/Resources/runtime/pipelines` vira `$RACKY_HOME/pipelines/runtime/<versão do app>/`
/// (`docs/pipelines/spec/06-servico.md`, "Partida"). Nada roda de dentro do .app: o app pode ser trocado por uma atualização com o serviço
/// de pé, e escrever ali quebra a assinatura.
public struct PipelineServiceCopy: Sendable {
    private let source: URL
    private let folder: VersionFolder

    /// - Parameters:
    ///   - source: a pasta `pipelines` do runtime (`RuntimeContextLocator`), no app ou no repositório.
    ///   - home: `$RACKY_HOME`.
    ///   - version: a versão do app; `nil` se não começa por número.
    public init?(source: URL, home: URL, version: String) {
        guard let folder = VersionFolder(root: home.appendingPathComponent("pipelines/runtime", isDirectory: true), version: version) else { return nil }
        self.source = source
        self.folder = folder
    }

    /// A pasta com `start.py` e `racky/`, igual à do app. Compara o conteúdo e não só a versão: em desenvolvimento o código muda sem a
    /// versão mudar, e uma cópia estragada se conserta sozinha. Bloqueante (uns 500 arquivos): chame por `BlockingIOBridge`.
    public func prepare() throws -> URL {
        let files = Self.files(in: source)
        guard files.contains("start.py") else { throw CocoaError(.fileNoSuchFile, userInfo: [NSFilePathErrorKey: source.appendingPathComponent("start.py").path]) }
        if Self.files(in: folder.current) == files, files.allSatisfy(same) { return folder.current }
        let fm = FileManager.default
        let draft = try folder.draft()
        defer { try? fm.removeItem(at: draft) }
        for file in files {
            let copy = draft.appendingPathComponent(file)
            try fm.createDirectory(at: copy.deletingLastPathComponent(), withIntermediateDirectories: true)
            try fm.copyItem(at: source.appendingPathComponent(file), to: copy)
        }
        try folder.install(draft)
        return folder.current
    }

    /// Apaga as cópias de outras versões. Só depois que o serviço novo disse que está pronto: até lá o antigo ainda pode estar saindo.
    public func removeOld() { folder.removeOthers() }

    private func same(_ file: String) -> Bool {
        FileManager.default.contentsEqual(atPath: source.appendingPathComponent(file).path, andPath: folder.current.appendingPathComponent(file).path)
    }

    /// Os caminhos do que vai para o Mac da pessoa. `scripts/build.sh` tira o mesmo do app; aqui vale para quem roda do repositório.
    private static func files(in root: URL) -> Set<String> {
        var found: Set<String> = []
        let walk = FileManager.default.enumerator(atPath: root.path)
        while let path = walk?.nextObject() as? String {
            let name = (path as NSString).lastPathComponent
            if ["tests", "fixtures"].contains(path) || name == "__pycache__" { walk?.skipDescendants(); continue }
            guard walk?.fileAttributes?[.type] as? FileAttributeType == .typeRegular, name != ".DS_Store", !name.hasSuffix(".pyc") else { continue }
            found.insert(path)
        }
        return found
    }
}
