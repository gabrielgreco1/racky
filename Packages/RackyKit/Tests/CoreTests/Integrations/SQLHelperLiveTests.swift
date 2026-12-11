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
}
