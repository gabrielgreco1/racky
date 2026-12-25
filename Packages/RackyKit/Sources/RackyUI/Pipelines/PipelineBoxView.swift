import RackyCore
import RackyDesignSystem
import SwiftUI

private typealias M = PipelineBoxMetrics

/// O desenho de uma caixa. Não decide posição, texto nem número: tudo vem do `Node`. `k` é a escala do canvas: cada medida e cada letra é
/// feita no tamanho final, porque uma camada ampliada borra o texto.
struct PipelineBoxFace: View {
    let node: PipelineDoc.Node
    let kind: PipelineDoc.Canvas.Kind
    let k: CGFloat
    var isSelected = false
    var isHeld = false
    var isHovered = false

    var body: some View {
        switch node.shape {
        case .tile: PipelineTile(node: node, k: k, isSelected: isSelected, isHovered: isHovered)
        case .more: PipelineTileFrame(ring: DS.Color.accent, k: k, isHovered: isHovered) { PipelineLine(node.title, .tileMore, k: k) }
        case .ghost: ghost
        case .card, .service: card
        }
    }

    private var ghost: some View {
        HStack(spacing: M.ghostGap * k) {
            PipelineIcon(node.action?.icon ?? .plus, size: M.badgeIcon * k)
            PipelineLine(node.title, .bodyMedium, DS.Color.pipelineSoft, k: k)
        }
        .foregroundStyle(DS.Color.pipelineSoft)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(isHovered ? DS.Color.sidebarSelected : .clear, in: shape)
        .overlay { shape.strokeBorder(DS.Color.pipelineWire, style: StrokeStyle(lineWidth: M.border * k, dash: M.dash.map { $0 * k })) }
    }

    private var shape: RoundedRectangle { RoundedRectangle(cornerRadius: M.radius * k, style: .circular) }
    private var look: PipelineStateLook { PipelineStateLook(node.state) }

    private var card: some View {
        content  // o que não cabe passa do pé para baixo, sem esticar a caixa
            .frame(minWidth: .zero, maxWidth: .infinity, minHeight: .zero, maxHeight: .infinity, alignment: alignment)
            .background {
                if isHeld {
                    shape.fill(DS.Color.overlaySolid).shadow(color: DS.Color.pipelineShadow, radius: M.shadowBlur * k, y: M.shadowDrop * k)
                } else {
                    shape.fill(DS.Color.overlaySolid)
                }
            }
            .overlay { border }
            .overlay { PipelineHalo(isOn: isSelected, radius: M.radius, k: k) }
    }

    @ViewBuilder private var border: some View {
        if isHeld { shape.strokeBorder(DS.Color.locate, lineWidth: M.border * k) }
        else if kind == .where, node.state == .new {
            shape.strokeBorder(DS.Color.pipelineDraft, style: StrokeStyle(lineWidth: M.border * k, dash: M.dash.map { $0 * k }))
        } else { shape.strokeBorder(look.border, lineWidth: M.border * k) }
    }

    private var alignment: Alignment {
        kind == .where || (kind == .live && node.shape == .card && node.body.isEmpty && node.foot == nil) ? .leading : .topLeading
    }

    @ViewBuilder private var content: some View {
        if node.shape == .service { service } else if kind == .where { place } else { step }
    }

    /// Em `steps` e ao vivo: a primeira linha, o miolo e o pé encostado embaixo.
    private var step: some View {
        let live = kind == .live, hasCount = node.body.contains { if case .count = $0 { true } else { false } }
        let gap = live ? (hasCount ? M.liveCountGap : M.liveGap) : M.stepGap
        return VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: gap * k) {
                HStack(spacing: (live ? M.liveFirstGap : M.stepFirstGap) * k) {
                    PipelineBadge(mark: node.mark, k: k)
                    words(node.title, node.text, live: live, tone: node.textTone, mono: node.mono)
                    if !live || node.state != .ok { PipelineDot(state: node.state, kind: kind, k: k) }
                }
                ForEach(Array(node.body.enumerated()), id: \.offset) { PipelineBlockView(block: $0.element, fixing: node.state == .fixing, k: k) }
            }
            if let foot = node.foot {
                Spacer(minLength: gap * k)
                PipelineLine(foot.text, .small, footColor(foot), k: k)
            }
        }
        .padding(.horizontal, ((live ? M.livePaddingH : M.stepPadding) + M.border) * k)
        .padding(.vertical, ((live ? M.livePaddingV : M.stepPadding) + M.border) * k)
    }

    /// O tom do pé só vale quando diz algo; o neutro é a cor do estado.
    private func footColor(_ foot: DocBadge) -> Color { foot.tone == .neutral ? look.foot : PipelineTone(foot.tone).soft }

    /// Uma linha só. O ponto vem antes da segunda, e só no que a pessoa pode arrastar.
    private var place: some View {
        HStack(spacing: (node.drag ? M.whereDragGap : M.whereGap) * k) {
            PipelineBadge(mark: node.mark, k: k)
            VStack(alignment: .leading, spacing: 0) {
                PipelineLine(node.title, .bodyStrong, k: k)
                HStack(spacing: M.whereDotGap * k) {
                    if node.drag { PipelineDot(state: node.state, kind: kind, k: k) }
                    if let text = node.text { PipelineLine(text, .small, DS.Color.textSecondary, k: k) }
                    ForEach(Array(node.body.enumerated()), id: \.offset) { PipelineBlockView(block: $0.element, fixing: false, k: k) }
                }
            }
        }
        .padding(.horizontal, ((node.drag ? M.whereDragPadding : M.wherePadding) + M.border) * k)
    }

    private var service: some View {
        VStack(alignment: .leading, spacing: M.serviceGap * k) {
            ForEach(Array(node.rows.enumerated()), id: \.offset) { _, row in
                HStack(spacing: M.liveFirstGap * k) {
                    PipelineBadge(mark: row.mark, k: k, whole: true)
                    words(row.title, row.text, live: true, tone: row.tone, mono: false)
                }
            }
        }
        .padding(.horizontal, (M.livePaddingH + M.border) * k)
        .padding(.vertical, (M.livePaddingV + M.border) * k)
        .overlay(alignment: .topLeading) {
            if node.rows.count > 1 {
                Rectangle().fill(DS.Color.pipelineWire).frame(width: M.linkWidth * k, height: M.linkHeight * k)
                    .offset(x: (M.linkX + M.border) * k, y: (M.linkY + M.border) * k)
            }
        }
    }

    private func words(_ title: String, _ text: String?, live: Bool, tone: DocTone, mono: Bool) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            PipelineLine(title, live ? .liveTitle : .bodyStrong, k: k)
            if let text, !text.isEmpty {
                PipelineLine(text, live ? .liveText : mono ? .stepMono : .stepText, PipelineTone(tone).soft, k: k)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// O quadrado de um app: um anel fino em volta do logo. O nome fica embaixo, por fora da caixa.
private struct PipelineTile: View {
    let node: PipelineDoc.Node
    let k: CGFloat
    let isSelected: Bool
    let isHovered: Bool
    @Environment(\.pipelineLogoScale) private var logoScale

    var body: some View {
        PipelineTileFrame(ring: ring, progress: isMaking ? node.progress ?? 1 : nil, k: k, isHovered: isHovered) {
            PipelineMark(node.mark, size: (node.frame.width * M.tileLogo).rounded() * k)
                .clipShape(RoundedRectangle(cornerRadius: M.tileLogoRadius * k, style: .circular))
                .foregroundStyle(DS.Color.pipelineSoft)
                .scaleEffect(logoScale)
                .grayscale(node.state == .building ? 1 - done : node.state == .idle ? 1 : 0)
                .opacity(node.state == .building ? M.tileBuildingFloor + done * M.tileBuildingRise : node.state == .idle ? M.tileIdle : 1)
        }
        .overlay { PipelineHalo(isOn: isSelected, radius: M.tileRadius, isTile: true, k: k) }
        .overlay(alignment: .topTrailing) { stamp.offset(x: M.stampOut * k, y: -M.stampOut * k) }
        .overlay(alignment: .bottom) {
            if let label = node.label {
                PipelineLine(label, .tileLabel, DS.Color.pipelineSecond, k: k).fixedSize()
                    .offset(y: (M.tileLabelGap + PipelineFont.tileLabel.line) * k)
            }
        }
    }

    private var done: Double { node.progress ?? 1 }
    private var isMaking: Bool { node.state == .building || node.state == .fixing }

    private var ring: Color { isSelected && node.state == .ok ? DS.Color.pipelineOff : PipelineStateLook(node.state).border }

    @ViewBuilder private var stamp: some View {
        if isMaking, let by = node.by {
            PipelineMark(.logo(by.rawValue), size: M.stampLogo * k).frame(width: M.stamp * k, height: M.stamp * k)
                .background(DS.Color.canvas, in: Circle())
                .background { Circle().fill(DS.Color.pipelineWire).padding(-M.border * k) }
        } else if node.state == .needsYou {
            Text(verbatim: "!").pipelineFont(.smallStrong, k).foregroundStyle(DS.Color.pipelineInfoInk)
                .frame(width: M.stamp * k, height: M.stamp * k).background(DS.Color.locate, in: Circle())
        }
    }
}

private struct PipelineTileFrame<Content: View>: View {
    let ring: Color
    var progress: Double?
    let k: CGFloat
    let isHovered: Bool
    @ViewBuilder let content: Content

    var body: some View {
        content
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(isHovered ? DS.Color.pipelineHover : DS.Color.pipelineTile, in: RoundedRectangle(cornerRadius: M.tileInnerRadius * k, style: .circular))
            .padding(M.tileBorder * k)
            .background(edge, in: RoundedRectangle(cornerRadius: M.tileRadius * k, style: .circular))
    }

    /// O anel de quem está sendo feito enche a partir do meio de cima.
    private var edge: AnyShapeStyle {
        guard let progress else { return AnyShapeStyle(ring) }
        let stops = [
            Gradient.Stop(color: ring, location: 0), .init(color: ring, location: progress),
            .init(color: DS.Color.pipelineTrack, location: progress), .init(color: DS.Color.pipelineTrack, location: 1),
        ]
        return AnyShapeStyle(AngularGradient(gradient: Gradient(stops: stops), center: .center, startAngle: .degrees(-90), endAngle: .degrees(270)))
    }
}

/// A caixa escolhida: um anel claro por fora.
private struct PipelineHalo: View {
    let isOn: Bool
    let radius: CGFloat
    var isTile = false
    let k: CGFloat

    var body: some View {
        if isOn {
            RoundedRectangle(cornerRadius: (radius + M.halo) * k, style: .circular)
                .strokeBorder(isTile ? DS.Color.pipelineHaloTile : DS.Color.pipelineHalo, lineWidth: M.halo * k).padding(-M.halo * k)
        }
    }
}

/// O ponto do estado.
struct PipelineDot: View {
    let state: DocState
    let kind: PipelineDoc.Canvas.Kind
    var k: CGFloat = 1

    var body: some View {
        switch PipelineStateLook(state).dot {
        case .filled(let color):
            let size = (kind == .where ? M.dotWhere : M.dot) * k
            Circle().fill(color).frame(width: size, height: size)
        case .ring:
            let size = (kind == .where ? M.dotWhere : M.dotRing) * k
            Circle().strokeBorder(DS.Color.pipelineWireStrong, lineWidth: M.dotRingLine * k).frame(width: size, height: size)
        case .wheel(let color, let rest):
            let size = (kind == .where ? M.wheelWhere : M.wheel) * k
            PipelineWheel(color: color, rest: rest, line: M.wheelLine * k).frame(width: size, height: size)
        }
    }
}
