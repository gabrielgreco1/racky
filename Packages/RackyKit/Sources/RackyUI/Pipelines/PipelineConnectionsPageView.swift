import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

private typealias M = PipelineMetrics
private typealias P = PipelinePanelMetrics

/// Medidas de docs/pipelines/telas/Connections.png.
private enum C {
    static let group: CGFloat = 12
    static let subtitle: CGFloat = 2
    static let assistant: CGFloat = 320
    static let assistantPadding: CGFloat = 19  // com a linha da borda
    static let assistantRadius: CGFloat = 14
    static let assistantGap: CGFloat = 14
    static let line: CGFloat = 12
    static let account: CGFloat = 280
    static let accountGap: CGFloat = 10
    static let accountPadding: CGFloat = 15
    static let radius: CGFloat = 12
    static let badge: CGFloat = 38
    static let badgeRadius: CGFloat = 11
    static let assistantLogo: CGFloat = 24
    static let cloudLogo: CGFloat = 25
    static let logo: CGFloat = 23
    static let status: CGFloat = 32
    static let statusBig: CGFloat = 34
    static let statusSmall: CGFloat = 30
    static let statusPadding: CGFloat = 13
    static let statusSmallPadding: CGFloat = 12
    static let placeGap: CGFloat = 18
    static let placeGapV: CGFloat = 6
    static let note: CGFloat = 10
    static let foundGapV: CGFloat = 8
    static let foundGap: CGFloat = 22
    static let foundLogo: CGFloat = 17
    static let thing: CGFloat = 260
    static let thingHeight: CGFloat = 44
    static let thingGap: CGFloat = 11
    static let hover = 0.08
}

/// Contas e apps conectados: as contas de IA, a nuvem, os bancos com senha e as outras contas.
struct PipelineConnectionsPageView: View {
    let controller: PipelinesController

    var body: some View {
        VStack(spacing: 0) {
            if controller.isDown { PipelineNoticeView(notice: controller.downNotice, target: .none) }
            if let doc = controller.connections {
                ScrollView {
                    groups(doc)
                        .padding(.horizontal, M.pagePaddingH).padding(.top, M.pagePaddingTop).padding(.bottom, M.pagePaddingBottom)
                        .frame(maxWidth: M.pageWidth)
                        .frame(maxWidth: .infinity)
                }
                .modifier(PipelineAsleep(isOn: controller.isDown))
            } else if let problem = controller.connectionsProblem {
                PipelineEmptyView(title: problem.text, text: "") { if let action = problem.action { PipelineActionButton(action: action, target: .connections) } }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                PipelineOpeningView(controller: controller, name: String(localized: "Connections", bundle: .module))
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(DS.Color.canvas)
        .environment(\.pipelineLogos, controller.logos)
        .environment(\.pipelinesBusy, controller.busy)
        .a11y(.connectionsPage)
    }

    private func groups(_ doc: ConnectionsDoc) -> some View {
        VStack(alignment: .leading, spacing: M.pageGap) {
            VStack(alignment: .leading, spacing: P.planV) {
                PipelineWrap(doc.title, .pageTitle).accessibilityAddTraits(.isHeader)
                if !doc.text.isEmpty { PipelineWrap(doc.text, .pageText, DS.Color.pipelineSecond) }
            }
            PipelineConnectionGroup(title: String(localized: "AI accounts", bundle: .module)) {
                PipelineEqualColumns(least: C.assistant, gap: C.group, fills: true) { ForEach(doc.ai) { PipelineAssistantCard(card: $0) } }
                if !doc.aiNote.isEmpty { promise(doc.aiNote) }
            }
            PipelineConnectionGroup(title: String(localized: "Your cloud", bundle: .module), text: doc.cloudsText) {
                accounts(doc.clouds, C.cloudLogo)
                if let found = doc.found { PipelineFoundBox(found: found) }
                if let note = doc.foundNote { promise(note) }
            }
            if !doc.databases.isEmpty {
                PipelineConnectionGroup(title: String(localized: "Databases with a host and password", bundle: .module)) {
                    accounts(doc.databases, C.logo)
                    if let add = doc.databasesAdd { PipelineActionButton(action: add, target: .connections) }
                }
            }
            PipelineConnectionGroup(title: String(localized: "Other accounts, one click", bundle: .module)) {
                accounts(doc.others, C.logo)
                if doc.databases.isEmpty, let add = doc.databasesAdd { PipelineActionButton(action: add, target: .connections) }
            }
            if let pages = doc.pages {
                HStack(spacing: DS.Space.s2) {
                    PipelineIcon(.monitor, size: P.sign)
                    PipelineWrap(pages.text, .body, DS.Color.textSecondary)
                    if let action = pages.action { PipelineActionButton(action: action, target: .connections) }
                }
                .foregroundStyle(DS.Color.textSecondary)
            }
        }
    }

    private func accounts(_ cards: [ConnectionsDoc.Card], _ logo: CGFloat) -> some View {
        PipelineEqualColumns(least: C.account, gap: C.accountGap) { ForEach(cards) { PipelineAccountCard(card: $0, logo: logo) } }
    }

    /// O que o Racky promete sobre um login: uma linha com cadeado.
    private func promise(_ text: String) -> some View {
        HStack(spacing: DS.Space.s2) {
            PipelineIcon(.lock, size: P.sign)
            PipelineWrap(text, .body, DS.Color.textSecondary)
        }
        .foregroundStyle(DS.Color.textSecondary)
        .accessibilityElement(children: .combine)
    }
}

/// Colunas da mesma largura, e as caixas de uma linha com a mesma altura.
private struct PipelineEqualColumns: Layout {
    let least: CGFloat
    let gap: CGFloat
    var gapV: CGFloat?
    /// Poucas caixas ocupam a linha inteira.
    var fills = false

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width.flatMap { $0.isFinite ? $0 : nil } ?? least * 3
        return CGSize(width: width, height: frames(subviews, width).map(\.maxY).max() ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (view, frame) in zip(subviews, frames(subviews, bounds.width)) {
            view.place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY), proposal: ProposedViewSize(frame.size))
        }
    }

    private func frames(_ subviews: Subviews, _ width: CGFloat) -> [CGRect] {
        let fit = max(1, Int((width + gap) / (least + gap))), count = fills ? max(1, min(fit, subviews.count)) : fit
        let wide = (width - gap * CGFloat(count - 1)) / CGFloat(count)
        var frames: [CGRect] = [], y: CGFloat = 0
        for start in stride(from: 0, to: subviews.count, by: count) {
            let row = subviews[start..<min(subviews.count, start + count)]
            let tall = row.map { $0.sizeThatFits(ProposedViewSize(width: wide, height: nil)).height }.max() ?? 0
            for column in row.indices { frames.append(CGRect(x: CGFloat(column - row.startIndex) * (wide + gap), y: y, width: wide, height: tall)) }
            y += tall + (gapV ?? gap)
        }
        return frames
    }
}

private struct PipelineConnectionGroup<Content: View>: View {
    let title: String
    var text = ""
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: C.group) {
            VStack(alignment: .leading, spacing: C.subtitle) {
                PipelineWrap(title, PipelineFont(size: 14, line: 20, weight: 600)).accessibilityAddTraits(.isHeader)
                if !text.isEmpty { PipelineWrap(text, .body, DS.Color.textSecondary) }
            }
            content
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text(verbatim: title))
    }
}

extension ConnectionsDoc.Card {
    /// Um aviso ao lado de um botão não cabe: vai para a linha de baixo.
    fileprivate var noteBelow: String? { action != nil || state != nil ? note : nil }
}

/// O logo no quadrado de uma conta.
private struct PipelineAccountMark: View {
    let mark: DocMark
    let logo: CGFloat

    var body: some View {
        PipelineMark(mark, size: logo).foregroundStyle(DS.Color.pipelineSoft).frame(width: C.badge, height: C.badge)
            .background(DS.Color.sidebarSelected, in: RoundedRectangle(cornerRadius: C.badgeRadius, style: .circular))
    }
}

/// Aviso curto, estado, menu e botão de uma conta, nesta ordem.
private struct PipelineAccountEnds: View {
    let card: ConnectionsDoc.Card
    var height = C.status
    var padding = C.statusPadding
    var isSmall = false
    @State private var frame = CGRect.zero
    @Environment(\.actionRegistry) private var registry
    @Environment(\.overlayRouter) private var router

    var body: some View {
        if let note = card.note, card.noteBelow == nil { PipelineLine(note, .small, DS.Color.textSecondary).fixedSize() }
        if let state = card.state {
            if card.menu.isEmpty {
                PipelineLine(state.text, .bodyMedium, PipelineTone(state.tone).text).fixedSize().padding(.horizontal, padding).frame(height: height).modifier(Look(tone: state.tone))
            } else {
                // lint-ui: allow buttons abre o menu da conta; cada item dispara a própria ação
                Button(action: open) {
                    PipelineLine(state.text, .bodyMedium, PipelineTone(state.tone).text).fixedSize().padding(.horizontal, padding).frame(height: height)
                }
                .buttonStyle(StatusStyle(tone: state.tone))
                .modifier(anchored(Text(verbatim: "\(card.title): \(state.text)"), state.text))
            }
        } else if !card.menu.isEmpty {
            // lint-ui: allow buttons abre o menu da conta; cada item dispara a própria ação
            Button(action: open) { PipelineIcon(.more, size: P.markSmall) }
                .buttonStyle(PipelineButtonStyle(style: .plain, isBare: true))
                .modifier(anchored(Text("\(card.title): More", bundle: .module), nil))
        }
        if let action = card.action {
            PipelineActionButton(action: action, target: .connections, size: isSmall ? .card : .regular)
                .accessibilityLabel(Text(verbatim: "\(card.title): \(action.label)"))
        }
    }

    private func open() {
        DSMenuPanel.present(
            router: router, registry: registry, name: "connectionMenu", anchor: frame, width: DSMetrics.contextMenuWidth,
            entries: PipelineMenu.entries(card.menu, on: .connections), alignment: .trailing, itemFont: DS.Font.body)
    }

    private func anchored(_ label: Text, _ value: String?) -> Anchored { Anchored(card: card, label: label, value: value, frame: $frame) }

    private struct Anchored: ViewModifier {
        let card: ConnectionsDoc.Card
        let label: Text
        let value: String?
        @Binding var frame: CGRect

        func body(content: Content) -> some View {
            content.onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { frame = $0 }
                .accessibilityLabel(label)
                .accessibilityHint(Text("Opens its menu", bundle: .module))
                .a11y(.connectionsStatus(card.id), kind: "button", label: card.title, value: value)
        }
    }

    private struct Look: ViewModifier {
        let tone: DocTone

        func body(content: Content) -> some View {
            let shape = RoundedRectangle(cornerRadius: M.buttonRadius, style: .circular)
            let line = switch tone {
            case .good: DS.Color.pipelineGoodLine
            case .warn: DS.Color.pipelineWarnLine
            case .bad: DS.Color.pipelineBadLine
            case .info: DS.Color.pipelineInfoLine
            case .neutral, .ai: DS.Color.pipelineOutline
            }
            content.background(PipelineTone(tone).back, in: shape).overlay { shape.strokeBorder(line, lineWidth: DSMetrics.hairline).allowsHitTesting(false) }
        }
    }

    private struct StatusStyle: ButtonStyle {
        let tone: DocTone

        func makeBody(configuration: Configuration) -> some View { Look(tone: tone, configuration: configuration) }

        private struct Look: View {
            let tone: DocTone
            let configuration: Configuration
            @State private var isHovered = false
            @Environment(\.isFocused) private var isFocused

            var body: some View {
                configuration.label.modifier(PipelineAccountEnds.Look(tone: tone)).brightness(isHovered ? C.hover : 0)
                    .opacity(configuration.isPressed ? M.pressedOpacity : 1).contentShape(Rectangle()).onHover { isHovered = $0 }
                    .pipelineFocusRing(isFocused, radius: M.buttonRadius)
            }
        }
    }
}

private struct PipelineAccountCard: View {
    let card: ConnectionsDoc.Card
    let logo: CGFloat

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: C.radius, style: .circular)
        VStack(alignment: .leading, spacing: C.note) {
            HStack(spacing: C.line) {
                PipelineAccountMark(mark: card.mark, logo: logo)
                PipelineAccountWords(card: card, font: .bodyStrong)
                PipelineAccountEnds(card: card)
            }
            if let note = card.noteBelow { PipelineWrap(note, .small, DS.Color.textSecondary) }
        }
        .padding(C.accountPadding)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Color.overlaySolid, in: shape)
        .overlay { shape.strokeBorder(card.selected ? DS.Color.pipelineGoodLine : DS.Color.pipelineHover, lineWidth: DSMetrics.hairline).allowsHitTesting(false) }
        .a11y(.connectionsCard(card.id), label: card.title)
        .accessibilityElement(children: .contain)
    }
}

private struct PipelineAccountWords: View {
    let card: ConnectionsDoc.Card
    let font: PipelineFont

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            PipelineLine(card.title, font)
            if !card.text.isEmpty { PipelineLine(card.text, card.mono ? .smallMono : .small, DS.Color.textSecondary) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct PipelineAssistantCard: View {
    let card: ConnectionsDoc.Card

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: C.assistantRadius, style: .circular)
        VStack(alignment: .leading, spacing: C.assistantGap) {
            HStack(alignment: .top, spacing: C.line) {
                PipelineAccountMark(mark: card.mark, logo: C.assistantLogo)
                VStack(alignment: .leading, spacing: 0) {
                    PipelineWrap(card.title, .sheetTitle)
                    PipelineWrap(card.text, .body, DS.Color.textSecondary)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                HStack(spacing: C.line) { PipelineAccountEnds(card: card, height: C.statusBig, padding: C.accountPadding) }.alignmentGuide(.top) { _ in 0 }
            }
            if !card.places.isEmpty {
                PipelineFlow(gap: C.placeGap, lineGap: C.placeGapV) {
                    ForEach(card.places, id: \.self) { place in
                        HStack(spacing: DS.Space.s2) {
                            PipelineIcon(.check, size: P.fileMark, weight: PipelineBoxMetrics.checkWeight).foregroundStyle(DS.Color.dataValid)
                            PipelineLine(place, .body, DS.Color.pipelineSecond)
                        }
                    }
                }
            }
            if let note = card.noteBelow { PipelineWrap(note, .body, DS.Color.textSecondary) }
        }
        .padding(C.assistantPadding)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Color.overlaySolid, in: shape)
        .overlay { shape.strokeBorder(DS.Color.accent, lineWidth: DSMetrics.hairline).allowsHitTesting(false) }
        .a11y(.connectionsCard(card.id), label: card.title)
        .accessibilityElement(children: .contain)
    }
}

/// O que já existe na nuvem em que a pessoa entrou.
private struct PipelineFoundBox: View {
    let found: ConnectionsDoc.Found

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: C.radius, style: .circular)
        VStack(alignment: .leading, spacing: C.group) {
            PipelineFlow(gap: C.accountGap, lineGap: C.subtitle) {
                HStack(spacing: DS.Space.s2) {
                    PipelineMark(found.mark, size: C.foundLogo)
                    ForEach(Array(found.title.enumerated()), id: \.offset) { PipelineLine($0.element, .bodyStrong) }
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(Text(verbatim: found.title.joined(separator: " ")))
                .accessibilityAddTraits(.isHeader)
                PipelineLine(found.text, .small.lined(18), DS.Color.textSecondary)
            }
            PipelineEqualColumns(least: C.thing, gap: C.foundGap, gapV: C.foundGapV) {
                ForEach(found.items) { card in
                    VStack(alignment: .leading, spacing: C.note) {
                        HStack(spacing: C.thingGap) {
                            PipelineBadge(mark: card.mark)
                            PipelineAccountWords(card: card, font: .bodyMedium)
                            PipelineAccountEnds(card: card, height: C.statusSmall, padding: C.statusSmallPadding, isSmall: true)
                        }
                        .frame(minHeight: C.thingHeight)
                        if let note = card.noteBelow { PipelineWrap(note, .small, DS.Color.textSecondary) }
                    }
                    .a11y(.connectionsCard(card.id), label: card.title)
                    .accessibilityElement(children: .contain)
                }
            }
        }
        .padding(C.accountPadding)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DS.Color.pipelineFound, in: shape)
        .overlay { shape.strokeBorder(DS.Color.pipelineHover, lineWidth: DSMetrics.hairline).allowsHitTesting(false) }
    }
}
