import Foundation
import GRDB
import RackyProtocol
import Testing

@testable import RackyStore

/// Mede a página de um dataset local com milhões de linhas, pela API da store. Só roda com `RACKY_DATASET_BENCH_ROWS` (quantas
/// linhas gerar) e `RACKY_DATASET_BENCH_DIR` (onde fica o banco; é reaproveitado se já existir, para medir antes e depois de uma
/// mudança sobre os mesmos dados). Só imprime: os números vão para o relatório. Quem cria a pasta apaga a pasta.
@Suite(.serialized, .enabled(if: ProcessInfo.processInfo.environment["RACKY_DATASET_BENCH_ROWS"] != nil))
struct DatasetScaleBench {
    static let id = "01BENCHDATASET"
    static let columns = [
        DatasetColumn(name: "name", required: true), DatasetColumn(name: "city"), DatasetColumn(name: "price", type: .number),
        DatasetColumn(name: "rating", type: .number), DatasetColumn(name: "url", type: .url),
    ]

    private func open() async throws -> (RackyStore, Int) {
        let environment = ProcessInfo.processInfo.environment
        let total = Int(environment["RACKY_DATASET_BENCH_ROWS"] ?? "") ?? 0
        let root = URL(fileURLWithPath: environment["RACKY_DATASET_BENCH_DIR"] ?? "", isDirectory: true)
        try #require(total > 0 && root.path.count > 1, "set RACKY_DATASET_BENCH_ROWS and RACKY_DATASET_BENCH_DIR")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let clock = ContinuousClock()
        let started = clock.now
        let store = try await RackyStore.open(paths: StorePaths(root: root))
        Self.say("open the store", clock.now - started, "")
        if try await store.dataset(id: Self.id) == nil {
            let session = Session(kind: .clean, folderPath: "/tmp/bench", title: "bench")
            try await store.save(session)
            try await store.createDataset(Dataset(id: Self.id, sessionID: session.id, name: "listings", columns: Self.columns, key: ["name"]))
        }
        // Contagem crua: as contagens guardadas da store ficam para a medição (a primeira leitura do resumo é a que conta).
        var have = try await store.read { db in try Int.fetchOne(db, sql: "SELECT COUNT(*) FROM dataset_row WHERE dataset_id = ?", arguments: [Self.id]) ?? 0 }
        let cities = ["Austin", "Lisbon", "Osaka", "Recife", "Turin", "Quito", "Perth", "Leeds"]
        let t0 = Date(timeIntervalSince1970: 1_800_000_000)
        let generating = clock.now
        while have < total {
            let batch = (have..<min(have + 20_000, total)).map { n -> DatasetRowInput in
                let valid = n % 97 != 0
                let data = #"{"name":"Listing \#(n)","city":"\#(cities[n % 8])","price":\#(Double((n * 7919) % 100_000) / 100),"rating":\#(n % 11 == 0 ? "null" : String(Double(n % 50) / 10)),"url":"https://site\#(n % 40).example.com/item/\#(n)"}"#
                return DatasetRowInput(
                    rowKey: "k\(n)", data: data, valid: valid, error: valid ? nil : #"{"price":"missing"}"#, computer: "c\(n % 6)", runID: "run\(n % 3)",
                    requestID: "req\(n / 25)", sourceURL: "https://site\(n % 40).example.com/list?page=\(n / 25)", trust: n % 4 == 0 ? .observed : .reported,
                    request: DatasetRequestInfo(method: "GET", status: n % 500 == 0 ? 503 : 200, milliseconds: 80 + n % 400), errorKind: valid ? nil : "price missing")
            }
            // Uma linha por milissegundo: o gráfico e os índices de tempo têm o que ordenar.
            _ = try await store.upsertDatasetRows(datasetID: Self.id, rows: batch, at: t0.addingTimeInterval(Double(have) / 1000))
            have += batch.count
        }
        if clock.now - generating > .seconds(1) { Self.say("generate \(total) rows", clock.now - generating, "") }
        return (store, have)
    }

    static func say(_ label: String, _ time: Duration, _ note: String) {
        let ms = Double(time.components.seconds) * 1000 + Double(time.components.attoseconds) / 1e15
        FileHandle.standardError.write(Data("MEASURE \(label.padding(toLength: 58, withPad: " ", startingAt: 0)) \(String(format: "%9.1f", ms)) ms  \(note)\n".utf8))
    }

    private func time<T>(_ label: String, runs: Int = 2, note: (T) -> String = { _ in "" }, _ body: () async throws -> T) async -> T? {
        let clock = ContinuousClock()
        var best = Duration.seconds(3600)
        var last: T?
        var failure = ""
        for _ in 0..<runs {
            let started = clock.now
            do { last = try await body() } catch { failure = "FAILED: \(error)" }
            best = min(best, clock.now - started)
        }
        Self.say(label, best, failure.isEmpty ? (last.map(note) ?? "") : failure)
        return last
    }

    /// O que a página fazia antes: o SQL de antes (cada página pulando linhas em `ORDER BY rowid`, o resumo somando as linhas a
    /// cada leitura) e cada número lendo o dataset inteiro, sem prazo.
    @Test func before() async throws {
        let (store, total) = try await open()
        await store.setDatasetReadDeadline(3_600)
        let id = Self.id
        let size = 50
        let names = Self.columns.map(\.name)
        func rows(_ query: DatasetQuery, limit: Int, offset: Int, newestFirst: Bool = true) async throws -> Int {
            try await store.read { db in
                var (sql, arguments) = datasetWhere(datasetID: id, query: query, skipping: nil)
                sql = "SELECT * FROM dataset_row WHERE " + sql + (newestFirst ? " ORDER BY rowid DESC" : " ORDER BY rowid") + " LIMIT ? OFFSET ?"
                arguments += [limit, offset]
                return try Row.fetchAll(db, sql: sql, arguments: arguments).count
            }
        }
        func count(_ query: DatasetQuery) async throws -> Int {
            try await store.read { db in
                let (sql, arguments) = datasetWhere(datasetID: id, query: query, skipping: nil)
                return try Int.fetchOne(db, sql: "SELECT COUNT(*) FROM dataset_row WHERE " + sql, arguments: arguments) ?? 0
            }
        }
        _ = await time("summary (the header counts)") {
            try await store.read { db in
                try Row.fetchOne(
                    db,
                    sql: """
                        SELECT d.*, COUNT(r.row_key) AS row_count, COALESCE(SUM(1 - r.valid), 0) AS invalid_count,
                          (SELECT c.computer FROM dataset_row c WHERE c.dataset_id = d.id AND c.computer IS NOT NULL
                           GROUP BY c.computer ORDER BY COUNT(*) DESC LIMIT 1) AS computer FROM dataset d
                        LEFT JOIN dataset_row r ON r.dataset_id = d.id
                        WHERE d.id = ?1 GROUP BY d.id
                        """, arguments: [id])?["row_count"] as Int?
            }
        }
        _ = await time("stats (the top numbers)", runs: 1) { try await store.datasetStats(datasetID: id, columns: names) }
        _ = await time("page 1 (offset 0)", note: { "rows=\($0)" }) { try await rows(.all, limit: size, offset: 0) }
        _ = await time("page 2 (offset 50)") { try await rows(.all, limit: size, offset: size) }
        _ = await time("page 1,000 (offset 49,950)") { try await rows(.all, limit: size, offset: 999 * size) }
        _ = await time("deepest page (offset \(total - size))", runs: 1) { try await rows(.all, limit: size, offset: total - size) }
        _ = await time("count of matching rows, no filter") { try await count(.all) }
        let filter = DatasetQuery(conditions: [DatasetCondition(column: "city", comparison: .equals, value: "Osaka")])
        _ = await time("filter city:Osaka, page 1", note: { "rows=\($0)" }) { try await rows(filter, limit: size, offset: 0) }
        _ = await time("filter city:Osaka, count", runs: 1, note: { "\($0)" }) { try await count(filter) }
        let rare = DatasetQuery(text: "Listing 1234567")
        _ = await time("search text with one match, page 1", runs: 1, note: { "rows=\($0)" }) { try await rows(rare, limit: size, offset: 0) }
        _ = await time("activity chart (48 buckets, all time)", runs: 1) {
            try await store.datasetActivity(datasetID: id, until: Date(timeIntervalSince1970: 1_800_000_000 + Double(total) / 1000), bucket: Double(total) / 48_000, buckets: 48, query: .all)
        }
        _ = await time("facets (5 group-bys)", runs: 1) { try await store.datasetFacets(datasetID: id, query: .all) }
        _ = await time("column profiles (5 columns)", runs: 1) { try await store.datasetColumnProfiles(datasetID: id, columns: Self.columns, query: .all) }
        _ = await time("export read: 10 pages of 500 from offset 0", runs: 1) {
            for page in 0..<10 { _ = try await rows(.all, limit: 500, offset: page * 500, newestFirst: false) }
        }
        _ = await time("export read: 10 pages of 500 at the end", runs: 1) {
            for page in 0..<10 { _ = try await rows(.all, limit: 500, offset: total - 5000 + page * 500, newestFirst: false) }
        }
        try await store.close()
    }

    /// O mesmo, pelos caminhos novos: página pela posição, contagens guardadas, números de uma amostra e prazo.
    @Test func after() async throws {
        let (store, total) = try await open()
        let id = Self.id
        let size = 50
        let names = Self.columns.map(\.name)
        let sample = 50_000
        func cursor(depth: Int, newestFirst: Bool = true) async throws -> DatasetRowCursor? {
            try await store.read { db in
                try Row.fetchOne(
                    db, sql: "SELECT first_seen, rowid FROM dataset_row WHERE dataset_id = ? ORDER BY first_seen \(newestFirst ? "DESC" : ""), rowid \(newestFirst ? "DESC" : "") LIMIT 1 OFFSET ?",
                    arguments: [id, depth]
                ).map { DatasetRowCursor(firstSeen: $0["first_seen"], rowid: $0["rowid"]) }
            }
        }
        _ = await time("summary, first read after opening (counts once)", runs: 1) { try await store.datasetSummary(id: id) }
        _ = await time("summary, every read after that") { try await store.datasetSummary(id: id) }
        _ = await time("stats (newest \(sample) rows + exact counts)", note: { "sampled=\(String(describing: $0.sampledRows)) rows=\($0.rows) invalid=\($0.invalid)" }) {
            try await store.datasetStats(datasetID: id, columns: names, sample: sample)
        }
        let first = await time("page 1 by position", note: { "rows=\($0.rows.count)" }) { try await store.datasetRowPage(datasetID: id, limit: size) }
        _ = await time("page 2 by position") { try await store.datasetRowPage(datasetID: id, limit: size, after: first?.last) }
        let deep = try await cursor(depth: 999 * size - 1)
        _ = await time("page 1,000 by position", note: { "rows=\($0.rows.count)" }) { try await store.datasetRowPage(datasetID: id, limit: size, after: deep) }
        let deepest = try await cursor(depth: total - size - 1)
        _ = await time("deepest page by position", note: { "rows=\($0.rows.count) more=\($0.hasMore)" }) { try await store.datasetRowPage(datasetID: id, limit: size, after: deepest) }
        _ = await time("count of matching rows, no filter") { try await store.datasetRowCount(datasetID: id, query: .all) }
        let filter = DatasetQuery(conditions: [DatasetCondition(column: "city", comparison: .equals, value: "Osaka")])
        _ = await time("filter city:Osaka, page 1 by position", note: { "rows=\($0.rows.count)" }) { try await store.datasetRowPage(datasetID: id, query: filter, limit: size) }
        _ = await time("filter city:Osaka, count", runs: 1, note: { "\($0)" }) { try await store.datasetRowCount(datasetID: id, query: filter) }
        let rare = DatasetQuery(text: "Listing 1234567")
        _ = await time("search text with one match, page 1", runs: 1, note: { "rows=\($0.rows.count)" }) { try await store.datasetRowPage(datasetID: id, query: rare, limit: size) }
        _ = await time("activity chart (48 buckets, all time)", runs: 1) {
            try await store.datasetActivity(datasetID: id, until: Date(timeIntervalSince1970: 1_800_000_000 + Double(total) / 1000), bucket: Double(total) / 48_000, buckets: 48, query: .all)
        }
        _ = await time("recent rows (last 5 minutes of the data)") {
            try await store.datasetActivity(datasetID: id, until: Date(timeIntervalSince1970: 1_800_000_000 + Double(total) / 1000), bucket: 300, buckets: 1)
        }
        _ = await time("stamp (has anything changed?)") { try await store.datasetStamp(id: id) }
        _ = await time("facets (newest \(sample) rows)") { try await store.datasetFacets(datasetID: id, query: .all, sample: sample) }
        _ = await time("column profiles (newest \(sample) rows)") { try await store.datasetColumnProfiles(datasetID: id, columns: Self.columns, query: .all, sample: sample) }
        _ = await time("export read: 10 pages of 500 from the start", runs: 1) {
            var at: DatasetRowCursor?
            for _ in 0..<10 { at = try await store.datasetRowPage(datasetID: id, limit: 500, after: at, newestFirst: false).last }
        }
        let tail = try await cursor(depth: total - 5001, newestFirst: false)
        _ = await time("export read: 10 pages of 500 at the end", runs: 1) {
            var at = tail
            for _ in 0..<10 { at = try await store.datasetRowPage(datasetID: id, limit: 500, after: at, newestFirst: false).last }
        }
        // No prazo: o perfil das colunas do dataset inteiro (22 s antes) é cortado, e a leitura seguinte funciona.
        await store.setDatasetReadDeadline(2)
        _ = await time("deadline of 2 s: column profiles of every row", runs: 1) { try await store.datasetColumnProfiles(datasetID: id, columns: Self.columns, query: .all) }
        await store.setDatasetReadDeadline(5)
        _ = await time("deadline of 5 s (the default): facets of every row", runs: 1) { try await store.datasetFacets(datasetID: id, query: .all) }
        _ = await time("page 1 by position, right after the timeouts", note: { "rows=\($0.rows.count)" }) { try await store.datasetRowPage(datasetID: id, limit: size) }
        try await store.close()
    }
}
