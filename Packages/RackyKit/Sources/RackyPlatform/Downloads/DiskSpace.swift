import Foundation

public enum DiskSpace {
    /// Espaço livre no volume de uma pasta que existe (`nil`: não deu para saber). A conta "importante" inclui o que o macOS libera
    /// sozinho, mas volta 0 em volume que não a calcula (disco externo, rede): aí vale a conta simples.
    public static func free(at folder: URL) -> Int64? {
        let keys: Set<URLResourceKey> = [.volumeAvailableCapacityForImportantUsageKey, .volumeAvailableCapacityKey]
        guard let values = try? folder.resourceValues(forKeys: keys) else { return nil }
        if let important = values.volumeAvailableCapacityForImportantUsage, important > 0 { return important }
        return values.volumeAvailableCapacity.map(Int64.init)
    }

    /// `91.9 MB` (decimal, como o Finder mostra; o app só fala inglês).
    public static func text(_ bytes: Int64) -> String {
        bytes.formatted(.byteCount(style: .file, spellsOutZero: false).locale(Locale(identifier: "en_US")))
    }

    /// O erro é "disco cheio"? (Cocoa 640, `ENOSPC`, ou o texto do `tar` e de outras ferramentas.)
    public static func isFull(_ error: any Error) -> Bool {
        if case AssetDownloadError.noSpace = error { return true }
        let ns = error as NSError
        if ns.domain == NSCocoaErrorDomain, ns.code == NSFileWriteOutOfSpaceError { return true }
        if ns.domain == NSPOSIXErrorDomain, ns.code == Int(ENOSPC) { return true }
        if let underlying = ns.userInfo[NSUnderlyingErrorKey] as? NSError, isFull(underlying) { return true }
        let text = "\(error)".lowercased()
        return text.contains("no space left") || text.contains("out of space")
    }
}
