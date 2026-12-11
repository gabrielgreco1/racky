import RackyDocker
import Foundation
import Testing

@testable import RackyCore

/// Sessão de exec falsa: emite os frames dados e termina com `exit`.
private struct ScriptedSession: ComputerExecSession {
    let frames: AsyncThrowingStream<DockerStreamFrame, any Error>
    var exit = 0
    func writeInput(_ data: Data) async throws {}
    func closeInput() async {}
    func finalExitCode() async throws -> Int { exit }
    func terminateGroup(grace: Duration) async throws {}
}

/// A saída de um exec tem teto de memória no processo do app (que hospeda todas as VMs): fica o começo e o fim; o resto vai para o
/// disco enquanto chega. Um `yes` ou um `find /` não faz mais o app crescer sem limite.
struct ExecCaptureTests {
    private func scratch() throws -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("exec-capture-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    @Test func aChattyJobKeepsOnlyHeadAndTailInMemoryAndSpillsTheRestToDisk() async throws {
        let dir = try scratch()
        defer { try? FileManager.default.removeItem(at: dir) }
        let jobs = ExecJobs()
        await jobs.setLimits(head: 1000, tail: 100, spill: 5000)
        let (stream, continuation) = AsyncThrowingStream<DockerStreamFrame, any Error>.makeStream()
        let base = dir.appendingPathComponent("0001.log")
        let id = await jobs.add(ScriptedSession(frames: stream), spill: base)
        // 20.000 bytes de stdout em frames de 250, cada byte com o índice do frame; stderr pequeno.
        var whole = Data()
        for index in 0..<80 {
            let frame = Data(repeating: UInt8(index), count: 250)
            whole.append(frame)
            continuation.yield(DockerStreamFrame(kind: .stdout, data: frame))
        }
        continuation.yield(DockerStreamFrame(kind: .stderr, data: Data("oops".utf8)))
        continuation.finish()
        let outcome = await jobs.poll(id, wait: .seconds(5))
        #expect(!outcome.running && outcome.exitCode == 0)
        #expect(outcome.stdout == whole.prefix(1000), "the head is kept whole")
        #expect(outcome.stdoutTail == whole.suffix(100), "the real end of the output")
        #expect(outcome.stdoutBytes == 20_000 && outcome.stderr == Data("oops".utf8) && outcome.stderrTail == nil && outcome.stderrBytes == 4)
        // O disco recebeu o que veio depois do começo, até o teto do transbordo.
        #expect(try Data(contentsOf: BackendExec.stdoutSpill(base)) == whole.dropFirst(1000).prefix(5000))
        #expect(!FileManager.default.fileExists(atPath: BackendExec.stderrSpill(base).path))
        await jobs.forget(id)
        #expect(await jobs.count == 0)
    }

    @Test func smallOutputIsReturnedWholeAndTouchesNoFile() async throws {
        let dir = try scratch()
        defer { try? FileManager.default.removeItem(at: dir) }
        let jobs = ExecJobs()
        let (stream, continuation) = AsyncThrowingStream<DockerStreamFrame, any Error>.makeStream()
        let id = await jobs.add(ScriptedSession(frames: stream, exit: 3), spill: dir.appendingPathComponent("0002.log"))
        continuation.yield(DockerStreamFrame(kind: .stdout, data: Data("hello ".utf8)))
        continuation.yield(DockerStreamFrame(kind: .stdout, data: Data("world".utf8)))
        continuation.finish()
        let outcome = await jobs.poll(id, wait: .seconds(5))
        #expect(outcome.stdout == Data("hello world".utf8) && outcome.stdoutTail == nil && outcome.exitCode == 3)
        #expect(try FileManager.default.contentsOfDirectory(atPath: dir.path).isEmpty)
    }

    @Test func captureMemoryStaysBoundedHoweverMuchArrives() {
        var capture = ExecCapture()
        capture.headLimit = 4096
        capture.tailLimit = 1024
        let frame = Data(repeating: 0x61, count: 700)
        for _ in 0..<5000 { capture.append(frame, spill: nil) }
        #expect(capture.total == 3_500_000)
        #expect(capture.head.count == 4096 && capture.tail?.count == 1024)
    }
}
