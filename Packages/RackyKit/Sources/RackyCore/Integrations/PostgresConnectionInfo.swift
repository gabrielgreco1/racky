import Foundation

/// Como falar com um Postgres: host, porta, usuário, senha, banco e o modo de TLS. Vem de uma connection string
/// (`postgresql://user:pass@host:port/db?sslmode=require`) ou de campos soltos. Serve para PostgreSQL puro, RDS e Supabase.
/// A connection string inteira é segredo (tem a senha): `displayAddress` é a parte que pode aparecer na tela.
public struct PostgresConnectionInfo: Sendable, Equatable {
    /// Igual ao `sslmode` do libpq. Sem `sslmode` na string, o padrão é `require` (TLS sempre); `disable` só se vier explícito.
    public enum SSLMode: String, Sendable, Equatable, CaseIterable {
        case disable, allow, prefer, require
        case verifyCA = "verify-ca"
        case verifyFull = "verify-full"
    }

    public enum ParseError: Error, Equatable, Sendable, CustomStringConvertible {
        case empty
        case notPostgres
        case placeholder
        case missingHost
        case missingUser
        case badPort(String)
        case badSSLMode(String)

        public var description: String {
            switch self {
            case .empty: "Paste the connection string."
            case .notPostgres: "The connection string must start with postgresql:// (or postgres://)."
            case .placeholder: "The connection string still has a [placeholder]: replace it with the real value (usually the database password)."
            case .missingHost: "The connection string has no host."
            case .missingUser: "The connection string has no user."
            case .badPort(let port): "The port \"\(port)\" is not a number."
            case .badSSLMode(let mode): "sslmode=\(mode) is not one of disable, allow, prefer, require, verify-ca, verify-full."
            }
        }
    }

    public var host: String
    public var port: Int
    public var user: String
    public var password: String?
    public var database: String
    public var sslMode: SSLMode

    public init(host: String, port: Int = 5432, user: String, password: String?, database: String = "postgres", sslMode: SSLMode = .require) {
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.database = database
        self.sslMode = sslMode
    }

    /// Lê `postgresql://user:pass@host:port/db?sslmode=…`. Usuário, senha e banco vêm com percent-encoding; uma senha com `@` sem
    /// escapar também é aceita (o último `@` separa as credenciais do host).
    public init(parsing text: String) throws(ParseError) {
        var rest = Substring(text.trimmingCharacters(in: .whitespacesAndNewlines))
        guard !rest.isEmpty else { throw .empty }
        let lowered = rest.lowercased()
        if lowered.hasPrefix("postgresql://") { rest = rest.dropFirst("postgresql://".count) }
        else if lowered.hasPrefix("postgres://") { rest = rest.dropFirst("postgres://".count) }
        else { throw .notPostgres }
        // Os modelos de documentação trazem [YOUR-PASSWORD] ou [ref]: nenhum valor real tem colchetes (fora IPv6 no host).
        if rest.range(of: #"\[[A-Za-z][A-Za-z0-9 _-]*\]"#, options: .regularExpression) != nil { throw .placeholder }

        var queryText = ""
        if let q = rest.firstIndex(of: "?") {
            queryText = String(rest[rest.index(after: q)...])
            rest = rest[..<q]
        }
        var authority = rest
        var path = Substring("")
        // O primeiro `/` depois do último `@` abre o caminho (o banco).
        let search = rest.lastIndex(of: "@").map { rest.index(after: $0) } ?? rest.startIndex
        if let slash = rest[search...].firstIndex(of: "/") {
            authority = rest[..<slash]
            path = rest[rest.index(after: slash)...]
        }
        var hostPort = authority
        var user = ""
        var password: String?
        if let at = authority.lastIndex(of: "@") {
            let info = authority[..<at]
            hostPort = authority[authority.index(after: at)...]
            if let colon = info.firstIndex(of: ":") {
                user = String(info[..<colon])
                let raw = String(info[info.index(after: colon)...])
                password = raw.removingPercentEncoding ?? raw
            } else {
                user = String(info)
            }
            user = user.removingPercentEncoding ?? user
        }
        var host = String(hostPort)
        var port = 5432
        if hostPort.hasPrefix("[") {
            // IPv6: [::1]:5432
            guard let close = hostPort.firstIndex(of: "]") else { throw .missingHost }
            host = String(hostPort[hostPort.index(after: hostPort.startIndex)..<close])
            let after = hostPort[hostPort.index(after: close)...]
            if after.hasPrefix(":") {
                guard let p = Int(after.dropFirst()), (1...65_535).contains(p) else { throw .badPort(String(after.dropFirst())) }
                port = p
            }
        } else if let colon = hostPort.lastIndex(of: ":") {
            host = String(hostPort[..<colon])
            let raw = String(hostPort[hostPort.index(after: colon)...])
            guard let p = Int(raw), (1...65_535).contains(p) else { throw .badPort(raw) }
            port = p
        }
        guard !host.isEmpty else { throw .missingHost }
        guard !user.isEmpty else { throw .missingUser }

        var mode = SSLMode.require
        for pair in queryText.split(separator: "&") {
            let kv = pair.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
            guard kv.count == 2, kv[0].lowercased() == "sslmode" else { continue }
            let value = String(kv[1]).removingPercentEncoding ?? String(kv[1])
            guard let parsed = SSLMode(rawValue: value.lowercased()) else { throw .badSSLMode(value) }
            mode = parsed
        }
        let database = String(path).removingPercentEncoding ?? String(path)
        self.init(host: host, port: port, user: user, password: password, database: database.isEmpty ? user : database, sslMode: mode)
    }

    /// O que dá para mostrar sem segredo: `host:porta/banco`.
    public var displayAddress: String { "\(host):\(port)/\(database)" }
}

/// De onde uma página de tabela começa. Com uma chave (primária, índice único, `ctid`), a página vizinha é pedida pela chave da
/// linha da ponta (o cursor que veio na página anterior) e o servidor vai direto a ela; sem chave, só resta pular linhas.
public enum TablePosition: Sendable, Equatable {
    /// Pula as linhas do `offset` do pedido (0 = a primeira página).
    case offset
    /// As linhas depois da linha com este cursor (o `lastKey` de uma página).
    case after([String])
    /// As linhas antes da linha com este cursor (o `firstKey` de uma página).
    case before([String])
    /// A última página da tabela, sem contar as linhas dela.
    case last
}

/// Endereço físico de uma linha do Postgres, `(bloco,posição)`: o cursor das tabelas sem chave primária.
public struct PostgresTID: Sendable, Equatable {
    public var block: Int64
    public var offset: Int

    public init(block: Int64, offset: Int) { self.block = block; self.offset = offset }

    /// Lê `(12,34)`. Só dígitos: o texto volta para o SQL, então nada além disso é aceito.
    public init?(_ text: String) {
        guard text.hasPrefix("("), text.hasSuffix(")") else { return nil }
        let parts = text.dropFirst().dropLast().split(separator: ",", omittingEmptySubsequences: false)
        guard parts.count == 2, parts.allSatisfy({ !$0.isEmpty && $0.count <= 12 && $0.allSatisfy(\.isASCIIDigit) }),
            let block = Int64(parts[0]), let offset = Int(parts[1])
        else { return nil }
        self.init(block: block, offset: offset)
    }

    public var text: String { "(\(block),\(offset))" }
}

extension Character {
    fileprivate var isASCIIDigit: Bool { isASCII && isNumber }
}

/// O SQL que o conector manda, em funções puras (testáveis sem servidor).
public enum PostgresSQL {
    /// Tempo máximo de cada comando no servidor.
    public static let statementTimeoutMilliseconds = 15_000

    /// `"nome"` com as aspas internas dobradas: o nome entra no SQL sem poder escapar dele.
    public static func quoteIdentifier(_ name: String) -> String {
        "\"" + name.replacingOccurrences(of: "\"", with: "\"\"") + "\""
    }

    /// Tudo que roda numa transação só de leitura: `BEGIN READ ONLY`, o limite de tempo, o comando e `ROLLBACK`. Nada grava.
    public static func readOnlyScript(_ statements: [String]) -> [String] {
        ["BEGIN READ ONLY", "SET LOCAL statement_timeout = \(statementTimeoutMilliseconds)"] + statements + ["ROLLBACK"]
    }

    /// Tira espaços e `;` do fim (o protocolo aceita um comando só; vários na mesma linha são recusados pelo servidor).
    public static func clean(_ sql: String) -> String {
        var text = sql.trimmingCharacters(in: .whitespacesAndNewlines)
        while text.hasSuffix(";") {
            text.removeLast()
            text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return text
    }

    /// Quanto de uma célula chega ao app (o mesmo teto do helper `racky-db`): o resto fica no servidor.
    public static let maxCellCharacters = 20_000
    /// Quanto um resultado inteiro ocupa no máximo; passou disso, a leitura para e o resultado sai marcado como cortado.
    public static let maxResultBytes = 32 * 1024 * 1024

    /// Uma página da tabela com todas as colunas como texto (`col::text`), na ordem pedida (a chave primária; sem ela, `ctid`). Cada
    /// coluna vem com um caractere além do teto: é por ele que o app sabe que cortou (um jsonb de megabytes não atravessa a rede).
    public static func selectPage(schema: String, table: String, columns: [String], limit: Int, offset: Int, orderBy: [String]) -> String {
        let list = columns.isEmpty ? "*" : columns.map {
            "left(t.\(quoteIdentifier($0))::text, \(maxCellCharacters + 1)) AS \(quoteIdentifier($0))"
        }.joined(separator: ", ")
        var sql = "SELECT \(list) FROM \(quoteIdentifier(schema)).\(quoteIdentifier(table)) AS t"
        // `t.` ordena pela coluna original: sem ele o ORDER BY pegava o apelido em texto e o id 101 vinha depois do 19.
        if !orderBy.isEmpty { sql += " ORDER BY " + orderBy.map { "t." + quoteIdentifier($0) }.joined(separator: ", ") }
        return sql + " LIMIT \(max(limit, 1)) OFFSET \(max(offset, 0))"
    }

    public static func exactCount(schema: String, table: String) -> String {
        "SELECT count(*)::bigint FROM \(quoteIdentifier(schema)).\(quoteIdentifier(table))"
    }

    /// Conta no máximo `cap` linhas: numa tabela enorme que o servidor nunca analisou (sem estimativa), contar tudo levava o prazo
    /// inteiro e o total ficava desconhecido; assim a resposta vem logo e diz "pelo menos `cap`".
    public static func cappedCount(schema: String, table: String, cap: Int) -> String {
        "SELECT count(*)::bigint FROM (SELECT 1 FROM \(quoteIdentifier(schema)).\(quoteIdentifier(table)) LIMIT \(max(cap, 1))) AS racky_count"
    }

    // MARK: Paginação pela chave

    /// Um texto como literal que o servidor lê do mesmo jeito com qualquer `standard_conforming_strings`: `E'…'`, com `\` e `'`
    /// dobrados. Sem tipo: o servidor dá a ele o tipo da coluna com que é comparado (`t."id" > E'100'` compara inteiros).
    public static func literal(_ text: String) -> String {
        "E'" + text.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "'", with: "''") + "'"
    }

    private static func cellList(_ columns: [String]) -> String {
        columns.map { "left(t.\(quoteIdentifier($0))::text, \(maxCellCharacters + 1)) AS \(quoteIdentifier($0))" }.joined(separator: ", ")
    }

    /// Uma página na ordem da chave `key` (as colunas da chave primária, na ordem do índice), sem pular linhas: `after` começa logo
    /// depois da chave dada (`(k1, k2) > (…)`, que o índice resolve direto), `before` lê de trás para a frente as que vêm antes e
    /// `last` as do fim da tabela. Com `OFFSET`, a página 10.000 fazia o servidor ler e jogar fora um milhão de linhas antes dela.
    /// `before` e `last` vêm em ordem decrescente: quem lê desvira. Um cursor que não casa com a chave vira `offset`.
    public static func selectKeyPage(
        schema: String, table: String, columns: [String], key: [String], position: TablePosition, limit: Int, offset: Int = 0
    ) -> String {
        let keys = key.map { "t." + quoteIdentifier($0) }
        var sql = "SELECT \(cellList(columns)) FROM \(quoteIdentifier(schema)).\(quoteIdentifier(table)) AS t"
        func compare(_ cursor: [String], _ op: String) -> String {
            let values = cursor.map(literal)
            return keys.count == 1 ? " WHERE \(keys[0]) \(op) \(values[0])" : " WHERE (\(keys.joined(separator: ", "))) \(op) (\(values.joined(separator: ", ")))"
        }
        let ascending = " ORDER BY " + keys.joined(separator: ", ")
        let descending = " ORDER BY " + keys.map { $0 + " DESC" }.joined(separator: ", ")
        switch position {
        case .after(let cursor) where cursor.count == keys.count && !keys.isEmpty:
            sql += compare(cursor, ">") + ascending
        case .before(let cursor) where cursor.count == keys.count && !keys.isEmpty:
            sql += compare(cursor, "<") + descending
        case .last where !keys.isEmpty:
            sql += descending
        default:
            return sql + (keys.isEmpty ? "" : ascending) + " LIMIT \(max(limit, 1)) OFFSET \(max(offset, 0))"
        }
        return sql + " LIMIT \(max(limit, 1))"
    }

    /// Nome da coluna extra com o `ctid` de cada linha (a última do resultado; o conector a tira antes de devolver as linhas).
    public static let ctidColumn = "racky_ctid"

    /// Uma página de uma tabela sem chave primária, na ordem física (`ctid`), lendo só um trecho de blocos: `after`/`from` e
    /// `before`/`until` cercam o trecho e o servidor vai direto a ele (TID range scan, PostgreSQL 14+). Sem a cerca, `ORDER BY ctid`
    /// ordenava a tabela inteira a cada página, até para abrir a primeira.
    ///   - `after`: só linhas depois deste `ctid`; `from`: só do bloco `from` em diante.
    ///   - `before`: só linhas antes deste `ctid`; `until`: só até o bloco `until` (exclusive).
    public static func selectCtidPage(
        schema: String, table: String, columns: [String], after: PostgresTID? = nil, from: Int64? = nil, before: PostgresTID? = nil,
        until: Int64? = nil, descending: Bool = false, limit: Int
    ) -> String {
        var list = cellList(columns)
        list += (list.isEmpty ? "" : ", ") + "t.ctid::text AS \(quoteIdentifier(ctidColumn))"
        var clauses: [String] = []
        if let after { clauses.append("t.ctid > '\(after.text)'::tid") }
        if let from { clauses.append("t.ctid >= '\(PostgresTID(block: max(from, 0), offset: 0).text)'::tid") }
        if let before { clauses.append("t.ctid < '\(before.text)'::tid") }
        if let until { clauses.append("t.ctid < '\(PostgresTID(block: max(until, 0), offset: 0).text)'::tid") }
        var sql = "SELECT \(list) FROM \(quoteIdentifier(schema)).\(quoteIdentifier(table)) AS t"
        if !clauses.isEmpty { sql += " WHERE " + clauses.joined(separator: " AND ") }
        return sql + " ORDER BY t.ctid\(descending ? " DESC" : "") LIMIT \(max(limit, 1))"
    }

    /// `integer` → `int4`, `timestamp with time zone` → `timestamptz`…: os nomes curtos que a grade já entende.
    public static func shortType(_ type: String) -> String {
        let table: [(String, String)] = [
            ("timestamp with time zone", "timestamptz"), ("timestamp without time zone", "timestamp"),
            ("time with time zone", "timetz"), ("time without time zone", "time"),
            ("character varying", "varchar"), ("character", "bpchar"), ("double precision", "float8"), ("integer", "int4"),
            ("bigint", "int8"), ("smallint", "int2"), ("boolean", "bool"), ("real", "float4"),
        ]
        for (long, short) in table where type == long || type.hasPrefix(long + "(") || type.hasPrefix(long + "[") {
            return short + type.dropFirst(long.count)
        }
        return type
    }
}
