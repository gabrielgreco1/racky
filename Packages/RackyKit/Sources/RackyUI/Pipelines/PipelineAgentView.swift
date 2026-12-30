import RackyCore
import RackyDesignSystem
import RackyProtocol
import AppKit
import SwiftUI

private typealias M = PipelineMetrics

/// Medidas da coluna do agente, das imagens (Web, Main e Apps).
private enum A {
    static let mark: CGFloat = 22
    static let gap: CGFloat = 10
    static let job: CGFloat = 4
    static let buildingV: CGFloat = 12
    static let buildingBottom: CGFloat = 14
    static let buildingShare: CGFloat = 0.45
    static let buildingMost = 6
    static let needsMost = 3
    static let others: CGFloat = 26
    static let message: CGFloat = 15
    static let messageBuilding: CGFloat = 14
    static let fact: CGFloat = 11
    static let dot: CGFloat = 8
    static let dotTop: CGFloat = 5
    static let factMark: CGFloat = 16
    static let bubble: CGFloat = 284
    static let card: CGFloat = 12
    static let cardPadding: CGFloat = 11
    static let needPadding: CGFloat = 9
    static let option: CGFloat = 32
    static let optionV: CGFloat = 5
    static let askedGap: CGFloat = 3
    static let foot: CGFloat = 12
    static let ideaV: CGFloat = 8  // com a linha da borda
    static let ideaH: CGFloat = 13
    static let field: CGFloat = 6
    static let fieldLeading: CGFloat = 13
    static let fieldInset = CGSize(width: 2, height: 8)
    static let fieldMost: CGFloat = 160
    static let send: CGFloat = 32
    static let sendSmall: CGFloat = 28
    static let sendRadius: CGFloat = 9
    static let sendSmallRadius: CGFloat = 7
    static let sendIcon: CGFloat = 16
}

/// A coluna do agente: o que ele está fazendo, a conversa, o que ele pergunta e o campo de pedir.
struct PipelineAgentArea: View {
    let controller: PipelinesController
    let page: PipelinePage

    var body: some View {
        GeometryReader { room in
            VStack(spacing: 0) {
                header.frame(maxWidth: .infinity, minHeight: M.headerHeight, alignment: .leading).overlay(alignment: .bottom) { PipelineRule() }
                if let doc = page.agent {
                    let isBuilding = page.replay == nil && !doc.building.isEmpty
                    if isBuilding { PipelineCapped(most: room.size.height * A.buildingShare) { building(doc.building) } }
                    PipelineConversation(controller: controller, page: page, doc: doc, isBeside: isBuilding).id(page.replay == nil)
                    PipelineAskArea(controller: controller, page: page, doc: doc)
                } else {
                    Spacer(minLength: 0)
                }
            }
        }
        .background(DS.Color.panel)
        .a11y(.pipelinesAgent, label: page.agent?.agent?.title)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text("Agent", bundle: .module))
    }

    @ViewBuilder private var header: some View {
        if let doc = page.agent {
            HStack(spacing: A.gap) {
                if let agent = doc.agent {
                    PipelineMark(.logo(agent.id), size: A.mark)
                    VStack(alignment: .leading, spacing: 0) {
                        PipelineLine(agent.title, .bodyStrong)
                        if !agent.text.isEmpty { PipelineLine(agent.text, .small, DS.Color.textSecondary) }
                    }
                }
                Spacer(minLength: 0)
                if let state = doc.state { PipelineLine(state.text, .small, PipelineTone(state.tone).soft).fixedSize() }
            }
            .padding(.horizontal, M.paddingH)
            .accessibilityElement(children: .combine)
        }
    }

    private func building(_ jobs: [AgentDoc.Building]) -> some View {
        ViewThatFits(in: .vertical) {
            self.jobs(jobs)
            ScrollView { self.jobs(jobs) }
        }
        .background(DS.Color.pipelineBuilding)
        .overlay(alignment: .bottom) { PipelineRule() }
    }

    private func jobs(_ jobs: [AgentDoc.Building]) -> some View {
        VStack(alignment: .leading, spacing: A.gap) {
            PipelineLine(String(localized: "Being built now", bundle: .module), .smallStrong, DS.Color.pipelineSecond).accessibilityAddTraits(.isHeader)
            PipelineSome(page: page, list: "building", items: jobs, most: A.buildingMost) { PipelineJob(name: page.name, job: $0) }
        }
        .padding(.horizontal, M.paddingH).padding(.top, A.buildingV).padding(.bottom, A.buildingBottom)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Tem a altura do conteúdo, e não passa de `most`.
struct PipelineCapped: Layout {
    let most: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard let view = subviews.first else { return .zero }
        let ideal = view.sizeThatFits(ProposedViewSize(width: proposal.width, height: nil))
        return CGSize(width: proposal.width ?? ideal.width, height: min(most, ideal.height))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        subviews.first?.place(at: bounds.origin, proposal: ProposedViewSize(bounds.size))
    }
}

/// Os primeiros, e um botão que conta e mostra o resto.
private struct PipelineSome<Item: Identifiable, Row: View>: View {
    let page: PipelinePage
    let list: String
    let items: [Item]
    let most: Int
    @ViewBuilder let row: (Item) -> Row

    var body: some View {
        let isAll = items.count <= most || page.opened.contains(list)
        ForEach(isAll ? items : Array(items.prefix(most))) { row($0) }
        if !isAll {
            ActionButton(.pipelinesShowAll, id: .pipelinesAgentOthers(list), argument: .select("\(page.name)|\(list)")) {
                PipelineLine(String(localized: "pipelines.others", defaultValue: "\(items.count - most) more", bundle: .module), .small, DS.Color.textSecondary).fixedSize()
                    .padding(.horizontal, DS.Space.s2).frame(height: A.others)
            }
            .buttonStyle(PipelineQuietStyle(radius: A.sendSmallRadius))
            .padding(.horizontal, -DS.Space.s2)
        }
    }
}

private struct PipelineJob: View {
    let name: String
    let job: AgentDoc.Building

    var body: some View {
        ActionButton(.pipelinesSelect, id: .pipelinesAgentJob(job.node), argument: .select("\(name)|\(job.node)")) {
            HStack(spacing: A.gap) {
                PipelineMark(job.mark, size: A.mark)
                VStack(alignment: .leading, spacing: A.job) {
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: DS.Space.s2) {
                            PipelineLine(job.title, .smallMedium).fixedSize()
                            Spacer(minLength: 0)
                            PipelineLine(job.stage, .small, DS.Color.textSecondary).fixedSize()
                        }
                        VStack(alignment: .leading, spacing: 0) {
                            PipelineWrap(job.title, .smallMedium)
                            PipelineWrap(job.stage, .small, DS.Color.textSecondary)
                        }
                    }
                    PipelineTrack(progress: job.progress)
                }
                if let by = job.by { PipelineMark(.logo(by.rawValue), size: A.factMark) }
            }
        }
        .buttonStyle(HaloStyle())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: "\(job.title), \(job.stage)"))
        .accessibilityValue(Text(job.progress.formatted(.percent.precision(.fractionLength(0)))))
        .accessibilityAddTraits(.isButton)
    }

    /// O cinza do mouse passa das bordas: a linha não ganha folga por causa dele.
    private struct HaloStyle: ButtonStyle {
        func makeBody(configuration: Configuration) -> some View { Look(configuration: configuration) }

        private struct Look: View {
            let configuration: Configuration
            @State private var isHovered = false
            @Environment(\.isFocused) private var isFocused

            var body: some View {
                configuration.label
                    .background {
                        if isHovered { RoundedRectangle(cornerRadius: A.card, style: .circular).fill(DS.Color.sidebarSelected).padding(-A.job) }
                    }
                    .contentShape(Rectangle())
                    .onHover { isHovered = $0 }
                    .pipelineFocusRing(isFocused, radius: M.buttonRadius)
            }
        }
    }
}

/// A conversa. Quem está no fim acompanha; quem subiu para ler fica onde está.
private struct PipelineConversation: View {
    let controller: PipelinesController
    let page: PipelinePage
    let doc: AgentDoc
    let isBeside: Bool

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: isBeside ? A.messageBuilding : A.message) {
                ForEach(page.replay?.messages ?? doc.messages) { PipelineMessage(message: $0) }
                if page.replay == nil {
                    ForEach(doc.questions) { PipelineQuestion(controller: controller, page: page, question: $0, agent: doc.agent?.title ?? "") }
                    PipelineSome(page: page, list: "needs", items: doc.needs, most: A.needsMost) { need($0) }
                }
            }
            .padding(.horizontal, M.paddingH).padding(.vertical, isBeside ? A.message : M.paddingH)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .defaultScrollAnchor(.bottom, for: .initialOffset)
        .defaultScrollAnchor(.bottom, for: .sizeChanges)
        .defaultScrollAnchor(.top, for: .alignment)
        .frame(maxHeight: .infinity)
    }

    private func need(_ need: AgentDoc.Need) -> some View {
        HStack(spacing: A.gap) {
            PipelineMark(need.mark, size: A.mark)
            PipelineWrap(need.text, .bodyMedium).frame(maxWidth: .infinity, alignment: .leading)
            if let action = need.action { PipelineActionButton(action: action, target: .pipeline(page.name), size: .card) }
        }
        .padding(.leading, A.cardPadding).padding([.trailing, .vertical], A.needPadding)
        .background(DS.Color.pipelineInfoBack, in: RoundedRectangle(cornerRadius: A.card, style: .circular))
        .accessibilityElement(children: .contain)
    }
}

/// Uma frase curta tem a largura dela; uma que quebra ocupa a largura toda, sem encolher até a maior linha.
private struct PipelineBubble: Layout {
    let most: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard let view = subviews.first else { return .zero }
        let width = min(view.sizeThatFits(.unspecified).width, most, proposal.width ?? most)
        return CGSize(width: width, height: view.sizeThatFits(ProposedViewSize(width: width, height: nil)).height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        subviews.first?.place(at: bounds.origin, proposal: ProposedViewSize(bounds.size))
    }
}

/// O que o agente disse, com o Markdown dele desenhado como na web. Uma frase só é a mesma letra de sempre.
private struct PipelineProse: View, Equatable {
    let text: String

    var body: some View {
        VStack(alignment: .leading, spacing: DS.Space.s2_5) {
            ForEach(Array(AgentProse.blocks(text).enumerated()), id: \.offset) { _, block in
                switch block {
                case .text(let said): line(said)
                case .title(let said): line(said, PipelineFont(size: 14, line: 21, weight: 600))
                case .item(let mark, let depth, let said):
                    HStack(alignment: .top, spacing: DS.Space.s2) {
                        PipelineWrap(mark, .pageText, DS.Color.textTertiary)
                        line(said)
                    }
                    .padding(.leading, CGFloat(depth) * DS.Space.s4)
                case .code(let code):
                    ScrollView(.horizontal, showsIndicators: false) {
                        PipelineWrap(code, .bodyMono).fixedSize().padding(DS.Space.s2_5)
                    }
                    .background(DS.Color.sidebarSelected, in: RoundedRectangle(cornerRadius: A.card, style: .circular))
                case .table(let rows):
                    ScrollView(.horizontal, showsIndicators: false) {
                        Grid(alignment: .topLeading, horizontalSpacing: DS.Space.s4, verticalSpacing: DS.Space.s1_5) {
                            ForEach(Array(rows.enumerated()), id: \.offset) { n, row in
                                GridRow { ForEach(Array(row.enumerated()), id: \.offset) { _, cell in line(cell, n == 0 ? .bodyStrong : .body) } }
                            }
                        }
                        .fixedSize()
                    }
                }
            }
        }
        .textSelection(.enabled)
    }

    private func line(_ said: AttributedString, _ font: PipelineFont = .pageText) -> some View {
        var said = said
        for run in said.runs {
            guard let marks = run.inlinePresentationIntent else { continue }
            var own = font
            if marks.contains(.stronglyEmphasized) { own.weight = 600 }
            if marks.contains(.code) { own.mono = true; own.size = font.size - 1.5 }
            said[run.range].font = Font(own.nsFont() as CTFont)
        }
        for run in said.runs where run.link != nil { said[run.range].underlineStyle = .single }
        return Text(said).foregroundStyle(DS.Color.textPrimary).pipelineParagraph(font).tint(DS.Color.textPrimary)
    }
}

private struct PipelineMessage: View {
    let message: DocMessage

    var body: some View {
        switch message.kind {
        case .user:
            PipelineBubble(most: A.bubble) {
                PipelineWrap(message.text ?? "", .body).textSelection(.enabled).padding(.horizontal, A.card).padding(.vertical, DS.Space.s2)
            }
                .background(DS.Color.accent, in: RoundedRectangle(cornerRadius: A.card, style: .circular))
                .frame(maxWidth: .infinity, alignment: .trailing)
        case .say: PipelineProse(text: message.text ?? "").equatable()
        case .step:
            HStack(alignment: .top, spacing: A.fact) {
                if let mark = message.mark {
                    PipelineMark(mark, size: A.factMark).padding(.top, DSMetrics.hairline).padding(.horizontal, -A.job)
                } else {
                    Circle().fill(PipelineTone(message.tone).dot).frame(width: A.dot, height: A.dot).padding(.top, A.dotTop)
                }
                VStack(alignment: .leading, spacing: 0) {
                    if let title = message.title, !title.isEmpty { PipelineWrap(title, .bodyMedium) }
                    if let text = message.text, !text.isEmpty {
                        PipelineWrap(PipelineWrap.filled(text, .body, width: M.agent - M.paddingH * 2 - A.dot - A.fact), .body, DS.Color.textSecondary)
                    }
                }
            }
            .accessibilityElement(children: .combine)
        }
    }
}

/// Uma pergunta. A primeira opção é a do agente. Respondida, vira uma linha.
private struct PipelineQuestion: View {
    let controller: PipelinesController
    let page: PipelinePage
    let question: AgentDoc.Question
    let agent: String

    var body: some View {
        if let answer = question.answer {
            HStack(alignment: .top, spacing: A.needPadding) {
                if let mark = question.mark { PipelineMark(mark, size: A.factMark).padding(.top, DSMetrics.hairline) }
                (Text(verbatim: question.text + " ").foregroundStyle(DS.Color.textSecondary) + Text(verbatim: answer).foregroundStyle(DS.Color.textPrimary)).pipelineParagraph(.body)
            }
            .accessibilityElement(children: .combine)
        } else {
            VStack(alignment: .leading, spacing: DS.Space.s1_5) {
                HStack(alignment: .top, spacing: A.needPadding) {
                    if let mark = question.mark { PipelineMark(mark, size: A.factMark).padding(.top, DSMetrics.hairline) }
                    PipelineWrap(question.text, .bodyMedium)
                }
                .padding(.bottom, A.askedGap)
                ForEach(Array(question.options.enumerated()), id: \.offset) { index, option in
                    ActionButton(.pipelinesAnswer, id: .pipelinesAgentOption(question.id, String(index)), argument: .select("\(page.name)|\(question.id)|\(option)")) {
                        HStack(spacing: A.needPadding) {
                            PipelineWrap(option, .body)
                            Spacer(minLength: 0)
                            if index == 0, let first = agent.split(separator: " ").first {
                                PipelineLine(String(localized: "\(String(first))'s choice", bundle: .module), .small, DS.Color.pipelineAIText).fixedSize()
                            }
                        }
                        .padding(.horizontal, A.gap).padding(.vertical, A.optionV)
                        .frame(maxWidth: .infinity, minHeight: A.option, alignment: .leading)
                    }
                    .buttonStyle(PipelineQuietStyle(line: DS.Color.accent))
                    .accessibilityLabel(Text(verbatim: option))
                }
                PipelineWriting(
                    drafts: controller.drafts, key: PipelineDrafts.answer(page.name, question.id), placeholder: String(localized: "Your answer", bundle: .module), label: question.text,
                    id: .pipelinesAgentAnswer(question.id), sendID: .pipelinesAgentAnswerSend(question.id), action: .pipelinesAnswer, argument: .select("\(page.name)|\(question.id)"),
                    isSmall: true)
                    .padding(.top, DS.Space.s0_5)
            }
            .padding(A.cardPadding)
            .background(DS.Color.overlaySolid, in: RoundedRectangle(cornerRadius: A.card, style: .circular))
            .overlay { RoundedRectangle(cornerRadius: A.card, style: .circular).strokeBorder(DS.Color.accent, lineWidth: DSMetrics.hairline).allowsHitTesting(false) }
            .accessibilityElement(children: .contain)
            .accessibilityLabel(Text(verbatim: question.text))
        }
    }
}

/// O rodapé: consertar sozinho, uma ideia e o campo de pedir.
private struct PipelineAskArea: View {
    let controller: PipelinesController
    let page: PipelinePage
    let doc: AgentDoc

    var body: some View {
        VStack(alignment: .leading, spacing: A.foot) {
            if let auto = doc.autoFix {
                // Ligar pergunta antes; desligar é na hora.
                let flip = DocAction(id: "auto_fix", label: auto.title, style: .primary, args: ["on": .flag(!auto.on)], ask: auto.on ? nil : auto.ask)
                ActionButton(.pipelinesDo, id: .pipelinesAgentAutoFix, argument: PipelineCommand(flip, on: .pipeline(page.name)).argument) {
                    VStack(alignment: .leading, spacing: 0) {
                        PipelineWrap(auto.title, .bodyMedium)
                        if !auto.text.isEmpty { PipelineWrap(auto.text, .small, DS.Color.textSecondary) }
                    }
                }
                .buttonStyle(PipelineSwitchStyle(isOn: auto.on))
                .pipelineToggle(auto.title, isOn: auto.on)
                .accessibilityHint(Text(verbatim: auto.text))
            }
            if let idea = doc.suggestion {
                ActionButton(.pipelinesAsk, id: .pipelinesAgentSuggestion, argument: .select("\(page.name)|\(idea.text)")) {
                    HStack(spacing: DS.Space.s2) {
                        if let mark = idea.mark { PipelineMark(mark, size: A.factMark) }
                        PipelineWrap(idea.text, .body, DS.Color.pipelineSoft)
                    }
                    .padding(.horizontal, A.ideaH).padding(.vertical, A.ideaV)
                }
                .buttonStyle(PipelineQuietStyle(radius: M.paddingH + DSMetrics.hairline, line: DS.Color.pipelineSegment))
                .accessibilityLabel(Text(verbatim: idea.text))
            }
            if let off = doc.ask.off {
                PipelineWrap(off, .body, DS.Color.textSecondary)
            } else {
                PipelineWriting(
                    drafts: controller.drafts, key: PipelineDrafts.agent(page.name), placeholder: doc.ask.placeholder, label: doc.ask.placeholder, id: .pipelinesAgentField,
                    sendID: .pipelinesAgentSend, action: .pipelinesAsk, argument: .select(page.name), focus: controller, escape: {
                        if page.isAgentOpen { _ = controller.escape() } else { controller.focusCanvas() }
                    })
            }
        }
        .padding(.horizontal, M.paddingH).padding(.vertical, A.foot)
        .frame(maxWidth: .infinity, alignment: .leading)
        .overlay(alignment: .top) { PipelineRule() }
    }
}

// MARK: O campo

/// Cresce com o texto. ⌘⏎ manda; Enter sozinho é outra linha. O texto é um rascunho do controlador: sair da página não o apaga.
struct PipelineWriting: View {
    let drafts: PipelineDrafts
    let key: String
    let placeholder: String
    let label: String
    let id: A11yID
    let sendID: A11yID
    let action: ActionID
    let argument: ActionArgument
    var isSmall = false
    /// Quem pede o foco para este campo.
    var focus: PipelinesController?
    var escape: (() -> Void)?
    @State private var isFocused = false
    @Environment(\.actionRegistry) private var registry

    var body: some View {
        let text = Binding { drafts.texts[key] ?? "" } set: { drafts.texts[key] = $0.isEmpty ? nil : $0 }
        let shape = RoundedRectangle(cornerRadius: isSmall ? A.sendRadius : A.card, style: .circular)
        HStack(alignment: .bottom, spacing: DS.Space.s2) {
            PipelineTextField(
                text: text, placeholder: placeholder, label: label, inset: A.fieldInset, most: A.fieldMost, asked: focus?.agentFocus ?? 0, taken: { focus?.agentFocusTaken = $0 },
                known: focus?.agentFocusTaken ?? 0, submit: { Task { await registry?.performFromUI(action, argument, explainingRefusal: true) } }, escape: escape, focused: { isFocused = $0 })
                .a11y(id, kind: "textarea", label: label, value: text.wrappedValue)
            ActionButton(action, id: sendID, argument: argument) {
                PipelineIcon(.send, size: A.sendIcon, weight: 2).foregroundStyle(DS.Color.textOnPrimary)
                    .frame(width: isSmall ? A.sendSmall : A.send, height: isSmall ? A.sendSmall : A.send)
            }
            .buttonStyle(SendStyle(radius: isSmall ? A.sendSmallRadius : A.sendRadius))
            .padding(.vertical, isSmall ? DS.Space.s0_5 : DSMetrics.hairline)
            .accessibilityLabel(Text("Send", bundle: .module))
        }
        .padding(.leading, A.fieldLeading).padding([.trailing, .vertical], A.field)
        .background(DS.Color.canvas, in: shape)
        .overlay { shape.strokeBorder(DS.Color.pipelineSegment, lineWidth: DSMetrics.hairline).allowsHitTesting(false) }
        .pipelineFocusRing(isFocused, radius: isSmall ? A.sendRadius : A.card)
    }

    private struct SendStyle: ButtonStyle {
        let radius: CGFloat

        func makeBody(configuration: Configuration) -> some View { Look(radius: radius, configuration: configuration) }

        private struct Look: View {
            let radius: CGFloat
            let configuration: Configuration
            @State private var isHovered = false
            @Environment(\.isFocused) private var isFocused

            var body: some View {
                configuration.label.background(isHovered ? .white : DS.Color.primary, in: RoundedRectangle(cornerRadius: radius, style: .circular))
                    .opacity(configuration.isPressed ? M.pressedOpacity : 1).onHover { isHovered = $0 }.pipelineFocusRing(isFocused, radius: radius)
            }
        }
    }
}

/// Um campo de várias linhas com a letra destas telas.
struct PipelineTextField: NSViewRepresentable {
    @Binding var text: String
    let placeholder: String
    let label: String
    var font = PipelineFont.body
    let inset: CGSize
    var least: CGFloat = 0
    let most: CGFloat
    /// Pedido de foco número `asked`; `known` = o último já atendido.
    var asked = 0
    var taken: (Int) -> Void = { _ in }
    var known = 0
    var submit: () -> Void = {}
    var escape: (() -> Void)?
    var focused: (Bool) -> Void = { _ in }

    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: PipelineTextField
        var done: Int
        let hint = NSTextField(labelWithString: "")

        init(_ parent: PipelineTextField) {
            self.parent = parent
            done = parent.known
        }

        func textDidChange(_ notification: Notification) {
            guard let view = notification.object as? PromptTextView else { return }
            hint.isHidden = !view.string.isEmpty
            if parent.text != view.string { parent.text = view.string }
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    private var face: [NSAttributedString.Key: Any] {
        let look = NSMutableParagraphStyle(), made = font.nsFont()
        look.minimumLineHeight = font.line
        look.maximumLineHeight = font.line
        return [.font: made, .foregroundColor: NSColor(DS.Color.textPrimary), .paragraphStyle: look, .baselineOffset: font.line + made.descender - font.baseline]
    }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView(), view = PromptTextView(frame: .zero)
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.scrollerStyle = .overlay
        view.isRichText = false
        view.importsGraphics = false
        view.allowsUndo = true
        view.drawsBackground = false
        view.insertionPointColor = NSColor(DS.Color.textPrimary)
        view.isAutomaticQuoteSubstitutionEnabled = false
        view.isAutomaticDashSubstitutionEnabled = false
        view.isAutomaticTextReplacementEnabled = false
        view.isAutomaticSpellingCorrectionEnabled = false
        view.isHorizontallyResizable = false
        view.isVerticallyResizable = true
        view.autoresizingMask = [.width]
        view.textContainerInset = inset
        view.textContainer?.widthTracksTextView = true
        view.textContainer?.lineFragmentPadding = 0
        view.focusRingType = .none
        view.typingAttributes = face
        view.delegate = context.coordinator
        scroll.documentView = view
        let hint = context.coordinator.hint
        hint.isSelectable = false
        hint.lineBreakMode = .byTruncatingTail
        hint.setAccessibilityElement(false)
        view.addSubview(hint)
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        let keeper = context.coordinator
        keeper.parent = self
        guard let view = scroll.documentView as? PromptTextView else { return }
        view.setAccessibilityLabel(label)
        view.setAccessibilityPlaceholderValue(placeholder)
        view.onSubmit = submit
        view.onEscape = escape
        view.onFocusChange = focused
        if view.string != text, !view.hasMarkedText() {
            view.textStorage?.setAttributedString(NSAttributedString(string: text, attributes: face))
            view.typingAttributes = face
        }
        let words = face.merging([.foregroundColor: NSColor(DS.Color.pipelineFourth)]) { $1 }
        keeper.hint.attributedStringValue = NSAttributedString(string: placeholder, attributes: words)
        keeper.hint.isHidden = !text.isEmpty
        // O campo de rótulo do sistema tem 2 pontos de folga de cada lado.
        keeper.hint.frame = CGRect(x: inset.width - 2, y: inset.height, width: max(0, view.bounds.width - inset.width * 2 + 4), height: font.line)
        if asked > keeper.done {
            keeper.done = asked
            taken(asked)
            Task { @MainActor [weak view] in
                await Task.yield()
                guard let view, let window = view.window, window.makeFirstResponder(view) else { return }
                view.placeCaretAtEnd()
            }
        }
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView scroll: NSScrollView, context: Context) -> CGSize? {
        guard let view = scroll.documentView as? PromptTextView else { return nil }
        let width = proposal.width ?? scroll.frame.width
        if width > 0, width.isFinite, abs(view.frame.width - width) > 0.5 {
            view.setFrameSize(NSSize(width: width, height: view.frame.height))
            context.coordinator.hint.setFrameSize(NSSize(width: max(0, width - inset.width * 2 + 4), height: font.line))
        }
        let tall = view.string.isEmpty ? font.line + inset.height * 2 : view.contentHeight
        return CGSize(width: width, height: min(max(tall, least), most))
    }
}
