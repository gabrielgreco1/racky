import RackyPlatform
import RackyProtocol
import Foundation
import Synchronization
import Testing

@testable import RackyCore

/// `racky` de verdade num processo filho, como um agente o chama.
struct RackyPipelineCommand: Sendable {
    var out: String, err: String, code: Int32

    static let program: URL = {
        for bundle in Bundle.allBundles where bundle.bundleURL.pathExtension == "xctest" { return bundle.bundleURL.deletingLastPathComponent().appendingPathComponent("racky") }
        return URL(fileURLWithPath: ".build/debug/racky")
    }()

    /// `inside`: um programa que roda o comando (o sandbox).
    static func run(_ arguments: [String], home: URL?, socket: String? = nil, folder: URL? = nil, inside: [String] = []) async throws -> RackyPipelineCommand {
        let process = Process(), out = Pipe(), errors = Pipe(), whole = inside + [program.path, "pipeline"] + arguments
        process.executableURL = URL(fileURLWithPath: whole[0])
        process.arguments = Array(whole.dropFirst())
        if let folder { process.currentDirectoryURL = folder }
        var environment = ["HOME": NSTemporaryDirectory(), "PATH": "/usr/bin:/bin", "RACKY_PANE_ID": "t-1", "RACKY_MCP_NO_LAUNCH": "1"]
        environment["RACKY_HOME"] = home?.path
        environment["RACKY_APP_SOCK"] = socket ?? home.map { $0.path + "/run/app.sock" }
        process.environment = environment
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = out
        process.standardError = errors
        try process.run()
        return await offPool {
            let said = out.fileHandleForReading.readDataToEndOfFile(), complaint = errors.fileHandleForReading.readDataToEndOfFile()
            while process.isRunning { usleep(1_000) }  // `waitUntilExit` fora da thread que o abriu às vezes não volta
            return RackyPipelineCommand(out: String(decoding: said, as: UTF8.self), err: String(decoding: complaint, as: UTF8.self), code: process.terminationStatus)
        }
    }
}

/// Um serviço de pé visto de fora: `service.json` e a trava, com um servidor de mentira na porta.
private final class StandingService {
    let house: PipelineHouse
    let service: FakePipelineService
    private var lock: Int32 = -1

    init(_ house: PipelineHouse, held: Bool = true, _ answer: @escaping @Sendable (FakePipelineService.Request) -> FakePipelineService.Answer) async throws {
        self.house = house
        service = try await FakePipelineService(answer)
        try house.write(#"{"pid": \#(getpid()), "port": \#(service.port), "agent_token": "agent-token", "version": "0.4.0"}"#, to: "pipelines/service.json")
        try house.write("", to: "pipelines/service.lock")
        if held {
            lock = open(house.home.path + "/pipelines/service.lock", O_RDWR | O_CLOEXEC)
            #expect(flock(lock, LOCK_EX | LOCK_NB) == 0)
        }
    }

    deinit { service.stop(); if lock >= 0 { close(lock) } }
}

private let answered = FakePipelineService.Answer.whole(#"{"out": "2 rows\n", "err": "late\n", "code": 2}"#)

@Suite(.serialized, .tags(.integration), .timeLimit(.minutes(2))) struct PipelineCommandTests {
    @Test func everythingTypedArrivesAndTheAnswerComesBackWhole() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let standing = try await StandingService(house) { _ in answered }
        let folder = house.root.appendingPathComponent("hotel prices")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let typed = ["test", "--help", "--json", "-h", "--", "--until", "a \"b\" ü", ""]
        let command = try await RackyPipelineCommand.run(typed, home: house.home, folder: folder)
        #expect(command.out == "2 rows\n" && command.err == "late\n" && command.code == 2)
        let request = try #require(standing.service.requests.first)
        #expect(request.method == "POST" && request.path == "/api/cli" && request.headers["authorization"] == "Bearer agent-token")
        #expect(request.headers["host"] == "127.0.0.1:\(standing.service.port)" && request.headers["content-type"] == "application/json")
        let asked = try JSONDecoder().decode(DocValue.self, from: Data(request.body.utf8))
        #expect(asked == .object(["args": .list(typed.map(DocValue.text)), "cwd": .text(folder.path.replacingOccurrences(of: "/tmp/", with: "/private/tmp/")), "terminal": .text("t-1")]))
    }

    @Test func aRefusalIsASentence() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let standing = try await StandingService(house) { _ in .whole(status: 403, #"{"error": {"text": "Only you can do this, in Racky."}}"#) }
        let command = try await RackyPipelineCommand.run(["run"], home: house.home)
        #expect(command.out.isEmpty && command.err == "Only you can do this, in Racky.\n" && command.code == 1 && standing.service.requests.count == 1)
    }

    /// O serviço morreu sem apagar o arquivo, e outro programa pegou a porta.
    @Test func theKeyIsNeverSentToAPortNobodyHolds() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let standing = try await StandingService(house, held: false) { _ in answered }
        let command = try await RackyPipelineCommand.run(["show"], home: house.home)
        #expect(standing.service.requests.isEmpty)
        #expect(command.err == "Racky is not running. Open Racky, then run this again.\n" && command.code == 1)
    }

    /// Reenviar poderia rodar duas vezes.
    @Test func aServiceThatFallsInTheMiddleIsNotAskedTwice() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let standing = try await StandingService(house) { _ in .cut }
        let command = try await RackyPipelineCommand.run(["run"], home: house.home)
        #expect(command.err.contains("lost the connection") && command.code == 1 && standing.service.requests.count == 1)
    }

    @Test func anAgentInASandboxIsToldWhatToAllow() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let sandbox = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"], sentence = "This agent's sandbox blocks Racky. Allow local network access for this session.\n"
        let off = try await RackyPipelineCommand.run(["show"], home: house.home, inside: sandbox)
        #expect(off.err == "Racky is not running. Open Racky, then run this again.\n" || off.err == sentence)
        let hub = AppSockHub(socketPath: house.home.path + "/run/app.sock", providers: [])
        try await hub.start()
        #expect(try await RackyPipelineCommand.run(["show"], home: house.home, inside: sandbox).err == sentence, "the app is there and the sandbox is in the way")
        let standing = try await StandingService(house) { _ in answered }
        #expect(try await RackyPipelineCommand.run(["show"], home: house.home, inside: sandbox).err == sentence)
        #expect(standing.service.requests.isEmpty)
        await hub.stop()
    }

    @Test func anOlderRackyAsksToBeReopened() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let hub = AppSockHub(socketPath: house.home.path + "/run/app.sock", providers: [])
        try await hub.start()
        #expect(try await RackyPipelineCommand.run(["show"], home: house.home).err == "This Racky is too old for pipelines. Quit Racky and open it again, then run this again.\n")
        await hub.stop()
    }

    @Test(.enabled(if: ExampleService.python != nil)) func theCommandTurnsTheServiceOnAndSaysWhatIsHappening() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try house.plays(["refuse Racky cannot write in /x: Permission denied."])
        var setup = try house.setup()
        let python = try #require(setup.python), hold = Mutex(false)
        setup.python = { step in
            if hold.withLock({ $0 }) {
                step(.downloading(done: 40, total: 100))
                try await Task.sleep(for: .seconds(600))
            }
            return try await python(step)
        }
        let server = PipelineServer(setup), hub = AppSockHub(
            socketPath: house.home.path + "/run/app.sock", providers: [PipelineServiceProvider(server: server, home: house.home, patience: .seconds(2))])
        try await hub.start()
        await server.attach([])
        let refused = try await RackyPipelineCommand.run(["show"], home: house.home)
        #expect(refused.err == "Racky cannot write in /x: Permission denied.\n" && refused.code == 1)
        hold.withLock { $0 = true }
        let waiting = try await RackyPipelineCommand.run(["show"], home: house.home)
        #expect(waiting.err == "Racky is still getting pipelines ready (40%). Run this again.\n" && waiting.code == 4)
        await server.stop()
        await hub.stop()
    }
}
