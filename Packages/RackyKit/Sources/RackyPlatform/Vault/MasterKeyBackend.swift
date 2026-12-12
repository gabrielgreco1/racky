import RackyProtocol
import Foundation
import Security

/// Onde mora a chave mestra de 256 bits (08 AR-510). Injetável: produção usa `SystemKeychainBackend`; testes usam
/// `InMemoryMasterKeyBackend`, que nunca toca o Keychain do usuário.
public protocol MasterKeyBackend: Sendable {
    /// `nil` quando ainda não existe item.
    func loadMasterKey() async throws -> Data?
    /// Grava a chave SÓ se ainda não existe item. Com um item já presente lança `VaultError.masterKeyExists` e não toca nele:
    /// trocar a chave mestra torna ilegível, para sempre, tudo o que foi cifrado com a anterior. Não existe operação de trocar
    /// nem de apagar a chave: quem perde a corrida da primeira gravação relê e usa a chave que ficou.
    func storeMasterKey(_ key: Data) async throws
}

public enum VaultError: Error, Equatable, Sendable, CustomStringConvertible {
    case keychain(status: Int32)
    case masterKeyMissing
    case masterKeyCorrupt
    /// `storeMasterKey` encontrou um item já gravado (outro keyring ou outro processo gravou antes): a chave existente fica.
    case masterKeyExists
    case decryptionFailed
    case invalidKeyVersion(Int)

    public var description: String {
        switch self {
        case .keychain(let status): "Keychain error \(status)"
        case .masterKeyMissing: "The vault master key is missing from the Keychain"
        case .masterKeyCorrupt: "The vault master key in the Keychain is malformed"
        case .masterKeyExists: "The vault master key already exists in the Keychain"
        case .decryptionFailed: "A secret could not be decrypted"
        case .invalidKeyVersion(let v): "Invalid vault key version \(v)"
        }
    }
}

/// Item único `kSecClassGenericPassword` (serviço `app.racky.vault`, conta `master-v1`), `AfterFirstUnlockThisDeviceOnly`,
/// não sincronizável, ACL padrão do criador (AR-510). `SecItem*` pode esperar um prompt do Keychain, então roda no
/// `BlockingIOBridge` e nunca no pool cooperativo.
public struct SystemKeychainBackend: MasterKeyBackend {
    public static let service = "app.racky.vault"
    public static let account = "master-v1"
    /// Serviço do item.
    public let serviceName: String

    public init(service: String = SystemKeychainBackend.service) { serviceName = service }

    /// Produção: o serviço do produto.
    public static func system() -> SystemKeychainBackend { SystemKeychainBackend() }

    private static func identity(service: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: account,
         kSecAttrSynchronizable as String: kCFBooleanFalse as Any]
    }

    public func loadMasterKey() async throws -> Data? {
        let service = serviceName
        let result: Result<Data?, VaultError> = await BlockingIOBridge.run {
            var query = Self.identity(service: service)
            query[kSecReturnData as String] = kCFBooleanTrue
            query[kSecMatchLimit as String] = kSecMatchLimitOne
            var item: CFTypeRef?
            let status = SecItemCopyMatching(query as CFDictionary, &item)
            switch status {
            case errSecSuccess: return .success(item as? Data)
            case errSecItemNotFound: return .success(nil)
            default: return .failure(.keychain(status: status))
            }
        }
        return try result.get()
    }

    public func storeMasterKey(_ key: Data) async throws {
        let service = serviceName
        let status: OSStatus = await BlockingIOBridge.run {
            var attributes = Self.identity(service: service)
            attributes[kSecValueData as String] = key
            attributes[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            // Só `SecItemAdd`, nunca `SecItemUpdate`: um item que já existe (`errSecDuplicateItem`) é a chave de quem gravou antes
            // e fica como está. Antes o duplicado caía num update, e duas primeiras gravações ao mesmo tempo trocavam a chave.
            return SecItemAdd(attributes as CFDictionary, nil)
        }
        if status == errSecDuplicateItem { throw VaultError.masterKeyExists }
        guard status == errSecSuccess else { throw VaultError.keychain(status: status) }
    }
}

/// Backend de teste e de ambientes sem Keychain: a chave vive só na memória do processo.
public actor InMemoryMasterKeyBackend: MasterKeyBackend {
    private var key: Data?
    public private(set) var loadCount = 0
    public private(set) var storeCount = 0

    public init(key: Data? = nil) { self.key = key }

    public func loadMasterKey() async throws -> Data? { loadCount += 1; return key }
    /// Como o Keychain: com uma chave já gravada, recusa (`masterKeyExists`) e não troca nada.
    public func storeMasterKey(_ key: Data) async throws {
        guard self.key == nil else { throw VaultError.masterKeyExists }
        storeCount += 1
        self.key = key
    }
}
