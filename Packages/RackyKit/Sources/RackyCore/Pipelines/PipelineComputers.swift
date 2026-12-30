import RackyDocker
import RackyPlatform
import Foundation

/// Um computador de um agente como o app o vê agora.
public struct PipelineComputerLook: Equatable, Sendable {
    public var item: ComputersDoc.Item
    /// A última foto, em JPEG.
    public var picture: Data?

    public init(item: ComputersDoc.Item, picture: Data? = nil) { self.item = item; self.picture = picture }

    /// nil = este já desligou.
    public init?(_ row: ComputerRow, agent: String, inCloud: Bool, session: String?) {
        let state: DocBadge
        switch row.snapshot.state {
        case .queued, .provisioning: state = .init(text: "Starting", tone: .neutral)
        case .ready, .inUse: state = row.needsYou ? .init(text: "Waiting for you", tone: .info) : .init(text: "Working", tone: .ai)
        case .stopped, .failed: return nil
        }
        let site = row.snapshot.url.flatMap { URL(string: $0)?.host() }
        self.init(
            item: .init(
                id: row.id, title: row.id, text: site.map { "\(agent), opening \($0)" } ?? agent, where: inCloud ? "Your cloud machine" : "This Mac", state: state, session: session,
                picture: row.thumbnail.map { String(UInt(bitPattern: $0.hashValue), radix: 36) }),
            picture: row.thumbnail)
    }
}

/// `computers.*`: o programa de um pipeline num computador deste Mac, e a lista de todos (`docs/pipelines/spec/06-servico.md`, "Ponte com o app").
/// Um computador daqui só vive enquanto o serviço pergunta por ele.
public actor PipelineComputers: PipelineBridgePart {
    public struct Limits: Sendable {
        /// Sem ninguém perguntar por este tempo, o serviço morreu.
        public var silence: Duration = .seconds(45)
        /// Quanto a saída de uma corrida que acabou espera por quem perdeu a última resposta.
        public var kept: Duration = .seconds(60)
        /// De quanto em quanto se olha o programa.
        public var pause: Duration = .seconds(1)
        /// Bytes de saída em cada resposta.
        public var piece = 512 * 1024
        public init() {}
    }

    private struct Run {
        let start: BridgeRequest.ComputerStart
        let began = Date()
        var state = BridgeAnswer.Run.starting
        var code: Int?
        var outcome = BackendExecOutcome(running: true)
        var asked = SuspendingClock.now
        var out = RunOutput()
        var work: Task<Void, Never>?
        var over: Bool { state != .starting && state != .running }
    }

    private let folder: URL
    private let limits: Limits
    private let scheduler: @Sendable @concurrent () async -> ComputerScheduler?
    private let agents: @Sendable @concurrent () async -> [PipelineComputerLook]
    private let teller: PipelineTeller
    private var runs: [String: Run] = [:]
    private var closed = false
    private var isHeard = false
    private let log = LogFacade(.app, category: "pipelines")

    /// - Parameter home: `$RACKY_HOME`.
    /// - Parameter agents: os computadores dos agentes, que quem mostra é a janela.
    public init(
        home: URL, limits: Limits = Limits(), scheduler: @escaping @Sendable @concurrent () async -> ComputerScheduler?,
        agents: @escaping @Sendable @concurrent () async -> [PipelineComputerLook], push: @escaping @Sendable @concurrent (BridgePush) async -> Void
    ) {
        folder = home.appendingPathComponent("pipelines/tmp", isDirectory: true)
        self.limits = limits; self.scheduler = scheduler; self.agents = agents
        teller = PipelineTeller(push: push)
    }

    public func answer(_ operation: BridgeRequest.Operation, port: Int) async -> BridgeAnswer? {
        switch operation {
        case .computersStart(let start): return await begin(start)
        case .computersPoll(let run, let after): return poll(run, after: after)
        case .computersStop(let run): await stop(run); return .done()
        case .computersList: return .computers(await items())
        case .computersPicture(let id): return await picture(of: id)
        default: return nil
        }
    }

    public func current() async -> [BridgePush] {
        isHeard = true
        let now = BridgePush.computers(await items())
        await teller.told(now)
        return [now]
    }

    public func rest() async {
        isHeard = false
        await teller.rest()
    }

    /// Alguma coisa mudou nos computadores dos agentes.
    public func changed() async {
        guard isHeard else { return }
        await teller.changed("computers") { [weak self] in (await self?.items()).map(BridgePush.computers) }
    }

    /// Quantos estão ligados por causa de um pipeline.
    public var count: Int { runs.values.count { !$0.over } }

    /// O app vai fechar: nada fica ligado.
    public func close() async {
        closed = true
        for run in runs.values { run.work?.cancel() }
        for run in Array(runs.values) { await run.work?.value }
    }

    // MARK: A corrida

    private func begin(_ start: BridgeRequest.ComputerStart) async -> BridgeAnswer {
        let folder = folder
        guard let place = await BlockingIOBridge.run({ Self.room(start.folder, in: folder) }) else { return .failed("Racky could not open the folder of this step.") }
        guard let scheduler = await scheduler() else { return .failed("Racky is still opening. Try again in a moment.") }
        let guest = UUID(), id = "run-\(guest.uuidString.lowercased())"
        do { try await scheduler.admit(guest: guest, display: .headless) } catch {
            return .failed(Self.sentence(error))
        }
        guard !closed, !Task.isCancelled else {
            await scheduler.left(guest: guest)
            return .failed("Racky is closing.")
        }
        var spec = ComputerSpec(
            name: "\(Self.word(start.pipeline))-\(id.suffix(4))", parent: "pipeline:\(start.pipeline)", display: .headless, profile: nil, proxy: "direct", proxiesAllowed: [],
            allowHosts: Self.names(start.hosts), batch: ComputerScheduler.guestBatch, run: RunFolder(root: place), computerID: guest)
        spec.onThisMac = true
        var run = Run(start: start)
        run.work = Task { [spec] in await self.live(id, spec, scheduler) }
        runs[id] = run
        await changed()
        return .run(id)
    }

    /// Liga, roda, desliga. Quando esta tarefa acaba, nada do que ela abriu está de pé.
    private func live(_ id: String, _ spec: ComputerSpec, _ scheduler: ComputerScheduler) async {
        let end = SuspendingClock.now + .seconds(runs[id]?.start.seconds ?? 0)
        var state = BridgeAnswer.Run.gone, code: Int?
        do {
            let computer = try await scheduler.provision(guest: spec)
            do { (state, code) = try await work(id, on: computer.backend, until: end) } catch { log.error("a computer of a pipeline was lost: \(ComputerScheduler.logKind(error))") }
            await computer.teardown()
        } catch where !Task.isCancelled {
            log.error("a computer of a pipeline did not start: \(ComputerScheduler.logKind(error))")
            state = .failed
            runs[id]?.outcome.stdout = Data(Self.sentence(error).utf8)
        } catch {}
        await scheduler.left(guest: spec.computerID)
        runs[id]?.state = state
        runs[id]?.code = code
        runs[id]?.outcome.running = false
        await changed()
        Task { [kept = limits.kept] in
            try? await Task.sleep(for: kept)
            self.runs[id] = nil
        }
    }

    private func work(_ id: String, on backend: any ComputerBackend, until end: SuspendingClock.Instant) async throws -> (BridgeAnswer.Run, Int?) {
        guard !Task.isCancelled, let start = runs[id]?.start else { return (.gone, nil) }
        let job = try await backend.execStart(BackendExec(argv: Self.command + start.argv, env: start.secretEnv ?? [:]))
        runs[id]?.state = .running
        await changed()
        while !Task.isCancelled, let asked = runs[id]?.asked, SuspendingClock.now < end, SuspendingClock.now - asked < limits.silence {
            let seen = try await backend.execPoll(jobID: job, wait: limits.pause)
            runs[id]?.outcome = seen
            if !seen.running { return seen.exitCode.map { ($0 == 0 ? .done : .failed, $0) } ?? (.gone, nil) }
        }
        return (.gone, nil)
    }

    /// A tela do computador só liga com o navegador do agente, que aqui não é usado: esta liga sozinha, sem as credenciais no ambiente dela.
    /// Depois roda exatamente o pedido, com as duas saídas numa só.
    static let command = ["sh", "-c", #"""
        screen=/tmp/.X11-unix/X${DISPLAY#:}
        if [ -n "$DISPLAY" ] && [ ! -e "$screen" ] && command -v Xvfb >/dev/null; then
            env -i PATH="$PATH" HOME="$HOME" Xvfb "$DISPLAY" -screen 0 1440x900x24 -nolisten tcp -ac </dev/null >/dev/null 2>&1 &
            left=50; while [ ! -e "$screen" ] && [ $left -gt 0 ]; do sleep 0.1; left=$((left - 1)); done
        fi
        exec "$@" 2>&1
        """#, "racky"]

    private func poll(_ id: String, after: Int) -> BridgeAnswer {
        guard var run = runs[id] else { return .run(.gone, out: "") }
        run.asked = .now
        let (out, all) = run.out.read(run.outcome, after: after, atMost: limits.piece)
        runs[id] = run
        // Acabou, mas ainda há saída para buscar: o serviço para de perguntar quando ouve o fim.
        return .run(run.over && !all ? .running : run.state, out: out, code: run.over && all ? run.code : nil)
    }

    private func stop(_ id: String) async {
        guard let work = runs[id]?.work else { return }
        work.cancel()
        await work.value
    }

    // MARK: A lista

    private func items() async -> [ComputersDoc.Item] {
        let ours = runs.filter { !$0.value.over }.sorted { ($0.value.began, $0.key) < ($1.value.began, $1.key) }.map { id, run in
            ComputersDoc.Item(
                id: id, title: run.start.pipeline.isEmpty ? "Pipeline" : run.start.pipeline, text: run.start.hosts.first.map { "Pipeline, opening \($0)" } ?? "Pipeline",
                where: "This Mac", state: run.state == .starting ? DocBadge(text: "Starting", tone: .info) : DocBadge(text: "Working", tone: .ai))
        }
        return await agents().map(\.item) + ours
    }

    private func picture(of id: String) async -> BridgeAnswer {
        guard let data = await agents().first(where: { $0.item.id == id })?.picture else { return .failed("This computer has no picture yet.") }
        let folder = folder, name = "picture-\(UUID().uuidString.lowercased()).jpg"
        let written = await BlockingIOBridge.run {
            (try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])) != nil
                && FileManager.default.createFile(atPath: folder.appendingPathComponent(name).path, contents: data, attributes: [.posixPermissions: 0o600])
        }
        return written ? .picture(name) : .failed("Racky could not save this picture.")
    }

    // MARK: Contas

    /// `tmp/<pipeline>/<corrida>/work`, de verdade ali: o que está em cima de `work` recebe o registro da rede, e o que está em cima disso é o que
    /// a máquina virtual vê. Devolve a pasta da corrida.
    static func room(_ path: String, in tmp: URL) -> URL? {
        let work = URL(fileURLWithPath: path, isDirectory: true).resolvingSymlinksInPath(), tmp = tmp.resolvingSymlinksInPath()
        guard path.hasPrefix("/"), work.lastPathComponent == "work", (try? work.resourceValues(forKeys: [.isDirectoryKey]))?.isDirectory == true,
              work.pathComponents.count == tmp.pathComponents.count + 3, work.pathComponents.starts(with: tmp.pathComponents) else { return nil }
        return work.deletingLastPathComponent()
    }

    /// A rede do computador confere nomes, não portas. Uma lista vazia lá quer dizer "tudo": aqui quer dizer nada.
    static func names(_ hosts: [String]) -> [String] {
        let names = hosts.map { String($0.prefix { $0 != ":" }).lowercased() }.filter { !$0.isEmpty }
        return names.isEmpty ? ["nothing.invalid"] : names
    }

    static func word(_ pipeline: String) -> String {
        let plain = String(pipeline.unicodeScalars.filter { CharacterSet.alphanumerics.contains($0) && $0.isASCII || $0 == "-" }.map(Character.init).prefix(40))
        return "pipeline-" + (plain.isEmpty ? "page" : plain)
    }

    static func sentence(_ error: any Error) -> String {
        switch error {
        case ComputerScheduler.Refusal.full: "This Mac has no memory left for another computer. It starts when one of the others ends."
        case ComputerSetupError.dockerNotRunning: "Docker isn't running. Open Docker, then try again."
        case ComputerSetupError.dockerNotInstalled: "This Mac needs Docker to run a computer. Install Docker Desktop or OrbStack and open it once, then try again."
        case let setup as ComputerSetupError: setup.localizedDescription
        default: "The computer did not start. Try again."
        }
    }
}

/// A saída de uma corrida em pedaços. Quem pede diz quantos bytes já tem; o pedaço que ele não chegou a receber sai de novo, igual.
struct RunOutput: Equatable {
    /// Bytes entregues e confirmados, no texto que saiu daqui.
    private var before = 0
    /// O último pedaço, até ele ser confirmado.
    private var piece = Data()
    /// Até onde a saída do programa já virou texto.
    private var source = 0

    /// O texto depois de `after`, e se é tudo o que há até agora.
    mutating func read(_ outcome: BackendExecOutcome, after: Int, atMost most: Int) -> (text: String, all: Bool) {
        let total = outcome.stdoutBytes, tail = outcome.stdoutTail ?? Data()
        if after >= before + piece.count {
            before += piece.count
            // Além do que cabe na memória ficam o começo e o fim: o meio de uma saída enorme não existe mais.
            if source >= outcome.stdout.count { source = max(source, total - tail.count) }
            let kept = source < outcome.stdout.count ? outcome.stdout.dropFirst(source) : tail.suffix(max(0, total - source))
            var raw = Data(kept.prefix(most))
            if outcome.running || raw.count < kept.count { raw.removeLast(Self.unfinished(raw)) }
            source += raw.count
            piece = Data(String(decoding: raw, as: UTF8.self).utf8)
        }
        let all = source >= total || source >= outcome.stdout.count && tail.isEmpty
        return (String(decoding: piece.dropFirst(min(max(0, after - before), piece.count)), as: UTF8.self), all)
    }

    /// Quantos bytes do fim são o começo de uma letra que ainda não chegou inteira.
    private static func unfinished(_ data: Data) -> Int {
        for (back, byte) in data.suffix(4).reversed().enumerated() {
            if byte & 0xC0 == 0x80 { continue }
            let long = byte >= 0xF0 ? 4 : byte >= 0xE0 ? 3 : byte >= 0xC0 ? 2 : 1
            return long > back + 1 ? back + 1 : 0
        }
        return 0
    }
}
