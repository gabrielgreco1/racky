import RackyPlatform
import RackyProtocol
import RackyStore
import Foundation
import Testing

@testable import RackyCore

/// A chave mestra nunca é trocada depois de existir, e um Keychain que nega o acesso é consultado uma vez só. Tudo com Keychains
/// falsos em memória: nenhum teste toca o Keychain do usuário.
@Suite struct VaultKeyAccessTests {
    /// Keychain falso com a semântica do de verdade: `SecItemAdd` de um item que já existe devolve `errSecDuplicateItem` (não
    /// substitui). As primeiras `racers` leituras só voltam, sem chave, depois de todas terem chegado: é a corrida de dois keyrings
    /// (ou dois processos) que leem "não existe" ao mesmo tempo e depois gravam cada um a sua chave.
    actor RacingKeychain: MasterKeyBackend {
        private var key: Data?
        private let racers: Int
        private var arrived = 0
        private var waiting: [CheckedContinuation<Void, Never>] = []
        private(set) var stores = 0
        private(set) var rejectedStores = 0

        init(racers: Int) { self.racers = racers }

        func loadMasterKey() async throws -> Data? {
            guard arrived < racers else { return key }
            arrived += 1
            if arrived < racers {
                await withCheckedContinuation { waiting.append($0) }
            } else {
                for continuation in waiting { continuation.resume() }
                waiting = []
            }
            return nil
        }

        func storeMasterKey(_ key: Data) async throws {
            guard self.key == nil else {
                rejectedStores += 1
                throw VaultError.masterKeyExists
            }
            stores += 1
            self.key = key
        }

        var current: Data? { key }
    }

    /// Keychain falso lento: a leitura fica parada até o teste soltar (`release`), como o `SecItemCopyMatching` atrás de um diálogo.
    actor SlowKeychain: MasterKeyBackend {
        private var key: Data?
        private var released = false
        private var waiting: [CheckedContinuation<Void, Never>] = []
        private(set) var loads = 0
        private(set) var stores = 0

        func loadMasterKey() async throws -> Data? {
            loads += 1
            if !released { await withCheckedContinuation { waiting.append($0) } }
            return key
        }

        func storeMasterKey(_ key: Data) async throws {
            guard self.key == nil else { throw VaultError.masterKeyExists }
            stores += 1
            self.key = key
        }

        func release() {
            released = true
            for continuation in waiting { continuation.resume() }
            waiting = []
        }
    }

    /// Keychain que nega (o usuário clicou em Deny, ou o item não pode ser lido): conta quantas vezes foi consultado.
    actor DenyingKeychain: MasterKeyBackend {
        static let denied: Int32 = -128  // errSecUserCanceled
        private(set) var loads = 0
        private(set) var stores = 0
        func loadMasterKey() async throws -> Data? { loads += 1; throw VaultError.keychain(status: Self.denied) }
        func storeMasterKey(_ key: Data) async throws { stores += 1; throw VaultError.keychain(status: Self.denied) }
    }

    private func store() async throws -> (RackyStore, URL) {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("racky-vault-key-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return (try await RackyStore.open(paths: StorePaths(root: root)), root)
    }

    // MARK: Achado 2: a chave mestra nunca é sobrescrita

    /// Dois keyrings (dois cofres do app, ou dois processos) gravam o primeiro segredo ao mesmo tempo. Antes: os dois geravam uma
    /// chave e o segundo trocava a do primeiro; o segredo do primeiro abria até reiniciar (chave em memória) e nunca mais.
    @Test func twoFirstWritesAtOnceEndWithOneMasterKeyThatOpensBothSecrets() async throws {
        let (db, root) = try await store(); defer { try? FileManager.default.removeItem(at: root) }
        let keychain = RacingKeychain(racers: 2)
        let first = SecretVault(store: db, keyring: VaultKeyring(backend: keychain))
        let second = SecretVault(store: db, keyring: VaultKeyring(backend: keychain))
        async let a = first.create(NewSecret(name: "A", value: "alpha"))
        async let b = second.create(NewSecret(name: "B", value: "bravo"))
        let (infoA, infoB) = try await (a, b)
        #expect(await keychain.stores == 1, "one master key is written; the loser of the race uses the one that is there")
        #expect(await keychain.current?.count == 32)

        // O mesmo processo continua lendo os dois...
        #expect(try await first.reveal(id: infoA.id).text == "alpha")
        #expect(try await second.reveal(id: infoB.id).text == "bravo")
        // ...e depois de reiniciar (keyring novo, só o Keychain) também.
        let relaunched = SecretVault(store: db, keyring: VaultKeyring(backend: keychain))
        #expect(try await relaunched.reveal(id: infoA.id).text == "alpha")
        #expect(try await relaunched.reveal(id: infoB.id).text == "bravo")
    }

    /// Um keyring só, duas gravações que se cruzam na espera do Keychain (o actor é reentrante no `await`): uma consulta, uma chave.
    @Test func overlappingFirstWritesOnOneKeyringAskTheKeychainOnce() async throws {
        let (db, root) = try await store(); defer { try? FileManager.default.removeItem(at: root) }
        let keychain = SlowKeychain()
        let vault = SecretVault(store: db, keyring: VaultKeyring(backend: keychain))
        let a = Task { try await vault.create(NewSecret(name: "A", value: "alpha")) }
        let b = Task { try await vault.create(NewSecret(name: "B", value: "bravo")) }
        // Espera as duas gravações chegarem ao Keychain (ou ficarem atrás da que chegou).
        for _ in 0..<30 where await keychain.loads < 2 { try await Task.sleep(for: .milliseconds(5)) }
        await keychain.release()
        let (infoA, infoB) = (try await a.value, try await b.value)
        #expect(await keychain.loads == 1, "the second write waits for the first one's Keychain read")
        #expect(await keychain.stores == 1)
        let relaunched = SecretVault(store: db, keyring: VaultKeyring(backend: keychain))
        #expect(try await relaunched.reveal(id: infoA.id).text == "alpha")
        #expect(try await relaunched.reveal(id: infoB.id).text == "bravo")
    }

    /// `storeMasterKey` com um item já presente não troca nada (é o `errSecDuplicateItem` do Keychain).
    @Test func storingOverAnExistingMasterKeyIsRefused() async throws {
        let original = Data(repeating: 3, count: 32)
        let keychain = InMemoryMasterKeyBackend(key: original)
        await #expect(throws: VaultError.masterKeyExists) { try await keychain.storeMasterKey(Data(repeating: 9, count: 32)) }
        #expect(try await keychain.loadMasterKey() == original)
    }

    // MARK: Achado 1: Keychain negado

    /// Negado uma vez, não se pergunta de novo nesta execução: cada leitura falha na hora, com o erro do Keychain (e não "não existe").
    @Test func aDeniedKeychainIsAskedOnceAndTheDenialIsRemembered() async throws {
        let (db, root) = try await store(); defer { try? FileManager.default.removeItem(at: root) }
        let working = InMemoryMasterKeyBackend()
        let info = try await SecretVault(store: db, keyring: VaultKeyring(backend: working)).create(NewSecret(name: "TOKEN", value: "abc"))

        let keychain = DenyingKeychain()
        let vault = SecretVault(store: db, keyring: VaultKeyring(backend: keychain))
        for _ in 0..<3 {
            await #expect(throws: VaultError.keychain(status: DenyingKeychain.denied)) { _ = try await vault.reveal(id: info.id) }
        }
        await #expect(throws: VaultError.keychain(status: DenyingKeychain.denied)) { _ = try await vault.create(NewSecret(name: "NEW", value: "x")) }
        #expect(await keychain.loads == 1, "one Keychain read (one possible prompt) for the whole session")
        #expect(await keychain.stores == 0, "a denied read never goes on to write a new master key")
        #expect(await vault.keyAccess() == .unavailable)
    }

    @Test func keyAccessSaysWhetherAReadCanStillPrompt() async throws {
        let (db, root) = try await store(); defer { try? FileManager.default.removeItem(at: root) }
        let keychain = InMemoryMasterKeyBackend()
        let vault = SecretVault(store: db, keyring: VaultKeyring(backend: keychain))
        #expect(await vault.keyAccess() == .notRead)
        #expect(await keychain.loadCount == 0, "asking the state never touches the Keychain")
        try await vault.create(NewSecret(name: "A", value: "1"))
        #expect(await vault.keyAccess() == .ready)
    }

    /// O erro de um Keychain negado é do cofre inteiro, não deste segredo; "não existe" e "não decifra" são do segredo.
    @Test func vaultKeyFailuresAreToldApartFromAMissingSecret() {
        #expect(SecretReadFailure(VaultError.keychain(status: -128)) == .keyUnavailable)
        #expect(SecretReadFailure(VaultError.masterKeyCorrupt) == .keyUnavailable)
        #expect(SecretReadFailure(VaultError.decryptionFailed) == .undecryptable)
        #expect(SecretReadFailure(VaultError.masterKeyMissing) == .undecryptable)
        #expect(SecretReadFailure(SecretError.notFound) == .missing)
        #expect(SecretReadFailure(SecretError.expired) == .missing)
    }

    /// Um proxy cujo segredo está intacto não vira "segredo ausente" porque o Keychain negou.
    @Test func aProxyWithADeniedKeychainIsNotReportedAsMissingItsSecret() async throws {
        let (db, root) = try await store(); defer { try? FileManager.default.removeItem(at: root) }
        let working = SecretVault(store: db, keyring: VaultKeyring(backend: InMemoryMasterKeyBackend()))
        let saved = try await ProxyService(store: db, vault: working).save(
            ProxyProfile(name: "corp", scheme: .socks5, host: "10.0.0.5", port: 1080, username: "bob"), secret: "pw-123456")
        let denied = ProxyService(store: db, vault: SecretVault(store: db, keyring: VaultKeyring(backend: DenyingKeychain())))
        await #expect(throws: ProxyServiceError.vaultKeyUnavailable(proxy: "corp")) { _ = try await denied.egressConfig(for: saved.id) }
    }
}
