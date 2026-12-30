import CryptoKit
import Foundation
import Synchronization
import Testing
@testable import RackyPlatform

/// O que faltava ao downloader antes de servir também ao Python dos pipelines. O resto (retomada, quedas, prazo sem bytes) está em
/// `VZTests/AssetDownloaderTests`, que o usa pelo manifesto das VMs.
@Suite(.tags(.integration), .timeLimit(.minutes(1))) struct AssetDownloaderTests {
    private let data = Data((0..<800_000).map { UInt8(truncatingIfNeeded: $0 &* 31 &+ 7) })
    private let folder = FileManager.default.temporaryDirectory.appendingPathComponent("rk-dl-\(UUID().uuidString)", isDirectory: true)
    private var file: URL { folder.appendingPathComponent("file.bin") }
    private var part: URL { folder.appendingPathComponent("file.bin.part") }
    /// Sem novas tentativas: o que falha, falha já.
    private let downloader = AssetDownloader(retryDelays: [])

    private func spec(_ url: URL) -> AssetSpec {
        AssetSpec(url: url.absoluteString, sha256: SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined(), size: Int64(data.count))
    }

    private func serving<T>(_ answer: LocalServer.Answer, _ body: (LocalServer, URL) async throws -> T) async throws -> T {
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let server = try LocalServer(answer)
        defer { server.stop(); try? FileManager.default.removeItem(at: folder) }
        return try await body(server, try await server.start())
    }

    @Test func cancelledInTheMiddleTheNextCallGoesOnFromThere() async throws {
        try await serving(.init(body: data, holdAfter: 300_000)) { server, url in
            let (progress, report) = AsyncStream.makeStream(of: Int64.self)
            let fetching = Task { [spec = spec(url)] in try await downloader.fetch(spec, to: file) { done, _ in report.yield(done) } }
            for await done in progress where done == 300_000 { break }
            fetching.cancel()
            await #expect(throws: CancellationError.self) { try await fetching.value }
            #expect(!FileManager.default.fileExists(atPath: file.path), "half a file is never put in place")

            server.set(.init(body: data))
            try await downloader.fetch(spec(url), to: file) { _, _ in }
            #expect(try Data(contentsOf: file) == data)
            #expect(server.ranges == ["", "bytes=300000-"])
        }
    }

    @Test func aPartialOfAnotherFileIsThrownAwayAndTheSameCallStartsClean() async throws {
        try await serving(.init(body: data)) { server, url in
            try Data(repeating: 9, count: 100_000).write(to: part)
            try await downloader.fetch(spec(url), to: file) { _, _ in }
            #expect(try Data(contentsOf: file) == data)
            #expect(server.ranges == ["bytes=100000-", ""])
        }
    }

    @Test func aFileWithTheRightSizeAndOtherContentIsNeverUsed() async throws {
        var other = data
        other[400_000] ^= 1
        try await serving(.init(body: other)) { server, url in
            try data.prefix(100_000).write(to: part)
            await #expect(throws: AssetDownloadError.self) { try await downloader.fetch(spec(url), to: file) { _, _ in } }
            #expect(try FileManager.default.contentsOfDirectory(atPath: folder.path).isEmpty)
            #expect(server.ranges.count == 2, "resumed, then once from the start, then gives up")
        }
    }

    @Test func theLoginPageOfAWiFiDoesNotRuinWhatWasDownloaded() async throws {
        try await serving(.init(body: Data("<html>Room number?</html>".utf8), ignoresRange: true)) { server, url in
            try data.prefix(500_000).write(to: part)
            await #expect(throws: AssetDownloadError.sizeMismatch(expected: 800_000, actual: 25)) {
                try await downloader.fetch(spec(url), to: file) { _, _ in }
            }
            server.set(.init(body: data))
            try await downloader.fetch(spec(url), to: file) { _, _ in }
            #expect(try Data(contentsOf: file) == data)
            #expect(server.ranges == ["bytes=500000-", "bytes=500000-"])
        }
    }

    @Test func withoutInternetItSaysWhoItCouldNotReach() async throws {
        let url = try await serving(.init()) { _, url in url }  // o servidor já parou: ninguém atende nesta porta
        defer { try? FileManager.default.removeItem(at: folder) }
        await #expect(throws: AssetDownloadError.unreachable(host: "127.0.0.1")) { try await downloader.fetch(spec(url), to: file) { _, _ in } }
    }

    @Test func whatDoesNotFitIsRefusedBeforeDownloading() async throws {
        try await serving(.init(body: data)) { server, url in
            try data.prefix(300_000).write(to: part)
            let full = AssetDownloader(retryDelays: [], freeSpace: { _ in 499_999 })
            await #expect(throws: AssetDownloadError.noSpace(needed: 500_000, available: 499_999)) {
                try await full.fetch(spec(url), to: file) { _, _ in }
            }
            #expect(server.ranges.isEmpty)
            try await AssetDownloader(retryDelays: [], freeSpace: { _ in 500_000 }).fetch(spec(url), to: file) { _, _ in }
            #expect(try Data(contentsOf: file) == data, "only what is missing has to fit")
        }
    }
}
