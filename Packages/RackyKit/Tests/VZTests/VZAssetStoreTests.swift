import CryptoKit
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

    // MARK: Imagens antigas no ImageStore

    /// Um ImageStore de mentira (o mesmo formato em disco da apple/containerization): `state.json` com referência -> descritor do índice
    /// e os blobs em `content/blobs/sha256/<hex>` (índice, manifesto, config e uma camada por imagem).
    private struct FakeImageStore {
        let root: URL
        var blobs: URL { root.appendingPathComponent("content/blobs/sha256", isDirectory: true) }
        var stateFile: URL { root.appendingPathComponent("state.json") }

        init(_ root: URL) throws {
            self.root = root
            try FileManager.default.createDirectory(at: root.appendingPathComponent("content/blobs/sha256"), withIntermediateDirectories: true)
        }

        @discardableResult
        func blob(_ data: Data) throws -> (digest: String, hex: String, size: Int) {
            let hex = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
            try data.write(to: blobs.appendingPathComponent(hex))
            return ("sha256:\(hex)", hex, data.count)
        }

        private func json(_ object: [String: Any]) throws -> Data { try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]) }

        /// Grava os quatro blobs de uma imagem e a registra em `state.json`. Devolve os nomes dos arquivos de blob.
        func addImage(reference: String, seed: String, register: Bool = true) throws -> [String] {
            let layer = try blob(Data("layer of \(seed)".utf8))
            let config = try blob(try json(["architecture": "arm64", "os": "linux", "seed": seed]))
            let manifest = try blob(try json([
                "schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "config": ["mediaType": "application/vnd.oci.image.config.v1+json", "digest": config.digest, "size": config.size],
                "layers": [["mediaType": "application/vnd.oci.image.layer.v1.tar+gzip", "digest": layer.digest, "size": layer.size]],
            ]))
            let index = try blob(try json([
                "schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
                "manifests": [[
                    "mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": manifest.digest, "size": manifest.size,
                    "platform": ["architecture": "arm64", "os": "linux"],
                ]],
            ]))
            if register {
                var state = references()
                state[reference] = ["mediaType": "application/vnd.oci.image.index.v1+json", "digest": index.digest, "size": index.size]
                try json(state).write(to: stateFile)
            }
            return [layer.hex, config.hex, manifest.hex, index.hex]
        }

        func references() -> [String: Any] {
            guard let data = try? Data(contentsOf: stateFile) else { return [:] }
            return ((try? JSONSerialization.jsonObject(with: data)) as? [String: Any]) ?? [:]
        }

        func blobNames() -> Set<String> { Set((try? FileManager.default.contentsOfDirectory(atPath: blobs.path)) ?? []) }
    }

    private func ready(reference: String) -> VZReadyAssets {
        VZReadyAssets(
            manifestVersion: "2", kernelSHA: "k", vminitSHA: "v", computerSHA: "c", kernelPath: "/k", initfsPath: "/i", imageReference: reference,
            imageDigest: "sha256:x", templatePath: "/t")
    }

    /// Depois de uma atualização do runtime o ImageStore guardava a imagem antiga do computador, a do vminit e os blobs de uma tag
    /// regravada: ~0,5 GB a cada versão, para sempre. Fica só a imagem atual, inteira.
    @Test func imagesOfOlderRuntimesAndOrphanedBlobsLeaveTheStore() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("vz-store-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let paths = VZPaths(appDataRoot: root)
        let fake = try FakeImageStore(paths.store)
        let old = try fake.addImage(reference: "racky-computer:1", seed: "old computer")
        let vminit = try fake.addImage(reference: "vminit:1", seed: "old vminit")
        let orphan = try fake.addImage(reference: "racky-computer:2", seed: "overwritten tag", register: false)
        let current = try fake.addImage(reference: "racky-computer:2", seed: "current computer")
        #expect(fake.blobNames().count == 16)

        let store = VZAssetStore(paths: paths)
        let freed = await store.removeOldImages(keeping: ready(reference: "racky-computer:2"), registry: VZRegistry(url: paths.registryFile))
        #expect(freed > 0)
        #expect(Set(fake.references().keys) == ["racky-computer:2"])
        #expect(fake.blobNames() == Set(current), "every blob of the current image stays; nothing else does")
        for name in old + vminit + orphan { #expect(!fake.blobNames().contains(name)) }
        // De novo, sem nada a tirar: nada muda.
        #expect(await store.removeOldImages(keeping: ready(reference: "racky-computer:2"), registry: VZRegistry(url: paths.registryFile)) == 0)
        #expect(fake.blobNames() == Set(current))
    }

    /// Outra instância do app com um computador de pé pode ter subido da imagem antiga (e sobe os próximos dela): nada sai enquanto
    /// houver uma VM registrada por um processo vivo. Quando ela acaba, a limpeza seguinte tira.
    @Test func nothingIsRemovedWhileAComputerOfALiveProcessIsRegistered() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("vz-store-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let paths = VZPaths(appDataRoot: root)
        let fake = try FakeImageStore(paths.store)
        _ = try fake.addImage(reference: "racky-computer:1", seed: "old computer")
        let current = try fake.addImage(reference: "racky-computer:2", seed: "current computer")
        let registry = VZRegistry(url: paths.registryFile)
        try await registry.add(VZRegistryEntry(vmID: "vm-1", computerID: "c-1", name: "box", owner: "other", hostPID: 4242))
        let store = VZAssetStore(paths: paths)

        #expect(await store.removeOldImages(keeping: ready(reference: "racky-computer:2"), registry: registry, isAlive: { $0 == 4242 }) == 0)
        #expect(Set(fake.references().keys) == ["racky-computer:1", "racky-computer:2"] && fake.blobNames().count == 8)

        // O processo dono morreu (ou a VM saiu do registro): agora sai.
        #expect(await store.removeOldImages(keeping: ready(reference: "racky-computer:2"), registry: registry, isAlive: { _ in false }) > 0)
        #expect(Set(fake.references().keys) == ["racky-computer:2"] && fake.blobNames() == Set(current))
    }

    /// Sem a imagem atual no ImageStore não dá para saber o que é antigo: nada é apagado.
    @Test func nothingIsRemovedWhenTheCurrentImageIsNotInTheStore() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("vz-store-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let paths = VZPaths(appDataRoot: root)
        let fake = try FakeImageStore(paths.store)
        _ = try fake.addImage(reference: "racky-computer:1", seed: "old computer")
        let store = VZAssetStore(paths: paths)
        #expect(await store.removeOldImages(keeping: ready(reference: "racky-computer:2"), registry: VZRegistry(url: paths.registryFile)) == 0)
        #expect(Set(fake.references().keys) == ["racky-computer:1"] && fake.blobNames().count == 4)
    }

    @Test func outOfSpaceErrorsAreRecognisedWhateverLayerRaisedThem() {
        #expect(VZAssetStore.isOutOfSpace(CocoaError(.fileWriteOutOfSpace)))
        #expect(VZAssetStore.isOutOfSpace(POSIXError(.ENOSPC)))
        #expect(VZAssetStore.isOutOfSpace(VZAssetError.importFailed("tar: x: Write failed: No space left on device")))
        #expect(!VZAssetStore.isOutOfSpace(AssetDownloadError.http(500, "u")))
        #expect(VZAssetError.notEnoughDiskSpace(needed: 0, available: 300_000_000).errorDescription?.hasPrefix("the disk filled up while installing it (0.3 GB free now).") == true)
    }
}
