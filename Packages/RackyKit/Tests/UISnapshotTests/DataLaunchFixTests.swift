import AppKit
import Foundation
import RackyCore
import RackyPlatform
import RackyProtocol
import RackyStore
import SwiftUI
import Testing

@testable import RackyUI

/// Correções da área Data antes do lançamento, todas com um banco falso (nada sai da máquina): páginas trocadas depressa, tabela que
/// abre mesmo sem total, paginação que não depende de uma estimativa, células cortadas, exemplos que não vazam para dados de verdade,
/// segredo fora da árvore de automação e conexão que não salva sem o cofre.
@MainActor
@Suite(.serialized, .offscreenAppKit) struct DataLaunchFixTests {
    nonisolated final class Database: PostgresBrowsing, @unchecked Sendable {
        /// Linhas que a tabela tem de verdade.
        var actual = 250
        var count: Result<PostgresRowCount, PostgresConnector.Failure> = .success(PostgresRowCount(value: 250, exact: true))
        var countDelay = Duration.zero
        var counted: [String] = []
        /// Espera por deslocamento: uma página lenta e outra rápida.
        var rowDelay: [Int: Duration] = [:]
        var cutCells = 0
        var reads: [Int] = []

        func check() async throws {}
        func schemas() async throws -> [String] { ["public"] }
        func tables(schema: String) async throws -> [PostgresTable] { try await catalog().first?.tables ?? [] }
        func catalog() async throws -> [PostgresSchema] {
            [PostgresSchema(name: "public", tables: [
                PostgresTable(schema: "public", name: "listings", isView: false, estimatedRows: 120),
                PostgresTable(schema: "public", name: "recent", isView: true, estimatedRows: nil),
            ])]
        }
        func columns(schema: String, table: String) async throws -> [PostgresColumn] {
            [PostgresColumn(name: "id", type: "int8", nullable: false, isKey: true), PostgresColumn(name: "city", type: "text", nullable: true, isKey: false)]
        }
        func rowCount(schema: String, table: String) async throws -> PostgresRowCount {
            counted.append(table)
            if countDelay > .zero { try await Task.sleep(for: countDelay) }
            return try count.get()
        }
        func rows(schema: String, table: String, limit: Int, offset: Int, orderBy: [String]) async throws -> PostgresResult {
            reads.append(offset)
            if let delay = rowDelay[offset] { try await Task.sleep(for: delay) }
            return PostgresResult(
                columns: ["id", "city"], rows: (0..<max(min(limit, actual - offset), 0)).map { ["\(offset + $0)", "Austin"] },
                truncated: offset + limit < actual, cutCells: cutCells)
        }
        func query(sql: String, limit: Int) async throws -> PostgresResult {
            PostgresResult(columns: ["doc"], rows: [["{…"]], cutCells: cutCells)
        }
    }

    struct BrokenKeychain: MasterKeyBackend {
        func loadMasterKey() async throws -> Data? { throw VaultError.keychain(status: -25308) }
        func storeMasterKey(_ key: Data) async throws { throw VaultError.keychain(status: -25308) }
    }

    struct Rig {
        let hub: DataHubController
        let registry: ActionRegistry
        let database: Database
        let vault: SecretVault
        let store: RackyStore
        let fixture: DatasetsFixture
        func remove() { fixture.remove() }
    }

    /// Um app de verdade (`demo: false`) com o dataset `hotels` (o mesmo nome do exemplo) e, se pedido, uma conexão Postgres salva.
    private func make(connected: Bool = true, keychain: any MasterKeyBackend = InMemoryMasterKeyBackend()) async throws -> Rig {
        let fixture = try await DatasetsFixture.make(automation: false)
        let hub = DataHubController(datasets: fixture.controller, demo: false)
        let database = Database()
        hub.postgresFactory = { _ in database }
        let vault = SecretVault(store: fixture.store, keyring: VaultKeyring(backend: keychain))
        await hub.attach(store: fixture.store, vault: vault)
        let registry = ActionRegistry(flags: SliceFlags(current: .slice4), surface: FakeSurface())
        try hub.register(in: registry)
        if connected {
            _ = try await registry.perform(.dataConnectStart, .select("postgres"))
            _ = try await registry.perform(.dataConnectSave, .set(DataPostgresConnectionTests.form))
        }
        return Rig(hub: hub, registry: registry, database: database, vault: vault, store: fixture.store, fixture: fixture)
    }

    private func listings(_ rig: Rig) throws -> DataObject {
        .table(connection: try #require(rig.hub.saved.first).id, schema: "public", name: "listings")
    }

    // MARK: Achado 2

    /// Next duas vezes depressa, com a página 2 lenta e a 3 rápida: o que fica na tela é a página 3, com o rótulo da página 3. A
    /// resposta atrasada da página 2 é descartada.
    @Test func aSlowPageNeverLandsUnderAnotherPagesLabel() async throws {
        let rig = try await make(); defer { rig.remove() }
        let table = try listings(rig)
        _ = try await rig.registry.perform(.dataOpen, .select(table.key))
        await rig.hub.loadTable(table)
        #expect(rig.hub.tableStates[table]?.totalKnown == true)
        rig.database.rowDelay = [100: .milliseconds(400)]
        let slow = Task { try await rig.registry.perform(.dataTablePage, .select("next")) }
        // Espera a leitura lenta da página 2 começar, não só o número da página mudar: a página muda antes da leitura sair, e com
        // a suíte em paralelo o segundo "next" chegava ao banco antes dela (leituras [200, 100]) sem nada errado no hub.
        for _ in 0..<2000 where !rig.database.reads.contains(100) { try await Task.sleep(for: .milliseconds(5)) }
        _ = try await rig.registry.perform(.dataTablePage, .select("next"))
        #expect(rig.hub.tablePage(table) == 2 && rig.hub.tableStates[table]?.rows.first?.first == "200")
        _ = try await slow.value
        let state = try #require(rig.hub.tableStates[table])
        #expect(rig.database.reads.filter { $0 > 0 } == [100, 200])
        #expect(state.page == 2 && state.rows.count == 50 && state.rows.first?.first == "200", "the late page 2 must not replace page 3")
        #expect(state.loading == false && rig.hub.tableFooter(table) == "Rows 201–250 of 250 · page 3 of 3")
    }

    // MARK: Achado 3

    @Test func aTableOpensWhenTheCountFailsAndAViewIsNeverCounted() async throws {
        let rig = try await make(); defer { rig.remove() }
        let table = try listings(rig)
        rig.database.count = .failure(.timeout)
        _ = try await rig.registry.perform(.dataOpen, .select(table.key))
        await rig.hub.loadTable(table)
        let state = try #require(rig.hub.tableStates[table])
        #expect(state.loaded && state.error == nil && state.rows.count == 100 && state.totalKnown == false)
        #expect(rig.hub.tableFooter(table) == "Rows 1–100 · page 1", "no total is shown when it is not known")
        #expect(rig.hub.rowTotal(table).total == 120 && rig.hub.rowTotal(table).approximate, "the catalog estimate, marked as one")
        // Sem total, Next segue pelo "há mais linhas" da leitura.
        #expect(rig.hub.canPageForward(table))
        _ = try await rig.registry.perform(.dataTablePage, .select("next"))
        _ = try await rig.registry.perform(.dataTablePage, .select("next"))
        #expect(rig.hub.tablePage(table) == 2 && rig.hub.tableFooter(table) == "Rows 201–250 · page 3" && !rig.hub.canPageForward(table))
        #expect(rig.database.counted == ["listings"], "a failed count is not asked again on every page")

        let view = DataObject.table(connection: try #require(table.connectionID), schema: "public", name: "recent")
        await rig.hub.loadTable(view)
        #expect(rig.hub.tableStates[view]?.loaded == true && rig.hub.tableStates[view]?.rows.count == 100)
        #expect(rig.database.counted == ["listings"], "counting a view runs its whole query: never")
        #expect(rig.hub.rowTotal(view).total == nil)
    }

    @Test func rowsAreOnScreenWhileTheCountIsStillRunning() async throws {
        let rig = try await make(); defer { rig.remove() }
        let table = try listings(rig)
        rig.database.countDelay = .milliseconds(400)
        let load = Task { await rig.hub.loadTable(table) }
        for _ in 0..<200 where rig.hub.tableStates[table]?.loaded != true { try await Task.sleep(for: .milliseconds(5)) }
        let early = try #require(rig.hub.tableStates[table])
        #expect(early.loaded && early.rows.count == 100 && !early.loading && !early.totalKnown, "rows first; the total comes later")
        await load.value
        #expect(rig.hub.tableStates[table]?.totalKnown == true && rig.hub.tableFooter(table) == "Rows 1–100 of 250 · page 1 of 3")
    }

    // MARK: Achado 9

    /// O servidor estima 100 linhas (estatística velha) e a tabela tem 250: Next continua valendo, e o rodapé não afirma um total que
    /// as próprias linhas desmentem. Uma estimativa que ainda cabe aparece como estimativa.
    @Test func aStaleEstimateDoesNotStopPaging() async throws {
        let rig = try await make(); defer { rig.remove() }
        let table = try listings(rig)
        rig.database.count = .success(PostgresRowCount(value: 100, exact: false))
        _ = try await rig.registry.perform(.dataOpen, .select(table.key))
        await rig.hub.loadTable(table)
        #expect(rig.hub.pageCount(for: table) == 1 && rig.hub.canPageForward(table))
        #expect(rig.hub.tableFooter(table) == "Rows 1–100 · page 1", "100 rows read and more to come: 'of about 100' would be false")
        _ = try await rig.registry.perform(.dataTablePage, .select("next"))
        #expect(rig.hub.tablePage(table) == 1 && rig.hub.tableStates[table]?.rows.first?.first == "100")
        #expect(rig.hub.tableFooter(table) == "Rows 101–200 · page 2")

        let other = try await make(); defer { other.remove() }
        let big = try listings(other)
        other.database.actual = 5000
        other.database.count = .success(PostgresRowCount(value: 4800, exact: false))
        await other.hub.loadTable(big)
        #expect(other.hub.tableFooter(big) == "Rows 1–100 of about \(4800.formatted()) · page 1 of about 48")
    }

    // MARK: Achado 5

    @Test func cutCellsAreSaidInTheFooter() async throws {
        let rig = try await make(); defer { rig.remove() }
        let table = try listings(rig)
        rig.database.cutCells = 3
        await rig.hub.loadTable(table)
        #expect(rig.hub.tableStates[table]?.cutCells == true && rig.hub.tableFooter(table).hasSuffix(DataHubController.cutCellsNote))
        let query = rig.hub.newQuery(on: try #require(table.connectionID))
        _ = try await rig.registry.perform(.dataQueryRun, .press)
        #expect(rig.hub.queryCutCells.contains(query))
        rig.database.cutCells = 0
        _ = try await rig.registry.perform(.dataQueryRun, .press)
        #expect(!rig.hub.queryCutCells.contains(query))
    }

    // MARK: Achado 10

    /// Um dataset de verdade chamado `hotels`, com uma conexão salva: nenhuma cópia de exemplo aparece, "Save data to" só oferece
    /// este Mac, e as ações de mandar dados para fora dizem que não existem em vez de fingir que enviaram.
    @Test func sampleCopiesNeverShowOnRealData() async throws {
        let rig = try await make(); defer { rig.remove() }
        let hotels = DataObject.dataset(try #require(rig.hub.datasetID(named: "hotels")))
        let table = try listings(rig)
        #expect(!rig.hub.connections.isEmpty && rig.hub.destinations(of: hotels).isEmpty)
        #expect(rig.hub.writers(of: table).isEmpty && rig.hub.copySource(of: table) == nil)
        #expect(rig.hub.composerDestinations() == [.thisMac])
        for (action, argument) in [(ActionID.dataSendTo, ActionArgument.select(table.key)), (.dataWebhookTest, .press), (.dataPauseWriter, .select("session"))] {
            do {
                let answer = try await rig.registry.perform(action, argument)
                Issue.record("\(action.rawValue) answered \(String(describing: answer.message)) as if it had done something")
            } catch {
                #expect(error.localizedDescription.contains("not available in this version"), "\(action.rawValue): \(error.localizedDescription)")
            }
        }
        #expect(rig.hub.paused.isEmpty)

        // Os exemplos continuam inteiros no modo de demonstração.
        let demo = DataHubController(datasets: rig.fixture.controller, demo: true)
        #expect(!demo.destinations(of: hotels).isEmpty && demo.composerDestinations().count > 1)
    }

    // MARK: Achado 11

    private func tree(of view: some View, hub: DataHubController, registry: ActionRegistry) async throws -> UITreeSnapshot {
        let elements = UIElementStore()
        let host = NSHostingView(rootView: view.environment(\.actionRegistry, registry).environment(\.elementStore, elements).frame(width: 520, height: 640))
        host.frame = NSRect(x: 0, y: 0, width: 520, height: 640)
        host.layoutSubtreeIfNeeded()
        try await Task.sleep(for: .milliseconds(80))
        return elements.snapshot()
    }

    /// O que está digitado no formulário (senha, connection string, chave secreta) não aparece em lugar nenhum da árvore de
    /// automação: o botão "Test and connect" manda `press` e o controller lê os campos do próprio estado.
    @Test func typedSecretsStayOutOfTheAutomationTree() async throws {
        let rig = try await make(connected: false); defer { rig.remove() }
        for kind in [DataConnectionKind.postgres, .mysql, .prefect] {
            _ = try await rig.registry.perform(.dataConnectStart, .select(kind.rawValue))
            rig.hub.connectDraft.name = "Prod"
            rig.hub.connectDraft.url = kind == .prefect ? "prefect.example.com" : "mysql://app:hunter2-url@db.example.com/shop"
            rig.hub.connectDraft.user = "app"
            rig.hub.connectDraft.secret = kind == .postgres ? DataPostgresConnectionTests.connectionString : "hunter2-secret"
            let snapshot = try await tree(of: ConnectFormView(hub: rig.hub, kind: kind), hub: rig.hub, registry: rig.registry)
            let save = try #require(snapshot.find(.dataConnectSave), "\(kind)")
            #expect(save.argument == nil || save.argument == .press, "\(kind): the button must not carry the form")
            let text = String(decoding: try JSONEncoder().encode(snapshot), as: UTF8.self)
            #expect(!text.contains("hunter2") && !text.contains("s3cret"), "\(kind): a typed secret is readable in the tree")
        }

        _ = try await rig.registry.perform(.dataConnectStart, .select("s3"))
        rig.hub.connectDraft.s3Mode = .keys
        rig.hub.connectDraft.accessKey = "AKIATEST"
        rig.hub.connectDraft.secret = "hunter2-secret"
        rig.hub.connectDraft.sessionToken = "hunter2-token"
        let snapshot = try await tree(of: S3ConnectFormView(hub: rig.hub, kind: .s3), hub: rig.hub, registry: rig.registry)
        let save = try #require(snapshot.find(.dataConnectSave))
        #expect(save.argument == nil || save.argument == .press)
        #expect(!String(decoding: try JSONEncoder().encode(snapshot), as: UTF8.self).contains("hunter2"))
    }

    /// O clique de verdade: `press` salva com o que está no formulário, e o que foi digitado some da memória depois.
    @Test func pressSavesWhatTheFormHolds() async throws {
        let rig = try await make(connected: false); defer { rig.remove() }
        _ = try await rig.registry.perform(.dataConnectStart, .select("supabase"))
        rig.hub.connectDraft.name = "Prod DB"
        rig.hub.connectDraft.secret = DataPostgresConnectionTests.connectionString
        _ = try await rig.registry.perform(.dataConnectSave, .press)
        let saved = try #require(rig.hub.saved.first)
        #expect(saved.kind == .supabase && saved.name == "Prod DB")
        #expect(try await rig.vault.reveal(id: try #require(saved.secretID)).text == DataPostgresConnectionTests.connectionString)
        #expect(rig.hub.connectDraft == DataHubController.ConnectDraft())

        // Trocar de tipo (ou voltar) não leva a senha de um formulário para o outro.
        _ = try await rig.registry.perform(.dataConnectStart, .select("prefect"))
        rig.hub.connectDraft.secret = "typed"
        _ = try await rig.registry.perform(.dataConnectStart, .select("postgres"))
        #expect(rig.hub.connectDraft.secret.isEmpty)
    }

    /// O cofre não grava (chaveiro indisponível): a conexão Prefect e a do S3 não são salvas, com um motivo na tela. Antes ficavam
    /// salvas sem a senha e paravam de funcionar na próxima abertura do app.
    @Test func aConnectionIsNotSavedWhenTheVaultCannotKeepItsSecret() async throws {
        let rig = try await make(connected: false, keychain: BrokenKeychain()); defer { rig.remove() }
        rig.hub.prefectTransport = { request in (Data("[]".utf8), HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!) }
        _ = try await rig.registry.perform(.dataConnectStart, .select("prefect"))
        let prefect = #"{"name":"Prefect","url":"prefect.example.com","auth":"basic","user":"admin","secret":"s3cret"}"#
        await #expect(throws: ActionError.self) { _ = try await rig.registry.perform(.dataConnectSave, .set(prefect)) }
        #expect(rig.hub.saved.isEmpty && rig.hub.connecting == .prefect && rig.hub.connectError?.contains("vault") == true)

        rig.hub.s3Transport = { request in
            let body = "<ListAllMyBucketsResult><Buckets><Bucket><Name>raw</Name></Bucket></Buckets></ListAllMyBucketsResult>"
            return (Data(body.utf8), HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
        }
        _ = try await rig.registry.perform(.dataConnectStart, .select("s3"))
        let s3 = #"{"name":"Raw","mode":"keys","region":"us-east-1","bucket":"","accessKey":"AKIATEST","secret":"s3cret-key","sessionToken":"","profile":""}"#
        await #expect(throws: ActionError.self) { _ = try await rig.registry.perform(.dataConnectSave, .set(s3)) }
        #expect(rig.hub.saved.isEmpty && rig.hub.connections.isEmpty && rig.hub.connectError?.contains("vault") == true)
        #expect(rig.hub.s3Clients.isEmpty, "no client with the keys stays in memory for a connection that was not saved")
        let stored = try await rig.store.uiState(DataHubController.savedKey, as: [SavedConnection].self)
        #expect(stored?.isEmpty ?? true)
    }
}
