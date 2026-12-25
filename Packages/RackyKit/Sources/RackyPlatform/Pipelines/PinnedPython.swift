import Foundation

/// O Python dos pipelines: o CPython fixado em `runtime/pipelines/python.json` (python-build-standalone), baixado na primeira vez que a
/// área abre e aberto em `$RACKY_HOME/python/<versão>/` (`docs/pipelines/spec/06-servico.md`, "De onde vem o Python"). O app nunca usa
/// o Python da pessoa: num Mac limpo `/usr/bin/python3` é um atalho que pede para instalar as ferramentas da Apple.
///
/// Um arquivo só, para Apple silicon: o app é compilado só para arm64 (`scripts/build.sh`), e o macOS nem o abre num Mac Intel.
public actor PinnedPython {
    /// `runtime/pipelines/python.json`.
    public struct Release: Codable, Sendable, Equatable {
        public var version: String
        public var url: String
        public var sha256: String
        public var size: Int64

        public init(version: String, url: String, sha256: String, size: Int64) {
            self.version = version; self.url = url; self.sha256 = sha256; self.size = size
        }

        /// Do app (`<runtime>/pipelines`), nunca da cópia em `$RACKY_HOME`, que qualquer programa da pessoa pode mudar.
        public static func read(in pipelines: URL) throws -> Release {
            try JSONDecoder().decode(Release.self, from: Data(contentsOf: pipelines.appendingPathComponent("python.json")))
        }
    }

    public enum Step: Sendable, Equatable {
        case downloading(done: Int64, total: Int64)
        case preparing
    }

    public enum Failure: Error, Equatable, LocalizedError, Sendable {
        case download(AssetDownloadError)
        /// Não abriu, ou abriu e não roda. `detail` é o que o `tar` ou o próprio Python disse.
        case broken(detail: String)

        public var errorDescription: String? {
            switch self {
            case .download(.unreachable(let host)): "Racky couldn't reach \(host) to get Python. Check the internet connection and try again."
            case .download(.noSpace(let needed, let available)):
                "Pipelines need \(DiskSpace.text(needed)) of free disk space and this Mac has \(DiskSpace.text(available)). Free up some space and try again."
            case .download(.checksumMismatch), .download(.sizeMismatch):
                "The Python download arrived damaged, so Racky didn't use it. Try again, on another network if it keeps happening."
            case .download(let error): "Racky couldn't download Python: \(error.localizedDescription). Try again."
            case .broken(let detail): "The Python that Racky downloaded doesn't start on this Mac. Try again. (\(detail))"
            }
        }
    }

    private let release: Release
    private let folder: VersionFolder
    private let downloader: AssetDownloader
    private var ready: URL?
    private var working: Task<URL, any Error>?

    /// - Parameter home: `$RACKY_HOME`. `nil` se a versão não serve de nome de pasta.
    public init?(release: Release, home: URL, downloader: AssetDownloader = AssetDownloader(retryDelays: [.seconds(1), .seconds(3)])) {
        guard let folder = VersionFolder(root: home.appendingPathComponent("python", isDirectory: true), version: release.version) else { return nil }
        self.release = release
        self.folder = folder
        self.downloader = downloader
    }

    /// `RACKY_PIPELINES_PYTHON`, só em desenvolvimento e teste (`RACKY_CONTROL_DEV=1`): nada é baixado.
    public static func replacement(in environment: [String: String]) -> URL? {
        guard environment["RACKY_CONTROL_DEV"] == "1", let path = environment["RACKY_PIPELINES_PYTHON"], !path.isEmpty else { return nil }
        return URL(fileURLWithPath: path)
    }

    /// O programa, pronto para rodar. Já instalado: só confere que ele roda, uma vez por vida do app. Chamadas ao mesmo tempo esperam o
    /// mesmo trabalho; cancelar a que começou para o download, e a próxima continua de onde ele parou.
    public func ensure(step: @escaping @Sendable (Step) -> Void) async throws -> URL {
        if let ready, FileManager.default.isExecutableFile(atPath: ready.path) { return ready }
        if let working { return try await working.value }
        let task = Task { try await self.install(step: step) }
        working = task
        defer { working = nil }
        let program = try await withTaskCancellationHandler { try await task.value } onCancel: { task.cancel() }
        ready = program
        return program
    }

    /// Apaga os Pythons de outras versões. Só depois que o serviço disse que está pronto com este.
    public func removeOld() { folder.removeOthers() }

    private static func program(in folder: URL) -> URL { folder.appendingPathComponent("bin/python3") }

    private func install(step: @escaping @Sendable (Step) -> Void) async throws -> URL {
        let program = Self.program(in: folder.current)
        if FileManager.default.isExecutableFile(atPath: program.path), try await complaint(of: program) == nil { return program }
        do {
            let archive = folder.root.appendingPathComponent("\(release.version).tar.gz")
            try requireSpace()
            try await downloader.fetch(AssetSpec(url: release.url, sha256: release.sha256, size: release.size), to: archive) {
                step(.downloading(done: $0, total: $1))
            }
            step(.preparing)
            let draft = try folder.draft()
            defer { try? FileManager.default.removeItem(at: draft) }
            let tar = try await ProcessRunner.run(ProcessRequest(
                executable: URL(fileURLWithPath: "/usr/bin/tar"), arguments: ["-xzf", archive.path, "-C", draft.path], timeout: .seconds(300)))
            guard tar.exitCode == 0 else { throw Failure.broken(detail: Self.said(tar.stderrString.split(separator: "\n").first, tar)) }
            let python = draft.appendingPathComponent("python", isDirectory: true)
            if let complaint = try await complaint(of: Self.program(in: python)) { throw Failure.broken(detail: complaint) }
            try folder.install(python)
            downloader.remove(archive)
            return program
        } catch where DiskSpace.isFull(error) {
            throw Failure.download(.noSpace(needed: spaceNeeded, available: downloader.freeSpace(folder.root) ?? 0))
        } catch let error as AssetDownloadError {
            throw Failure.download(error)
        } catch ProcessRunnerError.cancelled {
            throw CancellationError()
        }
    }

    /// O arquivo baixado e o Python aberto (perto de 3 vezes o arquivo) existem juntos por alguns instantes.
    private var spaceNeeded: Int64 { release.size * 4 }

    private func requireSpace() throws {
        try FileManager.default.createDirectory(at: folder.root, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        if let free = downloader.freeSpace(folder.root), free < spaceNeeded {
            throw AssetDownloadError.noSpace(needed: spaceNeeded, available: free)
        }
    }

    /// Roda o Python uma vez, como o serviço vai rodar, com os módulos em C de que ele depende. `nil` = está bom.
    private func complaint(of program: URL) async throws -> String? {
        var request = ProcessRequest(
            executable: program, arguments: ["-I", "-B", "-c", "import sqlite3, ssl, sys; sys.stdout.write('%d.%d.%d' % sys.version_info[:3])"], timeout: .seconds(60))
        request.inheritsEnvironment = false
        let output: ProcessOutput
        do { output = try await ProcessRunner.run(request) } catch let error as ProcessRunnerError where error != .cancelled { return "\(error)" }
        let version = output.stdoutString.trimmingCharacters(in: .whitespacesAndNewlines)
        if output.exitCode == 0, release.version == version || release.version.hasPrefix(version + "+") { return nil }
        return output.exitCode == 0 ? "it says it is version \(version.prefix(40))" : Self.said(output.stderrString.split(separator: "\n").last, output)
    }

    private static func said(_ line: Substring?, _ output: ProcessOutput) -> String { line.map { String($0.prefix(200)) } ?? "exit code \(output.exitCode)" }
}
