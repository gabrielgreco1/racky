import AppKit
import SnapshotTesting

/// As referências PNG (`__Snapshots__`) foram gravadas num Mac com tela Retina (2x) e macOS 26. Outra máquina renderiza diferente:
/// o runner do GitHub tem tela 1x (a imagem sai com metade dos pixels), outro perfil de cor e, no macos-15, os controles do sistema
/// de outra versão. Lá a comparação de pixels falharia inteira sem dizer nada da UI. Nessas máquinas a view continua sendo montada,
/// medida e desenhada (crash, layout e asserts pegam igual); só a comparação com o PNG fica de fora.
enum PixelSnapshot {
    static let referenceOSMajor = 26
    static let referenceScale: CGFloat = 2

    /// `RACKY_PIXEL_SNAPSHOTS=1` força a comparação; `=0` a desliga.
    @MainActor static var comparable: Bool {
        let env = ProcessInfo.processInfo.environment
        if env["RACKY_RECORD_SNAPSHOTS"] == "1" || env["RACKY_PIXEL_SNAPSHOTS"] == "1" { return true }
        if env["RACKY_PIXEL_SNAPSHOTS"] == "0" { return false }
        return ProcessInfo.processInfo.operatingSystemVersion.majorVersion == referenceOSMajor
            && NSScreen.main?.backingScaleFactor == referenceScale
    }
}

/// `assertSnapshot` de imagem que só compara pixels na máquina onde as referências valem (`PixelSnapshot.comparable`).
@MainActor
func assertPixelSnapshot(
    of view: @autoclosure () -> NSView, as strategy: Snapshotting<NSView, NSImage>, named name: String, testName: String,
    fileID: StaticString = #fileID, file: StaticString = #filePath, line: UInt = #line, column: UInt = #column
) {
    let view = view()
    guard PixelSnapshot.comparable else {
        view.layoutSubtreeIfNeeded()
        if let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) { view.cacheDisplay(in: view.bounds, to: rep) }
        return
    }
    assertSnapshot(of: view, as: strategy, named: name, fileID: fileID, file: file, testName: testName, line: line, column: column)
}
