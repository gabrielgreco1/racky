import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

// O que espera um sim: o conserto e o plano. Tudo que entra no `hash` está aqui na tela, e nada daqui aprova sozinho.

private typealias P = PipelinePanelMetrics

struct PipelineFixBody: View {
    let fix: PanelDoc.Fix

    var body: some View {
        VStack(alignment: .leading, spacing: P.fixGap) {
            if let why = fix.why, !why.isEmpty { Text(verbatim: why).pipelineParagraph(.note).foregroundStyle(DS.Color.pipelineSecond).textSelection(.enabled) }
            PipelineFlow(gap: P.testedGap, lineGap: P.testedGapV) {
                PipelineLine(String(localized: "Tested first", bundle: .module), .body, DS.Color.textSecondary)
                ForEach(Array(fix.tested.enumerated()), id: \.offset) { _, check in
                    HStack(alignment: .top, spacing: DS.Space.s1_5) {
                        PipelineSign(state: check.state).padding(.top, P.ringLine)
                        PipelineWrap(check.text, .body)
                    }
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(Text("\(PipelineSign.said(check.state)): \(check.text)", bundle: .module))
                    .accessibilityAddTraits(.isStaticText)
                }
            }
            ForEach(Array(fix.hosts.enumerated()), id: \.offset) { PipelineWarning(host: $0.element.host, $0.element.text) }
            ForEach(Array(fix.warnings.enumerated()), id: \.offset) { PipelineWarning($0.element) }
            ForEach(fix.files) { PipelineDiffBox(file: $0) }
        }
    }
}

private struct PipelineDiffBox: View {
    let file: PanelDoc.Fix.File

    var body: some View {
        PipelineTextBox {
            HStack(spacing: P.whoGap) {
                PipelineMark(file.mark, size: P.fileMark)
                HStack(spacing: 0) {
                    PipelinePath(path: file.file, font: .smallMono.lined(18)).layoutPriority(-1)
                    if !file.note.isEmpty { PipelineLine(", \(file.note)", .cell, DS.Color.textSecondary) }
                }
            }
            .foregroundStyle(DS.Color.textSecondary)
        } content: {
            PipelineTextPane(
                lines: file.lines.map { .init(text: "\($0.op.rawValue) \($0.text)", ink: $0.op.ink ?? DS.Color.textSecondary, back: $0.op.back) },
                style: .init(font: .codeLive, paddingV: P.diffV, leading: P.boxHeadH, trailing: P.boxHeadH, isWhole: true), label: file.file)
        }
    }
}

// MARK: Plano

struct PipelinePlanBody: View {
    let page: PipelinePage
    let doc: PanelDoc
    let plan: PanelDoc.Plan
    let target: PipelineCommand.Target
    @Environment(\.pipelineRoom) private var room

    var body: some View {
        let split = plan.question == nil ? nil : PipelineSides.plan.widths(room), isWide = plan.question == nil || split != nil, list = split?.1 ?? room
        let sides = isWide ? AnyLayout(HStackLayout(alignment: .top, spacing: P.planGap)) : AnyLayout(VStackLayout(alignment: .leading, spacing: P.dataGapV))
        sides {
            if let question = plan.question { ask(question).frame(maxWidth: .infinity, alignment: .leading) }
            VStack(alignment: .leading, spacing: DS.Space.s2) {
                ForEach(Array(plan.warnings.enumerated()), id: \.offset) { PipelineWarning($0.element) }
                ForEach(Array(plan.steps.enumerated()), id: \.offset) { PipelineWarning($0.element.text, $0.element.action, on: target) }
                if let keep = plan.keepData {
                    let flip = DocAction(id: "remove", label: keep.label, args: ["keep_data": .flag(!keep.on)])
                    ActionButton(.pipelinesDo, id: .pipelinesKeepData, argument: PipelineCommand(flip, on: target).argument) { PipelineLine(keep.label, .bodyMedium) }
                        .buttonStyle(PipelineSwitchStyle(isOn: keep.on))
                        .pipelineToggle(keep.label, isOn: keep.on)
                }
                PipelinePlanTable(plan: plan, wide: max(0, list - DSMetrics.hairline * 2))
                if !plan.files.isEmpty {
                    PipelineFlow(gap: P.testedGapV, lineGap: P.testedGapV) {
                        ForEach(plan.files) { PipelineFileButton(name: page.name, file: $0, mark: .icon(.file)) }
                    }
                    .padding(.leading, -P.filePadding)
                }
            }
            .frame(width: list, alignment: .leading)
        }
    }

    private func ask(_ question: PanelDoc.Plan.Question) -> some View {
        VStack(alignment: .leading, spacing: DS.Space.s1_5) {
            PipelineWrap(question.title, .bodyStrong).padding(.bottom, DS.Space.s0_5)
            ForEach(question.options) { option in
                let runs = DocAction(id: "place.step", label: option.title, args: ["node": .text(doc.node), "runs": .text(option.id), "why": .text("")])
                ActionButton(.pipelinesDo, id: .pipelinesOption(option.id), argument: PipelineCommand(runs, on: target).argument) {
                    HStack(spacing: P.optionGap) {
                        PipelineRadio(isOn: option.selected)
                        PipelineMark(option.mark, size: P.settingsGap)
                        VStack(alignment: .leading, spacing: 0) {
                            PipelineWrap(option.title, .bodyMedium)
                            if let text = option.text { PipelineWrap(text, .small.lined(15), DS.Color.pipelineAIText) }
                        }
                        .padding(.vertical, P.optionText)
                    }
                    .padding(.horizontal, P.optionPadding + DSMetrics.hairline).padding(.vertical, DSMetrics.hairline)
                    .frame(maxWidth: .infinity, minHeight: P.option, alignment: .leading)
                }
                .buttonStyle(PipelineQuietStyle(isOn: option.selected, lit: DS.Color.sidebarSelected, line: DS.Color.accent, lineOn: DS.Color.pipelineWireStrong))
                .allowsHitTesting(!option.selected)
                .accessibilityLabel(Text(verbatim: [option.title, option.text].compactMap { $0 }.joined(separator: ", ")))
                .accessibilityAddTraits(option.selected ? .isSelected : [])
            }
            if let text = question.text { PipelineWrap(text, .note, DS.Color.pipelineSecond).padding(.top, DS.Space.s1) }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text(verbatim: question.title))
    }
}

struct PipelineRadio: View {
    let isOn: Bool

    var body: some View {
        Circle().strokeBorder(isOn ? DS.Color.primary : DS.Color.pipelineWireStrong, lineWidth: isOn ? P.radioOn : P.ringLine).frame(width: P.radio, height: P.radio)
            .accessibilityHidden(true)
    }
}

extension View {
    /// Um interruptor para o VoiceOver.
    func pipelineToggle(_ label: String, isOn: Bool) -> some View {
        accessibilityLabel(Text(verbatim: label)).accessibilityAddTraits(.isToggle).accessibilityValue(isOn ? Text("On", bundle: .module) : Text("Off", bundle: .module))
    }
}

/// A lista exata do que vai mudar lá fora.
private struct PipelinePlanTable: View {
    let plan: PanelDoc.Plan
    let wide: CGFloat

    var body: some View {
        // Alguma coisa já andou: aí cada linha diz em que ponto está.
        let isMoving = plan.rows.contains { $0.state != .todo && $0.change != .keep }
        let first = wide * (plan.question == nil ? 0.28 : 0.38), second = wide * (plan.question == nil ? 0.28 : 0.18)
        VStack(spacing: 0) {
            HStack(spacing: 0) {
                ForEach(Array(plan.columns.enumerated()), id: \.offset) { index, label in
                    let wide: CGFloat? = [first, second].dropFirst(index).first
                    PipelineLine(label, .smallMedium, DS.Color.textSecondary).padding(.horizontal, P.optionPadding).padding(.vertical, P.planV)
                        .frame(width: wide, alignment: .leading).frame(maxWidth: wide == nil ? .infinity : nil, alignment: .leading)
                }
            }
            Rectangle().fill(DS.Color.accent).frame(height: DSMetrics.hairline)
            ForEach(Array(plan.rows.enumerated()), id: \.offset) { index, row in
                line(row, first, second, isMoving)
                if index < plan.rows.count - 1 { PipelineRule() }
            }
        }
        .modifier(PipelineFramed())
    }

    private func line(_ row: PanelDoc.Plan.Row, _ first: CGFloat, _ second: CGFloat, _ isMoving: Bool) -> some View {
        let ink = row.change == .keep ? DS.Color.textSecondary : DS.Color.textPrimary
        return HStack(spacing: 0) {
            HStack(spacing: DS.Space.s2) {
                PipelineMark(row.mark, size: P.markSmall)
                PipelineWrap(row.kind, .smallMedium, ink)
            }
            .foregroundStyle(ink)
            .padding(.horizontal, P.optionPadding).frame(width: first, alignment: .leading)
            PipelineWrap(row.name, .smallMono, ink).padding(.horizontal, P.optionPadding).frame(width: second, alignment: .leading)
            HStack(alignment: .top, spacing: P.optionPadding) {
                VStack(alignment: .leading, spacing: 0) {
                    PipelineWrap(row.detail, .small, row.change == .keep ? ink : DS.Color.pipelineSecond)
                    ForEach(Array(notes(row).enumerated()), id: \.offset) { PipelineWrap($0.element.1, .smallMedium, PipelineTone($0.element.0).soft) }
                    if let error = row.error { PipelineWrap(error, .small, PipelineTone(.bad).soft) }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                if isMoving, row.change != .keep { step(row.state) }
            }
            .padding(.horizontal, P.optionPadding)
        }
        .padding(.vertical, P.planV)
        .background(row.change == .delete || row.change == .replace ? DS.Color.pipelineLost : .clear)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isStaticText)
    }

    /// O que muda numa linha, em palavras: a cor sozinha não conta para todo mundo.
    private func notes(_ row: PanelDoc.Plan.Row) -> [(DocTone, String)] {
        let isLost = row.change == .delete || row.change == .replace
        var notes: [(DocTone, String)] = []
        if isLost, row.keeps {
            notes.append((.bad, String(localized: "has data, will be deleted", bundle: .module)))
        } else if row.change == .delete, plan.does != .remove {
            notes.append((.bad, String(localized: "will be deleted", bundle: .module)))
        } else if row.change == .replace {
            notes.append((.bad, String(localized: "will be created again", bundle: .module)))
        } else if row.change == .update {
            notes.append((.neutral, String(localized: "will change", bundle: .module)))
        } else if row.change == .keep {
            notes.append((.neutral, String(localized: "stays as it is", bundle: .module)))
        }
        if row.isPublic { notes.append((.warn, String(localized: "open to the internet", bundle: .module))) }
        return notes
    }

    private func step(_ state: PanelDoc.Plan.Row.State) -> some View {
        Group {
            switch state {
            case .todo: PipelineSign(state: .waiting)
            case .doing: PipelineWheel(color: DS.Color.primary, rest: DS.Color.pipelineOutline, line: PipelineBoxMetrics.wheelLine).frame(width: P.ring, height: P.ring)
            case .done: PipelineSign(state: .ok)
            case .failed: Circle().fill(DS.Color.destructive).frame(width: PipelineBoxMetrics.dotWhere, height: PipelineBoxMetrics.dotWhere)
            }
        }
        .frame(width: P.markSmall, height: P.markSmall)
        .accessibilityElement()
        .accessibilityLabel(Text(verbatim: said(state)))
    }

    private func said(_ state: PanelDoc.Plan.Row.State) -> String {
        switch state {
        case .todo: String(localized: "Waiting", bundle: .module)
        case .doing: String(localized: "pipelines.now", defaultValue: "Now", bundle: .module)
        case .done: String(localized: "Done", bundle: .module)
        case .failed: String(localized: "Failed", bundle: .module)
        }
    }
}

/// A conta e o preço, à esquerda do botão. Com outra conta para escolher, e nada criado ainda, abre a lista delas.
struct PipelinePlanCaption: View {
    let doc: PanelDoc
    let plan: PanelDoc.Plan
    let target: PipelineCommand.Target
    @State private var frame = CGRect.zero
    @Environment(\.actionRegistry) private var registry
    @Environment(\.overlayRouter) private var router

    var body: some View {
        if let caption = doc.caption {
            if plan.accounts.count > 1, plan.does != .remove, doc.isApprovable {
                // lint-ui: allow buttons abre a lista de contas; cada item dispara a própria ação
                Button {
                    DSMenuPanel.present(
                        router: router, registry: registry, name: "pipelineAccount", anchor: frame, width: DSMetrics.contextMenuWidth, entries: entries, alignment: .trailing,
                        itemFont: DS.Font.body)
                } label: {
                    HStack(spacing: P.optionText) {
                        PipelineLine(caption, .body, DS.Color.textSecondary)
                        PipelineIcon(.down, size: P.radio).foregroundStyle(DS.Color.textSecondary)
                    }
                    .padding(.horizontal, DS.Space.s2).frame(height: P.tab)
                }
                .buttonStyle(PipelineQuietStyle())
                .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { frame = $0 }
                .accessibilityLabel(Text(verbatim: caption))
                .a11y(.pipelinesAccount, kind: "button", label: caption)
            } else {
                PipelineLine(caption, .body, DS.Color.textSecondary).padding(.trailing, P.captionTrailing)
            }
        }
    }

    private var entries: [DSMenuEntry] {
        plan.accounts.map { account in
            let choose = DocAction(id: "place.account", label: account.label, args: ["account": .text(account.id)], off: account.off)
            return .item(DSMenuItem(
                account.id, "\(account.label), \(account.text)", checked: account.selected, disabledReason: account.off, action: .pipelinesDo,
                argument: PipelineCommand(choose, on: target).argument))
        }
    }
}
