import RackyCore
import RackyPlatform
import RackyProtocol
import RackyStore
import Foundation
import Testing

@testable import RackyUI

/// A área Data e a chave do cofre: a checagem ao iniciar não é quem toca o Keychain pela primeira vez, um Keychain que nega não vira
/// "a senha sumiu, remova a conexão", e uma conexão com credencial salva nunca faz um pedido sem ela. Keychains falsos em memória:
/// nenhum teste toca o Keychain do usuário, e nada sai para a rede.
@MainActor
@Suite(.serialized) struct DataVaultAccessTests {
    /// O usuário clicou em Deny (ou o item não pode ser lido): conta as consultas.
    actor DenyingKeychain: MasterKeyBackend {
        private(set) var loads = 0
        func loadMasterKey() async throws -> Data? { loads += 1; throw VaultError.keychain(status: -128) }
        func storeMasterKey(_ key: Data) async throws { throw VaultError.keychain(status: -128) }
    }

    nonisolated final class Database: PostgresBrowsing, @unchecked Sendable {
        func check() async throws {}
        func schemas() async throws -> [String] { ["public"] }
        func tables(schema: String) async throws -> [PostgresTable] { [] }
        func catalog() async throws -> [PostgresSchema] {
            [PostgresSchema(name: "public", tables: [PostgresTable(schema: "public", name: "a", isView: false, estimatedRows: 1)])]
        }
        func columns(schema: String, table: String) async throws -> [PostgresColumn] { [] }
        func rowCount(schema: String, table: String) async throws -> PostgresRowCount { PostgresRowCount(value: 0, exact: true) }
        func rows(schema: String, table: String, limit: Int, offset: Int, orderBy: [String]) async throws -> PostgresResult { PostgresResult(columns: [], rows: []) }
        func query(sql: String, limit: Int) async throws -> PostgresResult { PostgresResult(columns: [], rows: []) }
    }

    nonisolated final class Requests: @unchecked Sendable {
        var sent: [URLRequest] = []
    }

    struct Rig {
        let hub: DataHubController
        let store: RackyStore
        let home: URL
        /// O Keychain "de verdade" desta instalação (em memória), com a chave gravada numa execução anterior.
        let installed: InMemoryMasterKeyBackend
        let requests: Requests
        let postgres: UUID
        let prefect: UUID
        let s3: UUID
        func remove() { try? FileManager.default.removeItem(at: home) }
    }

    /// Uma instalação com três conexões salvas numa execução anterior (Postgres, Prefect com login, S3 com chaves) e o app recém-aberto
    /// sobre o `keychain` dado (padrão: o da instalação, ainda não lido nesta execução).
    private func make(keychain: (any MasterKeyBackend)? = nil) async throws -> Rig {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("racky-data-vault-\(UUID().uuidString.lowercased())", isDirectory: true)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        let store = try await RackyStore.open(paths: StorePaths(root: home))
        let installed = InMemoryMasterKeyBackend()
        let earlier = SecretVault(store: store, keyring: VaultKeyring(backend: installed))
        let postgres = try await earlier.create(NewSecret(name: "db", value: "postgresql://u:p@db.example:5432/app", delivery: .sidecarOnly)).id
        let prefect = try await earlier.create(NewSecret(name: "prefect", value: "admin:s3cret", delivery: .sidecarOnly)).id
        let s3 = try await earlier.create(NewSecret(name: "s3", value: #"{"secret":"s3cret-key"}"#, delivery: .sidecarOnly)).id

        let hub = DataHubController(datasets: DatasetsController(), demo: false)
        let database = Database()
        hub.postgresFactory = { _ in database }
        let requests = Requests()
        hub.prefectTransport = { request in
            requests.sent.append(request)
            return (Data("[]".utf8), HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
        }
        hub.s3Transport = { request in
            requests.sent.append(request)
            let body = "<ListAllMyBucketsResult><Buckets><Bucket><Name>raw</Name></Bucket></Buckets></ListAllMyBucketsResult>"
            return (Data(body.utf8), HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
        }
        await hub.attach(store: store, vault: SecretVault(store: store, keyring: VaultKeyring(backend: keychain ?? installed)))
        hub.saved = [
            SavedConnection(id: "pg", kind: .postgres, name: "Local", url: "db.example:5432/app", auth: .connectionString, secretID: postgres),
            SavedConnection(id: "pf", kind: .prefect, name: "Prefect", url: "https://prefect.example.com/api", auth: .basic, secretID: prefect),
            SavedConnection(id: "s3", kind: .s3, name: "Raw", url: "Amazon S3 · us-east-1", auth: .none, secretID: s3,
                            s3: S3Settings(mode: .keys, region: "us-east-1", accessKeyID: "AKIATEST")),
        ]
        hub.rebuildConnections()
        return Rig(hub: hub, store: store, home: home, installed: installed, requests: requests, postgres: postgres, prefect: prefect, s3: s3)
    }

    // MARK: Achado 1

    /// Ao abrir o app a checagem roda sozinha; com a chave do cofre ainda não lida ela não toca o Keychain (seria o diálogo de senha do
    /// macOS sem o usuário ter feito nada). Abrir a área Data é o gesto: aí lê e checa.
    @Test func theLaunchHealthCheckLeavesTheKeychainAloneUntilTheDataAreaIsOpened() async throws {
        let rig = try await make(); defer { rig.remove() }
        let before = await rig.installed.loadCount
        await rig.hub.checkConnections()
        #expect(await rig.installed.loadCount == before, "the background check must not be the first Keychain read")
        #expect(rig.hub.health["pg"] == nil && rig.hub.health["pf"] == nil && rig.requests.sent.isEmpty)

        await rig.hub.dataPageShown()
        #expect(await rig.installed.loadCount == before + 1)
        #expect(rig.hub.health["pg"] == .ok("1 tables") && rig.hub.health["pf"] == .ok(nil))
    }

    /// Com a chave já lida por outra coisa (uma sessão que usou um proxy, por exemplo), a checagem não precisa esperar.
    @Test func theHealthCheckRunsAtOnceWhenTheVaultKeyIsAlreadyInMemory() async throws {
        let rig = try await make(); defer { rig.remove() }
        _ = try await rig.hub.vault?.reveal(id: rig.postgres)
        await rig.hub.checkConnections()
        #expect(rig.hub.health["pg"] == .ok("1 tables"))
    }

    /// Deny no diálogo: a conexão diz que o Racky não leu a chave do cofre e o que fazer; nunca "não está no cofre, remova a conexão"
    /// (a credencial está intacta). E a checagem a cada 30 s não volta a consultar o Keychain.
    @Test func aDeniedKeychainIsReportedAsSuchAndAskedOnlyOnce() async throws {
        let keychain = DenyingKeychain()
        let rig = try await make(keychain: keychain); defer { rig.remove() }
        var clock = Date(timeIntervalSince1970: 1_800_000_000)
        rig.hub.now = { clock }
        await rig.hub.dataPageShown()
        for id in ["pg", "pf"] {
            guard case .failed(let message)? = rig.hub.health[id] else { Issue.record("\(id): \(String(describing: rig.hub.health[id]))"); continue }
            #expect(message.contains("can't read its vault key") && message.contains("Always Allow"))
            #expect(!message.contains("not in the vault") && !message.contains("Remove the connection"))
        }
        #expect(rig.hub.catalogs["pg"]?.error?.contains("can't read its vault key") == true)
        for _ in 0..<3 {
            clock.addTimeInterval(DataHubController.healthRetry + 1)
            await rig.hub.checkConnections()
        }
        #expect(await keychain.loads == 1, "one Keychain read for the whole session, however many retries")

        // S3: a mesma frase, e não "as chaves sumiram".
        await #expect(throws: S3Client.Failure.self) { _ = try await rig.hub.s3Client("s3") }
        do { _ = try await rig.hub.s3Client("s3") } catch {
            let message = rig.hub.s3Message(error)
            #expect(message.contains("can't read its vault key") && !message.contains("missing"))
        }
        #expect(await keychain.loads == 1)
    }

    /// Um segredo que existe mas não decifra (a chave do Keychain é outra) tem a sua frase; um que foi apagado, a de sempre.
    @Test func undecryptableAndMissingSecretsKeepTheirOwnMessages() async throws {
        let rig = try await make(keychain: InMemoryMasterKeyBackend(key: Data(repeating: 7, count: 32))); defer { rig.remove() }
        await rig.hub.dataPageShown()
        #expect(rig.hub.catalogs["pg"]?.error?.contains("can't be decrypted") == true)
        try await rig.hub.vault?.delete(id: rig.postgres)
        await rig.hub.loadCatalog("pg")
        #expect(rig.hub.catalogs["pg"]?.error == "The connection string is not in the vault. Remove the connection and add it again.")
    }

    // MARK: Achado 3

    /// Prefect com login salvo e o cofre sem entregar: nenhum pedido sai (antes saía sem login e a tela mostrava o 401 do servidor).
    @Test func aConnectionWithASavedLoginNeverSendsARequestWithoutIt() async throws {
        let rig = try await make(keychain: DenyingKeychain()); defer { rig.remove() }
        await rig.hub.refreshRuns("pf")
        #expect(rig.requests.sent.isEmpty, "no unauthenticated request for a connection that has a saved login")
        #expect(rig.hub.runs["pf"]?.error?.contains("can't read its vault key") == true && rig.hub.runs["pf"]?.loading == false)
        if let entry = rig.hub.saved.first(where: { $0.id == "pf" }) { await rig.hub.checkPrefect(entry) }
        #expect(rig.requests.sent.isEmpty)
        guard case .failed(let message)? = rig.hub.health["pf"] else { Issue.record("expected a failed health"); return }
        #expect(message.contains("can't read its vault key"))
    }

    @Test func aDeletedLoginIsAnErrorNotAnAnonymousRequestAndAWorkingVaultStillAuthenticates() async throws {
        let rig = try await make(); defer { rig.remove() }
        await rig.hub.refreshRuns("pf")
        #expect(rig.hub.runs["pf"]?.error == nil)
        #expect(rig.requests.sent.first?.value(forHTTPHeaderField: "Authorization")?.hasPrefix("Basic ") == true)
        #expect(rig.requests.sent.allSatisfy { $0.value(forHTTPHeaderField: "Authorization") != nil })

        let sent = rig.requests.sent.count
        try await rig.hub.vault?.delete(id: rig.prefect)
        await rig.hub.refreshRuns("pf")
        #expect(rig.requests.sent.count == sent)
        #expect(rig.hub.runs["pf"]?.error == "The saved login of this connection is not in the vault. Remove the connection and add it again.")
    }
}
