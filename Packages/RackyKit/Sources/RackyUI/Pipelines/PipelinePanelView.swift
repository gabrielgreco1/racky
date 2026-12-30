import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

private typealias M = PipelineMetrics
private typealias P = PipelinePanelMetrics

/// O painel de baixo: as abas e o corpo. Janela baixa: só as abas, e o corpo abre por cima do desenho.
struct PipelinePanelArea: View {
    let controller: PipelinesController
    let page: PipelinePage
    let isLow: Bool
    @FocusState private var isFocused: Bool
    /// O foco também chega sozinho, quando a janela abre ou uma folha fecha: só quem usou o teclado vê o anel.
    @State private var byKeyboard = false
    @Environment(\.actionRegistry) private var registry

    var body: some View {
        VStack(spacing: 0) {
            PipelinePanelTabs(controller: controller, page: page)
            if !isLow || page.isPanelOpen {
                PipelinePanelBody(controller: controller, page: page).frame(height: page.isLive ? M.panelBodyLive : M.panelBody)
            }
        }
        .frame(maxWidth: .infinity)
        .background(DS.Color.panel)
        .overlay(alignment: .top) { PipelineRule() }
        // Uma vista invisível à parte, como na lateral: o que mora dentro do que tem o foco herda `isFocused` e desenharia o anel também.
        .background {
            Color.clear
                .focusable()
                .focused($isFocused)
                .focusEffectDisabled()
                .onKeyPress(.leftArrow) { step(-1) }
                .onKeyPress(.rightArrow) { step(1) }
                .accessibilityHidden(true)  // as abas já são botões
        }
        .overlay { if hasKeyboard { Rectangle().strokeBorder(DS.Color.locate, lineWidth: PipelineBoxMetrics.focus).allowsHitTesting(false) } }
        .onChange(of: isFocused) { byKeyboard = isFocused && (byKeyboard || NSApp.currentEvent?.type == .keyDown) }
        .onChange(of: hasKeyboard) { controller.isInPanel = hasKeyboard }
        .onDisappear { controller.isInPanel = false }
        .onChange(of: controller.panelFocus) { (byKeyboard, isFocused) = (true, true) }
        .a11y(.pipelinesPanel, label: page.panel.tabs?.title)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text(verbatim: page.panel.tabs?.title ?? ""))
    }

    private var hasKeyboard: Bool { isFocused && byKeyboard }

    /// As setas andam de aba em aba.
    private func step(_ by: Int) -> KeyPress.Result {
        byKeyboard = true
        guard isFocused, let doc = page.panel.tabs, let now = doc.tabs.firstIndex(where: { $0.id == page.panel.tab(of: doc) }) else { return .ignored }
        guard doc.tabs.indices.contains(now + by) else { return .handled }
        Task { await registry?.performFromUI(.pipelinesSelect, .select("\(page.name)|\(doc.node)|\(doc.tabs[now + by].id)")) }
        return .handled
    }
}

private struct PipelinePanelTabs: View {
    let controller: PipelinesController
    let page: PipelinePage

    var body: some View {
        let live = page.isLive, panel = page.panel
        Group {
            if let doc = panel.tabs {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: live ? P.tabGapLive : P.tabGap) { tabs(doc); Spacer(minLength: 0); right(doc) }
                    VStack(alignment: .leading, spacing: P.tabGap) {
                        HStack(spacing: live ? P.tabGapLive : P.tabGap) { tabs(doc) }
                        HStack(spacing: P.tabGap) { right(doc) }
                    }
                    VStack(alignment: .leading, spacing: P.tabGap) {
                        ScrollView(.horizontal, showsIndicators: false) { HStack(spacing: P.tabGap) { tabs(doc) } }
                        HStack(spacing: P.tabGap) { right(doc) }
                    }
                }
            } else {
                Color.clear.frame(height: M.panelTabs)
            }
        }
        .padding(.horizontal, P.tabsPadding)
        .padding(.vertical, panel.tabs == nil ? .zero : P.tabsPaddingV)
        .padding(.top, panel.tabs == nil ? .zero : DSMetrics.hairline)
        .frame(maxWidth: .infinity, minHeight: live || panel.tabs?.actions.isEmpty == false ? M.panelTabs : M.panelTabsQuiet, alignment: .leading)
        .fixedSize(horizontal: false, vertical: true)
        .overlay(alignment: .bottom) { PipelineRule() }
    }

    @ViewBuilder private func tabs(_ doc: PanelDoc) -> some View {
        let live = page.isLive, place = page.panel.place, wanted = page.panel.tab(of: doc)
        if live {
            HStack(spacing: DS.Space.s2) {
                PipelineMark(doc.mark, size: P.subject)
                PipelineLine(doc.title, .bodyStrong).fixedSize()
            }
            .padding(.trailing, DS.Space.s2)
        }
        ForEach(doc.tabs) { tab in
            let isOn = tab.id == wanted
            ActionButton(.pipelinesSelect, id: .pipelinesTab(tab.id), argument: .select("\(page.name)|\(doc.node)|\(tab.id)")) {
                PipelineLine(tab.label, .bodyMedium, isOn ? .white : DS.Color.pipelineSecond).fixedSize()
                    .padding(.horizontal, live ? P.tabPaddingLive : P.tabPadding).frame(height: P.tab)
            }
            .buttonStyle(PipelineQuietStyle(isOn: isOn))
            .accessibilityLabel(Text(verbatim: tab.label))
            .accessibilityAddTraits(isOn ? .isSelected : [])
        }
        .disabled(page.panel.isStill && doc.node != place?.node)
    }

    @ViewBuilder private func right(_ doc: PanelDoc) -> some View {
        let target = PipelineCommand.Target.pipeline(page.name)
        if !(page.panel.isStill && page.panel.isLate) {
            Group {
                if let newer = doc.newer {
                    PipelineLine(newer.text, .body, DS.Color.pipelineWarnText).padding(.trailing, P.captionTrailing)
                    if let show = newer.action { PipelineActionButton(action: show.styled(.outline), target: target) }
                } else {
                    if case .plan(let plan) = doc.body { PipelinePlanCaption(doc: doc, plan: plan, target: target) } else if let caption = doc.caption { self.caption(caption) }
                    if case .fix(let fix) = doc.body, let held = fix.held { caption(held) }
                }
                ForEach(doc.actions, id: \.self) { action in PipelineActionButton(action: self.action(action, doc), target: target) }
            }
            .disabled(page.panel.isStill)
        }
    }

    private func caption(_ text: String) -> some View { PipelineLine(text, .body, DS.Color.textSecondary).padding(.trailing, P.captionTrailing) }

    /// O sim leva o `hash` do que está na tela, nunca outro. Save leva só o que mudou.
    private func action(_ action: DocAction, _ doc: PanelDoc) -> DocAction {
        var action = action
        if case .settings(let groups) = doc.body, action.id == "settings.save" {
            let values = controller.drafts.changes(groups, of: doc.node, in: page.name)
            if values.isEmpty { action.off = String(localized: "Nothing changed", bundle: .module) } else { action.args["values"] = .object(values) }
        } else if let hash = doc.body.hash, action.args["hash"] != nil {
            action.args["hash"] = .text(hash)
        }
        return action
    }
}

extension DocAction {
    func styled(_ style: Style) -> DocAction {
        var mine = self
        mine.style = style
        return mine
    }
}

/// O corpo: um desenho para cada `kind` de `PanelDoc`.
private struct PipelinePanelBody: View {
    let controller: PipelinesController
    let page: PipelinePage

    var body: some View {
        let panel = page.panel
        Group {
            if panel.doc == nil, let problem = panel.problem {
                PipelineBodyScroll { PipelineNothing(empty: .init(title: problem.text, action: problem.action), mark: nil, target: target) }
            } else if let doc = panel.drawn {
                PipelineBodyView(controller: controller, page: page, doc: doc)
                    .id("\(panel.turn) \(doc.node) \(doc.tab) \(doc.body.key)")
                    .disabled(panel.isStill)
                    .allowsHitTesting(!panel.isStill)
            } else if panel.isLate {
                PipelineLine(String(localized: "Opening \(page.panel.place.flatMap { page.canvas?.box($0.node)?.node.name } ?? page.name)", bundle: .module), .body, DS.Color.pipelineFourth)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                Color.clear
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var target: PipelineCommand.Target { .pipeline(page.name) }
}

extension PanelDoc.Body {
    /// Outro arquivo, outro plano ou outro tipo de corpo: a folha volta para o começo.
    fileprivate var key: String {
        switch self {
        case .arrives: "arrives"
        case .live: "live"
        case .data: "data"
        case .code(let code): "code \(code.file)"
        case .logs: "logs"
        case .fix(let fix): "fix \(fix.hash)"
        case .plan(let plan): "plan \(plan.hash)"
        case .terminal: "terminal"
        case .settings: "settings"
        case .held: "held"
        case .versions: "versions"
        case .build: "build"
        case .empty: "empty"
        case .unknown: "unknown"
        }
    }
}

/// Um corpo comum: rola inteiro, com a folga das imagens.
struct PipelineBodyScroll<Content: View>: View {
    var paddingV: CGFloat = P.paddingV
    /// Quem só tem um aviso no meio ocupa a altura toda.
    var fills = true
    @ViewBuilder let content: Content

    var body: some View {
        GeometryReader { room in
            ScrollView {
                content.environment(\.pipelineRoom, max(0, room.size.width - P.paddingH * 2))
                    .padding(.horizontal, P.paddingH).padding(.vertical, paddingV)
                    .frame(maxWidth: .infinity, minHeight: fills ? room.size.height : nil, alignment: .topLeading)
            }
        }
    }
}

extension EnvironmentValues {
    /// A largura que sobra para um corpo do painel.
    @Entry var pipelineRoom: CGFloat = 0
}

private struct PipelineBodyView: View {
    let controller: PipelinesController
    let page: PipelinePage
    let doc: PanelDoc

    var body: some View {
        let target = PipelineCommand.Target.pipeline(page.name)
        switch doc.body {
        case .arrives(let arrives): PipelineBodyScroll { PipelineArrivesBody(arrives: arrives) }
        case .live(let live): PipelineLiveBody(page: page, live: live)
        case .data(let rows): PipelineDataBody(page: page, doc: doc, data: rows)
        case .code(let code): PipelineCodeBody(page: page, code: code)
        case .logs(let logs): PipelineLogsBody(page: page, logs: logs)
        case .fix(let fix): PipelineBodyScroll { PipelineFixBody(fix: fix) }
        case .plan(let plan): PipelineBodyScroll(paddingV: P.paddingVPlan) { PipelinePlanBody(page: page, doc: doc, plan: plan, target: target) }
        case .terminal(let lines): PipelineTerminalBody(lines: lines)
        case .settings(let groups): PipelineBodyScroll { PipelineSettingsBody(drafts: controller.drafts, name: page.name, doc: doc, groups: groups, target: target) }
        case .held(let held): PipelineHeldBody(page: page, held: held)
        case .versions(let rows): PipelineBodyScroll { PipelineVersionsBody(rows: rows, target: target) }
        case .build(let build): PipelineBodyScroll { PipelineBuildBody(doc: doc, build: build) }
        case .empty(let empty): PipelineBodyScroll { PipelineNothing(empty: empty, mark: doc.mark, target: target) }
        case .unknown: PipelineBodyScroll { PipelineLine(String(localized: "Update Racky to see this.", bundle: .module), .body, DS.Color.textSecondary) }
        }
    }
}
