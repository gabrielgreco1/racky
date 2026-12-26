import RackyCore
import Foundation
import Observation

/// Qual documento está no painel. O fluxo manda sempre o de agora; daqui sai o que a pessoa vê: a linha, o arquivo e a corrida que ela escolheu, as
/// páginas que ela já abriu, e o conserto ou o plano que ela está lendo, que só sai da tela quando ela pede.
@MainActor @Observable
final class PipelinePanel {
    struct Place: Hashable {
        var view: String
        var node: String
        var tab: String
    }

    /// O que está na tela.
    private(set) var doc: PanelDoc?
    /// O de antes, parado, enquanto o novo não chega.
    private(set) var was: PanelDoc?
    private(set) var place: Place?
    /// A linha que a pessoa clicou; a origem na tela ainda pode ser a de outra.
    private(set) var row: String?
    /// Passou meio segundo sem documento.
    private(set) var isLate = false
    private(set) var problem: PipelineProblem?
    private(set) var isPaging = false
    /// Sobe a cada documento de outro lugar: a lista volta para a ponta dela.
    private(set) var turn = 0

    @ObservationIgnored var load: (Place, PipelineClient.PanelQuery) async throws -> PanelDoc = { _, _ in throw PipelineProblem(.stopped) }
    /// A pessoa saiu da ponta em que as linhas novas entram. Quem diz é a lista na tela.
    @ObservationIgnored var isReading = false

    @ObservationIgnored private var query = PipelineClient.PanelQuery()
    /// O conserto ou o plano da tela, no nome que o serviço dá.
    @ObservationIgnored private var shown: String?
    /// A pessoa abriu linhas mais velhas.
    @ObservationIgnored private var isOlder = false
    /// Até quando o próximo documento entra sem perguntar: foi a pessoa que mandou trocar.
    @ObservationIgnored private var free: ContinuousClock.Instant?
    @ObservationIgnored private var nextFile: String?
    @ObservationIgnored private var latest: PanelDoc?
    @ObservationIgnored private var known: [(place: Place, doc: PanelDoc)] = []
    @ObservationIgnored private var waiting: Task<Void, Never>?
    /// Um pedido por vez. O que muda no meio pede de novo quando ele acaba, e resposta de outra tela não entra.
    @ObservationIgnored private var asking = 0
    @ObservationIgnored private var isAsking = false
    @ObservationIgnored private var asksAgain = false

    /// Avisos guardados enquanto a pessoa lê os de baixo, e telas que abrem na hora quando ela volta.
    private static let mostRows = 200, mostKnown = 12
    private static let patience = Duration.milliseconds(500), freedom = Duration.seconds(60)

    isolated deinit { waiting?.cancel() }

    /// O que desenhar: o de agora, ou o de antes até o novo chegar ou demorar.
    var drawn: PanelDoc? { doc ?? (isLate || problem != nil ? nil : was) }
    /// As abas da mesma caixa ficam: quem se cansou de esperar uma clica em outra.
    var tabs: PanelDoc? { drawn ?? (was?.node == place?.node ? was : nil) }
    /// O que está na tela é de antes: não se clica nele.
    var isStill: Bool { doc == nil }

    /// A aba marcada em `doc`: a que o serviço diz, ou a que a pessoa acabou de clicar. "held:i-9" de um incidente que já acabou é a "held" que ficou.
    func tab(of doc: PanelDoc) -> String {
        guard isStill, let asked = place?.tab else { return doc.tab }
        return [asked, String(asked.prefix { $0 != ":" })].first { id in doc.tabs.contains { $0.id == id } } ?? asked
    }

    // MARK: Para onde a pessoa foi

    func watch(_ next: Place?, run: Int?) {
        guard next == place else { return open(next, run: run) }
        guard next != nil, run != query.run else { return }
        query.run = run
        query.row = nil
        isOlder = false
        ask()
    }

    private func open(_ next: Place?, run: Int?) {
        waiting?.cancel()
        asking += 1
        (isAsking, asksAgain, isOlder, isReading) = (false, false, false, false)
        query = .init(file: nextFile, run: run)
        nextFile = nil
        shown = nil
        latest = nil
        let near = next?.view == place?.view, before = near ? doc ?? was : nil
        place = next
        was = before
        doc = nil
        row = nil
        problem = nil
        if isLate { isLate = false }
        if isPaging { isPaging = false }
        guard let next else { return }
        // Um conserto guardado de antes pode já ser outro: esse espera o serviço. O resto abre na hora com o que já se sabe.
        if !wants, let kept = known.first(where: { $0.place == next })?.doc, !kept.body.isReviewed { put(kept) }
        if doc == nil {
            waiting = Task { [weak self] in
                try? await Task.sleep(for: Self.patience)
                guard !Task.isCancelled, let self, doc == nil else { return }
                isLate = true
            }
        }
        if wants { ask() }
    }

    private var wants: Bool { query != .init() }

    // MARK: O que chega

    func heard(_ at: Place, _ fresh: PanelDoc) {
        guard at == place else { return }
        latest = fresh
        let isOther = doc.map { $0.body.isReviewed && $0.body.hash != fresh.body.hash } ?? false
        query.shown = isOther && !isFree ? shown : nil
        if wants { ask() } else { put(fresh) }
    }

    func refused(_ at: Place, _ why: PipelineProblem) {
        guard at == place, doc == nil else { return }
        problem = why
    }

    func gone(_ at: Place) {
        guard at == place else { return }
        doc = nil
        was = nil
        problem = PipelineProblem(.refused(status: 404), text: String(localized: "This is not in the pipeline any more.", bundle: .module))
    }

    /// O que está na tela vai ser trocado pela própria pessoa: o próximo entra sem perguntar.
    func expect(_ yes: Bool = true) { free = yes ? .now + Self.freedom : nil }

    private var isFree: Bool { free.map { $0 > .now } ?? false }

    /// "Show it": troca pelo de agora.
    func renew() {
        query.shown = nil
        guard let doc, let latest, doc.body.isReviewed, doc.body.hash != latest.body.hash else { return }
        expect()
        put(latest)
    }

    private func put(_ given: PanelDoc) {
        let before = doc
        var fresh = given
        let hash = fresh.body.hash, isOther = before.map { $0.body.isReviewed && $0.body.hash != hash } ?? false
        // O serviço deixa o antigo na tela enquanto ele vale. Se mandou outro para aprovar sem a pessoa pedir, o antigo fica, sem botão.
        if let before, isOther, !isFree, before.isApprovable || before.newer != nil, fresh.isApprovable {
            doc = before.replaced(by: fresh)
            return
        }
        if isOther { free = nil }
        shown = fresh.reviewed ?? (hash != nil && before?.body.hash == hash ? shown : nil)
        if let before {
            // Algum dos segurados já foi mandado: os de baixo podem não estar mais lá.
            if isOlder, case .held(let was) = before.body, case .held(let now) = fresh.body, now.rows.map(\.id) != was.rows.prefix(now.rows.count).map(\.id) { isOlder = false }
            fresh.body.keep(before.body, older: isOlder, reading: isReading, most: Self.mostRows)
        } else {
            isOlder = false
        }
        waiting?.cancel()
        if before == nil { turn += 1 }
        doc = fresh
        was = nil
        problem = nil
        if isLate { isLate = false }
        if case .data(let rows) = fresh.body { row = rows.selected }
        remember(given)
    }

    /// Só o que o fluxo manda, sem linha nem arquivo escolhido: é com isto que a tela reabre.
    private func remember(_ doc: PanelDoc) {
        guard let place, !wants else { return }
        known.removeAll { $0.place == place }
        known.append((place, doc))
        if known.count > Self.mostKnown { known.removeFirst() }
    }

    // MARK: O que a pessoa escolhe

    func choose(row key: String) {
        row = key
        query.row = key
        ask()
    }

    func choose(file path: String) {
        query.file = path
        ask()
    }

    /// A aba Code abre já neste arquivo.
    func open(with path: String) { nextFile = path }

    private func ask() {
        guard !isAsking else { asksAgain = true; return }
        guard let place else { return }
        isAsking = true
        let mine = asking
        Task {
            repeat {
                asksAgain = false
                do {
                    let fresh = try await load(place, query)
                    if mine == asking, !asksAgain { put(fresh) }
                } catch let why as PipelineProblem {
                    if mine == asking { refused(place, why) }
                } catch {}
            } while mine == asking && asksAgain
            if mine == asking { isAsking = false }
        }
    }

    /// Linhas mais velhas, sem mexer nas que já estão aqui.
    func more() async throws {
        guard let place, let after = doc?.body.more, !isPaging else { return }
        isPaging = true
        let mine = asking
        var asked = query
        asked.after = after
        defer { if mine == asking { isPaging = false } }
        let page = try await load(place, asked)
        guard mine == asking, var now = doc, now.body.add(page.body) else { return }
        isOlder = true
        doc = now
    }
}

extension PanelDoc {
    /// Há um botão que aprova isto.
    var isApprovable: Bool { actions.contains { PipelinesController.approvals.contains($0.id) } }

    /// O nome do conserto ou do plano que está na tela.
    var reviewed: String? { actions.lazy.compactMap { $0.args["fix"]?.text ?? $0.args["plan"]?.text }.first }

    fileprivate func replaced(by fresh: PanelDoc) -> PanelDoc {
        var mine = self
        mine.actions = []
        if mine.newer == nil {
            let text = if case .fix = body { String(localized: "The fix changed", bundle: .module) } else { String(localized: "The plan changed", bundle: .module) }
            mine.newer = DocOffer(text: text, action: DocAction(id: "ui.select", label: String(localized: "Show it", bundle: .module), args: ["node": .text(fresh.node), "tab": .text(fresh.tab)]))
        }
        return mine
    }
}

extension PanelDoc.Body {
    /// O `hash` do que a pessoa aprova.
    var hash: String? {
        switch self {
        case .fix(let fix): fix.hash
        case .plan(let plan): plan.hash
        default: nil
        }
    }

    /// Espera um sim: nunca troca embaixo da pessoa.
    var isReviewed: Bool { hash != nil }

    var more: String? {
        switch self {
        case .live(let live): live.more
        case .data(let rows): rows.table.more
        case .held(let held): held.more
        case .logs(let logs): logs.more
        default: nil
        }
    }

    /// Uma página mais velha entra embaixo (no log, em cima). `false` = é de outro corpo.
    fileprivate mutating func add(_ page: Self) -> Bool {
        switch (self, page) {
        case (.live(var mine), .live(let old)):
            mine.rows = Self.join(mine.rows, old.rows, key: \.id)
            mine.more = old.more
            self = .live(mine)
        case (.data(var mine), .data(let old)):
            mine.table.rows = Self.join(mine.table.rows, old.table.rows, key: \.key)
            mine.table.more = old.table.more
            self = .data(mine)
        case (.held(var mine), .held(let old)):
            mine.rows = Self.join(mine.rows, old.rows, key: \.id)
            mine.more = old.more
            self = .held(mine)
        case (.logs(var mine), .logs(let old)):
            mine.lines = Self.above(mine.lines, old.lines)
            mine.more = old.more
            self = .logs(mine)
        default: return false
        }
        return true
    }

    /// O documento novo traz só as últimas linhas: as mais velhas que a pessoa abriu, ou que está lendo, continuam.
    fileprivate mutating func keep(_ before: Self, older: Bool, reading: Bool, most: Int) {
        switch (self, before) {
        case (.live(var now), .live(let was)) where older || reading:
            let rows = Self.join(now.rows, was.rows, key: \.id)
            now.rows = older ? rows : Array(rows.prefix(most))
            if older { now.more = was.more }
            self = .live(now)
        case (.data(var now), .data(let was)) where older:
            now.table.rows = Self.join(now.table.rows, was.table.rows, key: \.key)
            now.table.more = was.table.more
            self = .data(now)
        case (.held(var now), .held(let was)) where older:
            now.rows = Self.join(now.rows, was.rows, key: \.id)
            now.more = was.more
            self = .held(now)
        case (.logs(var now), .logs(let was)) where older || reading:
            now.lines = Self.above(now.lines, was.lines)
            if older { now.more = was.more }
            self = .logs(now)
        default: break
        }
    }

    private static func join<Row>(_ first: [Row], _ rest: [Row], key: (Row) -> String) -> [Row] {
        let known = Set(first.map(key))
        return first + rest.filter { !known.contains(key($0)) }
    }

    /// Linha de log não tem nome: a mesma hora com o mesmo texto é a mesma linha, contadas as repetidas.
    private static func above(_ lines: [PanelDoc.Logs.Line], _ older: [PanelDoc.Logs.Line]) -> [PanelDoc.Logs.Line] {
        var left: [String: Int] = [:]
        for line in lines { left["\(line.at) \(line.text)", default: 0] += 1 }
        return older.filter { line in
            let name = "\(line.at) \(line.text)", count = left[name] ?? 0
            if count > 0 { left[name] = count - 1 }
            return count == 0
        } + lines
    }
}
