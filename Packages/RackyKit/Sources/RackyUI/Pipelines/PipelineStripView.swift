import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

private typealias M = PipelineMetrics

/// A faixa entre o cabeçalho e o desenho. A altura é a mesma antes de o documento chegar: nada pula.
struct PipelineStripView: View {
    let page: PipelinePage

    var body: some View {
        Group {
            switch page.strip {
            case .live(let live): PipelineLiveStrip(live: live, page: page)
            case .runs(let runs): PipelineRunsStrip(runs: runs, page: page)
            case .places(let places): PipelinePlacesStrip(places: places, name: page.name)
            case nil: Color.clear
            }
        }
        .frame(maxWidth: .infinity, minHeight: page.isLive || page.strip == nil ? M.stripHeight : M.stripRunsHeight, alignment: .leading)
        .fixedSize(horizontal: false, vertical: true)
        .overlay(alignment: .bottom) { PipelineRule() }
        .a11y(.pipelinesStrip)
    }
}

private struct PipelineLiveStrip: View {
    let live: PipelineDoc.Strip.Live
    let page: PipelinePage

    var body: some View {
        let last = page.last, source = last.flatMap { page.canvas?.box($0.source)?.node }
        HStack(spacing: M.liveGap) {
            Circle().fill(dot(last)).frame(width: M.liveDot, height: M.liveDot)
            if let title = source?.title ?? live.title {
                HStack(spacing: M.choiceGap) {
                    if let mark = source?.mark ?? live.mark {
                        PipelineMark(mark, size: M.liveLogo).clipShape(RoundedRectangle(cornerRadius: M.liveLogoRadius, style: .circular))
                    }
                    PipelineLine(title, .smallMedium).fixedSize()
                }
            }
            if let text = last?.text ?? live.text { PipelineLine(text, .small, DS.Color.pipelineSoft).layoutPriority(-1) }
            Spacer(minLength: 0)
            PipelineLine(last?.count ?? live.count, .smallTabular, DS.Color.textSecondary).layoutPriority(-1)
            if let action = live.action { PipelineActionButton(action: held(action), target: .pipeline(page.name), size: .strip, isBare: true) }
        }
        .padding(.leading, M.paddingH)
        .padding(.trailing, M.liveTrailing)
        .frame(height: M.stripHeight - DSMetrics.hairline)
        .padding(.bottom, DSMetrics.hairline)
    }

    private func dot(_ last: PulseDoc?) -> Color {
        guard live.on, !page.isHeld else { return DS.Color.pipelineWireStrong }
        return last.map { $0.tone == .good || $0.tone == .neutral ? DS.Color.dataValid : PipelineTone($0.tone).dot } ?? DS.Color.dataValid
    }

    private func held(_ action: DocAction) -> DocAction {
        guard page.isHeld, action.client == .holdView else { return action }
        return DocAction(id: action.id, label: String(localized: "Resume", bundle: .module), style: action.style, icon: .play, args: action.args)
    }
}

private struct PipelineRunsStrip: View {
    let runs: PipelineDoc.Strip.Runs
    let page: PipelinePage

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: M.stripGap) {
                PipelineLine(runs.label, .small, DS.Color.textSecondary).fixedSize()
                bars
                text.fixedSize()
                Spacer(minLength: 0)
                button
            }
            HStack(spacing: M.stripGap) { bars; Spacer(minLength: 0); button }
            VStack(alignment: .leading, spacing: M.stripRowGap) { bars; text; button }
        }
        .padding(.horizontal, M.paddingH)
        .padding(.vertical, M.stripPaddingV)
        .padding(.bottom, DSMetrics.hairline)
    }

    private var text: some View { PipelineLine(runs.text, .small, DS.Color.textSecondary) }

    @ViewBuilder private var button: some View {
        if let action = runs.action { PipelineActionButton(action: action, target: .pipeline(page.name), size: .strip) }
    }

    private var bars: some View {
        HStack(alignment: .bottom, spacing: 0) {
            ForEach(runs.bars) { PipelineRunBar(bar: $0, name: page.name, node: page.selection?.node ?? page.canvas?.boxes.first?.id) }
        }
        .frame(height: M.bars, alignment: .bottom)
        .padding(.horizontal, -M.barHalfGap)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text(verbatim: runs.text))
    }
}

/// Uma corrida. O clique vale na altura toda da faixa, porque uma barra baixa é difícil de acertar.
private struct PipelineRunBar: View {
    let bar: PipelineDoc.Strip.Runs.Bar
    let name: String
    let node: String?
    @State private var isHovered = false

    var body: some View {
        ActionButton(.pipelinesDo, id: .pipelinesStripRun("\(bar.run)"), argument: command.argument, tooltip: bar.title) {
            RoundedRectangle(cornerRadius: M.barRadius, style: .circular).fill(PipelineTone(bar.tone).dot)
                .brightness(isHovered ? M.barLit : 0)
                .frame(width: M.bar, height: min(bar.height, M.bars))
                .frame(width: M.bar + M.barGap, height: M.bars, alignment: .bottom)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { isHovered = $0 }
        .accessibilityLabel(Text(verbatim: bar.title))
    }

    private var command: PipelineCommand {
        var args: [String: DocValue] = ["tab": .text("logs"), "run": .whole(bar.run)]
        if let node { args["node"] = .text(node) }
        return PipelineCommand(DocAction(id: "ui.select", label: bar.title, args: args), on: .pipeline(name))
    }
}

private struct PipelinePlacesStrip: View {
    let places: PipelineDoc.Strip.Places
    let name: String

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: M.stripGap) { choices; text.fixedSize() }
            VStack(alignment: .leading, spacing: M.stripRowGap) { choices; text }
        }
        .padding(.horizontal, M.paddingH)
        .padding(.vertical, M.stripPaddingV)
        .padding(.bottom, DSMetrics.hairline)
    }

    private var text: some View { PipelineLine(places.text, .small, DS.Color.pipelineSecond) }

    private var choices: some View {
        PipelineChoices(
            label: String(localized: "Where it runs", bundle: .module),
            items: places.options.map { option in
                let use = PipelineCommand(DocAction(id: "place.use", label: option.label, args: ["choice": .text(option.id)]), on: .pipeline(name))
                return .init(id: option.id, label: option.label, isOn: option.id == places.selected, a11y: .pipelinesStripOption(option.id), action: .pipelinesDo, argument: use.argument)
            }, isSmall: true)
    }
}

/// Uma linha entre a faixa e o desenho: do documento, ou do app quando o serviço cai.
struct PipelineNoticeView: View {
    let notice: DocNotice
    let target: PipelineCommand.Target

    var body: some View {
        let tone = PipelineTone(notice.tone)
        HStack(spacing: M.headerGap) {
            PipelineWrap(notice.text, .smallMedium, tone.text)
            Spacer(minLength: 0)
            if let action = notice.action { PipelineActionButton(action: action, target: target, size: .strip) }
        }
        .padding(.leading, M.paddingH)
        .padding(.trailing, M.liveTrailing)
        .padding(.vertical, M.noticePaddingV)
        .frame(maxWidth: .infinity, minHeight: M.noticeHeight)
        .background(tone.back)
        .overlay(alignment: .bottom) { PipelineRule() }
        .a11y(.pipelinesNotice, label: notice.text)
    }
}
