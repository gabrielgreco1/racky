import RackyPlatform
import Foundation
import Synchronization
import Testing

@testable import RackyCore

/// Os estados na ordem em que uma tela os veria.
private actor Seen {
    private(set) var states: [PipelineServer.State] = []
    func watch(_ server: PipelineServer) async {
        let stream = await server.states()
        Task { for await state in stream { states.append(state) } }
    }
}

@Suite(.serialized, .tags(.integration), .timeLimit(.minutes(2)), .enabled(if: ExampleService.python != nil, "needs Python 3.11 or newer"))
struct PipelineServerTests {
    @Test func nothingRunsUntilSomeoneNeedsItAndNothingIsLeftBehind() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try house.plays([])
        try house.write(#"{"place": "aws", "state": "ready"}"#, to: "pipelines/orders/deployment.json")
        let server = PipelineServer(try house.setup()), seen = Seen()
        await seen.watch(server)
        await server.attach([])
        #expect(house.keys.isEmpty, "a pipeline in the cloud does not need this Mac")

        let place = try await server.endpoint()
        #expect(house.keys == [place.key] && place.key.wholeMatch(of: /[A-Za-z0-9_-]{43}/) != nil)
        #expect(try await server.endpoint() == place, "the second screen uses the same service")
        await server.stop()
        #expect(throws: (any Error).self) { try Self.connect(place.port) }
        await #expect(throws: PipelineProblem(.stopped, text: "Racky is closing. Open it again to use pipelines.")) { try await server.endpoint() }
        await server.retry()
        #expect(house.keys.count == 1, "nothing turns it on again while Racky closes")
        try await eventually("off") { await seen.states.last == .off }
        #expect(await seen.states.contains(.on))
    }

    @Test(arguments: ["deployment.json", "deployment.copy.json"])
    func aPipelineOfThisMacTurnsItOnWithTheApp(file: String) async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try house.plays([])
        try house.write(#"{"place": "mac", "state": "ready"}"#, to: "pipelines/orders/\(file)")
        let server = PipelineServer(try house.setup())
        await server.attach([])
        try await eventually("it starts by itself") { house.keys.count == 1 }
        await server.stop()
    }

    /// Uma tela aberta antes de o app abrir os dados espera, e depois recebe a resposta.
    @Test func aScreenThatAsksTooEarlyWaits() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try house.plays([])
        let server = PipelineServer(try house.setup())
        let early = Task { try await server.endpoint() }
        try await eventually("it is asked") { await server.progress == nil }
        #expect(house.keys.isEmpty)
        await server.attach([])
        #expect(try await early.value.port > 0)
        await server.stop()
    }

    @Test func aServiceThatFallsComesBackWithAnotherKey() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try house.plays(["serve 0.5", "die ImportError: half an update"])
        let server = PipelineServer(try house.setup())
        await server.attach([])
        let first = try await server.endpoint()
        try await eventually("it is back") { house.keys.count == 3 }
        try await eventually("with a new address") { (try? await server.endpoint()).map { $0.key == house.keys[2] } == true }
        #expect(Set(house.keys).count == 3 && first.key == house.keys[0])
        await server.stop()
    }

    @Test func afterFiveFallsItStopsAndSaysWhyUntilSomeoneTriesAgain() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try house.plays(["serve 0.1"] + Array(repeating: "die ImportError: no module named racky", count: 4))
        let server = PipelineServer(try house.setup())
        await server.attach([])
        await server.ensure()
        let sentence = "Pipelines stopped working. ImportError: no module named racky"
        try await eventually("it gives up") { house.keys.count == 5 }
        for _ in 0..<3 {
            await #expect(throws: PipelineProblem(.stopped, text: sentence)) { try await server.client.home() }
        }
        #expect(house.keys.count == 5, "a screen that asks again does not start it over")
        await server.retry()
        #expect(try await server.endpoint().key == house.keys[5])
        await server.stop()
    }

    @Test func fallsThatAreFarApartDoNotAddUp() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try house.plays(Array(repeating: "die x", count: 7))
        var setup = try house.setup()
        setup.steady = .zero
        let server = PipelineServer(setup)
        await server.attach([])
        #expect(try await server.endpoint().key == house.keys[7])
        await server.stop()
    }

    /// Outro Racky com a mesma casa, disco cheio: insistir não resolve, e a pessoa precisa ler.
    @Test func aServiceThatRefusesToStartIsNotTriedAgain() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try house.plays(["refuse Another Racky is using these pipelines. Close it, then try again."])
        let server = PipelineServer(try house.setup())
        await server.attach([])
        await #expect(throws: PipelineProblem(.stopped, text: "Another Racky is using these pipelines. Close it, then try again.")) { try await server.endpoint() }
        #expect(house.keys.count == 1)
        await server.stop()
    }

    /// O disco enche com o serviço de pé: cinco quedas diriam `OSError: [Errno 28]`, e só a pessoa resolve.
    @Test func aFullDiskSaysWhatToDo() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try house.plays(["die OSError: [Errno 28] No space left on device: '/x/service.json'"])
        let server = PipelineServer(try house.setup())
        await server.attach([])
        await #expect(throws: PipelineProblem(.stopped, text: "This Mac has no free disk space left, so pipelines could not start. Free up some space and try again.")) {
            try await server.endpoint()
        }
        #expect(house.keys.count == 1, "it does not insist")
        await server.retry()
        #expect(try await server.endpoint().key == house.keys[1])
        await server.stop()
    }

    @Test func aServiceThatSaysNothingIsStoppedAndStartedAgain() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try house.plays(["mute"])
        var setup = try house.setup()
        setup.patience = .seconds(3)
        let server = PipelineServer(setup)
        await server.attach([])
        #expect(try await server.endpoint().key == house.keys[1])
        await server.stop()
    }

    @Test func theScreenSeesTheDownloadAndWhyItFailed() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        try house.plays([])
        var setup = try house.setup()
        let ready = Mutex(false), python = try #require(setup.python), go = AsyncStream<Void>.makeStream()
        setup.python = { step in
            guard ready.withLock({ $0 }) else { throw PinnedPython.Failure.download(.unreachable(host: "github.com")) }
            step(.downloading(done: 25, total: 100))
            for await _ in go.stream { break }
            step(.preparing)
            return try await python(step)
        }
        let server = PipelineServer(setup), seen = Seen()
        await seen.watch(server)
        await server.attach([])
        let offline = "Racky couldn't reach github.com to get Python. Check the internet connection and try again."
        await #expect(throws: PipelineProblem(.stopped, text: offline)) { try await server.endpoint() }
        #expect(PipelineServer.log(in: house.home) == nil, "there is no log to open yet")
        ready.withLock { $0 = true }
        await server.retry()
        try await eventually("progress") { await seen.states.contains(.preparing(progress: 0.25)) }
        go.continuation.yield()
        _ = try await server.endpoint()
        await server.stop()
    }

    /// O app não abriu os dados: ninguém fica esperando para sempre.
    @Test func withoutTheDataOfTheAppItSaysSo() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let server = PipelineServer(try house.setup())
        let early = Task { try await server.endpoint() }
        try await eventually("asked") { await server.progress == nil }
        await server.refuse("Racky could not open its data.")
        await #expect(throws: PipelineProblem(.stopped, text: "Racky could not open its data.")) { try await early.value }
        await server.stop()
    }

    @Test func whatTheServiceIsBornWith() {
        let app = ["RACKY_CONTROL_DEV": "1", "RACKY_CONTROL_PROGRAMS": "/fake", "STRIPE_KEY": "x"], login = ["PATH": "/opt/homebrew/bin:/usr/bin", "LANG": "pt_BR.UTF-8", "AWS_SECRET_ACCESS_KEY": "x"]
        let home = URL(fileURLWithPath: "/Users/ana")
        let made = PipelineEnvironment.make(app: app, login: login, userHome: home, contained: false, helper: "/Racky.app/racky", git: nil)
        #expect(made["PATH"] == "/opt/homebrew/bin:/usr/bin:/usr/local/bin:/Users/ana/.local/bin:/Users/ana/google-cloud-sdk/bin")
        #expect(Set(made.keys) == ["HOME", "USER", "LANG", "TMPDIR", "BROWSER", "PATH", "RACKY_HELPER", "RACKY_CONTROL_DEV", "RACKY_CONTROL_PROGRAMS"], "nothing else of the shell, and no git means no variable")
        let plain = PipelineEnvironment.make(app: ["RACKY_CONTROL_PROGRAMS": "/fake"], login: login, userHome: home, contained: true, helper: nil, git: URL(fileURLWithPath: "/usr/local/bin/git"))
        #expect(plain["RACKY_CONTROL_PROGRAMS"] == nil && plain["PATH"] == login["PATH"] && plain["RACKY_GIT"] == "/usr/local/bin/git")
        #expect(made["BROWSER"] == "/usr/bin/open" && plain["BROWSER"] == "/Users/ana/bin/open", "a pretend home never opens the browser of who is testing")
    }

    private static func connect(_ port: Int) throws {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        defer { close(fd) }
        var address = sockaddr_in()
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = UInt16(port).bigEndian
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
        let linked = withUnsafePointer(to: &address) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        if linked != 0 { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
    }
}
