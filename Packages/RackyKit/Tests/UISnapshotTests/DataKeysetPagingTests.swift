import AppKit
import Foundation
import RackyCore
import RackyPlatform
import RackyProtocol
import RackyStore
import SwiftUI
import Testing

@testable import RackyUI

/// Tabelas muito grandes na área Data, com um banco falso que pagina pela chave como os conectores de verdade: Next e Prev pedem a
/// página vizinha pela chave da linha da ponta (nunca pulando linhas), Last lê o fim, o rodapé diz o que se sabe do total e da
/// ordem, e uma consulta do editor pode ser parada sem perder as linhas da execução anterior.
@MainActor
@Suite(.serialized, .offscreenAppKit) struct DataKeysetPagingTests {
    nonisolated final class Database: PostgresBrowsing, @unchecked Sendable {
        /// As chaves das linhas da tabela, em ordem.
        var ids = (1...250).map { $0 * 10 }
        /// `false` = uma view: sem chave, só pulando linhas, sem ordem estável.
        var keyed = true
        var count: Result<PostgresRowCount, PostgresConnector.Failure> = .success(PostgresRowCount(value: 250, exact: true))
        var estimate: Int? = nil
        var requests: [String] = []
        var failNextPage = false
        var pageDelay = Duration.zero
        var queryDelay = Duration.zero
        var queryFailure: PostgresConnector.Failure?
        var queries = 0

        func check() async throws {}
        func schemas() async throws -> [String] { ["public"] }
        func tables(schema: String) async throws -> [PostgresTable] { try await catalog().first?.tables ?? [] }
        func catalog() async throws -> [PostgresSchema] {
            [PostgresSchema(name: "public", tables: [PostgresTable(schema: "public", name: "events", isView: false, estimatedRows: estimate)])]
        }
        func columns(schema: String, table: String) async throws -> [PostgresColumn] {
            [PostgresColumn(name: "id", type: "int8", nullable: false, isKey: keyed), PostgresColumn(name: "city", type: "text", nullable: true, isKey: false)]
        }
        func rowCount(schema: String, table: String) async throws -> PostgresRowCount { try count.get() }
        func rows(schema: String, table: String, limit: Int, offset: Int, orderBy: [String]) async throws -> PostgresResult {
            try await page(schema: schema, table: table, limit: limit, position: .offset, offset: offset, orderBy: orderBy)
        }
        func page(schema: String, table: String, limit: Int, position: TablePosition, offset: Int, orderBy: [String]) async throws -> PostgresResult {
            if failNextPage { failNextPage = false; throw PostgresConnector.Failure.timeout }
            var slice: ArraySlice<Int>
            var more: Bool
            var keyset = false
            switch keyed ? position : .offset {
            case .offset:
                requests.append("offset \(offset)")
                slice = ids.dropFirst(offset).prefix(limit)
                more = offset + limit < ids.count
            case .after(let cursor):
                requests.append("after \(cursor.joined(separator: ","))")
                let rest = ids.filter { $0 > Int(cursor[0]) ?? 0 }
                (slice, more, keyset) = (rest.prefix(limit), rest.count > limit, true)
            case .before(let cursor):
                requests.append("before \(cursor.joined(separator: ","))")
                let rest = ids.filter { $0 < Int(cursor[0]) ?? 0 }
                (slice, more, keyset) = (rest.suffix(limit), rest.count > limit, true)
            case .last:
                requests.append("last")
                (slice, more, keyset) = (ids.suffix(limit), ids.count > limit, true)
            }
            if pageDelay > .zero { try await Task.sleep(for: pageDelay) }
            var result = PostgresResult(columns: ["id", "city"], rows: slice.map { ["\($0)", "Austin"] }, truncated: more)
            if keyed {
                result.orderedBy = ["id"]
                result.keyset = keyset
                result.firstKey = slice.first.map { ["\($0)"] }
                result.lastKey = slice.last.map { ["\($0)"] }
            } else {
                result.unstableOrder = true
            }
            return result
        }
        func query(sql: String, limit: Int) async throws -> PostgresResult {
            queries += 1
            if queryDelay > .zero { try await Task.sleep(for: queryDelay) }
            if let queryFailure { throw queryFailure }
            return PostgresResult(columns: ["n"], rows: [["\(queries)"], ["x"]])
        }
    }

    struct Rig {
        let hub: DataHubController
        let registry: ActionRegistry
        let database: Database
        let fixture: DatasetsFixture
        let table: DataObject
        func remove() { fixture.remove() }
        func footer() -> String { hub.tableFooter(table) }
        func firstID() -> String? { hub.tableStates[table]?.rows.first?.first }
        func go(_ move: String) async throws -> String? { try await registry.perform(.dataTablePage, .select(move)).message }
    }

    private func make(_ prepare: (Database) -> Void = { _ in }) async throws -> Rig {
        let fixture = try await DatasetsFixture.make(automation: false)
        let hub = DataHubController(datasets: fixture.controller, demo: false)
        let database = Database()
        prepare(database)
        hub.postgresFactory = { _ in database }
        await hub.attach(store: fixture.store, vault: SecretVault(store: fixture.store, keyring: VaultKeyring(backend: InMemoryMasterKeyBackend())))
        let registry = ActionRegistry(flags: SliceFlags(current: .slice4), surface: FakeSurface())
        try hub.register(in: registry)
        _ = try await registry.perform(.dataConnectStart, .select("postgres"))
        _ = try await registry.perform(.dataConnectSave, .set(DataPostgresConnectionTests.form))
        let table = DataObject.table(connection: try #require(hub.saved.first).id, schema: "public", name: "events")
        _ = try await registry.perform(.dataOpen, .select(table.key))
        await hub.loadTable(table)
        database.requests.removeAll()
        return Rig(hub: hub, registry: registry, database: database, fixture: fixture, table: table)
    }

    // MARK: Parte 1: pela chave

    /// Next e Prev numa tabela com chave pedem a página vizinha pela chave da última e da primeira linha na tela. Nenhuma leitura
    /// pula linhas, e a volta à primeira página sai alinhada.
    @Test func nextAndPrevFollowTheKeyInsteadOfSkippingRows() async throws {
        let rig = try await make(); defer { rig.remove() }
        #expect(rig.footer() == "Rows 1–100 of 250 · page 1 of 3" && !rig.hub.canPageBack(rig.table) && rig.hub.canPageForward(rig.table))
        #expect(try await rig.go("next") == "2")
        #expect(rig.footer() == "Rows 101–200 of 250 · page 2 of 3" && rig.firstID() == "1010")
        #expect(try await rig.go("next") == "3")
        #expect(rig.footer() == "Rows 201–250 of 250 · page 3 of 3" && rig.firstID() == "2010")
        #expect(!rig.hub.canPageForward(rig.table) && rig.hub.canPageBack(rig.table) && !rig.hub.canJumpToEnd(rig.table))
        #expect(try await rig.go("next") == "3", "there is no page after the last")
        #expect(try await rig.go("prev") == "2")
        #expect(rig.footer() == "Rows 101–200 of 250 · page 2 of 3" && rig.firstID() == "1010")
        #expect(try await rig.go("prev") == "1")
        #expect(rig.footer() == "Rows 1–100 of 250 · page 1 of 3" && rig.firstID() == "10")
        #expect(rig.database.requests == ["after 1000", "after 2000", "before 2010", "offset 0"], "\(rig.database.requests)")
    }

    /// Last lê o fim da tabela de uma vez. Com o total exato o rodapé numera as linhas; com uma estimativa ou sem total, conta a
    /// partir do fim, porque ninguém contou as linhas de antes. Voltando até o começo, a primeira página sai inteira e alinhada.
    @Test func lastGoesStraightToTheEndAndCountsFromThere() async throws {
        let rig = try await make(); defer { rig.remove() }
        #expect(rig.hub.canJumpToEnd(rig.table) && rig.hub.jumpToEndNote(rig.table) == nil)
        #expect(try await rig.go("last") == "last")
        #expect(rig.database.requests == ["last"])
        #expect(rig.footer() == "Rows 151–250 of 250" && rig.firstID() == "1510")
        #expect(!rig.hub.canPageForward(rig.table) && rig.hub.canPageBack(rig.table))
        #expect(try await rig.go("prev") == "last")
        #expect(rig.footer() == "Rows 51–150 of 250" && rig.firstID() == "510")
        // Só restam 50 linhas antes: em vez de uma página pela metade, a primeira página.
        #expect(try await rig.go("prev") == "1")
        #expect(rig.footer() == "Rows 1–100 of 250 · page 1 of 3" && rig.firstID() == "10")
        #expect(rig.database.requests == ["last", "before 1510", "before 510", "offset 0"], "\(rig.database.requests)")
        #expect(try await rig.go("last") == "last")
        #expect(try await rig.go("first") == "1")
        #expect(rig.footer() == "Rows 1–100 of 250 · page 1 of 3")

        let estimated = try await make { $0.count = .success(PostgresRowCount(value: 240, exact: false)) }; defer { estimated.remove() }
        #expect(estimated.footer() == "Rows 1–100 of about 240 · page 1 of about 3")
        _ = try await estimated.go("last")
        #expect(estimated.footer() == "The last 100 rows of about 240")
        _ = try await estimated.go("prev")
        #expect(estimated.footer() == "Rows 101–200 from the end of about 240")
        _ = try await estimated.go("next")
        #expect(estimated.footer() == "The last 100 rows of about 240" && estimated.firstID() == "1510")

        let uncounted = try await make { $0.count = .failure(.timeout) }; defer { uncounted.remove() }
        _ = try await uncounted.go("last")
        #expect(uncounted.footer() == "The last 100 rows")
    }

    /// Uma view (ou tabela sem chave fora do Postgres) só pagina pulando linhas: o rodapé avisa que as páginas podem repetir ou
    /// pular linhas, e Last não finge: fica apagado e diz por quê, em vez de pular a tabela inteira.
    @Test func aTableWithNoKeySaysItsPagesMayRepeatOrSkip() async throws {
        let rig = try await make { $0.keyed = false }; defer { rig.remove() }
        #expect(rig.footer() == "Rows 1–100 of 250 · page 1 of 3 · no stable order, so pages may repeat or skip rows")
        #expect(!rig.hub.canJumpToEnd(rig.table) && rig.hub.jumpToEndNote(rig.table)?.contains("no key") == true)
        await #expect(throws: (any Error).self) { try await rig.go("last") }
        #expect(try await rig.go("next") == "2")
        #expect(rig.footer().hasPrefix("Rows 101–200 of 250 · page 2 of 3") && rig.hub.canPageBack(rig.table))
        #expect(try await rig.go("prev") == "1")
        #expect(rig.database.requests == ["offset 100", "offset 0"], "\(rig.database.requests)")
    }

    /// O total que o servidor deu é dito como ele é: um piso ("at least"), ou desconhecido, nunca um número inventado.
    @Test func aFloorAndAnUnknownCountAreSaidAsSuch() async throws {
        let floor = try await make {
            $0.ids = Array(1...450)
            $0.count = .success(PostgresRowCount(value: 300, exact: false, atLeast: true))
        }
        defer { floor.remove() }
        #expect(floor.hub.rowTotalLabel(floor.table) == "at least 300 rows")
        #expect(floor.footer() == "Rows 1–100 of at least 300 · page 1")
        for _ in 0..<3 { _ = try await floor.go("next") }
        // As linhas passaram do piso: ele não é mais mostrado como total.
        #expect(floor.footer() == "Rows 301–400 · page 4" && floor.hub.canPageForward(floor.table))
        _ = try await floor.go("last")
        #expect(floor.footer() == "The last 100 rows of at least 300")

        let unknown = try await make { $0.count = .success(PostgresRowCount(value: 0, exact: false, unknown: true)) }; defer { unknown.remove() }
        #expect(unknown.hub.rowTotalLabel(unknown.table) == "row count unknown")
        #expect(unknown.footer() == "Rows 1–100 · page 1" && unknown.hub.canPageForward(unknown.table))

        let failed = try await make { $0.count = .failure(.timeout) }; defer { failed.remove() }
        #expect(failed.hub.rowTotalLabel(failed.table) == "row count unknown")
        let estimated = try await make { $0.count = .failure(.timeout); $0.estimate = 120 }; defer { estimated.remove() }
        #expect(estimated.hub.rowTotalLabel(estimated.table) == "about 120 rows", "the catalog estimate still answers")
    }

    /// Linhas apagadas depois da página lida, e uma leitura que falha: a página na tela fica, e o próximo clique parte dela.
    @Test func thePageOnScreenStaysWhenTheNextOneIsEmptyOrFails() async throws {
        let rig = try await make(); defer { rig.remove() }
        _ = try await rig.go("next")
        rig.database.ids.removeAll { $0 > 2000 }
        _ = try await rig.go("next")
        #expect(rig.firstID() == "1010" && rig.hub.tableStates[rig.table]?.rows.count == 100, "an empty page must not replace the rows")
        #expect(!rig.hub.canPageForward(rig.table) && rig.hub.tableStates[rig.table]?.error == nil)

        rig.database.failNextPage = true
        _ = try await rig.go("prev")
        #expect(rig.hub.tableStates[rig.table]?.error != nil && rig.firstID() == "1010")
        _ = try await rig.go("prev")
        #expect(rig.hub.tableStates[rig.table]?.error == nil && rig.firstID() == "10" && rig.footer().hasPrefix("Rows 1–100"))
    }

    /// Dois cliques depressa em Next numa tabela com chave pedem uma página só: a seguinte sai da que está na tela, e o rótulo
    /// nunca fica na frente das linhas.
    @Test func aFastSecondNextWaitsForThePageOnScreen() async throws {
        let rig = try await make(); defer { rig.remove() }
        rig.database.pageDelay = .milliseconds(200)
        let first = Task { try await rig.go("next") }
        for _ in 0..<200 where rig.database.requests.isEmpty { try await Task.sleep(for: .milliseconds(5)) }
        _ = try await rig.go("next")
        _ = try await first.value
        #expect(rig.database.requests == ["after 1000"], "\(rig.database.requests)")
        #expect(rig.footer() == "Rows 101–200 of 250 · page 2 of 3" && rig.firstID() == "1010", "\(rig.footer())")
    }

    /// A grade de uma tabela de verdade tem os quatro botões, cada um com o seu argumento.
    @Test func thePagerHasFirstAndLast() async throws {
        let rig = try await make(); defer { rig.remove() }
        let elements = UIElementStore()
        let view = LiveTableData(hub: rig.hub, object: rig.table, page: 0).environment(\.actionRegistry, rig.registry).environment(\.elementStore, elements)
        let host = NSHostingView(rootView: view.frame(width: 720, height: 480))
        host.frame = NSRect(x: 0, y: 0, width: 720, height: 480)
        host.layoutSubtreeIfNeeded()
        try await Task.sleep(for: .milliseconds(80))
        let snapshot = elements.snapshot()
        let ids: [A11yID] = [.dataTablePageFirst, .dataTablePagePrev, .dataTablePageNext, .dataTablePageLast]
        #expect(ids.map { snapshot.find($0)?.argument } == ["first", "prev", "next", "last"].map { .select($0) })
    }

    // MARK: Parte 3: o editor de SQL

    private func openQuery(_ rig: Rig) async throws -> DataObject {
        let query = rig.hub.newQuery(on: try #require(rig.table.connectionID))
        _ = try await rig.registry.perform(.dataQueryRun, .set("select * from events order by city"))
        #expect(rig.hub.queryResult[query]?.grid.rows.first == ["1"] && rig.hub.queryErrors[query] == nil)
        return query
    }

    /// Uma consulta lenta pode ser parada: a espera acaba na hora, e as linhas da execução anterior continuam na tela, marcadas
    /// como anteriores. Enquanto roda, a tela diz o prazo.
    @Test func aRunningQueryCanBeStoppedAndThePreviousRowsStay() async throws {
        let rig = try await make(); defer { rig.remove() }
        let query = try await openQuery(rig)
        #expect(try await rig.registry.perform(.dataQueryRun, .select("stop")).message == "idle", "nothing is running")
        rig.database.queryDelay = .seconds(30)
        let clock = ContinuousClock()
        let started = clock.now
        let run = Task { try await rig.registry.perform(.dataQueryRun, .press) }
        for _ in 0..<2_000 where !rig.hub.queryBusy.contains(query) || rig.database.queries < 2 { try await Task.sleep(for: .milliseconds(5)) }  // até chegar ao banco
        #expect(rig.hub.queryRunningNote(query)?.contains("stops by itself after 15 seconds") == true)
        #expect(try await rig.registry.perform(.dataQueryRun, .select("stop")).message == "stopped")
        _ = try await run.value
        #expect(clock.now - started < .seconds(5), "stopping must not wait for the query")
        #expect(!rig.hub.queryBusy.contains(query) && rig.hub.queryStale.contains(query))
        #expect(rig.hub.queryResult[query]?.grid.rows.first == ["1"], "the previous rows stay")
        #expect(rig.hub.queryErrors[query] == "You stopped the query. The rows below are from the previous run.")
        // A execução seguinte que termina limpa o aviso.
        rig.database.queryDelay = .zero
        _ = try await rig.registry.perform(.dataQueryRun, .press)
        #expect(rig.hub.queryErrors[query] == nil && !rig.hub.queryStale.contains(query) && rig.hub.queryResult[query]?.grid.rows.first == ["3"])
    }

    /// No prazo, o servidor encerra a consulta: a mensagem diz o que houve e o que fazer, e as linhas anteriores ficam. Uma
    /// consulta que o servidor recusa continua limpando a grade (não há resultado dela).
    @Test func aQueryStoppedAtTheDeadlineSaysSoAndKeepsThePreviousRows() async throws {
        let rig = try await make(); defer { rig.remove() }
        let query = try await openQuery(rig)
        rig.database.queryFailure = .timeout
        _ = try await rig.registry.perform(.dataQueryRun, .press)
        let message = try #require(rig.hub.queryErrors[query])
        #expect(message.hasPrefix("The query was stopped after 15 seconds. A sort or filter on a column with no index reads the whole table"))
        #expect(message.hasSuffix("The rows below are from the previous run."))
        #expect(rig.hub.queryResult[query]?.grid.rows.first == ["1"] && rig.hub.queryStale.contains(query))

        rig.database.queryFailure = .sql("column \"nope\" does not exist")
        _ = try await rig.registry.perform(.dataQueryRun, .press)
        #expect(rig.hub.queryResult[query] == nil && rig.hub.queryErrors[query]?.contains("nope") == true && !rig.hub.queryStale.contains(query))

        // Sem execução anterior, a mensagem não promete linhas.
        rig.database.queryFailure = .timeout
        _ = try await rig.registry.perform(.dataQueryRun, .press)
        #expect(rig.hub.queryResult[query] == nil && rig.hub.queryErrors[query]?.hasSuffix("sort by the key.") == true)
    }

    /// O aviso de consulta rodando e o botão Stop estão na tela enquanto ela roda, com as linhas anteriores embaixo.
    @Test func whileAQueryRunsTheScreenShowsStopAndTheDeadline() async throws {
        let rig = try await make(); defer { rig.remove() }
        let query = try await openQuery(rig)
        rig.database.queryDelay = .seconds(30)
        let run = Task { try await rig.registry.perform(.dataQueryRun, .press) }
        for _ in 0..<2_000 where !rig.hub.queryBusy.contains(query) || rig.database.queries < 2 { try await Task.sleep(for: .milliseconds(5)) }  // até chegar ao banco
        let elements = UIElementStore()
        let view = VStack { DataObjectActions(hub: rig.hub, object: query); QueryObjectView(hub: rig.hub, object: query) }
            .environment(\.actionRegistry, rig.registry).environment(\.elementStore, elements)
        let host = NSHostingView(rootView: view.frame(width: 720, height: 480))
        host.frame = NSRect(x: 0, y: 0, width: 720, height: 480)
        host.layoutSubtreeIfNeeded()
        try await Task.sleep(for: .milliseconds(80))
        let snapshot = elements.snapshot()
        #expect(snapshot.find(.dataQueryRun)?.argument == .select("stop"), "\(String(describing: snapshot.find(.dataQueryRun)))")
        #expect(snapshot.find(.dataQueryStatus)?.label?.contains("15 seconds") == true)
        #expect(snapshot.find(.dataQueryResult) != nil, "the previous rows stay on screen while the new run is going")
        rig.hub.stopQuery(query)
        _ = try await run.value
    }
}
