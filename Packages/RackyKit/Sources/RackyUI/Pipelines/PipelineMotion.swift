import RackyCore
import RackyDesignSystem
import AppKit
import QuartzCore
import SwiftUI

// O que se move sozinho no canvas: o traço de quem está rodando, a roda e o risco de um evento. Tudo é animação do Core Animation: quem anda é o
// servidor de janelas, e o app não gasta nada enquanto isso. Uma tela parada não tem animação nenhuma.

/// A roda de "está acontecendo".
struct PipelineWheel: View {
    let color: Color
    let rest: Color
    let line: CGFloat

    var body: some View {
        if MotionPolicy.shared.reduceMotion {
            ZStack {
                Circle().inset(by: line / 2).stroke(color, lineWidth: line)
                Circle().inset(by: line / 2).trim(from: 0.625, to: 0.875).stroke(rest, lineWidth: line)
            }
        } else {
            Turning(color: NSColor(color).cgColor, rest: NSColor(rest).cgColor, line: line)
        }
    }

    private struct Turning: NSViewRepresentable {
        let color: CGColor
        let rest: CGColor
        let line: CGFloat

        func makeNSView(context: Context) -> PipelineWheelView { PipelineWheelView() }
        func updateNSView(_ view: PipelineWheelView, context: Context) { view.paint(color: color, rest: rest, line: line) }
    }
}

@MainActor
final class PipelineWheelView: NSView {
    private let wheel = CALayer()
    private let ring = CAShapeLayer()
    private let top = CAShapeLayer()
    private var line: CGFloat = 2

    init() {
        super.init(frame: .zero)
        wantsLayer = true
        layer?.addSublayer(wheel)
        [ring, top].forEach { $0.fillColor = nil; wheel.addSublayer($0) }
    }

    @available(*, unavailable) required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }  // required init?(coder:) não usado

    func paint(color: CGColor, rest: CGColor, line: CGFloat) {
        ring.strokeColor = color
        top.strokeColor = rest
        self.line = line
        [ring, top].forEach { $0.lineWidth = line }
        needsLayout = true
    }

    override func layout() {
        super.layout()
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        wheel.frame = bounds
        [ring, top].forEach { $0.frame = bounds; $0.contentsScale = window?.backingScaleFactor ?? 2 }
        let radius = min(bounds.width, bounds.height) / 2 - line / 2, middle = CGPoint(x: bounds.midX, y: bounds.midY)
        ring.path = CGPath(ellipseIn: CGRect(x: middle.x - radius, y: middle.y - radius, width: radius * 2, height: radius * 2), transform: nil)
        let quarter = CGMutablePath()
        quarter.addArc(center: middle, radius: radius, startAngle: .pi / 4, endAngle: .pi * 3 / 4, clockwise: false)
        top.path = quarter
        CATransaction.commit()
        turn()
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        turn()  // o AppKit tira as animações de quem sai da janela
    }

    private func turn() {
        guard window != nil, wheel.animation(forKey: "turn") == nil else { return }
        let turn = CABasicAnimation(keyPath: "transform.rotation.z")
        turn.fromValue = 0
        turn.toValue = -2 * Double.pi
        turn.duration = 0.9
        turn.repeatCount = .infinity
        wheel.add(turn, forKey: "turn")
    }
}

struct PipelineMotionLayer: NSViewRepresentable {
    let canvas: PipelineCanvas

    func makeNSView(context: Context) -> PipelineMotionView {
        let view = PipelineMotionView()
        canvas.motion = view
        return view
    }

    func updateNSView(_ view: PipelineMotionView, context: Context) {
        if canvas.motion !== view { canvas.motion = view }
        let flowing = MotionPolicy.shared.reduceMotion ? [] : zip(canvas.wires, canvas.routes).filter { $0.0.flow }
        view.show(
            flowing.compactMap { wire, route in
                route.map { PipelineMotionView.Flow(id: wire.id, path: $0, color: PipelineWireLook.spec(wire.tone).nsColor.cgColor) }
            },
            width: PipelineWireLook.width(canvas.stage.kind), scale: canvas.scale, origin: canvas.origin)
    }
}

@MainActor
final class PipelineMotionView: NSView {
    struct Flow: Equatable {
        var id: String
        var path: DocPath
        var color: CGColor
    }

    /// Mora no tamanho do documento; a escala e a rolagem são dela.
    private let drawing = CALayer()
    private var flows: [String: (layer: CAShapeLayer, flow: Flow)] = [:]
    private var scale: CGFloat = 1

    init() {
        super.init(frame: .zero)
        wantsLayer = true
        drawing.anchorPoint = .zero
        layer?.addSublayer(drawing)
    }

    @available(*, unavailable) required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }  // required init?(coder:) não usado

    override var isFlipped: Bool { true }
    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    func show(_ shown: [Flow], width: CGFloat, scale: CGFloat, origin: CGPoint) {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        defer { CATransaction.commit() }
        self.scale = scale
        drawing.position = origin
        drawing.transform = CATransform3DMakeScale(scale, scale, 1)
        let ids = Set(shown.map(\.id))
        for (id, old) in flows where !ids.contains(id) {
            old.layer.removeFromSuperlayer()
            flows[id] = nil
        }
        for flow in shown {
            let layer = flows[flow.id]?.layer ?? line(width: width)
            layer.contentsScale = sharpness
            if flows[flow.id]?.flow != flow {
                layer.path = flow.path.cgPath
                layer.strokeColor = flow.color
            }
            if flows[flow.id] == nil {
                layer.lineDashPattern = PipelineWireLook.flowDash.map { NSNumber(value: Double($0)) }
                drawing.addSublayer(layer)
            }
            flows[flow.id] = (layer, flow)
        }
        keepFlowing()
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        keepFlowing()
    }

    private var sharpness: CGFloat { (window?.backingScaleFactor ?? 2) * max(1, scale) }

    private func line(width: CGFloat) -> CAShapeLayer {
        let layer = CAShapeLayer()
        layer.fillColor = nil
        layer.lineWidth = width
        return layer
    }

    private func keepFlowing() {
        guard window != nil else { return }
        for (layer, _) in flows.values where layer.animation(forKey: "flow") == nil {
            let move = CABasicAnimation(keyPath: "lineDashPhase")
            move.fromValue = 0
            move.toValue = -PipelineWireLook.flowDash.reduce(0, +)
            move.duration = 0.5
            move.repeatCount = .infinity
            layer.add(move, forKey: "flow")
        }
    }

    static func color(_ text: String) -> CGColor { NSColor(DS.Color.fromDocument(text)).cgColor }

    var isSeen: Bool { window?.occlusionState.contains(.visible) ?? false }

    /// Um risco curto que corre o caminho uma vez e some.
    func travel(_ path: DocPath, color: CGColor, milliseconds: Double) {
        guard !MotionPolicy.shared.reduceMotion else { return }  // a caixa só acende
        let shape = path.cgPath, length = shape.pipelineLength
        guard length > 0 else { return }
        let dash = line(width: 3.2), run = 15.0, ahead = length * 0.08
        dash.contentsScale = sharpness
        dash.path = shape
        dash.strokeColor = color
        dash.lineCap = .round
        dash.lineDashPattern = [NSNumber(value: run), NSNumber(value: length * 3)]
        dash.opacity = 0
        drawing.addSublayer(dash)
        let move = CABasicAnimation(keyPath: "lineDashPhase")
        move.fromValue = ahead
        move.toValue = -length
        let glow = CAKeyframeAnimation(keyPath: "opacity")
        glow.values = [0, 1, 1, 0]
        glow.keyTimes = [0, 0.12, 0.86, 1]
        let both = CAAnimationGroup()
        both.animations = [move, glow]
        both.duration = milliseconds / 1000
        CATransaction.begin()
        CATransaction.setCompletionBlock { MainActor.assumeIsolated { dash.removeFromSuperlayer() } }
        dash.add(both, forKey: "travel")
        CATransaction.commit()
    }

    var travelling: Int { (drawing.sublayers?.count ?? 0) - flows.count }
}

extension CGPath {
    /// O comprimento do caminho, medido em pedaços retos. As contas são curtas e de um tipo só: numa expressão única, o Xcode 26.3 desiste.
    fileprivate var pipelineLength: Double {
        var length: CGFloat = 0, here = CGPoint.zero
        func to(_ next: CGPoint) { length += hypot(next.x - here.x, next.y - here.y); here = next }
        /// O ponto entre dois, a `t` do primeiro.
        func between(_ a: CGPoint, _ b: CGPoint, _ t: CGFloat) -> CGPoint { CGPoint(x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t) }
        func bend(_ a: CGPoint, _ b: CGPoint, _ c: CGPoint, _ t: CGFloat) -> CGPoint { between(between(a, b, t), between(b, c, t), t) }
        applyWithBlock { element in
            let points = element.pointee.points, start = here, parts = 16
            switch element.pointee.type {
            case .moveToPoint: here = points[0]
            case .addLineToPoint: to(points[0])
            case .addQuadCurveToPoint:
                let c = points[0], end = points[1]
                for i in 1...parts { to(bend(start, c, end, CGFloat(i) / CGFloat(parts))) }
            case .addCurveToPoint:
                let a = points[0], b = points[1], end = points[2]
                for i in 1...parts {
                    let t = CGFloat(i) / CGFloat(parts)
                    to(between(bend(start, a, b, t), bend(a, b, end, t), t))
                }
            default: break
            }
        }
        return Double(length)
    }
}
