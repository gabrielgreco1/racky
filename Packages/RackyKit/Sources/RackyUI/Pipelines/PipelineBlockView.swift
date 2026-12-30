import RackyCore
import RackyDesignSystem
import SwiftUI

private typealias M = PipelineBoxMetrics

/// O miolo de um cartão, por tipo.
struct PipelineBlockView: View {
    let block: PipelineDoc.Block
    let fixing: Bool
    let k: CGFloat

    var body: some View {
        switch block {
        case .changes(let lines): changes(lines)
        case .join(let marks, let to): join(marks, to)
        case .count(let value, let label): count(value, label)
        case .checks(let lines): checks(lines)
        case .pairs(let lines, let dim): pairs(lines, dim)
        case .marks(let marks, let more): PipelineMarks(marks: marks, more: more, k: k)
        case .page(let address, let lines, let bar): page(address, lines, bar)
        }
    }

    private func changes(_ lines: [PipelineDoc.Block.Change]) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                HStack(spacing: M.wellGap * k) {
                    PipelineMark(line.mark, size: M.markSmall * k)
                    PipelineLine(line.before, .stepMono, DS.Color.textSecondary, k: k).frame(width: M.beforeWidth * k, alignment: .leading)
                    PipelineArrow(k: k)
                    PipelineLine(line.after, .stepMono, DS.Color.pipelineGoodText, k: k)
                }
            }
        }
        .modifier(PipelineWell(wide: true, k: k))
    }

    private func join(_ marks: [DocMark], _ to: String) -> some View {
        HStack(spacing: M.wellGap * k) {
            ForEach(Array(marks.enumerated()), id: \.offset) { PipelineMark($0.element, size: M.markJoin * k) }
            PipelineArrow(k: k)
            PipelineLine(to, PipelineFont(size: 12, line: 15, weight: 500), DS.Color.pipelineSoft, k: k)
        }
        .modifier(PipelineWell(wide: true, k: k))
    }

    private func count(_ value: String, _ label: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: M.countGap * k) {
            Text(verbatim: value).pipelineFont(.count, k).foregroundStyle(DS.Color.textPrimary).lineLimit(1)
            Text(verbatim: label).pipelineFont(.small, k).foregroundStyle(DS.Color.textSecondary).lineLimit(1)
        }
        .frame(height: PipelineFont.count.line * k)
    }

    private func checks(_ lines: [DocCheck]) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                let color = switch line.state {
                case .ok: DS.Color.pipelineGoodText
                case .bad: DS.Color.pipelineBadSoft
                case .waiting: DS.Color.pipelineFourth
                }
                HStack(spacing: M.wellGap * k) {
                    PipelineIcon(line.state == .bad ? .cross : .check, size: M.checkIcon * k, weight: M.checkWeight)
                    PipelineLine(line.text, .check, color, k: k)
                }
                .foregroundStyle(color)
            }
        }
    }

    private func pairs(_ lines: [[String]], _ dim: Bool) -> some View {
        VStack(spacing: 0) {
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                let color = dim ? DS.Color.pipelineFaint : DS.Color.pipelineSoft
                HStack(spacing: M.wellPaddingH * k) {
                    PipelineLine(line.first ?? "", .pair, color, k: k)
                    Spacer(minLength: 0)
                    PipelineLine(line.dropFirst().joined(separator: " "), .pair, color, k: k).layoutPriority(1)
                }
            }
        }
        .modifier(PipelineWell(wide: false, k: k))
    }

    /// Uma página da internet em miniatura: papel claro, o valor que o passo lê e, embaixo, o que aconteceu.
    private func page(_ address: String, _ lines: [[String]], _ bar: DocBadge?) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            PipelineLine(address, .address, DS.Color.pipelinePageAddress, k: k).padding(.horizontal, M.pagePaddingH * k)
                .frame(maxWidth: .infinity, minHeight: M.pageBar * k, maxHeight: M.pageBar * k, alignment: .leading).background(DS.Color.pipelinePageBar)
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                let value = line.dropFirst().joined(separator: " "), lost = value == "?"
                HStack(spacing: M.pageLineGap * k) {
                    RoundedRectangle(cornerRadius: M.pageThumbRadius * k, style: .circular).fill(DS.Color.pipelinePageThumb)
                        .frame(width: M.pageThumbWidth * k, height: M.pageThumbHeight * k)
                    PipelineLine(line.first ?? "", .pageName, DS.Color.pipelinePageText, k: k)
                    Spacer(minLength: 0)
                    PipelineLine(value, .pageValue, lost ? DS.Color.pipelinePageLostText : DS.Color.pipelinePageValue, k: k).layoutPriority(1)
                        .padding(.horizontal, (M.pageValuePadding + M.border) * k)
                        .overlay {
                            if lost {
                                RoundedRectangle(cornerRadius: (M.pageThumbRadius + M.border) * k, style: .circular)
                                    .strokeBorder(DS.Color.pipelinePageLost, style: StrokeStyle(lineWidth: M.border * k, dash: M.dash.map { $0 * k }))
                                    .padding(.vertical, -M.border * k)
                            }
                        }
                }
                .padding(.horizontal, M.pagePaddingH * k)
                .padding(.top, M.pageLineTop * k)
            }
            Spacer(minLength: 0)
            if let bar {
                let look: (Color, Color) = switch bar.tone {
                case .ai: (DS.Color.aiAccent, DS.Color.pipelineAIInk)
                case .bad: (DS.Color.pipelinePageBadBack, DS.Color.pipelinePageBadText)
                default: (DS.Color.sidebarSelected, DS.Color.pipelineSoft)
                }
                PipelineLine(bar.text, .stepMono, look.1, k: k).padding(.horizontal, M.pagePaddingH * k).padding(.vertical, M.pageFootV * k)
                    .frame(maxWidth: .infinity, alignment: .leading).background(look.0)
            }
        }
        .frame(height: M.pageHeight * k)
        .background(DS.Color.pipelinePage)
        .clipShape(RoundedRectangle(cornerRadius: M.wellWideRadius * k, style: .circular))
        .overlay {
            RoundedRectangle(cornerRadius: (M.wellWideRadius + M.border) * k, style: .circular)
                .strokeBorder(fixing ? DS.Color.aiAccent : DS.Color.accent, lineWidth: M.border * k).padding(-M.border * k)
        }
    }
}

/// O fundo escuro em que moram os valores de um cartão.
private struct PipelineWell: ViewModifier {
    let wide: Bool
    let k: CGFloat

    func body(content: Content) -> some View {
        content
            .padding(.horizontal, (wide ? M.wellWidePaddingH : M.wellPaddingH) * k)
            .padding(.vertical, (wide ? M.wellWidePaddingV : M.wellPaddingV) * k)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(DS.Color.canvas, in: RoundedRectangle(cornerRadius: (wide ? M.wellWideRadius : M.wellRadius) * k, style: .circular))
    }
}

/// A setinha entre o antes e o depois.
private struct PipelineArrow: View {
    let k: CGFloat

    var body: some View {
        Path { path in
            path.move(to: CGPoint(x: 1, y: 4))
            path.addLine(to: CGPoint(x: 11, y: 4))
            path.move(to: CGPoint(x: 8, y: 1))
            path.addLine(to: CGPoint(x: 11, y: 4))
            path.addLine(to: CGPoint(x: 8, y: 7))
        }
        .applying(CGAffineTransform(scaleX: k, y: k))
        .stroke(DS.Color.pipelineFaint, style: StrokeStyle(lineWidth: M.arrowLine * k, lineCap: .round, lineJoin: .round))
        .frame(width: M.arrowWidth * k, height: M.arrowHeight * k)
    }
}
