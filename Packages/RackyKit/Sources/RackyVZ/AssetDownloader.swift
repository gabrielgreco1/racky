import Foundation
import RackyPlatform

/// O download em si mora em `RackyPlatform/Downloads/AssetDownloader.swift`; aqui, só a tradução do manifesto das VMs.
extension AssetDownloader {
    func fetch(_ spec: VZAssetSpec, to destination: URL, progress: @escaping Progress) async throws {
        try await fetch(spec.file, to: destination, progress: progress)
    }

    func isValid(_ destination: URL, spec: VZAssetSpec) -> Bool { isValid(destination, spec: spec.file) }
}

private extension VZAssetSpec {
    var file: AssetSpec { AssetSpec(url: url, sha256: sha256, size: size) }
}
