import CoreServices
import Foundation

/// Um stream FSEvents para uma lista de caminhos (pastas que podem ainda não existir: o FSEvents filtra por prefixo e avisa quando
/// aparecem). Entrega os caminhos que mudaram, já agrupados pela latência do próprio FSEvents. Só leitura. Encerrar o
/// `AsyncStream` (cancelar quem consome) para o stream.
public enum FSEventsWatcher {
    public static func changes(of paths: [String], latency: TimeInterval = 0.1) -> AsyncStream<[String]> {
        AsyncStream(bufferingPolicy: .bufferingNewest(64)) { continuation in
            let box = Box(continuation: continuation)
            guard !paths.isEmpty, box.start(paths: paths, latency: latency) else {
                continuation.finish()
                return
            }
            continuation.onTermination = { _ in box.stop() }
        }
    }

    private final class Box: @unchecked Sendable { // SAFETY: `stream` só é tocado sob `lock`; `continuation` é Sendable.
        let continuation: AsyncStream<[String]>.Continuation
        private let queue = DispatchQueue(label: "racky.catalog.fsevents", qos: .utility)
        // LOCK: protege só `stream` (criar/parar o FSEventStream); nenhuma E/S sob o lock.
        private let lock = NSLock()
        private var stream: FSEventStreamRef?

        init(continuation: AsyncStream<[String]>.Continuation) { self.continuation = continuation }

        func start(paths: [String], latency: TimeInterval) -> Bool {
            lock.lock(); defer { lock.unlock() }
            // O stream segura uma referência ao `Box` (retain/release do contexto) enquanto existir.
            var context = FSEventStreamContext(
                version: 0, info: Unmanaged.passUnretained(self).toOpaque(),
                retain: { info in info.map { UnsafeRawPointer(Unmanaged<Box>.fromOpaque($0).retain().toOpaque()) } },
                release: { info in info.map { Unmanaged<Box>.fromOpaque($0).release() } }, copyDescription: nil)
            let callback: FSEventStreamCallback = { _, info, count, eventPaths, _, _ in
                guard let info else { return }
                let box = Unmanaged<Box>.fromOpaque(info).takeUnretainedValue()
                let array = Unmanaged<CFArray>.fromOpaque(eventPaths).takeUnretainedValue() as NSArray
                let changed = (0 ..< count).compactMap { array[$0] as? String }
                if !changed.isEmpty { box.continuation.yield(changed) }
            }
            let flags = FSEventStreamCreateFlags(kFSEventStreamCreateFlagFileEvents | kFSEventStreamCreateFlagUseCFTypes | kFSEventStreamCreateFlagWatchRoot)
            guard let s = FSEventStreamCreate(kCFAllocatorDefault, callback, &context, paths as CFArray,
                                              FSEventStreamEventId(kFSEventStreamEventIdSinceNow), latency, flags) else { return false }
            FSEventStreamSetDispatchQueue(s, queue)
            guard FSEventStreamStart(s) else {
                FSEventStreamInvalidate(s)
                FSEventStreamRelease(s)
                return false
            }
            stream = s
            return true
        }

        func stop() {
            lock.lock(); defer { lock.unlock() }
            guard let s = stream else { return }
            FSEventStreamStop(s)
            FSEventStreamInvalidate(s)
            FSEventStreamRelease(s)
            stream = nil
        }
    }
}
