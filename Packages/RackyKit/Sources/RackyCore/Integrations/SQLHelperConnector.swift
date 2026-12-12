import Foundation
import RackyPlatform

/// Conector de MySQL/MariaDB, SQL Server e Oracle: um helper pequeno em Go (`racky-db`, em Contents/Helpers) que só roda enquanto
/// há um pedido. Cada chamada é um processo: o pedido (com a connection string, que tem a senha) vai em JSON no stdin, a resposta
/// volta em JSON no stdout e o processo sai. Nada fica aberto entre as chamadas; a senha nunca vai em argv nem em log.
public struct SQLHelperConnector: PostgresBrowsing {
    public typealias Failure = PostgresConnector.Failure

    /// Variável de ambiente que troca o helper (os testes apontam para um script falso).
    public static let helperEnvironmentKey = "RACKY_DB_HELPER"

    public let engine: SQLHelperEngine
    private let dsn: String
    private let helperOverride: URL?

    /// `dsn` é a URL canônica (`SQLConnectionSpec.url`).
    public init(engine: SQLHelperEngine, dsn: String, helper: URL? = nil) {
        self.engine = engine
        self.dsn = dsn
        self.helperOverride = helper
    }

    /// Onde está o helper: o override do ambiente, senão `Contents/Helpers/racky-db` do app (ou ao lado do executável, em dev).
    public static func locateHelper(environment: [String: String] = ProcessInfo.processInfo.environment, bundle: Bundle = .main) -> URL? {
        let fm = FileManager.default
        var candidates: [URL] = []
        if let path = environment[helperEnvironmentKey], !path.isEmpty { return fm.isExecutableFile(atPath: path) ? URL(fileURLWithPath: path) : nil }
        candidates.append(bundle.bundleURL.appendingPathComponent("Contents/Helpers/racky-db"))
        if let executable = bundle.executableURL {
            candidates.append(executable.deletingLastPathComponent().appendingPathComponent("../Helpers/racky-db").standardizedFileURL)
            candidates.append(executable.deletingLastPathComponent().appendingPathComponent("racky-db"))
        }
        return candidates.first { fm.isExecutableFile(atPath: $0.path) }
    }

    // MARK: PostgresBrowsing

    public func check() async throws { _ = try await send(Request(op: "check")) }

    public func schemas() async throws -> [String] { try await catalog().map(\.name) }

    public func tables(schema: String) async throws -> [PostgresTable] { try await catalog().first { $0.name == schema }?.tables ?? [] }

    public func catalog() async throws -> [PostgresSchema] {
        let response = try await send(Request(op: "catalog"))
        return (response.schemas ?? []).map { schema in
            PostgresSchema(name: schema.name, tables: schema.tables.map {
                PostgresTable(schema: schema.name, name: $0.name, isView: $0.isView, estimatedRows: $0.estimatedRows.map(Int.init))
            })
        }
    }

    public func columns(schema: String, table: String) async throws -> [PostgresColumn] {
        let response = try await send(Request(op: "columns", schema: schema, table: table))
        return (response.columns ?? []).map { PostgresColumn(name: $0.name, type: $0.type, nullable: $0.nullable, isKey: $0.isKey) }
    }

    public func rowCount(schema: String, table: String) async throws -> PostgresRowCount {
        let response = try await send(Request(op: "rowCount", schema: schema, table: table))
        guard let count = response.rowCount else { throw Failure.unreachable("the database helper answered without a count") }
        return PostgresRowCount(value: Int(count.value), exact: count.exact, atLeast: count.atLeast ?? false, unknown: count.unknown ?? false)
    }

    public func rows(schema: String, table: String, limit: Int, offset: Int, orderBy: [String]) async throws -> PostgresResult {
        let response = try await send(Request(op: "rows", schema: schema, table: table, limit: limit, offset: offset, orderBy: orderBy))
        return try result(response)
    }

    /// A ordem quem escolhe é o helper (a chave primária ou um índice único, na ordem do índice), e é ele que diz se dá para ir
    /// pela chave: por isso o pedido vai sem `orderBy`. `offset` segue junto para as tabelas em que não dá.
    public func page(schema: String, table: String, limit: Int, position: TablePosition, offset: Int, orderBy: [String]) async throws -> PostgresResult {
        var request = Request(op: "rows", schema: schema, table: table, limit: limit, offset: offset)
        switch position {
        case .offset: break
        case .after(let cursor): request.seek = "after"; request.cursor = cursor
        case .before(let cursor): request.seek = "before"; request.cursor = cursor
        case .last: request.seek = "last"
        }
        return try result(try await send(request))
    }

    public func query(sql: String, limit: Int) async throws -> PostgresResult {
        guard !sql.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { throw Failure.sql("Write a query first.") }
        return try result(try await send(Request(op: "query", limit: limit, sql: sql)))
    }

    private func result(_ response: Response) throws -> PostgresResult {
        guard let result = response.result else { throw Failure.unreachable("the database helper answered without rows") }
        // O helper corta as células do lado dele, marca com "…" e conta (`cutCells`); um helper antigo não conta, e aí vale a marca.
        let cut = result.cutCells ?? result.rows.reduce(0) { $0 + $1.count(where: { PostgresCellText.looksCut($0) }) }
        var page = PostgresResult(columns: result.columns, rows: result.rows, truncated: result.truncated, cutCells: cut)
        page.orderedBy = result.orderedBy ?? []
        page.unstableOrder = result.unstableOrder ?? false
        page.keyset = result.keyset ?? false
        if let first = result.firstKey, let last = result.lastKey, !first.isEmpty, !last.isEmpty { page.firstKey = first; page.lastKey = last }
        return page
    }

    // MARK: Protocolo (o mesmo JSON de helpers/racky-db/protocol.go)

    struct Request: Encodable {
        var op: String
        var engine = ""
        var dsn = ""
        var schema: String?
        var table: String?
        var limit: Int?
        var offset: Int?
        var orderBy: [String]?
        var sql: String?
        var timeoutSeconds: Double?
        /// Página pela chave: `after`, `before` ou `last`, com o cursor (`firstKey`/`lastKey`) de uma resposta anterior.
        var seek: String?
        var cursor: [String]?
    }

    struct Response: Decodable, Sendable {
        struct ErrorBody: Decodable, Sendable { var kind: String; var message: String }
        struct Table: Decodable, Sendable { var name: String; var isView: Bool; var estimatedRows: Int64? }
        struct Schema: Decodable, Sendable { var name: String; var tables: [Table] }
        struct Column: Decodable, Sendable { var name: String; var type: String; var nullable: Bool; var isKey: Bool }
        // Os campos opcionais são os que o helper só manda quando têm o que dizer (e que um helper antigo nem conhece).
        struct Count: Decodable, Sendable { var value: Int64; var exact: Bool; var unknown: Bool?; var atLeast: Bool? }
        struct Result: Decodable, Sendable {
            var columns: [String]; var rows: [[String]]; var truncated: Bool
            var cutCells: Int?
            var orderedBy: [String]?
            var unstableOrder: Bool?
            var keyset: Bool?
            var firstKey: [String]?
            var lastKey: [String]?
        }
        var ok: Bool
        var error: ErrorBody?
        var schemas: [Schema]?
        var columns: [Column]?
        var rowCount: Count?
        var result: Result?
    }

    /// O helper recebe um prazo um pouco menor que o do app, para ele mesmo responder "timeout" antes de o app desistir.
    static let helperDeadline = PostgresConnector.operationDeadline - 3

    /// Quantos segundos uma consulta roda antes de ser encerrada: no MySQL/MariaDB o próprio servidor a interrompe (os 20 s de
    /// `sessionSetup` em helpers/racky-db/ops.go); no SQL Server e no Oracle, o prazo do helper.
    public static func queryDeadlineSeconds(_ engine: SQLHelperEngine) -> Int {
        engine == .mysql ? 20 : Int(helperDeadline)
    }

    private func send(_ request: Request) async throws -> Response {
        guard let helper = helperOverride ?? Self.locateHelper() else {
            throw Failure.invalidConnectionString("The database helper (racky-db) is missing from this build of Racky.")
        }
        var request = request
        request.engine = engine.rawValue
        request.dsn = dsn
        request.timeoutSeconds = Self.helperDeadline
        let body = try JSONEncoder().encode(request)
        // A resposta (até megabytes de linhas) é decodificada dentro da tarefa do prazo, fora do ator de quem chamou (a tela).
        let decoded = try await PostgresConnector.withDeadline(PostgresConnector.operationDeadline) {
            try? JSONDecoder().decode(Response.self, from: try await HelperProcess.run(helper, stdin: body))
        }
        guard let response = decoded else {
            throw Failure.unreachable("the database helper stopped without an answer")
        }
        if response.ok { return response }
        throw Self.map(response.error)
    }

    static func map(_ error: Response.ErrorBody?) -> Failure {
        guard let error else { return .unreachable("the database helper reported a failure") }
        switch error.kind {
        case "unreachable": return .unreachable(error.message)
        case "auth": return .auth(error.message)
        case "tls": return .tls(error.message)
        case "timeout": return .timeout
        case "invalid": return .invalidConnectionString(error.message)
        default: return .sql(error.message)
        }
    }
}

/// Roda o helper uma vez pelo `ProcessRunner` (os pipes são dele): stdin com o pedido, stdout lido até o fim. Estourar o prazo ou
/// cancelar encerra o processo (SIGTERM e, 1 s depois, SIGKILL); se o app sair no meio, o helper para sozinho no prazo que recebeu
/// no pedido (`timeoutSeconds`) ou antes, ao escrever num stdout que ninguém mais lê.
private enum HelperProcess {
    /// Teto da resposta: 1.000 linhas com células de até 20.000 caracteres cabem com folga; acima disso o pedido falha com uma frase.
    static let maxAnswerBytes = 256 * 1024 * 1024

    static func run(_ helper: URL, stdin: Data) async throws -> Data {
        // Ambiente mínimo: o helper não precisa de nada do ambiente do app.
        var request = ProcessRequest(
            executable: helper, arguments: [], environment: ["PATH": "/usr/bin:/bin", "HOME": NSHomeDirectory()],
            timeout: .seconds(PostgresConnector.operationDeadline), maxOutputBytes: maxAnswerBytes, stdin: stdin)
        request.inheritsEnvironment = false
        let output: ProcessOutput
        do {
            output = try await ProcessRunner.run(request)
        } catch ProcessRunnerError.timedOut, ProcessRunnerError.cancelled {
            throw PostgresConnector.Failure.timeout
        } catch {
            throw PostgresConnector.Failure.unreachable("the database helper could not start")
        }
        if output.truncated { throw PostgresConnector.Failure.sql("The result is too large to show. Select fewer columns or rows.") }
        return output.stdout
    }
}
