import RackyCore
import CoreGraphics
import Foundation
import Observation

/// Uma caixa do desenho. Cada vista olha só para a dela: um documento novo redesenha a caixa que mudou, e mais nenhuma.
@MainActor @Observable
final class PipelineBox: Identifiable {
    let id: String
    fileprivate(set) var node: PipelineDoc.Node
    /// Onde a caixa está agora, no tamanho do documento: na mão da pessoa, onde ela soltou, ou no lugar do documento.
    fileprivate(set) var origin: CGPoint
    fileprivate(set) var isSelected = false
    fileprivate(set) var isHeld = false
    /// Um evento passou por aqui: a vista acende uma vez a cada número novo.
    fileprivate(set) var lit = 0
    /// Como ela estava num instante da construção, enquanto a pessoa assiste.
    fileprivate(set) var past: BuildDoc.Look?

    fileprivate init(_ node: PipelineDoc.Node) {
        id = node.id
        self.node = node
        origin = node.frame.origin
    }

    var frame: CGRect { CGRect(origin: origin, size: node.frame.size) }

    /// A caixa como se desenha.
    var face: PipelineDoc.Node {
        guard let past else { return node }
        var face = node
        (face.state, face.progress, face.by) = (past.state, past.progress, past.by)
        return face
    }
}

/// O desenho de um pipeline numa vista: caixas, fios, escolha, zoom e o que está na mão da pessoa.
@MainActor @Observable
final class PipelineCanvas {
    typealias Doc = PipelineDoc.Canvas

    /// O que não é caixa nem fio.
    struct Stage: Equatable {
        var kind: Doc.Kind
        var size: CGSize
        var fit: ClosedRange<Double>
        var dots: Bool
        var titles: [Doc.Title]
        var lanes: [Doc.Lane]
    }

    struct Hand: Equatable {
        var node: String
        var lane: String?
    }

    /// A caixa fica onde a pessoa soltou até o documento dizer onde é.
    private struct Dropped {
        var was: CGPoint
        var confirmed = false
    }

    private(set) var stage: Stage
    private(set) var boxes: [PipelineBox]
    private(set) var wires: [PipelineDoc.Wire]
    /// Os fios de quem a pessoa tirou do lugar: o caminho do documento é o do lugar antigo.
    private(set) var away: Set<String> = []
    private(set) var hand: Hand?
    /// Onde as setas estão. Diferente da escolha: andar com as setas não troca o painel.
    private(set) var cursor: String?
    private(set) var selected: String?
    /// A pessoa está andando com o teclado.
    var showsCursor = false
    /// O tamanho da área, em pontos da tela.
    private(set) var room = CGSize.zero
    private(set) var scale: CGFloat = 1 {
        didSet { sharpen() }
    }
    /// A escala em que as letras estão desenhadas. Desenhar 40 caixas de novo não cabe num quadro: no meio de um gesto (ou de uma janela
    /// mudando de tamanho) tudo estica junto, e fica nítido quando ele para.
    private(set) var sharp: CGFloat = 1
    /// O zoom da pessoa; nil = o desenho inteiro cabe na área.
    private(set) var zoom: CGFloat?
    private(set) var scroll = CGPoint.zero

    @ObservationIgnored private(set) var doc: Doc
    @ObservationIgnored private var sharpening: Task<Void, Never>?
    /// A área na janela, para o gesto de rolar e o de aproximar.
    @ObservationIgnored var place = CGRect.zero
    /// Quem desenha o que se move, enquanto o canvas está na tela.
    @ObservationIgnored weak var motion: PipelineMotionView?
    @ObservationIgnored private var dropped: [String: Dropped] = [:]

    static let zoomRange: ClosedRange<CGFloat> = 0.3...3
    private static let zoomStep: CGFloat = 1.25
    /// Sem mudar de tamanho por este tempo, o gesto acabou.
    private static let stillness = Duration.milliseconds(120)
    /// Até aqui ninguém vê a diferença, e em 1 a letra fica mais nítida.
    private static let sameScale: CGFloat = 0.004

    init(_ doc: Doc) {
        self.doc = doc
        stage = Self.stage(doc)
        boxes = doc.nodes.map(PipelineBox.init)
        wires = doc.wires
    }

    private static func stage(_ doc: Doc) -> Stage {
        Stage(kind: doc.kind, size: doc.size, fit: doc.fit, dots: doc.dots, titles: doc.titles, lanes: doc.lanes)
    }

    // MARK: Documento novo

    func show(_ new: Doc) {
        doc = new
        for node in new.nodes {
            guard let mine = dropped[node.id] else { continue }
            if mine.confirmed || mine.was != node.frame.origin { dropped[node.id] = nil }
        }
        let known = Dictionary(uniqueKeysWithValues: boxes.map { ($0.id, $0) })
        for node in new.nodes {
            guard let box = known[node.id] else { continue }
            if box.node != node { box.node = node }
            if hand?.node != node.id, dropped[node.id] == nil, box.origin != node.frame.origin { box.origin = node.frame.origin }
        }
        if boxes.map(\.id) != new.nodes.map(\.id) {
            boxes = new.nodes.map { known[$0.id] ?? PipelineBox($0) }
            let ids = Set(new.nodes.map(\.id))
            dropped = dropped.filter { ids.contains($0.key) }
            if let hand, !ids.contains(hand.node) { self.hand = nil }
            if let cursor, !ids.contains(cursor) { self.cursor = nil }
            for box in boxes where box.isSelected != (box.id == selected) { box.isSelected = box.id == selected }
        }
        if wires != new.wires { wires = new.wires }
        updateAway()
        let stage = Self.stage(new)
        if self.stage != stage { self.stage = stage }
        fitAgain()
    }

    private func updateAway() {
        var ids = Set(dropped.keys)
        if let hand { ids.insert(hand.node) }
        if away != ids { away = ids }
    }

    func box(_ id: String?) -> PipelineBox? { id.flatMap { id in boxes.first { $0.id == id } } }

    /// Os caminhos de agora, na ordem dos fios. Lê a posição de cada caixa: quem desenha isto redesenha quando uma anda.
    var routes: [DocPath?] {
        let frames = Dictionary(uniqueKeysWithValues: boxes.map { ($0.id, $0.frame) })
        return wires.map { wire in
            guard wire.path != nil, let from = wire.from, let to = wire.to, away.contains(from) || away.contains(to),
                  let a = frames[from], let b = frames[to] else { return wire.route(frames) }
            let level: CGFloat = 24
            if let curve = wire.curve { return PipelineDoc.Wire.route(curve, from: a, to: b) }
            if abs(a.minY - b.minY) < level { return PipelineDoc.Wire.route(.side, from: a, to: b) }
            return a.minY < b.minY ? PipelineDoc.Wire.route(.down, from: a, to: b) : PipelineDoc.Wire.route(.down, from: b, to: a)  // para cima, sai do teto
        }
    }

    /// O que a construção mostra neste instante; nil = volta para o de verdade.
    func show(_ past: [String: BuildDoc.Look]?) {
        for box in boxes where box.past != past?[box.id] { box.past = past?[box.id] }
    }

    // MARK: Escolha e setas

    func select(_ id: String?) {
        guard selected != id else { return }
        box(selected)?.isSelected = false
        selected = id
        box(id)?.isSelected = true
        if id != nil { cursor = id }
    }

    func putCursor(_ id: String?) { if cursor != id { cursor = id } }

    /// Anda com uma seta. `false` = não há caixa daquele lado.
    @discardableResult func walk(_ direction: Doc.Direction) -> Bool {
        let moved = Dictionary(uniqueKeysWithValues: boxes.map { ($0.id, $0.origin) })
        guard let next = doc.neighbour(of: cursor ?? selected, toward: direction, moved: moved) else { return false }
        cursor = next
        reveal(next)
        return true
    }

    // MARK: Tamanho, zoom e rolagem

    func resize(_ room: CGSize) {
        guard self.room != room else { return }
        let isFirst = self.room == .zero
        self.room = room
        fitAgain()
        if isFirst { sharpenNow() }
    }

    private func sharpen() {
        sharpening?.cancel()
        sharpening = Task { [weak self] in
            try? await Task.sleep(for: Self.stillness)
            if !Task.isCancelled { self?.sharpenNow() }
        }
    }

    private func sharpenNow() {
        sharpening?.cancel()
        sharpening = nil
        if sharp != scale { sharp = scale }
    }

    /// Quanto o desenho encolhe ou cresce para caber inteiro.
    private var fitted: CGFloat {
        guard room.width > 0, room.height > 0 else { return 1 }
        let gap: CGSize = switch stage.kind {  // a folga em volta do desenho, medida nas imagens
        case .steps: CGSize(width: 8, height: 6)
        case .live: CGSize(width: 2, height: 2)
        case .where: CGSize(width: 0, height: 1)
        }
        let best = min(room.width / (stage.size.width + gap.width), room.height / (stage.size.height + gap.height))
        return min(stage.fit.upperBound, max(stage.fit.lowerBound, best))
    }

    private func fitAgain() {
        let best = zoom ?? fitted
        let next = zoom == nil && abs(best - 1) < Self.sameScale ? 1 : (best * 1000).rounded() / 1000
        if scale != next { scale = next }
        scrollTo(scroll)
    }

    /// O tamanho do desenho na tela. Faixas ocupam a largura toda da área.
    var drawn: CGSize {
        let width = stage.size.width * scale
        return CGSize(width: stage.kind == .where ? max(width, room.width) : width, height: stage.size.height * scale)
    }

    /// O canto do desenho na área: no meio quando sobra espaço, rolado quando não cabe.
    var origin: CGPoint {
        CGPoint(
            x: (max(0, (room.width - drawn.width.rounded(.down)) / 2) - scroll.x).rounded(),
            y: (max(0, (room.height - drawn.height.rounded(.down)) / 2) - scroll.y).rounded())
    }

    var isZoomed: Bool { zoom != nil }

    func fitWhole() {
        zoom = nil
        scroll = .zero
        fitAgain()
    }

    /// `true` = rolou de verdade; `false` devolve o gesto a quem está por fora.
    @discardableResult func scroll(by delta: CGSize) -> Bool {
        scrollTo(CGPoint(x: scroll.x - delta.width, y: scroll.y - delta.height))
    }

    @discardableResult private func scrollTo(_ point: CGPoint) -> Bool {
        let next = CGPoint(
            x: min(max(0, point.x), max(0, drawn.width - room.width)), y: min(max(0, point.y), max(0, drawn.height - room.height)))
        guard next != scroll else { return false }
        scroll = next
        return true
    }

    func zoomStep(_ up: Bool) {
        zoom(by: up ? Self.zoomStep : 1 / Self.zoomStep, around: CGPoint(x: room.width / 2, y: room.height / 2))
    }

    /// O ponto do desenho embaixo do mouse fica no lugar.
    func zoom(by factor: CGFloat, around point: CGPoint) {
        let next = min(Self.zoomRange.upperBound, max(Self.zoomRange.lowerBound, scale * factor))
        guard next != scale else { return }
        let still = CGPoint(x: (point.x - origin.x) / scale, y: (point.y - origin.y) / scale)
        zoom = next
        scale = next
        scroll = .zero
        let base = origin
        scrollTo(CGPoint(x: base.x + still.x * next - point.x, y: base.y + still.y * next - point.y))
    }

    private func reveal(_ id: String) {
        guard let box = box(id) else { return }
        let gap: CGFloat = 12
        let frame = CGRect(
            x: origin.x + box.origin.x * scale, y: origin.y + box.origin.y * scale,
            width: box.node.frame.width * scale, height: box.node.frame.height * scale).insetBy(dx: -gap, dy: -gap)
        let right = max(0, frame.maxX - room.width), left = min(0, frame.minX), down = max(0, frame.maxY - room.height), up = min(0, frame.minY)
        scrollTo(CGPoint(x: scroll.x + (left < 0 ? left : right), y: scroll.y + (up < 0 ? up : down)))
    }

    // MARK: Arrastar

    /// O gesto começou ou andou. `offset` em pontos da tela desde o começo; `start` é onde a caixa estava.
    func drag(_ id: String, from start: CGPoint, by offset: CGSize) {
        guard let box = box(id), box.node.drag else { return }
        if hand?.node != id { box.isHeld = true }
        let size = box.node.frame.size, width = drawn.width / scale
        // Dentro do desenho; em `where`, depois da coluna dos nomes das faixas.
        let area = stage.kind == .where
            ? CGRect(x: 142, y: 4, width: width - size.width - 148, height: stage.size.height - size.height - 8)
            : CGRect(x: 0, y: 0, width: stage.size.width - size.width, height: stage.size.height - size.height)
        let x = min(max(area.minX, start.x + offset.width / scale), max(area.minX, area.maxX))
        let y = min(max(area.minY, start.y + offset.height / scale), max(area.minY, area.maxY))
        box.origin = CGPoint(x: x.rounded(), y: y.rounded())
        let next = Hand(node: id, lane: lane(at: box.frame.midY)?.id)
        if hand != next { hand = next }
        updateAway()
    }

    enum Drop: Equatable {
        case moved(node: String, to: CGPoint)
        case placed(node: String, lane: String)
    }

    /// Soltou. Em `where`, fora de uma faixa que aceita, ou na mesma, a caixa volta para o lugar e não há nada a mandar.
    func drop() -> Drop? {
        guard let hand, let box = box(hand.node) else { return nil }
        let was = box.node.frame.origin
        self.hand = nil
        box.isHeld = false
        defer { updateAway() }
        guard stage.kind == .where else {
            guard box.origin != was else { return nil }
            dropped[box.id] = Dropped(was: was)
            return .moved(node: box.id, to: box.origin)
        }
        guard let lane = lane(at: box.frame.midY), let drop = lane.drop, lane.id != self.lane(at: box.node.frame.midY)?.id else {
            goHome(box)
            return nil
        }
        box.origin = CGPoint(x: was.x, y: lane.y + (lane.height - box.node.frame.height) / 2)
        dropped[box.id] = Dropped(was: was)
        return .placed(node: box.id, lane: drop)
    }

    /// Desistiu no meio: a caixa volta.
    func letGo() {
        guard let hand else { return }
        self.hand = nil
        box(hand.node).map { $0.isHeld = false; goHome($0) }
        updateAway()
    }

    /// Mesma coisa sem o mouse: a automação e o teclado dizem o lugar direto.
    func put(_ id: String, at point: CGPoint) -> Bool {
        guard let box = box(id), box.node.drag else { return false }
        dropped[id] = Dropped(was: box.node.frame.origin)
        box.origin = point
        updateAway()
        return true
    }

    /// O serviço respondeu. Recusado, a caixa volta para o lugar do documento.
    func settle(_ id: String, accepted: Bool) {
        guard var mine = dropped[id], let box = box(id) else { return }
        if accepted {
            mine.confirmed = true
            dropped[id] = mine
            if box.node.frame.origin != mine.was { dropped[id] = nil; goHome(box) }
        } else {
            goHome(box)
        }
        updateAway()
    }

    private func goHome(_ box: PipelineBox) {
        dropped[box.id] = nil
        box.origin = box.node.frame.origin
    }

    private func lane(at y: CGFloat) -> Doc.Lane? { stage.lanes.first { $0.drop != nil && y >= $0.y && y < $0.y + $0.height } }

    // MARK: Eventos ao vivo

    func light(_ id: String) { box(id)?.lit += 1 }

    /// O fio de um app acaba encostado na caixa do serviço dele.
    func service(touching point: CGPoint) -> PipelineDoc.Node? {
        let near: CGFloat = 6
        return doc.nodes.first { $0.shape == .service && $0.frame.insetBy(dx: -near, dy: 0).contains(point) }
    }
}
