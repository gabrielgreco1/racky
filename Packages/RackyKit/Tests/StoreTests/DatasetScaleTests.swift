import Foundation
import GRDB
import RackyProtocol
import Testing

@testable import RackyStore

/// Datasets grandes: página pela posição (sem pular linhas), contagens que acompanham cada gravação, prazo nas leituras e números
/// do topo tirados de uma amostra que se declara.
@Suite struct DatasetScaleTests {
    private static let columns = [DatasetColumn(name: "name", required: true), DatasetColumn(name: "city")]

    private func seeded(_ home: TempHome) async throws -> (RackyStore, Dataset) {
        let store = try await home.openStore()
        let session = Session(kind: .clean, folderPath: "/tmp/ds", title: "ds")
        try await store.save(session)
        let dataset = Dataset(id: "01SCALE", sessionID: session.id, name: "listings", columns: Self.columns, key: ["name"], createdAt: Fixture.t0)
        try await store.createDataset(dataset)
        return (store, dataset)
    }

    private func input(_ n: Int, valid: Bool = true, computer: String? = "c1", city: String = "Austin") -> DatasetRowInput {
        DatasetRowInput(
            rowKey: "k\(n)", data: #"{"name":"Listing \#(n)","city":"\#(city)"}"#, valid: valid, error: valid ? nil : "bad", computer: computer,
            requestID: "r\(n / 10)", sourceURL: "https://site\(n % 3).example.com/\(n)", trust: .none, errorKind: valid ? nil : "city missing")
    }

    /// 230 linhas em lotes: várias no mesmo milissegundo (empate em `first_seen`) e um lote gravado com a hora de antes.
    private func fill(_ store: RackyStore, _ id: String) async throws {
        for batch in 0..<23 {
            let rows = (0..<10).map { input(batch * 10 + $0, valid: (batch * 10 + $0) % 7 != 0, computer: "c\(batch % 3)") }
            let at = Fixture.t0.addingTimeInterval(batch == 11 ? 0.5 : Double(batch / 4))
            _ = try await store.upsertDatasetRows(datasetID: id, rows: rows, at: at)
        }
    }

    /// Andar pela posição devolve exatamente as linhas, na ordem, que pular linhas devolve; nas duas direções e com filtro.
    @Test func aPageByPositionReadsTheSameRowsAsSkipping() async throws {
        let home = try TempHome(); defer { home.remove() }
        let (store, dataset) = try await seeded(home)
        try await fill(store, dataset.id)
        let invalid = DatasetQuery(excluded: [.status: ["valid"]])
        for (query, newestFirst) in [(DatasetQuery.all, true), (.all, false), (invalid, true)] {
            var walked: [String] = []
            var cursor: DatasetRowCursor?
            var pages = 0
            while true {
                let page = try await store.datasetRowPage(datasetID: dataset.id, query: query, limit: 50, after: cursor, newestFirst: newestFirst)
                walked += page.rows.map(\.rowKey)
                pages += 1
                guard page.hasMore, let last = page.last else { break }
                cursor = last
            }
            let reference = newestFirst
                ? try await store.datasetRows(datasetID: dataset.id, query: query, limit: 1000, offset: 0).map(\.rowKey)
                : try await store.datasetRows(datasetID: dataset.id, limit: 1000, offset: 0).map(\.rowKey)
            #expect(walked == reference && Set(walked).count == walked.count, "newestFirst=\(newestFirst): \(walked.count) of \(reference.count)")
            #expect(pages == (query == .all ? 5 : 1))
        }
        // A ordem é a de chegada: o lote gravado com hora anterior fica onde a hora dele manda, e os empates seguem o rowid.
        let oldest = try await store.datasetRows(datasetID: dataset.id, limit: 50, offset: 0).map(\.rowKey)
        let expected: [String] = (0..<40).map { "k\($0)" } + (110..<120).map { "k\($0)" }
        #expect(oldest == expected, "\(oldest)")
        try await store.close()
    }

    /// Linhas que chegam enquanto o usuário está na página 2 não a empurram: ela continua logo depois da última linha da página 1.
    @Test func newRowsDoNotShiftAPageReadByPosition() async throws {
        let home = try TempHome(); defer { home.remove() }
        let (store, dataset) = try await seeded(home)
        try await fill(store, dataset.id)
        let first = try await store.datasetRowPage(datasetID: dataset.id, limit: 50)
        let second = try await store.datasetRowPage(datasetID: dataset.id, limit: 50, after: first.last)
        _ = try await store.upsertDatasetRows(datasetID: dataset.id, rows: (1000..<1030).map { input($0) }, at: Fixture.t0.addingTimeInterval(60))
        let again = try await store.datasetRowPage(datasetID: dataset.id, limit: 50, after: first.last)
        #expect(again == second && second.rows.count == 50)
        let skipped = try await store.datasetRows(datasetID: dataset.id, query: .all, limit: 50, offset: 50)
        #expect(skipped.map(\.rowKey) != second.rows.map(\.rowKey), "skipping rows drifts by the 30 that arrived")
        try await store.close()
    }

    private func recount(_ store: RackyStore, _ id: String) async throws -> [Int] {
        try await store.read { db in
            let row = try Row.fetchOne(db, sql: "SELECT COUNT(*) AS n, COALESCE(SUM(1 - valid), 0) AS bad FROM dataset_row WHERE dataset_id = ?", arguments: [id])
            return [row?["n"] ?? 0, row?["bad"] ?? 0]
        }
    }

    /// As contagens guardadas acompanham cada gravação (linha nova, validade que muda, computador que muda, duplicata) e são
    /// recontadas quando outro processo gravou.
    @Test func theCountsFollowEveryWrite() async throws {
        let home = try TempHome(); defer { home.remove() }
        let (store, dataset) = try await seeded(home)
        let id = dataset.id
        func check(_ label: String, computer: String?) async throws {
            let summary = try #require(try await store.datasetSummary(id: id))
            let truth = try await recount(store, id)
            #expect([summary.rowCount, summary.invalidCount] == truth && summary.computer == computer, "\(label): \(summary.rowCount)/\(summary.invalidCount) vs \(truth)")
            #expect(try await store.datasetRowCount(datasetID: id) == truth[0])
            #expect(try await store.datasetRowCount(datasetID: id, filter: .invalid) == truth[1])
            #expect(try await store.datasetRowCount(datasetID: id, query: .all) == truth[0])
            #expect(try await store.datasetSummaries().first { $0.id == id } == summary)
        }
        try await check("empty", computer: nil)
        _ = try await store.upsertDatasetRows(datasetID: id, rows: [input(1), input(2, valid: false), input(3, computer: "c2"), input(4, computer: nil)])
        try await check("inserted", computer: "c1")
        // A mesma linha de novo (duplicata), uma que fica inválida e uma que troca de computador.
        _ = try await store.upsertDatasetRows(datasetID: id, rows: [input(1), input(3, valid: false, computer: "c2", city: "Lisbon"), input(1, computer: "c2", city: "Osaka")])
        try await check("updated", computer: "c2")
        _ = try await store.upsertDatasetRows(datasetID: id, rows: [input(2, valid: true, city: "Turin")], at: Fixture.t0.addingTimeInterval(9))
        try await check("fixed", computer: "c2")
        // Outro processo gravou (o `updated_at` mudou sem passar por este store): as contagens guardadas não valem mais.
        try await store.write { db in
            try db.execute(sql: "DELETE FROM dataset_row WHERE dataset_id = ? AND row_key IN ('k3', 'k1')", arguments: [id])
            try db.execute(sql: "UPDATE dataset SET updated_at = updated_at + 1 WHERE id = ?", arguments: [id])
        }
        try await check("recounted", computer: "c1")
        #expect(try await store.datasetSummary(id: "missing") == nil)
        try await store.close()
    }

    /// Uma busca que lê linha por linha é interrompida no prazo, com um erro próprio, e a conexão segue servindo as leituras seguintes.
    @Test func aSlowReadStopsAtTheDeadline() async throws {
        let home = try TempHome(); defer { home.remove() }
        let (store, dataset) = try await seeded(home)
        for batch in 0..<4 {
            _ = try await store.upsertDatasetRows(datasetID: dataset.id, rows: (0..<10_000).map { input(batch * 10_000 + $0) })
        }
        let nothing = DatasetQuery(text: "no row has this text")
        #expect(try await store.datasetRows(datasetID: dataset.id, query: nothing, limit: 50, offset: 0).isEmpty)
        await store.setDatasetReadDeadline(0.000_001)
        await #expect(throws: StoreError.timedOut) { _ = try await store.datasetRowPage(datasetID: dataset.id, query: nothing, limit: 50) }
        await #expect(throws: StoreError.timedOut) { _ = try await store.datasetRowCount(datasetID: dataset.id, query: nothing) }
        await #expect(throws: StoreError.timedOut) { _ = try await store.datasetFacets(datasetID: dataset.id, query: .all) }
        await #expect(throws: StoreError.timedOut) { _ = try await store.datasetColumnProfiles(datasetID: dataset.id, columns: Self.columns, query: .all) }
        await store.setDatasetReadDeadline(5)
        #expect(try await store.datasetRowCount(datasetID: dataset.id, query: nothing) == 0)
        #expect(try await store.datasetRowPage(datasetID: dataset.id, query: nothing, limit: 50).rows.isEmpty)
        try await store.close()
    }

    /// Acima do tamanho da amostra, preenchimento e afins saem das linhas mais novas e `sampledRows` diz quantas; linhas, inválidas,
    /// computadores e as datas continuam os do dataset inteiro. Abaixo dele, nada muda.
    @Test func statsOfABigDatasetComeFromTheNewestRowsAndSaySo() async throws {
        let home = try TempHome(); defer { home.remove() }
        let (store, dataset) = try await seeded(home)
        let id = dataset.id
        // 200 linhas antigas sem cidade, de três computadores; 100 novas com cidade, de um.
        _ = try await store.upsertDatasetRows(datasetID: id, rows: (0..<200).map { input($0, valid: $0 % 4 != 0, computer: "c\($0 % 3)", city: "") }, at: Fixture.t0)
        _ = try await store.upsertDatasetRows(datasetID: id, rows: (200..<300).map { input($0, computer: "c9") }, at: Fixture.t0.addingTimeInterval(50))
        let names = Self.columns.map(\.name)
        let whole = try await store.datasetStats(datasetID: id, columns: names, recentSince: Fixture.t0.addingTimeInterval(10))
        #expect(whole.sampledRows == nil && whole.rows == 300 && whole.invalid == 50 && whole.computers == 4 && whole.recent == 100)
        #expect(abs((whole.columnFill["city"] ?? 0) - 1.0 / 3) < 0.001)
        #expect(try await store.datasetStats(datasetID: id, columns: names, recentSince: Fixture.t0.addingTimeInterval(10), sample: 300) == whole, "a sample as big as the dataset changes nothing")

        let sampled = try await store.datasetStats(datasetID: id, columns: names, recentSince: Fixture.t0.addingTimeInterval(10), sample: 100)
        #expect(sampled.sampledRows == 100)
        #expect(sampled.rows == 300 && sampled.invalid == 50 && sampled.computers == 4 && sampled.recent == 100, "counts stay those of the whole dataset")
        #expect(sampled.firstSeen == whole.firstSeen && sampled.lastSeen == whole.lastSeen)
        #expect(sampled.columnFill["city"] == 1 && sampled.hosts == 3, "fill comes from the newest 100 rows, which all have a city")

        let facets = try await store.datasetFacets(datasetID: id, query: .all, sample: 100)
        #expect(facets[.computer] == [DatasetFacetCount(value: "c9", count: 100)])
        #expect(try await store.datasetFacets(datasetID: id, query: .all)[.computer]?.count == 4)
        let profiles = try await store.datasetColumnProfiles(datasetID: id, columns: Self.columns, query: .all, sample: 100)
        #expect(profiles["city"]?.filled == 100 && profiles["name"]?.distinct == 100)
        try await store.close()
    }
}
