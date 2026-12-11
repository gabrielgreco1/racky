import AppKit
import Testing
@testable import RackyUI

/// Backlog 3: o resto de linha do trackpad vira deslocamento em pixels; linhas inteiras ficam com o SwiftTerm.
struct SmoothScrollTests {
    @Test func partialLinesBecomeAPixelOffsetAndWholeLinesGoToTheTerminal() {
        var s = SmoothScrollState()
        #expect(s.feed(delta: 7, cellHeight: 17) == 0)
        #expect(s.offset(atTop: false, atBottom: false) == 7)
        #expect(s.feed(delta: 12, cellHeight: 17) == 1, "passou de uma linha: o SwiftTerm rola uma")
        #expect(s.offset(atTop: false, atBottom: false) == 2)
        #expect(s.feed(delta: -40, cellHeight: 17) == -2)
        #expect(s.offset(atTop: false, atBottom: false) == -4)
    }

    @Test func noOffsetAgainstTheEdges() {
        var s = SmoothScrollState()
        _ = s.feed(delta: 5, cellHeight: 17)
        #expect(s.offset(atTop: true, atBottom: false) == 0, "no topo do histórico não há linha acima")
        s.reset()
        _ = s.feed(delta: -5, cellHeight: 17)
        #expect(s.offset(atTop: false, atBottom: true) == 0, "no fim não há linha abaixo")
        #expect(s.offset(atTop: true, atBottom: false) == -5)
    }
}

/// O monitor de scroll liso só vale para o terminal que de fato recebe o evento: overlays, menus e páginas são views da mesma janela.
@MainActor
@Suite(.serialized, .offscreenAppKit) struct SmoothScrollTargetTests {
    @Test func scrollBelongsToTheTerminalOnlyWhenTheEventReachesIt() {
        let window = OffscreenAppKit.makeWindow(size: NSSize(width: 400, height: 300))
        defer { window.close() }
        let content = NSView(frame: NSRect(x: 0, y: 0, width: 400, height: 300))
        window.contentView = content
        let surface = TerminalSurfaceView()
        surface.frame = content.bounds
        content.addSubview(surface)
        let middle = NSPoint(x: 200, y: 150), corner = NSPoint(x: 20, y: 20)
        #expect(surface.receivesScroll(atWindowPoint: middle))

        // Um overlay por cima do meio do terminal: o scroll ali é do overlay; fora dele continua do terminal.
        let cover = NSView(frame: NSRect(x: 100, y: 100, width: 200, height: 100))
        content.addSubview(cover)
        #expect(!surface.receivesScroll(atWindowPoint: middle))
        #expect(surface.receivesScroll(atWindowPoint: corner))
        cover.removeFromSuperview()

        // Terminal escondido (Settings aberto, outra tab) não reage a scroll nenhum.
        surface.isHidden = true
        #expect(!surface.receivesScroll(atWindowPoint: middle))
        surface.isHidden = false
        #expect(!surface.receivesScroll(atWindowPoint: NSPoint(x: 900, y: 900)), "fora dos limites")
    }
}
