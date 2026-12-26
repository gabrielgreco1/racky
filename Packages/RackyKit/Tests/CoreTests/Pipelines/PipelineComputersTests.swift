import RackyDocker
import Foundation
import Synchronization
import Testing

@testable import RackyCore

/// Um computador que é um processo deste Mac: roda o mesmo programa, na mesma pasta.
private actor LocalComputer: ComputerBackend {
    let folder: URL
    private var process: Process?
    private var log: URL { folder.appendingPathComponent("said-\(ObjectIdentifier(self).hashValue)") }

    init(folder: URL) { self.folder = folder }

    var alive: Bool { process?.isRunning == true }

    func execStart(_ request: BackendExec) async throws -> String {
        let new = Process()
        new.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        new.arguments = (request.argv ?? []).map { $0 == "/work" ? folder.path : $0 }
        new.currentDirectoryURL = folder
        new.environment = ["PATH": "/usr/bin:/bin"].merging(request.env) { $1 }
        FileManager.default.createFile(atPath: log.path, contents: nil)
        let out = try FileHandle(forWritingTo: log)
        new.standardInput = FileHandle.nullDevice
        new.standardOutput = out
        try new.run()
        process = new
        return "job"
    }

    func execPoll(jobID: String, wait: Duration) async throws -> BackendExecOutcome {
        let end = ContinuousClock.now + wait
        while alive, ContinuousClock.now < end, !Task.isCancelled { try? await Task.sleep(for: .milliseconds(5)) }
        let running = alive
        return BackendExecOutcome(running: running, exitCode: running ? nil : Int(process?.terminationStatus ?? 0), stdout: (try? Data(contentsOf: log)) ?? Data())
    }

    func off() async {
        if let pid = process?.processIdentifier, alive { kill(pid, SIGKILL) }
        while alive { try? await Task.sleep(for: .milliseconds(5)) }
    }

    private struct NotHere: Error {}
    func runtime(_ operation: String, _ args: JSON, timeout: TimeInterval) async throws -> JSON { throw NotHere() }
    func execRun(_ request: BackendExec, timeout: Duration) async throws -> BackendExecOutcome { throw NotHere() }
    func execCancel(jobID: String) async throws -> BackendExecOutcome { throw NotHere() }
    func ingest(_ payload: JSON) async throws -> String { throw NotHere() }
    func switchProxy(to proxy: String, country: String?) async throws -> Int { throw NotHere() }
    func proxyInfo() async throws -> JSON { throw NotHere() }
    func usage() async throws -> JSON { throw NotHere() }
    func render(_ payload: JSON) async throws -> JSON { throw NotHere() }
    func vncEndpoint() async throws -> URL { throw NotHere() }
}

private actor LocalComputers: ComputerProvisioning {
    var specs: [ComputerSpec] = []
    var on: [LocalComputer] = []
    var off = 0
    var trouble: (any Error)?
    var left: [LiveComputer] = []
    var adopted: [String] = []

    func fail(_ error: any Error) { trouble = error }
    func leave(_ live: [LiveComputer]) { left = live }
    func went() { off += 1 }
    var alive: Bool { get async { for one in on where await one.alive { return true }; return false } }

    func provision(_ spec: ComputerSpec) async throws -> ProvisionedHandle {
        specs.append(spec)
        if let trouble { throw trouble }
        let computer = LocalComputer(folder: spec.run.work)
        on.append(computer)
        return ProvisionedHandle(backend: computer) { await computer.off(); await self.went() }
    }

    func liveComputers() async -> [LiveComputer]? { left }
    func adopt(_ live: LiveComputer, spec: ComputerSpec) async throws -> AdoptedComputer {
        AdoptedComputer(handle: ProvisionedHandle(backend: LocalComputer(folder: spec.run.root)) { await self.gone(live.name) })
    }
    private func gone(_ name: String) { adopted.append(name) }
}

@Suite(.timeLimit(.minutes(2))) struct PipelineComputersTests {
    private final class Box<Value: Sendable>: Sendable {
        private let kept: Mutex<Value>
        init(_ value: Value) { kept = Mutex(value) }
        var value: Value { get { kept.withLock { $0 } } set { kept.withLock { $0 = newValue } } }
    }

    private final class Rig: Sendable {
        let home: URL
        let computers = LocalComputers()
        let scheduler: ComputerScheduler
        let part: PipelineComputers
        let told = Box<[BridgePush]>([])
        let looks = Box<[PipelineComputerLook]>([])

        init(memory: Double = 7.7, limits: PipelineComputers.Limits? = nil) async throws {
            home = FileManager.default.temporaryDirectory.appendingPathComponent("rk-computers-\(UUID().uuidString.prefix(8).lowercased())", isDirectory: true)
            let home = home
            scheduler = ComputerScheduler(
                hub: ComputerHub(), provisioning: computers, capacity: { VMCapacity(memTotalBytes: Int64(memory * Double(1 << 30)), cpuCount: 8) },
                runDirectory: { home.appendingPathComponent("runs/\($0)/\($1)", isDirectory: true) }, fixedEstimates: true)
            var quick = PipelineComputers.Limits()
            quick.pause = .milliseconds(20)
            let scheduler = scheduler, told = told, looks = looks
            part = PipelineComputers(
                home: home, limits: limits ?? quick, scheduler: { scheduler }, agents: { looks.value }, push: { told.value.append($0) })
        }

        func room(_ name: String = "a") throws -> URL {
            let work = home.appendingPathComponent("pipelines/tmp/browser-hotels/\(name)/work", isDirectory: true)
            try FileManager.default.createDirectory(at: work, withIntermediateDirectories: true)
            return work
        }

        func start(_ script: String, folder: URL? = nil, hosts: [String] = ["portal.example:8443", "*.Hotels.example"], seconds: Double = 60, secret: [String: String]? = nil) async throws -> BridgeAnswer? {
            let folder = try folder ?? room()
            return await part.answer(.computersStart(.init(pipeline: "hotels", folder: folder.path, argv: ["sh", "-c", script, "/work"], hosts: hosts, seconds: seconds, secretEnv: secret)), port: 1)
        }

        func run(_ script: String, seconds: Double = 60, secret: [String: String]? = nil) async throws -> String {
            guard case .done(.object(let value))? = try await start(script, seconds: seconds, secret: secret), case .text(let id)? = value["run"] else {
                throw PipelineMac.Refusal("it did not start")
            }
            return id
        }

        func poll(_ id: String, after: Int = 0) async -> (state: String, out: String, code: Int?) {
            guard case .done(.object(let value))? = await part.answer(.computersPoll(run: id, after: after), port: 1), case .text(let state)? = value["state"],
                  case .text(let out)? = value["out"] else { return ("?", "", nil) }
            if case .whole(let code)? = value["code"] { return (state, out, code) }
            return (state, out, nil)
        }

        /// Como o serviço lê: soma o que veio e para no fim.
        func whole(_ id: String) async throws -> (state: String, out: String, code: Int?) {
            var said = "", last = ("starting", "", nil as Int?)
            while ["starting", "running"].contains(last.0) {
                last = await poll(id, after: said.utf8.count)
                said += last.1
                try await Task.sleep(for: .milliseconds(10))
            }
            return (last.0, said, last.2)
        }

        func remove() { try? FileManager.default.removeItem(at: home) }
    }

    @Test func aProgramRunsInTheFolderOfTheStep() async throws {
        let rig = try await Rig()
        defer { rig.remove() }
        try Data("the job\n".utf8).write(to: rig.room().appendingPathComponent("job"))
        let id = try await rig.run(#"cat job; echo "to the error side" >&2; printf %s "$KEY" > answer; exit 3"#, secret: ["KEY": "s3cr3t"])
        let end = try await rig.whole(id)
        #expect(end.state == "failed" && end.code == 3 && end.out == "the job\nto the error side\n")
        #expect(try String(contentsOf: rig.room().appendingPathComponent("answer"), encoding: .utf8) == "s3cr3t")
        #expect(await rig.computers.off == 1)
        #expect(await rig.part.count == 0)
        let spec = try #require(await rig.computers.specs.first)
        #expect(spec.allowHosts == ["portal.example", "*.hotels.example"] && spec.onThisMac && spec.proxy == "direct")
        #expect(spec.parent == "pipeline:hotels" && spec.run.root.deletingLastPathComponent().lastPathComponent == "browser-hotels", "o que divide memória é o pipeline")
        #expect(await rig.part.answer(.computersStop(run: id), port: 1) == .done())
        #expect(await rig.poll("run-nobody").state == "gone")
    }

    @Test func stopAnswersWhenNothingRunsAnyMore() async throws {
        let rig = try await Rig()
        defer { rig.remove() }
        let id = try await rig.run("sleep 100")
        try await eventually("running") { await rig.poll(id).state == "running" }
        #expect(await rig.computers.alive)
        #expect(await rig.part.answer(.computersStop(run: id), port: 1) == .done())
        #expect(await rig.computers.alive == false)
        #expect(await rig.computers.off == 1)
        #expect(await rig.poll(id).state == "gone")
    }

    @Test func itEndsAloneWhenNobodyAsksAndWhenItsTimeIsOver() async throws {
        var limits = PipelineComputers.Limits()
        limits.pause = .milliseconds(20)
        limits.silence = .milliseconds(200)
        let rig = try await Rig(limits: limits)
        defer { rig.remove() }
        _ = try await rig.run("sleep 100")
        try await eventually("turned off without anybody") { await rig.computers.off == 1 }

        let other = try await Rig()
        defer { other.remove() }
        let id = try await other.run("sleep 100", seconds: 0.2)
        #expect(try await other.whole(id).state == "gone")
        #expect(await other.computers.alive == false)
    }

    @Test func closingRackyTurnsEverythingOff() async throws {
        let rig = try await Rig()
        defer { rig.remove() }
        _ = try await rig.run("sleep 100")
        _ = try await rig.run("sleep 100")
        await rig.part.close()
        #expect(await rig.computers.alive == false)
        #expect(await rig.part.count == 0)
        #expect(try await rig.start("true") == .failed("Racky is closing."))
    }

    @Test func aComputerThatDoesNotFitIsRefusedUntilOneEnds() async throws {
        let rig = try await Rig(memory: 3.5)  // cabe um
        defer { rig.remove() }
        let id = try await rig.run("sleep 100")
        let full = BridgeAnswer.failed("This Mac has no memory left for another computer. It starts when one of the others ends.")
        #expect(try await rig.start("true") == full)
        _ = await rig.part.answer(.computersStop(run: id), port: 1)
        #expect(try await rig.whole(rig.run("true")).state == "done")
    }

    @Test func onlyTheFolderOfAStepIsOpened() async throws {
        let rig = try await Rig()
        defer { rig.remove() }
        let outside = rig.home.appendingPathComponent("mine/work", isDirectory: true)
        try FileManager.default.createDirectory(at: outside, withIntermediateDirectories: true)
        let link = try rig.room("b").deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("c")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: outside.deletingLastPathComponent())
        for folder in [outside, link.appendingPathComponent("work"), try rig.room("b").deletingLastPathComponent(), rig.home.appendingPathComponent("pipelines/tmp")] {
            #expect(try await rig.start("true", folder: folder) == .failed("Racky could not open the folder of this step."))
        }
        #expect(await rig.computers.specs.isEmpty)
    }

    @Test func aStepWithoutAddressesReachesNothing() {
        #expect(PipelineComputers.names([]) == ["nothing.invalid"])
    }

    @Test func whyAComputerDidNotStartIsSaid() async throws {
        let rig = try await Rig()
        defer { rig.remove() }
        await rig.computers.fail(ComputerSetupError.dockerNotRunning)
        let end = try await rig.whole(rig.run("true"))
        #expect(end.state == "failed" && end.code == nil && end.out == "Docker isn't running. Open Docker, then try again.")
        #expect(await rig.part.count == 0)
    }

    @Test func whatAnOldAppLeftIsTurnedOff() async throws {
        let rig = try await Rig()
        defer { rig.remove() }
        await rig.computers.leave([
            LiveComputer(computerID: UUID().uuidString, name: "old", containerID: "1", running: true, batch: ComputerScheduler.guestBatch),
            LiveComputer(computerID: UUID().uuidString, name: "of-an-agent", containerID: "2", running: true, batch: "listings"),
        ])
        await rig.scheduler.removeLeftGuests()
        #expect(await rig.computers.adopted == ["old"])
    }

    @Test func theListShowsAgentsAndPipelines() async throws {
        let rig = try await Rig()
        defer { rig.remove() }
        let mine = ComputersDoc.Item(id: "scout", title: "scout", text: "Codex, opening hotels.example", where: "This Mac", state: .init(text: "Working", tone: .ai), picture: "1")
        rig.looks.value = [.init(item: mine, picture: Data([0xFF, 0xD8, 0xFF, 1]))]
        #expect(await rig.part.current() == [.computers([mine])])
        let id = try await rig.run("sleep 100")
        try await eventually("the new one is told") {
            rig.told.value.last == .computers([
                mine, .init(id: id, title: "hotels", text: "Pipeline, opening portal.example:8443", where: "This Mac", state: .init(text: "Working", tone: .ai)),
            ])
        }
        await rig.part.changed()
        let before = rig.told.value.count
        await rig.part.changed()
        try await Task.sleep(for: .milliseconds(600))
        #expect(rig.told.value.count == before, "nada mudou, nada se conta")

        guard case .done(.object(let value))? = await rig.part.answer(.computersPicture(id: "scout"), port: 1), case .text(let name)? = value["file"] else { Issue.record("no picture"); return }
        let file = rig.home.appendingPathComponent("pipelines/tmp").appendingPathComponent(name)
        #expect(try Data(contentsOf: file) == Data([0xFF, 0xD8, 0xFF, 1]) && name.wholeMatch(of: /[A-Za-z0-9][A-Za-z0-9._-]{0,99}/) != nil)
        #expect(await rig.part.answer(.computersPicture(id: id), port: 1) == .failed("This computer has no picture yet."))
        await rig.part.close()
        #expect(await rig.part.answer(.computersList, port: 1) == .computers([mine]))
    }

    /// O app muda a lista a cada foto de um computador: sem o serviço ouvindo, ninguém a monta.
    @Test func withoutTheServiceNobodyListsThem() async throws {
        let asked = Box(0), part = PipelineComputers(home: URL(fileURLWithPath: "/nowhere"), scheduler: { nil }, agents: { asked.value += 1; return [] }, push: { _ in })
        await part.changed()
        try await Task.sleep(for: .milliseconds(100))
        #expect(asked.value == 0)
        _ = await part.current()
        #expect(asked.value == 1)
        await part.changed()
        try await eventually("a change is looked at") { asked.value == 2 }
        await part.rest()
        await part.changed()
        try await Task.sleep(for: .milliseconds(400))
        #expect(asked.value == 2)
    }

    // MARK: A saída

    @Test func theOutputComesInPiecesAndALostPieceComesAgain() {
        var out = RunOutput(), all = "", outcome = BackendExecOutcome(running: true)
        let text = "Zoë 🏨 €\n"
        for byte in 1 ... text.utf8.count {  // um byte por vez: letra nenhuma chega partida
            outcome.stdout = Data(text.utf8.prefix(byte))
            let (piece, _) = out.read(outcome, after: all.utf8.count, atMost: 3 * 4)
            #expect(out.read(outcome, after: all.utf8.count, atMost: 12).text == piece, "a resposta se perdeu: vem igual")
            all += piece
        }
        #expect(all == text)
        outcome.running = false
        #expect(out.read(outcome, after: all.utf8.count, atMost: 12) == ("", true))
    }

    @Test func aHugeOutputKeepsItsStartAndItsEnd() {
        var out = RunOutput(), all = "", outcome = BackendExecOutcome(exitCode: 0, stdout: Data("start".utf8))
        outcome.stdoutTotal = 1_000_000
        outcome.stdoutTail = Data("the last words".utf8)
        var done = false
        while !done {
            let (piece, last) = out.read(outcome, after: all.utf8.count, atMost: 4)
            all += piece
            done = last
        }
        #expect(all == "startthe last words")
        #expect(out.read(outcome, after: all.utf8.count, atMost: 4).text.isEmpty)
    }
}
