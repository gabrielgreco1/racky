import Foundation
import RackyCore
import RackyProtocol
import RackyStore

// Conexões Postgres de verdade (PostgreSQL, RDS, Supabase): a connection string fica no cofre, o conector lê (só leitura) e a área
// Data mostra schemas, tabelas, linhas e SQL no lugar dos dados de exemplo. Tudo aqui é leitura; erros viram texto na tela.

/// Última leitura do catálogo (schemas e tabelas) de uma conexão.
public struct PostgresCatalogState: Equatable, Sendable {
    public var schemas: [PostgresSchema]?
    public var error: String?
    public var loading = false
}

/// Última leitura de uma tabela aberta: colunas com tipos, a página atual e o total.
public struct PostgresTableState: Equatable, Sendable {
    public var columns: [PostgresColumn] = []
    public var rows: [[String]] = []
    /// A página que `rows` mostra (pode não ser mais a pedida: a leitura da nova ainda não voltou).
    public var page = 0
    /// Total de linhas, quando se sabe (`totalKnown`). Views nunca são contadas, e uma contagem que falha ou demora não impede de
    /// ler as linhas: o total fica desconhecido.
    public var total = 0
    public var totalKnown = false
    /// O total é uma estimativa do servidor (tabela grande).
    public var approximate = false
    /// A última leitura veio com mais linhas depois dela: há próxima página, diga o total o que disser.
    public var hasMore = false
    /// Alguma célula desta página foi cortada no tamanho máximo.
    public var cutCells = false
    public var error: String?
    public var loading = false
    public var loaded = false
}

enum PostgresStarter {
    /// O primeiro SQL de uma consulta nova: o que o banco tem, na sintaxe de cada um.
    static func query(for kind: DataConnectionKind?) -> String {
        switch kind {
        case .mysql:
            return """
                select table_schema, table_name, table_type
                from information_schema.tables
                where table_schema not in ('mysql', 'information_schema', 'performance_schema', 'sys')
                order by 1, 2
                limit 50;
                """
        case .sqlServer:
            return """
                select top 50 table_schema, table_name, table_type
                from information_schema.tables
                order by 1, 2;
                """
        case .oracle:
            return """
                select owner, table_name
                from all_tables
                where owner = user
                order by 1, 2
                fetch first 50 rows only
                """
        default: return query
        }
    }

    static let query = """
        select table_schema, table_name, table_type
        from information_schema.tables
        where table_schema not in ('pg_catalog', 'information_schema')
        order by 1, 2
        limit 50;
        """
}

extension DataHubController {
    /// Linhas por página da grade de uma tabela de verdade.
    static let livePageSize = 100
    /// Linhas que uma consulta SQL devolve no máximo.
    static let liveQueryLimit = 1_000

    /// A conexão é uma das salvas, do tipo Postgres/Supabase (as de exemplo continuam com dados de exemplo).
    func isLivePostgres(_ connection: String?) -> Bool {
        guard let connection else { return false }
        return saved.contains { $0.id == connection && $0.kind.speaksLiveSQL } || computerDatabase(connection) != nil
    }

    /// A conexão fala o dialeto do Postgres (tem `ctid`, `::text`); as do helper (MySQL, SQL Server, Oracle) não.
    func isPostgresDialect(_ connection: String) -> Bool {
        computerDatabase(connection) != nil || saved.contains { $0.id == connection && $0.kind.speaksPostgres }
    }

    func starterQuery(for connection: String?) -> String {
        PostgresStarter.query(for: saved.first { $0.id == connection }?.kind)
    }

    /// O conector de uma conexão salva: lê a string do cofre. O erro diz se ela não existe, se não decifra ou se foi o Keychain que
    /// negou a chave do cofre (aí nada se perdeu e não há o que remover).
    func postgresBrowser(for connection: String) async throws -> any PostgresBrowsing {
        if let database = computerDatabase(connection) {
            do { return postgresFactory(try PostgresConnectionInfo(parsing: database.connectionString)) } catch {
                throw PostgresConnector.Failure.invalidConnectionString(error.description)
            }
        }
        let missing = String(localized: "The connection string is not in the vault. Remove the connection and add it again.", bundle: .module)
        guard let entry = saved.first(where: { $0.id == connection }), let secretID = entry.secretID, let vault else {
            throw PostgresConnector.Failure.invalidConnectionString(missing)
        }
        let text: String
        do { text = try await vault.reveal(id: secretID).text } catch {
            throw PostgresConnector.Failure.invalidConnectionString(Self.vaultMessage(error, missing: missing))
        }
        if let engine = entry.kind.helperEngine { return sqlHelperFactory(engine, text) }
        do {
            return postgresFactory(try PostgresConnectionInfo(parsing: text))
        } catch {
            throw PostgresConnector.Failure.invalidConnectionString(error.description)
        }
    }

    static func describe(_ error: Error) -> String {
        if let failure = error as? PostgresConnector.Failure { return failure.description }
        return error.localizedDescription
    }

    // MARK: Conectar

    /// Testa a connection string (`SELECT 1` numa transação só de leitura) e, se responder, guarda a string no cofre e a conexão no app.
    func savePostgres(_ form: ConnectForm, kind: DataConnectionKind) async -> Bool {
        let browser: any PostgresBrowsing
        let address: String
        var secret = form.secret ?? ""
        if let engine = kind.helperEngine {
            // MySQL, SQL Server, Oracle: a URL canônica (com a senha) é o segredo; o helper recebe a mesma.
            do {
                let pasted = form.url.trimmingCharacters(in: .whitespacesAndNewlines)
                let spec = pasted.isEmpty
                    ? try SQLConnectionSpec(engine: engine, hostField: form.host ?? "", user: form.user ?? "", password: secret, database: form.database ?? "")
                    : try SQLConnectionSpec(parsing: pasted, engine: engine)
                secret = spec.url
                address = spec.displayAddress
                browser = sqlHelperFactory(engine, spec.url)
            } catch {
                connectError = error.description
                return false
            }
        } else {
            do {
                let info = try PostgresConnectionInfo(parsing: secret)
                address = info.displayAddress
                browser = postgresFactory(info)
            } catch {
                connectError = error.description
                return false
            }
        }
        guard let vault else {
            connectError = String(localized: "The secure vault is not available, so the connection string cannot be stored.", bundle: .module)
            return false
        }
        connectBusy = true
        defer { connectBusy = false }
        do {
            try await browser.check()
        } catch {
            connectError = Self.describe(error)
            return false
        }
        let id = "conn-\(UUID().uuidString.lowercased().prefix(8))"
        let name = form.name.isEmpty ? kind.title : form.name
        let secretID: UUID
        do {
            secretID = try await vault.create(NewSecret(
                name: "\(name) · \(kind.title) connection (\(id))", value: secret, kind: .envVar, delivery: .sidecarOnly,
                note: String(localized: "Data connection credential: only Racky reads it, never an agent's terminal.", bundle: .module))).id
        } catch {
            connectError = String(localized: "The connection string could not be stored in the vault.", bundle: .module)
            return false
        }
        saved.append(SavedConnection(id: id, kind: kind, name: name, url: address, auth: .connectionString, secretID: secretID))
        try? await store?.setUIState(Self.savedKey, saved)
        rebuildConnections()
        connecting = nil
        connectError = nil
        showingConnect = false
        expanded.insert(id)
        await loadCatalog(id)
        return true
    }

    // MARK: Catálogo

    /// Lê schemas e tabelas (com linhas estimadas) e os põe na árvore do explorer.
    func loadCatalog(_ connection: String, openFirstSchema: Bool = true) async {
        guard isLivePostgres(connection) else { return }
        var state = catalogs[connection] ?? PostgresCatalogState()
        guard !state.loading else { return }
        state.loading = true
        catalogs[connection] = state
        if health[connection] == nil { health[connection] = .checking }
        rebuildConnections()
        do {
            // O cofre e o servidor juntos têm prazo: nada deixa a conexão em "Reading schemas…" para sempre.
            let schemas = try await PostgresConnector.withDeadline(PostgresConnector.operationDeadline + 5) { [self] in
                try await postgresBrowser(for: connection).catalog()
            }
            state.schemas = schemas
            state.error = nil
            health[connection] = .ok(String(localized: "\(schemas.reduce(0) { $0 + $1.tables.count }) tables", bundle: .module))
            // Os schemas que têm tabelas abrem sozinhos; "public" primeiro por já vir na frente.
            if openFirstSchema, let first = schemas.first(where: { !$0.tables.isEmpty }) { expanded.insert("\(connection)/\(first.name)") }
        } catch {
            state.error = Self.describe(error)
            health[connection] = ConnectionHealth(postgres: error)
        }
        state.loading = false
        catalogs[connection] = state
        rebuildConnections()
    }

    /// Os nós da árvore de uma conexão: schemas → tabelas e views, com o número de linhas ao lado.
    func postgresChildren(of connection: SavedConnection) -> [DataNode] {
        (catalogs[connection.id]?.schemas ?? []).map { schema in
            DataNode(
                id: "\(connection.id)/\(schema.name)", kind: .schema, name: schema.name,
                children: schema.tables.map { table in
                    DataNode(id: "\(connection.id)/\(schema.name)/\(table.name)", kind: table.isView ? .view : .table, name: table.name, size: table.estimatedRows)
                })
        }
    }

    func catalogTable(_ connection: String, schema: String, name: String) -> PostgresTable? {
        catalogs[connection]?.schemas?.first { $0.name == schema }?.tables.first { $0.name == name }
    }

    // MARK: Tabela

    /// Lê a página atual da tabela (e, na primeira vez, as colunas e depois o total).
    ///
    /// Cada clique em Next/Prev começa a sua leitura, numa conexão nova, e elas podem voltar fora de ordem. Só a leitura mais nova
    /// de cada tabela escreve o resultado: a de uma página que o usuário já deixou é jogada fora (antes a grade podia ficar com as
    /// linhas de uma página sob o rótulo de outra).
    func loadTable(_ object: DataObject) async {
        guard case .table(let connection, let schema, let name) = object, isLivePostgres(connection) else { return }
        let load = (tableLoads[object] ?? 0) + 1
        tableLoads[object] = load
        var state = tableStates[object] ?? PostgresTableState()
        state.loading = true
        tableStates[object] = state
        let page = tablePage(object)
        let isView = catalogTable(connection, schema: schema, name: name)?.isView ?? false
        do {
            let browser = try await postgresBrowser(for: connection)
            if state.columns.isEmpty { state.columns = try await browser.columns(schema: schema, table: name) }
            // Páginas estáveis: pela chave primária; sem ela, pelo `ctid` (tabelas; uma view não tem).
            let keys = state.columns.filter(\.isKey).map(\.name)
            let order = keys.isEmpty ? (isView || !isPostgresDialect(connection) ? [] : ["ctid"]) : keys
            let result = try await browser.rows(schema: schema, table: name, limit: Self.livePageSize, offset: page * Self.livePageSize, orderBy: order)
            // Uma leitura que chegou tarde não escreve nada, mas quem a esperava ainda espera o total (abaixo) como as outras.
            if var latest = current(object, page: page, load: load) {
                // O total (e o que mais outra leitura tenha escrito enquanto esta esperava) fica como está.
                tableShown[object] = load
                latest.columns = state.columns
                latest.rows = result.rows
                latest.page = page
                latest.hasMore = result.truncated
                latest.cutCells = result.cutCells > 0
                latest.loaded = true
                latest.error = nil
                latest.loading = false
                tableStates[object] = latest
            }
        } catch {
            guard var latest = current(object, page: page, load: load) else { return }
            latest.error = Self.describe(error)
            latest.loading = false
            tableStates[object] = latest
            return
        }
        // As linhas já estão na tela; o total vem depois e só de tabelas (contar uma view roda a consulta inteira dela).
        if !isView { await loadTotal(object, connection: connection, schema: schema, name: name) }
    }

    /// O estado onde a leitura `load` da página `page` pode escrever, ou `nil` se ela chegou tarde: a página pedida já é outra
    /// (Next/Prev depressa), uma leitura mais nova já está na tela, ou a conexão foi removida. Sem isto as linhas de uma página
    /// apareciam sob o rótulo de outra.
    private func current(_ object: DataObject, page: Int, load: Int) -> PostgresTableState? {
        guard tablePage(object) == page, load > (tableShown[object] ?? 0) else { return nil }
        return tableStates[object]
    }

    /// Pergunta o total uma vez por tabela aberta. Uma contagem lenta (tabela grande nunca analisada) ou que falha deixa o total
    /// desconhecido; as linhas continuam na tela e a paginação segue pelo "há mais linhas" de cada leitura.
    private func loadTotal(_ object: DataObject, connection: String, schema: String, name: String) async {
        // Uma contagem já em andamento (outra leitura da mesma tabela a começou): esta espera a mesma, não pergunta de novo.
        if let running = tableCounting[object] { return await running.value }
        guard tableStates[object]?.totalKnown == false, !tableCounted.contains(object) else { return }
        let task = Task { [weak self] in
            let count = try? await self?.postgresBrowser(for: connection).rowCount(schema: schema, table: name)
            guard let self else { return }
            tableCounting[object] = nil
            guard tableStates[object] != nil else { return }  // a conexão foi removida enquanto contava
            tableCounted.insert(object)
            guard let count else { return }
            tableStates[object]?.total = count.value
            tableStates[object]?.approximate = !count.exact
            tableStates[object]?.totalKnown = true
        }
        tableCounting[object] = task
        await task.value
    }

    /// A grade de uma tabela: a de verdade (conexão salva) ou a de exemplo.
    func tableGrid(_ object: DataObject) -> DataGrid {
        guard isLivePostgres(object.connectionID) else { return DataHubFixtures.grid(for: object, page: tablePage(object)) }
        let state = tableStates[object] ?? PostgresTableState()
        return DataGrid(
            columns: state.columns.map { .init(name: $0.name, type: $0.type, key: $0.isKey, nullable: $0.nullable) }, rows: state.rows, total: state.total)
    }

    func pageCount(for object: DataObject) -> Int {
        guard isLivePostgres(object.connectionID) else { return DataHubFixtures.pageCount(for: object) }
        let total = tableStates[object]?.total ?? 0
        return max(Int((Double(total) / Double(Self.livePageSize)).rounded(.up)), 1)
    }

    /// O rodapé da grade de uma tabela de verdade: as linhas na tela, o total quando se sabe (uma estimativa aparece como
    /// estimativa, também no número de páginas) e o aviso de células cortadas.
    func tableFooter(_ object: DataObject) -> String {
        let state = tableStates[object] ?? PostgresTableState()
        let page = state.page
        let first = state.rows.isEmpty ? 0 : page * Self.livePageSize + 1
        let last = page * Self.livePageSize + state.rows.count
        let pages = pageCount(for: object).formatted()
        var text: String
        // As próprias linhas desmentem o total (estatística velha, ou linhas que entraram depois da contagem): ele não é mostrado.
        let contradicted = last > state.total || (state.hasMore && last >= state.total)
        if !state.totalKnown || contradicted {
            text = String(localized: "Rows \(first)–\(last) · page \(page + 1)", bundle: .module)
        } else if state.approximate {
            text = String(localized: "Rows \(first)–\(last) of about \(state.total.formatted()) · page \(page + 1) of about \(pages)", bundle: .module)
        } else {
            text = String(localized: "Rows \(first)–\(last) of \(state.total.formatted()) · page \(page + 1) of \(pages)", bundle: .module)
        }
        if state.cutCells { text += " · " + Self.cutCellsNote }
        return text
    }

    static var cutCellsNote: String {
        String(localized: "values longer than \(PostgresSQL.maxCellCharacters.formatted()) characters are cut (they end in …)", bundle: .module)
    }

    /// Dá para ir à página seguinte? Numa tabela de verdade quem manda é a última leitura: se vieram mais linhas depois da página,
    /// há próxima, mesmo que o total (uma estimativa que pode estar velha) diga que acabou; uma página incompleta é a última. Só
    /// quando a leitura não sabe dizer (página cheia, sem a marca) é que o total decide.
    func canPageForward(_ object: DataObject) -> Bool {
        let page = tablePage(object)
        guard isLivePostgres(object.connectionID) else { return page + 1 < pageCount(for: object) }
        guard let state = tableStates[object], state.loaded else { return false }
        // A página pedida ainda está sendo lida: só o total conhecido diz se há outra depois dela (cliques rápidos em Next).
        guard state.page == page else { return state.totalKnown && page + 1 < pageCount(for: object) }
        // A página na tela é a pedida: vale o que a leitura dela disse (ela pede uma linha a mais para saber). O total, que pode ser
        // uma estimativa velha, não decide.
        return state.hasMore
    }

    /// Total de linhas de uma tabela aberta (a barra de localização).
    func rowTotal(_ object: DataObject) -> (total: Int?, approximate: Bool) {
        guard isLivePostgres(object.connectionID) else { return (DataHubFixtures.grid(for: object).total, false) }
        // Sem total lido (ainda, ou porque não dá para saber): a estimativa do catálogo, se houver; `nil` = desconhecido.
        if let state = tableStates[object], state.totalKnown { return (state.total, state.approximate) }
        return (catalogTable(object)?.estimatedRows, true)
    }

    private func catalogTable(_ object: DataObject) -> PostgresTable? {
        guard case .table(let c, let schema, let name) = object else { return nil }
        return catalogTable(c, schema: schema, name: name)
    }

    // MARK: SQL

    /// Roda o SQL do editor numa transação só de leitura (até 1.000 linhas, 15 s no servidor).
    func runQuery(_ object: DataObject) async {
        guard case .query(let connection, _) = object, isLivePostgres(connection), !queryBusy.contains(object) else { return }
        queryBusy.insert(object)
        defer { queryBusy.remove(object) }
        let started = ContinuousClock.now
        do {
            let browser = try await postgresBrowser(for: connection)
            let result = try await browser.query(sql: queryText[object] ?? "", limit: Self.liveQueryLimit)
            let elapsed = started.duration(to: .now)
            let ms = Int(elapsed.components.seconds * 1_000 + elapsed.components.attoseconds / 1_000_000_000_000_000)
            queryResult[object] = (DataGrid(columns: result.columns.map { .init(name: $0, type: "") }, rows: result.rows, total: result.rows.count), ms)
            queryErrors[object] = nil
            if result.cutCells > 0 { queryCutCells.insert(object) } else { queryCutCells.remove(object) }
            if result.truncated { queryTruncated.insert(object) } else { queryTruncated.remove(object) }
        } catch {
            queryResult[object] = nil
            queryErrors[object] = Self.describe(error)
            queryTruncated.remove(object)
            queryCutCells.remove(object)
        }
    }

    /// Esquece o que se leu de uma conexão removida.
    func forgetPostgres(_ connection: String) {
        catalogs[connection] = nil
        health[connection] = nil
        for object in tableStates.keys where object.connectionID == connection {
            tableStates[object] = nil; tablePages[object] = nil; tableLoads[object] = nil; tableShown[object] = nil; tableCounted.remove(object)
        }
        for object in Array(queryResult.keys) where object.connectionID == connection { queryResult[object] = nil }
        for object in Array(queryErrors.keys) where object.connectionID == connection { queryErrors[object] = nil }
        for object in Array(queryText.keys) where object.connectionID == connection { queryText[object] = nil }
    }
}
