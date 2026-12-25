import Foundation
import Synchronization
import Testing
@testable import RackyPlatform

/// O Python fixado, com um arquivo pequeno num servidor local: o `python3` de dentro é um script que diz a versão.
@Suite(.tags(.integration), .timeLimit(.minutes(1))) struct PinnedPythonTests {
    private let home = FileManager.default.temporaryDirectory.appendingPathComponent("rk-python-\(UUID().uuidString)", isDirectory: true)
    private var root: URL { home.appendingPathComponent("python", isDirectory: true) }

    /// Um `.tar.gz` com o formato do python-build-standalone (`python/bin/python3` é um atalho para `python3.13`).
    private func archive(_ script: String = "echo 3.13.18") async throws -> Data {
        let work = home.appendingPathComponent("archive-\(UUID().uuidString)", isDirectory: true), bin = work.appendingPathComponent("python/bin", isDirectory: true)
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        let program = bin.appendingPathComponent("python3.13")
        try Data("#!/bin/sh\n\(script)\n".utf8).write(to: program)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: program.path)
        try FileManager.default.createSymbolicLink(atPath: bin.appendingPathComponent("python3").path, withDestinationPath: "python3.13")
        let file = work.appendingPathComponent("python.tar.gz")
        let tar = try await ProcessRunner.run(ProcessRequest(executable: URL(fileURLWithPath: "/usr/bin/tar"), arguments: ["-czf", file.path, "-C", work.path, "python"]))
        #expect(tar.exitCode == 0)
        return try Data(contentsOf: file)
    }

    private func python(_ data: Data, _ url: URL, version: String = "3.13.18+20261215", freeSpace: @escaping @Sendable (URL) -> Int64? = DiskSpace.free) throws -> PinnedPython {
        let file = home.appendingPathComponent("sum")
        try data.write(to: file)
        let release = PinnedPython.Release(version: version, url: url.absoluteString, sha256: try AssetDownloader.sha256(of: file), size: Int64(data.count))
        return try #require(PinnedPython(release: release, home: home, downloader: AssetDownloader(retryDelays: [], freeSpace: freeSpace)))
    }

    private func serving(_ data: Data, _ body: (LocalServer, URL) async throws -> Void) async throws {
        let server = try LocalServer(.init(body: data))
        defer { server.stop(); try? FileManager.default.removeItem(at: home) }
        try await body(server, try await server.start())
    }

    private var installed: [String] { ((try? FileManager.default.contentsOfDirectory(atPath: root.path)) ?? []).sorted() }

    @Test func theFirstTimeItIsDownloadedCheckedAndPutInItsFolder() async throws {
        let data = try await archive()
        try await serving(data) { server, url in
            let steps = Mutex<[PinnedPython.Step]>([])
            let program = try await python(data, url).ensure { step in steps.withLock { $0.append(step) } }
            #expect(program.path == root.appendingPathComponent("3.13.18+20261215/bin/python3").path)
            #expect(try await ProcessRunner.run(ProcessRequest(executable: program, arguments: [])).stdoutString == "3.13.18\n")
            #expect(installed == ["3.13.18+20261215"], "neither the archive nor the draft stays behind")
            let size = Int64(data.count)
            #expect(steps.withLock { $0 }.suffix(2) == [.downloading(done: size, total: size), .preparing])

            // O app abre de novo, sem internet: usa o que está lá.
            server.stop()
            #expect(try await python(data, url).ensure { _ in Issue.record("nothing to download") } == program)
            #expect(server.ranges.count == 1)
        }
    }

    @Test func askingTwiceAtOnceDownloadsOnce() async throws {
        let data = try await archive()
        try await serving(data) { server, url in
            let python = try python(data, url)
            async let first = python.ensure { _ in }
            async let second = python.ensure { _ in }
            #expect(try await first == second)
            #expect(server.ranges.count == 1)
        }
    }

    @Test func aPythonThatDoesNotStartIsNeverInstalled() async throws {
        let data = try await archive("echo 'dyld: Library not loaded' >&2; exit 1")
        try await serving(data) { _, url in
            await #expect(throws: PinnedPython.Failure.broken(detail: "dyld: Library not loaded")) { try await python(data, url).ensure { _ in } }
            #expect(!FileManager.default.fileExists(atPath: root.appendingPathComponent("3.13.18+20261215").path))
        }
        let other = try await archive("echo 3.9.6")
        try await serving(other) { _, url in
            await #expect(throws: PinnedPython.Failure.broken(detail: "it says it is version 3.9.6")) { try await python(other, url).ensure { _ in } }
        }
    }

    /// Um limpador de disco levou metade do Python: a próxima abertura conserta sozinha.
    @Test func aDamagedPythonIsInstalledAgain() async throws {
        let data = try await archive()
        try await serving(data) { server, url in
            let program = try await python(data, url).ensure { _ in }
            try Data("#!/bin/sh\nexit 1\n".utf8).write(to: program.resolvingSymlinksInPath())
            #expect(try await python(data, url).ensure { _ in } == program)
            #expect(try await ProcessRunner.run(ProcessRequest(executable: program, arguments: [])).exitCode == 0)
            #expect(server.ranges.count == 2 && installed == ["3.13.18+20261215"])
        }
    }

    @Test func theOldVersionStaysUntilTheServiceIsReadyWithTheNewOne() async throws {
        let data = try await archive()
        try await serving(data) { _, url in
            for name in ["3.13.1+20250101/bin", ".new-crashed", "notes"] {
                try FileManager.default.createDirectory(at: root.appendingPathComponent(name), withIntermediateDirectories: true)
            }
            let python = try python(data, url)
            _ = try await python.ensure { _ in }
            #expect(installed == ["3.13.1+20250101", "3.13.18+20261215", "notes"], "what a crash left is cleaned; the version in use is not")
            await python.removeOld()
            #expect(installed == ["3.13.18+20261215", "notes"], "a folder that is not a version is not ours")
        }
    }

    @Test func aFullDiskAndNoInternetAreSaidInPlainWords() async throws {
        let data = try await archive()
        try await serving(data) { server, url in
            let needed = Int64(data.count) * 4
            await #expect(throws: PinnedPython.Failure.download(.noSpace(needed: needed, available: 10))) {
                try await python(data, url, freeSpace: { _ in 10 }).ensure { _ in }
            }
            #expect(server.ranges.isEmpty)
            server.stop()
            await #expect(throws: PinnedPython.Failure.download(.unreachable(host: "127.0.0.1"))) { try await python(data, url).ensure { _ in } }
        }
        #expect(PinnedPython.Failure.download(.noSpace(needed: 91_947_496, available: 40_000_000)).errorDescription
            == "Pipelines need 91.9 MB of free disk space and this Mac has 40 MB. Free up some space and try again.")
        #expect(PinnedPython.Failure.download(.unreachable(host: "github.com")).errorDescription
            == "Racky couldn't reach github.com to get Python. Check the internet connection and try again.")
    }

    @Test func cancellingStopsTheDownloadAndTheNextTimeItGoesOn() async throws {
        let data = try await archive("# \(UUID())\necho 3.13.18")
        try await serving(data) { server, url in
            server.set(.init(body: data, holdAfter: 100))
            let python = try python(data, url)
            let (arrived, report) = AsyncStream.makeStream(of: Int64.self)
            let asking = Task { try await python.ensure { if case .downloading(let done, _) = $0 { report.yield(done) } } }
            for await done in arrived where done == 100 { break }
            asking.cancel()
            await #expect(throws: CancellationError.self) { try await asking.value }
            server.set(.init(body: data))
            _ = try await python.ensure { _ in }
            #expect(server.ranges == ["", "bytes=100-"])
        }
    }

    @Test func anotherPythonIsOnlyForDevelopment() {
        #expect(PinnedPython.replacement(in: ["RACKY_PIPELINES_PYTHON": "/opt/python3"]) == nil)
        #expect(PinnedPython.replacement(in: ["RACKY_PIPELINES_PYTHON": "", "RACKY_CONTROL_DEV": "1"]) == nil)
        #expect(PinnedPython.replacement(in: ["RACKY_PIPELINES_PYTHON": "/opt/python3", "RACKY_CONTROL_DEV": "1"])?.path == "/opt/python3")
    }

    @Test func theReleaseInTheRepositoryIsTheOneForAppleSilicon() throws {
        let repository = (0..<6).reduce(URL(fileURLWithPath: #filePath)) { url, _ in url.deletingLastPathComponent() }
        let release = try PinnedPython.Release.read(in: repository.appendingPathComponent("runtime/pipelines"))
        let parts = release.version.split(separator: "+")
        #expect(parts.count == 2 && release.url == "https://github.com/astral-sh/python-build-standalone/releases/download/\(parts[1])/cpython-\(parts[0])%2B\(parts[1])-aarch64-apple-darwin-install_only_stripped.tar.gz")
        #expect(release.sha256.wholeMatch(of: /[0-9a-f]{64}/) != nil && release.size > 10_000_000)
        #expect(PinnedPython(release: release, home: home) != nil)
    }
}
