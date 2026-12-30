import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

/// Um botão de documento, do clique até quem faz. Vai inteiro no argumento da ação: o que a pessoa aprovou é o que ela viu, mesmo que um
/// documento novo chegue no meio do clique.
struct PipelineCommand: Codable, Equatable {
    enum Target: Codable, Equatable, Hashable {
        /// Da página de todos, ou de fora de um pipeline.
        case none
        case pipeline(String)
        case connections
        case signIn(String)

        var client: PipelineClient.Target? {
            switch self {
            case .none: nil
            case .pipeline(let name): .pipeline(name)
            case .connections: .connections
            case .signIn(let id): .signIn(id)
            }
        }

        var pipeline: String? { if case .pipeline(let name) = self { name } else { nil } }
    }

    var target: Target
    var action: DocAction

    var argument: ActionArgument {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        return .select((try? encoder.encode(self)).map { String(decoding: $0, as: UTF8.self) } ?? "")
    }

    init(_ action: DocAction, on target: Target) {
        self.target = target
        self.action = action
    }

    init?(_ argument: ActionArgument) {
        guard let text = argument.value, let command = try? JSONDecoder().decode(Self.self, from: Data(text.utf8)) else { return nil }
        self = command
    }
}

/// O botão de uma `DocAction`.
struct PipelineActionButton: View {
    enum Size { case regular, strip, card }

    let action: DocAction
    let target: PipelineCommand.Target
    var size = Size.regular
    /// Só o ícone; o nome é falado e aparece com o mouse em cima.
    var isBare = false
    @Environment(\.pipelinesBusy) private var busy

    private typealias M = PipelineMetrics

    var body: some View {
        let command = PipelineCommand(action, on: target)
        ActionButton(.pipelinesDo, id: .pipelinesAction(action.id), argument: command.argument, tooltip: action.off ?? (isBare ? action.label : nil), name: action.label) {
            HStack(spacing: size == .strip ? M.stripButtonGap : M.buttonGap) {
                if let icon = action.icon { PipelineIcon(icon, size: isBare ? M.bareIcon : M.buttonIcon) }
                if !isBare { Text(verbatim: action.label).pipelineFont(action.style == .primary ? .bodyStrong : .bodyMedium).lineLimit(1).fixedSize() }
            }
        }
        .buttonStyle(PipelineButtonStyle(style: isBare ? .plain : action.style, size: size, isBare: isBare, isOff: action.off != nil))
        .disabled(action.off != nil)
        .accessibilityLabel(Text(verbatim: action.label))
        .accessibilityHint(Text(verbatim: action.off ?? ""))
        .opacity(busy.contains(command) ? M.busyOpacity : 1)
    }
}

extension EnvironmentValues {
    /// Os botões que esperam resposta do serviço.
    @Entry var pipelinesBusy: [PipelineCommand] = []
}

struct PipelineButtonStyle: ButtonStyle {
    var style = DocAction.Style.outline
    var size = PipelineActionButton.Size.regular
    var isBare = false
    var isOff = false

    func makeBody(configuration: Configuration) -> some View { Look(style: style, size: size, isBare: isBare, isOff: isOff, configuration: configuration) }

    private struct Look: View {
        let style: DocAction.Style
        let size: PipelineActionButton.Size
        let isBare: Bool
        let isOff: Bool
        let configuration: Configuration
        @State private var isHovered = false
        @Environment(\.isFocused) private var isFocused

        private typealias M = PipelineMetrics

        /// A largura da imagem conta a linha da borda.
        private var side: CGFloat {
            if isBare { return 0 }
            if size == .strip { return M.stripButtonPadding }
            return style == .primary && size != .card ? M.primaryPadding : line == nil || size == .card ? M.buttonPadding : M.buttonPadding + DSMetrics.hairline
        }

        var body: some View {
            let shape = RoundedRectangle(cornerRadius: M.buttonRadius, style: .circular)
            configuration.label
                .foregroundStyle(ink)
                .padding(.horizontal, side)
                .frame(minWidth: isBare ? M.bare : nil, minHeight: isBare || size == .card ? M.bare : size == .strip ? M.stripButtonHeight : M.buttonHeight)
                .background(fill, in: shape)
                .overlay { if let line { shape.strokeBorder(line, lineWidth: DSMetrics.hairline) } }
                .contentShape(shape)
                .opacity(configuration.isPressed ? M.pressedOpacity : 1)
                .onHover { isHovered = $0 }
                .pipelineFocusRing(isFocused, radius: M.buttonRadius)
        }

        private var ink: Color {
            if isOff { return DS.Color.pipelineOff }
            return switch style {
            case .primary: DS.Color.panel
            case .danger: DS.Color.pipelineBadText
            case .outline, .plain: isBare ? DS.Color.pipelineSoft : DS.Color.textPrimary
            }
        }

        private var fill: Color {
            if isOff { return style == .primary ? DS.Color.accent : .clear }
            return switch style {
            case .primary: isHovered ? .white : DS.Color.primary
            case .danger: isHovered ? DS.Color.pipelineBadBack : .clear
            case .outline, .plain: isHovered ? DS.Color.sidebarSelected : .clear
            }
        }

        private var line: Color? {
            switch style {
            case .outline: isOff ? DS.Color.accent : DS.Color.pipelineOutline
            case .danger: isOff ? DS.Color.accent : DS.Color.pipelineBadLine
            case .primary, .plain: nil
            }
        }
    }
}

extension View {
    /// 2 px azuis, 2 px por fora (05-telas.md).
    func pipelineFocusRing(_ isOn: Bool, radius: CGFloat) -> some View {
        overlay {
            if isOn {
                RoundedRectangle(cornerRadius: radius + PipelineMetrics.focusOut, style: .circular)
                    .strokeBorder(DS.Color.locate, lineWidth: PipelineBoxMetrics.focus).padding(-PipelineMetrics.focusOut).allowsHitTesting(false)
            }
        }
    }
}
