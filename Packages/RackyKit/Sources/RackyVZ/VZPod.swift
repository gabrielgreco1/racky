import Foundation
import RackyCore
import RackyDocker
import RackyPlatform

/// Quem pode dividir uma VM: os computadores de UMA sessão (o pai e os filhos dele), com a pasta da sessão no Mac (a VM monta a pasta da
/// sessão inteira e cada computador vê só a dele). Sessões diferentes nunca dividem: um exploit do kernel do guest a partir de um
/// computador alcança os outros da mesma VM (nunca o Mac), então a VM é o limite entre domínios de confiança.
public struct VZPodKey: Hashable, Sendable {
    public var session: String
    public var runs: String

    public init(session: String, runs: URL) {
        self.session = session
        self.runs = runs.standardizedFileURL.path
    }
}

/// Tamanho de uma VM compartilhada pelo número de computadores que ela comporta (memória e vCPUs são fixados no boot: o
/// Virtualization.framework não aumenta memória depois, só o balão a devolve). Medido no spike: 4 navegadores numa página pesada
/// pediram 2,9 a 3,1 GiB ao balão (3,2 GiB com um job de 800 MB por cima) e 2 vCPUs deixaram as quatro cargas de página 2 a 4 vezes mais
/// lentas. Cada GiB configurado custa uns 20 MB no Mac mesmo vazio (a tabela de páginas do guest), não a memória inteira.
public struct VZPodSizing: Sendable, Equatable {
    public var slots: Int
    public var memoryBytes: UInt64
    public var cpus: Int
    /// Cada computador só vê os vCPUs dele (`cpuset`); `RACKY_VZ_DEV_POD_PIN_CPUS=0` deixa todos visíveis (diagnóstico).
    public var pinCPUs = true

    /// Teto da VM: 5,5 GiB (+128 MiB do Containerization), abaixo dos 6 GB por VM; 4 navegadores e um job de 800 MB usaram 3,2 GiB.
    public static let maxMemory: UInt64 = 5632 << 20

    /// `slots` computadores: 2 GiB + 1 GiB por computador (3 GiB para 1, 5,5 GiB para 4) e 2 vCPUs por computador, deixando 2 núcleos
    /// ao Mac.
    public static func forComputers(_ slots: Int, hostCPUs: Int) -> VZPodSizing {
        let n = max(1, slots)
        let memory = min(maxMemory, (2 << 30) + UInt64(n) << 30)
        let cpus = max(2, min(2 * n, hostCPUs - 2))
        return VZPodSizing(slots: n, memoryBytes: memory, cpus: cpus)
    }

    /// Teto de um computador (cgroup `memory.max`): o de hoje (3 GiB headless, 1 GiB http), sem passar da VM menos 768 MiB. Um
    /// computador desgovernado vai para o swap dele ou é morto dentro do cgroup dele, sem levar os vizinhos.
    public func computerMemoryMax(_ requested: UInt64) -> UInt64 { min(requested, memoryBytes - (768 << 20)) }

    /// vCPUs de um computador (cgroup `cpuset.cpus`): os do teto dele (2 de um headless), em sequência por slot. Sem isso cada Chromium vê
    /// todos os vCPUs da VM e cria um pool de threads (V8, SwiftShader) para cada um: no autoteste, 1 computador com 8 vCPUs visíveis
    /// custou ~200 MB a mais no Mac que com 2.
    public static func cpuset(slot: Int, computerCPUs: Int, vmCPUs: Int) -> String {
        let k = max(1, min(computerCPUs, vmCPUs))
        let start = ((max(1, slot) - 1) * k) % max(1, vmCPUs)
        return (0..<k).map { String((start + $0) % vmCPUs) }.joined(separator: ",")
    }

    /// Processos da VM inteira: o `pids.max` de hoje (1536) por computador e uma folga para o host (4 navegadores usaram 495 no spike).
    public var pidsMax: Int { 1536 * slots + 512 }

    /// Swap em arquivo (esparso): 1 GiB por computador, de 2 a 4 GiB.
    public var swapBytes: Int64 { Int64(min(4, max(2, slots))) << 30 }
}

/// Liga e configura a VM compartilhada (`VZPlacement`).
public struct VZPodConfig: Sendable {
    /// Computadores por VM (`RACKY_VZ_COMPUTERS_PER_VM`, 1 a 8).
    public var computersPerVM = 4
    /// Sem nenhum computador ativo por este tempo, a VM para e libera tudo no Mac (o disco fica; volta a frio no próximo uso, ~2 a 3 s).
    /// `RACKY_VZ_IDLE_STOP_S`; `nil` (ou 0) = nunca para por ociosidade.
    public var idleStopAfter: Duration? = .seconds(600)
    public var idleCheckEvery: Duration = .seconds(30)
    /// Memória que o balão devolve antes de um navegador subir. Desligada (0): medido com 4 computadores numa VM, reservar 384 MiB por
    /// navegador evitou o swap do guest na subida mas deixou a VM em 3269 MB no Mac com a página pesada, contra 2583 MB sem reserva (o
    /// footprint é o pico; o que vai ao swap do guest não volta a contar). Para medir de novo: `RACKY_VZ_DEV_BROWSER_RESERVE_MB`.
    public var browserReserve: UInt64 = 0
    public var hostCPUs = ProcessInfo.processInfo.activeProcessorCount
    /// vCPUs e memória fixos no lugar do cálculo por computador (diagnóstico: `RACKY_VZ_DEV_POD_CPUS`, `RACKY_VZ_DEV_POD_MEMORY_MB`).
    public var cpus: Int?
    public var memoryBytes: UInt64?
    public var pinCPUs = true
    public var runtimeReadyTimeout: Duration = .seconds(90)

    public init() {}

    /// `RACKY_VZ_ONE_VM_PER_COMPUTER=1` volta ao desenho antigo (uma VM por computador), para diagnóstico: devolve `nil`.
    public static func from(environment: [String: String]) -> VZPodConfig? {
        if environment["RACKY_VZ_ONE_VM_PER_COMPUTER"] == "1" { return nil }
        var config = VZPodConfig()
        if let n = Int(environment["RACKY_VZ_COMPUTERS_PER_VM"] ?? ""), (1...8).contains(n) { config.computersPerVM = n }
        if let seconds = Int(environment["RACKY_VZ_IDLE_STOP_S"] ?? "") { config.idleStopAfter = seconds > 0 ? .seconds(seconds) : nil }
        // Diagnóstico: `RACKY_VZ_DEV_BROWSER_RESERVE_MB=0` desliga a reserva antes do navegador (para medir com e sem).
        if let mib = UInt64(environment["RACKY_VZ_DEV_BROWSER_RESERVE_MB"] ?? ""), mib <= 2048 { config.browserReserve = mib << 20 }
        if let cpus = Int(environment["RACKY_VZ_DEV_POD_CPUS"] ?? ""), (1...16).contains(cpus) { config.cpus = cpus }
        if let mib = UInt64(environment["RACKY_VZ_DEV_POD_MEMORY_MB"] ?? ""), (1024...5632).contains(mib) { config.memoryBytes = mib << 20 }
        if environment["RACKY_VZ_DEV_POD_PIN_CPUS"] == "0" { config.pinCPUs = false }
        return config
    }
}

/// O que sobe um computador dentro da VM: a especificação que o `podctl add` lê no stdin, derivada do MESMO `VZVMPlan` de um
/// computador de hoje (variáveis, tmpfs, pastas do Mac, capacidades, `no_new_privs`), mais os tetos do cgroup.
public struct VZPodMember: Sendable, Equatable {
    public var environment: [String]
    public var spec: String
    public var memoryMax: UInt64
    public var pidsMax: Int
    public var cpuQuota: Int
    public var stopTimeoutSeconds: Int

    /// `runs`: pasta da sessão (montada em `/mnt/racky/runs`); `secrets`: pasta `boxes/` dos segredos da VM (em `/mnt/racky/secrets`).
    /// Toda pasta do Mac do computador tem de estar sob uma das duas (a VM não ganha pastas novas depois do boot).
    public init(plan: VZVMPlan, runs: URL, secrets: URL, sizing: VZPodSizing) throws {
        func relative(_ path: String) throws -> String {
            let target = URL(fileURLWithPath: path).standardizedFileURL.path
            for (mount, base) in [("runs", runs), ("secrets", secrets)] {
                let root = base.standardizedFileURL.path
                if target.hasPrefix(root + "/") {
                    let rest = String(target.dropFirst(root.count + 1))
                    guard !rest.split(separator: "/").contains(".."), !rest.contains(" ") else { break }
                    return "\(mount)/\(rest)"
                }
            }
            throw VZPlanError.malformedBind(path)
        }
        func plain(_ text: String) -> Bool { !text.contains("\n") && !text.contains("\0") }
        // A admin API escuta no veth do computador (o encaminhador do host chega por lá); o firewall por uid continua recusando as portas
        // de controle ao `agent`, e o FORWARD da VM recusa outro computador. Sem encaminhador vsock dentro do computador.
        let environment = plan.environment.filter { !$0.hasPrefix("RACKY_VSOCK_PORT=") && !$0.hasPrefix("RACKY_ADMIN_BIND=") && plain($0) }
            + ["RACKY_ADMIN_BIND=0.0.0.0"]
        var lines = environment.map { "env \($0)" }
        for tmpfs in plan.tmpfs {
            guard plain(tmpfs.destination), !tmpfs.destination.contains(" ") else { throw VZPlanError.malformedBind(tmpfs.destination) }
            lines.append("tmpfs \(tmpfs.destination) \((["rw"] + tmpfs.options).joined(separator: ","))")
        }
        for share in plan.shares {
            guard plain(share.guestPath), !share.guestPath.contains(" ") else { throw VZPlanError.malformedBind(share.guestPath) }
            lines.append("bind \(try relative(share.hostPath)) \(share.guestPath) \(share.readOnly ? "ro" : "rw")")
        }
        let caps = plan.capabilities.map { $0.lowercased().replacingOccurrences(of: "cap_", with: "") }
        if !caps.isEmpty { lines.append("caps \(caps.joined(separator: ","))") }
        lines.append("nnp \(plan.noNewPrivileges ? 1 : 0)")
        lines.append("cwd \(plan.workingDirectory)")
        self.environment = environment
        spec = lines.joined(separator: "\n") + "\n"
        memoryMax = sizing.computerMemoryMax(plan.memoryBytes)
        pidsMax = plan.pidsMax ?? 1536
        cpuQuota = max(1, plan.cpus) * 100_000
        stopTimeoutSeconds = plan.stopTimeoutSeconds
    }
}

/// Uma VM compartilhada: um container host (ver `VZPodScript`) e até `sizing.slots` computadores. Vive do primeiro computador ao
/// último; no meio pode dormir (VM parada, disco guardado) quando nenhum computador está ativo e acordar a frio no próximo uso.
public actor VZPod {
    public enum State: String, Sendable { case new, booting, running, asleep, finished }

    public nonisolated let id: String
    public nonisolated let key: VZPodKey
    public nonisolated let sizing: VZPodSizing
    public nonisolated let directory: URL
    /// Segredos de tarefa dos computadores desta VM (a VM monta só esta pasta, não a de todos os computadores do app).
    public nonisolated let secrets: BoxSecretFiles

    private let backend: any VZBackend
    private let image: VZBootImage
    private let registry: VZRegistry
    private let owner: String
    private let finished: @Sendable (VZPod) async -> Void
    private let log = LogFacade(.app, category: "vz-pod")

    public private(set) var state: State = .new
    private var host: (any RunningVM)?
    private var booting: Task<any RunningVM, any Error>?
    private var claimed: Set<Int> = []
    private var members: [Int: VZPodComputer] = [:]
    /// Computadores com processos nesta inicialização da VM: slot -> pid do init deles (no pid namespace do host).
    private var running: [Int: Int] = [:]
    /// Quantas vezes a VM subiu (o autoteste e os testes contam os reinícios a frio).
    public private(set) var boots = 0

    init(id: String, key: VZPodKey, sizing: VZPodSizing, paths: VZPaths, backend: any VZBackend, image: VZBootImage, registry: VZRegistry,
         owner: String, finished: @escaping @Sendable (VZPod) async -> Void) {
        self.id = id; self.key = key; self.sizing = sizing; self.backend = backend; self.image = image; self.registry = registry
        self.owner = owner; self.finished = finished
        directory = paths.podDirectory(id)
        secrets = BoxSecretFiles(root: directory.appendingPathComponent("secrets", isDirectory: true))
    }

    public var memberCount: Int { claimed.count }
    public var runningSlots: [Int] { running.keys.sorted() }
    public var isAccepting: Bool { state != .finished && claimed.count < sizing.slots }

    /// Reserva o primeiro slot livre (síncrono no actor: duas reservas concorrentes nunca pegam o mesmo).
    func claimSlot() -> Int? {
        guard state != .finished, let slot = (1...sizing.slots).first(where: { !claimed.contains($0) }) else { return nil }
        claimed.insert(slot)
        return slot
    }

    func attach(_ computer: VZPodComputer, slot: Int) { members[slot] = computer }

    func pid(slot: Int) -> Int? { running[slot] }

    /// O host em execução (para exec e vsock), sem acordar a VM.
    func currentHost() -> (any RunningVM)? { state == .running ? host : nil }

    // MARK: VM

    /// Sobe a VM se ela ainda não existe ou dormiu. Chamadas concorrentes esperam o mesmo boot.
    func ensureHost() async throws -> any RunningVM {
        if state == .finished { throw VZError.notReady("the computer's virtual machine was stopped") }
        if state == .running, let host { return host }
        if let booting { return try await booting.value }
        state = .booting
        let task = Task { try await self.bootHost() }
        booting = task
        defer { booting = nil }
        do {
            let vm = try await task.value
            if state == .finished {
                await vm.stop()
                throw VZError.notReady("the computer's virtual machine was stopped")
            }
            host = vm
            state = .running
            boots += 1
            return vm
        } catch {
            if state != .finished { state = host == nil ? .asleep : .running }
            throw error
        }
    }

    private func hostPlan() throws -> VZVMPlan {
        let fm = FileManager.default
        let runs = URL(fileURLWithPath: key.runs, isDirectory: true)
        try fm.createDirectory(at: runs, withIntermediateDirectories: true)
        try fm.createDirectory(at: secrets.boxesDirectory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        var plan = VZVMPlan(
            vmID: id, hostname: "racky-vm", cpus: sizing.cpus, memoryBytes: sizing.memoryBytes, environment: [], workingDirectory: "/",
            capabilities: [], noNewPrivileges: true, useInit: true, pidsMax: sizing.pidsMax,
            tmpfs: [.init(destination: "/run/racky-pod", options: ["nosuid", "nodev", "size=16m", "mode=0700"])],
            shares: [
                .init(hostPath: runs.path, guestPath: "/mnt/racky/runs", readOnly: false),
                .init(hostPath: secrets.boxesDirectory.path, guestPath: "/mnt/racky/secrets", readOnly: true),
            ],
            stopTimeoutSeconds: 10)
        plan.sysctl["net.ipv4.ip_forward"] = "1"
        plan.blocks = [.init(hostPath: image.templateRootfs.path, guestPath: "/image", readOnly: true)]
        plan.persistentRootfs = directory.appendingPathComponent("rootfs.ext4")
        plan.processArguments = ["python3", "-c", VZPodScript.forwarder, "\(sizing.slots)"]
        plan.processUser = ComputerProvisioner.egressUser
        return plan
    }

    private func bootHost() async throws -> any RunningVM {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let plan = try hostPlan()
        try await registry.add(VZRegistryEntry(vmID: id, computerID: "pod", name: "pod \(key.session)", owner: owner, hostPID: getpid()))
        let vm = try await backend.boot(plan, image: image)
        do {
            let install = "mkdir -p /run/racky-pod && cat > \(VZPodScript.path) && chmod 0700 \(VZPodScript.path) && exec /bin/bash \(VZPodScript.path) setup"
            let setup = try await vm.run(VZExecRequest(command: ["/bin/sh", "-c", install], user: "root", podAdmin: true),
                                         stdin: Data(VZPodScript.podctl.utf8), timeout: .seconds(30))
            guard setup.exitCode == 0 else { throw VZError.bootFailed("pod setup: \(setup.stderrString.prefix(300))") }
            if ProcessInfo.processInfo.environment["RACKY_VZ_DEV_NO_SWAP"] != "1", let problem = await VZSwap.enable(on: vm, bytes: sizing.swapBytes) {
                log.error("\(id): \(problem)")
            }
            return vm
        } catch {
            await vm.stop()
            throw error
        }
    }

    // MARK: Computadores

    /// Sobe (ou sobe de novo, depois de a VM dormir) o computador do slot. `fresh` apaga a camada gravável que sobrou de outro.
    func startMember(slot: Int, member: VZPodMember, fresh: Bool) async throws -> Int {
        let host = try await ensureHost()
        if let pid = running[slot] { return pid }
        let cpuset = sizing.pinCPUs ? VZPodSizing.cpuset(slot: slot, computerCPUs: member.cpuQuota / 100_000, vmCPUs: sizing.cpus) : ""
        let arguments = ["/bin/bash", VZPodScript.path, "add", "\(slot)", fresh ? "fresh" : "resume", "\(member.memoryMax)", "\(member.pidsMax)",
                         "\(member.cpuQuota)", cpuset]
        let result = try await host.run(VZExecRequest(command: arguments, user: "root", podAdmin: true), stdin: Data(member.spec.utf8), timeout: .seconds(60))
        guard result.exitCode == 0, let line = result.stdoutString.split(separator: "\n").last(where: { $0.hasPrefix("pid ") }),
              let pid = Int(line.dropFirst(4)) else {
            throw VZError.bootFailed("computer \(slot) in \(id): \(result.stderrString.suffix(400))")
        }
        // A VM pode ter dormido durante o `add` (não dorme com um computador subindo, mas pode ter sido encerrada).
        guard state == .running else { throw VZError.notReady("the computer's virtual machine stopped while the computer started") }
        running[slot] = pid
        return pid
    }

    /// Desmonta o computador do slot (camada gravável apagada). Sem computador nenhum, a VM para e a pasta dela sai.
    func removeMember(slot: Int, stopTimeoutSeconds: Int = 5) async {
        members[slot] = nil
        claimed.remove(slot)
        if running.removeValue(forKey: slot) != nil, let host, state == .running, !claimed.isEmpty {
            _ = try? await host.run(VZExecRequest(command: ["/bin/bash", VZPodScript.path, "remove", "\(slot)", "discard", "\(stopTimeoutSeconds)"],
                                                  user: "root", podAdmin: true), timeout: .seconds(Double(stopTimeoutSeconds) + 20))
        }
        if claimed.isEmpty { await finish() }
    }

    /// Dormir: a VM para inteira (tudo volta ao Mac), o disco com as camadas graváveis fica. Os processos dos computadores, os tmpfs
    /// (`/tmp`, `/home/agent`) e as abas do navegador se perdem; `/work`, os logs e o que foi gravado na raiz ficam.
    func standBy() async {
        guard state == .running, booting == nil, let host else { return }
        state = .asleep
        self.host = nil
        running = [:]
        log.info("\(id): no computer active, VM stopped (disk kept)")
        await host.stop()
    }

    /// Fim da VM: para, apaga o disco e os segredos, sai do registro.
    func finish() async {
        guard state != .finished else { return }
        state = .finished
        let host = host
        self.host = nil
        running = [:]
        if let booting { _ = try? await booting.value }
        await host?.stop()
        try? await registry.remove(vmID: id)
        try? FileManager.default.removeItem(at: directory)
        await finished(self)
    }

    /// Nenhum computador desta VM está ativo há `after` (ver `VZPodComputer.isIdle`). Uma VM subindo nunca está ociosa.
    func isIdle(now: ContinuousClock.Instant, after: Duration) async -> Bool {
        guard state == .running, booting == nil else { return false }
        for (slot, computer) in members {
            if await !computer.isIdle(now: now, after: after, running: running[slot] != nil) { return false }
        }
        return true
    }

    /// Leitura fixa para diagnóstico (autoteste): memória e processos de cada computador (cgroup) e da VM. `nil` com a VM parada.
    public func diagnostics() async -> String? {
        guard state == .running, let host else { return nil }
        let script = "for g in /sys/fs/cgroup/c*; do [ -d \"$g\" ] && echo \"$(basename $g) memory.current=$(cat $g/memory.current) "
            + "memory.max=$(cat $g/memory.max) pids.current=$(cat $g/pids.current) pids.max=$(cat $g/pids.max)\"; done; "
            + "echo \"vm pids.current=$(cat /sys/fs/cgroup/pids.current) pids.max=$(cat /sys/fs/cgroup/pids.max)\"; "
            + "grep -E 'MemTotal|MemAvailable|^Cached|SwapTotal|SwapFree' /proc/meminfo | tr -s ' ' | tr '\\n' ' '"
        return (try? await host.run(VZExecRequest(command: ["/bin/sh", "-c", script], user: "root", podAdmin: true), timeout: .seconds(15)))?.stdoutString
    }

    /// Diagnóstico (autoteste): um script como root no host da VM. `nil` com a VM parada.
    public func diagnose(_ script: String, timeout: Duration = .seconds(30)) async -> String? {
        guard state == .running, let host else { return nil }
        guard let result = try? await host.run(VZExecRequest(command: ["/bin/bash", "-c", script], user: "root", podAdmin: true), timeout: timeout) else {
            return nil
        }
        return result.stdoutString + result.stderrString
    }

    /// Reserva de memória antes de um navegador subir (balão da VM).
    func reserveMemory(_ bytes: UInt64) async {
        guard let control = host as? any VZBalloonControl else { return }
        await control.reserve(bytes: bytes)
    }
}

/// Um computador dentro de uma VM compartilhada, visto pelo resto do app como uma VM própria (`RunningVM`): exec por `nsenter` +
/// `setpriv` no host, admin API pela porta vsock do slot. Guarda o que precisa para subir de novo depois que a VM dormir (token e config
/// do egress) e o que diz se ele está em uso (comandos em curso, jobs, conexões abertas, o pedido do app para não parar).
public actor VZPodComputer: RunningVM {
    public nonisolated let vmID: String
    public nonisolated let ipAddress: String?
    public nonisolated let slot: Int
    public nonisolated let pod: VZPod
    nonisolated let member: VZPodMember
    nonisolated let display: ComputerDisplay
    private let keepAwake: (@Sendable () async -> Bool)?
    private let runtimeReadyTimeout: Duration
    private let browserReserve: UInt64

    private var payload: (config: EgressConfigFile, proxyCA: String?, token: String)
    private var bridge: VZPortBridge?
    private var admin: EgressAdminClient?
    private var waking: Task<Void, any Error>?
    private var started = false
    private var inFlight = 0
    private var jobs: Set<String> = []
    private var jobProbe: (any ComputerBackend)?
    private var lastActivity = ContinuousClock.now
    private var browserReserved = false

    init(pod: VZPod, slot: Int, member: VZPodMember, display: ComputerDisplay, config: EgressConfigFile, proxyCA: String?, token: String,
         keepAwake: (@Sendable () async -> Bool)?, runtimeReadyTimeout: Duration, browserReserve: UInt64) {
        self.pod = pod; self.slot = slot; self.member = member; self.display = display; self.keepAwake = keepAwake
        self.runtimeReadyTimeout = runtimeReadyTimeout; self.browserReserve = browserReserve
        vmID = "\(pod.id)-c\(slot)"
        ipAddress = VZPodScript.address(slot: slot)
        payload = (config, proxyCA, token)
    }

    // MARK: RunningVM

    public func startProcess(_ request: VZExecRequest) async throws -> any ComputerExecSession {
        guard let user = VZUser.resolve(request.user) else { throw VZError.unavailable("unknown user \(request.user ?? "")") }
        guard let host = await pod.currentHost(), let pid = await pod.pid(slot: slot) else {
            throw VZError.notReady("the computer is not running (its virtual machine is asleep)")
        }
        let arguments = VZPodScript.execArguments(slot: slot, pid: pid, user: user, workingDirectory: request.workingDirectory ?? "/work", command: request.command)
        return try await host.startProcess(VZExecRequest(
            command: arguments, environment: ContainerizationEnvironment.merge(member.environment, request.environment), user: "root",
            attachStdin: request.attachStdin, podAdmin: true))
    }

    public func dialVsock(port: UInt32) async throws -> FileHandle {
        guard let host = await pod.currentHost() else { throw VZError.notReady("the computer's virtual machine is asleep") }
        return try await host.dialVsock(port: VZPodScript.vsockPort(slot: slot))
    }

    public func copyIn(from source: URL, to guestPath: String) async throws { throw VZError.unavailable("copyIn is not available in a shared VM") }
    public func copyOut(from guestPath: String, to destination: URL) async throws { throw VZError.unavailable("copyOut is not available in a shared VM") }

    public func stop() async {
        bridge?.stop()
        bridge = nil
        await pod.removeMember(slot: slot, stopTimeoutSeconds: member.stopTimeoutSeconds)
    }

    // MARK: Subida

    /// Ponte do Mac até a admin API deste computador (porta fixa enquanto ele existir, mesmo com a VM dormindo e acordando).
    func openBridge() async throws -> Int {
        let bridge = try VZPortBridge(dial: { [weak self] in
            guard let self else { throw VZError.notReady("the computer is gone") }
            return try await self.dialVsock(port: 0)
        })
        let port = try await bridge.start()
        self.bridge = bridge
        admin = EgressAdminClient(port: port, token: payload.token)
        return port
    }

    /// Sobe o computador na VM (que sobe se preciso), entrega os segredos e espera a admin API e o runtime. `fresh` na primeira vez.
    func start(fresh: Bool) async throws {
        guard let admin else { throw VZError.notReady("no bridge") }
        _ = try await pod.startMember(slot: slot, member: member, fresh: fresh)
        try await VZProvisionPayload.deliver(config: payload.config, proxyCA: payload.proxyCA, token: payload.token, to: self)
        try await admin.waitUntilHealthy()
        if display != .http { try await VZComputerProvisioning.waitRuntimeReady(admin, timeout: runtimeReadyTimeout) }
        started = true
        browserReserved = false
        lastActivity = .now
    }

    /// Antes de cada uso: com a VM dormindo (ou o computador ainda não subido nesta inicialização dela), sobe a frio e espera ficar pronto.
    public func ensureAwake() async throws {
        if let waking { return try await waking.value }
        if await pod.pid(slot: slot) != nil, await pod.currentHost() != nil { return }
        let task = Task { try await self.start(fresh: false) }
        waking = task
        defer { waking = nil }
        try await task.value
    }

    public var isRunning: Bool {
        get async {
            guard await pod.pid(slot: slot) != nil else { return false }
            return await pod.currentHost() != nil
        }
    }

    /// A troca de proxy regrava a config do egress: guardada para a próxima subida a frio.
    func remember(config: EgressConfigFile, proxyCA: String?) { payload.config = config; payload.proxyCA = proxyCA }

    // MARK: Uso

    func begin() { inFlight += 1; lastActivity = .now }
    func end() { inFlight = max(0, inFlight - 1); lastActivity = .now }
    func track(job: String) { jobs.insert(job) }
    func untrack(job: String) { jobs.remove(job) }
    func setJobProbe(_ backend: any ComputerBackend) { jobProbe = backend }

    /// Antes de uma operação do runtime que pode abrir o navegador: a primeira desde a subida reserva memória no balão da VM.
    func beforeRuntime() async {
        guard display != .http, browserReserve > 0, !browserReserved else { return }
        browserReserved = true
        await pod.reserveMemory(browserReserve)
    }

    /// Ocioso: nada em curso (comando, job, subida, conexão pela ponte: viewer, túnel do Data), o app não pede para segurar (humano no
    /// controle, pedido de ajuda aberto) e a última operação foi há `after` ou mais.
    var openConnections: Int { bridge?.openConnections ?? 0 }

    func isIdle(now: ContinuousClock.Instant, after: Duration, running: Bool) async -> Bool {
        if inFlight > 0 || waking != nil { return false }
        // Sem processos nesta inicialização da VM (ainda não acordou desde que ela dormiu): nada a segurar.
        guard running else { return true }
        if openConnections > 0 { return false }
        if let keepAwake, await keepAwake() { return false }
        for job in jobs {
            if let probe = jobProbe, let outcome = try? await probe.execPoll(jobID: job, wait: .zero), outcome.running { return false }
            jobs.remove(job)
        }
        return now - lastActivity >= after
    }
}

/// `KEY=VALUE`: o segundo conjunto vence, a ordem do primeiro se mantém (o mesmo de `ContainerizationBackend.merge`, sem depender do
/// macOS 26).
enum ContainerizationEnvironment {
    static func merge(_ base: [String], _ overrides: [String]) -> [String] {
        var order: [String] = []
        var values: [String: String] = [:]
        for entry in base + overrides {
            guard let equals = entry.firstIndex(of: "=") else { continue }
            let key = String(entry[..<equals])
            if values[key] == nil { order.append(key) }
            values[key] = String(entry[entry.index(after: equals)...])
        }
        return order.map { "\($0)=\(values[$0] ?? "")" }
    }
}
