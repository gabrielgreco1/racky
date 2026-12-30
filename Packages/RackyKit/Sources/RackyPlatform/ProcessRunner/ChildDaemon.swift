import Foundation
import Synchronization

/// `rackyd` como processo filho do app ou do bench (06 §1.2, "modo degradado e testes"): mesmo binário e protocolo,
/// `RACKY_HOME` próprio, `bind` em `<home>/run/ptyd-v1.sock`. O launchd o substitui na T1-24.
public final class ChildDaemon: Sendable {
    public let home: URL
    public var socketPath: String { home.appendingPathComponent("run/ptyd-v1.sock").path }
    private let process = Mutex<Process?>(nil)

    /// - Parameter home: raiz do daemon; criada com `0700` se não existir (o caminho do socket precisa caber em 104 bytes).
    public init(home: URL) {
        self.home = home
    }

    /// Diretório temporário curto, no formato que os testes usam.
    public static func temporaryHome(prefix: String) -> URL {
        URL(fileURLWithPath: "/tmp/\(prefix)-\(UInt32.random(in: 0 ... 0xFFFFFF))", isDirectory: true)
    }

    public var pid: Int32 { process.withLock { $0?.processIdentifier ?? 0 } }

    /// Executável padrão: `rackyd` ao lado do binário em execução (bundle do app ou diretório de build).
    public static func defaultExecutable(relativeTo executable: URL? = Bundle.main.executableURL) -> URL? {
        executable?.resolvingSymlinksInPath().deletingLastPathComponent().appendingPathComponent("rackyd")
    }

    /// Uma cópia do meio de um build ou um download cortado não traz o `rackyd`.
    public static func isThere(_ executable: URL?) -> Bool { executable.map { FileManager.default.isExecutableFile(atPath: $0.path) } ?? false }

    /// Launcher do LaunchAgent (`rackyd-launch`, ver `Sources/rackyd-launch/main.c`): é o binário a que o launchd prende o job.
    public static func launcherExecutable(relativeTo executable: URL? = Bundle.main.executableURL) -> URL? {
        executable?.resolvingSymlinksInPath().deletingLastPathComponent().appendingPathComponent("rackyd-launch")
    }

    /// Flag do `rackyd` que o faz sair quando o processo que o iniciou some. Só testes a usam: no produto os terminais
    /// sobrevivem ao app, e o daemon só sai por `shutdown` ou ocioso.
    public static let exitWithParentFlag = "--exit-with-parent"

    /// - Parameter exitWithParent: só testes (ver `exitWithParentFlag`).
    public func start(executable: URL, idleExitSeconds: Int = 0, exitWithParent: Bool = false) throws {
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let child = Process()
        child.executableURL = executable
        child.arguments = ["--idle-exit", "\(idleExitSeconds)", "--home", home.path] + (exitWithParent ? [Self.exitWithParentFlag] : [])
        child.standardOutput = FileHandle.nullDevice
        child.standardError = FileHandle.nullDevice
        try child.run()
        process.withLock { $0 = child }
    }

    public func terminate() {
        process.withLock { child in
            if let child, child.isRunning { kill(child.processIdentifier, SIGKILL) }  // o daemon ignora SIGTERM (F30)
            child = nil
        }
    }

    public func removeHome() {
        try? FileManager.default.removeItem(at: home)
    }
}
