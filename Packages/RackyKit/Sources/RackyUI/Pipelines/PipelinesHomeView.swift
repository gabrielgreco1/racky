import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

private typealias M = PipelineMetrics

/// Todos os pipelines: uma linha para cada, ou o convite para criar o primeiro.
struct PipelinesHomeView: View {
    let controller: PipelinesController

    var body: some View {
        VStack(spacing: 0) {
            if controller.isDown { PipelineNoticeView(notice: controller.downNotice, target: .none) }
            if let home = controller.home {
                if home.pipelines.isEmpty, let empty = home.empty { invitation(empty) } else { list(home) }
            } else {
                PipelineOpeningView(controller: controller)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(DS.Color.canvas)
        .environment(\.pipelineLogos, controller.logos)
        .environment(\.pipelinesBusy, controller.busy)
        .a11y(.pipelinesPage)
    }

    private func invitation(_ empty: DocEmpty) -> some View {
        PipelineEmptyView(title: empty.title, text: empty.text) {
            if let action = empty.action { PipelineActionButton(action: action, target: .none) }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .modifier(PipelineAsleep(isOn: controller.isDown))
        .a11y(.pipelinesEmpty, label: empty.title)
    }

    private func list(_ home: HomeDoc) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: M.pageGap) {
                HStack(alignment: .top) {
                    Text("Pipelines", bundle: .module).pipelineFont(.pageTitle).foregroundStyle(DS.Color.textPrimary).accessibilityAddTraits(.isHeader)
                    Spacer(minLength: M.paddingH)
                    if let new = home.new { PipelineActionButton(action: new, target: .none) }
                }
                LazyVStack(spacing: M.rowGap) { ForEach(home.pipelines) { PipelineHomeRow(pipeline: $0) } }
            }
            .padding(.horizontal, M.pagePaddingH)
            .padding(.top, M.pagePaddingTop)
            .padding(.bottom, M.pagePaddingBottom)
            .frame(maxWidth: M.pageWidth)
            .frame(maxWidth: .infinity)
        }
        .modifier(PipelineAsleep(isOn: controller.isDown))
    }
}

private struct PipelineHomeRow: View {
    let pipeline: HomeDoc.Pipeline

    var body: some View {
        ActionButton(.pipelinesOpen, id: .pipelinesRow(pipeline.name), argument: .select(pipeline.name)) {
            HStack(spacing: M.rowInner) {
                VStack(alignment: .leading, spacing: 0) {
                    PipelineLine(pipeline.name, .bodyStrong)
                    PipelineLine(pipeline.text, .small, DS.Color.textSecondary)
                }
                Spacer(minLength: 0)
                PipelineSummary(pipeline: pipeline, logo: M.rowLogo)
            }
        }
        .buttonStyle(RowStyle())
        .accessibilityLabel(Text(verbatim: "\(pipeline.name), \(pipeline.text)"))
        .accessibilityValue(Text(verbatim: PipelineSpoken.value(pipeline)))
    }

    private struct RowStyle: ButtonStyle {
        func makeBody(configuration: Configuration) -> some View { Look(configuration: configuration) }

        private struct Look: View {
            let configuration: Configuration
            @State private var isHovered = false
            @Environment(\.isFocused) private var isFocused

            var body: some View {
                let shape = RoundedRectangle(cornerRadius: M.rowRadius, style: .circular)
                configuration.label
                    .padding(.horizontal, M.rowPadding)
                    .frame(minHeight: M.row)
                    .background(isHovered ? DS.Color.secondary : DS.Color.overlaySolid, in: shape)
                    .overlay { shape.strokeBorder(isHovered ? DS.Color.pipelineOutline : DS.Color.pipelineHover, lineWidth: DSMetrics.hairline) }
                    .contentShape(shape)
                    .onHover { isHovered = $0 }
                    .pipelineFocusRing(isFocused, radius: M.rowRadius)
            }
        }
    }
}

/// O resumo no fim da linha de um pipeline, na página e na lateral: ponto de atenção, logos de quem é ao vivo ou as últimas corridas.
struct PipelineSummary: View {
    let pipeline: HomeDoc.Pipeline
    var logo: CGFloat = PipelineBoxMetrics.markLine

    var body: some View {
        HStack(spacing: M.barGap * 4) {
            if let dot = pipeline.dot { Circle().fill(PipelineTone(dot).dot).frame(width: M.liveDot, height: M.liveDot) }
            if !pipeline.marks.isEmpty { PipelineMarks(marks: pipeline.marks, size: logo) }
            if !pipeline.bars.isEmpty {
                HStack(alignment: .bottom, spacing: M.barGap) {
                    ForEach(Array(pipeline.bars.enumerated()), id: \.offset) { _, bar in
                        RoundedRectangle(cornerRadius: M.littleBarRadius, style: .circular).fill(PipelineTone(bar.tone).dot)
                            .frame(width: M.littleBar, height: min(bar.height, M.littleBars))
                    }
                }
                .frame(height: M.littleBars, alignment: .bottom)
            }
        }
        .accessibilityHidden(true)
    }
}
