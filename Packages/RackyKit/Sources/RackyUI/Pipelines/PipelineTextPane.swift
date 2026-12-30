import RackyDesignSystem
import AppKit
import SwiftUI

/// Uma linha de código, de log ou de um pedido, com as cores dela.
struct PipelineTextLine: Equatable {
    var text: String
    var ink: Color
    /// A linha inteira ganha fundo: o que entra e o que sai de um diff.
    var back: Color?
    /// A hora de um log, antes do texto.
    var at: String?
    var number: Int?
}

/// Muito texto de linhas iguais: selecionável, copiável e leve com milhares de linhas. É só texto: nada nele vira link nem formatação.
struct PipelineTextPane: NSViewRepresentable {
    struct Style: Equatable {
        var font: PipelineFont
        var paddingV: CGFloat
        var leading: CGFloat
        var trailing: CGFloat = 0
        /// Quebra linhas compridas; sem isto, elas rolam para o lado.
        var wraps = false
        /// As linhas novas entram embaixo: quem está no fim acompanha.
        var follows = false
        /// Tem a altura do conteúdo, e a roda do mouse na vertical é de quem está em volta.
        var isWhole = false
    }

    let lines: [PipelineTextLine]
    let style: Style
    let label: String
    /// Espaço no topo para um botão por cima.
    var top: CGFloat = 0
    /// A pessoa subiu para ler; e quanto ela rolou.
    var onScroll: (_ isReading: Bool, _ y: CGFloat) -> Void = { _, _ in }

    static func height(_ count: Int, _ style: Style) -> CGFloat { CGFloat(count) * style.font.line + style.paddingV * 2 }

    func makeNSView(context: Context) -> PipelineTextScroll { PipelineTextScroll(style: style) }

    func updateNSView(_ view: PipelineTextScroll, context: Context) {
        view.onScroll = onScroll
        view.text.setAccessibilityLabel(label)
        view.show(lines, style: style, top: top)
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: PipelineTextScroll, context: Context) -> CGSize? {
        guard style.isWhole else { return nil }
        return CGSize(width: proposal.width ?? 0, height: Self.height(lines.count, style))
    }
}

@MainActor
final class PipelineTextScroll: NSScrollView {
    let text: PipelineTextView
    var onScroll: (Bool, CGFloat) -> Void = { _, _ in }
    private(set) var isReading = false
    private var isSetting = false

    init(style: PipelineTextPane.Style) {
        text = PipelineTextView(style: style)
        super.init(frame: .zero)
        drawsBackground = false
        borderType = .noBorder
        autohidesScrollers = true
        scrollerStyle = .overlay
        hasVerticalScroller = !style.isWhole
        hasHorizontalScroller = !style.wraps
        horizontalScrollElasticity = style.wraps ? .none : .automatic
        verticalScrollElasticity = style.isWhole ? .none : .automatic
        automaticallyAdjustsContentInsets = false
        documentView = text
        contentView.postsBoundsChangedNotifications = true
        NotificationCenter.default.addObserver(self, selector: #selector(moved), name: NSView.boundsDidChangeNotification, object: contentView)
    }

    @available(*, unavailable) required init?(coder: NSCoder) { nil }

    override var isFlipped: Bool { true }

    func show(_ lines: [PipelineTextLine], style: PipelineTextPane.Style, top: CGFloat) {
        guard text.lines != lines || text.style != style || text.top != top else { return }
        isSetting = true
        let held = isReading ? text.held(at: contentView.bounds.minY) : nil
        text.set(lines, style: style, top: top)
        fit()
        if style.follows { settle(held) }
        isSetting = false
        reflectScrolledClipView(contentView)
        moved()
    }

    override func tile() {
        super.tile()
        guard text.fitted != contentView.bounds.size else { return }
        isSetting = true
        let held = isReading ? text.held(at: contentView.bounds.minY) : nil
        fit()
        if text.style.follows { settle(held) }
        isSetting = false
    }

    private func fit() { text.fit(contentView.bounds.size) }

    /// Quem está no fim fica no fim; quem saiu dele fica com a mesma linha no mesmo lugar.
    private func settle(_ held: PipelineTextView.Held?) {
        let most = max(0, text.frame.height - contentView.bounds.height)
        let y = isReading ? held.map { min(most, max(0, text.place(of: $0))) } ?? min(most, contentView.bounds.minY) : most
        contentView.scroll(to: CGPoint(x: contentView.bounds.minX, y: y))
    }

    @objc private func moved() {
        guard !isSetting, contentView.bounds.height > 0 else { return }
        let most = text.frame.height - contentView.bounds.height, y = contentView.bounds.minY
        isReading = text.style.follows && most - y > 4
        onScroll(isReading, y)
    }

    /// Um diff inteiro à vista rola só para o lado; para cima e para baixo quem rola é a folha.
    override func scrollWheel(with event: NSEvent) {
        if text.style.isWhole, abs(event.scrollingDeltaY) >= abs(event.scrollingDeltaX) { nextResponder?.scrollWheel(with: event) } else { super.scrollWheel(with: event) }
    }
}

@MainActor
final class PipelineTextView: NSTextView {
    /// A linha que a pessoa lia, e quanto dela já tinha saído por cima.
    struct Held {
        var index: Int
        var hidden: CGFloat
        var near: ArraySlice<PipelineTextLine>
    }

    private(set) var lines: [PipelineTextLine] = []
    private(set) var style: PipelineTextPane.Style
    private(set) var top: CGFloat = 0
    private(set) var fitted = CGSize.zero
    private var widest: CGFloat = 0
    /// Onde começa cada linha no texto.
    private var starts: [Int] = []

    init(style: PipelineTextPane.Style) {
        self.style = style
        let storage = NSTextStorage(), layout = NSLayoutManager(), container = NSTextContainer(size: CGSize(width: 0, height: CGFloat.greatestFiniteMagnitude))
        storage.addLayoutManager(layout)
        layout.addTextContainer(container)
        layout.allowsNonContiguousLayout = !style.wraps
        container.lineFragmentPadding = 0
        super.init(frame: .zero, textContainer: container)
        isEditable = false
        isSelectable = true
        isRichText = false
        drawsBackground = false
        isVerticallyResizable = false
        isHorizontallyResizable = false
        isAutomaticLinkDetectionEnabled = false
        isAutomaticDataDetectionEnabled = false
        usesFindBar = false
        focusRingType = .none
        selectedTextAttributes = [.backgroundColor: NSColor(DS.Color.locate).withAlphaComponent(0.3)]
    }

    @available(*, unavailable) required init?(coder: NSCoder) { nil }

    func set(_ new: [PipelineTextLine], style: PipelineTextPane.Style, top: CGFloat) {
        let isSame = self.style == style, old = lines
        self.style = style
        self.top = top
        lines = new
        guard !isSame || old != new else { return }
        // Só o pedaço que mudou: um log que cresce no fim não refaz o começo, e a seleção continua onde estava.
        var head = 0, tail = 0
        if isSame {
            let least = min(old.count, new.count)
            while head < least, old[head] == new[head] { head += 1 }
            while tail < least - head, old[old.count - 1 - tail] == new[new.count - 1 - tail] { tail += 1 }
        }
        let from = head < starts.count ? starts[head] : textStorage?.length ?? 0
        let to = old.count - tail < starts.count ? starts[old.count - tail] : textStorage?.length ?? 0
        let made = NSMutableAttributedString()
        for line in new[head..<(new.count - tail)] { made.append(drawn(line)) }
        textStorage?.replaceCharacters(in: NSRange(location: from, length: to - from), with: made)
        starts.removeAll(keepingCapacity: true)
        var at = 0
        for line in new {
            starts.append(at)
            at += line.text.utf16.count + (line.at.map { $0.utf16.count + 1 } ?? 0) + 1
        }
        widest = style.wraps ? 0 : Self.widest(new, style.font)
        needsDisplay = true
    }

    private func drawn(_ line: PipelineTextLine) -> NSAttributedString {
        let look = NSMutableParagraphStyle(), font = style.font.nsFont()
        look.minimumLineHeight = style.font.line
        look.maximumLineHeight = style.font.line
        look.lineBreakMode = style.wraps ? .byWordWrapping : .byClipping
        // O sistema encosta a letra no pé da linha; a base certa é a do navegador.
        let lift = style.font.line + font.descender - style.font.baseline
        let face: [NSAttributedString.Key: Any] = [.font: font, .paragraphStyle: look, .baselineOffset: lift]
        let made = NSMutableAttributedString()
        if let at = line.at {
            made.append(NSAttributedString(string: at, attributes: face.merging([.foregroundColor: NSColor(DS.Color.pipelineFourth)]) { $1 }))
            made.append(NSAttributedString(string: " ", attributes: face.merging([.kern: PipelinePanelMetrics.logGap - (" " as NSString).size(withAttributes: [.font: font]).width]) { $1 }))
        }
        made.append(NSAttributedString(string: line.text + "\n", attributes: face.merging([.foregroundColor: NSColor(line.ink)]) { $1 }))
        return made
    }

    /// A letra tem largura fixa: a linha mais comprida em letras é quase sempre a mais larga, e medir as poucas maiores basta.
    private static func widest(_ lines: [PipelineTextLine], _ font: PipelineFont) -> CGFloat {
        let most = lines.map(\.text.utf16.count).max() ?? 0, face = [NSAttributedString.Key.font: font.nsFont()]
        return lines.lazy.filter { $0.text.utf16.count * 2 > most }.prefix(400).map { ($0.text as NSString).size(withAttributes: face).width }.max() ?? 0
    }

    func fit(_ size: CGSize) {
        fitted = size
        textContainerInset = CGSize(width: style.leading, height: style.paddingV + top / 2)
        let wide = style.wraps ? size.width : max(size.width, ceil(widest) + style.leading + style.trailing)
        textContainer?.size = CGSize(width: max(1, style.wraps ? wide - style.leading - style.trailing : wide), height: .greatestFiniteMagnitude)
        var tall = PipelineTextPane.height(lines.count, style) + top
        if style.wraps, let layoutManager, let textContainer {
            layoutManager.ensureLayout(for: textContainer)
            // A linha vazia depois da última quebra não é nossa.
            tall = layoutManager.usedRect(for: textContainer).height - layoutManager.extraLineFragmentRect.height + style.paddingV * 2 + top
        }
        setFrameSize(CGSize(width: wide, height: max(size.height, tall)))
    }

    override var textContainerOrigin: NSPoint { NSPoint(x: style.leading, y: style.paddingV + top) }

    override func drawBackground(in rect: NSRect) {
        guard !style.wraps, !lines.isEmpty else { return }
        let tall = style.font.line, origin = style.paddingV + top
        let first = max(0, Int((rect.minY - origin) / tall)), last = min(lines.count - 1, Int((rect.maxY - origin) / tall))
        guard first <= last else { return }
        let face: [NSAttributedString.Key: Any] = [.font: style.font.nsFont(), .foregroundColor: NSColor(DS.Color.pipelineWireStrong)]
        for index in first...last {
            let line = lines[index], y = origin + CGFloat(index) * tall
            if let back = line.back {
                NSColor(back).setFill()
                CGRect(x: 0, y: y, width: bounds.width, height: tall).fill()
            }
            if let number = line.number {
                let text = String(number) as NSString, size = text.size(withAttributes: face)
                text.draw(at: CGPoint(x: PipelinePanelMetrics.gutter - size.width, y: y + style.font.baseline - style.font.nsFont().ascender), withAttributes: face)
            }
        }
    }

    // MARK: Ficar no lugar

    func held(at y: CGFloat) -> Held? {
        guard !lines.isEmpty else { return nil }
        let index = self.index(at: y)
        return Held(index: index, hidden: y - self.y(of: index), near: lines[index..<min(lines.count, index + 3)])
    }

    /// Onde a mesma linha está agora. Log repete linha: quem decide é ela com as duas de baixo, a mais perto de onde estava contando do fim.
    func place(of held: Held) -> CGFloat {
        let near = Array(held.near), found = lines.indices.last { index in
            lines[index] == near.first && zip(lines[index...], near).allSatisfy { $0 == $1 }
        }
        return y(of: found ?? min(held.index, lines.count - 1)) + held.hidden
    }

    private func index(at y: CGFloat) -> Int {
        let inside = y - textContainerOrigin.y
        guard style.wraps, let layoutManager, let textContainer else { return min(lines.count - 1, max(0, Int(inside / style.font.line))) }
        let letter = layoutManager.characterIndex(for: CGPoint(x: 0, y: max(0, inside)), in: textContainer, fractionOfDistanceBetweenInsertionPoints: nil)
        return max(0, (starts.firstIndex { $0 > letter } ?? starts.count) - 1)
    }

    private func y(of index: Int) -> CGFloat {
        guard lines.indices.contains(index) else { return 0 }
        guard style.wraps, let layoutManager else { return textContainerOrigin.y + CGFloat(index) * style.font.line }
        return textContainerOrigin.y + layoutManager.lineFragmentRect(forGlyphAt: layoutManager.glyphIndexForCharacter(at: starts[index]), effectiveRange: nil).minY
    }
}
