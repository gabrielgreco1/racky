import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

private typealias M = PipelineMetrics

/// Um pipeline na lateral: nome, uma linha do que ele faz e o resumo no fim (logos de quem é ao vivo, barras de quem roda em horas certas).
struct SidebarPipelineRow: View {
    let controller: PipelinesController
    let pipeline: HomeDoc.Pipeline

    var body: some View {
        ActionButton(.pipelinesOpen, id: .sidebarPipeline(pipeline.name), argument: .select(pipeline.name)) {
            HStack(spacing: DS.Space.s2) {
                VStack(alignment: .leading, spacing: 0) {
                    PipelineLine(pipeline.name, .bodyMedium)
                    PipelineLine(pipeline.text, .rowText, DS.Color.pipelineFourth)
                }
                Spacer(minLength: 0)
                PipelineSummary(pipeline: pipeline)
            }
        }
        .buttonStyle(SidebarPipelineRowStyle(isSelected: controller.place == .one(pipeline.name)))
        .environment(\.pipelineLogos, controller.logos)
        .accessibilityLabel(Text(verbatim: "\(pipeline.name), \(pipeline.text)"))
        .accessibilityValue(Text(verbatim: PipelineSpoken.value(pipeline)))
        .accessibilityAddTraits(controller.place == .one(pipeline.name) ? .isSelected : [])
        .dsContextMenu(name: "pipelineContext", entries: { PipelineMenu.entries(pipeline.menu, on: .pipeline(pipeline.name)) })
    }
}

private struct SidebarPipelineRowStyle: ButtonStyle {
    let isSelected: Bool

    func makeBody(configuration: Configuration) -> some View { Look(isSelected: isSelected, configuration: configuration) }

    private struct Look: View {
        let isSelected: Bool
        let configuration: Configuration
        @State private var isHovered = false
        @Environment(\.isFocused) private var isFocused

        var body: some View {
            let shape = RoundedRectangle(cornerRadius: DS.Radius.control, style: .circular)
            configuration.label
                .padding(.horizontal, SidebarMetrics.cardPaddingH)
                .frame(maxWidth: .infinity, minHeight: M.sidebarRow)
                .background(isSelected ? DS.Color.secondary : isHovered ? DS.Color.fg5 : .clear, in: shape)
                .contentShape(shape)
                .onHover { isHovered = $0 }
                .overlay { if isFocused { shape.strokeBorder(DS.Color.locate, lineWidth: PipelineBoxMetrics.focus) } }
        }
    }
}

/// Um pedido de um pipeline em Needs You: o que houve, e o botão que resolve.
struct SidebarPipelineNeedRow: View {
    let controller: PipelinesController
    let need: HomeDoc.Need

    var body: some View {
        // Dois botões não cabem ao lado da frase numa lateral estreita: descem.
        let layout = need.other == nil ? AnyLayout(HStackLayout(spacing: DS.Space.s2)) : AnyLayout(VStackLayout(alignment: .leading, spacing: DS.Space.s2))
        layout {
            VStack(alignment: .leading, spacing: 0) {
                PipelineLine(need.title, .bodyStrong)
                // Duas linhas, como na web: o que falta vem no fim da frase ("and 3 more need you").
                PipelineWrap(need.text, .small, need.tone == .info ? DS.Color.pipelineInfoText : PipelineTone(need.tone).text).lineLimit(2)
            }
            .layoutPriority(1)
            HStack(spacing: DS.Space.s2) {
                Spacer(minLength: 0)
                if let other = need.other { button(other) }
                if let action = need.action { button(action) }
            }
        }
        .padding(.leading, DS.Space.s2_5)
        .padding([.vertical, .trailing], DS.Space.s2)
        .background(DS.Color.secondary, in: RoundedRectangle(cornerRadius: DS.Radius.card, style: .circular))
        .padding(.bottom, SidebarMetrics.cardSpacing)
        .environment(\.pipelinesBusy, controller.busy)
        .a11y(.sidebarNeed(need.id), kind: "row", label: "\(need.title), \(need.text)")
        .accessibilityElement(children: .contain)
    }

    private func button(_ action: DocAction) -> some View {
        PipelineActionButton(action: action, target: need.pipeline.map { .pipeline($0) } ?? .none)
    }
}
