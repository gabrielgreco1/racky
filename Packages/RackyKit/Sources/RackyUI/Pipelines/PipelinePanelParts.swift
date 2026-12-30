import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

/// Medidas do painel de baixo e das folhas, tiradas das imagens e da página web.
enum PipelinePanelMetrics {
    static let tabsPadding: CGFloat = 12
    static let tabGap: CGFloat = 4
    static let tabGapLive: CGFloat = 3
    static let tab: CGFloat = 30
    static let tabPadding: CGFloat = 12
    static let tabPaddingLive: CGFloat = 11
    static let tabsPaddingV: CGFloat = 6
    static let subject: CGFloat = 20
    static let captionTrailing: CGFloat = 4
    static let paddingV: CGFloat = 11
    static let paddingVPlan: CGFloat = 12
    static let paddingH: CGFloat = 16

    static let boxRadius: CGFloat = 10
    static let boxHeadV: CGFloat = 5
    static let boxHeadH: CGFloat = 12
    static let fileMark: CGFloat = 14
    static let file: CGFloat = 26
    static let filePadding: CGFloat = 9
    static let fileRadius: CGFloat = 7
    static let filesPaddingV: CGFloat = 4
    static let filesPaddingH: CGFloat = 5
    static let filesGap: CGFloat = 3
    static let gutter: CGFloat = 42
    static let codeLeading: CGFloat = 56
    static let logGap: CGFloat = 12
    static let older: CGFloat = 28
    static let olderGap: CGFloat = 24
    static let olderBelow: CGFloat = 10
    static let markSmall: CGFloat = 16
    static let sign: CGFloat = 15
    static let signWeight: CGFloat = 2.4
    static let ring: CGFloat = 13
    static let ringLine: CGFloat = 1.5
    static let warningV: CGFloat = 7
    static let warningH: CGFloat = 11

    static let arrivesGap: CGFloat = 9
    static let way: CGFloat = 24
    static let wayLine: CGFloat = 5
    static let sidesGap: CGFloat = 12
    static let sent: CGFloat = 111
    static let fieldsShare: CGFloat = 0.295
    static let fieldPadding: CGFloat = 8
    static let fieldPaddingV: CGFloat = 5
    static let fieldLast: CGFloat = 3

    static let feedV: CGFloat = 5
    static let feedH: CGFloat = 10
    static let feedRow: CGFloat = 28
    static let feedWhen: CGFloat = 64
    static let feedMost: CGFloat = 220

    static let dataGap: CGFloat = 24
    static let dataGapV: CGFloat = 14
    static let dataPadding: CGFloat = 9
    /// Uma coluna com menos que isto já não diz nada; com mais que o outro empurra as vizinhas para longe.
    static let dataLeast: CGFloat = 72
    static let dataMost: CGFloat = 260
    static let dataHead: CGFloat = 33
    static let dataRow: CGFloat = 35
    static let dataRowLive: CGFloat = 28
    static let origin: CGFloat = 180
    static let originGap: CGFloat = 9
    static let originMarkGap: CGFloat = 7
    static let originMark: CGFloat = 15

    static let who: CGFloat = 92
    static let whoGap: CGFloat = 7

    static let testedGap: CGFloat = 20
    static let testedGapV: CGFloat = 4
    static let fixGap: CGFloat = 10
    static let diffV: CGFloat = 5
    static let planGap: CGFloat = 22
    static let optionGap: CGFloat = 9
    static let option: CGFloat = 32
    static let optionPadding: CGFloat = 10
    static let optionText: CGFloat = 5
    static let radio: CGFloat = 12
    static let radioOn: CGFloat = 4
    static let planV: CGFloat = 6

    static let settingsWidth: CGFloat = 860
    static let settingsGap: CGFloat = 18
    static let field: CGFloat = 34
    static let fieldColumn: CGFloat = 250
    static let several: CGFloat = 28
    static let `switch`: CGFloat = 36
    static let switchHeight: CGFloat = 22
    static let knob: CGFloat = 16
    static let knobIn: CGFloat = 3
    static let textWidth: CGFloat = 460
    static let emptyMark: CGFloat = 44
    static let emptyRadius: CGFloat = 9
    static let emptyButton: CGFloat = 34
    static let track: CGFloat = 3
    static let still = 0.4
}

extension PipelineFont {
    static let code = Self(size: 12, line: 20, mono: true)
    static let codeLive = Self(size: 12, line: 19, mono: true)
    static let sent = Self(size: 11.5, line: 16.5, mono: true)
    static let request = Self(size: 12, line: 18, mono: true)
    static let note = Self(size: 12, line: 17)
    static let noteMedium = Self(size: 12, line: 17, weight: 500)
    static let noteMono = Self(size: 12, line: 17, mono: true)
    static let fieldMono = Self(size: 11, line: 17, mono: true)
    static let fieldText = Self(size: 11.5, line: 17)
    static let wayTitle = Self(size: 12, line: 15, weight: 600)
    static let wayText = Self(size: 11, line: 14)
    static let smallMono = Self(size: 12, line: 16, mono: true)
    static let cell = Self(size: 12, line: 18)
    static let cellMedium = Self(size: 12, line: 18, weight: 500)
    static let cellMono = Self(size: 12, line: 18, mono: true)
    static let emptyTitle = Self(size: 15, line: 21, weight: 600)
}

private typealias P = PipelinePanelMetrics

/// Um botão sem moldura: cinza com o mouse em cima, ou aceso. Abas, arquivos, opções de uma lista.
struct PipelineQuietStyle: ButtonStyle {
    var isOn = false
    var radius: CGFloat = PipelineMetrics.buttonRadius
    /// A cor de aceso.
    var lit = DS.Color.accent
    var line: Color?
    var lineOn: Color?

    func makeBody(configuration: Configuration) -> some View { Look(style: self, configuration: configuration) }

    private struct Look: View {
        let style: PipelineQuietStyle
        let configuration: Configuration
        @State private var isHovered = false
        @Environment(\.isFocused) private var isFocused

        var body: some View {
            let shape = RoundedRectangle(cornerRadius: style.radius, style: .circular)
            configuration.label
                .background(style.isOn ? style.lit : isHovered ? DS.Color.sidebarSelected : .clear, in: shape)
                .overlay { if let line = style.isOn ? style.lineOn ?? style.line : style.line { shape.strokeBorder(line, lineWidth: DSMetrics.hairline) } }
                .contentShape(shape)
                .opacity(configuration.isPressed ? PipelineMetrics.pressedOpacity : 1)
                .onHover { isHovered = $0 }
                .pipelineFocusRing(isFocused, radius: style.radius)
        }
    }
}

/// O sinal de cada coisa conferida.
struct PipelineSign: View {
    let state: DocResult

    var body: some View {
        switch state {
        case .waiting:
            Circle().strokeBorder(DS.Color.pipelineWireStrong, lineWidth: P.ringLine).frame(width: P.ring, height: P.ring).frame(width: P.sign, height: P.sign)
        case .ok: PipelineIcon(.check, size: P.sign, weight: P.signWeight).foregroundStyle(DS.Color.dataValid)
        case .bad: PipelineIcon(.cross, size: P.sign, weight: P.signWeight).foregroundStyle(DS.Color.destructive)
        }
    }

    static func said(_ state: DocResult) -> String {
        switch state {
        case .ok: String(localized: "Passed", bundle: .module)
        case .bad: String(localized: "Failed", bundle: .module)
        case .waiting: String(localized: "Waiting", bundle: .module)
        }
    }
}

/// O nome de um arquivo corta no começo: o fim é o que diz qual é.
struct PipelinePath: View {
    let path: String
    var font = PipelineFont.smallMono

    var body: some View {
        HStack(spacing: 0) {
            PipelineLine(String(path.dropLast(14)), font).layoutPriority(-1)
            PipelineLine(String(path.suffix(14)), font).fixedSize()
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: path))
        .accessibilityAddTraits(.isStaticText)
    }

    static func mark(_ path: String) -> DocMark { path.hasSuffix(".py") ? .logo("python") : .icon(.file) }
}

struct PipelineWarning: View {
    let text: Text
    private var action: DocAction?
    private var target = PipelineCommand.Target.none

    init(_ text: String) { self.text = Text(verbatim: text) }
    init(_ text: String, _ action: DocAction?, on target: PipelineCommand.Target) {
        self.init(text)
        self.action = action
        self.target = target
    }
    /// Um endereço novo aparece com letra de código no meio da frase.
    init(host: String, _ words: String) {
        let name = Text(verbatim: host).font(Font(PipelineFont.noteMono.nsFont() as CTFont))
        text = Text("New address: \(name). \(words)", bundle: .module)
    }

    var body: some View {
        HStack(spacing: DS.Space.s2) {
            HStack(alignment: .top, spacing: DS.Space.s2) {
                PipelineIcon(.alert, size: P.sign).padding(.top, DSMetrics.hairline)
                text.pipelineParagraph(.note).textSelection(.enabled)
            }
            Spacer(minLength: 0)
            if let action { PipelineActionButton(action: action, target: target, size: .strip) }
        }
        .foregroundStyle(DS.Color.pipelineWarnText)
        .padding(.horizontal, P.warningH).padding(.vertical, P.warningV)
        .background(DS.Color.pipelineWarnBack, in: RoundedRectangle(cornerRadius: P.boxRadius, style: .circular))
    }
}

/// Cada linha com a altura inteira da imagem: a altura natural da letra é quebrada, e a sobra se somaria de um parágrafo ao outro.
private struct PipelineLeading: Layout {
    let line: CGFloat
    let natural: CGFloat
    let extra: CGFloat
    let baseline: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard let view = subviews.first else { return .zero }
        let size = view.sizeThatFits(ProposedViewSize(width: proposal.width, height: nil))
        return CGSize(width: size.width, height: max(1, ((size.height + extra) / (natural + extra)).rounded()) * line)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard let view = subviews.first else { return }
        let inside = ProposedViewSize(width: bounds.width, height: nil), first = view.dimensions(in: inside)[.firstTextBaseline]
        view.place(at: CGPoint(x: bounds.minX, y: bounds.minY + baseline - first), proposal: inside)
    }

    func explicitAlignment(of guide: VerticalAlignment, in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGFloat? {
        guide == .firstTextBaseline ? bounds.minY + baseline : guide == .lastTextBaseline ? bounds.maxY - line + baseline : nil
    }
}

extension Text {
    /// Um parágrafo com a altura de linha da imagem.
    func pipelineParagraph(_ font: PipelineFont, _ k: CGFloat = 1) -> some View {
        let made = font.nsFont(k), natural = made.ascender - made.descender + made.leading, extra = max(0, font.line * k - natural)
        return PipelineLeading(line: font.line * k, natural: natural, extra: extra, baseline: font.baseline * k) { pipelineFont(font, k).lineSpacing(extra) }
    }
}

/// Uma caixa com borda, uma linha de título e texto embaixo.
struct PipelineTextBox<Head: View, Content: View>: View {
    var headV: CGFloat = P.boxHeadV
    var headH: CGFloat = P.boxHeadH
    @ViewBuilder let head: Head
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            head.padding(.horizontal, headH).padding(.vertical, headV).frame(maxWidth: .infinity, alignment: .leading)
            PipelineRule()
            content
        }
        .background(DS.Color.canvas)
        .modifier(PipelineFramed())
    }
}

/// A borda de uma tabela ou de uma caixa: o que há dentro acaba nela.
/// Dois lados de um corpo: cada um parte da sua largura e leva a sua parte do que sobra. Sem lugar para os dois, um vai para baixo do outro.
struct PipelineSides {
    let grows: (CGFloat, CGFloat)
    let least: (CGFloat, CGFloat)
    let gap: CGFloat

    static let arrives = Self(grows: (1.15, 1), least: (272, 240), gap: PipelinePanelMetrics.sidesGap)
    static let data = Self(grows: (2.4, 1), least: (330, 180), gap: PipelinePanelMetrics.dataGap)
    static let plan = Self(grows: (1, 1.9), least: (200, 340), gap: PipelinePanelMetrics.planGap)

    func widths(_ room: CGFloat) -> (CGFloat, CGFloat)? {
        let left = room - gap - least.0 - least.1
        guard left >= 0 else { return nil }
        let first = least.0 + left * grows.0 / (grows.0 + grows.1)
        return (first, room - gap - first)
    }
}

struct PipelineFramed: ViewModifier {
    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: P.boxRadius, style: .circular)
        content.padding(DSMetrics.hairline).clipShape(shape).overlay { shape.strokeBorder(DS.Color.pipelineRule, lineWidth: DSMetrics.hairline).allowsHitTesting(false) }
    }
}

/// O interruptor roxo destas telas.
struct PipelineSwitchStyle: ButtonStyle {
    let isOn: Bool

    func makeBody(configuration: Configuration) -> some View { Look(isOn: isOn, configuration: configuration) }

    private struct Look: View {
        let isOn: Bool
        let configuration: Configuration
        @Environment(\.isFocused) private var isFocused

        var body: some View {
            HStack(spacing: P.sidesGap) {
                configuration.label.frame(maxWidth: .infinity, alignment: .leading)
                Capsule(style: .circular).fill(isOn ? DS.Color.pipelineSwitch : DS.Color.pipelineWire).frame(width: P.switch, height: P.switchHeight)
                    .overlay(alignment: isOn ? .trailing : .leading) { Circle().fill(.white).frame(width: P.knob, height: P.knob).padding(P.knobIn) }
                    .animation(MotionPolicy.shared.animation(MotionTokens.Easing.standard, MotionTokens.Duration.base), value: isOn)
            }
            .contentShape(Rectangle())
            .opacity(configuration.isPressed ? PipelineMetrics.pressedOpacity : 1)
            .pipelineFocusRing(isFocused, radius: P.fileRadius)
        }
    }
}

/// O que vem antes do que está na tela.
struct PipelineMoreButton: View {
    let page: PipelinePage

    var body: some View {
        ActionButton(.pipelinesMore, id: .pipelinesMore, argument: .select(page.name)) { Text("More", bundle: .module).pipelineFont(.bodyMedium).lineLimit(1).fixedSize() }
            .buttonStyle(PipelineButtonStyle(style: .outline, size: .strip))
            .disabled(page.panel.isPaging)
            .opacity(page.panel.isPaging ? PipelineMetrics.busyOpacity : 1)
            .frame(maxWidth: .infinity)
    }
}

/// Coisas lado a lado que descem para a linha de baixo quando não cabem.
struct PipelineFlow: Layout {
    var gap: CGFloat
    var lineGap: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let places = place(subviews, in: proposal.width ?? .infinity)
        return CGSize(width: places.map(\.maxX).max() ?? 0, height: places.map(\.maxY).max() ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (view, frame) in zip(subviews, place(subviews, in: bounds.width)) {
            view.place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY), proposal: ProposedViewSize(frame.size))
        }
    }

    private func place(_ subviews: Subviews, in width: CGFloat) -> [CGRect] {
        var at = CGPoint.zero, tall: CGFloat = 0
        return subviews.map { view in
            var size = view.sizeThatFits(.unspecified)
            if size.width > width { size = view.sizeThatFits(ProposedViewSize(width: width, height: nil)) }
            if at.x > 0, at.x + size.width > width { at = CGPoint(x: 0, y: at.y + tall + lineGap); tall = 0 }
            defer { at.x += size.width + gap; tall = max(tall, size.height) }
            return CGRect(origin: at, size: size)
        }
    }
}

/// Um corpo que rola, com milhares de linhas da mesma altura dentro dele. Quem saiu da ponta de cima, onde as novas entram, fica com a mesma linha
/// no mesmo lugar.
struct PipelineListScroll<Content: View>: View {
    /// As linhas de agora, na ordem.
    let ids: [String]
    let height: CGFloat
    /// Quanto há acima da primeira linha, dentro do que rola.
    let above: CGFloat
    /// As novas entram em cima.
    var holds = false
    var onReading: (Bool) -> Void = { _ in }
    @ViewBuilder let content: (PipelineVisibleRows) -> Content

    @State private var position = ScrollPosition(edge: .top)
    @State private var window = PipelineVisibleRows()

    var body: some View {
        ScrollView { content(window) }
            .scrollPosition($position)
            .onScrollGeometryChange(for: CGRect.self) { $0.visibleRect } action: { _, now in
                window.move(to: now, above: above, height: height)
                onReading(now.minY > 4)
            }
            .onChange(of: ids) { was, now in
                guard holds, window.y > 4, !was.isEmpty else { return }
                let top = min(was.count - 1, max(0, Int((window.y - above) / height)))
                guard let place = now.firstIndex(of: was[top]), place != top else { return }
                position.scrollTo(y: window.y + CGFloat(place - top) * height)
            }
    }
}

/// Que linhas estão perto do que aparece. Anda de pedaço em pedaço: rolar não redesenha a cada ponto.
@MainActor @Observable
final class PipelineVisibleRows {
    private static let piece = 6
    private(set) var rows = 0..<piece * 8
    @ObservationIgnored private(set) var y: CGFloat = 0

    func move(to seen: CGRect, above: CGFloat, height: CGFloat) {
        y = seen.minY
        let first = max(0, Int((y - above) / height)) / Self.piece * Self.piece
        let next = max(0, first - Self.piece)..<(first + Int(seen.height / height) + Self.piece * 3)
        if next != rows { rows = next }
    }
}

/// As linhas de uma lista comprida: só as que aparecem existem.
struct PipelineLazyRows<Row: Identifiable, RowView: View>: View where Row.ID == String {
    let rows: [Row]
    let height: CGFloat
    let window: PipelineVisibleRows
    @ViewBuilder let row: (Row, _ isLast: Bool) -> RowView

    var body: some View {
        let to = min(window.rows.upperBound, rows.count), from = min(window.rows.lowerBound, to)
        VStack(spacing: 0) {
            if from > 0 { Color.clear.frame(height: CGFloat(from) * height) }
            ForEach(rows[from..<to]) { one in row(one, one.id == rows.last?.id).frame(height: height) }
            if to < rows.count { Color.clear.frame(height: CGFloat(rows.count - to) * height) }
        }
    }
}
