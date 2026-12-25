import AppKit
import RackyDesignSystem
import SwiftUI

/// A página de um pipeline na janela. O SwiftUI não entrega o gesto de rolar nem o de aproximar com o ponto do mouse, então eles entram por aqui e
/// valem só em cima do desenho; no resto da página cada lista rola a sua.
final class PipelinePageHost: ChromeHostingView {
    var canvas: () -> PipelineCanvas? = { nil }

    override func scrollWheel(with event: NSEvent) {
        guard let (canvas, point) = target(event) else { return super.scrollWheel(with: event) }
        let fine = event.hasPreciseScrollingDeltas, step: CGFloat = fine ? 1 : 10
        if event.modifierFlags.contains(.command) {
            canvas.zoom(by: exp(event.scrollingDeltaY * step / 200), around: point)
        } else if !canvas.scroll(by: CGSize(width: event.scrollingDeltaX * step, height: event.scrollingDeltaY * step)) {
            super.scrollWheel(with: event)
        }
    }

    override func magnify(with event: NSEvent) {
        guard let (canvas, point) = target(event) else { return super.magnify(with: event) }
        canvas.zoom(by: 1 + event.magnification, around: point)
    }

    /// Dois toques com dois dedos: aproxima ali, ou volta a mostrar tudo.
    override func smartMagnify(with event: NSEvent) {
        guard let (canvas, point) = target(event) else { return super.smartMagnify(with: event) }
        if canvas.isZoomed { canvas.fitWhole() } else { canvas.zoom(by: 1.6, around: point) }
    }

    /// O desenho e o ponto dele embaixo do mouse; nil = o gesto é de outra parte da página.
    func target(_ event: NSEvent) -> (PipelineCanvas, CGPoint)? {
        guard !inputBlocked(), let canvas = canvas(), let content = window?.contentView else { return nil }
        let point = CGPoint(x: event.locationInWindow.x, y: content.bounds.height - event.locationInWindow.y)
        guard canvas.place.contains(point) else { return nil }
        return (canvas, CGPoint(x: point.x - canvas.place.minX, y: point.y - canvas.place.minY))
    }
}

/// A barra de cima das imagens: os botões da janela moram nela, e a página começa embaixo.
struct PipelineFrame<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        VStack(spacing: 0) {
            DS.Color.panel.frame(height: DS.Layout.titlebarHeight).overlay(alignment: .bottom) { PipelineRule() }
            content
        }
        .ignoresSafeArea()
    }
}
