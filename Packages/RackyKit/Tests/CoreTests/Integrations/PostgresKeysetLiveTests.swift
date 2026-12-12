import Foundation
import Testing
@testable import RackyCore

/// A paginação pela chave contra um Postgres de verdade: só roda com `RACKY_PG_BIG_URL` apontando para um banco preparado por
/// `scripts/data-bench/postgres.sql` (tabelas pequenas percorridas inteiras, com chaves de todo tipo, e
/// `big_pk`/`big_nopk` com milhões de linhas para medir). Sem a variável, a suíte não roda.
@Suite(.tags(.integration), .serialized, .enabled(if: ProcessInfo.processInfo.environment["RACKY_PG_BIG_URL"] != nil))
struct PostgresKeysetLiveTests {
    private var connector: PostgresConnector {
        get throws { try PostgresConnector(connectionString: ProcessInfo.processInfo.environment["RACKY_PG_BIG_URL"] ?? "") }
    }

    /// A tabela inteira pulando linhas, na ordem dada: a referência.
    private func byOffset(_ c: PostgresConnector, _ table: String, order: [String], size: Int) async throws -> [[String]] {
        var all: [[String]] = []
        while true {
            let page = try await c.rows(schema: "public", table: table, limit: size, offset: all.count, orderBy: order)
            all += page.rows
            if !page.truncated { return all }
        }
    }

    /// Cada tabela com chave (primária de qualquer tipo, composta, com aspas no nome; ou nenhuma, pelo `ctid`, com buracos e linhas
    /// enormes) dá exatamente as mesmas linhas pela chave, para a frente e para trás, que pulando linhas.
    @Test(arguments: ["walk_pk", "walk_nopk", "walk_wide", "walk_mat", "key_text", "key_mixed", "key_bytea", "Odd \"Name"])
    func aWholeTableReadsTheSameByKeyAndByOffset(table: String) async throws {
        let c = try connector
        let size = 500
        let first = try await c.page(schema: "public", table: table, limit: size, position: .offset, offset: 0, orderBy: [])
        #expect(!first.orderedBy.isEmpty && !first.unstableOrder && !first.keyset)
        let reference = try await byOffset(c, table, order: first.orderedBy, size: 2000)
        #expect(first.rows == Array(reference.prefix(size)))

        var forward = first.rows
        var page = first
        while page.truncated {
            let cursor = try #require(page.lastKey, "no cursor after \(forward.count) rows")
            page = try await c.page(schema: "public", table: table, limit: size, position: .after(cursor), offset: forward.count, orderBy: [])
            #expect(page.keyset)
            forward += page.rows
        }
        #expect(forward == reference, "forward: \(forward.count) rows, the table has \(reference.count)")

        page = try await c.page(schema: "public", table: table, limit: size, position: .last, offset: 0, orderBy: [])
        #expect(page.keyset && page.rows == Array(reference.suffix(size)))
        var backward = page.rows
        while page.truncated {
            let cursor = try #require(page.firstKey, "no cursor \(backward.count) rows from the end")
            page = try await c.page(schema: "public", table: table, limit: size, position: .before(cursor), offset: 0, orderBy: [])
            #expect(page.keyset)
            backward = page.rows + backward
        }
        #expect(backward == reference, "backward: \(backward.count) rows, the table has \(reference.count)")
    }

    /// A chave primária `(seq, tenant)` está em ordem diferente das colunas `(tenant, seq)`: a página segue a ordem do índice.
    @Test func aCompositeKeyFollowsTheIndexOrder() async throws {
        let c = try connector
        let first = try await c.page(schema: "public", table: "big_composite", limit: 100, position: .offset, offset: 0, orderBy: [])
        #expect(first.orderedBy == ["seq", "tenant"] && first.lastKey == ["0", "99"])
        let next = try await c.page(schema: "public", table: "big_composite", limit: 100, position: .after(try #require(first.lastKey)), offset: 100, orderBy: [])
        #expect(next.keyset && next.rows.first?.prefix(2) == ["100", "0"])
        let reference = try await c.rows(schema: "public", table: "big_composite", limit: 100, offset: 100, orderBy: ["seq", "tenant"])
        #expect(next.rows == reference.rows)
        let last = try await c.page(schema: "public", table: "big_composite", limit: 100, position: .last, offset: 0, orderBy: [])
        #expect(last.keyset && last.truncated && last.rows.last?.prefix(2) == ["1999", "999"] && last.rows.count == 100)
    }

    /// View e tabela particionada sem chave primária: não há ordem estável, a página sai pulando linhas e o resultado diz isso.
    @Test func withoutAStableOrderThePageSaysSo() async throws {
        let c = try connector
        for table in ["big_view", "parts"] {
            let page = try await c.page(schema: "public", table: table, limit: 100, position: .last, offset: 300, orderBy: [])
            #expect(page.unstableOrder && !page.keyset && page.firstKey == nil && page.orderedBy.isEmpty && page.rows.count == 100, "\(table)")
        }
    }

    @Test func aBigTableNeverAnalyzedIsAtLeast() async throws {
        let c = try connector
        let count = try await c.rowCount(schema: "public", table: "never_analyzed")
        #expect(count == PostgresRowCount(value: 100_000, exact: false, atLeast: true))
        #expect(try await c.rowCount(schema: "public", table: "walk_pk") == PostgresRowCount(value: 12_345, exact: true))
        #expect(try await c.rowCount(schema: "public", table: "big_pk").exact == false)
    }

    /// Um comando que passa do prazo do servidor volta como "timeout", e a conexão seguinte funciona.
    @Test func aSlowQueryStopsAtTheDeadline() async throws {
        let c = try connector
        let clock = ContinuousClock()
        let started = clock.now
        do {
            _ = try await c.query(sql: "select pg_sleep(40)", limit: 10)
            Issue.record("the query must stop at the deadline")
        } catch {
            #expect(error as? PostgresConnector.Failure == .timeout)
        }
        let seconds = Double((clock.now - started).components.seconds)
        #expect(seconds >= 14 && seconds <= Double(PostgresConnector.operationDeadline) + 2, "stopped after \(seconds) s")
        try await c.check()
    }

    /// Mede as mesmas páginas pulando linhas (como era) e pela chave (como ficou), pelo conector do app. Só imprime; os números
    /// vão para o relatório.
    @Test func measure() async throws {
        let c = try connector
        let clock = ContinuousClock()
        func time(_ label: String, runs: Int = 3, _ body: () async throws -> PostgresResult) async -> PostgresResult? {
            var best = Duration.seconds(3600)
            var last: PostgresResult?
            var failure = ""
            for _ in 0..<runs {
                let started = clock.now
                do { last = try await body() } catch { failure = " FAILED: \(error)" }
                best = min(best, clock.now - started)
            }
            let ms = Double(best.components.seconds) * 1000 + Double(best.components.attoseconds) / 1e15
            let padded = label.padding(toLength: 62, withPad: " ", startingAt: 0)
            FileHandle.standardError.write(Data("MEASURE \(padded) \(String(format: "%9.1f", ms)) ms  rows=\(last?.rows.count ?? -1)\(failure)\n".utf8))
            return last
        }
        _ = await time("connect + select 1") { try await c.query(sql: "select 1", limit: 1) }
        for (table, order, total) in [("big_pk", ["id"], 10_000_000), ("big_nopk", ["ctid"], 10_000_000), ("big_wide", ["id"], 50_000), ("big_composite", ["tenant", "seq"], 2_000_000)] {
            _ = await time("\(table) before: open (offset 0)") { try await c.rows(schema: "public", table: table, limit: 100, offset: 0, orderBy: order) }
            _ = await time("\(table) before: page 2 (offset 100)") { try await c.rows(schema: "public", table: table, limit: 100, offset: 100, orderBy: order) }
            if total > 100_000 {
                _ = await time("\(table) before: page 1,000 (offset 99,900)") { try await c.rows(schema: "public", table: table, limit: 100, offset: 99_900, orderBy: order) }
            }
            _ = await time("\(table) before: last page (offset \(total - 100))", runs: 1) { try await c.rows(schema: "public", table: table, limit: 100, offset: total - 100, orderBy: order) }
            let first = await time("\(table) after:  open") { try await c.page(schema: "public", table: table, limit: 100, position: .offset, offset: 0, orderBy: []) }
            guard let cursor = first?.lastKey else { continue }
            _ = await time("\(table) after:  next page") { try await c.page(schema: "public", table: table, limit: 100, position: .after(cursor), offset: 100, orderBy: []) }
            let last = await time("\(table) after:  last page") { try await c.page(schema: "public", table: table, limit: 100, position: .last, offset: 0, orderBy: []) }
            if let back = last?.firstKey {
                _ = await time("\(table) after:  previous from the last") { try await c.page(schema: "public", table: table, limit: 100, position: .before(back), offset: 0, orderBy: []) }
            }
        }
        _ = await time("big_pk after:  page 1,000 (after id 99,900)") { try await c.page(schema: "public", table: "big_pk", limit: 100, position: .after(["99900"]), offset: 0, orderBy: []) }
        _ = await time("big_nopk after:  middle (after ctid (40000,5))") { try await c.page(schema: "public", table: "big_nopk", limit: 100, position: .after(["(40000,5)"]), offset: 0, orderBy: []) }
        _ = await time("big_view: open (no order)") { try await c.page(schema: "public", table: "big_view", limit: 100, position: .offset, offset: 0, orderBy: []) }
        _ = await time("big_view: page 10,000 (offset 999,900)") { try await c.page(schema: "public", table: "big_view", limit: 100, position: .offset, offset: 999_900, orderBy: []) }
        _ = await time("big_view: offset 7,999,900 (deepest)", runs: 1) { try await c.page(schema: "public", table: "big_view", limit: 100, position: .offset, offset: 7_999_900, orderBy: []) }
        _ = await time("query: sort on indexed column, limit 1000") { try await c.query(sql: "select * from big_pk order by created_at desc limit 1000", limit: 1000) }
        _ = await time("query: sort on unindexed column, limit 1000") { try await c.query(sql: "select * from big_pk order by amount desc limit 1000", limit: 1000) }
        _ = await time("query: sort on unindexed column, no limit") { try await c.query(sql: "select * from big_pk order by amount desc", limit: 1000) }
        _ = await time("query: filter on unindexed column") { try await c.query(sql: "select * from big_pk where amount = 1234.56 and tenant = 77", limit: 1000) }
        _ = await time("query: 10M x 10M join, sort, limit 10", runs: 1) {
            try await c.query(sql: "select a.id from big_pk a join big_nopk b on a.amount = b.amount order by b.created_at, a.tenant limit 10", limit: 10)
        }
    }
}
