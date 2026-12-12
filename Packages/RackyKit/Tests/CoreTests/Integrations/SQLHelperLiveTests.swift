import Foundation
import Testing

@testable import RackyCore

/// Contra um servidor de verdade e o helper de verdade. Só roda com `RACKY_DB_LIVE_MYSQL` (uma URL mysql://) e `RACKY_DB_HELPER`
/// (o binário racky-db); o servidor precisa ter uma tabela `customers` (id, name) no banco da URL. Sem as variáveis, passa em branco.
/// `scripts/data-bench/mysql.sql` cria um banco que serve.
@Suite(.tags(.integration)) struct SQLHelperLiveTests {
    @Test func mysqlEndToEnd() async throws {
        let env = ProcessInfo.processInfo.environment
        guard let dsn = env["RACKY_DB_LIVE_MYSQL"], let helper = SQLHelperConnector.locateHelper() else { return }
        let connector = SQLHelperConnector(engine: .mysql, dsn: dsn)
        try await connector.check()
        let catalog = try await connector.catalog()
        let schema = try #require(catalog.first { $0.tables.contains { $0.name == "customers" } })
        let columns = try await connector.columns(schema: schema.name, table: "customers")
        #expect(columns.first?.name == "id" && columns.first?.isKey == true)
        let count = try await connector.rowCount(schema: schema.name, table: "customers")
        #expect(count.exact && count.value >= 1)
        let page = try await connector.rows(schema: schema.name, table: "customers", limit: 1, offset: 0, orderBy: ["id"])
        #expect(page.rows.count == 1 && page.truncated == (count.value > 1))
        #expect(try await connector.query(sql: "select count(*) from customers", limit: 10).rows.count == 1)
        do { _ = try await connector.query(sql: "delete from customers", limit: 10); Issue.record("a write must be refused") } catch {
            #expect(String(describing: error).contains("only reads"))
        }
        // A senha errada é "auth" e a mensagem não a repete.
        var wrong = URLComponents(string: dsn)
        wrong?.password = "definitely-wrong-pw"
        do { try await SQLHelperConnector(engine: .mysql, dsn: wrong?.string ?? dsn).check(); Issue.record("login must fail") } catch {
            guard case .auth(let message)? = error as? PostgresConnector.Failure else { Issue.record("wrong error \(error)"); return }
            #expect(!message.contains("definitely-wrong-pw"))
        }
        _ = helper
    }

    /// A página pela chave, do conector ao helper ao servidor: a tabela de `RACKY_DB_LIVE_KEYSET_TABLE` (com chave primária ou
    /// índice único, no banco da URL) lida para a frente e para trás pelos cursores dá as mesmas linhas que pulando linhas.
    @Test func mysqlPagesByKeyMatchPagesByOffset() async throws {
        let env = ProcessInfo.processInfo.environment
        guard let dsn = env["RACKY_DB_LIVE_MYSQL"], let table = env["RACKY_DB_LIVE_KEYSET_TABLE"], SQLHelperConnector.locateHelper() != nil else { return }
        let connector = SQLHelperConnector(engine: .mysql, dsn: dsn)
        let schema = try #require(try await connector.catalog().first { $0.tables.contains { $0.name == table } }).name
        let size = 700
        var reference: [[String]] = []
        while true {
            let page = try await connector.page(schema: schema, table: table, limit: size, position: .offset, offset: reference.count, orderBy: [])
            #expect(!page.unstableOrder && !page.orderedBy.isEmpty)
            reference += page.rows
            if !page.truncated { break }
        }
        var forward: [[String]] = []
        var page = try await connector.page(schema: schema, table: table, limit: size, position: .offset, offset: 0, orderBy: [])
        forward += page.rows
        while page.truncated {
            page = try await connector.page(schema: schema, table: table, limit: size, position: .after(try #require(page.lastKey)), offset: forward.count, orderBy: [])
            #expect(page.keyset)
            forward += page.rows
        }
        #expect(forward == reference, "forward \(forward.count) of \(reference.count)")
        var backward: [[String]] = []
        page = try await connector.page(schema: schema, table: table, limit: size, position: .last, offset: 0, orderBy: [])
        backward = page.rows
        while page.truncated {
            page = try await connector.page(schema: schema, table: table, limit: size, position: .before(try #require(page.firstKey)), offset: 0, orderBy: [])
            #expect(page.keyset)
            backward = page.rows + backward
        }
        #expect(backward == reference, "backward \(backward.count) of \(reference.count)")
    }

    /// Mede, do conector ao helper ao servidor, as mesmas páginas pulando linhas (como era) e pela chave (como ficou), no banco de
    /// `scripts/data-bench/mysql.sql`. Só roda com `RACKY_DB_LIVE_MEASURE=1` além das variáveis acima; só imprime.
    @Test func mysqlMeasure() async throws {
        let env = ProcessInfo.processInfo.environment
        guard env["RACKY_DB_LIVE_MEASURE"] == "1", let dsn = env["RACKY_DB_LIVE_MYSQL"], SQLHelperConnector.locateHelper() != nil else { return }
        let c = SQLHelperConnector(engine: .mysql, dsn: dsn)
        let schema = try #require(try await c.catalog().first { $0.tables.contains { $0.name == "big_pk" } }).name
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
            let note = last.map { " rows=\($0.rows.count) keyset=\($0.keyset) unstable=\($0.unstableOrder)" } ?? ""
            FileHandle.standardError.write(Data("MEASURE \(label.padding(toLength: 58, withPad: " ", startingAt: 0)) \(String(format: "%9.1f", ms)) ms \(note)\(failure)\n".utf8))
            return last
        }
        _ = await time("select 1 (one helper process)") { try await c.query(sql: "select 1", limit: 1) }
        for (table, order, total) in [("big_pk", ["id"], 5_000_000), ("big_nopk", [String](), 5_000_000), ("big_composite", ["tenant", "seq"], 2_000_000)] {
            _ = await time("\(table) before: open (offset 0)") { try await c.rows(schema: schema, table: table, limit: 100, offset: 0, orderBy: order) }
            _ = await time("\(table) before: page 1,000 (offset 99,900)") { try await c.rows(schema: schema, table: table, limit: 100, offset: 99_900, orderBy: order) }
            _ = await time("\(table) before: last page (offset \(total - 100))", runs: 1) { try await c.rows(schema: schema, table: table, limit: 100, offset: total - 100, orderBy: order) }
            let first = await time("\(table) after:  open") { try await c.page(schema: schema, table: table, limit: 100, position: .offset, offset: 0, orderBy: []) }
            guard let cursor = first?.lastKey else { continue }
            _ = await time("\(table) after:  next page") { try await c.page(schema: schema, table: table, limit: 100, position: .after(cursor), offset: 100, orderBy: []) }
            let last = await time("\(table) after:  last page") { try await c.page(schema: schema, table: table, limit: 100, position: .last, offset: 0, orderBy: []) }
            if let back = last?.firstKey {
                _ = await time("\(table) after:  previous from the last") { try await c.page(schema: schema, table: table, limit: 100, position: .before(back), offset: 0, orderBy: []) }
            }
        }
        _ = await time("query: sort on indexed column, limit 1000") { try await c.query(sql: "select * from big_pk order by created_at desc limit 1000", limit: 1000) }
        _ = await time("query: sort on unindexed column, limit 1000", runs: 1) { try await c.query(sql: "select * from big_pk order by amount desc limit 1000", limit: 1000) }
        _ = await time("query: filter on unindexed column", runs: 1) { try await c.query(sql: "select * from big_pk where amount = 1234.56 and tenant = 77", limit: 1000) }
        _ = await time("query: sleep(40) (stops at the server's 20 s cap)", runs: 1) { try await c.query(sql: "select sleep(40)", limit: 1) }
        _ = await time("query: 5M x 5M join, sort, limit 10", runs: 1) {
            try await c.query(sql: "select a.id from big_pk a join big_nopk b on a.amount = b.amount order by b.created_at, a.tenant limit 10", limit: 10)
        }
    }
}
