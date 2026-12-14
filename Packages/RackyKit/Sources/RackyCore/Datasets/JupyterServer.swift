import Foundation
import RackyPlatform
import Synchronization

/// O JupyterLab local dos notebooks: um servidor só, que serve todas as pastas de `root`. Sobe pelo `uv` (que baixa o JupyterLab e o
/// pandas na primeira vez), só em 127.0.0.1, com um token por execução. Quando não sobe, `Failure` diz o porquê de verdade: sem `uv`,
/// sem rede no primeiro download, porta ocupada, ou a última linha que o processo escreveu antes de sair.
public actor JupyterServer {
    public enum Failure: Error, Equatable, Sendable {
        /// O `uv` não está instalado (é o caso de um Mac recém-configurado).
        case uvMissing
        /// O `uv` não conseguiu baixar o JupyterLab (primeiro uso sem rede); `detail` é a última linha dele.
        case offline(detail: String)
        /// Outro programa pegou a porta entre a escolha e a subida.
        case portTaken
        /// O processo saiu antes de responder; `detail` é a última linha do stderr (vazia se não escreveu nada).
        case stopped(detail: String)
        /// Passou o prazo sem resposta; `detail` é a última linha do stderr.
        case noAnswer(minutes: Int, detail: String)
        /// Nem começou (o `/bin/sh` não rodou, a pasta não pôde ser criada).
        case launch(String)
    }

    /// Onde o servidor responde e o token dele.
    public struct Endpoint: Sendable, Equatable {
        public var base: URL
        public var token: String

        public init(base: URL, token: String) { self.base = base; self.token = token }

        /// O JupyterLab aberto direto no `.ipynb` de um notebook.
        public func labURL(notebook: String) -> URL {
            var parts = URLComponents(url: base.appendingPathComponent("doc/tree/\(notebook)/\(notebook).ipynb"), resolvingAgainstBaseURL: false)
            parts?.queryItems = [URLQueryItem(name: "token", value: token)]
            return parts?.url ?? base
        }
    }

    public let root: URL
    private let uv: @Sendable () -> String?
    private let startTimeout: Duration
    private var process: ManagedProcess?
    private var endpoint: Endpoint?
    private var starting: Task<Endpoint, Error>?
    /// Conta as subidas: a saída de um processo antigo não derruba o estado do novo.
    private var generation = 0
    private let log = LogFacade(.app, category: "notebooks")

    public init(root: URL = NotebookLibrary.defaultRoot, uv: @escaping @Sendable () -> String? = { JupyterServer.uvPath() }, startTimeout: Duration = .seconds(900)) {
        self.root = root
        self.uv = uv
        self.startTimeout = startTimeout
    }

    /// `uv` fora do PATH dos apps do Finder: procura nos lugares de instalação comuns.
    public static func uvPath() -> String? {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        return ["/opt/homebrew/bin/uv", "/usr/local/bin/uv", "\(home)/.local/bin/uv", "\(home)/.cargo/bin/uv"]
            .first { FileManager.default.isExecutableFile(atPath: $0) }
    }

    /// O `uv` desta instância (o mesmo que o servidor usa), para rodar as células geradas no mesmo ambiente.
    public nonisolated func uvExecutable() -> String? { uv() }

    /// O servidor de pé. Uma subida por vez: duas chamadas simultâneas (abrir dois notebooks) esperam a mesma, em vez de matar o
    /// servidor uma da outra. `willStart` avisa quando vai haver espera (a tela mostra "Starting Jupyter…").
    public func ensure(willStart: (@Sendable @concurrent () async -> Void)? = nil) async throws -> Endpoint {
        if let endpoint, process != nil { return endpoint }
        if let starting { return try await starting.value }
        await willStart?()
        if let starting { return try await starting.value }
        let task = Task { try await self.start() }
        starting = task
        defer { starting = nil }
        return try await task.value
    }

    public func stop() {
        generation += 1
        process?.terminate()
        process = nil
        endpoint = nil
    }

    private func exited(_ exitedGeneration: Int) {
        guard exitedGeneration == generation else { return }
        process = nil
        endpoint = nil
    }

    private func start() async throws -> Endpoint {
        guard let uv = uv() else { throw Failure.uvMissing }
        do { try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true) } catch {
            throw Failure.launch(error.localizedDescription)
        }
        // Um servidor que sobrou de uma execução anterior (app encerrado à força) sai antes; e um nosso que morreu pela metade também.
        await Self.killStale(ownerFile: ownerFile)
        stop()
        let port = Self.freePort()
        let token = UUID().uuidString.replacingOccurrences(of: "-", with: "")
        // Este servidor morre junto com o app: o shell vigia o processo do Racky e, quando ele some (ou o shell recebe TERM),
        // encerra o uv e o Python filho.
        let watch = #"""
        "$@" & c=$!
        stop() { pkill -TERM -P $c 2>/dev/null; kill -TERM $c 2>/dev/null; }
        trap 'stop; exit 0' TERM INT
        while kill -0 \#(ProcessInfo.processInfo.processIdentifier) 2>/dev/null && kill -0 $c 2>/dev/null; do sleep 2; done
        stop
        """#
        // Tema escuro como o app, sem o aviso de notícias, e salvando sozinho a cada 10 s (configurações só deste servidor).
        let settings = root.appendingPathComponent(".jupyter-settings", isDirectory: true)
        Self.writeSettings(to: settings)
        var environment = ProcessInfo.processInfo.environment
        environment["JUPYTERLAB_SETTINGS_DIR"] = settings.path
        environment["JUPYTER_TOKEN"] = token  // fora do argv (`ps` não mostra); o Jupyter lê daqui
        let child: ManagedProcess
        do {
            // Pelo `ManagedProcess` (RackyPlatform): stdin vazio, stdout descartado e o fim do stderr guardado, que é de onde sai o
            // motivo quando o Jupyter não sobe.
            child = try ManagedProcess.launch(
                executable: URL(fileURLWithPath: "/bin/sh"),
                arguments: [
                    "-c", watch, Self.watcherName,
                    uv, "tool", "run", "--from", "jupyterlab", "--with", "pandas", "--with", "matplotlib", "jupyter-lab",
                    "--no-browser", "--port", "\(port)", "--ServerApp.port_retries=0", "--ServerApp.ip=127.0.0.1",
                    "--ServerApp.root_dir=\(root.path)", "--LabApp.news_url=",
                    // `window.jupyterapp` na página: é por ele que o app pede ao JupyterLab para salvar antes de mexer no arquivo.
                    "--LabApp.expose_app_in_browser=True",
                ],
                environment: environment, currentDirectory: root)
        } catch {
            throw Failure.launch(error.localizedDescription)
        }
        generation += 1
        let current = generation
        process = child
        Self.writeOwner(child.pid, to: ownerFile)
        let exit = ExitFlag()
        Task { [weak self] in
            _ = await child.waitUntilExit()
            exit.set()
            await self?.exited(current)
        }
        let base = URL(string: "http://127.0.0.1:\(port)/") ?? root
        var request = URLRequest(url: base.appendingPathComponent("api/status"))
        request.setValue("token \(token)", forHTTPHeaderField: "Authorization")
        request.timeoutInterval = 5
        // Primeira vez baixa JupyterLab e pandas via `uv` (pode levar vários minutos): espera até o prazo, saindo antes se o processo morrer.
        let deadline = ContinuousClock.now + startTimeout
        while ContinuousClock.now < deadline, !exit.isSet {
            if let (_, response) = try? await URLSession.shared.data(for: request), (response as? HTTPURLResponse)?.statusCode == 200 {
                guard current == generation else { break }
                let ready = Endpoint(base: base, token: token)
                endpoint = ready
                log.publicInfo("jupyter ready")
                return ready
            }
            try? await Task.sleep(for: .milliseconds(500))
        }
        let failure = Self.failure(stderr: child.stderrTail, exited: exit.isSet, minutes: Int(startTimeout.components.seconds / 60))
        if current == generation { stop() }
        log.error("jupyter did not start")
        throw failure
    }

    // MARK: Por que não subiu

    /// A última linha com texto do stderr, sem o token do servidor e com tamanho de frase.
    static func lastLine(_ stderr: String) -> String {
        let line = stderr.split(whereSeparator: \.isNewline).map { $0.trimmingCharacters(in: .whitespaces) }.last { !$0.isEmpty } ?? ""
        let scrubbed = line.replacingOccurrences(of: #"token=[0-9A-Za-z]+"#, with: "token=…", options: .regularExpression)
        return String(scrubbed.prefix(300))
    }

    /// O motivo, lido do que o `uv` e o Jupyter escreveram.
    static func failure(stderr: String, exited: Bool, minutes: Int) -> Failure {
        let text = stderr.lowercased()
        let detail = lastLine(stderr)
        let offline = ["failed to fetch", "dns error", "error sending request", "are you offline", "network is unreachable", "failed to download", "could not connect"]
        if offline.contains(where: text.contains) { return .offline(detail: detail) }
        if text.contains("already in use") || (text.contains("is not available") && text.contains("port")) { return .portTaken }
        return exited ? .stopped(detail: detail) : .noAnswer(minutes: minutes, detail: detail)
    }

    // MARK: Arquivos do servidor

    static func writeSettings(to folder: URL) {
        let files = [
            "@jupyterlab/apputils-extension/themes.jupyterlab-settings": #"{"theme": "JupyterLab Dark"}"#,
            "@jupyterlab/apputils-extension/notification.jupyterlab-settings": #"{"fetchNews": "false", "checkForUpdates": false}"#,
            // O padrão é 120 s: com 10 s, o que o usuário digitou já está no disco quando "Load into notebook" recarrega a página.
            "@jupyterlab/docmanager-extension/plugin.jupyterlab-settings": #"{"autosave": true, "autosaveInterval": 10}"#,
        ]
        for (path, text) in files {
            let url = folder.appendingPathComponent(path)
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? Data(text.utf8).write(to: url)
        }
    }

    /// Nome do shell vigia no `ps` (é por ele que `killStale` reconhece um servidor nosso).
    static let watcherName = "racky-jupyter"

    /// Arquivo que marca o servidor desta pasta de dados: `<pid do app> <pid do shell vigia>`.
    var ownerFile: URL { root.appendingPathComponent(".server-owner") }

    public static func writeOwner(_ shellPID: Int32, to file: URL, appPID: Int32 = ProcessInfo.processInfo.processIdentifier) {
        try? Data("\(appPID) \(shellPID)".utf8).write(to: file, options: .atomic)
    }

    /// Encerra o servidor que ESTE app iniciou e ficou órfão (app encerrado à força). Só mexe no processo anotado em `ownerFile`: se o
    /// app dono ainda vive (outra instância com esta pasta) ou o pid não é mais o shell vigia do Jupyter, não toca em nada.
    public static func killStale(ownerFile file: URL, ownPID: Int32 = ProcessInfo.processInfo.processIdentifier) async {
        guard let text = try? String(contentsOf: file, encoding: .utf8) else { return }
        let pids = text.split(separator: " ").compactMap { Int32($0) }
        guard pids.count == 2, pids[0] != ownPID, pids[1] > 1 else { return }
        if kill(pids[0], 0) == 0 || errno == EPERM { return }  // o dono ainda vive: o arquivo é dele
        defer { try? FileManager.default.removeItem(at: file) }
        guard await commandLine(of: pids[1])?.contains(watcherName) == true else { return }
        kill(pids[1], SIGTERM)  // o shell vigia encerra o uv e o Python filho
    }

    private static func commandLine(of pid: Int32) async -> String? {
        let output = try? await ProcessRunner.run(ProcessRequest(
            executable: URL(fileURLWithPath: "/bin/ps"), arguments: ["-p", "\(pid)", "-o", "command="], timeout: .seconds(5)))
        let text = (output?.stdoutString ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }

    static func freePort() -> Int {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        defer { close(fd) }
        var address = sockaddr_in()
        address.sin_family = sa_family_t(AF_INET)
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
        address.sin_port = 0
        var length = socklen_t(MemoryLayout<sockaddr_in>.size)
        _ = withUnsafeMutablePointer(to: &address) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, length) } }
        _ = withUnsafeMutablePointer(to: &address) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { getsockname(fd, $0, &length) } }
        return Int(UInt16(bigEndian: address.sin_port))
    }
}

/// "O processo saiu", lido do laço de espera sem passar pelo ator.
private final class ExitFlag: Sendable {
    private let value = Mutex(false)
    var isSet: Bool { value.withLock { $0 } }
    func set() { value.withLock { $0 = true } }
}
