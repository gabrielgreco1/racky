import RackyPlatform
import Foundation

/// Os segredos das conexões, no cofre do app (`vault.*` da ponte). Um por vez e na ordem dos pedidos.
///
/// Só um gesto da pessoa pode abrir o diálogo do Keychain: o clique em "Unlock" (`vault.unlock`) ou abrir uma tela de Pipelines, como já é na área
/// Data. Uma corrida de madrugada que precisa de um segredo espera, com um aviso, em vez de deixar um pedido de senha na tela.
public actor PipelineVault: PipelineBridgePart {
    private let vault: SecretVault
    private var last: Task<Void, Never>?
    private static let trouble = "Racky could not open its vault on this Mac. Quit and reopen Racky, then try again."

    public init(_ vault: SecretVault) { self.vault = vault }

    public func answer(_ operation: BridgeRequest.Operation, port: Int) async -> BridgeAnswer? {
        switch operation {
        case .vaultUnlock: await unlock()
        case .vaultGet(let name): await inOrder { await self.get(name) }
        case .vaultPut(let name, let value, let label): await inOrder { await self.put(name, value, label) }
        case .vaultDelete(let name): await inOrder { await self.delete(name) }
        default: nil
        }
    }

    /// Numa tarefa própria: a ponte que cai no meio não deixa uma gravação pela metade.
    private func inOrder(_ work: @escaping @Sendable @concurrent () async -> BridgeAnswer) async -> BridgeAnswer {
        let before = last
        let now = Task { () -> BridgeAnswer in
            await before?.value
            return await work()
        }
        last = Task { _ = await now.value }
        return await now.value
    }

    /// O cofre é um só no app; o serviço só alcança o que é dele.
    private static func ours(_ name: String) -> Bool { name.hasPrefix("pipeline:") }

    private func find(_ name: String) async throws -> SecretInfo? { try await vault.list().first { $0.name == name } }

    private func get(_ name: String) async -> BridgeAnswer {
        guard Self.ours(name) else { return .noSecret(.missing) }
        do {
            guard let secret = try await find(name) else { return .noSecret(.missing) }
            switch await vault.keyAccess() {
            case .notRead: return .noSecret(.locked)
            case .unavailable: return .noSecret(.denied)
            case .ready: return .secret(try await vault.reveal(id: secret.id).text)
            }
        } catch {
            guard error is VaultError || error is SecretError else { return .failed(Self.trouble) }
            return .noSecret(SecretReadFailure(error) == .keyUnavailable ? .denied : .missing)
        }
    }

    private func put(_ name: String, _ value: String, _ label: String) async -> BridgeAnswer {
        guard Self.ours(name) else { return .unknown }
        switch await vault.keyAccess() {
        case .notRead: return .vault(.locked)
        case .unavailable: return .vault(.denied)
        case .ready: break
        }
        do {
            if let old = try await find(name) {
                try await vault.rotate(id: old.id, newValue: value)
                if old.note != label { try await vault.updateMetadata(id: old.id, defaultEnvName: old.defaultEnvName, note: label, expiresAt: old.expiresAt) }
            } else {
                // `sidecarOnly`: nunca entra no ambiente de um terminal, nem por engano na tela de segredos.
                try await vault.create(NewSecret(name: name, value: value, delivery: .sidecarOnly, note: label))
            }
            return .vault(.ok)
        } catch SecretError.valueTooLarge {
            return .failed("This is too long to keep in the vault.")
        } catch { return .failed(Self.trouble) }
    }

    private func delete(_ name: String) async -> BridgeAnswer {
        guard Self.ours(name) else { return .vault(.ok) }
        do {
            if let old = try await find(name) { try await vault.delete(id: old.id) }
            return .vault(.ok)
        } catch { return .failed(Self.trouble) }
    }

    /// A pessoa abriu uma tela daqui: ler a chave agora poupa um "Unlock" a cada vez que o Racky abre. Quem nunca guardou nada não é perguntado.
    public func personIsHere() async {
        guard await vault.keyAccess() == .notRead, let kept = try? await vault.list(), kept.contains(where: { Self.ours($0.name) }) else { return }
        _ = await unlock()
    }

    private func unlock() async -> BridgeAnswer {
        do {
            try await vault.unlock()
            return .vault(.ok)
        } catch { return .vault(.denied) }
    }
}
