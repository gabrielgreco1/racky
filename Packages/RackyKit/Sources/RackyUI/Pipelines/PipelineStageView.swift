import RackyCore
import RackyDesignSystem
import SwiftUI

/// O canvas: fundo, faixas e fios num desenho só, e uma vista para cada caixa.
struct PipelineStageView<Box: View>: View {
    let canvas: PipelineCanvas
    @ViewBuilder let box: (PipelineBox) -> Box

    var body: some View {
        DS.Color.canvas
            .overlay {
                PipelineBackdrop(
                    stage: canvas.stage, wires: canvas.wires, routes: canvas.routes, scale: canvas.scale, origin: canvas.origin, drawn: canvas.drawn,
                    hotLane: canvas.hand?.lane, isStill: MotionPolicy.shared.reduceMotion)
            }
            .overlay { PipelineMotionLayer(canvas: canvas).allowsHitTesting(false).accessibilityHidden(true) }
            .overlay(alignment: .topLeading) {
                PipelineBoxes(canvas: canvas, box: box)
                    .offset(x: canvas.origin.x, y: canvas.origin.y)
            }
            .clipped()
            .onGeometryChange(for: CGSize.self) { $0.size } action: { canvas.resize($0) }
    }
}

private struct PipelineBoxes<Box: View>: View {
    let canvas: PipelineCanvas
    @ViewBuilder let box: (PipelineBox) -> Box

    var body: some View {
        ZStack(alignment: .topLeading) {
            PipelineLabels(stage: canvas.stage, isHolding: canvas.hand != nil, k: canvas.sharp).allowsHitTesting(false)
            ForEach(canvas.boxes) { one in
                PipelinePlaced(box: one, canvas: canvas) { box(one) }
            }
        }
        .frame(width: canvas.stage.size.width * canvas.sharp, height: canvas.stage.size.height * canvas.sharp, alignment: .topLeading)
        .scaleEffect(canvas.scale / canvas.sharp, anchor: .topLeading)
        .opacity(canvas.room == .zero ? 0 : 1)  // antes de saber o tamanho da área, a escala ainda não é a certa
    }
}

/// Põe uma caixa no lugar dela. Só esta vista olha para a posição: arrastar uma não refaz as outras.
private struct PipelinePlaced<Content: View>: View {
    let box: PipelineBox
    let canvas: PipelineCanvas
    @ViewBuilder let content: Content

    var body: some View {
        let k = canvas.sharp, size = box.node.frame.size
        content.frame(width: size.width * k, height: size.height * k).offset(x: box.origin.x * k, y: box.origin.y * k).zIndex(box.isHeld ? 1 : 0)
    }
}

/// Títulos de grupo e nomes de faixa.
private struct PipelineLabels: View {
    let stage: PipelineCanvas.Stage
    let isHolding: Bool
    let k: CGFloat

    private typealias M = PipelineBoxMetrics

    var body: some View {
        ForEach(stage.lanes) { lane in
            HStack(spacing: M.laneNameGap * k) {
                PipelineMark(lane.mark, size: M.laneLogo * k).foregroundStyle(DS.Color.pipelineSoft)
                VStack(alignment: .leading, spacing: 0) {
                    PipelineLine(lane.title, .laneTitle, k: k)
                    PipelineWrap(PipelineWrap.filled(lane.text, .laneText, width: M.laneTextWidth), .laneText, DS.Color.textSecondary, k: k)
                }
            }
            .padding(.leading, M.laneNameLeading * k)
            .padding(.trailing, M.laneNameTrailing * k)
            .frame(width: M.laneNameWidth * k, height: lane.height * k, alignment: .leading)
            .accessibilityElement(children: .combine)
            .offset(y: lane.y * k)
            if let empty = lane.empty {
                Group {
                    if isHolding, lane.drop != nil {
                        Text("Drop it here", bundle: .module).pipelineFont(.body, k).lineLimit(1)
                    } else {
                        Text(verbatim: empty.text).pipelineFont(.body, k).lineLimit(1)
                    }
                }
                .foregroundStyle(DS.Color.pipelineOff)
                .frame(height: lane.height * k)
                .offset(x: empty.x * k, y: lane.y * k)
            }
        }
        ForEach(Array(stage.titles.enumerated()), id: \.offset) { _, title in
            HStack(spacing: M.titleGap * k) {
                PipelineMark(title.mark, size: M.markGroup * k).foregroundStyle(DS.Color.pipelineSoft)
                PipelineLine(title.text, .smallStrong, k: k)
            }
            .fixedSize()
            .offset(x: title.origin.x * k, y: title.origin.y * k)
        }
    }
}

/// Texto de documento que quebra linha.
struct PipelineWrap: View {
    let text: String
    let font: PipelineFont
    var color: Color = DS.Color.textPrimary
    var k: CGFloat = 1

    init(_ text: String, _ font: PipelineFont, _ color: Color = DS.Color.textPrimary, k: CGFloat = 1) {
        self.text = text
        self.font = font
        self.color = color
        self.k = k
    }

    /// Quebra onde o navegador quebraria: enche cada linha. O texto do sistema junta duas palavras na última ("needs a / real browser").
    static func filled(_ text: String, _ font: PipelineFont, width: CGFloat) -> String {
        let face = [NSAttributedString.Key.font: font.nsFont()]
        return text.split(separator: "\n", omittingEmptySubsequences: false).flatMap { line in
            line.split(separator: " ").reduce(into: [""]) { lines, word in
                let longer = lines[lines.count - 1].isEmpty ? String(word) : lines[lines.count - 1] + " " + word
                if lines[lines.count - 1].isEmpty || (longer as NSString).size(withAttributes: face).width <= width { lines[lines.count - 1] = longer } else { lines.append(String(word)) }
            }
        }
        .joined(separator: "\n")
    }

    var body: some View {
        Text(verbatim: text).foregroundStyle(color).pipelineParagraph(font, k)
    }
}

/// Fundo, pontos, faixas e fios. As caixas andam com animação, e os fios vão junto: os pontos deles é que andam.
private struct PipelineBackdrop: View, Animatable {
    let stage: PipelineCanvas.Stage
    let wires: [PipelineDoc.Wire]
    let routes: [DocPath?]
    let scale: CGFloat
    let origin: CGPoint
    let drawn: CGSize
    let hotLane: String?
    let isStill: Bool
    var animatableData: PipelinePoints

    init(
        stage: PipelineCanvas.Stage, wires: [PipelineDoc.Wire], routes: [DocPath?], scale: CGFloat, origin: CGPoint, drawn: CGSize, hotLane: String?,
        isStill: Bool
    ) {
        self.stage = stage
        self.wires = wires
        self.routes = routes
        self.scale = scale
        self.origin = origin
        self.drawn = drawn
        self.hotLane = hotLane
        self.isStill = isStill
        animatableData = PipelinePoints(routes)
    }

    var body: some View {
        let paths = animatableData.paths(shapedLike: routes)
        Canvas { context, size in
            drawLanes(&context, size)
            if stage.dots { drawDots(&context, size) }
            context.translateBy(x: origin.x, y: origin.y)
            context.scaleBy(x: scale, y: scale)
            for (wire, path) in zip(wires, paths) {
                guard let path else { continue }
                if !wire.flow || isStill { draw(wire, path, &context) }
                if wire.ports { [path.first, path.last].compactMap(\.self).forEach { drawPort($0, &context) } }
            }
            for (wire, path) in zip(wires, paths) where wire.arrow { path.map { drawHead($0, &context) } }
        }
        .accessibilityHidden(true)
        .allowsHitTesting(false)
    }

    private func draw(_ wire: PipelineDoc.Wire, _ path: DocPath, _ context: inout GraphicsContext) {
        let style = StrokeStyle(lineWidth: PipelineWireLook.width(stage.kind), dash: wire.flow ? PipelineWireLook.flowDash : PipelineWireLook.dash(wire.style))
        context.stroke(Path(path.cgPath), with: .color(PipelineWireLook.color(wire.tone)), style: style)
    }

    private func drawPort(_ point: CGPoint, _ context: inout GraphicsContext) {
        let radius: CGFloat = stage.kind == .where ? 3 : 3.5
        let circle = Path(ellipseIn: CGRect(x: point.x - radius, y: point.y - radius, width: radius * 2, height: radius * 2))
        context.fill(circle, with: .color(DS.Color.canvas))
        context.stroke(circle, with: .color(DS.Color.pipelineWireStrong), lineWidth: 1.5)
    }

    /// A ponta olha para onde o caminho termina.
    private func drawHead(_ path: DocPath, _ context: inout GraphicsContext) {
        guard let end = path.last, let before = path.beforeLast else { return }
        var turned = context
        turned.translateBy(x: end.x, y: end.y)
        turned.rotate(by: .radians(atan2(end.y - before.y, end.x - before.x)))
        var head = Path()
        head.move(to: CGPoint(x: -5, y: -4))
        head.addLine(to: .zero)
        head.addLine(to: CGPoint(x: -5, y: 4))
        turned.stroke(head, with: .color(DS.Color.pipelineFaint), style: StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round))
    }

    private func drawLanes(_ context: inout GraphicsContext, _ size: CGSize) {
        for (index, lane) in stage.lanes.enumerated() {
            let row = CGRect(x: 0, y: origin.y + lane.y * scale, width: size.width, height: lane.height * scale)
            let color = lane.id == hotLane ? DS.Color.pipelineInfoBack : index.isMultiple(of: 2) ? DS.Color.canvas : DS.Color.pipelineLane
            context.fill(Path(row), with: .color(color))
            guard index < stage.lanes.count - 1 else { continue }
            context.fill(Path(CGRect(x: 0, y: row.maxY - scale, width: size.width, height: scale)), with: .color(DS.Color.pipelineHover))
        }
    }

    /// Os pontos são da área, não do desenho: não crescem com o zoom.
    private func drawDots(_ context: inout GraphicsContext, _ size: CGSize) {
        let step: CGFloat = 20, radius: CGFloat = 1
        var dots = Path()
        for x in stride(from: step / 2, to: size.width + radius, by: step) {
            for y in stride(from: step / 2, to: size.height + radius, by: step) {
                dots.addEllipse(in: CGRect(x: x - radius, y: y - radius, width: radius * 2, height: radius * 2))
            }
        }
        context.fill(dots, with: .color(stage.kind == .live ? DS.Color.pipelineDotsLive : DS.Color.pipelineDots))
    }
}

/// Traço e cor de um fio.
@MainActor
enum PipelineWireLook {
    static let flowDash: [CGFloat] = [5, 6]

    static func color(_ tone: PipelineDoc.Wire.Tone) -> Color { spec(tone).color }

    static func spec(_ tone: PipelineDoc.Wire.Tone) -> DSRGBA {
        switch tone {
        case .dim: DS.ColorSpec.pipelineWireDim
        case .normal: DS.ColorSpec.pipelineWire
        case .strong: DS.ColorSpec.pipelineWireStrong
        case .live: DS.ColorSpec.textPrimary
        }
    }

    static func width(_ kind: PipelineDoc.Canvas.Kind) -> CGFloat { kind == .live ? 1.6 : 1.8 }

    static func dash(_ style: PipelineDoc.Wire.Style) -> [CGFloat] {
        switch style {
        case .solid: []
        case .dots: [1.6, 2.4]
        case .dash: [3, 5]
        }
    }
}

extension DocPath {
    fileprivate var points: [CGPoint] {
        steps.flatMap { step in
            switch step {
            case .move(let a), .line(let a): [a]
            case .quad(let a, let b): [a, b]
            case .curve(let a, let b, let c): [a, b, c]
            }
        }
    }
    var first: CGPoint? { points.first }
    var last: CGPoint? { points.last }
    fileprivate var beforeLast: CGPoint? { points.dropLast().last }

    /// O mesmo caminho com outros pontos, na mesma ordem.
    fileprivate func with(_ points: ArraySlice<Double>) -> DocPath {
        var rest = points
        func next() -> CGPoint { CGPoint(x: rest.removeFirst(), y: rest.removeFirst()) }
        return DocPath(steps.map { step in
            switch step {
            case .move: .move(next())
            case .line: .line(next())
            case .quad: .quad(next(), to: next())
            case .curve: .curve(next(), next(), to: next())
            }
        })
    }
}

/// Os pontos de todos os fios em fila, para o SwiftUI andar de um desenho ao outro.
nonisolated struct PipelinePoints: VectorArithmetic {
    var values: [Double]

    init(values: [Double] = []) { self.values = values }

    static let zero = Self()

    static func + (a: Self, b: Self) -> Self { joined(a, b, +) }
    static func - (a: Self, b: Self) -> Self { joined(a, b, -) }

    /// Fio que entrou ou saiu: não há o que andar, vale o lado que tem pontos.
    private static func joined(_ a: Self, _ b: Self, _ sum: (Double, Double) -> Double) -> Self {
        guard a.values.count == b.values.count else { return a.values.isEmpty ? b : a }
        return Self(values: zip(a.values, b.values).map(sum))
    }

    mutating func scale(by factor: Double) { for index in values.indices { values[index] *= factor } }
    var magnitudeSquared: Double { values.reduce(0) { $0 + $1 * $1 } }
}

extension PipelinePoints {
    fileprivate init(_ routes: [DocPath?]) {
        self.init(values: routes.flatMap { $0?.points ?? [] }.flatMap { [Double($0.x), Double($0.y)] })
    }

    /// No meio de uma troca de fios a conta de pontos não bate: vale o desenho de chegada.
    fileprivate func paths(shapedLike routes: [DocPath?]) -> [DocPath?] {
        let counts = routes.map { ($0?.points.count ?? 0) * 2 }
        guard values.count == counts.reduce(0, +) else { return routes }
        var at = 0
        return zip(routes, counts).map { route, count in
            defer { at += count }
            return route?.with(values[at..<at + count])
        }
    }
}
