import Darwin
import Foundation
import Synchronization

/// O serviço local dos pipelines (`docs/pipelines/spec/06-servico.md`, "Partida"): um filho de longa vida que recebe uma linha pela
/// entrada padrão, responde uma linha e segue rodando. A entrada fica ABERTA de propósito: ela fechar é o aviso de que o app acabou,
/// também quando o app cai. Ambiente explícito (nada herdado) e nenhuma espera bloqueante (callbacks do GCD).
///
/// Soltar a última referência para o serviço, do mesmo jeito que `stop()`.
public final class ServiceProcess: Sendable {
    public enum Failure: Error, Equatable, Sendable {
        /// O programa nem começou (sumiu, sem permissão, pasta de trabalho apagada).
        case launch(String)
        /// Acabou antes da primeira linha. `error` é o fim do que ele escreveu em stderr.
        case ended(status: Int32, error: String)
        /// O prazo passou sem a primeira linha. Ele segue rodando: quem chamou decide parar.
        case silent(error: String)
        /// Não lê mais a entrada: acabou, ou `stop()` já a fechou.
        case notListening
    }

    private let service: Service

    private init(_ service: Service) { self.service = service }
    deinit { service.stop(grace: Self.grace) }

    /// O que o contrato dá ao serviço para guardar tudo e sair depois que a entrada fecha.
    public static let grace = Duration.seconds(5)

    public static func launch(
        executable: URL, arguments: [String], environment: [String: String], currentDirectory: URL? = nil
    ) throws -> ServiceProcess {
        let service = Service()
        try service.start(executable: executable, arguments: arguments, environment: environment, currentDirectory: currentDirectory)
        return ServiceProcess(service)
    }

    /// Escreve a linha e deixa a entrada aberta. Nunca bloqueia: se o serviço não lê e o cano enche, falha.
    public func send(_ line: String) throws {
        guard service.write(Array(line.utf8) + [UInt8(ascii: "\n")]) else { throw Failure.notListening }
    }

    /// A primeira linha que o serviço escreveu, sem o `\n`, esperando no máximo `limit`.
    public func firstLine(within limit: Duration) async throws -> String {
        let spoke = service.spoke
        await withTaskGroup(of: Void.self) { group in
            group.addTask { _ = await spoke.wait() }
            group.addTask { try? await Task.sleep(for: limit) }
            await group.next()
            group.cancelAll()
        }
        try Task.checkCancellation()
        let said = service.said
        if let line = said.line { return line }
        if let status = said.status { throw Failure.ended(status: status, error: errorTail) }
        throw Failure.silent(error: errorTail)
    }

    /// Fecha a entrada e espera o fim. Passou de `grace`: SIGTERM ao grupo dele e, 2 s depois, SIGKILL. Cancelar esta chamada só
    /// deixa de esperar; o serviço para do mesmo jeito.
    public func stop(grace: Duration = ServiceProcess.grace) async {
        service.stop(grace: grace)
        _ = await waitUntilExit()
    }

    /// O código de saída, ou 128 + o sinal que o matou (`Int32.min`: a espera foi cancelada). Quando volta, `errorTail` está completo.
    public func waitUntilExit() async -> Int32 { await service.ended.wait() }

    public var pid: Int32 { service.pid }

    /// Os últimos 4 KB de stderr.
    public var errorTail: String { service.errorTail }
}

/// O processo e os canos. Os leitores e o `terminationHandler` o seguram até o processo acabar, mesmo sem dono; aí `finish` solta tudo.
private final class Service: Sendable {
    private struct Child {
        let process = Process()
        let input = Pipe(), output = Pipe(), errors = Pipe()
    }
    private struct State {
        var pid: Int32 = 0
        /// A saída até o fim da primeira linha; o resto é lido e jogado fora.
        var output = Data()
        var line: String?
        var tail = Data()
        var openStreams = 2
        var status: Int32?
        var finished = false
    }
    /// Sem `\n` até aqui não é um serviço respondendo: entrega o que veio, e quem lê recusa.
    private static let lineLimit = 64 << 10

    private let child = Mutex<Child?>(nil)
    /// O lado de escrita da entrada; `nil` depois de fechado.
    private let input = Mutex<FileHandle?>(nil)
    private let state = Mutex(State())
    /// A primeira linha chegou, ou não vem mais.
    let spoke = ProcessExitSignal()
    let ended = ProcessExitSignal()

    var pid: Int32 { state.withLock { $0.pid } }
    var said: (line: String?, status: Int32?) { state.withLock { ($0.line, $0.status) } }
    var errorTail: String { state.withLock { String(decoding: $0.tail, as: UTF8.self) } }

    func start(executable: URL, arguments: [String], environment: [String: String], currentDirectory: URL?) throws {
        let new = Child()
        new.process.executableURL = executable
        new.process.arguments = arguments
        new.process.environment = environment
        if let currentDirectory { new.process.currentDirectoryURL = currentDirectory }
        new.process.standardInput = new.input
        new.process.standardOutput = new.output
        new.process.standardError = new.errors
        let writing = new.input.fileHandleForWriting
        // Outro filho do app que herdasse este lado seguraria o serviço vivo depois de o app morrer. E um SIGPIPE derrubaria o app.
        _ = fcntl(writing.fileDescriptor, F_SETFD, FD_CLOEXEC)
        _ = fcntl(writing.fileDescriptor, F_SETNOSIGPIPE, 1)
        _ = fcntl(writing.fileDescriptor, F_SETFL, O_NONBLOCK)
        input.withLock { $0 = writing }
        child.withLock { $0 = new }
        read(new.output) { [self] in hear($0) }
        read(new.errors) { [self] data in
            state.withLock { $0.tail = Data(($0.tail + data).suffix(ManagedProcess.tailLimit)) }
        }
        new.process.terminationHandler = { [self] process in
            exited(process.terminationReason == .uncaughtSignal ? 128 + process.terminationStatus : process.terminationStatus)
        }
        do { try new.process.run() } catch {
            release()
            throw ServiceProcess.Failure.launch(error.localizedDescription)
        }
        state.withLock { $0.pid = new.process.processIdentifier }
    }

    private func read(_ pipe: Pipe, _ take: @escaping @Sendable (Data) -> Void) {
        pipe.fileHandleForReading.readabilityHandler = { [self] handle in
            let data = handle.availableData
            guard data.isEmpty else { return take(data) }
            handle.readabilityHandler = nil
            state.withLock { $0.openStreams -= 1 }
            finish(force: false)
        }
    }

    private func hear(_ data: Data) {
        let complete = state.withLock { state in
            guard state.line == nil else { return false }
            state.output += data
            let end = state.output.firstIndex(of: UInt8(ascii: "\n"))
            guard end != nil || state.output.count > Self.lineLimit else { return false }
            state.line = String(decoding: state.output[..<(end ?? state.output.endIndex)], as: UTF8.self)
            state.output = Data()
            return true
        }
        if complete { spoke.finish(0) }
    }

    private func exited(_ status: Int32) {
        state.withLock { $0.status = status }
        finish(force: false)
        // Um neto que herdou os canos não pode segurar o aviso do fim.
        DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + 1) { [weak self] in self?.finish(force: true) }
    }

    /// O fim só é dado com os canos lidos até o fim: a última linha do erro chega depois do processo sair.
    private func finish(force: Bool) {
        let status: Int32? = state.withLock { state in
            guard let status = state.status, !state.finished, force || state.openStreams == 0 else { return nil }
            state.finished = true
            return status
        }
        guard let status else { return }
        release()
        spoke.finish(0)
        ended.finish(status)
    }

    private func release() {
        closeInput()
        let old = child.withLock { child in defer { child = nil }; return child }
        old?.process.terminationHandler = nil
        old?.output.fileHandleForReading.readabilityHandler = nil
        old?.errors.fileHandleForReading.readabilityHandler = nil
    }

    func write(_ bytes: [UInt8]) -> Bool {
        input.withLock { handle in
            guard let handle else { return false }
            var rest = bytes[...]
            while !rest.isEmpty {
                let count = rest.withUnsafeBytes { Darwin.write(handle.fileDescriptor, $0.baseAddress, $0.count) }
                if count > 0 { rest = rest.dropFirst(count) } else if errno != EINTR { return false }
            }
            return true
        }
    }

    private func closeInput() {
        input.withLock { handle in
            try? handle?.close()
            handle = nil
        }
    }

    func stop(grace: Duration) {
        closeInput()
        let seconds = Double(grace.components.seconds) + Double(grace.components.attoseconds) / 1e18
        signal(SIGTERM, after: seconds)
        signal(SIGKILL, after: seconds + 2)
    }

    /// Ao grupo inteiro: o `Process` dá ao filho um grupo só dele, com o que ele mesmo iniciou.
    private func signal(_ number: Int32, after seconds: Double) {
        DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + seconds) { [weak self] in
            guard let self else { return }
            let alive = state.withLock { $0.status == nil ? $0.pid : 0 }
            if alive > 0, killpg(alive, number) != 0 { kill(alive, number) }
        }
    }
}
