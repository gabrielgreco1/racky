import CryptoKit
import Foundation
import Synchronization

/// Um arquivo fixado: de onde baixar e como conferir.
public struct AssetSpec: Codable, Sendable, Equatable {
    /// `https://…` ou `file:///…`.
    public var url: String
    public var sha256: String
    /// Tamanho em bytes (progresso, espaço em disco e conferência antes do hash). `nil` = desconhecido.
    public var size: Int64?

    public init(url: String, sha256: String, size: Int64? = nil) {
        self.url = url; self.sha256 = sha256; self.size = size
    }
}

public enum AssetDownloadError: Error, Equatable, LocalizedError, Sendable {
    case http(Int, String)
    case checksumMismatch(expected: String, actual: String)
    case sizeMismatch(expected: Int64, actual: Int64)
    case io(String)
    /// Nenhum byte chegou por `seconds` segundos.
    case stalled(seconds: Int)
    /// Sem internet, ou o servidor não atendeu, também depois das novas tentativas.
    case unreachable(host: String)
    /// Não cabe (conferido antes de começar), ou o disco encheu no meio.
    case noSpace(needed: Int64, available: Int64)

    public var errorDescription: String? {
        switch self {
        case .http(let status, let url): "the server answered HTTP \(status) for \(url)"
        case .checksumMismatch(let expected, let actual): "the download is corrupt (sha256 \(actual.prefix(12))…, expected \(expected.prefix(12))…)"
        case .sizeMismatch(let expected, let actual): "the download has the wrong size (\(actual) bytes, expected \(expected))"
        case .io(let detail): "the download could not be saved (\(detail))"
        case .stalled(let seconds): "the download stopped receiving data for \(seconds) s"
        case .unreachable(let host): "Racky couldn't reach \(host). Check the internet connection and try again"
        case .noSpace(let needed, let available):
            needed > 0
                ? "not enough free disk space. The download needs \(DiskSpace.text(needed)) and this Mac has \(DiskSpace.text(available)) free"
                : "the disk is full"
        }
    }
}

/// Baixa um arquivo com conferência de tamanho e sha256 e retomada (`Range`). O arquivo parcial (`<destino>.part`) sobrevive a
/// cancelamento e a queda do app; a próxima chamada continua de onde parou. Um parcial que não serve (corrompido, de outro arquivo)
/// é jogado fora e o download recomeça do zero na mesma chamada. `file://` copia em pedaços (testes e manifesto local).
public struct AssetDownloader: Sendable {
    /// Tamanho do pedaço lido ao hashear e ao copiar de `file://`.
    static let chunk = 4 << 20

    /// Sem nenhum byte por este tempo, a conexão é cortada e o download retoma do `.part` (o `timeoutInterval` do `URLSession` não pegou
    /// um download real que ficou 15 min parado em 89 MB até uma queda de conexão; medido em 12/2026).
    public var stallTimeout: Duration
    /// Espera antes de cada nova tentativa depois de uma falha de rede (queda, prazo, servidor 5xx): o download retoma do `.part`. Sem
    /// isso, uma queda no primeiro uso (500 MB) deixava os computadores em `failed`.
    public var retryDelays: [Duration]
    /// Espaço livre no volume de uma pasta. Trocado nos testes.
    public var freeSpace: @Sendable (URL) -> Int64?

    public init(
        stallTimeout: Duration = .seconds(60), retryDelays: [Duration] = [.seconds(2), .seconds(5), .seconds(10), .seconds(20)],
        freeSpace: @escaping @Sendable (URL) -> Int64? = DiskSpace.free
    ) {
        self.stallTimeout = stallTimeout
        self.retryDelays = retryDelays
        self.freeSpace = freeSpace
    }

    /// Falhas que valem uma nova tentativa (retomando do `.part`).
    static func isTransient(_ error: any Error) -> Bool {
        if let error = error as? AssetDownloadError {
            switch error {
            case .stalled: return true
            case .http(let status, _): return status >= 500 || status == 408 || status == 429
            default: return false
            }
        }
        return isNetwork(error)
    }

    private static func isNetwork(_ error: any Error) -> Bool {
        guard let error = error as? URLError else { return false }
        return [.networkConnectionLost, .timedOut, .cannotConnectToHost, .notConnectedToInternet, .dnsLookupFailed, .cannotFindHost,
                .secureConnectionFailed, .cannotLoadFromNetwork, .resourceUnavailable, .internationalRoamingOff, .callIsActive,
                .dataNotAllowed].contains(error.code)
    }

    /// Chamado com `(bytes feitos, total)`; `total == 0` se desconhecido.
    public typealias Progress = @Sendable (Int64, Int64) -> Void

    // MARK: Arquivo verificado

    /// `true` se `destination` existe e bate com o sha256 (e o tamanho, se conhecido). Guarda o resultado num sidecar
    /// `<arquivo>.verified` (tamanho + mtime + hash) para não re-hashear centenas de MB a cada abertura do app.
    public func isValid(_ destination: URL, spec: AssetSpec) -> Bool {
        let fm = FileManager.default
        guard let attributes = try? fm.attributesOfItem(atPath: destination.path), let size = (attributes[.size] as? NSNumber)?.int64Value else { return false }
        if let expected = spec.size, expected != size { return false }
        let mtime = (attributes[.modificationDate] as? Date)?.timeIntervalSince1970 ?? 0
        let marker = Self.sidecar(destination)
        let stamp = "\(spec.sha256.lowercased()) \(size) \(Int64(mtime * 1_000_000))"
        if let text = try? String(contentsOf: marker, encoding: .utf8), text.trimmingCharacters(in: .whitespacesAndNewlines) == stamp { return true }
        guard let actual = try? Self.sha256(of: destination), actual == spec.sha256.lowercased() else { return false }
        try? stamp.write(to: marker, atomically: true, encoding: .utf8)
        return true
    }

    /// Apaga o arquivo já usado e a marca de conferido.
    public func remove(_ destination: URL) {
        for file in [destination, Self.sidecar(destination)] { try? FileManager.default.removeItem(at: file) }
    }

    static func sidecar(_ destination: URL) -> URL { destination.appendingPathExtension("verified") }

    public static func sha256(of url: URL) throws -> String {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        var hasher = SHA256()
        while let data = try handle.read(upToCount: chunk), !data.isEmpty { hasher.update(data: data) }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }

    // MARK: Download

    /// Garante `destination` íntegro: se já está válido, só devolve; senão baixa (retomando o `.part`), confere e renomeia.
    @concurrent
    public func fetch(_ spec: AssetSpec, to destination: URL, progress: @escaping Progress) async throws {
        if isValid(destination, spec: spec) {
            let size = spec.size ?? Self.size(of: destination) ?? 0
            progress(size, size)
            return
        }
        guard let source = URL(string: spec.url) else { throw AssetDownloadError.io("invalid URL \(spec.url)") }
        let fm = FileManager.default
        let folder = destination.deletingLastPathComponent()
        try fm.createDirectory(at: folder, withIntermediateDirectories: true)
        let part = destination.appendingPathExtension("part")
        do {
            try await complete(part, from: source, spec: spec, folder: folder, progress: progress)
        } catch where Self.isNetwork(error) {
            throw AssetDownloadError.unreachable(host: source.host() ?? spec.url)
        } catch where DiskSpace.isFull(error) {
            throw AssetDownloadError.noSpace(needed: Self.missing(spec, part), available: freeSpace(folder) ?? 0)
        }
        try? fm.removeItem(at: destination)
        try fm.moveItem(at: part, to: destination)
        _ = isValid(destination, spec: spec)  // grava o sidecar
        let size = Self.size(of: destination) ?? 0
        progress(size, size)
    }

    /// Enche o `.part` até ele ser o arquivo inteiro e conferido.
    private func complete(_ part: URL, from source: URL, spec: AssetSpec, folder: URL, progress: Progress) async throws {
        var restarted = false
        var retries = 0
        while true {
            let resumed = (Self.size(of: part) ?? 0) > 0
            do {
                // O `.part` já tem o tamanho certo (o app saiu depois do último byte, antes de conferir e renomear): não há o que pedir ao
                // servidor. Antes ia um `Range: bytes=<tamanho>-`, voltava 416 e os 499 MB da imagem eram apagados e baixados de novo.
                if Self.missing(spec, part) > 0 || spec.size == nil {
                    if let free = freeSpace(folder), free < Self.missing(spec, part) {
                        throw AssetDownloadError.noSpace(needed: Self.missing(spec, part), available: free)
                    }
                    if source.isFileURL {
                        try await copyLocal(source, to: part, progress: progress)
                    } else {
                        try await receive(source, to: part, spec: spec, progress: progress)
                    }
                }
                do {
                    try Self.verify(part, spec: spec)
                    return
                } catch where resumed && !restarted && Self.size(of: part) == nil {
                    restarted = true  // o pedaço de antes não era deste arquivo: do zero, uma vez
                }
            } catch AssetDownloadError.http(416, _) where !restarted {
                // O servidor não aceita o intervalo (o parcial já era maior que o arquivo): recomeça do zero.
                restarted = true
                try? FileManager.default.removeItem(at: part)
            } catch where retries < retryDelays.count && Self.isTransient(error) {
                try await Task.sleep(for: retryDelays[retries])
                retries += 1
            }
        }
    }

    /// Tamanho e depois sha256. O que não serve para retomar (maior que o esperado, ou conteúdo errado) sai do disco.
    private static func verify(_ part: URL, spec: AssetSpec) throws {
        let size = size(of: part) ?? 0
        if let expected = spec.size, expected != size {
            if size > expected { try? FileManager.default.removeItem(at: part) }
            throw AssetDownloadError.sizeMismatch(expected: expected, actual: size)
        }
        let actual = try sha256(of: part)
        guard actual == spec.sha256.lowercased() else {
            try? FileManager.default.removeItem(at: part)
            throw AssetDownloadError.checksumMismatch(expected: spec.sha256.lowercased(), actual: actual)
        }
    }

    static func size(of url: URL) -> Int64? {
        (try? FileManager.default.attributesOfItem(atPath: url.path)[.size] as? NSNumber)?.int64Value
    }

    /// Quanto falta baixar (0 se o tamanho não é conhecido, ou se o parcial já passou dele).
    private static func missing(_ spec: AssetSpec, _ part: URL) -> Int64 { max(0, (spec.size ?? 0) - (size(of: part) ?? 0)) }

    private func copyLocal(_ source: URL, to part: URL, progress: Progress) async throws {
        let fm = FileManager.default
        guard let total = Self.size(of: source) else { throw AssetDownloadError.io("missing file \(source.path)") }
        let offset = Self.size(of: part) ?? 0
        let start = offset <= total ? offset : 0
        if start == 0 { fm.createFile(atPath: part.path, contents: nil) }
        let input = try FileHandle(forReadingFrom: source)
        let output = try FileHandle(forWritingTo: part)
        defer { try? input.close(); try? output.close() }
        try input.seek(toOffset: UInt64(start))
        try output.seekToEnd()
        var done = start
        progress(done, total)
        while let data = try input.read(upToCount: Self.chunk), !data.isEmpty {
            try Task.checkCancellation()
            try output.write(contentsOf: data)
            done += Int64(data.count)
            progress(done, total)
            await Task.yield()
        }
    }

    private func receive(_ source: URL, to part: URL, spec: AssetSpec, progress: Progress) async throws {
        var offset = Self.size(of: part) ?? 0
        if let expected = spec.size, offset > expected { try? FileManager.default.removeItem(at: part); offset = 0 }
        var request = URLRequest(url: source)
        request.timeoutInterval = 60
        // Um servidor que comprime (ou que marca o `.tar.gz` como comprimido) entregaria outros bytes, abertos pelo `URLSession`.
        request.setValue("identity", forHTTPHeaderField: "Accept-Encoding")
        if offset > 0 { request.setValue("bytes=\(offset)-", forHTTPHeaderField: "Range") }
        let receiver = HTTPChunkReceiver()
        let session = URLSession(configuration: .ephemeral, delegate: receiver, delegateQueue: nil)
        let task = session.dataTask(with: request)
        defer { session.invalidateAndCancel() }
        // Vigia: sem nenhum byte por `stallTimeout`, corta a conexão (o laço abaixo sai com erro e vira `.stalled`).
        let lastByte = DownloadClock()
        let stallTimeout = stallTimeout
        let watchdog = Task {
            let tick = min(Duration.seconds(1), stallTimeout / 4)
            while !Task.isCancelled {
                try? await Task.sleep(for: tick)
                if lastByte.idle > stallTimeout {
                    lastByte.markStalled()
                    task.cancel()
                    return
                }
            }
        }
        defer { watchdog.cancel() }
        task.resume()

        var output: FileHandle?
        defer { try? output?.close() }
        var done = offset
        var total = spec.size ?? 0
        do {
            try await consume(receiver.events, part: part, source: source, expected: spec.size, lastByte: lastByte, offset: &offset, done: &done,
                              total: &total, output: &output, progress: progress)
        } catch where lastByte.stalled {
            throw AssetDownloadError.stalled(seconds: Int(stallTimeout.components.seconds))
        }
        try Task.checkCancellation()
    }

    private func consume(
        _ events: AsyncThrowingStream<HTTPChunkReceiver.Event, any Error>, part: URL, source: URL, expected: Int64?, lastByte: DownloadClock,
        offset: inout Int64, done: inout Int64, total: inout Int64, output: inout FileHandle?, progress: Progress
    ) async throws {
        for try await event in events {
            lastByte.touch()
            try Task.checkCancellation()
            switch event {
            case .head(let status, let length):
                guard status == 200 || status == 206 else { throw AssetDownloadError.http(status, source.absoluteString) }
                if status == 200 { offset = 0; done = 0 }  // sem suporte a Range (ou arquivo novo): recomeça do zero
                if length > 0 { total = offset + length }
                // Outro tamanho é outra coisa (a página de login do Wi-Fi de um hotel): nem toca no que já foi baixado.
                if let expected, length > 0, total != expected { throw AssetDownloadError.sizeMismatch(expected: expected, actual: total) }
                if status == 200 { FileManager.default.createFile(atPath: part.path, contents: nil) }
                output = try FileHandle(forWritingTo: part)
                try output?.seekToEnd()
                progress(done, total)
            case .data(let data):
                try output?.write(contentsOf: data)
                done += Int64(data.count)
                if let expected, done > expected { return }  // sem tamanho anunciado e já passou: a conferência recusa e apaga
                progress(done, total)
            }
        }
    }
}

/// Quando chegou o último byte, e se o vigia cortou a conexão por falta deles.
final class DownloadClock: Sendable {
    private let state = Mutex((last: ContinuousClock.now, stalled: false))
    func touch() { state.withLock { $0.last = .now } }
    var idle: Duration { ContinuousClock.now - state.withLock { $0.last } }
    func markStalled() { state.withLock { $0.stalled = true } }
    var stalled: Bool { state.withLock { $0.stalled } }
}

/// Ponte do delegate do `URLSession` para um `AsyncThrowingStream`: o cabeçalho primeiro, depois os pedaços do corpo.
final class HTTPChunkReceiver: NSObject, URLSessionDataDelegate, @unchecked Sendable {  // SAFETY: só guarda a continuation, que é Sendable
    enum Event: Sendable {
        case head(status: Int, contentLength: Int64)
        case data(Data)
    }

    let events: AsyncThrowingStream<Event, any Error>
    private let continuation: AsyncThrowingStream<Event, any Error>.Continuation

    override init() {
        var captured: AsyncThrowingStream<Event, any Error>.Continuation?
        events = AsyncThrowingStream { captured = $0 }
        continuation = captured!  // a closure do inicializador roda de forma síncrona
        super.init()
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping @Sendable (URLSession.ResponseDisposition) -> Void) {
        if let http = response as? HTTPURLResponse {
            continuation.yield(.head(status: http.statusCode, contentLength: http.expectedContentLength))
        } else {
            continuation.yield(.head(status: 200, contentLength: response.expectedContentLength))
        }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) { continuation.yield(.data(data)) }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: (any Error)?) {
        if let error { continuation.finish(throwing: error) } else { continuation.finish() }
    }
}
