import RackyCore
import RackyDesignSystem
import AppKit
import SwiftUI

// A letra, as cores e as medidas das telas de Pipelines, tiradas das imagens aprovadas (docs/pipelines/telas).

/// Um tamanho de letra: Geist, ou Geist Mono, com a altura de linha da imagem.
struct PipelineFont: Equatable {
    var size: CGFloat
    var line: CGFloat
    var weight: Double = 400
    var mono = false
    /// Em em, como nas imagens.
    var tracking: CGFloat = 0
    var tabular = false

    static let body = Self(size: 13, line: 18)
    static let bodyMedium = Self(size: 13, line: 18, weight: 500)
    static let bodyStrong = Self(size: 13, line: 18, weight: 600)
    static let bodyMono = Self(size: 13, line: 18, mono: true)
    static let small = Self(size: 12, line: 16)
    static let smallMedium = Self(size: 12, line: 16, weight: 500)
    static let smallStrong = Self(size: 12, line: 16, weight: 600)
    static let smallTabular = Self(size: 12, line: 16, tabular: true)
    static let title = Self(size: 17, line: 24, weight: 600, tracking: -0.01)
    static let titleClient = Self(size: 17, line: 24, weight: 500, tracking: -0.01)
    static let clientLetter = Self(size: 14, line: 24, weight: 600)
    static let pageTitle = Self(size: 24, line: 30, weight: 600, tracking: -0.015)
    static let pageText = Self(size: 14, line: 21)
    // As caixas.
    static let liveTitle = Self(size: 13, line: 17, weight: 600)
    static let liveText = Self(size: 12, line: 15)
    static let stepText = Self(size: 11, line: 15)
    static let stepMono = Self(size: 11, line: 15, mono: true)
    static let tileLabel = Self(size: 10.5, line: 13, tracking: -0.01)
    static let tileMore = Self(size: 13, line: 18, weight: 600)
    static let laneTitle = Self(size: 12, line: 15, weight: 600)
    static let laneText = Self(size: 11, line: 14)
    static let check = Self(size: 12, line: 17)
    static let pair = Self(size: 11, line: 18, mono: true)
    static let count = Self(size: 22, line: 26, weight: 600, tracking: -0.02, tabular: true)
    static let address = Self(size: 11, line: 14)
    static let pageName = Self(size: 11, line: 15)
    static let pageValue = Self(size: 11, line: 13, weight: 600)
    static let rowText = Self(size: 12, line: 15)

    @MainActor private static var made: [Key: NSFont] = [:]

    private struct Key: Hashable {
        var size: CGFloat
        var weight: Double
        var mono: Bool
        var tabular: Bool
    }

    @MainActor func nsFont(_ k: CGFloat = 1) -> NSFont {
        let key = Key(size: (size * k * 100).rounded() / 100, weight: weight, mono: mono, tabular: tabular)
        if let font = Self.made[key] { return font }
        if Self.made.count > 600 { Self.made.removeAll() }  // cada passo do zoom pede letras de outro tamanho
        var font = DSFonts.geist(size: key.size, weight: weight, mono: mono)
        if tabular {
            let digits: [[NSFontDescriptor.FeatureKey: Int]] = [[.typeIdentifier: kNumberSpacingType, .selectorIdentifier: kMonospacedNumbersSelector]]
            font = NSFont(descriptor: font.fontDescriptor.addingAttributes([.featureSettings: digits]), size: key.size) ?? font
        }
        Self.made[key] = font
        return font
    }

    /// A linha de base dentro da altura da linha, contada como o navegador conta (tudo em pontos inteiros): as imagens saíram dele.
    @MainActor var baseline: CGFloat {
        let font = nsFont(), up = font.ascender.rounded(), down = (-font.descender).rounded()
        return ((line - up - down) / 2).rounded(.down) + up
    }
}

extension View {
    func pipelineFont(_ font: PipelineFont, _ k: CGFloat = 1) -> some View {
        self.font(Font(font.nsFont(k) as CTFont)).tracking(font.tracking * font.size * k)
    }
}

/// Uma linha de texto de documento: nunca Markdown nem chave de tradução, e corta com reticências.
struct PipelineLine: View {
    let text: String
    let font: PipelineFont
    var color: Color = DS.Color.textPrimary
    var k: CGFloat = 1

    init(_ text: String, _ font: PipelineFont, _ color: Color = DS.Color.textPrimary, k: CGFloat = 1) {
        self.text = text
        self.font = font
        self.color = color
        self.k = k
    }

    var body: some View {
        let baseline = font.baseline * k
        Text(verbatim: text).pipelineFont(font, k).foregroundStyle(color).lineLimit(1).truncationMode(.tail)
            .alignmentGuide(.top) { $0[.firstTextBaseline] - baseline }
            .frame(height: font.line * k, alignment: .top)
    }
}

/// As quatro cores de um tom: ponto e barra, letra e fundo de selo, e texto solto.
struct PipelineTone {
    let dot: Color
    let text: Color
    let back: Color
    let soft: Color

    init(_ tone: DocTone) {
        switch tone {
        case .neutral: (dot, text, back, soft) = (DS.Color.pipelineBar, DS.Color.textPrimary, DS.Color.accent, DS.Color.textSecondary)
        case .good: (dot, text, back, soft) = (DS.Color.dataValid, DS.Color.pipelineGoodText, DS.Color.pipelineGoodBack, DS.Color.pipelineGoodText)
        case .info: (dot, text, back, soft) = (DS.Color.locate, DS.Color.pipelineInfoText, DS.Color.pipelineInfoBack, DS.Color.pipelineInfoText)
        case .ai: (dot, text, back, soft) = (DS.Color.aiAccent, DS.Color.pipelineAIText, DS.Color.pipelineAIBack, DS.Color.pipelineAIText)
        case .warn: (dot, text, back, soft) = (DS.Color.warning, DS.Color.pipelineWarnText, DS.Color.pipelineWarnBack, DS.Color.pipelineWarnText)
        case .bad: (dot, text, back, soft) = (DS.Color.destructive, DS.Color.pipelineBadText, DS.Color.pipelineBadBack, DS.Color.pipelineBadSoft)
        }
    }
}

/// O que o estado de uma caixa muda nela.
struct PipelineStateLook {
    enum Dot: Equatable {
        case filled(Color)
        /// Ainda não começou.
        case ring
        case wheel(Color, rest: Color)
    }
    let border: Color
    let foot: Color
    let dot: Dot

    init(_ state: DocState) {
        switch state {
        case .ok: (border, foot, dot) = (DS.Color.accent, DS.Color.textSecondary, .filled(DS.Color.dataValid))
        case .idle, .paused: (border, foot, dot) = (DS.Color.accent, DS.Color.textSecondary, .ring)
        case .waiting: (border, foot, dot) = (DS.Color.pipelineHover, DS.Color.pipelineFourth, .ring)
        case .running: (border, foot, dot) = (DS.Color.pipelineOff, DS.Color.textPrimary, .wheel(DS.Color.primary, rest: DS.Color.pipelineOutline))
        case .failed: (border, foot, dot) = (DS.Color.destructive, DS.Color.pipelineBadSoft, .filled(DS.Color.destructive))
        case .fixing, .building:
            (border, foot, dot) = (DS.Color.aiAccent, DS.Color.pipelineAIText, .wheel(DS.Color.aiAccent, rest: DS.Color.pipelineBuildTrack))
        case .needsYou: (border, foot, dot) = (DS.Color.locate, DS.Color.pipelineInfoText, .filled(DS.Color.locate))
        case .new: (border, foot, dot) = (DS.Color.pipelineNew, DS.Color.pipelineAIText, .filled(DS.Color.aiAccent))
        }
    }
}

/// Medidas do desenho, no tamanho do documento. Quem desenha multiplica pela escala do canvas.
enum PipelineBoxMetrics {
    static let border: CGFloat = 1
    static let radius: CGFloat = 12
    static let halo: CGFloat = 3
    /// Metade dos 30 da sombra do CSS.
    static let shadowBlur: CGFloat = 15
    static let shadowDrop: CGFloat = 14
    static let focus: CGFloat = 2
    static let badge: CGFloat = 30
    static let badgeRadius: CGFloat = 9
    static let badgeLogo: CGFloat = 20
    /// Desenho que enche o quadro: um ponto a menos para parecer do mesmo tamanho.
    static let badgeRoundLogo: CGFloat = 19
    static let badgeIcon: CGFloat = 16
    static let dot: CGFloat = 9
    static let dotWhere: CGFloat = 8
    static let dotRing: CGFloat = 10
    static let dotRingLine: CGFloat = 1.5
    static let wheel: CGFloat = 13
    static let wheelWhere: CGFloat = 12
    static let wheelLine: CGFloat = 2

    static let stepPadding: CGFloat = 12
    static let stepGap: CGFloat = 9
    static let stepFirstGap: CGFloat = 8
    static let livePaddingV: CGFloat = 9
    static let livePaddingH: CGFloat = 11
    static let liveGap: CGFloat = 7
    static let liveCountGap: CGFloat = 5
    static let serviceGap: CGFloat = 8
    static let liveFirstGap: CGFloat = 10
    static let whereGap: CGFloat = 9
    static let wherePadding: CGFloat = 11
    static let whereDragGap: CGFloat = 8
    static let whereDragPadding: CGFloat = 7
    static let whereDotGap: CGFloat = 6
    static let linkX: CGFloat = 26
    static let linkY: CGFloat = 41
    static let linkWidth: CGFloat = 1.6
    static let linkHeight: CGFloat = 10
    static let ghostGap: CGFloat = 8
    static let dash: [CGFloat] = [3, 3]

    static let tileBorder: CGFloat = 1.5
    static let tileRadius: CGFloat = 13
    static let tileInnerRadius: CGFloat = 11.5
    static let tileLogo: CGFloat = 0.56
    static let tileLogoRadius: CGFloat = 5
    static let tileLabelGap: CGFloat = 3
    static let tileIdle: Double = 0.16
    static let tileBuildingFloor: Double = 0.4
    static let tileBuildingRise: Double = 0.5
    static let stamp: CGFloat = 19
    static let stampOut: CGFloat = 6
    static let stampLogo: CGFloat = 13

    static let markSmall: CGFloat = 12
    static let markLine: CGFloat = 14
    static let markJoin: CGFloat = 16
    static let markGroup: CGFloat = 15
    static let wellRadius: CGFloat = 7
    static let wellWideRadius: CGFloat = 8
    static let wellPaddingH: CGFloat = 8
    static let wellPaddingV: CGFloat = 3
    static let wellWidePaddingH: CGFloat = 9
    static let wellWidePaddingV: CGFloat = 5
    static let wellGap: CGFloat = 6
    static let markGap: CGFloat = 5
    static let beforeWidth: CGFloat = 60
    static let arrowWidth: CGFloat = 12
    static let arrowHeight: CGFloat = 8
    static let arrowLine: CGFloat = 1.4
    static let checkIcon: CGFloat = 13
    static let checkWeight: CGFloat = 2.2
    static let countGap: CGFloat = 8

    static let pageHeight: CGFloat = 106
    static let pageBar: CGFloat = 20
    static let pagePaddingH: CGFloat = 8
    static let pageLineTop: CGFloat = 5
    static let pageLineGap: CGFloat = 6
    static let pageThumbWidth: CGFloat = 20
    static let pageThumbHeight: CGFloat = 15
    static let pageThumbRadius: CGFloat = 3
    static let pageValuePadding: CGFloat = 3
    static let pageFootV: CGFloat = 3

    static let laneNameWidth: CGFloat = 138
    static let laneNameLeading: CGFloat = 4
    static let laneNameTrailing: CGFloat = 6
    static let laneNameGap: CGFloat = 9
    static let laneLogo: CGFloat = 22
    static let laneTextWidth = laneNameWidth - laneNameLeading - laneNameTrailing - laneNameGap - laneLogo
    static let titleGap: CGFloat = 7
}

/// Medidas da moldura: cabeçalho, faixa, painel, coluna do agente e a página de todos.
enum PipelineMetrics {
    /// Do lado de fora da caixa: 2 de folga e 2 do anel.
    static let focusOut: CGFloat = 4
    static let buttonHeight: CGFloat = 32
    static let buttonPadding: CGFloat = 12
    static let primaryPadding: CGFloat = 14
    static let buttonRadius: CGFloat = 8
    static let buttonGap: CGFloat = 7
    static let buttonIcon: CGFloat = 14
    static let bare: CGFloat = 30
    static let bareIcon: CGFloat = 15
    static let stripButtonHeight: CGFloat = 28
    static let stripButtonPadding: CGFloat = 10
    static let stripButtonGap: CGFloat = 6
    static let pressedOpacity: Double = 0.8
    static let busyOpacity: Double = 0.5
    /// O serviço caiu: o último desenho fica, apagado.
    static let downOpacity: Double = 0.5

    static let headerPaddingV: CGFloat = 11
    static let paddingH: CGFloat = 16
    static let headerHeight: CGFloat = 55
    static let headerGap: CGFloat = 12
    static let headerRowGap: CGFloat = 8
    static let nameGap: CGFloat = 9
    static let nameHover: CGFloat = 6
    static let client: CGFloat = 24
    static let clientRadius: CGFloat = 6
    static let choicePadding: CGFloat = 2
    static let choiceHeight: CGFloat = 28
    static let choiceSmallHeight: CGFloat = 26
    static let choicePaddingH: CGFloat = 10
    static let choiceRadius: CGFloat = 6
    static let choiceGap: CGFloat = 7
    static let choiceLogo: CGFloat = 17
    static let badgePaddingV: CGFloat = 3
    static let badgePaddingH: CGFloat = 10

    static let stripHeight: CGFloat = 41
    static let stripRunsHeight: CGFloat = 43
    static let stripPaddingV: CGFloat = 7
    static let stripGap: CGFloat = 14
    static let stripRowGap: CGFloat = 6
    static let liveGap: CGFloat = 10
    static let liveTrailing: CGFloat = 10
    static let liveDot: CGFloat = 8
    static let liveLogo: CGFloat = 17
    static let liveLogoRadius: CGFloat = 4
    static let bars: CGFloat = 22
    static let bar: CGFloat = 5
    static let barGap: CGFloat = 2
    /// O clique de cada barra pega metade da folga de cada lado.
    static let barHalfGap: CGFloat = 1
    static let barRadius: CGFloat = 2
    static let barLit: Double = 0.35
    static let noticeHeight: CGFloat = 36
    static let noticePaddingV: CGFloat = 4

    /// Com os dois traços, o de cima e o de baixo.
    static let panelTabs: CGFloat = 46
    /// Sem botão à direita.
    static let panelTabsQuiet: CGFloat = 44
    static let panelBody: CGFloat = 246
    static let panelBodyLive: CGFloat = 229
    static let agent: CGFloat = 340
    static let agentLogo: CGFloat = 18
    static let agentDot: CGFloat = 7
    /// Abaixo disto a coluna do agente fecha (largura da janela) e o painel começa fechado (altura da janela).
    static let narrowWindow: CGFloat = 1100
    static let lowWindow: CGFloat = 700
    /// O menor desenho ao lado da coluna do agente.
    static let canvasBesideAgent: CGFloat = 440

    static let pageWidth: CGFloat = 1080
    static let pagePaddingH: CGFloat = 28
    static let pagePaddingTop: CGFloat = 32
    static let pagePaddingBottom: CGFloat = 40
    static let pageGap: CGFloat = 30
    static let rowGap: CGFloat = 10
    static let row: CGFloat = 60
    static let rowPadding: CGFloat = 16
    static let rowInner: CGFloat = 14
    static let rowRadius: CGFloat = 12
    static let rowLogo: CGFloat = 18
    static let littleBars: CGFloat = 18
    static let littleBar: CGFloat = 4
    static let littleBarRadius: CGFloat = 1
    static let emptyWidth: CGFloat = 420
    static let sidebarRow: CGFloat = 40
    static let progressWidth: CGFloat = 220
    static let progressHeight: CGFloat = 4
}
