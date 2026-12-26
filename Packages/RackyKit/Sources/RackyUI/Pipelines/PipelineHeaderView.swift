import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

private typealias M = PipelineMetrics

/// Nome, vistas, selo, lugares e botões. Quando não cabe numa linha, os lugares ficam só com o logo, depois o cliente só com a letra; se nem assim, os botões descem para a segunda.
struct PipelineHeaderView: View {
    let page: PipelinePage
    let isNarrow: Bool

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: M.headerGap) { name(); choices; badge; Spacer(minLength: 0); places(); actions }
            HStack(spacing: M.headerGap) { name(); choices; badge; Spacer(minLength: 0); places(isShort: true); actions }
            HStack(spacing: M.headerGap) { name(isShort: true); choices; badge; Spacer(minLength: 0); places(isShort: true); actions }
            VStack(alignment: .leading, spacing: M.headerRowGap) {
                HStack(spacing: M.headerGap) { name(); choices; badge }
                HStack(spacing: M.headerGap) { places(); actions }
            }
            VStack(alignment: .leading, spacing: M.headerRowGap) {
                name()
                HStack(spacing: M.headerGap) { choices; badge }
                places()
                actions
            }
        }
        .padding(.horizontal, M.paddingH)
        .padding(.vertical, M.headerPaddingV)
        .padding(.bottom, DSMetrics.hairline)
        .frame(maxWidth: .infinity, minHeight: M.headerHeight, alignment: .leading)
        .overlay(alignment: .bottom) { PipelineRule() }
        .a11y(.pipelinesHeader, label: page.name, value: page.header?.badge?.text)
    }

    private var target: PipelineCommand.Target { .pipeline(page.name) }

    private func name(isShort: Bool = false) -> some View {
        HStack(spacing: M.nameGap) {
            if let client = page.header?.client {
                Text(verbatim: client.letter).pipelineFont(.clientLetter).foregroundStyle(.white).frame(width: M.client, height: M.client)
                    .background(DS.Color.fromDocument(client.color), in: RoundedRectangle(cornerRadius: M.clientRadius, style: .circular))
                    .accessibilityHidden(!isShort).accessibilityLabel(Text(verbatim: client.name))
                if !isShort { PipelineLine(client.name, .titleClient, DS.Color.textSecondary).fixedSize() }
            }
            PipelineNameMenu(name: page.name, menu: page.header?.menu ?? [])
        }
    }

    @ViewBuilder private var choices: some View {
        if let views = page.header?.views, views.count > 1 {
            PipelineChoices(
                label: String(localized: "View", bundle: .module),
                items: views.map { .init(id: $0.id, label: $0.label, isOn: $0.id == page.view, a11y: .pipelinesView($0.id), action: .pipelinesView, argument: .select("\(page.name)|\($0.id)")) })
        }
    }

    @ViewBuilder private var badge: some View {
        if let badge = page.replay?.badge ?? page.header?.badge { PipelineBadgeText(badge: badge) }
    }

    @ViewBuilder private func places(isShort: Bool = false) -> some View {
        if let places = page.header?.places {
            PipelineChoices(
                label: String(localized: "Place", bundle: .module),
                items: places.map { place in
                    let choose = PipelineCommand(DocAction(id: "place.choose", label: place.label, args: ["place": .text(place.id)], off: place.off), on: target)
                    return .init(id: place.id, label: place.label, mark: place.logo, isOn: place.selected, off: place.off, a11y: .pipelinesPlace(place.id), action: .pipelinesDo, argument: choose.argument)
                }, isShort: isShort)
        }
    }

    @ViewBuilder private var actions: some View {
        if let actions = page.header?.actions, !actions.isEmpty || isNarrow {
            HStack(spacing: M.headerGap) {
                ForEach(actions, id: \.self) { PipelineActionButton(action: $0, target: target) }
                if isNarrow { PipelineAgentToggle(page: page) }
            }
        }
    }
}

/// O nome do pipeline, que abre o menu dele.
private struct PipelineNameMenu: View {
    let name: String
    let menu: [DocAction]
    @State private var isHovered = false
    @State private var frame = CGRect.zero
    @Environment(\.actionRegistry) private var registry
    @Environment(\.overlayRouter) private var router
    @Environment(\.isFocused) private var isFocused

    var body: some View {
        // lint-ui: allow buttons abre o menu do pipeline; cada item dispara a própria ação
        Button {
            DSMenuPanel.present(
                router: router, registry: registry, name: "pipelineMenu", anchor: frame, width: DSMetrics.contextMenuWidth,
                entries: PipelineMenu.entries(menu, on: .pipeline(name)), itemFont: DS.Font.body)
        } label: {
            PipelineLine(name, .title)
                .padding(.horizontal, M.nameHover)
                .background(isHovered && !menu.isEmpty ? DS.Color.sidebarSelected : .clear, in: RoundedRectangle(cornerRadius: M.nameHover, style: .circular))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .allowsHitTesting(!menu.isEmpty)
        .focusable(!menu.isEmpty)
        .onHover { isHovered = $0 }
        .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { frame = $0 }
        .padding(.horizontal, -M.nameHover)
        .accessibilityLabel(Text(verbatim: name))
        .accessibilityHint(Text("Opens its menu", bundle: .module))
        .a11y(.pipelinesMenu, kind: "button", label: name)
    }
}

/// O menu de um pipeline: o do nome no cabeçalho e o do clique direito na lateral.
@MainActor
enum PipelineMenu {
    static func entries(_ actions: [DocAction], on target: PipelineCommand.Target) -> [DSMenuEntry] {
        actions.enumerated().map { index, action in
            .item(DSMenuItem(
                "\(index).\(action.id)", action.label, icon: action.icon.map { .symbol(symbol($0)) }, destructive: action.style == .danger,
                disabledReason: action.off, action: .pipelinesDo, argument: PipelineCommand(action, on: target).argument))
        }
    }

    /// O menu do app desenha símbolos do Mac.
    private static func symbol(_ icon: DocIcon) -> String {
        switch icon {
        case .clock: "clock"
        case .monitor: "display"
        case .shield: "checkmark.shield"
        case .plus: "plus"
        case .play: "play"
        case .pause: "pause"
        case .replay: "arrow.counterclockwise"
        case .lock: "lock"
        case .check: "checkmark"
        case .cross: "xmark"
        case .pencil: "pencil"
        case .mail: "envelope"
        case .bolt: "bolt"
        case .file: "doc"
        case .table: "tablecells"
        case .folder: "folder"
        case .terminal: "terminal"
        case .gear: "gearshape"
        case .alert: "exclamationmark.triangle"
        case .arrow: "arrow.up.right"
        case .eye: "eye"
        case .webhook: "point.3.connected.trianglepath.dotted"
        }
    }
}

struct PipelineBadgeText: View {
    let badge: DocBadge

    var body: some View {
        let tone = PipelineTone(badge.tone)
        PipelineLine(badge.text, .smallMedium, tone.text).fixedSize()
            .padding(.horizontal, M.badgePaddingH).padding(.vertical, M.badgePaddingV)
            .frame(minHeight: M.client).background(tone.back, in: Capsule(style: .circular))
    }
}

struct PipelineRule: View {
    var isVertical = false

    var body: some View {
        Rectangle().fill(DS.Color.pipelineRule)
            .frame(width: isVertical ? DSMetrics.hairline : nil, height: isVertical ? nil : DSMetrics.hairline)
    }
}

/// Um grupo de escolhas em que uma está marcada: vistas, lugares, onde cada passo roda.
struct PipelineChoices: View {
    struct Item: Identifiable {
        var id: String
        var label: String
        var mark: DocMark?
        var isOn: Bool
        var off: String?
        var a11y: A11yID
        var action: ActionID
        var argument: ActionArgument
    }

    let label: String
    let items: [Item]
    var isSmall = false
    /// Só o logo do que não está marcado; o nome aparece com o mouse em cima.
    var isShort = false

    var body: some View {
        HStack(spacing: M.choicePadding) {
            ForEach(items) { item in
                ActionButton(item.action, id: item.a11y, argument: item.argument, tooltip: item.off ?? (isLogo(item) ? item.label : nil)) {
                    HStack(spacing: M.choiceGap) {
                        if let mark = item.mark { PipelineMark(mark, size: M.choiceLogo) }
                        if !isLogo(item) { PipelineLine(item.label, isSmall ? .smallMedium : .bodyMedium, ink(item)).fixedSize() }
                    }
                }
                .buttonStyle(ChoiceStyle(isOn: item.isOn, isSmall: isSmall))
                .disabled(item.off != nil)
                .accessibilityLabel(Text(verbatim: item.label))
                .accessibilityAddTraits(item.isOn ? .isSelected : [])
            }
        }
        .padding(M.choicePadding)
        .background(DS.Color.secondary, in: RoundedRectangle(cornerRadius: M.buttonRadius, style: .circular))
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text(verbatim: label))
    }

    private func isLogo(_ item: Item) -> Bool { isShort && !item.isOn && item.mark != nil }
    private func ink(_ item: Item) -> Color { item.off != nil ? DS.Color.pipelineOff : item.isOn ? .white : DS.Color.pipelineSecond }

    private struct ChoiceStyle: ButtonStyle {
        let isOn: Bool
        let isSmall: Bool

        func makeBody(configuration: Configuration) -> some View { Look(isOn: isOn, isSmall: isSmall, configuration: configuration) }

        private struct Look: View {
            let isOn: Bool
            let isSmall: Bool
            let configuration: Configuration
            @State private var isHovered = false
            @Environment(\.isFocused) private var isFocused
            @Environment(\.isEnabled) private var isEnabled

            var body: some View {
                let shape = RoundedRectangle(cornerRadius: M.choiceRadius, style: .circular)
                configuration.label
                    .padding(.horizontal, M.choicePaddingH)
                    .frame(minHeight: isSmall ? M.choiceSmallHeight : M.choiceHeight)
                    .background(isOn ? DS.Color.pipelineSegment : isHovered && isEnabled ? DS.Color.sidebarSelected : .clear, in: shape)
                    .contentShape(shape)
                    .onHover { isHovered = $0 }
                    .pipelineFocusRing(isFocused, radius: M.choiceRadius)
            }
        }
    }
}
