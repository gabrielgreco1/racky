import Foundation
import Testing

@testable import RackyCore

/// A varredura de conversas e a leitura do transcript são trabalho síncrono pesado (centenas de arquivos, até 16 MB). Os invólucros
/// `async` têm de sair do ator de quem chama: este alvo compila com `NonisolatedNonsendingByDefault`, e sem `@concurrent` eles
/// rodavam no MainActor (a janela travava ao abrir Conversations).
///
/// O teste usa um FIFO no lugar de um transcript: abrir para leitura bloqueia a thread até alguém abrir para escrita. Com a leitura
/// fora do MainActor, o próprio teste (no MainActor) segue rodando e libera o FIFO. Com a leitura no MainActor ele não roda mais;
/// um vigia libera o FIFO depois de um prazo, e o teste falha em vez de travar.
@MainActor
@Suite("Conversations fora do MainActor", .serialized)
struct ConversationHistoryConcurrencyTests {
    /// Marca compartilhada entre o MainActor e o vigia.
    final class Flag: @unchecked Sendable {
        private let lock = NSLock()
        private var value = false
        var isSet: Bool { lock.withLock { value } }
        func set() { lock.withLock { value = true } }
    }

    struct Fixture {
        let root: URL
        let history: ConversationHistory
        let fifo: URL

        init() throws {
            root = FileManager.default.temporaryDirectory.appendingPathComponent("ab-conv-main-\(UUID().uuidString.lowercased())", isDirectory: true)
            history = ConversationHistory(
                claudeProjects: root.appendingPathComponent("claude", isDirectory: true), codexSessions: root.appendingPathComponent("codex", isDirectory: true))
            let dir = history.claudeProjects.appendingPathComponent("-Users-me-project", isDirectory: true)
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            fifo = dir.appendingPathComponent("11111111-1111-1111-1111-111111111111.jsonl")
            guard mkfifo(fifo.path, 0o600) == 0 else { throw CocoaError(.fileWriteUnknown) }
        }

        func remove() { try? FileManager.default.removeItem(at: root) }

        /// Abre o FIFO para escrita (isso solta o leitor), escreve uma linha e fecha. Sem leitor esperando, não faz nada (`O_NONBLOCK`);
        /// um leitor que fechou antes da escrita não derruba o processo (`F_SETNOSIGPIPE`).
        static func feed(_ path: String) {
            let fd = open(path, O_WRONLY | O_NONBLOCK)
            guard fd >= 0 else { return }
            _ = fcntl(fd, F_SETNOSIGPIPE, 1)
            let line = Array(#"{"type":"user","cwd":"/Users/me/project","message":{"role":"user","content":"Hello"}}"#.utf8) + [0x0A]
            _ = line.withUnsafeBytes { write(fd, $0.baseAddress, $0.count) }
            close(fd)
        }
    }

    /// Roda `work` (que bloqueia no FIFO) a partir do MainActor e diz se o MainActor seguiu livre enquanto ele esperava.
    private func mainActorStaysFree<T: Sendable>(_ fixture: Fixture, _ work: @escaping @MainActor () async -> T) async throws -> (free: Bool, result: T) {
        let mainRan = Flag(), rescued = Flag()
        let path = fixture.fifo.path
        // Vigia: o leitor fica parado no FIFO até o MainActor passar do ponto abaixo. Se o leitor está preso no MainActor, ele nunca
        // passa: depois do prazo o vigia solta o leitor para o teste falhar e não travar. O prazo só decide quando desistir de um
        // MainActor preso; não mede nada. Com 5 s, um MainActor livre mas ocupado pelos testes de UI em paralelo (o mesmo processo)
        // perdia o prazo e o teste falhava sem o leitor ter tocado no MainActor.
        // (O leitor abre o FIFO duas vezes em sequência nos casos da varredura: o vigia alimenta até o trabalho acabar.)
        let finished = Flag()
        let watchdog = Thread {
            let deadline = Date().addingTimeInterval(60)
            while !mainRan.isSet, Date() < deadline { Thread.sleep(forTimeInterval: 0.02) }
            if !mainRan.isSet { rescued.set() }
            while !finished.isSet { Fixture.feed(path); Thread.sleep(forTimeInterval: 0.02) }
        }
        let task = Task { @MainActor in await work() }
        watchdog.start()
        try await Task.sleep(for: .milliseconds(150))  // o leitor já está parado no FIFO
        mainRan.set()
        let result = await task.value
        finished.set()
        return (!rescued.isSet, result)
    }

    @Test func scanAsyncNeverRunsOnTheCallersMainActor() async throws {
        let fixture = try Fixture()
        defer { fixture.remove() }
        let history = fixture.history
        let outcome = try await mainActorStaysFree(fixture) { await history.scanAsync(cwds: nil) }
        #expect(outcome.free, "scanAsync blocked the MainActor while reading transcripts")
        #expect(outcome.result.conversations.map(\.title) == ["Hello"])
    }

    @Test func transcriptAsyncNeverRunsOnTheCallersMainActor() async throws {
        let fixture = try Fixture()
        defer { fixture.remove() }
        let history = fixture.history
        let summary = ConversationSummary(
            nativeID: "11111111-1111-1111-1111-111111111111", provider: .claude, title: "Hello", cwd: "/Users/me/project", branch: nil, messageCount: 1,
            updatedAt: Date(), path: fixture.fifo.path, sizeBytes: 0, contextTokens: nil)
        let outcome = try await mainActorStaysFree(fixture) { await history.transcriptAsync(of: summary) }
        #expect(outcome.free, "transcriptAsync blocked the MainActor while reading the transcript")
        #expect(outcome.result.map(\.text) == ["Hello"])
    }
}
