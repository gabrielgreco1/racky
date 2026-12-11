import Foundation
import Testing

@testable import RackyVZ

/// Antes do primeiro download o app confere se o runtime cabe no disco e, se não cabe, diz quanto precisa (em vez de um erro cru do
/// sistema no meio do preparo).
@Suite struct VZAssetStoreTests {
    private func manifest(root: URL) -> VZManifest {
        func spec(_ name: String, _ size: Int64) -> VZAssetSpec {
            VZAssetSpec(url: root.appendingPathComponent("missing-\(name)").absoluteString, sha256: String(repeating: "a", count: 64), size: size)
        }
        return VZManifest(version: "test", kernel: spec("kernel", 20_000_000), vminit: spec("vminit", 30_000_000), computer: spec("computer", 450_000_000))
    }

    @Test func aFullDiskIsRefusedBeforeAnyDownloadWithThePlainAmountNeeded() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("vz-store-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let manifest = manifest(root: root)
        let needed = try #require(VZAssetStore.diskSpaceNeeded(for: manifest))
        #expect(needed == 3_000_000_000, "downloads + extracted copy + image store + unpacked rootfs, all on disk at once")
        let store = VZAssetStore(paths: VZPaths(appDataRoot: root), freeSpace: { _ in 1_200_000_000 })
        await #expect(throws: VZAssetError.notEnoughDiskSpace(needed: needed, available: 1_200_000_000)) {
            _ = try await store.ensureReady(manifest: manifest) { _ in }
        }
        // Nada foi baixado nem criado além das pastas vazias.
        let assets = (try? FileManager.default.contentsOfDirectory(atPath: VZPaths(appDataRoot: root).assets.path)) ?? []
        #expect(assets.isEmpty)
        let text = try #require(VZAssetError.notEnoughDiskSpace(needed: needed, available: 1_200_000_000).errorDescription)
        #expect(text == "not enough free disk space. Installing it needs about 3.0 GB free and this Mac has 1.2 GB. Free up some space, then reserve the computer again.")
    }

    @Test func enoughSpaceGoesOnToTheDownload() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("vz-store-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let store = VZAssetStore(paths: VZPaths(appDataRoot: root), freeSpace: { _ in 50_000_000_000 })
        // Os arquivos do manifesto não existem: o preparo passa da conferência de espaço e falha no primeiro download.
        await #expect(throws: AssetDownloadError.self) { _ = try await store.ensureReady(manifest: manifest(root: root)) { _ in } }
    }

    @Test func outOfSpaceErrorsAreRecognisedWhateverLayerRaisedThem() {
        #expect(VZAssetStore.isOutOfSpace(CocoaError(.fileWriteOutOfSpace)))
        #expect(VZAssetStore.isOutOfSpace(POSIXError(.ENOSPC)))
        #expect(VZAssetStore.isOutOfSpace(VZAssetError.importFailed("tar: x: Write failed: No space left on device")))
        #expect(!VZAssetStore.isOutOfSpace(AssetDownloadError.http(500, "u")))
        #expect(VZAssetError.notEnoughDiskSpace(needed: 0, available: 300_000_000).errorDescription?.hasPrefix("the disk filled up while installing it (0.3 GB free now).") == true)
    }
}
