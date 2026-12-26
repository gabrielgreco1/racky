import RackyCore
import RackyDesignSystem
import AppKit
import SwiftUI

/// Os ícones destas telas, 24 por 24 e só linha. São os mesmos da página web (runtime/pipelines/web/js/icons.js).
enum PipelineGlyph: Hashable {
    case doc(DocIcon)
    case pipelines, connections, more, fit, search, send, down, library

    fileprivate var shapes: String {
        switch self {
        case .doc(let icon): Self.shapes(icon)
        case .pipelines: #"<rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/><path d="M6.5 10v4a3 3 0 0 0 3 3H14"/>"#
        case .connections: #"<path d="M9 3v5M15 3v5"/><path d="M6 8h12v3a6 6 0 0 1-12 0z"/><path d="M12 17v4"/>"#
        case .more: #"<circle cx="5.5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="18.5" cy="12" r="1"/>"#
        case .fit: #"<path d="M4 9V5.500A1.5 1.5 0 0 1 5.5 4H9M15 4h3.500A1.5 1.5 0 0 1 20 5.500V9"/><path d="M20 15v3.500a1.5 1.5 0 0 1-1.5 1.500H15M9 20H5.500A1.5 1.5 0 0 1 4 18.500V15"/>"#
        case .search: #"<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.500"/>"#
        case .send: #"<path d="M12 19V6M6.5 11.500 12 6l5.500 5.500"/>"#
        case .down: #"<path d="m6 9 6 6 6-6"/>"#
        case .library: #"<path d="M4 4h5v16H4zM9 4h5v16H9z"/><path d="m15.500 5 3.500-1 2.500 15-3.500 1z"/>"#
        }
    }

    private static func shapes(_ icon: DocIcon) -> String {
        switch icon {
        case .alert: #"<path d="M12 4.5 3.5 19h17z"/><path d="M12 10v4M12 16.500v.1"/>"#
        case .arrow: #"<path d="M7 17 17 7M9 7h8v8"/>"#
        case .bolt: #"<path d="M13 3 5.5 13.500H11L10 21l7.5-10.500H12z"/>"#
        case .check: #"<path d="m5 12.5 4.5 4.500L19 7.5"/>"#
        case .clock: #"<circle cx="12" cy="12" r="8.5"/><path d="M12 7.500V12l3 2"/>"#
        case .cross: #"<path d="m7 7 10 10M17 7 7 17"/>"#
        case .eye: #"<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="3"/>"#
        case .file: #"<path d="M13.5 3.500H7a1.5 1.5 0 0 0-1.5 1.500v14A1.5 1.5 0 0 0 7 20.500h10a1.5 1.5 0 0 0 1.5-1.500V8.500z"/><path d="M13.5 3.500v5h5"/>"#
        case .folder: #"<path d="M3.5 7A1.5 1.5 0 0 1 5 5.500h4.500L11.5 8H19a1.5 1.5 0 0 1 1.5 1.500V17a1.5 1.5 0 0 1-1.5 1.500H5A1.5 1.5 0 0 1 3.5 17z"/>"#
        case .gear: #"<circle cx="12" cy="12" r="3"/><path d="M12 3.500v3M12 17.500v3M3.5 12h3M17.5 12h3M6 6l2.1 2.100M15.9 15.9 18 18M18 6l-2.1 2.100M8.1 15.9 6 18"/>"#
        case .lock: #"<rect x="5" y="11" width="14" height="9" rx="2.5"/><path d="M8.5 11V8a3.5 3.5 0 0 1 7 0v3"/>"#
        case .mail: #"<rect x="3.5" y="5.5" width="17" height="13" rx="2"/><path d="m4 7.5 8 6 8-6"/>"#
        case .monitor: #"<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M9 20h6M12 16v4"/>"#
        case .pause: #"<rect x="6" y="5" width="4" height="14" rx="1.5"/><rect x="14" y="5" width="4" height="14" rx="1.5"/>"#
        case .pencil: #"<path d="M4.5 19.5 5.5 15 16 4.5 19.5 8 9 18.500z"/><path d="M13.5 7 17 10.5"/>"#
        case .play: #"<path d="M8 5.500v13l10.5-6.500z"/>"#
        case .plus: #"<path d="M12 5v14M5 12h14"/>"#
        case .replay: #"<path d="M4 12a8 8 0 1 0 2.6-5.9"/><path d="M4 4.500V9h4.5"/>"#
        case .shield: #"<path d="M12 3 5 6v5.500c0 4.3 2.9 7.7 7 9.5 4.1-1.8 7-5.2 7-9.500V6z"/><path d="m9 12 2.2 2.200L15.2 10"/>"#
        case .table: #"<rect x="3.5" y="5" width="17" height="14" rx="2"/><path d="M3.5 10h17M10 10v9"/>"#
        case .terminal: #"<rect x="3" y="4" width="18" height="16" rx="3"/><path d="m7 9 3 3-3 3"/><path d="M13 15h4"/>"#
        case .webhook: #"<circle cx="12" cy="7" r="3.2"/><circle cx="6" cy="17" r="3.2"/><circle cx="18" cy="17" r="3.2"/><path d="M10.5 9.8 7.5 14.200M13.5 9.800l3 4.400M9.2 17h5.6"/>"#
        }
    }
}

struct PipelineIcon: View {
    let glyph: PipelineGlyph
    let size: CGFloat
    var weight: CGFloat = 1.6

    init(_ icon: DocIcon, size: CGFloat, weight: CGFloat = 1.6) { self.init(.doc(icon), size: size, weight: weight) }

    init(_ glyph: PipelineGlyph, size: CGFloat, weight: CGFloat = 1.6) {
        self.glyph = glyph
        self.size = size
        self.weight = weight
    }

    var body: some View {
        Image(nsImage: PipelineIconImages.image(glyph, weight: weight)).renderingMode(.template).resizable().interpolation(.high)
            .frame(width: size, height: size).accessibilityHidden(true)
    }
}

@MainActor
enum PipelineIconImages {
    private struct Key: Hashable { var glyph: PipelineGlyph; var weight: CGFloat }
    private static var made: [Key: NSImage] = [:]

    static func image(_ glyph: PipelineGlyph, weight: CGFloat) -> NSImage {
        let key = Key(glyph: glyph, weight: weight)
        if let image = made[key] { return image }
        let paint = glyph == .doc(.pause)
            ? #"fill="black""# : #"fill="none" stroke="black" stroke-width="\#(weight)" stroke-linecap="round" stroke-linejoin="round""#
        let drawing = #"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24" \#(paint)>\#(glyph.shapes)</svg>"#
        let image = NSImage(data: Data(drawing.utf8)) ?? NSImage()
        image.isTemplate = true
        made[key] = image
        return image
    }
}

/// Os logos que um agente salvou na pasta de um pipeline: o app só os conhece pelo serviço. Cada um é pedido uma vez.
@MainActor @Observable
final class PipelineLogos {
    /// Devolve o SVG já conferido. Os testes trocam por arquivos.
    @ObservationIgnored var load: @Sendable (String) async -> Data? = { _ in nil }
    private var images: [String: NSImage] = [:]
    /// Pedidos que voltaram sem desenho: só estes viram o neutro. Um que ainda está vindo deixa o lugar vazio, para não piscar o ícone errado.
    private(set) var missing: Set<String> = []
    @ObservationIgnored private var asked: Set<String> = []

    func image(_ id: String) -> NSImage? {
        if let image = images[id] { return image }
        if asked.insert(id).inserted {
            Task { [weak self, load] in
                if let image = await load(id).flatMap(NSImage.init(data:)) { self?.images[id] = image } else { self?.missing.insert(id) }
            }
        }
        return nil
    }

    /// Outro serviço, ou o mesmo de volta: o que faltou é pedido de novo quando alguém desenhar.
    func askAgain() {
        asked = Set(images.keys)
        if !missing.isEmpty { missing = [] }
    }
}

extension EnvironmentValues {
    @Entry var pipelineLogos: PipelineLogos?
}

/// O desenho de uma coisa: logo oficial, ícone nosso ou letras.
struct PipelineMark: View {
    let mark: DocMark
    let size: CGFloat
    var weight: CGFloat = 1.6
    @Environment(\.pipelineLogos) private var logos

    init(_ mark: DocMark, size: CGFloat) {
        self.mark = mark
        self.size = size
    }

    var body: some View {
        switch mark {
        case .icon(let icon): PipelineIcon(icon, size: size)
        case .letters(let letters):
            Text(verbatim: letters).pipelineFont(PipelineFont(size: size / 2, line: size, weight: 600)).lineLimit(1).fixedSize()
                .frame(width: size, height: size).background(DS.Color.pipelineSegment, in: RoundedRectangle(cornerRadius: size / 4, style: .circular))
                .foregroundStyle(DS.Color.textPrimary)
        case .logo(let id):
            if id.hasPrefix("@"), let logos, !logos.missing.contains(id) {
                Group {
                    if let image = logos.image(id) { Image(nsImage: image).renderingMode(.original).resizable().interpolation(.high).aspectRatio(contentMode: .fit) } else { Color.clear }
                }
                .frame(width: size, height: size)
            } else {
                DSAppLogo(id, size: size)
            }
        }
    }
}

/// A marca no quadrado cinza de 30. O quadrado colorido da AWS já é a peça inteira quando `whole`.
struct PipelineBadge: View {
    let mark: DocMark
    var k: CGFloat = 1
    var whole = false

    private typealias M = PipelineBoxMetrics
    private static let round: Set<String> = ["python", "claude", "slack", "wise", "chromium"]

    var body: some View {
        if whole, case .logo(let id) = mark, id.hasPrefix("aws_") {
            PipelineMark(mark, size: M.badge * k)
        } else {
            PipelineMark(mark, size: inner * k).foregroundStyle(DS.Color.pipelineSoft).frame(width: M.badge * k, height: M.badge * k)
                .background(DS.Color.sidebarSelected, in: RoundedRectangle(cornerRadius: M.badgeRadius * k, style: .circular))
        }
    }

    private var inner: CGFloat {
        switch mark {
        case .icon: M.badgeIcon
        case .logo(let id) where Self.round.contains(id): M.badgeRoundLogo
        default: M.badgeLogo
        }
    }
}

struct PipelineMarks: View {
    let marks: [DocMark]
    var more = 0
    var size: CGFloat = PipelineBoxMetrics.markLine
    var k: CGFloat = 1

    var body: some View {
        HStack(spacing: PipelineBoxMetrics.markGap * k) {
            ForEach(Array(marks.enumerated()), id: \.offset) { PipelineMark($0.element, size: size * k) }
            if more > 0 { PipelineLine("+\(more)", .small, k: k).fixedSize() }
        }
        .foregroundStyle(DS.Color.pipelineSoft)
    }
}
