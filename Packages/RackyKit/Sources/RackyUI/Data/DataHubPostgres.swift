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
    /// Há linhas antes desta página (numa tabela paginada pela chave; nas outras vale o número da página).
    public var hasPrevious = false
    /// Onde a página na tela está na tabela.
    public var place = TablePlace()
    /// A chave da primeira e da última linha na tela: com elas a página vizinha é pedida direto ao índice, sem pular linhas.
    /// `nil` = esta tabela só pagina pulando linhas (view, tabela sem chave).
    public var firstKey: [String]?
    public var lastKey: [String]?
    /// Sem ordem estável (view, tabela sem chave): entre uma página e outra, linhas podem se repetir ou faltar.
    public var unstableOrder = false
    /// O total é um piso: a contagem parou num teto ("pelo menos 100.000").
    public var atLeast = false
    /// A contagem não terminou a tempo e o servidor não tem estimativa.
    public var countUnknown = false
    /// Alguma célula desta página foi cortada no tamanho máximo.
    public var cutCells = false
    public var error: String?
    public var loading = false
    public var loaded = false
}

/// Onde uma página de tabela está: a posição pedida ao conector e o que se sabe do lugar dela.
public struct TablePlace: Equatable, Sendable {
    public var position: TablePosition = .offset
    /// Linhas antes da página, quando se sabe (`nil` depois de ir direto ao fim: ninguém contou o que vem antes).
    public var start: Int? = 0
    /// Linhas depois da página, quando a conta é a partir do fim.
    public var fromEnd: Int?
    /// O offset que o conector usa se não der para ir pela chave.
    public var fallback = 0

    public init(position: TablePosition = .offset, start: Int? = 0, fromEnd: Int? = nil, fallback: Int? = nil) {
        self.position = position; self.start = start; self.fromEnd = fromEnd; self.fallback = fallback ?? start ?? 0
    }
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

    /// A posição pedida de uma tabela (a que a próxima leitura busca).
    func requestedPlace(_ object: DataObject) -> TablePlace {
        tablePlaces[object] ?? TablePlace(start: tablePage(object) * Self.livePageSize)
    }

    /// Lê a página pedida da tabela (e, na primeira vez, as colunas e depois o total).
    ///
    /// Com uma chave (primária, índice único, `ctid`), a página vizinha é pedida pela chave da linha da ponta e o servidor vai
    /// direto a ela; pular linhas (`OFFSET`) só fica para o que não tem chave (views, tabelas sem índice único fora do Postgres).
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
        let place = requestedPlace(object)
        let isView = catalogTable(connection, schema: schema, name: name)?.isView ?? false
        do {
            let browser = try await postgresBrowser(for: connection)
            if state.columns.isEmpty { state.columns = try await browser.columns(schema: schema, table: name) }
            // Para quem só sabe pular linhas: pela chave primária; sem ela, pelo `ctid` (tabelas; uma view não tem).
            let keys = state.columns.filter(\.isKey).map(\.name)
            let order = keys.isEmpty ? (isView || !isPostgresDialect(connection) ? [] : ["ctid"]) : keys
            let result = try await browser.page(
                schema: schema, table: name, limit: Self.livePageSize, position: place.position, offset: place.fallback, orderBy: order)
            // Uma leitura que chegou tarde não escreve nada, mas quem a esperava ainda espera o total (abaixo) como as outras.
            if var latest = current(object, place: place, load: load) {
                tableShown[object] = load
                latest.columns = state.columns
                latest.loading = false
                latest.error = nil
                if result.keyset, result.rows.isEmpty, latest.loaded, place.position != .last {
                    // Não havia mais linhas daquele lado (apagadas depois da página anterior): a página na tela fica.
                    if case .after = place.position {
                        latest.hasMore = false
                    } else {
                        // Nada antes dela: a página na tela é a primeira.
                        latest.hasPrevious = false
                        latest.place.start = 0
                        latest.page = 0
                    }
                    tableStates[object] = latest
                    show(latest.place, for: object)
                } else if case .before = place.position, result.keyset, !result.truncated, result.rows.count < Self.livePageSize {
                    // Voltando, chegou ao começo com uma página incompleta: a primeira página inteira, alinhada.
                    tableStates[object] = latest
                    show(TablePlace(), for: object)
                    return await loadTable(object)
                } else {
                    // O total (e o que mais outra leitura tenha escrito enquanto esta esperava) fica como está.
                    apply(result, at: place, to: &latest)
                    tableStates[object] = latest
                    show(latest.place, for: object)
                }
            }
        } catch {
            guard var latest = current(object, place: place, load: load) else { return }
            latest.error = Self.describe(error)
            latest.loading = false
            tableStates[object] = latest
            // As linhas na tela continuam sendo as da página anterior: o próximo clique parte dela.
            if latest.loaded { show(latest.place, for: object) }
            return
        }
        // As linhas já estão na tela; o total vem depois e só de tabelas (contar uma view roda a consulta inteira dela).
        if !isView { await loadTotal(object, connection: connection, schema: schema, name: name) }
    }

    /// Escreve uma página lida no estado da tabela: as linhas, os cursores e o que a leitura disse do lugar dela.
    private func apply(_ result: PostgresResult, at place: TablePlace, to state: inout PostgresTableState) {
        var shown = place
        // O conector não foi pela chave (não há uma que sirva): a página lida é a do offset.
        if !result.keyset { shown = TablePlace(start: place.fallback) }
        switch shown.position {
        case .offset:
            state.hasPrevious = (shown.start ?? 0) > 0
            state.hasMore = result.truncated
        case .after:
            state.hasPrevious = true
            state.hasMore = result.truncated
            shown.fromEnd = shown.fromEnd.map { result.truncated ? max($0 - result.rows.count, 0) : 0 }
        case .before:
            state.hasPrevious = result.truncated
            state.hasMore = true
            if !result.truncated { shown.start = 0 }
        case .last:
            state.hasPrevious = result.truncated
            state.hasMore = false
            shown.fromEnd = 0
            shown.start = result.truncated ? nil : 0
        }
        state.rows = result.rows
        state.place = shown
        state.page = (shown.start ?? 0) / Self.livePageSize
        state.firstKey = result.firstKey
        state.lastKey = result.lastKey
        state.unstableOrder = result.unstableOrder
        state.cutCells = result.cutCells > 0
        state.loaded = true
    }

    /// Faz de `place` a posição pedida (a que está na tela, depois de uma leitura).
    private func show(_ place: TablePlace, for object: DataObject) {
        tablePlaces[object] = place
        if let start = place.start { tablePages[object] = start / Self.livePageSize }
    }

    /// O estado onde a leitura `load` da posição `place` pode escrever, ou `nil` se ela chegou tarde: a posição pedida já é outra
    /// (Next/Prev depressa), uma leitura mais nova já está na tela, ou a conexão foi removida. Sem isto as linhas de uma página
    /// apareciam sob o rótulo de outra.
    private func current(_ object: DataObject, place: TablePlace, load: Int) -> PostgresTableState? {
        guard requestedPlace(object) == place, load > (tableShown[object] ?? 0) else { return nil }
        return tableStates[object]
    }

    /// Next, Prev, First e Last da grade. Numa tabela com chave, a posição nova sai da página que está na tela (a chave da linha
    /// da ponta); nas outras, do número da página, como sempre. Devolve `false` quando não há para onde ir.
    func movePage(_ object: DataObject, to move: String) -> Bool {
        let size = Self.livePageSize
        let state = tableStates[object] ?? PostgresTableState()
        let seekable = state.loaded && state.firstKey != nil && state.lastKey != nil
        let page = tablePage(object)
        var place: TablePlace
        switch move {
        case "next":
            guard canPageForward(object) else { return false }
            if seekable, let cursor = state.lastKey {
                let start = state.place.start.map { $0 + state.rows.count }
                place = TablePlace(position: .after(cursor), start: start, fromEnd: state.place.fromEnd, fallback: (state.place.start ?? 0) + state.rows.count)
            } else {
                place = TablePlace(start: (page + 1) * size)
            }
        case "prev":
            guard canPageBack(object) else { return false }
            if seekable, let cursor = state.firstKey {
                // A segunda página volta para a primeira pelo começo: sai alinhada e custa o mesmo.
                if let start = state.place.start, start <= size {
                    place = TablePlace()
                } else {
                    place = TablePlace(
                        position: .before(cursor), start: state.place.start.map { $0 - size },
                        fromEnd: state.place.fromEnd.map { $0 + state.rows.count }, fallback: max((state.place.start ?? 0) - size, 0))
                }
            } else {
                place = TablePlace(start: max(page - 1, 0) * size)
            }
        case "first":
            place = TablePlace()
        case "last":
            // Sem chave, o fim da tabela só se alcança pulando todas as linhas: fica para o Next (ou uma consulta).
            guard canJumpToEnd(object) else { return false }
            place = TablePlace(position: .last, start: nil, fromEnd: 0, fallback: state.place.start ?? 0)
        default:
            return false
        }
        guard place != requestedPlace(object) || state.error != nil else { return false }
        tablePlaces[object] = place
        if let start = place.start { tablePages[object] = start / size }
        return true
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
            // A contagem falhou, ou o servidor não soube dizer (não terminou a tempo e não há estimativa): "0" seria mentira.
            guard let count, !count.unknown else { tableStates[object]?.countUnknown = true; return }
            tableStates[object]?.total = count.value
            tableStates[object]?.approximate = !count.exact && !count.atLeast
            tableStates[object]?.atLeast = count.atLeast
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
    /// estimativa, um piso como piso, também no número de páginas), o aviso de tabela sem ordem estável e o de células cortadas.
    func tableFooter(_ object: DataObject) -> String {
        let state = tableStates[object] ?? PostgresTableState()
        var text = state.place.start.map { rowsFromStart(state, start: $0, pages: pageCount(for: object).formatted()) } ?? rowsFromEnd(state)
        if state.unstableOrder { text += " · " + Self.unstableOrderNote }
        if state.cutCells { text += " · " + Self.cutCellsNote }
        return text
    }

    private func rowsFromStart(_ state: PostgresTableState, start: Int, pages: String) -> String {
        let page = start / Self.livePageSize
        let first = state.rows.isEmpty ? 0 : start + 1
        let last = start + state.rows.count
        // As próprias linhas desmentem o total (estatística velha, ou linhas que entraram depois da contagem): ele não é mostrado.
        let contradicted = last > state.total || (state.hasMore && last >= state.total && !state.atLeast)
        if !state.totalKnown || contradicted {
            return String(localized: "Rows \(first)–\(last) · page \(page + 1)", bundle: .module)
        } else if state.atLeast {
            return String(localized: "Rows \(first)–\(last) of at least \(state.total.formatted()) · page \(page + 1)", bundle: .module)
        } else if state.approximate {
            return String(localized: "Rows \(first)–\(last) of about \(state.total.formatted()) · page \(page + 1) of about \(pages)", bundle: .module)
        }
        return String(localized: "Rows \(first)–\(last) of \(state.total.formatted()) · page \(page + 1) of \(pages)", bundle: .module)
    }

    /// A página foi alcançada a partir do fim (Last e os Prev depois dele): ninguém contou as linhas de antes, então os números
    /// são contados do fim, a menos que o total seja exato.
    private func rowsFromEnd(_ state: PostgresTableState) -> String {
        let count = state.rows.count
        let fromEnd = state.place.fromEnd ?? 0
        if state.totalKnown, !state.approximate, !state.atLeast, state.total - fromEnd - count >= 0 {
            let last = state.total - fromEnd
            return String(localized: "Rows \(count == 0 ? 0 : last - count + 1)–\(last) of \(state.total.formatted())", bundle: .module)
        }
        let rows: String
        if fromEnd > 0 {
            rows = String(localized: "Rows \(fromEnd + 1)–\(fromEnd + count) from the end", bundle: .module)
        } else {
            rows = count == 1 ? String(localized: "The last row", bundle: .module) : String(localized: "The last \(count) rows", bundle: .module)
        }
        guard state.totalKnown else { return rows }
        return state.atLeast
            ? String(localized: "\(rows) of at least \(state.total.formatted())", bundle: .module)
            : String(localized: "\(rows) of about \(state.total.formatted())", bundle: .module)
    }

    static var cutCellsNote: String {
        String(localized: "values longer than \(PostgresSQL.maxCellCharacters.formatted()) characters are cut (they end in …)", bundle: .module)
    }

    static var unstableOrderNote: String {
        String(localized: "no stable order, so pages may repeat or skip rows", bundle: .module)
    }

    /// Dá para ir à página seguinte? Numa tabela de verdade quem manda é a última leitura: se vieram mais linhas depois da página,
    /// há próxima, mesmo que o total (uma estimativa que pode estar velha) diga que acabou; uma página incompleta é a última. Só
    /// quando a leitura não sabe dizer (página cheia, sem a marca) é que o total decide.
    func canPageForward(_ object: DataObject) -> Bool {
        let page = tablePage(object)
        guard isLivePostgres(object.connectionID) else { return page + 1 < pageCount(for: object) }
        guard let state = tableStates[object], state.loaded else { return false }
        // Paginada pela chave: a próxima página sai da que está na tela, e foi a leitura dela que disse se há mais.
        if state.lastKey != nil { return state.hasMore }
        // A página pedida ainda está sendo lida: só o total conhecido diz se há outra depois dela (cliques rápidos em Next).
        guard state.page == page else { return state.totalKnown && page + 1 < pageCount(for: object) }
        // A página na tela é a pedida: vale o que a leitura dela disse (ela pede uma linha a mais para saber). O total, que pode ser
        // uma estimativa velha, não decide.
        return state.hasMore
    }

    func canPageBack(_ object: DataObject) -> Bool {
        guard isLivePostgres(object.connectionID), let state = tableStates[object], state.loaded, state.firstKey != nil else { return tablePage(object) > 0 }
        return state.hasPrevious
    }

    /// Dá para ir direto à última página? Só pela chave (lendo o índice de trás para a frente); sem ela seria pular a tabela inteira.
    func canJumpToEnd(_ object: DataObject) -> Bool {
        guard isLivePostgres(object.connectionID), let state = tableStates[object], state.loaded else { return false }
        return state.firstKey != nil && state.lastKey != nil && state.hasMore
    }

    /// Por que o botão Last está apagado, quando é porque a tabela não tem chave (e não porque já é a última página).
    func jumpToEndNote(_ object: DataObject) -> String? {
        guard isLivePostgres(object.connectionID), let state = tableStates[object], state.loaded, state.lastKey == nil, state.hasMore else { return nil }
        return String(localized: "This table has no key to jump by. Use Next, or run a query with a filter.", bundle: .module)
    }

    /// Total de linhas de uma tabela aberta (a barra de localização).
    func rowTotal(_ object: DataObject) -> (total: Int?, approximate: Bool) {
        guard isLivePostgres(object.connectionID) else { return (DataHubFixtures.grid(for: object).total, false) }
        // Sem total lido (ainda, ou porque não dá para saber): a estimativa do catálogo, se houver; `nil` = desconhecido.
        if let state = tableStates[object], state.totalKnown { return (state.total, state.approximate) }
        return (catalogTable(object)?.estimatedRows, true)
    }

    /// O total como a barra de localização o escreve: exato, "about" (estimativa do servidor), "at least" (a contagem parou num
    /// teto) ou "row count unknown" (o servidor não soube dizer). `nil` = nada a dizer (uma view, ou a contagem ainda não voltou).
    func rowTotalLabel(_ object: DataObject) -> String? {
        let rows = rowTotal(object)
        let state = tableStates[object]
        guard let total = rows.total else {
            return state?.countUnknown == true ? String(localized: "row count unknown", bundle: .module) : nil
        }
        if state?.totalKnown == true, state?.atLeast == true { return String(localized: "at least \(total.formatted()) rows", bundle: .module) }
        return rows.approximate ? String(localized: "about \(total.formatted()) rows", bundle: .module) : String(localized: "\(total.formatted()) rows", bundle: .module)
    }

    private func catalogTable(_ object: DataObject) -> PostgresTable? {
        guard case .table(let c, let schema, let name) = object else { return nil }
        return catalogTable(c, schema: schema, name: name)
    }

    // MARK: SQL

    /// Roda o SQL do editor numa transação só de leitura (até 1.000 linhas). É aqui que o usuário ordena e filtra uma tabela de
    /// conexão, e ordenar ou filtrar por uma coluna sem índice lê a tabela inteira: a execução tem prazo no servidor, pode ser
    /// parada (`stopQuery`) e, enquanto roda, a tela diz o prazo. Quando ela para no prazo ou pelo usuário, as linhas da execução
    /// anterior continuam na tela, marcadas como anteriores.
    func runQuery(_ object: DataObject) async {
        guard case .query(let connection, _) = object, isLivePostgres(connection), !queryBusy.contains(object) else { return }
        queryBusy.insert(object)
        let sql = queryText[object] ?? ""
        let started = ContinuousClock.now
        let task = Task { [weak self] () throws -> PostgresResult in
            guard let self else { throw CancellationError() }
            return try await postgresBrowser(for: connection).query(sql: sql, limit: Self.liveQueryLimit)
        }
        queryTasks[object] = task
        defer {
            queryBusy.remove(object)
            queryTasks[object] = nil
        }
        do {
            let result = try await task.value
            let elapsed = started.duration(to: .now)
            let ms = Int(elapsed.components.seconds * 1_000 + elapsed.components.attoseconds / 1_000_000_000_000_000)
            queryResult[object] = (DataGrid(columns: result.columns.map { .init(name: $0, type: "") }, rows: result.rows, total: result.rows.count), ms)
            queryErrors[object] = nil
            queryStale.remove(object)
            if result.cutCells > 0 { queryCutCells.insert(object) } else { queryCutCells.remove(object) }
            if result.truncated { queryTruncated.insert(object) } else { queryTruncated.remove(object) }
        } catch {
            let stopped = task.isCancelled || error is CancellationError
            let timedOut = (error as? PostgresConnector.Failure) == .timeout
            guard stopped || timedOut else {
                // O servidor recusou a consulta: não há o que mostrar dela, só o motivo.
                queryResult[object] = nil
                queryErrors[object] = Self.describe(error)
                queryTruncated.remove(object)
                queryCutCells.remove(object)
                queryStale.remove(object)
                return
            }
            var message = stopped
                ? String(localized: "You stopped the query.", bundle: .module)
                : String(
                    localized: "The query was stopped after \(queryDeadlineSeconds(connection)) seconds. A sort or filter on a column with no index reads the whole table: add a LIMIT, filter on an indexed column, or sort by the key.",
                    bundle: .module)
            if queryResult[object] != nil {
                queryStale.insert(object)
                message += " " + String(localized: "The rows below are from the previous run.", bundle: .module)
            }
            queryErrors[object] = message
        }
    }

    /// Para a consulta em andamento: quem espera a resposta desiste agora, a conexão (ou o helper) é encerrada e o servidor
    /// interrompe o comando, no máximo no prazo dele. `false` = não havia nada rodando.
    @discardableResult
    func stopQuery(_ object: DataObject) -> Bool {
        guard let task = queryTasks[object] else { return false }
        task.cancel()
        return true
    }

    /// Quantos segundos o servidor deixa uma consulta do editor rodar antes de encerrá-la.
    func queryDeadlineSeconds(_ connection: String) -> Int {
        if isPostgresDialect(connection) { return PostgresSQL.statementTimeoutMilliseconds / 1_000 }
        return SQLHelperConnector.queryDeadlineSeconds(saved.first { $0.id == connection }?.kind.helperEngine ?? .sqlserver)
    }

    /// O aviso que fica na tela enquanto a consulta roda.
    func queryRunningNote(_ object: DataObject) -> String? {
        guard case .query(let connection, _) = object, isLivePostgres(connection) else { return nil }
        return String(
            localized: "Running. It stops by itself after \(queryDeadlineSeconds(connection)) seconds: a sort or filter on a column with no index reads the whole table.",
            bundle: .module)
    }

    /// Esquece o que se leu de uma conexão removida.
    func forgetPostgres(_ connection: String) {
        catalogs[connection] = nil
        health[connection] = nil
        for object in tableStates.keys where object.connectionID == connection {
            tableStates[object] = nil; tablePages[object] = nil; tablePlaces[object] = nil; tableLoads[object] = nil; tableShown[object] = nil
            tableCounted.remove(object)
        }
        for object in Array(queryResult.keys) where object.connectionID == connection { queryResult[object] = nil }
        for object in Array(queryErrors.keys) where object.connectionID == connection { queryErrors[object] = nil }
        for object in Array(queryText.keys) where object.connectionID == connection { queryText[object] = nil }
        for object in Array(queryTasks.keys) where object.connectionID == connection { queryTasks[object]?.cancel() }
        queryStale = queryStale.filter { $0.connectionID != connection }
    }
}
