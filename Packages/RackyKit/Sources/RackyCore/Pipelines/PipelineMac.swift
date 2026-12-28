import RackyPlatform
import Foundation

/// O que só a janela do app faz. A implementação de verdade mora na UI; um teste grava o que foi pedido.
@MainActor
public protocol PipelineMacHost: AnyObject, Sendable {
    func openPage(_ url: URL) async throws
    /// Sempre num editor: o app padrão de um `.py` ou `.command` é quem o executa.
    func openFile(_ file: URL, line: Int?) async throws
    /// Uma aba de terminal que roda exatamente `argv`, sem shell no meio.
    func openTerminal(title: String, argv: [String]) async throws
    func notify(title: String, text: String, open: PipelineTopic?) async
    /// Mostra o que será feito e pede Touch ID ou a senha do Mac. Cancelada: fecha o que abriu.
    func confirm(title: String, lines: [String]) async throws -> Bool
    /// A pessoa entra num site, numa janela que não guarda nada. Só os cookies que `hosts` receberiam, e o nome com que a janela se apresentou;
    /// nil = ela fechou sem entrar. Cancelada: fecha a janela.
    func signIn(title: String, address: URL, hosts: [String]) async throws -> (cookies: [BridgeCookie], agent: String, at: String)?
}

/// O que o serviço pede ao Mac (`open`, `terminal.open`, `notify`, `person.confirm`, `window.sign_in`), conferido antes de chegar à janela.
public actor PipelineMac: PipelineBridgePart {
    /// Uma recusa com a frase que vai para a tela.
    public struct Refusal: Error, Equatable, Sendable {
        public var text: String
        public init(_ text: String) { self.text = text }
    }

    private let host: any PipelineMacHost
    private let home: URL
    private let environment: @Sendable @concurrent () async -> [String: String]
    /// Quanto o serviço espera por um "sim" da pessoa.
    private let patience: Duration
    private var asking = false, entering = false

    /// - Parameter environment: o do serviço; o login da nuvem roda o mesmo programa que o serviço usa depois.
    public init(host: any PipelineMacHost, home: URL, patience: Duration = .seconds(300), environment: @escaping @Sendable @concurrent () async -> [String: String]) {
        self.host = host; self.home = home; self.patience = patience; self.environment = environment
    }

    public func answer(_ operation: BridgeRequest.Operation, port: Int) async -> BridgeAnswer? {
        do {
            switch operation {
            case .openPage(let url):
                try await check(url, port)
                try await host.openPage(url)
            case .openFile(let path, let line):
                let home = home
                guard let file = await BlockingIOBridge.run({ Self.file(path, home: home) }) else { throw Refusal("Racky only opens files of your pipelines.") }
                try await host.openFile(file, line: line)
            case .terminalOpen(let title, let program, let args):
                try await host.openTerminal(title: title, argv: [try await find(program)] + args)
            case .notify(let title, let text, let topic):
                await host.notify(title: title, text: text, open: topic)
            case .personConfirm(let title, let lines):
                return .confirmed(try await confirm(title, lines))
            case .windowSignIn(let title, let address, let hosts):
                try await check(address, port)
                guard let signed = try await signIn(title, address, hosts) else { return .closed }
                return .cookies(signed.cookies, agent: signed.agent, at: signed.at)
            default: return nil
            }
            return .done()
        } catch let refusal as Refusal {
            return .failed(refusal.text)
        } catch {
            return .failed(error.localizedDescription)
        }
    }

    // MARK: O que pode ser aberto

    private func check(_ url: URL, _ port: Int) async throws {
        let development = await environment()["RACKY_CONTROL_DEV"] == "1"
        guard Self.mayOpen(url, port: port, development: development) else { throw Refusal("Racky does not open this address.") }
    }

    /// Um site, ou a página deste serviço. Outra porta deste Mac é o programa de outra pessoa.
    public static func mayOpen(_ url: URL, port: Int, development: Bool) -> Bool {
        guard url.user() == nil, url.password() == nil, let host = url.host()?.lowercased(), !host.isEmpty else { return false }
        if url.scheme == "https" { return true }
        guard url.scheme == "http" else { return false }
        if ["localhost", "127.0.0.1", "::1", "[::1]"].contains(host) { return development || url.port == port }
        return development && host.hasSuffix(".localhost")
    }

    /// O arquivo de verdade, se ele mora na pasta de um pipeline. Um atalho para fora dela não conta.
    static func file(_ path: String, home: URL) -> URL? {
        struct Link: Decodable { let folder: String }
        guard path.hasPrefix("/") else { return nil }
        let file = URL(fileURLWithPath: path).resolvingSymlinksInPath()
        guard (try? file.resourceValues(forKeys: [.isRegularFileKey]))?.isRegularFile == true else { return nil }
        let root = home.appendingPathComponent("pipelines", isDirectory: true)
        let inside = ((try? FileManager.default.contentsOfDirectory(atPath: root.path)) ?? []).contains { name in
            guard let data = try? Data(contentsOf: root.appendingPathComponent(name).appendingPathComponent("link.json")),
                  let link = try? JSONDecoder().decode(Link.self, from: data), link.folder.hasPrefix("/") else { return false }
            let folder = URL(fileURLWithPath: link.folder, isDirectory: true).resolvingSymlinksInPath().pathComponents
            return folder.count > 1 && file.pathComponents.starts(with: folder)
        }
        return inside ? file : nil
    }

    private func find(_ program: BridgeRequest.CloudProgram) async throws -> String {
        let environment = await environment()
        // Em desenvolvimento, só os programas de mentira: um teste nunca abre o login de uma nuvem de verdade.
        let folders = environment["RACKY_CONTROL_PROGRAMS"].map { [$0] } ?? (environment["PATH"] ?? "").split(separator: ":").map(String.init)
        let found = await BlockingIOBridge.run {
            folders.filter { $0.hasPrefix("/") }.map { $0 + "/" + program.rawValue }.first { FileManager.default.isExecutableFile(atPath: $0) }
        }
        guard let found else { throw Refusal("The \(program.title) tool is not on this Mac. Install it, then try again.") }
        return found
    }

    // MARK: A pessoa confirma

    private func confirm(_ title: String, _ lines: [String]) async throws -> Bool {
        guard !asking else { throw Refusal("Racky is already asking you to confirm something on this Mac. Answer that first.") }
        asking = true
        defer { asking = false }
        let host = host
        return try await wait { try await host.confirm(title: title, lines: lines) } ?? false
    }

    private func signIn(_ title: String, _ address: URL, _ hosts: [String]) async throws -> (cookies: [BridgeCookie], agent: String, at: String)? {
        guard !entering else { throw Refusal("Another sign-in window is open on this Mac. Finish that one first.") }
        entering = true
        defer { entering = false }
        let host = host
        return try await wait { try await host.signIn(title: title, address: address, hosts: hosts) } ?? nil
    }

    /// nil = o serviço parou de esperar: uma resposta depois disso não valeria nada.
    private func wait<T: Sendable>(_ body: @escaping @Sendable @concurrent () async throws -> T) async throws -> T? {
        let patience = patience
        let ask = Task { try await body() }
        let late = Task { try await Task.sleep(for: patience); ask.cancel() }
        defer { late.cancel() }
        do {
            return try await withTaskCancellationHandler { try await ask.value } onCancel: { ask.cancel() }
        } catch is CancellationError { return nil }
    }
}

extension BridgeRequest.CloudProgram {
    var title: String {
        switch self {
        case .aws: "AWS"
        case .gcloud: "Google Cloud"
        case .az: "Azure"
        }
    }
}
