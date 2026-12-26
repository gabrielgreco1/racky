import Darwin
import Foundation
import RackyCore
import Synchronization
import RackyDocker
import Testing

@testable import RackyVZ

private func scratch() throws -> URL {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("vz-pod-\(UUID().uuidString)", isDirectory: true)
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

private let image = VZBootImage(reference: "racky-computer:vz", digest: "sha256:abc", templateRootfs: URL(fileURLWithPath: "/nonexistent/rootfs.ext4"))

/// VM compartilhada pelos computadores de uma sessão (`VZPlacement`, `VZPod`), com o backend de VM falso.
@Suite struct VZPodTests {
    struct Rig {
        let root: URL
        let backend = FakeBackend()
        let registry: VZRegistry
        let placement: VZPlacement
        let paths: VZPaths

        init(perVM: Int = 4, idle: Duration? = .seconds(60)) throws {
            root = try scratch()
            registry = VZRegistry(url: root.appendingPathComponent("registry.json"))
            paths = VZPaths(appDataRoot: root)
            var config = VZPodConfig()
            config.computersPerVM = perVM
            config.idleStopAfter = idle
            config.idleCheckEvery = .seconds(3600)  // o teste chama `sweepIdle` com o relógio que quiser
            config.hostCPUs = 10
            config.runtimeReadyTimeout = .seconds(5)
            placement = VZPlacement(config: config, backend: backend, image: image, paths: paths, registry: registry, owner: "racky-test")
        }

        var provisioning: VZComputerProvisioning {
            VZComputerProvisioning(
                registry: registry, secrets: BoxSecretFiles(root: root.appendingPathComponent("secrets", isDirectory: true)), owner: "racky-test",
                runtimeReadyTimeout: .seconds(5), placement: placement) { [backend] in (backend: backend, image: image) }
        }

        func spec(_ name: String, session: String = "claude-a", display: ComputerDisplay = .http, keepAwake: (@Sendable () async -> Bool)? = nil) -> ComputerSpec {
            var spec = ComputerSpec(
                name: name, parent: session, display: display, profile: nil, proxy: "direct", proxiesAllowed: [], allowHosts: [], batch: nil,
                run: RunFolder(root: root.appendingPathComponent("runs/\(session)/\(name)", isDirectory: true)))
            spec.keepAwake = keepAwake
            return spec
        }

        func cleanup() { try? FileManager.default.removeItem(at: root) }
    }

    private static func computer(_ handle: ProvisionedHandle) throws -> VZPodComputer {
        try #require((handle.backend as? VZPodComputerBackend)?.computer)
    }

    /// Quem conversa com a VM solta a conexão depois da resposta, e quem liga é aceito depois do `connect`: num Mac ocupado, bem depois.
    private static func connections(_ count: Int, of handle: ProvisionedHandle) async throws {
        let computer = try computer(handle), end = ContinuousClock.now + .seconds(30)
        while await computer.openConnections != count, .now < end { try await Task.sleep(for: .milliseconds(10)) }
        try #require(await computer.openConnections == count)
    }

    private static func podctl(_ vm: FakeVM, _ verb: String) -> [VZExecRequest] {
        vm.processes.map(\.request).filter { $0.command.count > 2 && $0.command[1] == VZPodScript.path && $0.command[2] == verb }
    }

    // MARK: Colocação

    @Test func computersOfOneSessionShareAVMAndAnotherSessionGetsItsOwn() async throws {
        let rig = try Rig()
        defer { rig.cleanup() }
        let a1 = try await rig.provisioning.provision(rig.spec("a1"))
        let a2 = try await rig.provisioning.provision(rig.spec("a2"))
        let b1 = try await rig.provisioning.provision(rig.spec("b1", session: "claude-b"))

        #expect(rig.backend.plans.count == 2)
        let host = try #require(rig.backend.plans.first)
        // O host: imagem só leitura em /image, disco que sobrevive à parada, a pasta da sessão e os segredos da VM, sem capacidades.
        #expect(host.blocks == [.init(hostPath: "/nonexistent/rootfs.ext4", guestPath: "/image", readOnly: true)])
        #expect(host.persistentRootfs?.path.hasSuffix("vz/pods/\(host.vmID)/rootfs.ext4") == true)
        #expect(host.processUser == "egress")
        #expect(host.processArguments?.first == "python3")
        #expect(host.useInit && host.noNewPrivileges && host.capabilities.isEmpty)
        #expect(host.sysctl["net.ipv4.ip_forward"] == "1")
        #expect(host.shares.contains { $0.guestPath == "/mnt/racky/runs" && $0.hostPath.hasSuffix("runs/claude-a") && !$0.readOnly })
        #expect(host.shares.contains { $0.guestPath == "/mnt/racky/secrets" && $0.readOnly && $0.hostPath.contains("vz/pods/\(host.vmID)/") })
        // Uma VM só da sessão B; nenhuma pasta de A nela.
        let other = rig.backend.plans[1]
        #expect(other.shares.contains { $0.guestPath == "/mnt/racky/runs" && $0.hostPath.hasSuffix("runs/claude-b") })

        let vm = rig.backend.vms[0]
        #expect(Self.podctl(vm, "add").count == 2)
        #expect(Self.podctl(rig.backend.vms[1], "add").count == 1)
        let slots = try [Self.computer(a1).slot, Self.computer(a2).slot]
        #expect(slots == [1, 2])
        // Um registro por VM (não por computador).
        #expect(await rig.registry.entries.count == 2)

        // Exec das ferramentas: entra nos namespaces do computador como `agent`, sem capacidades, no cgroup dele.
        let outcome = try await a2.backend.execRun(BackendExec(argv: ["echo", "hi"], cwd: "/work"), timeout: .seconds(5))
        #expect(outcome.exitCode == 0)
        let exec = try #require(vm.processes.last?.request)
        #expect(exec.podAdmin && exec.user == "root")
        #expect(exec.command[3] == "/sys/fs/cgroup/c2/cgroup.procs")
        #expect(exec.command.contains("--target=4242") && exec.command.contains("--reuid=10001") && exec.command.contains("--no-new-privs"))
        #expect(exec.command.contains("--bounding-set=-all") && exec.command.contains("--chdir=/work"))
        #expect(exec.command.suffix(2) == ["echo", "hi"])

        for handle in [a1, a2, b1] { await handle.teardown() }
    }

    @Test func aFullVMOpensASecondOneForTheSameSession() async throws {
        let rig = try Rig(perVM: 2)
        defer { rig.cleanup() }
        var handles: [ProvisionedHandle] = []
        for name in ["c1", "c2", "c3"] { handles.append(try await rig.provisioning.provision(rig.spec(name))) }
        #expect(rig.backend.plans.count == 2)
        #expect(await rig.placement.pods(for: "claude-a").count == 2)
        for handle in handles { await handle.teardown() }
    }

    @Test func theLastComputerToStopStopsTheVMAndRemovesItsDisk() async throws {
        let rig = try Rig()
        defer { rig.cleanup() }
        let a1 = try await rig.provisioning.provision(rig.spec("a1"))
        let a2 = try await rig.provisioning.provision(rig.spec("a2"))
        let vm = rig.backend.vms[0]
        let podDirectory = rig.paths.podDirectory(vm.vmID)
        #expect(FileManager.default.fileExists(atPath: podDirectory.path))

        await a1.teardown()
        // O primeiro sai pelo `podctl remove ... discard` (a camada gravável dele vai junto); a VM segue com o outro.
        #expect(Self.podctl(vm, "remove").first?.command.contains("discard") == true)
        #expect(vm.stops == 0)

        await a2.teardown()
        #expect(vm.stops == 1)
        #expect(await rig.registry.entries.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: podDirectory.path))
        #expect(await rig.placement.podIDs.isEmpty)
    }

    // MARK: Tamanho

    @Test func theVMIsSizedByTheNumberOfComputersItHolds() {
        let one = VZPodSizing.forComputers(1, hostCPUs: 10)
        let two = VZPodSizing.forComputers(2, hostCPUs: 10)
        let four = VZPodSizing.forComputers(4, hostCPUs: 10)
        #expect(one.memoryBytes == 3 << 30 && one.cpus == 2)
        #expect(two.memoryBytes == 4 << 30 && two.cpus == 4)
        #expect(four.memoryBytes == 5632 << 20 && four.cpus == 8)
        // Nunca passa de 5,5 GiB nem tira os 2 últimos núcleos do Mac.
        #expect(VZPodSizing.forComputers(8, hostCPUs: 8).memoryBytes == 5632 << 20)
        #expect(VZPodSizing.forComputers(8, hostCPUs: 8).cpus == 6)
        // O limite de processos sobe com os computadores (4 navegadores usaram 495 de 1536 no spike).
        #expect(four.pidsMax == 1536 * 4 + 512)
        // Teto de um computador: o de hoje, abaixo da VM.
        #expect(four.computerMemoryMax(3 << 30) == 3 << 30)
        #expect(one.computerMemoryMax(3 << 30) == (3 << 30) - (768 << 20))
    }

    @Test func eachComputerGetsItsOwnCgroupLimits() async throws {
        let rig = try Rig()
        defer { rig.cleanup() }
        let handle = try await rig.provisioning.provision(rig.spec("a1", display: .headless))
        let add = try #require(Self.podctl(rig.backend.vms[0], "add").first)
        // add <slot> fresh <memory.max> <pids.max> <cpu quota>: 3 GiB, 1536 processos e 2 CPUs de um computador headless de hoje.
        #expect(Array(add.command.suffix(6)) == ["1", "fresh", "\(UInt64(3) << 30)", "1536", "200000", "0,1"])
        await handle.teardown()
    }

    @Test func eachComputerSeesOnlyItsOwnVCPUs() {
        #expect(VZPodSizing.cpuset(slot: 1, computerCPUs: 2, vmCPUs: 8) == "0,1")
        #expect(VZPodSizing.cpuset(slot: 4, computerCPUs: 2, vmCPUs: 8) == "6,7")
        // Mais computadores que vCPUs: dão a volta (dividem com o vizinho; o `cpu.max` segue valendo).
        #expect(VZPodSizing.cpuset(slot: 3, computerCPUs: 2, vmCPUs: 4) == "0,1")
        #expect(VZPodSizing.cpuset(slot: 2, computerCPUs: 2, vmCPUs: 3) == "2,0")
        #expect(VZPodSizing.cpuset(slot: 1, computerCPUs: 4, vmCPUs: 2) == "0,1")
    }

    // MARK: Especificação de um computador

    @Test func theMemberSpecIsTodaysComputerWithItsFoldersInsideTheVMShares() throws {
        let runs = URL(fileURLWithPath: "/data/runs/s1")
        let secrets = URL(fileURLWithPath: "/data/vz/pods/ab-vm-1/secrets/boxes")
        var plan = VZVMPlan(
            vmID: "x", hostname: "computer", cpus: 2, memoryBytes: 3 << 30,
            environment: ["RACKY_DISPLAY=browser", "RACKY_ADMIN_BIND=127.0.0.1", "RACKY_VSOCK_PORT=8791", "BAD=a\nb"], workingDirectory: "/work",
            capabilities: ["NET_ADMIN", "SETUID"], noNewPrivileges: true, useInit: true, pidsMax: 1536,
            tmpfs: [.init(destination: "/tmp", options: ["nosuid", "size=1g", "mode=1777"])],
            shares: [
                .init(hostPath: "/data/runs/s1/scout/work", guestPath: "/work", readOnly: false),
                .init(hostPath: "/data/vz/pods/ab-vm-1/secrets/boxes/id1/work", guestPath: "/run/abx-secrets", readOnly: true),
            ], stopTimeoutSeconds: 5)
        let member = try VZPodMember(plan: plan, runs: runs, secrets: secrets, sizing: .forComputers(4, hostCPUs: 10))
        let lines = member.spec.split(separator: "\n").map(String.init)
        #expect(lines.contains("env RACKY_DISPLAY=browser"))
        #expect(lines.contains("env RACKY_ADMIN_BIND=0.0.0.0"))
        #expect(!member.spec.contains("RACKY_VSOCK_PORT") && !member.spec.contains("127.0.0.1") && !member.spec.contains("BAD="))
        #expect(lines.contains("tmpfs /tmp rw,nosuid,size=1g,mode=1777"))
        #expect(lines.contains("bind runs/scout/work /work rw"))
        #expect(lines.contains("bind secrets/id1/work /run/abx-secrets ro"))
        #expect(lines.contains("caps net_admin,setuid"))
        #expect(lines.contains("nnp 1") && lines.contains("cwd /work"))

        // Uma pasta do Mac fora das pastas da VM não monta (a VM não ganha pasta nova depois do boot).
        plan.shares.append(.init(hostPath: "/Users/someone/elsewhere", guestPath: "/x", readOnly: false))
        #expect(throws: VZPlanError.self) { try VZPodMember(plan: plan, runs: runs, secrets: secrets, sizing: .forComputers(4, hostCPUs: 10)) }
    }

    @Test func execInsideAComputerDropsEveryCapabilityForTheAgentAndTheDangerousOnesForRoot() {
        let agent = VZPodScript.execArguments(slot: 3, pid: 77, user: VZUser(uid: 10001, gid: 10001), workingDirectory: "/work", command: ["id"])
        #expect(agent[3] == "/sys/fs/cgroup/c3/cgroup.procs")
        #expect(agent.contains("--reuid=10001") && agent.contains("--clear-groups") && agent.contains("--bounding-set=-all"))
        #expect(agent.contains("--no-new-privs") && agent.contains("--pdeathsig=KILL") && agent.contains("--ambient-caps=-all"))
        #expect(agent.contains("--net") && agent.contains("--pid") && agent.contains("--mount") && agent.contains("--cgroup"))
        let root = VZPodScript.execArguments(slot: 3, pid: 77, user: VZUser(uid: 0, gid: 0), workingDirectory: "/", command: ["kill"])
        let bounding = root.first { $0.hasPrefix("--bounding-set=") } ?? ""
        for forbidden in ["sys_admin", "net_admin", "mknod", "sys_chroot", "sys_ptrace", "net_raw"] { #expect(!bounding.contains(forbidden)) }
        #expect(!root.contains { $0.hasPrefix("--reuid") })
    }

    // MARK: Ociosidade

    @Test func anIdleVMStopsKeepsItsDiskAndWakesColdOnTheNextCommand() async throws {
        let rig = try Rig()
        defer { rig.cleanup() }
        let handle = try await rig.provisioning.provision(rig.spec("a1"))
        let vm = rig.backend.vms[0]
        try await Self.connections(0, of: handle)
        // Antes do prazo nada acontece.
        #expect(await rig.placement.sweepIdle(now: .now + .seconds(30)).isEmpty)
        let slept = await rig.placement.sweepIdle(now: .now + .seconds(61))
        #expect(slept == [vm.vmID])
        #expect(vm.stops == 1)
        // O disco e o registro ficam (a VM volta a frio sobre o mesmo disco).
        #expect(await rig.registry.entries.count == 1)
        let pod = try #require(await rig.placement.allPods.first)
        #expect(await pod.state == .asleep)
        // A miniatura da sidebar não acorda a VM.
        await #expect(throws: ToolError.self) { _ = try await handle.backend.runtime("frame", [:], timeout: 5) }
        #expect(rig.backend.vms.count == 1)

        // O próximo comando acorda: a VM sobe de novo (mesmo id, mesmo disco) e o computador volta com a camada gravável dele.
        let outcome = try await handle.backend.execRun(BackendExec(argv: ["echo", "hi"], cwd: "/work"), timeout: .seconds(5))
        #expect(outcome.exitCode == 0)
        try #require(rig.backend.vms.count == 2)
        #expect(rig.backend.plans[1].vmID == vm.vmID)
        #expect(rig.backend.plans[1].persistentRootfs == rig.backend.plans[0].persistentRootfs)
        let add = try #require(Self.podctl(rig.backend.vms[1], "add").first)
        #expect(add.command.contains("resume"))
        // Os segredos voltam (o tmpfs /run/racky se perdeu com a VM).
        #expect(rig.backend.vms[1].processes.contains { $0.request.command.last == "abx-provision" })
        #expect(await pod.boots == 2)
        await handle.teardown()
    }

    @Test func aVMNeverStopsWhileTheAppHoldsItAHumanHasControlOrHelpIsOpen() async throws {
        let rig = try Rig()
        defer { rig.cleanup() }
        let hold = HoldFlag(true)
        let handle = try await rig.provisioning.provision(rig.spec("a1", keepAwake: { hold.value }))
        #expect(await rig.placement.sweepIdle(now: .now + .seconds(3600)).isEmpty)
        hold.set(false)
        try await Self.connections(0, of: handle)
        #expect(await rig.placement.sweepIdle(now: .now + .seconds(3600)).count == 1)
        await handle.teardown()
    }

    @Test func aVMNeverStopsWhileACommandOrAJobRuns() async throws {
        let rig = try Rig()
        defer { rig.cleanup() }
        let handle = try await rig.provisioning.provision(rig.spec("a1"))
        let computer = try Self.computer(handle)

        // Operação em curso.
        await computer.begin()
        #expect(await rig.placement.sweepIdle(now: .now + .seconds(3600)).isEmpty)
        await computer.end()

        // Job de fundo ainda rodando.
        let job = try await handle.backend.execStart(BackendExec(argv: ["hang-forever"], cwd: "/work"))
        #expect(await rig.placement.sweepIdle(now: .now + .seconds(3600)).isEmpty)
        _ = try await handle.backend.execCancel(jobID: job)
        try await Self.connections(0, of: handle)
        #expect(await rig.placement.sweepIdle(now: .now + .seconds(3600)).count == 1)
        await handle.teardown()
    }

    @Test func aVMNeverStopsWithAConnectionOpenThroughTheBridge() async throws {
        let rig = try Rig()
        defer { rig.cleanup() }
        let handle = try await rig.provisioning.provision(rig.spec("a1"))
        let target = try await handle.backend.adminTunnel(port: 5432)
        try await Self.connections(0, of: handle)
        // Um viewer ou túnel aberto: conexão TCP na porta da admin no Mac, sem nada trafegando.
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        defer { close(fd) }
        var address = sockaddr_in()
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = in_port_t(UInt16(target.adminPort).bigEndian)
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
        let connected = withUnsafePointer(to: &address) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        #expect(connected == 0)
        try await Self.connections(1, of: handle)
        #expect(await rig.placement.sweepIdle(now: .now + .seconds(3600)).isEmpty)
        await handle.teardown()
    }

    @Test func idleStopCanBeTurnedOff() async throws {
        let rig = try Rig(idle: nil)
        defer { rig.cleanup() }
        let handle = try await rig.provisioning.provision(rig.spec("a1"))
        #expect(await rig.placement.sweepIdle(now: .now + .seconds(86_400)).isEmpty)
        await handle.teardown()
    }

    @Test func theSchedulerHoldsTheVMWhileAHumanHasControlOrHelpIsOpen() async throws {
        let rig = try Rig()
        defer { rig.cleanup() }
        let computer = try ManagedComputer(name: "a1", display: .headless, run: RunFolder(root: rig.root.appendingPathComponent("runs/x/a1")), backend: LazyComputerBackend())
        #expect(await computer.holdsVMAwake == false)
        await computer.takeOver()
        #expect(await computer.holdsVMAwake)
        await computer.handBack()
        #expect(await computer.holdsVMAwake == false)
    }

    // MARK: Caminho de volta

    @Test func theEnvironmentSwitchRestoresOneVMPerComputer() async throws {
        #expect(VZPodConfig.from(environment: [:]) != nil)
        #expect(VZPodConfig.from(environment: ["RACKY_VZ_ONE_VM_PER_COMPUTER": "1"]) == nil)
        #expect(VZPodConfig.from(environment: ["RACKY_VZ_COMPUTERS_PER_VM": "2"])?.computersPerVM == 2)
        #expect(VZPodConfig.from(environment: ["RACKY_VZ_IDLE_STOP_S": "0"])?.idleStopAfter == nil)
        let root = try scratch()
        defer { try? FileManager.default.removeItem(at: root) }
        let off = VZRuntime.Config(appDataRoot: root, secretsRoot: root, owner: "x", runtimeRoot: nil, environment: ["RACKY_VZ_ONE_VM_PER_COMPUTER": "1"])
        #expect(off.pods == nil)
        #expect(VZRuntime.Config(appDataRoot: root, secretsRoot: root, owner: "x", runtimeRoot: nil, environment: [:]).pods != nil)

        // Sem colocação, dois computadores da mesma sessão sobem em duas VMs, como antes.
        let backend = FakeBackend()
        let registry = VZRegistry(url: root.appendingPathComponent("registry.json"))
        let provisioning = VZComputerProvisioning(
            registry: registry, secrets: BoxSecretFiles(root: root.appendingPathComponent("secrets", isDirectory: true)), owner: "racky-test",
            runtimeReadyTimeout: .seconds(5)) { (backend: backend, image: image) }
        func spec(_ name: String) -> ComputerSpec {
            ComputerSpec(name: name, parent: "claude", display: .http, profile: nil, proxy: "direct", proxiesAllowed: [], allowHosts: [], batch: nil,
                         run: RunFolder(root: root.appendingPathComponent("runs/s/\(name)", isDirectory: true)))
        }
        let first = try await provisioning.provision(spec("one"))
        let second = try await provisioning.provision(spec("two"))
        #expect(backend.plans.count == 2)
        #expect(backend.plans.allSatisfy { $0.blocks.isEmpty && $0.persistentRootfs == nil })
        await first.teardown()
        await second.teardown()
    }

    @Test func afterAnUpdateTheStartupSweepClearsOldVMsAndOldSharedDisks() async throws {
        // Versão anterior: uma VM por computador, registrada por um processo que já morreu; e o disco de uma VM compartilhada de uma
        // execução anterior. Os computadores voltam recriados (`liveComputers()` é sempre vazio): nada antigo pode sobrar.
        let root = try scratch()
        defer { try? FileManager.default.removeItem(at: root) }
        let runtime = VZRuntime(config: VZRuntime.Config(appDataRoot: root, secretsRoot: root, owner: "x", runtimeRoot: nil, environment: [:]))
        let paths = runtime.paths
        let fm = FileManager.default
        try fm.createDirectory(at: paths.containerDirectory("ab-old1"), withIntermediateDirectories: true)
        try fm.createDirectory(at: paths.podDirectory("ab-vm-old"), withIntermediateDirectories: true)
        try Data("x".utf8).write(to: paths.podDirectory("ab-vm-old").appendingPathComponent("rootfs.ext4"))
        try await runtime.registry.add(VZRegistryEntry(vmID: "ab-old1", computerID: "c1", name: "old", owner: "x", hostPID: 999_999))
        try await runtime.registry.add(VZRegistryEntry(vmID: "ab-vm-old", computerID: "pod", name: "pod s", owner: "x", hostPID: 999_998))
        let report = await runtime.startupSweep()
        #expect(Set(report.removedEntries) == ["ab-old1", "ab-vm-old"])
        #expect(await runtime.registry.entries.isEmpty)
        #expect(!fm.fileExists(atPath: paths.containerDirectory("ab-old1").path))
        #expect(!fm.fileExists(atPath: paths.podDirectory("ab-vm-old").path))
    }

    // MARK: Balão

    @Test func aBrowserStartReservesMemoryAheadAndTheReservationIsHeld() {
        let mib: UInt64 = 1 << 20
        let configured = 6144 * mib
        // Uso real 1000 MiB com o balão em 1600 MiB em vigor: reservar 384 MiB pede 1000 + 512 + 384.
        let info = VZBalloonPolicy.MemInfo(total: 6000 * mib, available: 6000 * mib - (1000 * mib + (configured - 1600 * mib)))
        #expect(VZBalloonPolicy.reserved(current: 1600 * mib, configured: configured, info: info, extra: 384 * mib) == 1896 * mib)
        // Sem leitura ainda, soma ao que está em vigor (sem passar do configurado).
        #expect(VZBalloonPolicy.reserved(current: 6000 * mib, configured: configured, info: nil, extra: 384 * mib) == configured)
    }
}

/// O "segure a VM" que o app passaria (`ComputerSpec.keepAwake`), trocado pelo teste.
private final class HoldFlag: Sendable {
    private let held: Mutex<Bool>
    init(_ value: Bool) { held = Mutex(value) }
    var value: Bool { held.withLock { $0 } }
    func set(_ value: Bool) { held.withLock { $0 = value } }
}
