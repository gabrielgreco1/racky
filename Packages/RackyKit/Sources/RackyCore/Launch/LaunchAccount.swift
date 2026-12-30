import RackyPlatform
import RackyProtocol
import Foundation

/// A conta com que um lançamento roda (`AccountRegistry`): a variável que o CLI lê e a pasta. `folder == nil` = a principal, sem a variável.
public struct LaunchAccount: Sendable, Equatable {
    public var id: String
    public var variable: String
    public var folder: String?

    public init(id: String, variable: String, folder: String?) {
        self.id = id; self.variable = variable; self.folder = folder
    }

    /// Aplica a conta num env de login. Um env de perfil com a mesma variável entra depois e vence.
    public func applied(to environment: [String: String]) -> [String: String] {
        var environment = environment
        environment[variable] = folder
        return environment
    }
}

extension AccountRegistry {
    /// A conta de um lançamento: a que a sessão guardou, senão a da pasta, senão a de todo lugar. `nil` = nada a decidir (uma conta só) e
    /// o env segue exatamente como veio.
    /// - Parameter continues: o lançamento continua uma conversa. Se ela não guardou conta nenhuma, começou antes de haver escolha:
    ///   segue como estava, sem trocar por surpresa.
    public func launchAccount(for spec: LaunchSpec, cwd: String, continues: Bool) -> LaunchAccount? {
        guard spec.provider == .claude || spec.accountID != nil else { return nil }
        let snapshot = load()
        guard snapshot.hasChoice || snapshot.isDamaged else { return nil }
        if let id = spec.accountID {
            if id == AgentAccount.mainID { return LaunchAccount(id: id, variable: kind.environmentVariable, folder: nil) }
            if let folder = folder(ofAccount: id, in: snapshot) {
                AccountFolder(registry: self).repairLinks(folder)
                return LaunchAccount(id: id, variable: kind.environmentVariable, folder: folder.path)
            }
            // A conta foi removida: a conversa (dividida) segue na conta que vale nesta pasta.
        } else if continues || snapshot.isDamaged {
            return nil
        }
        let account = snapshot.resolve(directory: cwd).account
        guard !account.isMain, let folder = folder(ofAccount: account.id, in: snapshot) else {
            return LaunchAccount(id: AgentAccount.mainID, variable: kind.environmentVariable, folder: nil)
        }
        AccountFolder(registry: self).repairLinks(folder)
        return LaunchAccount(id: account.id, variable: kind.environmentVariable, folder: folder.path)
    }

    /// Env para um `claude` que o app roda fora de um terminal, numa pasta: a conta que vale ali.
    public func environment(_ environment: [String: String], directory: String) -> [String: String] {
        launchAccount(for: LaunchSpec(provider: .claude), cwd: directory, continues: false)?.applied(to: environment) ?? environment
    }
}
