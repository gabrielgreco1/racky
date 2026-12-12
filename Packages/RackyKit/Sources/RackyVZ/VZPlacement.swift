import Foundation
import RackyCore
import RackyDocker
import RackyPlatform

/// Onde cada computador roda (VM compartilhada, padrão desde 12/2026): os computadores de uma sessão dividem uma VM (`VZPod`) até
/// `computersPerVM`; o seguinte da mesma sessão abre outra; sessões diferentes nunca dividem. A VM sobe com o primeiro computador,
/// dorme quando nenhum está ativo por `idleStopAfter` (a memória que um computador solta só volta ao Mac quando a VM para) e termina
/// com o último. `RACKY_VZ_ONE_VM_PER_COMPUTER=1` desliga tudo isto (uma VM por computador, como antes).
public actor VZPlacement {
    public let config: VZPodConfig
    private let backend: any VZBackend
    private let image: VZBootImage
    private let paths: VZPaths
    private let registry: VZRegistry
    private let owner: String
    private var pods: [VZPod] = []
    private var sweeper: Task<Void, Never>?
    private let log = LogFacade(.app, category: "vz-pod")

    public init(config: VZPodConfig, backend: any VZBackend, image: VZBootImage, paths: VZPaths, registry: VZRegistry, owner: String) {
        self.config = config; self.backend = backend; self.image = image; self.paths = paths; self.registry = registry; self.owner = owner
    }

    /// Reserva um lugar para um computador da sessão `key`: na primeira VM dela com vaga, ou numa nova (ainda sem subir: sobe no `start`).
    func reserve(key: VZPodKey) async -> (pod: VZPod, slot: Int) {
        for pod in pods where pod.key == key {
            if let slot = await pod.claimSlot() { return (pod, slot) }
        }
        var sizing = VZPodSizing.forComputers(config.computersPerVM, hostCPUs: config.hostCPUs)
        if let cpus = config.cpus { sizing.cpus = cpus }
        if let memory = config.memoryBytes { sizing.memoryBytes = memory }
        sizing.pinCPUs = config.pinCPUs
        let id = "ab-vm-\(String(UUID().uuidString.lowercased().prefix(8)))"
        let pod = VZPod(id: id, key: key, sizing: sizing, paths: paths, backend: backend, image: image, registry: registry, owner: owner) { [weak self] pod in
            await self?.forget(pod)
        }
        pods.append(pod)
        // Uma VM nova tem todas as vagas: o slot 1 é dela.
        let slot = await pod.claimSlot() ?? 1
        startSweeping()
        return (pod, slot)
    }

    private func forget(_ pod: VZPod) { pods.removeAll { $0 === pod } }

    public var podIDs: [String] { pods.map(\.id) }
    public func pods(for session: String) -> [VZPod] { pods.filter { $0.key.session == session } }
    public var allPods: [VZPod] { pods }

    // MARK: Ociosidade

    private func startSweeping() {
        guard sweeper == nil, let after = config.idleStopAfter else { return }
        let every = config.idleCheckEvery
        sweeper = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: every)
                guard let self, !Task.isCancelled else { return }
                _ = await self.sweepIdle(after: after)
            }
        }
    }

    /// Põe para dormir as VMs sem computador ativo há `after`. Devolve as que dormiram.
    @discardableResult
    public func sweepIdle(now: ContinuousClock.Instant = .now, after: Duration? = nil) async -> [String] {
        guard let after = after ?? config.idleStopAfter else { return [] }
        var slept: [String] = []
        for pod in pods where await pod.isIdle(now: now, after: after) {
            await pod.standBy()
            slept.append(pod.id)
        }
        return slept
    }

    /// Fim do app: para todas as VMs compartilhadas e apaga os discos delas (os computadores não sobrevivem ao app).
    public func shutdown() async {
        sweeper?.cancel()
        sweeper = nil
        let all = pods
        await withTaskGroup(of: Void.self) { group in
            for pod in all { group.addTask { await pod.finish() } }
        }
    }
}

/// O backend das ferramentas de um computador numa VM compartilhada: o mesmo `DockerComputerBackend` de sempre, com três coisas a mais.
/// Cada operação conta como uso (a VM não dorme com um comando em curso) e acorda a VM se ela dormiu; a primeira operação do navegador
/// reserva memória no balão antes; a miniatura da sidebar (`frame`) e o `usage` do `box_status` nunca acordam uma VM dormindo.
public final class VZPodComputerBackend: ComputerBackend {
    public let inner: any ComputerBackend
    public let computer: VZPodComputer

    /// Operações do runtime que só olham (não acordam a VM nem contam como uso).
    static let passiveRuntime: Set<String> = ["frame"]

    public init(inner: any ComputerBackend, computer: VZPodComputer) {
        self.inner = inner
        self.computer = computer
    }

    private func asleepError() -> ToolError { ToolError(.queued, "the computer is asleep; it wakes on the next command", retryAfterS: 5) }

    private func active<T: Sendable>(_ body: () async throws -> T) async throws -> T {
        try await computer.ensureAwake()
        await computer.begin()
        do {
            let value = try await body()
            await computer.end()
            return value
        } catch {
            await computer.end()
            throw error
        }
    }

    public func runtime(_ operation: String, _ args: JSON, timeout: TimeInterval) async throws -> JSON {
        if Self.passiveRuntime.contains(operation) {
            guard await computer.isRunning else { throw asleepError() }
            return try await inner.runtime(operation, args, timeout: timeout)
        }
        return try await active {
            await computer.beforeRuntime()
            return try await inner.runtime(operation, args, timeout: timeout)
        }
    }

    public func execRun(_ request: BackendExec, timeout: Duration) async throws -> BackendExecOutcome {
        try await active { try await inner.execRun(request, timeout: timeout) }
    }

    public func execStart(_ request: BackendExec) async throws -> String {
        try await active {
            let id = try await inner.execStart(request)
            await computer.track(job: id)
            return id
        }
    }

    /// Esperar um job não precisa da VM (a saída fica no Mac); um job que terminou deixa de segurar a VM.
    public func execPoll(jobID: String, wait: Duration) async throws -> BackendExecOutcome {
        let outcome = try await inner.execPoll(jobID: jobID, wait: wait)
        if !outcome.running { await computer.untrack(job: jobID) }
        return outcome
    }

    public func execCancel(jobID: String) async throws -> BackendExecOutcome {
        await computer.untrack(job: jobID)
        return try await inner.execCancel(jobID: jobID)
    }

    public func execForget(jobID: String) async {
        await computer.untrack(job: jobID)
        await inner.execForget(jobID: jobID)
    }

    public func ingest(_ payload: JSON) async throws -> String { try await active { try await inner.ingest(payload) } }
    public func switchProxy(to proxy: String, country: String?) async throws -> Int { try await active { try await inner.switchProxy(to: proxy, country: country) } }
    public func proxyInfo() async throws -> JSON { try await active { try await inner.proxyInfo() } }

    public func usage() async throws -> JSON {
        guard await computer.isRunning else { throw asleepError() }
        return try await inner.usage()
    }

    public func render(_ payload: JSON) async throws -> JSON { try await active { try await inner.render(payload) } }
    /// Abrir o viewer é uso; com ele aberto a conexão pela ponte segura a VM acordada.
    public func vncEndpoint() async throws -> URL { try await active { try await inner.vncEndpoint() } }
    public func adminTunnel(port: Int) async throws -> AdminTunnelTarget { try await active { try await inner.adminTunnel(port: port) } }
}
