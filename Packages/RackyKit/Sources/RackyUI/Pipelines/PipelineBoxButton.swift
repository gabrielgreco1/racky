import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

/// Uma caixa que se clica e se arrasta. Lê só o modelo dela.
struct PipelineBoxButton: View {
    let box: PipelineBox
    let canvas: PipelineCanvas
    let name: String
    /// O mouse escolheu uma caixa: as setas passam a sair dela.
    let touched: () -> Void
    @State private var isHovered = false
    @State private var start: CGPoint?
    @Environment(\.actionRegistry) private var registry

    var body: some View {
        let node = box.face
        ActionButton(action.0, id: .pipelinesNode(box.id), argument: action.1, tooltip: isCut ? node.title : nil) {
            PipelineBoxFace(node: node, kind: canvas.stage.kind, k: canvas.sharp, isSelected: box.isSelected, isHeld: box.isHeld, isHovered: isHovered)
                .modifier(PipelineLit(count: box.lit, isTile: node.shape == .tile, k: canvas.sharp))
                .overlay { PipelineCursor(canvas: canvas, box: box) }
                .allowsHitTesting(node.shape.lightsUp)  // vale o retângulo de baixo: procurar o mouse em cada letra custava caro a cada movimento
                .contentShape(Rectangle())
        }
        .buttonStyle(PipelineBoxStyle())
        .focusable(false)  // o canvas inteiro é uma parada só do Tab; dentro dele andam as setas
        .simultaneousGesture(TapGesture().onEnded { touched() })
        .modifier(PipelineDragging(isOn: node.drag, gesture: drag))
        .onHover { isHovered = $0 && node.shape.lightsUp }
        .pointerStyle(node.drag ? (box.isHeld ? .grabActive : .grabIdle) : nil)
        .accessibilityLabel(Text(verbatim: node.name))
        .accessibilityValue(Text(verbatim: PipelineSpoken.value(node, in: canvas.stage.lanes)))
        .accessibilityAddTraits(box.isSelected ? .isSelected : [])
    }

    /// Um título que não cabe aparece inteiro com o mouse em cima.
    private var isCut: Bool {
        let node = box.node
        guard node.shape == .card, !node.title.isEmpty else { return false }
        let room = node.frame.width - 78
        return (node.title as NSString).size(withAttributes: [.font: PipelineFont.bodyStrong.nsFont()]).width > room
    }

    private var action: (ActionID, ActionArgument) {
        let node = box.node
        if let action = node.action { return (.pipelinesDo, PipelineCommand(action, on: .pipeline(name)).argument) }
        if node.shape == .service {  // a peça da nuvem se explica na vista de onde cada passo roda
            let go = DocAction(id: "ui.select", label: node.title, args: ["view": .text("where"), "node": .text(node.id)])
            return (.pipelinesDo, PipelineCommand(go, on: .pipeline(name)).argument)
        }
        return (.pipelinesSelect, .select("\(name)|\(node.id)"))
    }

    private var drag: some Gesture {
        DragGesture(minimumDistance: 5, coordinateSpace: .global)
            .onChanged { move in
                let from = start ?? box.origin
                if start == nil { start = from }
                canvas.drag(box.id, from: from, by: move.translation)
            }
            .onEnded { _ in
                start = nil
                guard let drop = canvas.drop() else { return }
                Task {
                    switch drop {
                    case .moved(let node, let to): await registry?.performFromUI(.pipelinesMove, .set("\(name)|\(node)|\(Int(to.x))|\(Int(to.y))"))
                    case .placed(let node, let lane): await registry?.performFromUI(.pipelinesPlace, .set("\(name)|\(node)|\(lane)"))
                    }
                }
            }
    }
}

extension PipelineDoc.Node.Shape {
    /// Clareia com o mouse em cima. As outras não mudam: redesenhar uma caixa cheia a cada passagem do mouse só gastaria.
    var lightsUp: Bool { self == .tile || self == .more || self == .ghost }
}

private struct PipelineDragging<G: Gesture>: ViewModifier {
    let isOn: Bool
    let gesture: G

    func body(content: Content) -> some View { content.highPriorityGesture(gesture, isEnabled: isOn) }
}

private struct PipelineBoxStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View { configuration.label }
}

/// O anel azul de quem anda com o teclado.
private struct PipelineCursor: View {
    let canvas: PipelineCanvas
    let box: PipelineBox

    var body: some View {
        if canvas.showsCursor, canvas.cursor == box.id {
            Color.clear.pipelineFocusRing(true, radius: (box.node.shape == .tile || box.node.shape == .more ? PipelineBoxMetrics.tileRadius : PipelineBoxMetrics.radius) * canvas.sharp)
        }
    }
}

extension EnvironmentValues {
    /// O salto do logo de um app quando um evento sai dele.
    @Entry var pipelineLogoScale: CGFloat = 1
}

/// Um evento passou por esta caixa: ela clareia e volta, e o logo de um app dá um salto. Com "reduzir movimento", só clareia.
private struct PipelineLit: ViewModifier {
    let count: Int
    let isTile: Bool
    let k: CGFloat
    @State private var glow = 0.0
    @State private var size: CGFloat = 1

    func body(content: Content) -> some View {
        let radius = (isTile ? PipelineBoxMetrics.tileRadius : PipelineBoxMetrics.radius) * k, shape = RoundedRectangle(cornerRadius: radius, style: .circular)
        content
            .environment(\.pipelineLogoScale, size)
            .overlay {
                if glow > 0 {
                    shape.fill(DS.Color.pipelineLit).overlay { shape.strokeBorder(DS.Color.textSecondary, lineWidth: PipelineBoxMetrics.border * k) }
                        .opacity(glow).allowsHitTesting(false)
                }
            }
            .onChange(of: count) {
                if isTile, !MotionPolicy.shared.reduceMotion {
                    withAnimation(.timingCurve(0.2, 0.8, 0.2, 1, duration: 0.21)) { size = 1.3 } completion: {
                        withAnimation(.timingCurve(0.2, 0.8, 0.2, 1, duration: 0.39)) { size = 1 }
                    }
                } else {
                    glow = 1
                    withAnimation(.easeOut(duration: 0.8)) { glow = 0 }
                }
            }
    }
}
