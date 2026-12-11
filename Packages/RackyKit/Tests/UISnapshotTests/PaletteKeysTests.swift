import RackyDesignSystem
import RackyProtocol
import AppKit
import Foundation
import SwiftUI
import Testing

@testable import RackyUI

/// Teclas da palette (03 §8): ↑↓ levam a lista junto com o destaque, e ⌘↵ faz o que o rodapé diz (`New Session`).
@MainActor
@Suite("Palette - teclas", .serialized, .offscreenAppKit)
struct PaletteKeysTests {
    private func scrollView(in view: NSView) -> NSScrollView? {
        if let scroll = view as? NSScrollView { return scroll }
        for child in view.subviews {
            if let found = scrollView(in: child) { return found }
        }
        return nil
    }

    private func settle(_ condition: @MainActor () -> Bool) async {
        var waited = 0
        while !condition(), waited < 200 {
            try? await Task.sleep(for: .milliseconds(10))
            waited += 1
        }
    }

    /// Bug real: com mais linhas do que cabem, ↓ levava o destaque para fora da área visível e o ↵ abria uma linha que ninguém via.
    @Test func arrowKeysKeepTheHighlightedRowOnScreen() async throws {
        let model = PaletteModel()
        model.source = { _, _ in
            (0 ..< 60).map { PaletteRow(group: "Sessions", kind: "session", itemID: "s\($0)", title: "Session \($0)", context: nil, symbol: "square.stack") }
        }
        model.refresh()
        let flags = SliceFlags(current: .slice4, restricted: false)
        let registry = ActionRegistry(flags: flags, surface: WindowAutomation(store: UIElementStore(), flags: flags, fixture: nil, automationEnabled: false))
        try registry.register(.paletteOpenRow) { _ in "opened" }
        let host = NSHostingView(rootView: PaletteView(model: model).environment(\.actionRegistry, registry).frame(width: 720, height: 400))
        let window = OffscreenAppKit.makeWindow(size: NSSize(width: 720, height: 400))
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        await settle { scrollView(in: host) != nil }
        let scroll = try #require(scrollView(in: host), "a lista da palette é um NSScrollView")
        #expect(scroll.documentVisibleRect.minY == 0)

        for _ in 0 ..< 40 { model.move(1) }
        #expect(model.highlighted == "session.s40")
        await settle { scroll.documentVisibleRect.minY > 0 }
        let visible = scroll.documentVisibleRect
        // Linha 40: o título do grupo ocupa a primeira faixa, então ela começa em 41 × 32.
        let row = CGRect(x: 0, y: CGFloat(41) * PaletteMetrics.rowHeight, width: 1, height: PaletteMetrics.rowHeight)
        #expect(visible.minY <= row.minY + 0.5 && visible.maxY >= row.maxY - 0.5, "a linha destacada está na área visível: \(visible) contém \(row)")

        for _ in 0 ..< 40 { model.move(-1) }
        #expect(model.highlighted == "session.s0")
        await settle { scroll.documentVisibleRect.minY == 0 }
        #expect(scroll.documentVisibleRect.minY == 0, "de volta ao topo, com o título do grupo à vista")
        window.contentView = nil
    }

    /// Bug real: o rodapé diz `⌘↵ New Session`, mas ⌘↵ abria a linha destacada (a ação nem existia).
    @Test func commandReturnOpensTheComposerWithTheTypedTextAsThePrompt() async throws {
        let root = URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true).appendingPathComponent("ab-palette-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: root.appendingPathComponent("home"), withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = AppEnvironment(environment: ["RACKY_HOME": root.appendingPathComponent("home").path])
        let registry = env.registry
        #expect(registry.availability(of: .paletteNewSessionWithText) == .disabled(reason: "Open the palette first."))

        _ = try await registry.perform(.paletteOpen, .press)
        env.palette.model.query = "  fix the login bug "
        env.palette.model.queryChanged()
        let sent = try await registry.perform(.paletteNewSessionWithText, .press)
        #expect(sent.message == "fix the login bug")
        #expect(env.overlays.live.map(\.spec.name) == ["composer"], "a palette fecha e o composer abre")
        #expect(env.composer?.model?.draft.prompt == "fix the login bug")
        _ = try await registry.perform(.composerDiscard, .press)
        if !env.overlays.live.isEmpty { env.overlays.dismiss(.action) }

        // Sem texto: New Session mesmo assim ("sempre disponível"), com o prompt vazio.
        _ = try await registry.perform(.paletteOpen, .press)
        #expect(env.palette.isOpen && env.palette.model.query.isEmpty)
        _ = try await registry.perform(.paletteNewSessionWithText, .press)
        #expect(env.overlays.live.map(\.spec.name) == ["composer"])
        #expect(env.composer?.model?.draft.prompt.isEmpty == true)
    }
}
