import RackyCore
import RackyDesignSystem
import SwiftUI

private typealias M = PipelineMetrics

/// Janela estreita: a coluna do agente vira este botão. O ponto azul diz que ele espera a pessoa.
struct PipelineAgentToggle: View {
    let page: PipelinePage

    var body: some View {
        ActionButton(.pipelinesToggleAgent, id: .pipelinesAgentToggle, argument: .select(page.name), tooltip: String(localized: "Agent", bundle: .module)) {
            PipelineMark(.logo(page.agent?.agent?.id ?? "claude"), size: M.agentLogo)
                .overlay(alignment: .topTrailing) {
                    if page.agentWaits {
                        Circle().fill(DS.Color.locate).frame(width: M.agentDot, height: M.agentDot).offset(x: M.agentDot / 2, y: -M.agentDot / 2)
                    }
                }
        }
        .buttonStyle(PipelineButtonStyle(style: .outline, isBare: true))
        .accessibilityLabel(Text("Agent", bundle: .module))
        .accessibilityAddTraits(page.isAgentOpen ? .isSelected : [])
    }
}
