import Foundation
import RackyCore
import RackyProtocol
import RackyStore
import Testing

@testable import RackyUI

/// A página de um dataset grande: não relê o banco quando nada mudou, pagina a partir da última linha na tela, diz quando os
/// números saem de uma amostra e mantém as linhas quando uma busca é cortada no prazo.
@MainActor
@Suite(.serialized, .offscreenAppKit) struct DatasetScaleUITests {
    private func open(_ f: DatasetsFixture, rows: Int) async throws -> DatasetViewModel {
        _ = try await f.service.define(
            session: DatasetsFixture.session, name: "big", columns: [DatasetColumn(name: "n", type: .integer), DatasetColumn(name: "city")], key: ["n"])
        try await append(f, 0..<rows)
        let id = try #require(try await f.store.dataset(sessionID: DatasetsFixture.session, name: "big")).id
        _ = try await f.registry.perform(.datasetOpen, .select(id))
        return try #require(f.controller.models[id])
    }

    private func append(_ f: DatasetsFixture, _ range: Range<Int>, city: String = "Austin") async throws {
        for start in stride(from: range.lowerBound, to: range.upperBound, by: 500) {
            let rows: [[String: JSON]] = (start..<min(start + 500, range.upperBound)).map { ["n": .int($0), "city": .string(city)] }
            _ = try await f.service.append(session: DatasetsFixture.session, name: "big", rows: rows, provenance: .none)
        }
    }

    /// Com a sessão rodando, a tela pede atualização a cada segundo. Sem gravação nova não há leitura; uma gravação traz uma; e,
    /// com a coleta parada há tempo, nem a hora passando faz reler.
    @Test func nothingIsReadAgainUntilSomethingChanges() async throws {
        let f = try await DatasetsFixture.make(seed: false); defer { f.remove() }
        let m = try await open(f, rows: 120)
        f.controller.isRunning = { _ in true }
        f.controller.noteVisible(m.id, true)
        let loads = m.loadCount
        for tick in 2...9 { await f.controller.refreshVisible(tick: tick) }
        #expect(m.loadCount == loads, "eight ticks with nothing new read the dataset \(m.loadCount - loads) times")

        try await append(f, 120..<125)
        await f.controller.refreshVisible(tick: 11)
        #expect(m.loadCount == loads + 1 && m.snapshot?.rows.first?.cells.first == "124" && m.snapshot?.stats.rows == 125)
        await f.controller.refreshVisible(tick: 12)
        #expect(m.loadCount == loads + 1)

        // Só a hora andou: a coleta é recente, então o gráfico e o "+N in 5 min" são relidos, mas de 10 em 10 s.
        f.controller.now = { DatasetsFixture.t0.addingTimeInterval(196) }
        await f.controller.refreshVisible(tick: 13)
        #expect(m.loadCount == loads + 1)
        f.controller.now = { DatasetsFixture.t0.addingTimeInterval(203) }
        await f.controller.refreshVisible(tick: 14)
        #expect(m.loadCount == loads + 2)
        // Coleta parada há mais de 10 minutos e período "All time": nada na tela depende da hora.
        f.controller.now = { DatasetsFixture.t0.addingTimeInterval(5_000) }
        await f.controller.refreshVisible(tick: 15)
        #expect(m.loadCount == loads + 3, "the first read after the collection went idle settles the chart")
        f.controller.now = { DatasetsFixture.t0.addingTimeInterval(9_000) }
        for tick in 16...22 { await f.controller.refreshVisible(tick: tick) }
        #expect(m.loadCount == loads + 3)
        // Mudar o pedido (um filtro) sempre lê.
        _ = try await f.registry.perform(.datasetSearch, .set("city:Austin"))
        #expect(m.loadCount == loads + 4 && m.snapshot?.matching == 125)
    }

    /// Next começa depois da última linha na tela: linhas que chegam enquanto o usuário está na página 2 não a empurram, e a
    /// página 1 continua sendo a das mais novas.
    @Test func theNextPageStartsAfterTheLastRowOnScreen() async throws {
        let f = try await DatasetsFixture.make(seed: false); defer { f.remove() }
        let m = try await open(f, rows: 120)
        #expect(m.snapshot?.rows.first?.cells.first == "119" && m.snapshot?.hasMore == true && m.pageCount == 3)
        _ = try await f.registry.perform(.datasetPage, .select("next"))
        #expect(m.page == 1 && m.snapshot?.rows.map { $0.cells[0] } == (20...69).reversed().map(String.init))
        try await append(f, 120..<150)
        await f.controller.reloadPage()
        #expect(m.snapshot?.rows.first?.cells.first == "69", "the 30 new rows must not push page 2 down")
        _ = try await f.registry.perform(.datasetLoadMore, .press)
        #expect(m.page == 2 && m.snapshot?.rows.map { $0.cells[0] } == (0...19).reversed().map(String.init) && m.snapshot?.hasMore == false)
        _ = try await f.registry.perform(.datasetPage, .select("prev"))
        #expect(m.page == 1 && m.snapshot?.rows.first?.cells.first == "69")
        _ = try await f.registry.perform(.datasetPage, .select("prev"))
        #expect(m.page == 0 && m.snapshot?.rows.first?.cells.first == "149", "page 1 is always the newest rows")
        _ = try await f.registry.perform(.datasetPage, .select("next"))
        #expect(m.snapshot?.rows.first?.cells.first == "99")
        _ = try await f.registry.perform(.datasetPage, .select("first"))
        #expect(m.page == 0 && m.snapshot?.rows.first?.cells.first == "149")
    }

    /// Um dataset maior que a amostra: os números que exigem ler cada linha saem das mais novas e a página diz isso; o total de
    /// linhas continua o do dataset inteiro.
    @Test func aBigDatasetSaysItsNumbersComeFromTheNewestRows() async throws {
        let f = try await DatasetsFixture.make(seed: false); defer { f.remove() }
        let m = try await open(f, rows: 200)
        let small = try #require(m.snapshot)
        #expect(small.stats.sampledRows == nil && DatasetNotes.notes(small).isEmpty)
        m.sampleRows = 100
        try await append(f, 200..<300, city: "Lisbon")
        await f.controller.reloadPage()
        let snapshot = try #require(m.snapshot)
        #expect(snapshot.stats.sampledRows == 100 && snapshot.stats.rows == 300 && snapshot.matching == 300 && snapshot.summary.rowCount == 300)
        #expect(snapshot.profiles["city"]?.topValues.map(\.value) == ["Lisbon"], "the column values are those of the newest 100 rows")
        #expect(DatasetNotes.notes(snapshot) == ["facets, column values and fill are based on the newest 100 rows"])
    }

    /// Uma busca que lê linha por linha e passa do prazo é interrompida: as linhas de antes ficam na tela, com o aviso, e a
    /// busca seguinte que termina limpa o aviso.
    @Test func aSearchCutAtTheDeadlineKeepsTheRowsAndSaysSo() async throws {
        let f = try await DatasetsFixture.make(seed: false); defer { f.remove() }
        let m = try await open(f, rows: 4_000)
        let before = try #require(m.snapshot?.rows.map(\.row.rowKey))
        await f.store.setDatasetReadDeadline(0.000_001)
        _ = try await f.registry.perform(.datasetSearch, .set("nothing-matches-this"))
        let cut = try #require(m.snapshot)
        #expect(cut.timedOut && cut.rows.map(\.row.rowKey) == before, "the rows on screen stay")
        #expect(DatasetNotes.notes(cut).last == "this search took more than 5 seconds and was stopped, so the rows are from before it")
        await f.store.setDatasetReadDeadline(5)
        await f.controller.reloadPage()
        #expect(m.snapshot?.timedOut == false && m.snapshot?.rows.isEmpty == true && m.snapshot?.matching == 0)
    }
}
