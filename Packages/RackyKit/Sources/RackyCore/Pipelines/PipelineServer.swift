import RackyPlatform
import Foundation

/// O serviço local dos pipelines na vida do app (`docs/pipelines/spec/06-servico.md`, "Partida"): prepara o Python e a cópia, sobe o processo,
/// entrega porta e chave a quem pergunta, segura a ponte e sobe de novo quando ele cai.
///
/// Uma tela lê `states()` e usa `client`: o primeiro pedido liga o serviço e espera ele responder. Cada processo tem uma chave nova, então
/// ninguém guarda `PipelineEndpoint`.
public actor PipelineServer {
    public enum State: Equatable, Sendable {
        /// Ninguém precisou dele ainda, ou o app está fechando.
        case off
        /// Baixando o Python, uma vez por versão do app. `progress` de 0 a 1; nil = abrindo o que baixou.
        case preparing(progress: Double?)
        case starting
        case on
        /// Desistiu. A frase vai para a tela, com "Try again" (`retry()`).
        case failed(String)
    }

    /// O que muda entre o app, o desenvolvimento e um teste.
    public struct Setup: Sendable {
        public typealias Program = @Sendable @concurrent (@escaping @Sendable (PinnedPython.Step) -> Void) async throws -> URL
        /// `$RACKY_HOME`.
        public var home: URL
        /// A pasta `runtime/pipelines` do app ou do repositório; nil = este Racky veio sem ela.
        public var source: URL?
        public var version: String
        public var automation: Bool
        /// O ambiente inteiro do processo: nada é herdado do app.
        public var environment: @Sendable @concurrent () async -> [String: String]
        /// No lugar do Python que o app baixa.
        public var python: Program?
        /// A espera antes de cada nova partida. Uma queda a mais do que esperas, seguidas, e ele desiste.
        public var delays: [Duration] = [.seconds(1), .seconds(2), .seconds(5), .seconds(30)]
        /// De pé por este tempo, a próxima queda é a primeira de novo.
        public var steady: Duration = .seconds(60)
        /// Para dizer que está pronto, e depois para a ponte ligar.
        public var patience: Duration = .seconds(15)

        public init(home: URL, source: URL?, version: String, automation: Bool = false, environment: @escaping @Sendable @concurrent () async -> [String: String]) {
            self.home = home; self.source = source; self.version = version; self.automation = automation; self.environment = environment
        }
    }

    /// Onde os agentes seguintes ligam o que é deles, e por onde o app empurra o que mudou.
    public nonisolated let bridge = PipelineBridgeHost()

    private let setup: Setup
    private let log = LogFacade(.app, category: "pipelines")
    private var state = State.off
    private var watchers: [UUID: AsyncStream<State>.Continuation] = [:]
    private var place: PipelineEndpoint?
    /// O processo desta volta. Solto só depois de parado.
    private var process: ServiceProcess?
    private var runner: Task<Void, Never>?
    private var attached = false, wanted = false, closed = false

    public init(_ setup: Setup) { self.setup = setup }

    // MARK: Quem usa

    /// Os pedidos das telas. Com o serviço parado, o primeiro o liga; enquanto ele sobe, esperam; se ele desistiu, falham com a frase.
    public nonisolated var client: PipelineClient { PipelineClient { [self] in try await endpoint() } }

    /// O estado de agora e cada mudança.
    public func states() -> AsyncStream<State> {
        let (stream, out) = AsyncStream<State>.makeStream(bufferingPolicy: .bufferingNewest(1))
        let id = UUID()
        out.yield(state)
        watchers[id] = out
        out.onTermination = { [weak self] _ in Task { await self?.forget(id) } }
        return stream
    }

    /// Quanto do Python já baixou, enquanto baixa.
    var progress: Double? { if case .preparing(let progress) = state { progress } else { nil } }

    public func endpoint() async throws -> PipelineEndpoint {
        ensure()
        for await now in states() {
            switch now {
            case .on: if let place { return place }
            case .failed(let text): throw PipelineProblem(.stopped, text: text)
            case .off where closed: throw PipelineProblem(.stopped, text: Self.closing)
            case .off, .preparing, .starting: break
            }
        }
        try Task.checkCancellation()
        throw PipelineProblem(.stopped, text: Self.closing)
    }

    /// Liga se está desligado. Depois de desistir, só `retry()`: uma tela que pergunta sozinha não recomeça as quedas.
    public func ensure() {
        guard state == .off, !closed else { return }
        wanted = true
        show(.starting)
        begin()
    }

    /// "Try again" e o comando `racky pipeline`: um gesto da pessoa.
    public func retry() {
        if case .failed = state { show(.off) }
        ensure()
    }

    // MARK: Vida do app

    /// O app abriu os dados e sabe responder à ponte. Só daqui em diante algo roda: já, se uma tela pediu antes ou se um pipeline roda neste Mac.
    public func attach(_ parts: [any PipelineBridgePart]) async {
        await bridge.use(parts)
        attached = true
        let home = setup.home
        if !wanted, await BlockingIOBridge.run({ Self.runsHere(home) }) { ensure() }
        begin()
    }

    /// O app não conseguiu abrir os dados: quem espera recebe a frase em vez de esperar para sempre.
    public func refuse(_ text: String) { if !attached { show(.failed(text)) } }

    /// O app está saindo. Volta com o processo acabado (5 s para ele guardar tudo, 2 s mais para o forçar) e nada o liga de novo.
    public func stop() async {
        closed = true
        runner?.cancel()
        show(.off)
        // Ainda preparando: não há processo, e nenhum nasce depois do cancelamento. Esperar seguraria o ⌘Q pelo shell da pessoa.
        guard process != nil else { return }
        await runner?.value
        await process?.stop()
        process = nil
    }

    // MARK: As voltas

    private static let closing = "Racky is closing. Open it again to use pipelines."
    static let full = "This Mac has no free disk space left, so pipelines could not start. Free up some space and try again."
    private static let broken = "This copy of Racky is missing a part. Install Racky again."

    private enum Turn {
        /// Tentar de novo não muda nada sozinho: vai direto para a tela.
        case refused(String)
        case fell(String)
    }

    private func begin() {
        guard attached, wanted, runner == nil, !closed, state == .starting else { return }
        runner = Task {
            let gaveUp = await run()
            runner = nil
            if let gaveUp { show(.failed(gaveUp)) }
        }
    }

    /// Volta quando o app fecha (nil) ou com a frase de quem desistiu.
    private func run() async -> String? {
        var falls = 0
        while !Task.isCancelled {
            let began = ContinuousClock.now
            let turn = await turn()
            place = nil
            if Task.isCancelled { return nil }
            switch turn {
            case .refused(let text):
                log.error("did not start: \(text)")
                return text
            // O próprio serviço morreu sem espaço para gravar: tentar de novo sozinho só repete.
            case .fell(let line) where line.contains("No space left on device"):
                log.error("stopped: \(line)")
                return Self.full
            case .fell(let line):
                falls = ContinuousClock.now - began > setup.steady ? 1 : falls + 1
                log.error("stopped, \(falls) in a row: \(line)")
                guard falls <= setup.delays.count else { return "Pipelines stopped working. \(line)" }
                show(.starting)
                try? await Task.sleep(for: setup.delays[falls - 1])
            }
        }
        return nil
    }

    /// Do preparo até o processo acabar.
    private func turn() async -> Turn {
        guard let source = setup.source, let copy = PipelineServiceCopy(source: source, home: setup.home, version: setup.version) else { return .refused(Self.broken) }
        let pinned = setup.python == nil ? (try? PinnedPython.Release.read(in: source)).flatMap { PinnedPython(release: $0, home: setup.home) } : nil
        guard let python = setup.python ?? pinned.map({ pinned in { try await pinned.ensure(step: $0) } }) else { return .refused(Self.broken) }

        let program: URL, folder: URL
        do {
            // Um canal, e não uma tarefa por passo: o passo atrasado de um download não pode aparecer depois do seguinte.
            let (steps, step) = AsyncStream<PinnedPython.Step>.makeStream(bufferingPolicy: .bufferingNewest(1))
            let shown = Task { for await one in steps { prepared(one) } }
            defer { shown.cancel() }
            program = try await python { step.yield($0) }
            step.finish()
            await shown.value
            show(.starting)
            folder = try await BlockingIOBridge.run { Result { try copy.prepare() } }.get()
        } catch {
            if !(error is PinnedPython.Failure), DiskSpace.isFull(error) { return .refused(Self.full) }
            return .refused((error as? any LocalizedError)?.errorDescription ?? "Racky could not get pipelines ready: \(error.localizedDescription)")
        }

        let key = Self.newKey(), environment = await setup.environment()
        guard !Task.isCancelled else { return .fell("") }
        let service: ServiceProcess
        do {
            service = try ServiceProcess.launch(
                executable: program, arguments: ["-I", "-B", folder.appendingPathComponent("start.py").path, "--home", setup.home.path], environment: environment)
        } catch {
            guard case .launch(let why)? = error as? ServiceProcess.Failure else { return .refused(error.localizedDescription) }
            return .refused("Racky could not start pipelines: \(why)")
        }
        process = service
        let port: Int
        do {
            let hello = Hello(app_key: key, version: setup.version, automation: setup.automation)
            try service.send(String(decoding: try JSONEncoder().encode(hello), as: UTF8.self))
            let line = try await service.firstLine(within: setup.patience)
            guard let said = try? JSONDecoder().decode(Reply.self, from: Data(line.utf8)) else {
                await service.stop()
                return .fell("It answered something else instead of starting.")
            }
            guard said.ready, let ready = said.port else {
                await service.stop()
                return .refused(said.error ?? "Pipelines did not start. Try again.")
            }
            port = ready
        } catch {
            // Mudo: solta a trava antes da próxima volta. Fechado pelo app: quem o para é `stop()`.
            if !Task.isCancelled { await service.stop() }
            return .fell(Self.lastLine(service.errorTail))
        }
        if let pinned { Task { await pinned.removeOld() } }
        Task { await BlockingIOBridge.run { copy.removeOld() } }

        let here = PipelineEndpoint(port: port, key: key), host = bridge
        let serving = Task { await host.serve(PipelineClient { here }, port: port) { [weak self] in await self?.connected(here, service) } }
        let late = Task { [patience = setup.patience] in
            try await Task.sleep(for: patience)
            if place == nil { await service.stop() }
        }
        _ = await service.waitUntilExit()
        late.cancel()
        serving.cancel()
        return .fell(Self.lastLine(service.errorTail))
    }

    /// Só com a ponte ligada: antes disso o serviço responderia "Open Racky to use this" ao primeiro clique.
    private func connected(_ here: PipelineEndpoint, _ service: ServiceProcess) {
        guard process === service, place != here, !closed else { return }
        place = here
        log.publicInfo("service is on")
        show(.on)
    }

    private func prepared(_ step: PinnedPython.Step) {
        guard !closed else { return }
        switch step {
        case .downloading(let done, let total): show(.preparing(progress: total > 0 ? min(1, Double(done) / Double(total)) : nil))
        case .preparing: show(.preparing(progress: nil))
        }
    }

    private func show(_ new: State) {
        guard state != new, !closed || new == .off else { return }
        state = new
        for watcher in watchers.values { watcher.yield(new) }
    }

    private func forget(_ id: UUID) { watchers[id] = nil }

    private struct Hello: Encodable { let app_key: String, version: String, automation: Bool }
    private struct Reply: Decodable { let ready: Bool, port: Int?, error: String? }

    /// 32 bytes do sistema, em 43 letras.
    static func newKey() -> String {
        var random = SystemRandomNumberGenerator()
        return Data((0..<32).map { _ in UInt8.random(in: .min ... .max, using: &random) }).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }

    /// A última linha de um traceback do Python é a que diz o que houve.
    static func lastLine(_ errors: String) -> String {
        errors.split(whereSeparator: \.isNewline).map { $0.trimmingCharacters(in: .whitespaces) }.last { !$0.isEmpty }.map { String($0.prefix(300)) }
            ?? "It ended without saying why."
    }

    /// O serviço já rodou nesta casa: antes da primeira vez não existe pasta nenhuma.
    public static func isUsed(_ home: URL) -> Bool { FileManager.default.fileExists(atPath: home.appendingPathComponent("pipelines", isDirectory: true).path) }

    /// O registro do serviço; nil = ele ainda não chegou a rodar.
    public static func log(in home: URL) -> URL? {
        let file = home.appendingPathComponent("pipelines/service.log")
        return FileManager.default.fileExists(atPath: file.path) ? file : nil
    }

    /// Algum pipeline roda neste Mac? O registro do serviço diz, sem precisar dele de pé.
    static func runsHere(_ home: URL) -> Bool {
        struct Deployment: Decodable { let place: String }
        let root = home.appendingPathComponent("pipelines", isDirectory: true)
        return ((try? FileManager.default.contentsOfDirectory(atPath: root.path)) ?? []).contains { name in
            ["deployment.json", "deployment.copy.json"].contains { file in
                guard let data = try? Data(contentsOf: root.appendingPathComponent(name).appendingPathComponent(file)) else { return false }
                return (try? JSONDecoder().decode(Deployment.self, from: data))?.place == "mac"
            }
        }
    }
}
