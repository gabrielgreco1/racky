import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

private typealias M = PipelineMetrics

/// Um pipeline: cabeçalho, faixa, aviso, desenho, painel de baixo e a coluna do agente.
struct PipelinePageView: View {
    let controller: PipelinesController
    let page: PipelinePage
    /// A página dentro da janela: da borda de fora saem as duas quebras (janela estreita e janela baixa).
    @State private var frame = CGRect.zero

    var body: some View {
        HStack(spacing: 0) {
            VStack(spacing: 0) {
                PipelineHeaderView(page: page, isNarrow: isNarrow)
                VStack(spacing: 0) {
                    PipelineStripView(page: page).modifier(asleep())
                    notice
                    stage
                    panel
                }
                .overlay(alignment: .trailing) { if isNarrow, page.isAgentOpen { agentOver } }  // o cabeçalho fica à vista: o botão que abre também fecha
                .clipped()
            }
            if !isNarrow {
                PipelineRule(isVertical: true)
                PipelineAgentArea(controller: controller, page: page).frame(width: M.agent).modifier(asleep(DS.Color.panel))
            }
        }
        .background(DS.Color.canvas)
        .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { frame = $0 }
        .onChange(of: isLow, initial: true) { page.isLow = isLow }
        .onChange(of: isNarrow) { if !isNarrow { page.isAgentOpen = false } }  // a coluna voltou para o lugar dela
        .environment(\.pipelineLogos, controller.logos)
        .environment(\.pipelinesBusy, controller.busy)
        .a11y(.pipelinesPage, label: page.name)
    }

    private var isNarrow: Bool { frame != .zero && (frame.maxX < M.narrowWindow || frame.width < M.agent + M.canvasBesideAgent) }
    private var isLow: Bool { frame != .zero && frame.maxY < M.lowWindow - DS.Layout.statusBarHeight }
    private func asleep(_ back: Color = DS.Color.canvas) -> PipelineAsleep { PipelineAsleep(isOn: controller.isDown, back: back) }

    @ViewBuilder private var notice: some View {
        if controller.isDown {
            PipelineNoticeView(notice: controller.downNotice, target: .none)
        } else if let notice = page.notice {
            PipelineNoticeView(notice: notice, target: .pipeline(page.name))
        }
    }

    @ViewBuilder private var stage: some View {
        if let canvas = page.canvas {
            PipelineCanvasView(controller: controller, page: page, canvas: canvas).modifier(asleep())
        } else {
            PipelineOpeningView(controller: controller, name: page.name, isGone: page.isGone)
        }
    }

    /// Janela baixa: as abas ficam no lugar, e o corpo abre para cima, sobre o desenho.
    @ViewBuilder private var panel: some View {
        let area = PipelinePanelArea(controller: controller, page: page, isLow: isLow).modifier(asleep(DS.Color.panel))
        if !page.isDrawn, page.selection == nil { EmptyView() } else if isLow { Color.clear.frame(height: M.panelTabs).overlay(alignment: .bottom) { area } } else { area }
    }

    private var agentOver: some View {
        HStack(spacing: 0) {
            PipelineRule(isVertical: true)
            PipelineAgentArea(controller: controller, page: page).frame(width: M.agent)
        }
        .background(DS.Color.panel)
        .shadow(color: DS.Color.pipelineShadow, radius: PipelineBoxMetrics.shadowBlur)
    }
}

/// O serviço caiu: o último desenho fica à metade. Um véu da cor do fundo, e não transparência: esta mostraria o que está por baixo de cada caixa.
struct PipelineAsleep: ViewModifier {
    let isOn: Bool
    var back = DS.Color.canvas

    func body(content: Content) -> some View {
        content.overlay { if isOn { back.opacity(M.downOpacity).allowsHitTesting(false) } }
    }
}

/// O desenho com teclado: uma parada do Tab, setas para andar, Enter para abrir o painel, 0 para ver tudo.
struct PipelineCanvasView: View {
    let controller: PipelinesController
    let page: PipelinePage
    let canvas: PipelineCanvas
    @FocusState private var isFocused: Bool
    @Environment(\.actionRegistry) private var registry

    var body: some View {
        PipelineStageView(canvas: canvas) { box in
            PipelineBoxButton(box: box, canvas: canvas, name: page.name) {
                canvas.showsCursor = false
                isFocused = true
            }
        }
        .contentShape(Rectangle())
        .focusable()
        .focused($isFocused)
        .focusEffectDisabled()
        .onKeyPress(phases: [.down, .repeat], action: press)
        .overlay(alignment: .bottomLeading) { if canvas.isZoomed { fit } }  // por fora do foco: dentro dele o botão herdaria o anel
        .onChange(of: isFocused) { if !isFocused { canvas.showsCursor = false } }
        .onChange(of: controller.canvasFocus) { isFocused = true }
        .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { canvas.place = $0 }
        .a11y(.pipelinesCanvas, label: page.name)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text("Drawing", bundle: .module))
    }

    private var fit: some View {
        ActionButton(.pipelinesFit, id: .pipelinesFit, tooltip: String(localized: "Fit", bundle: .module)) { PipelineIcon(.fit, size: M.bareIcon) }
            .buttonStyle(PipelineButtonStyle(style: .outline, isBare: true))
            .background(DS.Color.secondary, in: RoundedRectangle(cornerRadius: M.buttonRadius, style: .circular))
            .accessibilityLabel(Text("Fit", bundle: .module))
            .padding(M.buttonPadding)
    }

    private func press(_ key: KeyPress) -> KeyPress.Result {
        guard key.modifiers.isDisjoint(with: [.command, .control, .option]) else { return .ignored }
        let way: PipelineDoc.Canvas.Direction? = switch key.key {
        case .leftArrow: .left
        case .rightArrow: .right
        case .upArrow: .up
        case .downArrow: .down
        default: nil
        }
        if let way {
            canvas.showsCursor = true
            withAnimation(MotionPolicy.shared.animation(MotionTokens.Easing.standard, MotionTokens.Duration.base)) { _ = canvas.walk(way) }
            return .handled
        }
        switch key.key {
        case .return, .space: return press(canvas.cursor)
        case .escape:
            guard page.selection != nil else { return .ignored }
            page.clearSelection()
            return .handled
        default: break
        }
        switch key.characters {
        case "0": perform(.pipelinesFit)
        case "+", "=": perform(.pipelinesZoomIn)
        case "-": perform(.pipelinesZoomOut)
        default: return .ignored
        }
        return .handled
    }

    /// Enter numa caixa é o clique nela, e o painel ganha o foco.
    private func press(_ id: String?) -> KeyPress.Result {
        guard let box = canvas.box(id) else { return .ignored }
        if let action = box.node.action {
            perform(.pipelinesDo, PipelineCommand(action, on: .pipeline(page.name)).argument)
        } else {
            perform(.pipelinesSelect, .select("\(page.name)|\(box.id)"))
            controller.focusPanel()
        }
        return .handled
    }

    private func perform(_ action: ActionID, _ argument: ActionArgument = .press) {
        Task { await registry?.performFromUI(action, argument, explainingRefusal: true) }
    }
}

/// O lugar do desenho enquanto o documento não chega: só o fundo, e depois de meio segundo o que está acontecendo.
struct PipelineOpeningView: View {
    let controller: PipelinesController
    var name: String?
    var isGone = false
    @State private var isLate = false

    var body: some View {
        DS.Color.canvas
            .overlay { content.multilineTextAlignment(.center).padding(M.paddingH) }
            .task {
                try? await Task.sleep(for: .milliseconds(500))
                isLate = !Task.isCancelled
            }
    }

    @ViewBuilder private var content: some View {
        if isGone, let name {
            PipelineEmptyView(title: String(localized: "\(name) is gone", bundle: .module), text: String(localized: "It was removed, or its folder moved.", bundle: .module))
        } else {
            switch controller.service {
            case .failed(let text): failed(text)
            case .preparing(let progress): preparing(progress)
            case .starting: if isLate { words(String(localized: "Starting pipelines", bundle: .module)) }
            case .off, .on: if isLate { words(name.map { String(localized: "Opening \($0)", bundle: .module) } ?? String(localized: "Opening Pipelines", bundle: .module)) }
            }
        }
    }

    private func words(_ text: String) -> some View { PipelineLine(text, .body, DS.Color.pipelineFourth) }

    private func preparing(_ progress: Double?) -> some View {
        VStack(spacing: M.headerGap) {
            words(String(localized: "Getting pipelines ready, 23 MB", bundle: .module))
            if let progress {
                Capsule().fill(DS.Color.accent)
                    .overlay(alignment: .leading) { Capsule().fill(DS.Color.primary).frame(width: M.progressWidth * progress) }
                    .frame(width: M.progressWidth, height: M.progressHeight)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityValue(Text((progress ?? 1).formatted(.percent.precision(.fractionLength(0)))))
    }

    private func failed(_ text: String) -> some View {
        PipelineEmptyView(title: String(localized: "Pipelines did not start", bundle: .module), text: text) {
            HStack(spacing: M.buttonPadding) {
                ActionButton(.pipelinesRetry, id: .pipelinesRetry) { Text(String(localized: "pipelines.retry", defaultValue: "Try again", bundle: .module)).pipelineFont(.bodyStrong) }
                    .buttonStyle(PipelineButtonStyle(style: .primary))
                if controller.hasLog() {
                    ActionButton(.pipelinesOpenLog, id: .pipelinesOpenLog) { Text("Open log", bundle: .module).pipelineFont(.bodyMedium) }
                        .buttonStyle(PipelineButtonStyle(style: .outline))
                }
            }
        }
    }
}

/// Título, uma frase e um botão no meio de uma área sem nada.
struct PipelineEmptyView<Buttons: View>: View {
    let title: String
    let text: String
    @ViewBuilder let buttons: Buttons

    init(title: String, text: String, @ViewBuilder buttons: () -> Buttons = { EmptyView() }) {
        self.title = title
        self.text = text
        self.buttons = buttons()
    }

    var body: some View {
        VStack(spacing: DS.Space.s2) {
            PipelineWrap(title, .title)
            if !text.isEmpty { PipelineWrap(text, .pageText, DS.Color.pipelineSecond) }
            buttons.padding(.top, DS.Space.s2_5)
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: M.emptyWidth)
    }
}
