import RackyPlatform
import RackyStore
import Foundation

/// Mantém o índice SQLite do catálogo em dia (06 §4.1; TA-401; docs/design/library.md §2.8). A varredura roda no
/// `BlockingIOBridge` (AR-404) e é incremental: reaproveita as linhas cujo carimbo de árvore não mudou. O watch é um stream
/// FSEvents só nas pastas de skill e agente da tabela (nunca `~/.claude` e `~/.codex` inteiros), com debounce de 1 s e uma
/// varredura por rajada de eventos. Abrir a Library não varre: lê o índice; mudar os projetos abertos agenda uma varredura em
/// segundo plano. Não escreve em nenhuma pasta nativa.
public actor CatalogService {
    private let store: RackyStore
    private var roots: CatalogRoots
    private let debounce: Duration
    private let clock: @Sendable () -> Date
    private var watchTask: Task<Void, Never>?
    private var watchedPaths: [String] = []
    private var pendingRefresh: Task<Void, Never>?
    private var continuation: AsyncStream<CatalogDiff>.Continuation?
    private var watching = false

    public private(set) var lastScan: CatalogScan?
    /// Varreduras feitas (para os testes provarem "uma por evento" e "nenhuma ao abrir").
    public private(set) var scanCount = 0

    public init(store: RackyStore, roots: CatalogRoots = .current(), debounce: Duration = .seconds(1),
                clock: @escaping @Sendable () -> Date = { Date() }) {
        self.store = store; self.roots = roots; self.debounce = debounce; self.clock = clock
    }

    /// Varredura sem tocar no banco (dry-run do catálogo): relatório do que seria indexado.
    public static func dryRun(roots: CatalogRoots) async -> CatalogScan {
        await BlockingIOBridge.run { CatalogScanner.scan(roots) }
    }

    @discardableResult
    public func refresh() async throws -> CatalogDiff {
        let current = roots, now = clock()
        // Linhas anteriores: da última varredura, ou do índice salvo (a primeira varredura do lançamento também é incremental).
        let previous: [CatalogRow]
        if let lastScan { previous = lastScan.items } else { previous = (try? await store.catalogItems()) ?? [] }
        let scan = await BlockingIOBridge.run { CatalogScanner.scan(current, now: now, previous: previous) }
        scanCount += 1
        lastScan = scan
        let diff = try await store.reconcileCatalog(scan.items, at: now)
        if watching { rewatch(scan) }
        return diff
    }

    /// Troca os repositórios abertos e varre na hora. Sem mudança, não faz nada.
    public func setProjectRoots(_ urls: [URL]) async throws {
        guard urls != roots.projectRoots || lastScan == nil else { return }
        roots.projectRoots = urls
        try await refresh()
    }

    /// Como `setProjectRoots`, mas sem esperar: com o watch ligado a varredura entra na fila e o resultado chega pelo stream de
    /// mudanças; sem watch (headless, testes) varre na hora. Devolve se os projetos mudaram.
    @discardableResult
    public func updateProjectRoots(_ urls: [URL]) async -> Bool {
        guard urls != roots.projectRoots else {
            // Sem watch e sem nenhuma varredura ainda (headless): a primeira leitura varre. Com watch, a inicial já está em curso.
            if lastScan == nil, !watching { _ = try? await refresh() }
            return false
        }
        roots.projectRoots = urls
        if watching { scheduleRefresh(after: .zero) } else { _ = try? await refresh() }
        return true
    }

    public func items(includeMissing: Bool = false) async throws -> [CatalogRow] {
        try await store.catalogItems(includeMissing: includeMissing)
    }

    // MARK: Watch

    /// Diffs não vazios produzidos pelo watch e pelas varreduras agendadas (não o da varredura inicial). Um único consumidor por vez.
    public func startWatching() async throws -> AsyncStream<CatalogDiff> {
        stopWatching()
        let (stream, cont) = AsyncStream.makeStream(of: CatalogDiff.self, bufferingPolicy: .bufferingNewest(16))
        continuation = cont
        watching = true
        try await refresh()
        return stream
    }

    public func stopWatching() {
        watching = false
        watchTask?.cancel(); watchTask = nil
        watchedPaths = []
        pendingRefresh?.cancel(); pendingRefresh = nil
        continuation?.finish(); continuation = nil
    }

    /// Caminhos observados agora (pastas da tabela e, para symlinks que saem delas, a pasta real da cópia).
    public var observedPaths: [String] { watchedPaths }

    static func targets(_ scan: CatalogScan, roots: CatalogRoots) -> [String] {
        var paths = roots.watchedPaths.map(canonical)
        let bases = paths.map { $0 + "/" }
        for item in scan.items where item.kind == "skill" || item.kind == "agent" {
            guard let real = item.realPath.map(canonical), !bases.contains(where: { real.hasPrefix($0) }) else { continue }
            paths.append(real)
        }
        return Array(NSOrderedSet(array: paths)) as? [String] ?? paths
    }

    /// Caminho como o FSEvents o reporta: o ancestral que existe passa por `realpath` (`/var` vira `/private/var`) e o resto, que
    /// ainda não existe, é anexado como está.
    static func canonical(_ path: String) -> String {
        var existing = URL(fileURLWithPath: path).standardizedFileURL
        var rest: [String] = []
        while !FileManager.default.fileExists(atPath: existing.path), existing.path != "/" {
            rest.insert(existing.lastPathComponent, at: 0)
            existing = existing.deletingLastPathComponent()
        }
        guard let resolved = realpath(existing.path, nil) else { return path }
        defer { free(resolved) }
        var out = String(cString: resolved)
        for component in rest { out += (out.hasSuffix("/") ? "" : "/") + component }
        return out
    }

    private func rewatch(_ scan: CatalogScan) {
        let wanted = Self.targets(scan, roots: roots)
        guard wanted != watchedPaths else { return }
        watchedPaths = wanted
        watchTask?.cancel()
        let stream = FSEventsWatcher.changes(of: wanted)
        let prefixes = wanted
        watchTask = Task { [weak self] in
            for await changed in stream {
                // O FSEvents pode avisar de pastas-mãe (criação de uma pasta da tabela): só conta o que está dentro ou acima dela.
                let relevant = changed.contains { path in prefixes.contains { path == $0 || path.hasPrefix($0 + "/") || $0.hasPrefix(path + "/") } }
                if relevant { await self?.markDirty() }
            }
        }
    }

    private func markDirty() {
        guard watching, pendingRefresh == nil else { return }
        scheduleRefresh(after: debounce)
    }

    private func scheduleRefresh(after wait: Duration) {
        guard pendingRefresh == nil else { return }
        pendingRefresh = Task { [weak self] in
            if wait > .zero { try? await Task.sleep(for: wait) }
            guard !Task.isCancelled else { return }
            await self?.runScheduledRefresh()
        }
    }

    private func runScheduledRefresh() async {
        pendingRefresh = nil
        guard watching else { return }
        if let diff = try? await refresh(), !diff.isEmpty { continuation?.yield(diff) }
    }
}
