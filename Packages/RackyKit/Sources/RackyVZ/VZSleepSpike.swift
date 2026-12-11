import Containerization
import ContainerizationExtras
import Foundation
import Synchronization
@preconcurrency import Virtualization

// SPIKE DE MEDIÇÃO (não é recurso do produto): tirar um computador ocioso da memória do Mac e trazê-lo de volta.
// Só existe com `RACKY_VZ_DEV_SLEEP_SPIKE=1`; sem a variável nada aqui é criado nem chamado.
//
// O que ele prova: o pacote `containerization` não expõe `saveMachineStateTo`/`restoreMachineStateFrom`, mas entrega a
// `VZVirtualMachine` e a fila dela à extensão de instância (o mesmo caminho do balão). Daqui dá para pausar, salvar, PARAR a máquina
// (o processo XPC da VM sai e devolve a memória), restaurar no MESMO objeto `VZVirtualMachine` e retomar, sem tocar no pacote:
// o `LinuxContainer` segue achando que a VM nunca parou e cada exec novo abre uma conexão vsock nova.

/// Registro dos computadores do spike, por `vmID`.
public enum VZSleepSpike {
    public static var enabled: Bool { ProcessInfo.processInfo.environment["RACKY_VZ_DEV_SLEEP_SPIKE"] == "1" }
    /// `RACKY_VZ_DEV_SPIKE_ALL_CAPS=1`: o exec de administração (root) roda com todas as capacidades. Só para o spike de vários
    /// computadores numa VM, em que um script cria namespaces, veth, NAT e overlay para cada computador.
    public static let adminHasAllCapabilities = enabled && ProcessInfo.processInfo.environment["RACKY_VZ_DEV_SPIKE_ALL_CAPS"] == "1"

    /// Argumentos extras do kernel para as variantes (`RACKY_VZ_DEV_KERNEL_ARGS="init_on_free=1"`), separados por espaço.
    public static var extraKernelArguments: [String] {
        (ProcessInfo.processInfo.environment["RACKY_VZ_DEV_KERNEL_ARGS"] ?? "").split(separator: " ").map(String.init)
    }

    public struct Entry: Sendable {
        public var handle: VZSleepHandle
        public var vm: any RunningVM
        /// Refaz o que o provisionamento faz depois do boot (swap, segredos, espera da admin API e do runtime); devolve os tempos em ms.
        public var reprovision: (@Sendable () async throws -> [(String, Int)])?
        /// Reinício a frio com o disco preservado (para a VM, sobe outra sobre o mesmo `rootfs.ext4`); devolve os tempos em ms.
        public var coldRestart: (@Sendable (_ polite: Bool) async throws -> [(String, Int)])?
        /// Tamanho de memória pedido ao balão, em bytes (o ajuste automático segue rodando, a não ser com `RACKY_VZ_DEV_NO_BALLOON=1`).
        public var setBalloon: (@Sendable (UInt64) async -> Void)?
        /// Depois de restaurar: o balão do guest volta cheio e o do Mac zerado. Esvazia de verdade e recomeça o ajuste automático.
        public var resetBalloon: (@Sendable () async -> Void)?
    }

    private static let entries = Mutex<[String: Entry]>([:])

    public static func entry(_ vmID: String) -> Entry? { entries.withLock { $0[vmID] } }
    public static var vmIDs: [String] { entries.withLock { Array($0.keys) } }
    static func register(_ vmID: String, _ entry: Entry) { entries.withLock { $0[vmID] = entry } }
    static func update(_ vmID: String, _ change: @Sendable (inout Entry) -> Void) {
        entries.withLock { all in
            guard var entry = all[vmID] else { return }
            change(&entry)
            all[vmID] = entry
        }
    }
    static func remove(_ vmID: String) { entries.withLock { $0[vmID] = nil } }

    /// Refaz as montagens virtiofs do container depois de restaurar (roda na VM como root com CAP_SYS_ADMIN). O servidor virtiofs do
    /// Mac nasce de novo na restauração e não conhece os inodes que o guest guardou: toda montagem responde ENOENT. A raiz do
    /// dispositivo (nó 1) segue válida, então monta-se a raiz num ponto temporário e cada montagem é refeita por bind a partir dela.
    public static let rebindShares = """
        set -e
        t=/mnt/.racky-vfs
        list=$(grep ' - virtiofs ' /proc/self/mountinfo | awk '{print $4, $5, $6}')
        mkdir -p $t
        mount -t virtiofs virtiofs $t
        echo "$list" | while read root point options; do
          [ -n "$point" ] || continue
          umount -l "$point"
          mount --bind "$t$root" "$point"
          case ",$options," in *,ro,*) mount -o remount,bind,ro "$point" ;; esac
        done
        umount $t
        grep -c ' - virtiofs ' /proc/self/mountinfo
        """
}

/// A `VZVirtualMachine` de um computador, alcançada pela extensão de instância.
public final class VZSleepHandle: Sendable {
    private struct Ref: @unchecked Sendable {  // SAFETY: `vm` só é tocada na fila da própria VM (`queue`).
        let vm: VZVirtualMachine
        let queue: DispatchQueue
        let instance: VZVirtualMachineInstance
    }
    private let ref = Mutex<Ref?>(nil)
    private let report = Mutex<[String]>([])
    private let asleep = Mutex(false)

    public init() {}

    /// O que `validateSaveRestoreSupport()` disse da configuração real (e de cada variante, se recusou).
    public var validation: [String] { report.withLock { $0 } }
    /// `true` entre o `sleep` e o `wake`: o ajuste do balão não mexe na VM enquanto isso.
    public var isAsleep: Bool { asleep.withLock { $0 } }

    func note(_ line: String) { report.withLock { $0.append(line) } }

    func attach(_ instance: VZVirtualMachineInstance) {
        ref.withLock { $0 = Ref(vm: instance.vzVirtualMachine, queue: instance.vmQueue, instance: instance) }
    }

    private func current() throws -> Ref {
        guard let ref = ref.withLock({ $0 }) else { throw VZError.notReady("sleep spike: no virtual machine attached") }
        return ref
    }

    private func onQueue(_ body: @escaping @Sendable (VZVirtualMachine, @escaping @Sendable ((any Error)?) -> Void) -> Void) async throws {
        let ref = try current()
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
            ref.queue.async {
                body(ref.vm) { error in
                    if let error { continuation.resume(throwing: error) } else { continuation.resume() }
                }
            }
        }
    }

    public func pause() async throws {
        try await onQueue { vm, done in
            vm.pause { result in
                if case .failure(let error) = result { done(error) } else { done(nil) }
            }
        }
    }

    public func resume() async throws {
        try await onQueue { vm, done in
            vm.resume { result in
                if case .failure(let error) = result { done(error) } else { done(nil) }
            }
        }
    }

    public func save(to url: URL) async throws {
        try await onQueue { vm, done in vm.saveMachineStateTo(url: url) { done($0) } }
    }

    /// Para a máquina SEM falar com o agente de dentro (a VM está pausada): é o que faz o processo da VM sair.
    public func stopMachine() async throws {
        try await onQueue { vm, done in vm.stop { done($0) } }
        asleep.withLock { $0 = true }
    }

    public func restore(from url: URL) async throws {
        try await onQueue { vm, done in vm.restoreMachineStateFrom(url: url) { done($0) } }
    }

    public func markAwake() { asleep.withLock { $0 = false } }

    /// Acerta o relógio da VM pelo do Mac, por uma conexão NOVA com o agente (a do `TimeSyncer` do pacote pode ter morrido na parada).
    public func syncClock() async throws {
        let ref = try current()
        let agent = try await ref.instance.dialAgent()
        var now = timeval()
        gettimeofday(&now, nil)
        do {
            try await agent.setTime(sec: Int64(now.tv_sec), usec: Int32(now.tv_usec))
            try await agent.close()
        } catch {
            try? await agent.close()
            throw error
        }
    }

    /// Estado da máquina, identidade dos dispositivos vivos e o MAC (para ver o que muda entre parar e restaurar).
    public func describe() async -> String {
        guard let ref = try? current() else { return "no vm" }
        return await withCheckedContinuation { (continuation: CheckedContinuation<String, Never>) in
            ref.queue.async {
                let vm = ref.vm
                func identity(_ object: AnyObject?) -> String { object.map { "\(Unmanaged.passUnretained($0).toOpaque())" } ?? "nil" }
                let text = "state=\(vm.state.rawValue) canPause=\(vm.canPause) canResume=\(vm.canResume) canStop=\(vm.canStop) "
                    + "socket=\(identity(vm.socketDevices.first)) balloon=\(identity(vm.memoryBalloonDevices.first)) "
                    + "net=\(identity(vm.networkDevices.first)) dirshare=\(identity(vm.directorySharingDevices.first))"
                continuation.resume(returning: text)
            }
        }
    }
}

/// Valida a configuração REAL (a que o pacote montou, com o balão) para salvar/restaurar e guarda a `VZVirtualMachine`.
struct VZSleepSpikeExtension: VZInstanceExtension {
    let handle: VZSleepHandle

    func configureVZ(_ config: inout VZVirtualMachineConfiguration, allocator: any AddressAllocator<Character>, storageDeviceCount: Int,
                     mountsByID: [String: [Mount]]) throws {
        let target = config
        func kinds(_ objects: [NSObject]) -> String { objects.map { "\(type(of: $0))" }.joined(separator: ",") }
        handle.note("devices: storage=[\(kinds(target.storageDevices))] attachments=[\(kinds(target.storageDevices.map(\.attachment)))] "
            + "network=[\(kinds(target.networkDevices))] netAttachment=[\(kinds(target.networkDevices.compactMap(\.attachment)))] "
            + "dirshare=[\(kinds(target.directorySharingDevices))] share=[\(kinds(target.directorySharingDevices.compactMap { ($0 as? VZVirtioFileSystemDeviceConfiguration)?.share }))] "
            + "socket=[\(kinds(target.socketDevices))] balloon=[\(kinds(target.memoryBalloonDevices))] entropy=[\(kinds(target.entropyDevices))] "
            + "serial=[\(kinds(target.serialPorts))] console=[\(kinds(target.consoleDevices))] platform=\(type(of: target.platform)) "
            + "bootLoader=\(target.bootLoader.map { "\(type(of: $0))" } ?? "nil") mac=\(target.networkDevices.first?.macAddress.string ?? "?") cpus=\(target.cpuCount) memoryMiB=\(target.memorySize >> 20)")
        @discardableResult func check(_ label: String) -> Bool {
            do {
                try target.validateSaveRestoreSupport()
                handle.note("validateSaveRestoreSupport [\(label)]: ACCEPTED")
                return true
            } catch {
                let ns = error as NSError
                handle.note("validateSaveRestoreSupport [\(label)]: REFUSED \(ns.domain) \(ns.code) \(ns.localizedDescription) \(ns.localizedFailureReason ?? "")")
                return false
            }
        }
        let accepted = check("full configuration")
        // Uma variante por dispositivo (tira, valida, devolve): diz quem é o culpado quando a completa é recusada, e confirma
        // que nenhum outro também seria. Roda mesmo quando a completa passa (custa microssegundos e fica no relatório).
        let shares = target.directorySharingDevices
        target.directorySharingDevices = []
        check("without virtiofs")
        target.directorySharingDevices = shares
        let network = target.networkDevices
        target.networkDevices = []
        check("without network")
        let nat = VZVirtioNetworkDeviceConfiguration()
        nat.attachment = VZNATNetworkDeviceAttachment()
        target.networkDevices = [nat]
        check("network = NAT attachment instead of vmnet")
        target.networkDevices = network
        let balloons = target.memoryBalloonDevices
        target.memoryBalloonDevices = []
        check("without balloon")
        target.memoryBalloonDevices = balloons
        let sockets = target.socketDevices
        target.socketDevices = []
        check("without vsock")
        target.socketDevices = sockets
        let serial = target.serialPorts
        target.serialPorts = []
        check("without serial console")
        target.serialPorts = serial
        if !accepted {
            target.directorySharingDevices = []
            target.networkDevices = []
            check("without virtiofs and network")
            target.directorySharingDevices = shares
            target.networkDevices = network
        }
    }

    func didCreate(_ instance: VZVirtualMachineInstance) throws { handle.attach(instance) }
}
