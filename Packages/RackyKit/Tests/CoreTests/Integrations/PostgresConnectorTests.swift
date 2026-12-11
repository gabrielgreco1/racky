import Foundation
import PostgresNIO
import Testing

@testable import RackyCore

/// Partes puras do conector Postgres, sem servidor: connection string, SQL só de leitura, decodificação das células e erros.
struct PostgresConnectorTests {
    // MARK: Connection string

    @Test func parsesASupabasePoolerString() throws {
        let info = try PostgresConnectionInfo(parsing: "postgresql://postgres.abcd:p%40ss%2Fw@aws-0-us-east-1.pooler.supabase.com:6543/postgres")
        #expect(info.host == "aws-0-us-east-1.pooler.supabase.com" && info.port == 6543)
        #expect(info.user == "postgres.abcd" && info.password == "p@ss/w" && info.database == "postgres")
        // Sem sslmode, TLS obrigatório.
        #expect(info.sslMode == .require)
        #expect(info.displayAddress == "aws-0-us-east-1.pooler.supabase.com:6543/postgres")
        #expect(!info.displayAddress.contains("ss"))
    }

    @Test func defaultsAndSSLModes() throws {
        let rds = try PostgresConnectionInfo(parsing: "postgres://u:p@mydb.x.us-east-1.rds.amazonaws.com/app?sslmode=verify-full&application_name=x")
        #expect(rds.port == 5432 && rds.sslMode == .verifyFull && rds.database == "app")
        let off = try PostgresConnectionInfo(parsing: "postgresql://u:p@localhost:5433/db?sslmode=disable")
        #expect(off.sslMode == .disable && off.port == 5433)
        let bare = try PostgresConnectionInfo(parsing: "postgresql://u@h")
        #expect(bare.password == nil && bare.database == "u" && bare.sslMode == .require)
        // Senha com @ sem escapar: o último @ separa o host.
        let raw = try PostgresConnectionInfo(parsing: "postgresql://u:a@b@host:5432/db")
        #expect(raw.password == "a@b" && raw.host == "host")
        let v6 = try PostgresConnectionInfo(parsing: "postgresql://u:p@[::1]:5433/db")
        #expect(v6.host == "::1" && v6.port == 5433)
    }

    @Test func rejectsBadStrings() {
        #expect(throws: PostgresConnectionInfo.ParseError.empty) { try PostgresConnectionInfo(parsing: "  ") }
        #expect(throws: PostgresConnectionInfo.ParseError.notPostgres) { try PostgresConnectionInfo(parsing: "mysql://u:p@h/db") }
        #expect(throws: PostgresConnectionInfo.ParseError.placeholder) {
            try PostgresConnectionInfo(parsing: "postgresql://postgres.[ref]:[YOUR-PASSWORD]@h:6543/postgres")
        }
        #expect(throws: PostgresConnectionInfo.ParseError.missingHost) { try PostgresConnectionInfo(parsing: "postgresql://u:p@/db") }
        #expect(throws: PostgresConnectionInfo.ParseError.missingUser) { try PostgresConnectionInfo(parsing: "postgresql://h:5432/db") }
        #expect(throws: PostgresConnectionInfo.ParseError.badPort("abc")) { try PostgresConnectionInfo(parsing: "postgresql://u:p@h:abc/db") }
        #expect(throws: PostgresConnectionInfo.ParseError.badSSLMode("maybe")) { try PostgresConnectionInfo(parsing: "postgresql://u:p@h/db?sslmode=maybe") }
    }

    @Test func connectorReportsAParseFailureAsATypedFailure() {
        #expect(throws: PostgresConnector.Failure.self) { try PostgresConnector(connectionString: "nope") }
    }

    // MARK: SQL

    @Test func quotesIdentifiers() {
        #expect(PostgresSQL.quoteIdentifier("users") == "\"users\"")
        #expect(PostgresSQL.quoteIdentifier("a\"; drop table x; --") == "\"a\"\"; drop table x; --\"")
    }

    @Test func wrapsEverythingInAReadOnlyTransaction() {
        let script = PostgresSQL.readOnlyScript(["select 1"])
        #expect(script == ["BEGIN READ ONLY", "SET LOCAL statement_timeout = 15000", "select 1", "ROLLBACK"])
        #expect(script.first == "BEGIN READ ONLY" && script.last == "ROLLBACK")
    }

    @Test func buildsAStablePageOfTextCells() {
        let sql = PostgresSQL.selectPage(schema: "public", table: "my\"t", columns: ["id", "Name"], limit: 100, offset: 200, orderBy: ["id"])
        // Cada coluna vem cortada no servidor (um caractere além do teto, para o app saber que cortou).
        #expect(sql == "SELECT left(t.\"id\"::text, 20001) AS \"id\", left(t.\"Name\"::text, 20001) AS \"Name\" FROM \"public\".\"my\"\"t\" AS t ORDER BY t.\"id\" LIMIT 100 OFFSET 200")
        #expect(PostgresSQL.selectPage(schema: "s", table: "t", columns: [], limit: 0, offset: -5, orderBy: []) == "SELECT * FROM \"s\".\"t\" AS t LIMIT 1 OFFSET 0")
    }

    @Test func cleansTrailingSemicolons() {
        #expect(PostgresSQL.clean("  select 1 ;; \n") == "select 1")
        #expect(PostgresSQL.clean(" ; ") == "")
    }

    @Test func shortensTypeNames() {
        #expect(PostgresSQL.shortType("timestamp with time zone") == "timestamptz")
        #expect(PostgresSQL.shortType("character varying(80)") == "varchar(80)")
        #expect(PostgresSQL.shortType("integer") == "int4")
        #expect(PostgresSQL.shortType("integer[]") == "int4[]")
        #expect(PostgresSQL.shortType("uuid") == "uuid")
    }

    // MARK: Células

    private func cell(_ type: PostgresDataType, _ buffer: ByteBuffer?, format: PostgresFormat = .binary) -> PostgresCell {
        PostgresCell(bytes: buffer, dataType: type, format: format, columnName: "c", columnIndex: 0)
    }

    @Test func decodesCellsToText() {
        #expect(PostgresCellText.string(cell(.text, nil)) == "NULL")
        #expect(PostgresCellText.string(cell(.text, ByteBuffer(string: "olá"))) == "olá")
        #expect(PostgresCellText.string(cell(.int4, ByteBuffer(integer: Int32(-7)))) == "-7")
        #expect(PostgresCellText.string(cell(.int8, ByteBuffer(integer: Int64(1 << 40)))) == "1099511627776")
        #expect(PostgresCellText.string(cell(.bool, ByteBuffer(integer: UInt8(1)))) == "true")
        #expect(PostgresCellText.string(cell(.bytea, ByteBuffer(bytes: [0xde, 0xad]))) == "\\xdead")
        // Sem decodificador, em formato texto: o texto como veio.
        #expect(PostgresCellText.string(cell(.inet, ByteBuffer(string: "10.0.0.1/32"), format: .text)) == "10.0.0.1/32")
    }

    @Test func formatsDatesInUTC() {
        let date = Date(timeIntervalSince1970: 1_792_670_344)  // 2026-10-22 11:59:04 UTC
        #expect(PostgresCellText.format(date, dateOnly: false) == "2026-10-22 11:59:04+00")
        #expect(PostgresCellText.format(date, dateOnly: true) == "2026-10-22")
    }

    // MARK: Erros

    @Test func mapsServerErrors() {
        #expect(PostgresConnector.Failure.fromServer(sqlState: "28P01", message: "bad") == .auth("bad"))
        #expect(PostgresConnector.Failure.fromServer(sqlState: "57014", message: "canceling statement") == .timeout)
        #expect(PostgresConnector.Failure.fromServer(sqlState: "25006", message: "cannot execute INSERT in a read-only transaction")
            == .sql("cannot execute INSERT in a read-only transaction"))
        #expect(PostgresConnector.map(CancellationError()) == .timeout)
        #expect(PostgresConnector.map(PostgresConnector.Failure.timeout) == .timeout)
    }

    // MARK: Tamanho das células (achado 5)

    /// Um jsonb de megabytes não chega inteiro: a célula fica com o teto e a marca "…", e o conector conta quantas cortou.
    @Test func aHugeCellIsCutAndMarked() {
        let long = String(repeating: "é", count: PostgresSQL.maxCellCharacters + 500)
        let (text, cut) = PostgresCellText.capped(long)
        #expect(cut && text.count == PostgresSQL.maxCellCharacters + 1 && text.hasSuffix("…"))
        #expect(PostgresCellText.looksCut(text))
        let exact = String(repeating: "a", count: PostgresSQL.maxCellCharacters)
        #expect(PostgresCellText.capped(exact) == (exact, false) && !PostgresCellText.looksCut(exact))
        #expect(PostgresCellText.capped("short…") == ("short…", false) && !PostgresCellText.looksCut("short…"))
    }

    /// O prazo de uma operação resolve uma vez só, com quem chegar primeiro (a troca do NSLock por Mutex não mudou isso).
    @Test func theDeadlineAnswersOnceWithWhoeverComesFirst() async throws {
        #expect(try await PostgresConnector.withDeadline(5) { 7 } == 7)
        await #expect(throws: PostgresConnector.Failure.timeout) {
            try await PostgresConnector.withDeadline(0.05) { try await Task.sleep(for: .seconds(5)); return 1 }
        }
        await #expect(throws: PostgresConnector.Failure.sql("boom")) {
            try await PostgresConnector.withDeadline(5) { () async throws -> Int in throw PostgresConnector.Failure.sql("boom") }
        }
    }

    // MARK: Paginação pela chave

    /// A página vizinha é pedida pela chave, sem `OFFSET`: `>` para a frente, `<` de trás para a frente, e a chave composta numa
    /// comparação de linha só, que o índice resolve direto.
    @Test func aKeyPageSeeksInsteadOfSkipping() {
        let one = PostgresSQL.selectKeyPage(schema: "public", table: "orders", columns: ["id", "note"], key: ["id"], position: .after(["100"]), limit: 101)
        #expect(one.hasSuffix(#" FROM "public"."orders" AS t WHERE t."id" > E'100' ORDER BY t."id" LIMIT 101"#), "\(one)")
        #expect(!one.contains("OFFSET"))
        let back = PostgresSQL.selectKeyPage(schema: "s", table: "t", columns: ["a"], key: ["seq", "tenant"], position: .before(["7", "x'y"]), limit: 51)
        #expect(back.hasSuffix(#" WHERE (t."seq", t."tenant") < (E'7', E'x''y') ORDER BY t."seq" DESC, t."tenant" DESC LIMIT 51"#), "\(back)")
        let last = PostgresSQL.selectKeyPage(schema: "s", table: "t", columns: ["a"], key: ["id"], position: .last, limit: 101)
        #expect(last.hasSuffix(#" AS t ORDER BY t."id" DESC LIMIT 101"#) && !last.contains("WHERE"))
        // A primeira página e um cursor que não casa com a chave: pelo offset, na ordem da chave.
        let first = PostgresSQL.selectKeyPage(schema: "s", table: "t", columns: ["a"], key: ["id"], position: .offset, limit: 101, offset: 0)
        #expect(first.hasSuffix(#" AS t ORDER BY t."id" LIMIT 101 OFFSET 0"#))
        let mismatched = PostgresSQL.selectKeyPage(schema: "s", table: "t", columns: ["a"], key: ["a", "b"], position: .after(["1"]), limit: 11, offset: 40)
        #expect(mismatched.hasSuffix(#" ORDER BY t."a", t."b" LIMIT 11 OFFSET 40"#) && !mismatched.contains("WHERE"))
    }

    /// O cursor é texto que veio do servidor e volta para o SQL: aspas e barras são dobradas dentro de `E'…'`, que o servidor lê
    /// do mesmo jeito com qualquer `standard_conforming_strings`.
    @Test func aCursorIsQuotedAsALiteral() {
        #expect(PostgresSQL.literal("abc") == "E'abc'")
        #expect(PostgresSQL.literal("it's") == "E'it''s'")
        #expect(PostgresSQL.literal(#"a\'; drop table x; --"#) == #"E'a\\''; drop table x; --'"#)
        #expect(PostgresSQL.literal("") == "E''")
    }

    /// Sem chave primária o cursor é o `ctid`, e a leitura é cercada por um trecho de blocos.
    @Test func aCtidPageReadsOneWindowOfBlocks() {
        let open = PostgresSQL.selectCtidPage(schema: "public", table: "log", columns: ["a"], from: 0, until: 64, limit: 101)
        #expect(open.hasSuffix(#"t.ctid::text AS "racky_ctid" FROM "public"."log" AS t WHERE t.ctid >= '(0,0)'::tid AND t.ctid < '(64,0)'::tid ORDER BY t.ctid LIMIT 101"#), "\(open)")
        let next = PostgresSQL.selectCtidPage(schema: "s", table: "t", columns: ["a"], after: PostgresTID(block: 12, offset: 34), until: 76, limit: 101)
        #expect(next.hasSuffix(#" WHERE t.ctid > '(12,34)'::tid AND t.ctid < '(76,0)'::tid ORDER BY t.ctid LIMIT 101"#))
        let back = PostgresSQL.selectCtidPage(schema: "s", table: "t", columns: ["a"], from: 9, before: PostgresTID(block: 12, offset: 1), descending: true, limit: 101)
        #expect(back.hasSuffix(#" WHERE t.ctid >= '(9,0)'::tid AND t.ctid < '(12,1)'::tid ORDER BY t.ctid DESC LIMIT 101"#))
    }

    /// Um `ctid` só é aceito com dígitos: o texto do cursor entra no SQL.
    @Test func aTIDIsDigitsOnly() {
        #expect(PostgresTID("(12,34)") == PostgresTID(block: 12, offset: 34) && PostgresTID("(0,1)")?.text == "(0,1)")
        for bad in ["", "12,34", "(12,34", "(12;34)", "(1,2,3)", "(-1,2)", "(1, 2)", "(1,2)'::tid or true --", "(١,2)", "(,1)", "(1234567890123,1)"] {
            #expect(PostgresTID(bad) == nil, "\(bad)")
        }
    }

    @Test func aCappedCountStopsAtTheCap() {
        #expect(PostgresSQL.cappedCount(schema: "public", table: "big", cap: 100_001) == #"SELECT count(*)::bigint FROM (SELECT 1 FROM "public"."big" LIMIT 100001) AS racky_count"#)
    }
}
