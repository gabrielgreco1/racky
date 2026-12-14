import Containerization
import ContainerizationExtras
import ContainerizationOCI
import ContainerizationOS
import Darwin
import Foundation
import RackyCore
import RackyDocker
import Synchronization

// Backend real: Virtualization.framework via apple/containerization 0.52.1. Todas as VMs vivem NESTE processo (limite do framework).
// Precisa do entitlement `com.apple.security.virtualization` no binário que o hospeda e de macOS 26 (vmnet compartilhada).

@available(macOS 26, *)
public actor ContainerizationBackend: VZBackend {
    private let manager: ContainerManager
    /// Cria as VMs; cada container ganha um embrulho com o balão de memória (VZBalloon).
    private let vmm: VZVirtualMachineManager
    /// A alocação de IPs é do actor (sem passar pelo `ContainerManager`, que copiaria o estado através de awaits): sempre síncrona.
    private var network: VmnetNetwork
    private let cursor: VZAddressCursor
    private let paths: VZPaths
    private let subnetText: String
    private var live: [String: ContainerizationVM] = [:]

    public init(paths: VZPaths, assets: VZReadyAssets) throws {
        self.paths = paths
        // Sem `init_on_free=1` (medido em 02/11): o kernel zera toda a memória no boot e cada VM nasce ocupando o teto inteiro no Mac.
        // O ajuste do balão lê a memória da VM a cada 3 s por um exec curto; com o log do vminitd em `info`, cada um grava três
        // linhas no bootlog. `warning` mantém erros e as mensagens do kernel (o OOM de 02/11 foi achado por elas).
        var commandLine = Kernel.CommandLine(debug: false, panic: 0)
        commandLine.setAgentLogLevel(level: .warning)
        // O swap só entra quando precisa (cache de arquivo sai antes da memória dos programas). Tem de ser pela linha de comando do
        // kernel: dentro do computador o /proc/sys é montado só leitura, e o `echo 30 > /proc/sys/vm/swappiness` que o `VZSwap` fazia
        // nunca valeu (medido em 12/2026: a VM ficava em 60).
        commandLine.kernelArgs.append("sysctl.vm.swappiness=30")
        let kernel = Kernel(path: assets.kernel, platform: .linuxArm, commandline: commandLine)
        let initfs = Mount.block(format: "ext4", source: assets.initfs.path, destination: "/", options: ["ro"])
        var network = try VmnetNetwork()
        // A primeira VM deste processo não pode herdar o IP que a última do processo anterior acabou de largar (ver VZAddressCursor).
        let size = Int(network.subnet.upper.value - network.subnet.lower.value) - 3
        let cursor = VZAddressCursor(file: paths.addressCursorFile, size: size)
        if ProcessInfo.processInfo.environment["RACKY_VZ_DEV_NET_REUSE"] != "1" {
            let skip = cursor.start()
            for index in 0..<skip { _ = try? network.createInterface("racky-skip-\(index)") }
            for index in 0..<skip { try? network.releaseInterface("racky-skip-\(index)") }
        }
        self.cursor = cursor
        self.network = network
        subnetText = "\(network.subnet)"
        manager = try ContainerManager(kernel: kernel, initfs: initfs, root: paths.store, network: nil)
        vmm = VZVirtualMachineManager(kernel: kernel, initialFilesystem: initfs)
    }

    public var internalSubnet: String { subnetText }

    public func boot(_ plan: VZVMPlan, image: VZBootImage) async throws -> any RunningVM {
        let fm = FileManager.default
        var interface: (any Containerization.Interface)?
        let directory = paths.containerDirectory(plan.vmID)
        try fm.createDirectory(at: directory, withIntermediateDirectories: true)
        do {
            // VM compartilhada: o disco raiz fica fora da pasta da VM e sobrevive à parada (camadas graváveis dos computadores).
            let rootfsURL = plan.persistentRootfs ?? directory.appendingPathComponent("rootfs.ext4")
            if plan.persistentRootfs == nil || !fm.fileExists(atPath: rootfsURL.path) { try Self.clone(image.templateRootfs, to: rootfsURL) }
            let rootfs = Mount.block(format: "ext4", source: rootfsURL.path, destination: "/", options: [])
            let containerImage = try await manager.imageStore.get(reference: image.reference)
            let imageEnvironment = (try await containerImage.config(for: .current).config?.env) ?? []
            let environment = Self.merge(imageEnvironment, plan.environment)
            let capabilities = try plan.capabilities.map { try CapabilityName(rawValue: $0) }
            let processUser = try plan.processUser.map { name in
                guard let user = VZUser.resolve(name) else { throw VZError.bootFailed("unknown user \(name)") }
                return user
            }
            let resources = VMResources(cpus: plan.cpus, memoryInBytes: plan.memoryBytes + VMResources.guestMemoryOverhead)
            interface = try network.createInterface(plan.vmID)
            guard let nic = interface, let gateway = nic.ipv4Gateway else { throw VZError.bootFailed("no vmnet interface") }
            cursor.used(index: Int(nic.ipv4Address.address.value) - Int(network.subnet.lower.value) - 2)
            let imageConfig = try await containerImage.config(for: .current).config
            let balloon = VZBalloonHandle()
            let container = try LinuxContainer(plan.vmID, rootfs: rootfs, vmm: VZBalloonVMM(base: vmm, handle: balloon), vm: resources) { config in
                if let imageConfig { config.process = .init(from: imageConfig) }
                config.interfaces = [nic]
                config.dns = .init(nameservers: [gateway.description])
                config.bootLog = BootLog.file(path: directory.appendingPathComponent("bootlog.log"))
                config.cpus = plan.cpus
                config.memoryInBytes = plan.memoryBytes
                config.hostname = plan.hostname
                config.useInit = plan.useInit
                config.sysctl = plan.sysctl
                config.process.workingDirectory = plan.workingDirectory
                config.process.environmentVariables = environment
                config.process.noNewPrivileges = plan.noNewPrivileges
                if !plan.capabilities.isEmpty { config.process.capabilities = LinuxCapabilities(capabilities: capabilities) }
                if let arguments = plan.processArguments { config.process.arguments = arguments }
                if let processUser {
                    config.process.user = ContainerizationOCI.User(uid: processUser.uid, gid: processUser.gid, umask: nil, additionalGids: [], username: "")
                    config.process.capabilities = LinuxCapabilities(capabilities: [])
                }
                if let pids = plan.pidsMax { config.unified["pids.max"] = "\(pids)" }
                for block in plan.blocks {
                    config.mounts.append(.block(format: "ext4", source: block.hostPath, destination: block.guestPath, options: block.readOnly ? ["ro"] : []))
                }
                for tmpfs in plan.tmpfs {
                    config.mounts.append(.any(type: "tmpfs", source: "tmpfs", destination: tmpfs.destination, options: tmpfs.options))
                }
                for share in plan.shares {
                    config.mounts.append(.share(source: share.hostPath, destination: share.guestPath, options: share.readOnly ? ["ro"] : []))
                }
            }
            do {
                try await container.create()
                try await container.start()
            } catch {
                try? await container.stop()
                throw error
            }
            let vm = ContainerizationVM(
                vmID: plan.vmID, container: container, baseEnvironment: environment, ipAddress: container.interfaces.first.map { "\($0.ipv4Address.address)" },
                rootfs: rootfsURL, balloon: balloon, memoryBytes: resources.memoryInBytes, release: { [weak self] id in await self?.release(id) })
            live[plan.vmID] = vm
            if ProcessInfo.processInfo.environment["RACKY_VZ_DEV_NO_BALLOON"] != "1" { vm.startReclaiming() }
            return vm
        } catch let error as VZError {
            release(plan.vmID)
            throw error
        } catch {
            release(plan.vmID)
            throw VZError.bootFailed("\(error)")
        }
    }

    /// Libera rede e pasta da VM (depois de parada, ou de um boot que falhou).
    func release(_ id: String) {
        live[id] = nil
        try? network.releaseInterface(id)
        try? FileManager.default.removeItem(at: paths.containerDirectory(id))
    }

    /// Para todas as VMs (fim do app).
    public func stopAll() async {
        // Todas ao mesmo tempo: cada parada educada pode levar até 30 s, e em fila a saída do app só alcançava a primeira.
        let vms = Array(live.values)
        await withTaskGroup(of: Void.self) { group in
            for vm in vms { group.addTask { await vm.stop() } }
        }
    }

    // MARK: Utilitários

    /// `KEY=VALUE`: o segundo conjunto vence, a ordem do primeiro se mantém (um `getenv` pega o primeiro duplicado, então não repete).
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

    /// Clone APFS (copy-on-write, instantâneo) do template; cai para cópia comum se o volume não suporta.
    static func clone(_ source: URL, to destination: URL) throws {
        try? FileManager.default.removeItem(at: destination)
        if clonefile(source.path, destination.path, 0) == 0 { return }
        try FileManager.default.copyItem(at: source, to: destination)
    }
}

/// Uma VM de computador em execução sobre `LinuxContainer`.
@available(macOS 26, *)
final class ContainerizationVM: RunningVM, VZBalloonControl {
    let vmID: String
    let ipAddress: String?
    private let container: LinuxContainer
    private let baseEnvironment: [String]
    private let release: @Sendable @concurrent (String) async -> Void
    private let stopped = Mutex(false)
    /// O disco da VM: identifica o processo do framework que roda esta VM, para o desligamento forçado.
    private let rootfs: URL
    private let balloon: VZBalloonHandle
    private let memoryBytes: UInt64
    private let reclaimer = Mutex<Task<Void, Never>?>(nil)

    init(vmID: String, container: LinuxContainer, baseEnvironment: [String], ipAddress: String?, rootfs: URL, balloon: VZBalloonHandle,
         memoryBytes: UInt64, release: @escaping @Sendable @concurrent (String) async -> Void) {
        self.vmID = vmID
        self.rootfs = rootfs
        self.balloon = balloon
        self.memoryBytes = memoryBytes
        self.container = container
        self.baseEnvironment = baseEnvironment
        self.ipAddress = ipAddress
        self.release = release
    }

    func startProcess(_ request: VZExecRequest) async throws -> any ComputerExecSession {
        guard let user = VZUser.resolve(request.user) else { throw VZError.unavailable("unknown user \(request.user ?? "")") }
        let (stream, continuation) = AsyncThrowingStream<DockerStreamFrame, any Error>.makeStream()
        let stdin = request.attachStdin ? StdinPipe() : nil
        let environment = ContainerizationBackend.merge(baseEnvironment, request.environment)
        let process = try await container.exec("x-\(UUID().uuidString.lowercased())") { config in
            config.arguments = request.command
            config.environmentVariables = environment
            if let directory = request.workingDirectory { config.workingDirectory = directory }
            config.user = ContainerizationOCI.User(uid: user.uid, gid: user.gid, umask: nil, additionalGids: [], username: "")
            if user.uid != 0 {
                // Como `docker exec -u agent`: sem capacidade nenhuma e sem ganhar privilégio.
                config.capabilities = LinuxCapabilities(capabilities: [])
                config.noNewPrivileges = true
            } else if request.podAdmin {
                config.capabilities = LinuxCapabilities(capabilities: Self.podAdminCapabilities)
            } else if request.systemAdmin {
                config.capabilities = LinuxCapabilities(capabilities: [.sysAdmin, .dacOverride, .chown, .fowner])
            }
            config.stdout = FrameWriter(kind: .stdout, continuation: continuation)
            config.stderr = FrameWriter(kind: .stderr, continuation: continuation)
            if let stdin { config.stdin = stdin }
        }
        do { try await process.start() } catch {
            try? await process.delete()
            continuation.finish(throwing: error)
            throw error
        }
        let done = AtomicFlag()
        let exit = Task<Int, any Error> {
            defer { continuation.finish() }
            let status = try await process.wait()
            _ = done.setOnce()
            try? await process.delete()
            return Int(status.exitCode)
        }
        return ContainerizationProcess(frames: stream, stdin: stdin, process: process, exit: exit, done: done)
    }

    /// O exec de administração da VM compartilhada (`VZExecRequest.podAdmin`): montar (overlay, proc, tmpfs, bind), criar namespaces
    /// e entrar neles, `pivot_root`, veth e iptables, `chroot` do `nsenter --root`, trocar de usuário e reduzir capacidades (`setpriv`),
    /// apagar a camada gravável de um computador e encerrar os processos dele. Sem MKNOD, SYS_MODULE, SYS_RAWIO, SYS_PTRACE e BPF.
    static let podAdminCapabilities: [CapabilityName] = [
        .sysAdmin, .netAdmin, .sysChroot, .setuid, .setgid, .setpcap, .kill, .dacOverride, .chown, .fowner, .fsetid,
    ]

    func dialVsock(port: UInt32) async throws -> FileHandle { try await container.dialVsock(port: port) }

    func copyIn(from source: URL, to guestPath: String) async throws {
        try await container.copyIn(from: source, to: URL(fileURLWithPath: guestPath))
    }

    func copyOut(from guestPath: String, to destination: URL) async throws {
        try await container.copyOut(from: URL(fileURLWithPath: guestPath), to: destination)
    }

    /// Ajusta o balão a cada poucos segundos (VZBalloonPolicy). Lê o `/proc/meminfo` da VM por um exec curto de root.
    func startReclaiming(every interval: Duration = .seconds(3)) {
        let task = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: interval)
                guard let self, !Task.isCancelled else { return }
                _ = await self.adjustBalloon(current: self.balloonState.withLock { $0.current ?? self.memoryBytes })
            }
        }
        reclaimer.withLock { $0?.cancel(); $0 = task }
    }

    /// Tamanho em vigor, última leitura e reserva antecipada (`reserve`) do balão.
    private struct BalloonState {
        var current: UInt64?
        var info: VZBalloonPolicy.MemInfo?
        var hold: (bytes: UInt64, until: ContinuousClock.Instant)?
    }
    private let balloonState = Mutex(BalloonState())

    /// Antes de um navegador subir (VM compartilhada): esvazia o balão já em `bytes` além do uso, em vez de esperar o pico ir para o
    /// swap e a próxima leitura (o ajuste devolve no máximo 512 MiB a cada 3 s; quatro navegadores subindo juntos levaram 600 MB ao
    /// swap no spike). A reserva vale por `hold`: o ajuste não volta a encher abaixo dela enquanto o navegador ainda está subindo.
    func reserve(bytes: UInt64) async { await reserve(bytes: bytes, hold: .seconds(30)) }

    func reserve(bytes: UInt64, hold: Duration) async {
        guard balloon.isAttached else { return }
        let target: UInt64? = balloonState.withLock { state in
            let current = state.current ?? memoryBytes
            let want = VZBalloonPolicy.reserved(current: current, configured: memoryBytes, info: state.info, extra: bytes)
            let until = ContinuousClock.now + hold
            state.hold = (max(state.hold?.bytes ?? 0, want), until)
            guard want > current else { return nil }
            state.current = want
            return want
        }
        if let target { await balloon.setTarget(bytes: target) }
    }

    /// Um passo do ajuste; devolve o tamanho em vigor depois dele.
    func adjustBalloon(current: UInt64) async -> UInt64 {
        guard balloon.isAttached else { return current }
        // Leitura que falha ou não volta em 10 s conta como "não sei": o balão esvazia e a próxima volta tenta de novo.
        let out = try? await run(VZExecRequest(command: ["cat", "/proc/meminfo"], user: "root"), timeout: .seconds(10))
        let info = out.flatMap { VZBalloonPolicy.parse($0.stdoutString) }
        let floor: UInt64 = balloonState.withLock { state in
            state.info = info
            guard let hold = state.hold else { return 0 }
            if ContinuousClock.now > hold.until { state.hold = nil; return 0 }
            return hold.bytes
        }
        // Uma reserva feita durante a leitura já mudou o tamanho em vigor: o passo parte dele.
        let base = balloonState.withLock { max($0.current ?? current, current) }
        let next = max(VZBalloonPolicy.next(current: base, configured: memoryBytes, info: info), min(floor, memoryBytes))
        balloonState.withLock { $0.current = next }
        if next != base {
            await balloon.setTarget(bytes: next)
            if ProcessInfo.processInfo.environment["RACKY_VZ_DEV_BALLOON_LOG"] == "1" {
                FileHandle.standardError.write(Data("balloon \(vmID): \(base >> 20) -> \(next >> 20) MiB of \(memoryBytes >> 20)\n".utf8))
            }
        }
        return next
    }

    func stop() async {
        guard stopped.withLock({ let first = !$0; $0 = true; return first }) else { return }
        reclaimer.withLock { $0?.cancel(); $0 = nil }
        let container = container
        // VM travada não responde ao desligamento educado; sem prazo, ela seguia ligada (e o registro preso) para sempre.
        if await !VZForceStop.finishes(within: .seconds(30), { try? await container.stop() }) {
            await VZForceStop.killVM(holding: rootfs)
        }
        await release(vmID)
    }
}

/// stdout/stderr do processo como frames (a mesma forma do multiplex do Docker).
@available(macOS 26, *)
struct FrameWriter: Writer {
    let kind: DockerStreamKind
    let continuation: AsyncThrowingStream<DockerStreamFrame, any Error>.Continuation
    func write(_ data: Data) throws { continuation.yield(DockerStreamFrame(kind: kind, data: data)) }
    func close() throws {}
}

/// stdin escrito aos poucos (`writeInput`) e fechado por `closeInput`.
@available(macOS 26, *)
final class StdinPipe: ReaderStream {
    private let source: AsyncStream<Data>
    private let continuation: AsyncStream<Data>.Continuation

    init() {
        (source, continuation) = AsyncStream<Data>.makeStream()
    }

    func stream() -> AsyncStream<Data> { source }
    func write(_ data: Data) { continuation.yield(data) }
    func finish() { continuation.finish() }
}

@available(macOS 26, *)
final class ContainerizationProcess: ComputerExecSession {
    let frames: AsyncThrowingStream<DockerStreamFrame, any Error>
    private let stdin: StdinPipe?
    private let process: LinuxProcess
    private let exit: Task<Int, any Error>
    private let done: AtomicFlag

    init(frames: AsyncThrowingStream<DockerStreamFrame, any Error>, stdin: StdinPipe?, process: LinuxProcess, exit: Task<Int, any Error>, done: AtomicFlag) {
        self.frames = frames
        self.stdin = stdin
        self.process = process
        self.exit = exit
        self.done = done
    }

    func writeInput(_ data: Data) async throws { stdin?.write(data) }
    func closeInput() async { stdin?.finish() }
    func finalExitCode() async throws -> Int { try await exit.value }

    /// Sem wrapper de grupo (o `VZGroupedExecSession` cuida do grupo): SIGTERM e, depois de `grace`, SIGKILL no processo.
    func terminateGroup(grace: Duration) async throws {
        try? await process.kill(.term)
        let deadline = ContinuousClock.now + grace
        while ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(50))
            if done.isSet { return }
        }
        try? await process.kill(.kill)
    }
}
