import Foundation
import Synchronization
import Testing

@testable import RackyCore

/// Guarda o que um fluxo contou, na ordem.
private actor Heard {
    private(set) var events: [PipelineStream.Event] = []
    private var reading: Task<Void, Never>?

    func listen(to stream: PipelineStream) {
        let events = stream.events
        reading = Task { for await event in events { self.add(event) } }
    }
    func stop() { reading?.cancel() }
    private func add(_ event: PipelineStream.Event) { events.append(event) }

    var links: [PipelineStream.Link] { events.compactMap { if case .link(let link) = $0 { link } else { nil } } }
    var topics: [PipelineTopic] { events.compactMap { if case .document(let topic, _) = $0 { topic } else { nil } } }
    var isDown: Bool { if case .down? = links.last { true } else { false } }
}

/// O fluxo ao vivo contra um serviço de mentira que cai, fica mudo e volta com outra chave.
@Suite(.timeLimit(.minutes(1))) struct PipelineStreamTests {
    private static func home(_ rev: Int, _ text: String = "1 cloud computer running") -> String {
        #"{"topic": "home", "doc": {"rev": \#(rev), "status": {"text": "\#(text)"}, "here": 0, "needs": [], "pipelines": [], "agents": []}}"#
    }
    private static let quick: [Duration] = [.milliseconds(20), .milliseconds(40)]

    private func stream(_ service: FakePipelineService, silence: Duration = .seconds(35)) -> PipelineStream {
        let port = service.port
        return PipelineStream(client: PipelineClient { PipelineEndpoint(port: port, key: "k") }, retries: Self.quick, silence: silence)
    }

    @Test func eachLineBecomesWhatItSays() async throws {
        let service = try await FakePipelineService { _ in
            .lines([
                Self.home(1), #"{"ping": 1766570000}"#, "this is not JSON", #"{"topic": "moon", "doc": {}}"#, #"{"topic": "agent/x", "doc": "not an object"}"#, #"{"topic": "pipeline/x/steps", "gone": true}"#,
                #"{"topic": "pulse/x", "pulse": {"source": "shopify", "at": "12:04:31", "text": "Order", "count": "3 events today", "tone": "good"}}"#,
                Self.home(1), Self.home(2, "caf\\u00e9\\u2028same line"),
            ])
        }
        defer { service.stop() }
        let stream = stream(service), heard = Heard()
        await heard.listen(to: stream)
        await stream.watch([.home, .agent("x"), .pipeline("x", view: "steps"), .pulse("x")])
        try await eventually("the last line arrives") { await heard.topics.count == 2 }
        let events = await heard.events
        #expect(events.prefix(2) == [.link(.opening), .link(.open)])
        #expect(events.count == 6, "a broken line is skipped and the same document is not told twice: \(events)")
        #expect(events[3] == .gone(.pipeline("x", view: "steps")))
        guard case .pulse("x", let pulse) = events[4], case .document(.home, .home(let home)) = events[5] else { Issue.record("\(events)"); return }
        #expect(pulse.source == "shopify" && pulse.count == "3 events today" && pulse.tone == .good)
        #expect(home.rev == 2 && home.status == "café\u{2028}same line", "a line ends only where the service ends it")
        #expect(await stream.documents == [.home: .home(home)])
        #expect(service.requests.map(\.path) == ["/api/stream?topic=home&topic=agent%2Fx&topic=pipeline%2Fx%2Fsteps&topic=pulse%2Fx"])
    }

    /// Um documento que não abre diz por quê, com o botão que veio, e os outros seguem.
    @Test func aTopicThatDoesNotOpenSaysWhy() async throws {
        let service = try await FakePipelineService { _ in
            .lines([#"{"topic": "panel/x/steps/a/data", "error": {"text": "The database did not answer.", "action": {"id": "run", "label": "Run now"}}}"#, Self.home(1)])
        }
        defer { service.stop() }
        let stream = stream(service), heard = Heard(), panel = PipelineTopic.panel("x", view: "steps", node: "a", tab: "data")
        await heard.listen(to: stream)
        await stream.watch([.home, panel])
        try await eventually("the home arrives") { await heard.topics.count == 1 }
        #expect(await heard.events.contains(.refused(panel, PipelineProblem(.refused(status: 0), text: "The database did not answer.", action: DocAction(id: "run", label: "Run now")))))
    }

    /// O serviço cai: o último desenho fica, a tela sabe por quê, e a volta acha a porta e a chave novas sem ninguém clicar.
    @Test func itComesBackWithTheLastPictureStillThere() async throws {
        let first = try await FakePipelineService { _ in .lines([Self.home(7)]) }
        let place = Mutex(PipelineEndpoint(port: first.port, key: "old"))
        let stream = PipelineStream(client: PipelineClient { place.withLock { $0 } }, retries: Self.quick), heard = Heard()
        await heard.listen(to: stream)
        await stream.watch([.home])
        try await eventually("the first document") { await heard.topics.count == 1 }
        first.stop()
        try await eventually("it says it is down") { await heard.isDown }
        #expect(await heard.links.last == .down(PipelineProblem(.stopped)))
        guard case .home(let kept)? = await stream.documents[.home] else { Issue.record("the picture is gone"); return }
        #expect(kept.rev == 7)

        let second = try await FakePipelineService { _ in .lines([Self.home(7), Self.home(8)]) }
        defer { second.stop() }
        place.withLock { $0 = PipelineEndpoint(port: second.port, key: "new") }
        try await eventually("the new document") { await heard.topics.count == 2 }
        #expect(second.requests.first?.headers["authorization"] == "Bearer new")
        #expect(await heard.links == [.opening, .open, .down(PipelineProblem(.stopped)), .open], "while it tries, the screen does not blink")
        guard case .home(let fresh)? = await stream.documents[.home] else { Issue.record("no picture"); return }
        #expect(fresh.rev == 8, "what did not change was not told again")
    }

    @Test func theWaitsGrowTo15Seconds() { #expect(PipelineStream.retries == [1, 2, 4, 8, 15].map(Duration.seconds)) }

    @Test func aServiceThatGoesQuietIsLeftAndTriedAgain() async throws {
        let service = try await FakePipelineService { _ in .lines([Self.home(1)]) }
        defer { service.stop() }
        let stream = stream(service, silence: .seconds(1)), heard = Heard()
        await heard.listen(to: stream)
        await stream.watch([.home])
        try await eventually("it calls again") { service.requests.count >= 2 }
        #expect(await heard.links.contains(.down(PipelineProblem(.slow))))
    }

    /// Enquanto chega `ping`, nada caiu, mesmo que nenhum documento mude.
    @Test func aPingKeepsItOpen() async throws {
        let silence = Duration.seconds(3), clock = ContinuousClock()
        for _ in 0..<6 {
            let service = try await FakePipelineService { _ in .lines([Self.home(1)]) }
            defer { service.stop() }
            let stream = stream(service, silence: silence), heard = Heard()
            await heard.listen(to: stream)
            await stream.watch([.home])
            try await eventually("it opens") { await heard.topics.count == 1 }
            let start = clock.now
            var last = start, gap = Duration.zero
            while last - start < silence * 1.5 {
                service.send(#"{"ping": 1}"#)
                try await Task.sleep(for: .milliseconds(100))
                gap = max(gap, clock.now - last)
                last = clock.now
            }
            // A máquina parou entre dois `ping`, ou parou só para quem escuta: aí cair estaria certo, e esta volta não diz nada.
            // Se o `ping` não segurasse a ligação, nenhuma volta ficaria aberta: cada uma dura mais que o silêncio.
            guard gap < silence / 2, service.requests.count == 1, await stream.link == .open else { continue }
            return
        }
        Issue.record("no turn stayed open: a ping does not keep it open, or this machine never ran for 5 seconds in a row")
    }

    @Test func aRefusalIsToldInTheWordsOfTheService() async throws {
        let service = try await FakePipelineService { _ in .whole(status: 503, #"{"error": {"text": "Too many Racky pages are open. Close one and reload."}}"#) }
        defer { service.stop() }
        let stream = stream(service), heard = Heard()
        await heard.listen(to: stream)
        await stream.watch([.home])
        try await eventually("it says no") { await heard.isDown }
        #expect(await heard.links.last == .down(PipelineProblem(.refused(status: 503), text: "Too many Racky pages are open. Close one and reload.")))
    }

    /// Trocar de aba: a ligação antiga fecha, o documento que continua na tela fica, o outro é esquecido.
    @Test func changingTopicsClosesTheOldConnection() async throws {
        let agent = #"{"topic": "agent/x", "doc": {"rev": 3, "state": {"text": "Watching", "tone": "neutral"}}}"#
        let service = try await FakePipelineService { request in .lines(request.path.contains("agent") ? [Self.home(1), agent] : [Self.home(1)]) }
        defer { service.stop() }
        let stream = stream(service), heard = Heard()
        await heard.listen(to: stream)
        await stream.watch([.home, .agent("x")])
        try await eventually("both documents") { await heard.topics.count == 2 }
        await stream.watch([.home])
        #expect(await Set(stream.documents.keys) == [.home])
        try await eventually("the second connection") { service.requests.count == 2 && service.listening == 1 }
        await stream.watch([.home])
        #expect(service.requests.count == 2, "the same topics do not open it again")
        service.send(Self.home(2))
        try await eventually("news on the new connection") { await heard.topics == [.home, .agent("x"), .home] }

        await stream.watch([])
        #expect(await stream.link == .idle)
        try await eventually("nobody is looking, nobody is connected") { service.listening == 0 }
        let before = service.requests.count
        try await Task.sleep(for: .milliseconds(200))
        #expect(service.requests.count == before, "and nothing tries again")
    }

    @Test func aScreenThatGoesAwayTakesItsConnectionWithIt() async throws {
        let service = try await FakePipelineService { _ in .lines([Self.home(1)]) }
        defer { service.stop() }
        // Quem lia parou de ler.
        let read = stream(service), heard = Heard()
        await heard.listen(to: read)
        await read.watch([.home])
        try await eventually("it opens") { service.listening == 1 }
        await heard.stop()
        try await eventually("it closes with the reader") { service.listening == 0 }
        #expect(await read.link == .idle)
        // Ninguém mais guarda o fluxo.
        var dropped: PipelineStream? = stream(service)
        await dropped?.watch([.home])
        try await eventually("it opens again") { service.listening == 1 }
        dropped = nil
        try await eventually("it closes with its owner") { service.listening == 0 }
    }

    @Test func tryAgainDoesNotWaitItsTurn() async throws {
        let place = Mutex<PipelineEndpoint?>(nil)
        let stream = PipelineStream(client: PipelineClient { try place.withLock { try $0 ?? { throw PipelineProblem(.stopped, text: "Pipelines did not start.") }() } }, retries: [.seconds(3600)])
        let heard = Heard()
        await heard.listen(to: stream)
        await stream.watch([.home])
        try await eventually("it could not start") { await heard.isDown }
        #expect(await heard.links.last == .down(PipelineProblem(.stopped, text: "Pipelines did not start.")))
        let service = try await FakePipelineService { _ in .lines([Self.home(1)]) }
        defer { service.stop() }
        place.withLock { $0 = PipelineEndpoint(port: service.port, key: "k") }
        await stream.retry()
        try await eventually("it opens at once") { await heard.topics.count == 1 }
        await stream.retry()
        #expect(service.requests.count == 1, "with everything open there is nothing to try")
    }
}

/// O cliente e o fluxo contra o serviço de verdade (`runtime/pipelines/racky/control/server.py`), com os documentos de exemplo no lugar dos
/// pipelines: `python3 -m fixtures.serve`.
@Suite(.serialized, .tags(.integration), .timeLimit(.minutes(2)), .enabled(if: ExampleService.python != nil, "needs Python 3.11 or newer"))
struct PipelineExampleServiceTests {
    @Test func theStreamAndTheRequestsTellTheSameStory() async throws {
        let service = try await ExampleService.start()
        defer { service.stop() }
        let client = service.client, stream = PipelineStream(client: client), heard = Heard()
        let steps = PipelineTopic.pipeline("hotel-prices", view: "steps")
        await heard.listen(to: stream)
        await stream.watch([.home, steps, .agent("hotel-prices"), .pipeline("nobody", view: "steps")])
        try await eventually("the three documents") { await Set(heard.topics) == [.home, steps, .agent("hotel-prices")] }
        #expect(await heard.events.contains(.gone(.pipeline("nobody", view: "steps"))))
        #expect(await stream.documents[.home] == .home(try await client.home()))
        #expect(await stream.documents[steps] == .pipeline(try await client.pipeline("hotel-prices", view: "steps")))
        #expect(await stream.documents[.agent("hotel-prices")] == .agent(try await client.agent("hotel-prices")))

        // A pessoa aprova o conserto: o que muda chega sozinho nas três telas.
        let panel = try await client.panel("hotel-prices", view: "steps", node: "hotels", tab: "fix")
        let approve = try #require(panel.actions.first { $0.id == "fix.approve" })
        _ = try await client.act(approve, on: .pipeline("hotel-prices"))
        try await eventually("the pipeline is healthy") {
            guard case .pipeline(let doc)? = await stream.documents[steps], case .home(let home)? = await stream.documents[.home] else { return false }
            return doc.badge?.text == "Healthy" && !home.needs.contains { $0.pipeline == "hotel-prices" }
        }
    }

    @Test func everyRequestOfTheAppIsAnswered() async throws {
        let service = try await ExampleService.start()
        defer { service.stop() }
        let client = service.client
        #expect(try await client.newPipeline().places.count == 4)
        #expect(try await client.build("customer-360").frames.isEmpty == false)
        #expect(try await client.add("customer-360", kind: "step", after: "clean", words: "price drop & more").title == "Add a step")
        #expect(try await client.connections().clouds.count == 3)
        #expect(try await client.library().items.isEmpty == false)
        #expect(try await client.pipeline("hotel-prices", view: "where").places?.count == 4)
        #expect(String(decoding: try await client.logo("shopify"), as: UTF8.self).contains("<svg"))
        #expect(String(decoding: try await client.logo("@hotel-prices/hotels_example"), as: UTF8.self).contains("<svg"))
        #expect(try await client.create(NewPipeline(ask: "Every order in one table", place: "mac")) == "new-pipeline")
        #expect(try await client.act("sign_in", args: ["provider": .text("slack")], on: .connections).open == .signIn("si-1"))
        #expect(try await client.signIn("si-1").state == .app)
        _ = try await client.act("sign_in.next", on: .signIn("si-1"), values: ["client_id": .text("a"), "client_secret": .text("b")])
        #expect(try await client.signIn("si-1").state == .browser)

        await #expect(throws: PipelineProblem(.refused(status: 502), text: "The cloud did not answer. Try again in a minute.")) {
            _ = try await client.act("pause", args: ["fail": .flag(true)], on: .pipeline("hotel-prices"))
        }
        await #expect(throws: PipelineProblem(.refused(status: 404), text: "There is nothing here.")) { _ = try await client.agent("../../cli") }
        let stranger = PipelineClient { [port = service.port] in PipelineEndpoint(port: port, key: "wrong") }
        await #expect(throws: PipelineProblem(.refused(status: 401), text: "Open this page from Racky.")) { _ = try await stranger.home() }
    }

    /// O endereço que o app abre no navegador troca o código por uma sessão, uma vez só.
    @Test func thePageOpensOnce() async throws {
        let service = try await ExampleService.start()
        defer { service.stop() }
        let page = try await service.client.page("hotel-prices/where")
        #expect(page.host() == "localhost" && page.port == service.port && page.path() == "/hotel-prices/where")
        let fragment = try #require(page.fragment())
        let code = String(try #require(fragment.split(separator: "=").last))
        #expect(page.query() == nil && code.count > 30, "the code never reaches a server log")
        var open = URLRequest(url: try #require(URL(string: "http://127.0.0.1:\(service.port)/api/session")))
        open.httpMethod = "POST"
        open.setValue("application/json", forHTTPHeaderField: "Content-Type")
        open.httpBody = try JSONEncoder().encode(["code": code])
        for status in [200, 401] {
            let (_, answer) = try await URLSession(configuration: .ephemeral).data(for: open)
            #expect((answer as? HTTPURLResponse)?.statusCode == status)
        }
    }

    @Test func itSurvivesTheServiceBeingStoppedAndStartedAgain() async throws {
        let first = try await ExampleService.start()
        let place = Mutex(PipelineEndpoint(port: first.port, key: first.key))
        let stream = PipelineStream(client: PipelineClient { place.withLock { $0 } }, retries: [.milliseconds(100)]), heard = Heard()
        await heard.listen(to: stream)
        await stream.watch([.pipeline("customer-360", view: "steps"), .pulse("customer-360")])
        try await eventually("the picture") { await heard.topics.count == 1 }
        first.stop()
        try await eventually("it is down") { await heard.isDown }
        #expect(await stream.documents.count == 1)
        let second = try await ExampleService.start(live: true)
        defer { second.stop() }
        place.withLock { $0 = PipelineEndpoint(port: second.port, key: second.key) }
        try await eventually("it is back, and events run again") {
            await heard.events.contains { if case .pulse("customer-360", let pulse) = $0 { pulse.source == "shopify" } else { false } }
        }
        #expect(await heard.topics.count == 1, "the same picture is not drawn again")
    }
}

/// `python3 -m fixtures.serve` numa porta livre, encerrado no fim do teste.
final class ExampleService: Sendable {
    let port: Int
    let key: String
    private let process: Mutex<Process>

    static let python: String? = ["/opt/homebrew/bin/python3", "/opt/homebrew/bin/python3.12", "/usr/local/bin/python3", "/Library/Frameworks/Python.framework/Versions/Current/bin/python3", "/usr/bin/python3"].first {
        guard FileManager.default.isExecutableFile(atPath: $0) else { return false }
        let ask = Process()
        ask.executableURL = URL(fileURLWithPath: $0)
        ask.arguments = ["-I", "-c", "import sys; sys.exit(sys.version_info < (3, 11))"]
        ask.standardError = FileHandle.nullDevice
        guard (try? ask.run()) != nil else { return false }
        ask.waitUntilExit()
        return ask.terminationStatus == 0
    }

    var client: PipelineClient { PipelineClient { [port, key] in PipelineEndpoint(port: port, key: key) } }

    private init(port: Int, key: String, process: sending Process) { self.port = port; self.key = key; self.process = Mutex(process) }

    private static func python(_ arguments: [String], out: Pipe) throws -> Process {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: try #require(python))
        process.arguments = ["-B", "-u"] + arguments
        process.currentDirectoryURL = PipelineExamples.runtime
        process.environment = ["PATH": "/usr/bin:/bin", "HOME": NSTemporaryDirectory(), "PYTHONDONTWRITEBYTECODE": "1"]
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = out
        process.standardError = FileHandle.nullDevice
        return process
    }

    /// Um programa curto com o código do serviço à mão: o que ele escreveu.
    static func run(_ program: String, input: Data) async throws -> Data {
        let out = Pipe(), asked = Pipe(), errors = Pipe(), process = try python(["-c", program], out: out)
        process.standardInput = asked
        process.standardError = errors
        try process.run()
        try asked.fileHandleForWriting.write(contentsOf: input)
        try asked.fileHandleForWriting.close()
        let said = try out.fileHandleForReading.readToEnd() ?? Data(), complaint = try errors.fileHandleForReading.readToEnd() ?? Data()
        process.waitUntilExit()
        #expect(process.terminationStatus == 0, "\(String(decoding: complaint, as: UTF8.self))")
        return said
    }

    static func start(live: Bool = false) async throws -> ExampleService {
        let out = Pipe(), process = try python(["-m", "fixtures.serve"] + (live ? ["--live"] : []), out: out)
        try process.run()
        // Duas linhas: o endereço e a chave do app.
        var said = ""
        while said.split(separator: "\n", omittingEmptySubsequences: false).count < 3 {
            let data = out.fileHandleForReading.availableData
            if data.isEmpty { break }
            said += String(decoding: data, as: UTF8.self)
        }
        let port = said.firstMatch(of: /localhost:(\d+)/).flatMap { Int($0.1) }, key = said.firstMatch(of: /app key for tests: (\S+)/).map { String($0.1) }
        guard let port, let key else {
            process.terminate()
            throw Late(what: "fixtures.serve did not say its address: \(said)")
        }
        return ExampleService(port: port, key: key, process: process)
    }

    /// Sem `waitUntilExit`: fora da thread que abriu o processo ele às vezes não vê o fim, e o teste fica parado para sempre.
    func stop() {
        process.withLock { process in
            guard process.isRunning else { return }
            process.terminate()
            let late = ContinuousClock.now + .seconds(5)
            while process.isRunning {
                if ContinuousClock.now > late { kill(process.processIdentifier, SIGKILL) }
                usleep(5_000)
            }
        }
    }
}
