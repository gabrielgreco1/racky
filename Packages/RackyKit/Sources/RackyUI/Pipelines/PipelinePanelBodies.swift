import RackyCore
import RackyDesignSystem
import RackyProtocol
import AppKit
import SwiftUI

private typealias P = PipelinePanelMetrics

/// A largura do texto mais comprido de uma coluna. Mede só os de mais letras.
@MainActor
func pipelineWidest(_ texts: [String], _ font: PipelineFont) -> CGFloat {
    let most = texts.map(\.count).max() ?? 0, face = [NSAttributedString.Key.font: font.nsFont()]
    return ceil(texts.lazy.filter { $0.count + 2 >= most }.prefix(8).map { ($0 as NSString).size(withAttributes: face).width }.max() ?? 0) + 1
}

/// Uma casa de tabela, com a largura da coluna e a linha de baixo.
private struct PipelineCell: View {
    let text: String
    let font: PipelineFont
    var color = DS.Color.textPrimary
    var isRight = false
    var padding = P.dataPadding

    var body: some View { PipelineLine(text, font, color).padding(.horizontal, padding).frame(maxWidth: .infinity, alignment: isRight ? .trailing : .leading) }
}

// MARK: What arrives

/// O caminho do dado, um pedido de verdade e em que ele vira.
struct PipelineArrivesBody: View {
    let arrives: PanelDoc.Arrives
    @Environment(\.pipelineRoom) private var room

    var body: some View {
        VStack(alignment: .leading, spacing: P.arrivesGap) {
            HStack(spacing: DS.Space.s2 - DSMetrics.hairline) {
                ForEach(Array(arrives.way.enumerated()), id: \.offset) { index, stop in
                    if index > 0 { Rectangle().fill(DS.Color.pipelineWire).frame(minWidth: P.wayLine, maxWidth: .infinity).frame(height: DSMetrics.hairline) }
                    HStack(spacing: DS.Space.s2) {
                        PipelineMark(stop.mark, size: P.way).foregroundStyle(DS.Color.pipelineSoft)
                        VStack(alignment: .leading, spacing: 0) {
                            PipelineLine(stop.title, .wayTitle)
                            PipelineLine(stop.text, .wayText, DS.Color.textSecondary)
                        }
                    }
                    .layoutPriority(1)
                }
            }
            let widths = PipelineSides.arrives.widths(room), isWide = widths != nil, became = widths?.1 ?? room
            let sides = isWide ? AnyLayout(HStackLayout(alignment: .top, spacing: P.sidesGap)) : AnyLayout(VStackLayout(alignment: .leading, spacing: P.sidesGap))
            sides {
                if let request = arrives.request { asked(request).frame(width: widths?.0).accessibilityElement(children: .contain) }
                if let fields = arrives.fields { table(fields, became - DSMetrics.hairline * 2).frame(width: became).accessibilityElement(children: .contain) }
            }
            if let proof = arrives.proof {
                HStack(alignment: .top, spacing: DS.Space.s2) {
                    if let icon = proof.icon { PipelineIcon(icon, size: P.sign).foregroundStyle(PipelineTone(proof.tone).dot).padding(.top, DSMetrics.hairline) }
                    Text(verbatim: proof.text).pipelineParagraph(.note).foregroundStyle(DS.Color.pipelineSecond)
                }
            }
        }
    }

    private func asked(_ request: PanelDoc.Arrives.Request) -> some View {
        PipelineTextBox(headH: P.boxHeadH - DSMetrics.hairline) {
            HStack(spacing: DS.Space.s2) {
                PipelineLine(request.method, .request, DS.Color.pipelineGoodText).fixedSize()
                PipelineLine(request.address, .request)
            }
        } content: {
            PipelineTextPane(
                lines: request.lines.map { .init(text: $0.text, ink: $0.used ? DS.Color.pipelineAddText : DS.Color.textSecondary, back: $0.used ? DS.Color.pipelineUsed : nil) },
                style: .init(font: .sent, paddingV: P.boxHeadV, leading: P.boxHeadH, trailing: P.boxHeadH), label: request.address)
                .frame(height: P.sent)
        }
    }

    private func table(_ fields: PanelDoc.Arrives.Fields, _ wide: CGFloat) -> some View {
        VStack(spacing: 0) {
            row(fields.columns, wide) { _ in (.smallMedium.lined(17), DS.Color.textSecondary) }
            Rectangle().fill(DS.Color.accent).frame(height: DSMetrics.hairline)
            ForEach(Array(fields.rows.enumerated()), id: \.offset) { index, cells in
                row(cells, wide) { $0 < 2 ? (.fieldMono, DS.Color.textPrimary) : (.fieldText, DS.Color.pipelineSecond) }
                if index < fields.rows.count - 1 { PipelineRule() }
            }
        }
        .modifier(PipelineFramed())
    }

    private func row(_ cells: [String], _ wide: CGFloat, look: @escaping (Int) -> (PipelineFont, Color)) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            ForEach(Array(cells.enumerated()), id: \.offset) { index, text in
                let (font, color) = look(index), isLast = index == cells.count - 1, share: CGFloat? = isLast ? nil : wide * P.fieldsShare
                Text(verbatim: text).pipelineParagraph(font).foregroundStyle(color)
                    .padding(.leading, P.fieldPadding).padding(.trailing, isLast ? P.fieldLast : .zero)
                    .frame(width: share, alignment: .leading)
                    .frame(maxWidth: isLast ? .infinity : nil, alignment: .leading)
            }
        }
        .padding(.vertical, P.fieldPaddingV)
        .accessibilityElement(children: .combine)
    }
}

extension PipelineFont {
    func lined(_ line: CGFloat) -> Self {
        var mine = self
        mine.line = line
        return mine
    }
}

// MARK: Live e Waiting

/// Uma linha por aviso, novas em cima.
struct PipelineLiveBody: View {
    let page: PipelinePage
    let live: PanelDoc.Live

    var body: some View {
        let title = min(P.feedMost, pipelineWidest(live.rows.map(\.title), .noteMedium)), event = min(P.feedMost, pipelineWidest(live.rows.map(\.event), .noteMono))
        let took = pipelineWidest(live.rows.map { $0.took ?? "" }, .noteMono)
        PipelineFeed(page: page, rows: live.rows, more: live.more) { row in
            PipelineLine(row.at, .noteMono, DS.Color.textSecondary).fixedSize().frame(minWidth: P.feedWhen - P.feedH, alignment: .leading)
            HStack(spacing: DS.Space.s2) {
                PipelineMark(row.mark, size: P.markSmall)
                PipelineLine(row.title, .noteMedium)
            }
            .frame(width: title + P.markSmall + DS.Space.s2, alignment: .leading)
            PipelineLine(row.event, .noteMono, DS.Color.pipelineSecond).frame(width: event, alignment: .leading)
            PipelineLine(row.text, .note, row.tone == .good ? DS.Color.textPrimary : PipelineTone(row.tone).soft).frame(maxWidth: .infinity, alignment: .leading)
            if let mark = row.markText { PipelineTag(text: mark, tone: .info) }
            PipelineLine(row.took ?? "", .noteMono, PipelineTone(row.tone).soft).frame(width: took, alignment: .trailing)
        }
    }
}

/// O que está segurado, esperando a pessoa.
struct PipelineHeldBody: View {
    let page: PipelinePage
    let held: PanelDoc.Held

    var body: some View {
        let title = min(P.feedMost, pipelineWidest(held.rows.map(\.title), .noteMedium))
        PipelineFeed(page: page, rows: held.rows, more: held.more) { row in
            PipelineLine(row.at, .noteMono, DS.Color.textSecondary).fixedSize().frame(minWidth: P.feedWhen - P.feedH, alignment: .leading)
            HStack(spacing: DS.Space.s2) {
                PipelineMark(row.mark, size: P.markSmall)
                PipelineLine(row.title, .noteMedium)
            }
            .frame(width: title + P.markSmall + DS.Space.s2, alignment: .leading)
            PipelineLine(row.text, .note, DS.Color.pipelineWarnText).frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

/// Um selo que cabe na altura de uma linha.
private struct PipelineTag: View {
    let text: String
    let tone: DocTone

    var body: some View {
        PipelineLine(text, .smallMedium, PipelineTone(tone).text).fixedSize().padding(.horizontal, PipelineMetrics.badgePaddingH)
            .background(PipelineTone(tone).back, in: Capsule(style: .circular))
    }
}

private struct PipelineFeed<Row: Identifiable, Cells: View>: View where Row.ID == String {
    let page: PipelinePage
    let rows: [Row]
    let more: String?
    @ViewBuilder let cells: (Row) -> Cells

    var body: some View {
        PipelineListScroll(ids: rows.map(\.id), height: P.feedRow, above: P.paddingV, holds: true, onReading: { page.panel.isReading = $0 }) { window in
            VStack(spacing: 0) {
                PipelineLazyRows(rows: rows, height: P.feedRow, window: window) { row, isLast in
                    HStack(spacing: P.feedH * 2) { cells(row) }
                        .padding(.horizontal, P.feedH)
                        .frame(maxHeight: .infinity)
                        .overlay(alignment: .bottom) { if !isLast { PipelineRule() } }
                        .accessibilityElement(children: .combine)
                }
                if more != nil { PipelineMoreButton(page: page).padding(.top, P.olderGap) }
            }
            .padding(.horizontal, P.paddingH).padding(.vertical, P.paddingV)
        }
    }
}

// MARK: Data

/// As linhas, e de onde veio a que está escolhida. Enquanto a origem da nova não chega, a da outra fica apagada: ela não é desta linha.
struct PipelineDataBody: View {
    let page: PipelinePage
    let doc: PanelDoc
    let data: PanelDoc.Rows

    var body: some View { GeometryReader { list($0.size.width) } }

    private func list(_ room: CGFloat) -> some View {
        let live = page.isLive, chosen = page.panel.row ?? data.selected, height = live ? P.dataRowLive : P.dataRow
        let inside = max(0, room - P.paddingH * 2), split = PipelineSides.data.widths(inside), isWide = split != nil
        let sheet = data.source == nil ? inside : split?.0 ?? inside
        let picks = doc.node != "pipeline" && (data.source != nil || data.table.rows.contains { !$0.key.isEmpty })
        let sides = isWide ? AnyLayout(HStackLayout(alignment: .top, spacing: P.dataGap)) : AnyLayout(VStackLayout(alignment: .leading, spacing: P.dataGapV))
        return PipelineListScroll(ids: data.table.rows.map(\.key), height: height, above: P.paddingV + P.dataHead + DSMetrics.hairline) { window in
            sides {
                VStack(spacing: 0) {
                    table(window, sheet - DSMetrics.hairline * 2, chosen, height, live, picks)
                    if data.table.more != nil { PipelineMoreButton(page: page).padding(.top, P.olderGap) }
                }
                .frame(width: sheet)
                if let source = data.source { PipelineOrigin(source: source, isStill: chosen != data.selected) }
            }
            .padding(.horizontal, P.paddingH).padding(.vertical, P.paddingV)
        }
    }

    /// Com mais colunas do que cabem, a tabela anda para o lado dentro da moldura dela.
    private func table(_ window: PipelineVisibleRows, _ wide: CGFloat, _ chosen: String?, _ height: CGFloat, _ live: Bool, _ picks: Bool) -> some View {
        let columns = data.table.columns, needs = Self.needs(columns, data.table.rows, live), shares = Self.widths(columns, data.table.rows, wide)
        let fits = zip(shares, needs).allSatisfy { $0 >= min($1, P.dataLeast) }
        return ScrollView(.horizontal) { grid(window, fits ? shares : needs, chosen, height, live, picks) }
            .scrollDisabled(fits)
            .modifier(PipelineFramed())
    }

    private func grid(_ window: PipelineVisibleRows, _ widths: [CGFloat], _ chosen: String?, _ height: CGFloat, _ live: Bool, _ picks: Bool) -> some View {
        let columns = data.table.columns
        return VStack(spacing: 0) {
            HStack(spacing: 0) {
                ForEach(Array(columns.enumerated()), id: \.offset) { index, column in
                    PipelineCell(text: column.label, font: .cellMedium, color: DS.Color.textSecondary, isRight: column.align == .right).frame(width: widths[index])
                }
            }
            .frame(height: P.dataHead - DSMetrics.hairline)
            .accessibilityElement(children: .combine)
            Rectangle().fill(DS.Color.accent).frame(height: DSMetrics.hairline)
            PipelineLazyRows(rows: data.table.rows, height: height, window: window) { row, isLast in
                PipelineDataRow(name: page.name, row: row, columns: columns, widths: widths, isOn: row.key == chosen && picks, isLive: live, isLast: isLast, picks: picks)
            }
        }
    }

    /// O que cada coluna pede para se ler inteira, até um limite.
    private static func needs(_ columns: [DocTable.Column], _ rows: [DocTable.Row], _ live: Bool) -> [CGFloat] {
        columns.enumerated().map { index, column in
            let cells = rows.prefix(50).map { index < $0.cells.count ? $0.cells[index] : "" }
            let text = max(pipelineWidest([column.label], .cellMedium), pipelineWidest(cells, column.mono ? .cellMono : index == 0 ? .bodyMedium : .cell))
            return min(P.dataMost, text + (live ? P.feedH : P.dataPadding) * 2)
        }
    }

    /// O nome da linha é a coluna maior; data e número são estreitas; o que sobra é dos textos.
    @MainActor private static func widths(_ columns: [DocTable.Column], _ rows: [DocTable.Row], _ wide: CGFloat) -> [CGFloat] {
        let shares: [CGFloat?] = columns.enumerated().map { index, one in index == 0 ? 0.38 : one.align == .right ? 0.19 : one.mono ? 0.24 : nil }
        let taken = shares.compactMap { $0 }.reduce(0, +), texts = shares.filter { $0 == nil }.count
        guard texts > 0 else { return shares.map { ($0 ?? 0) / max(taken, 0.01) * wide } }
        let fit = min(1, 0.75 / taken), left = 1 - taken * fit
        let sample = rows.prefix(50), letters = columns.indices.map { index in
            shares[index] == nil ? CGFloat(min(40, max(columns[index].label.count, sample.map { index < $0.cells.count ? $0.cells[index].count : 0 }.max() ?? 0))) : 0
        }
        let all = max(1, letters.reduce(0, +))
        return columns.indices.map { index in (shares[index].map { $0 * fit } ?? left * letters[index] / all) * wide }
    }
}

private struct PipelineDataRow: View {
    let name: String
    let row: DocTable.Row
    let columns: [DocTable.Column]
    let widths: [CGFloat]
    let isOn: Bool
    let isLive: Bool
    let isLast: Bool
    let picks: Bool

    var body: some View {
        if picks {
            ActionButton(.pipelinesRow, id: .pipelinesData(row.key), argument: .select("\(name)|\(row.key)")) { cells }
                .buttonStyle(RowStyle(isOn: isOn, isLast: isLast))
                .accessibilityLabel(Text(verbatim: row.cells.joined(separator: ", ")))
                .accessibilityAddTraits(isOn ? .isSelected : [])
        } else {
            cells.overlay(alignment: .bottom) { if !isLast { PipelineRule() } }.accessibilityElement(children: .combine)
        }
    }

    private var cells: some View {
        HStack(spacing: 0) {
            ForEach(Array(columns.enumerated()), id: \.offset) { index, column in
                let line: CGFloat = isLive ? 17 : 18, isName = index == 0
                PipelineCell(
                    text: index < row.cells.count ? row.cells[index] : "",
                    font: (column.mono ? PipelineFont.cellMono : isName ? (isLive ? .cellMedium : .bodyMedium) : .cell).lined(line),
                    color: column.mono && column.align == .left && !isName ? DS.Color.textSecondary : DS.Color.textPrimary, isRight: column.align == .right,
                    padding: isLive ? P.feedH : P.dataPadding)
                    .frame(width: index < widths.count ? widths[index] : nil)
            }
        }
        .frame(maxHeight: .infinity)
    }

    private struct RowStyle: ButtonStyle {
        let isOn: Bool
        let isLast: Bool

        func makeBody(configuration: Configuration) -> some View { Look(isOn: isOn, isLast: isLast, configuration: configuration) }

        private struct Look: View {
            let isOn: Bool
            let isLast: Bool
            let configuration: Configuration
            @State private var isHovered = false
            @Environment(\.isFocused) private var isFocused

            var body: some View {
                configuration.label
                    .overlay(alignment: .bottom) { if !isLast { PipelineRule() } }
                    .background(isOn ? DS.Color.sidebarSelected : isHovered ? DS.Color.secondary : .clear)
                    .contentShape(Rectangle())
                    .onHover { isHovered = $0 }
                    .overlay { if isFocused { Rectangle().strokeBorder(DS.Color.locate, lineWidth: PipelineBoxMetrics.focus) } }
            }
        }
    }
}

/// "Where this row came from".
private struct PipelineOrigin: View {
    let source: PanelDoc.Rows.Source
    let isStill: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: P.originGap) {
            PipelineWrap(source.title, .bodyStrong)
            ForEach(Array(source.items.enumerated()), id: \.offset) { _, item in
                VStack(alignment: .leading, spacing: 0) {
                    PipelineLine(item.label, .small, DS.Color.textSecondary)
                    HStack(spacing: P.originMarkGap) {
                        ForEach(Array(item.marks.enumerated()), id: \.offset) { PipelineMark($0.element, size: P.originMark) }
                        Text(verbatim: item.text).pipelineParagraph(item.mono ? PipelineFont.cellMono : .body).textSelection(.enabled)
                    }
                    .foregroundStyle(DS.Color.textPrimary)
                }
                .accessibilityElement(children: .combine)
                .accessibilityAddTraits(.isStaticText)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .opacity(isStill ? P.still : 1)
        .animation(isStill ? MotionPolicy.shared.animation(MotionTokens.Easing.standard, MotionTokens.Duration.base)?.delay(0.15) : nil, value: isStill)
    }
}

// MARK: Code, logs e comandos

struct PipelineCodeBody: View {
    let page: PipelinePage
    let code: PanelDoc.Code

    var body: some View {
        let style = PipelineTextPane.Style(font: page.isLive ? .codeLive : .code, paddingV: DS.Space.s2, leading: P.codeLeading, trailing: P.boxHeadH)
        let isDiff = code.lines.contains { $0.op != .same }
        VStack(spacing: 0) {
            PipelineTextBox(headV: code.files.count > 1 ? P.filesPaddingV : P.boxHeadV, headH: code.files.count > 1 ? P.filesPaddingH : P.boxHeadH) {
                if code.files.count > 1 {
                    PipelineFlow(gap: P.filesGap, lineGap: P.filesGap) {
                        ForEach(code.files) { PipelineFileButton(name: page.name, file: $0, mark: PipelinePath.mark($0.path), isOn: $0.path == code.file) }
                    }
                } else {
                    HStack(spacing: P.whoGap) {
                        PipelineMark(PipelinePath.mark(code.file), size: P.fileMark).foregroundStyle(DS.Color.textSecondary)
                        PipelinePath(path: code.file, font: .smallMono.lined(18))
                    }
                }
            } content: {
                PipelineTextPane(
                    lines: code.lines.map { line in
                        .init(
                            text: isDiff ? "\(line.op.rawValue) \(line.text)" : line.text, ink: line.op.ink ?? DS.Color.pipelineSoft, back: line.op.back, number: line.number)
                    }, style: style, label: code.file)
                    .frame(maxHeight: PipelineTextPane.height(code.lines.count, style))
                    .a11y(.pipelinesText, label: code.file)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, P.paddingH).padding(.vertical, P.paddingV)
    }
}

extension PanelDoc.LineChange {
    var ink: Color? {
        switch self {
        case .same: nil
        case .added: DS.Color.pipelineAddText
        case .removed: DS.Color.pipelineCutText
        }
    }

    var back: Color? {
        switch self {
        case .same: nil
        case .added: DS.Color.pipelineAddBack
        case .removed: DS.Color.pipelineCutBack
        }
    }
}

/// Um arquivo que se abre: na aba Code e embaixo de um plano.
struct PipelineFileButton: View {
    let name: String
    let file: DocFile
    let mark: DocMark
    var isOn = false

    var body: some View {
        let ink = isOn ? Color.white : DS.Color.pipelineSecond
        ActionButton(.pipelinesFile, id: .pipelinesFile(file.path), argument: .select("\(name)|\(file.path)"), tooltip: file.path) {
            HStack(spacing: P.whoGap) {
                PipelineMark(mark, size: P.fileMark)
                PipelineLine(file.label, .smallMedium, ink).fixedSize()
            }
            .foregroundStyle(ink)
            .padding(.horizontal, P.filePadding).frame(height: P.file)
        }
        .buttonStyle(PipelineQuietStyle(isOn: isOn, radius: P.fileRadius))
        .accessibilityLabel(Text(verbatim: file.label))
        .accessibilityAddTraits(isOn ? .isSelected : [])
    }
}

/// O log, com o fim à vista. "More" fica em cima das linhas: é de lá que vêm as mais velhas.
struct PipelineLogsBody: View {
    let page: PipelinePage
    let logs: PanelDoc.Logs
    @State private var y: CGFloat = 0

    var body: some View {
        let hasMore = logs.more != nil
        PipelineTextPane(
            lines: logs.lines.map { .init(text: $0.text, ink: $0.tone == .neutral ? DS.Color.pipelineLog : PipelineTone($0.tone).soft, at: $0.at) },
            style: .init(font: .code, paddingV: P.paddingV, leading: P.paddingH, trailing: P.paddingH, wraps: true, follows: true),
            label: String(localized: "Logs", bundle: .module), top: hasMore ? P.older + P.olderBelow : 0
        ) { reading, at in
            page.panel.isReading = reading
            // Só enquanto o botão pode aparecer: rolar um log comprido não redesenha nada.
            let next = hasMore ? min(at, P.older * 3) : 0
            if next != y { y = next }
        }
        .overlay(alignment: .top) { if hasMore { PipelineMoreButton(page: page).padding(.top, P.paddingV).offset(y: -y) } }
        .clipped()
        .a11y(.pipelinesText)
    }
}

/// Os comandos de verdade que rodaram, sem nenhum segredo.
struct PipelineTerminalBody: View {
    let lines: [PanelDoc.TerminalLine]

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 0) {
                ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                    let ink = line.tone != .neutral ? PipelineTone(line.tone).soft : line.who.isEmpty ? DS.Color.textSecondary : DS.Color.textPrimary
                    HStack(alignment: .top, spacing: DS.Space.s2) {
                        HStack(spacing: P.whoGap) {
                            if let mark = line.mark { PipelineMark(mark, size: P.fileMark) }
                            PipelineLine(line.who, .codeLive, ink)
                        }
                        .frame(width: P.who, alignment: .leading)
                        Text(verbatim: line.text).pipelineParagraph(.codeLive).foregroundStyle(ink).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .foregroundStyle(ink)
                    .accessibilityElement(children: .combine)
                    .accessibilityAddTraits(.isStaticText)
                }
            }
            .padding(.horizontal, P.paddingH).padding(.vertical, P.paddingV)
        }
        .defaultScrollAnchor(.bottom, for: .initialOffset)
        .defaultScrollAnchor(.bottom, for: .sizeChanges)
        .defaultScrollAnchor(.top, for: .alignment)
    }
}

// MARK: Versões, construção e o corpo sem nada

struct PipelineVersionsBody: View {
    let rows: [PanelDoc.Version]
    let target: PipelineCommand.Target

    var body: some View {
        let number = pipelineWidest(rows.map { String($0.version) }, .noteMono), at = pipelineWidest(rows.map(\.at), .note)
        let by = min(P.feedMost, pipelineWidest(rows.map(\.by), .note))
        VStack(spacing: 0) {
            ForEach(rows) { row in
                HStack(spacing: P.feedH * 2) {
                    PipelineLine(String(row.version), .noteMono, DS.Color.textSecondary).frame(width: number, alignment: .leading)
                    PipelineLine(row.at, .note, DS.Color.textSecondary).frame(width: at, alignment: .leading)
                    VStack(alignment: .leading, spacing: 0) {
                        Text(verbatim: row.why).pipelineParagraph(.noteMedium).foregroundStyle(DS.Color.textPrimary)
                        if let text = row.text { Text(verbatim: text).pipelineParagraph(.note).foregroundStyle(DS.Color.pipelineWarnText) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    PipelineLine(row.by, .note, DS.Color.pipelineSecond).frame(width: by, alignment: .leading)
                    if row.current {
                        PipelineBadgeText(badge: DocBadge(text: String(localized: "Live now", bundle: .module), tone: .good))
                    } else if let action = row.action {
                        PipelineActionButton(action: action, target: target, size: .strip)
                    }
                }
                .padding(.horizontal, P.feedH).padding(.vertical, P.feedV)
                .overlay(alignment: .bottom) { if row.id != rows.last?.id { PipelineRule() } }
                .accessibilityElement(children: .contain)
            }
        }
    }
}

struct PipelineBuildBody: View {
    let doc: PanelDoc
    let build: PanelDoc.Build

    var body: some View {
        VStack(alignment: .leading, spacing: P.sidesGap) {
            HStack(spacing: P.arrivesGap) {
                PipelineMark(doc.mark, size: P.subject)
                PipelineLine(doc.title, .bodyStrong).fixedSize()
                PipelineLine(build.text, .body, DS.Color.textSecondary)
            }
            PipelineTrack(progress: build.progress, label: doc.title)
            LazyVGrid(columns: [GridItem(.adaptive(minimum: P.fieldColumn), spacing: P.dataGap, alignment: .topLeading)], alignment: .leading, spacing: P.originGap) {
                ForEach(Array(build.checks.enumerated()), id: \.offset) { _, check in
                    HStack(alignment: .top, spacing: DS.Space.s2) {
                        PipelineSign(state: check.state).padding(.top, P.ringLine)
                        PipelineWrap(check.text, .body, check.state == .waiting ? DS.Color.textSecondary : DS.Color.textPrimary)
                    }
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(Text("\(PipelineSign.said(check.state)): \(check.text)", bundle: .module))
                    .accessibilityAddTraits(.isStaticText)
                }
            }
        }
    }
}

/// Quanto já foi feito.
struct PipelineTrack: View {
    let progress: Double
    var label = ""

    var body: some View {
        Capsule(style: .circular).fill(DS.Color.accent).frame(height: P.track)
            .overlay {
                GeometryReader { room in Capsule(style: .circular).fill(DS.Color.aiAccent).frame(width: room.size.width * progress) }
            }
            .animation(MotionPolicy.shared.animation(MotionTokens.Easing.standard, MotionTokens.Duration.base), value: progress)
            .accessibilityRepresentation { ProgressView(value: progress) { Text(verbatim: label) } }
    }
}

/// Nada para mostrar: uma frase, e o que fazer quando há algo a fazer.
struct PipelineNothing: View {
    let empty: DocEmpty
    let mark: DocMark?
    let target: PipelineCommand.Target

    var body: some View {
        VStack(spacing: P.sidesGap) {
            if empty.action != nil, let mark { PipelineMark(mark, size: P.emptyMark).foregroundStyle(DS.Color.pipelineSoft) }
            VStack(spacing: P.filesGap) {
                PipelineWrap(empty.title, empty.action == nil ? .body : .emptyTitle, empty.action == nil ? DS.Color.pipelineSecond : DS.Color.textPrimary)
                if !empty.text.isEmpty { PipelineWrap(empty.text, .body, DS.Color.textSecondary) }
            }
            .frame(maxWidth: P.textWidth)
            if let action = empty.action { PipelineActionButton(action: action, target: target) }
        }
        .multilineTextAlignment(.center)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}
