import RackyPlatform
import Foundation

public struct GitCommandResult: Sendable, Equatable {
    public let exitCode: Int32
    public let stdout: String
    public let stderr: String
    public var succeeded: Bool { exitCode == 0 }

    public init(exitCode: Int32, stdout: String, stderr: String) {
        self.exitCode = exitCode
        self.stdout = stdout
        self.stderr = stderr
    }
}

/// Como o comando afeta o repositório: leituras rodam com `GIT_OPTIONAL_LOCKS=0` (06 §5.3), para não
/// disputar o `index.lock` com os agentes.
public enum GitCommandKind: Sendable {
    case read
    case write
}

public protocol GitCommandRunning: Sendable {
    /// Executa `git <arguments>` em `directory`. Lança `GitError` (`gitNotInstalled`, `timedOut`, `cancelled`,
    /// `launchFailed`); saída de erro do git volta como resultado com `exitCode != 0`.
    func run(_ arguments: [String], in directory: URL?, kind: GitCommandKind,
             timeout: Duration) async throws -> GitCommandResult
}

/// Executa o git instalado via `ProcessRunner` (fora do pool cooperativo), sem shell.
public struct GitProcessRunner: GitCommandRunning {
    public let executableURL: URL?
    private let extraEnvironment: [String: String]
    private let lookup: @Sendable () -> URL?

    /// - Parameters:
    ///   - extraEnvironment: variáveis extras (testes isolam HOME e a config global).
    ///   - lookup: sem `executableURL`, cada comando procura de novo: quem instala as Command Line Tools com o app aberto não
    ///     precisa reabri-lo para o "Try Again" funcionar.
    public init(
        executableURL: URL? = GitProcessRunner.findExecutable(), extraEnvironment: [String: String] = [:],
        lookup: @escaping @Sendable () -> URL? = { GitProcessRunner.findExecutable() }
    ) {
        self.executableURL = executableURL
        self.extraEnvironment = extraEnvironment
        self.lookup = lookup
    }

    /// O que dizer quando não há git neste Mac: o problema e o que fazer. O mesmo texto em adicionar projeto, criar sessão,
    /// clonar e no painel Files.
    public static let notInstalledMessage = "Git isn't installed. In Terminal, run xcode-select --install (Apple's developer tools include Git), or install Git from git-scm.com, then try again."

    /// O `/usr/bin/git` da Apple é um atalho para o git das ferramentas de desenvolvedor.
    static let appleShim = "/usr/bin/git"
    /// Onde o atalho procura o git de verdade: o diretório escolhido com `xcode-select`, as Command Line Tools e o Xcode.
    static let developerGits = [
        "/var/db/xcode_select_link/usr/bin/git", "/Library/Developer/CommandLineTools/usr/bin/git",
        "/Applications/Xcode.app/Contents/Developer/usr/bin/git",
    ]

    /// Primeiro `git` utilizável: `/usr/bin`, Homebrew, `/usr/local` e o `PATH` do app.
    ///
    /// Num Mac sem Xcode nem Command Line Tools o `/usr/bin/git` existe e é executável, mas só abre o diálogo "install the
    /// command line developer tools" e sai com erro a cada chamada. Sem um git de verdade por trás dele, ele não conta: o
    /// resultado é `nil` e quem chama recebe `GitError.gitNotInstalled` em vez de tratar um repositório como pasta comum.
    public static func findExecutable() -> URL? {
        let extra = (ProcessInfo.processInfo.environment["PATH"] ?? "").split(separator: ":").map(String.init)
        return findExecutable(directories: ["/usr/bin", "/opt/homebrew/bin", "/usr/local/bin"] + extra) {
            FileManager.default.isExecutableFile(atPath: $0)
        }
    }

    static func findExecutable(directories: [String], isExecutable: (String) -> Bool) -> URL? {
        for directory in directories {
            let candidate = URL(fileURLWithPath: directory).appendingPathComponent("git")
            guard isExecutable(candidate.path) else { continue }
            if candidate.path == appleShim, !developerGits.contains(where: isExecutable) { continue }
            return candidate
        }
        return nil
    }

    /// A pasta (ou uma acima dela) tem `.git`? Resposta sem rodar o git, para quando ele não está instalado: um repositório
    /// de verdade merece o aviso "Git isn't installed"; uma pasta comum continua sendo só uma pasta.
    public static func looksLikeRepository(_ directory: URL) -> Bool {
        var path = directory.standardizedFileURL.path
        while true {
            if FileManager.default.fileExists(atPath: (path as NSString).appendingPathComponent(".git")) { return true }
            let parent = (path as NSString).deletingLastPathComponent
            if parent == path || parent.isEmpty { return false }  // chegou em "/"
            path = parent
        }
    }

    public func run(_ arguments: [String], in directory: URL?, kind: GitCommandKind,
                    timeout: Duration) async throws -> GitCommandResult {
        guard let executableURL = executableURL ?? lookup() else { throw GitError.gitNotInstalled }
        var environment = extraEnvironment
        environment["GIT_TERMINAL_PROMPT"] = "0"
        environment["LC_ALL"] = "C"
        environment["GIT_ASKPASS"] = environment["GIT_ASKPASS"] ?? "/usr/bin/true"
        if kind == .read { environment["GIT_OPTIONAL_LOCKS"] = "0" }
        let request = ProcessRequest(executable: executableURL, arguments: arguments, environment: environment,
                                     currentDirectory: directory, timeout: timeout)
        do {
            let output = try await ProcessRunner.run(request)
            return GitCommandResult(exitCode: output.exitCode, stdout: output.stdoutString,
                                    stderr: output.stderrString)
        } catch let error as ProcessRunnerError {
            switch error {
            case .timedOut: throw GitError.timedOut(operation: Self.operationName(arguments))
            case .cancelled: throw GitError.cancelled
            case .launchFailed(let detail): throw GitError.launchFailed(detail)
            }
        }
    }

    static func operationName(_ arguments: [String]) -> String {
        var index = 0
        while index < arguments.count {
            if arguments[index] == "-C" { index += 2; continue }
            if arguments[index].hasPrefix("-") { index += 1; continue }
            return arguments[index]
        }
        return "git"
    }
}
