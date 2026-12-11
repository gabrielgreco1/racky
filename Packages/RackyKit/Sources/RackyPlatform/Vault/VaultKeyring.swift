import CryptoKit
import Foundation
import Security

/// Chave mestra em memória + criptografia AES-GCM dos segredos (08 AR-511).
/// - A chave mestra é lida do backend uma vez por processo (AR-511) e fica só em memória.
/// - A chave de cada versão é `HKDF-SHA256(master, info: "secret-v<versão>")`; a versão 1 usa `info="secret-v1"`.
/// - O id do segredo e a versão entram como dado autenticado (AAD): trocar o ciphertext entre linhas falha.
/// - Uma chave mestra que já existe nunca é trocada: quem perde a corrida da primeira gravação usa a chave que ficou.
/// - Um Keychain que nega ou falha é consultado uma vez: o erro vale até o app fechar (nada volta a abrir o diálogo do macOS).
public actor VaultKeyring {
    public static let keyLength = 32
    public static let tagLength = 16

    /// O keyring do app, sobre o Keychain do sistema. Um só por processo: cada keyring tem a sua cópia da chave em memória, e
    /// com vários (um por tela) um "Allow" do diálogo do Keychain valia para um só e o macOS perguntava de novo para cada um.
    public static let system = VaultKeyring(backend: SystemKeychainBackend.system())

    /// O que já se sabe da chave mestra, sem tocar o Keychain.
    public enum KeyAccess: Sendable, Equatable {
        /// O Keychain ainda não foi consultado nesta execução: a primeira leitura pode abrir o diálogo do macOS.
        case notRead
        /// A chave está em memória: ler um segredo não toca mais o Keychain.
        case ready
        /// O Keychain negou ou falhou; fica assim até o app fechar.
        case unavailable
    }

    private let backend: any MasterKeyBackend
    private var cached: SymmetricKey?
    /// Falha da leitura do Keychain (negado, cancelado, bloqueado, item malformado), lembrada até o app fechar: sem isto cada
    /// leitura (e a checagem das conexões a cada 30 s) abria outro diálogo de senha.
    private var failure: VaultError?
    /// A conversa com o Keychain em andamento. O actor é reentrante no `await` do backend: sem isto duas gravações cruzadas liam
    /// "não existe" as duas e cada uma gerava a sua chave.
    private var inFlight: Task<Result<SymmetricKey, VaultError>, Never>?

    public init(backend: any MasterKeyBackend) { self.backend = backend }

    public var access: KeyAccess { cached != nil ? .ready : (failure != nil ? .unavailable : .notRead) }

    /// Carrega a chave mestra. `createIfMissing` só vale ao gravar o primeiro segredo; ao ler, a ausência é erro
    /// (criar outra chave tornaria os segredos existentes ilegíveis em silêncio).
    private func master(createIfMissing: Bool) async throws -> SymmetricKey {
        while true {
            if let cached { return cached }
            if let failure { throw failure }
            // Uma conversa com o Keychain por vez: quem chega no meio espera e olha o resultado (chave, falha, ou ainda sem chave).
            if let inFlight { _ = await inFlight.value; continue }
            let task = Task { await self.resolve(createIfMissing: createIfMissing) }
            inFlight = task
            return try await task.value.get()
        }
    }

    /// Lê a chave do backend e, só se não existe e foi pedido, grava uma nova. Deixa o resultado em `cached` ou `failure`.
    private func resolve(createIfMissing: Bool) async -> Result<SymmetricKey, VaultError> {
        defer { inFlight = nil }
        do {
            if let data = try await backend.loadMasterKey() { return adopt(data) }
            guard createIfMissing else { return .failure(.masterKeyMissing) }
            var bytes = [UInt8](repeating: 0, count: Self.keyLength)
            guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else { return .failure(.masterKeyCorrupt) }
            let data = Data(bytes)
            do {
                try await backend.storeMasterKey(data)
            } catch VaultError.masterKeyExists {
                // Outro keyring ou outro processo gravou entre a leitura e esta gravação: a chave que está lá é a chave. A que foi
                // gerada aqui é descartada sem ter cifrado nada.
                guard let existing = try await backend.loadMasterKey() else { return remember(.keychain(status: errSecDuplicateItem)) }
                return adopt(existing)
            } catch {
                // Não deu para gravar a primeira chave. Não fica lembrado: nenhuma leitura foi negada, e a próxima gravação (um
                // clique do usuário) tenta de novo.
                return .failure(Self.vaultError(error))
            }
            let key = SymmetricKey(data: data)
            cached = key
            return .success(key)
        } catch {
            return remember(Self.vaultError(error))
        }
    }

    private func adopt(_ data: Data) -> Result<SymmetricKey, VaultError> {
        guard data.count == Self.keyLength else { return remember(.masterKeyCorrupt) }
        let key = SymmetricKey(data: data)
        cached = key
        return .success(key)
    }

    private func remember(_ error: VaultError) -> Result<SymmetricKey, VaultError> {
        failure = error
        return .failure(error)
    }

    private static func vaultError(_ error: any Error) -> VaultError {
        (error as? VaultError) ?? .keychain(status: errSecInternalError)
    }

    /// Existe uma chave mestra no backend (sem criar)?
    public func hasMasterKey() async throws -> Bool {
        do {
            _ = try await master(createIfMissing: false)
            return true
        } catch VaultError.masterKeyMissing {
            return false
        }
    }

    static func derive(_ master: SymmetricKey, version: Int) throws -> SymmetricKey {
        guard version >= 1 else { throw VaultError.invalidKeyVersion(version) }
        return HKDF<SHA256>.deriveKey(
            inputKeyMaterial: master, salt: Data(), info: Data("secret-v\(version)".utf8), outputByteCount: keyLength)
    }

    static func aad(secretID: String, version: Int) -> Data { Data("\(secretID)|v\(version)".utf8) }

    public struct Sealed: Sendable, Equatable {
        /// Dados cifrados seguidos da tag GCM de 16 bytes.
        public let ciphertext: Data
        public let nonce: Data
        public init(ciphertext: Data, nonce: Data) { self.ciphertext = ciphertext; self.nonce = nonce }
    }

    public func seal(_ plaintext: Data, secretID: String, version: Int) async throws -> Sealed {
        let key = try Self.derive(try await master(createIfMissing: true), version: version)
        let box = try AES.GCM.seal(plaintext, using: key, authenticating: Self.aad(secretID: secretID, version: version))
        return Sealed(ciphertext: box.ciphertext + box.tag, nonce: Data(box.nonce))
    }

    public func open(_ sealed: Sealed, secretID: String, version: Int) async throws -> Data {
        let key = try Self.derive(try await master(createIfMissing: false), version: version)
        guard sealed.ciphertext.count >= Self.tagLength else { throw VaultError.decryptionFailed }
        do {
            let box = try AES.GCM.SealedBox(
                nonce: AES.GCM.Nonce(data: sealed.nonce),
                ciphertext: sealed.ciphertext.dropLast(Self.tagLength),
                tag: sealed.ciphertext.suffix(Self.tagLength))
            return try AES.GCM.open(box, using: key, authenticating: Self.aad(secretID: secretID, version: version))
        } catch {
            throw VaultError.decryptionFailed
        }
    }

    /// Token de computador (08 AR-512): `HMAC-SHA256(chaveMestra, "box|<computerID>|<generation>")`, em hex.
    public func boxToken(computerID: String, generation: Int) async throws -> String {
        let key = try await master(createIfMissing: true)
        let mac = HMAC<SHA256>.authenticationCode(for: Data("box|\(computerID)|\(generation)".utf8), using: key)
        return mac.map { String(format: "%02x", $0) }.joined()
    }
}
