import RackyPlatform
import Foundation

/// A pasta pessoal como o app a enxerga. Dela saem as pastas dos CLIs (`~/.claude`, `~/.codex`, `~/.config/opencode`), `~/Racky`,
/// o ambiente do shell de login que os terminais herdam e a chave do cofre.
///
/// No produto é a home de verdade, o shell do usuário e o Keychain do sistema. `RACKY_USER_HOME=<pasta>` (testes e evidência) troca
/// tudo de uma vez: as pastas passam a ficar dentro dela, o ambiente dos terminais é fixo (nenhum arquivo de inicialização do
/// shell do usuário é lido e nenhum CLI instalado na home ou no Homebrew dele é encontrado) e a chave do cofre vive só na
/// memória do processo. Assim um teste nunca lê as conversas, os logins nem as configurações de quem o roda.
public struct UserHome: Sendable, Equatable {
    public static let environmentKey = "RACKY_USER_HOME"

    public let url: URL
    /// A home foi trocada por `RACKY_USER_HOME`: nada da home real, do shell do usuário nem do Keychain.
    public let isRedirected: Bool

    public init(url: URL, isRedirected: Bool) {
        self.url = url
        self.isRedirected = isRedirected
    }

    /// A home de verdade (produto).
    public static var real: UserHome { UserHome(url: FileManager.default.homeDirectoryForCurrentUser, isRedirected: false) }

    public static func resolve(environment: [String: String]) -> UserHome {
        guard let path = environment[environmentKey], !path.isEmpty else { return .real }
        return UserHome(url: URL(fileURLWithPath: path, isDirectory: true), isRedirected: true)
    }

    /// Os programas de mentira de uma home trocada (`claude`, `open`...), postos ali por quem testa. `nil` na home de verdade.
    public var programs: URL? { isRedirected ? url.appendingPathComponent("bin", isDirectory: true) : nil }

    /// Ambiente dos terminais e das sondas quando a home foi trocada: no `PATH`, os programas dela e os diretórios do sistema.
    /// Igual em qualquer Mac, com ou sem CLIs instalados.
    public var fixedEnvironment: [String: String] {
        var env = [
            "PATH": "\(url.path)/bin:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": url.path, "SHELL": "/bin/zsh", "LANG": "en_US.UTF-8",
            "TMPDIR": NSTemporaryDirectory(),
        ]
        let user = NSUserName()
        if !user.isEmpty {
            env["USER"] = user
            env["LOGNAME"] = user
        }
        return env
    }

    /// Onde procurar um CLI além do `PATH`: a home de verdade no produto; nada com a home trocada (só o `PATH` fixo vale).
    public var cliSearchHome: String? { isRedirected ? nil : url.path }

    /// O cofre: Keychain do sistema no produto. Com a home trocada, uma chave só em memória, a mesma para o processo inteiro
    /// (dois ambientes de teste sobre o mesmo banco leem os segredos um do outro, como duas aberturas do app).
    public var keyring: VaultKeyring { isRedirected ? Self.memoryKeyring : .system }

    /// `RACKY_REHEARSAL_KEY` (32 bytes em base64): quem ensaia fechar e abrir o app acha os segredos da vez passada.
    private static let memoryKeyring = VaultKeyring(
        backend: InMemoryMasterKeyBackend(key: ProcessInfo.processInfo.environment["RACKY_REHEARSAL_KEY"].flatMap { Data(base64Encoded: $0) }))
}
