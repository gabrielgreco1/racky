import RackyPlatform
import RackyStore
import Foundation
import Testing

@testable import RackyCore

@Suite(.timeLimit(.minutes(2))) struct PipelineVaultTests {
    private let name = "pipeline:stripe"

    @Test func onlyAClickOnUnlockMayOpenTheKeychain() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let kept = try await house.vault()
        let vault = PipelineVault(kept)
        #expect(await vault.answer(.vaultGet(name: name), port: 1) == .noSecret(.missing), "nothing to read, nothing to unlock")
        #expect(await vault.answer(.vaultPut(name: name, value: "rk_1", label: "Stripe"), port: 1) == .vault(.locked))
        #expect(await vault.answer(.vaultDelete(name: name), port: 1) == .vault(.ok))
        #expect(await house.keychain.loadCount == 0, "a run at 3 in the morning never opens a dialog")

        #expect(await vault.answer(.vaultUnlock, port: 1) == .vault(.ok))
        #expect(await vault.answer(.vaultPut(name: name, value: "rk_1", label: "Stripe"), port: 1) == .vault(.ok))
        #expect(await vault.answer(.vaultPut(name: name, value: "rk_2", label: "Stripe, live"), port: 1) == .vault(.ok))
        #expect(await vault.answer(.vaultGet(name: name), port: 1) == .secret("rk_2"))
        let row = try #require(try await kept.list().first)
        #expect(row.delivery == "sidecarOnly" && row.note == "Stripe, live", "it never reaches a terminal by itself")
        #expect(await vault.answer(.vaultDelete(name: name), port: 1) == .vault(.ok))
        #expect(await vault.answer(.vaultGet(name: name), port: 1) == .noSecret(.missing))
        #expect(await house.keychain.loadCount == 1)
    }

    /// O Racky abriu de novo e a pessoa abriu Pipelines: o que ela já tinha guardado volta a servir sem outro clique.
    @Test func openingPipelinesIsEnoughToReadWhatIsKept() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let kept = try await house.vault()
        try await kept.create(NewSecret(name: name, value: "rk", delivery: .sidecarOnly))
        let again = VaultKeyring(backend: house.keychain), store = try await RackyStore.open(paths: StorePaths(root: house.root.appendingPathComponent("store")))
        let vault = PipelineVault(SecretVault(store: store, keyring: again))
        #expect(await vault.answer(.vaultGet(name: name), port: 1) == .noSecret(.locked))
        await vault.personIsHere()
        #expect(await vault.answer(.vaultGet(name: name), port: 1) == .secret("rk"))
    }

    /// Só olhar a tela não pode custar uma pergunta do macOS a quem nunca guardou um login de pipeline.
    @Test func openingPipelinesAsksNothingOfWhoKeepsNothing() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let kept = try await house.vault()
        await PipelineVault(kept).personIsHere()
        #expect(await house.keychain.loadCount == 0)
    }

    /// O cofre guarda outras coisas da pessoa, que não são dos pipelines.
    @Test func theServiceReachesOnlyItsOwnSecrets() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let kept = try await house.vault()
        try await kept.create(NewSecret(name: "github", value: "ghp"))
        let vault = PipelineVault(kept)
        #expect(await vault.answer(.vaultGet(name: "github"), port: 1) == .noSecret(.missing))
        #expect(await vault.answer(.vaultPut(name: "github", value: "x", label: "x"), port: 1) == .unknown)
        _ = await vault.answer(.vaultDelete(name: "github"), port: 1)
        #expect(try await kept.list().map(\.name) == ["github"])
    }

    @Test func aNoToTheKeychainIsNotALostSecret() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        struct Denied: MasterKeyBackend {
            func loadMasterKey() async throws -> Data? { throw VaultError.keychain(status: -128) }
            func storeMasterKey(_ key: Data) async throws {}
        }
        let kept = try await house.vault()
        try await kept.create(NewSecret(name: name, value: "rk", delivery: .sidecarOnly))
        let store = try await RackyStore.open(paths: StorePaths(root: house.root.appendingPathComponent("store")))
        let vault = PipelineVault(SecretVault(store: store, keyring: VaultKeyring(backend: Denied())))
        #expect(await vault.answer(.vaultGet(name: name), port: 1) == .noSecret(.locked))
        #expect(await vault.answer(.vaultUnlock, port: 1) == .vault(.denied))
        #expect(await vault.answer(.vaultGet(name: name), port: 1) == .noSecret(.denied))
        #expect(await vault.answer(.vaultPut(name: name, value: "x", label: "x"), port: 1) == .vault(.denied))
    }
}

@Suite(.timeLimit(.minutes(2))) struct PipelineMacTests {
    @Test(arguments: [
        ("https://hotels.example/a?b=1", true), ("http://localhost:4100/hotel-prices/steps#code=x", true), ("http://127.0.0.1:4100/", true), ("http://[::1]:4100/", true),
        ("http://localhost:4101/", false), ("http://localhost/", false), ("http://hotels.example/", false), ("https://ana:pw@hotels.example/", false), ("http://shop.localhost:4100/", false),
        ("file:///Applications/Racky.app", false), ("x-apple.systempreferences:", false), ("javascript:alert(1)", false),
    ])
    func onlySitesAndOurOwnPageOpen(address: String, opens: Bool) throws {
        #expect(PipelineMac.mayOpen(try #require(URL(string: address)), port: 4100, development: false) == opens)
    }

    @Test func onlyFilesOfAPipelineOpen() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let window = NotedMac(), mac = mac(house, window), folder = house.root.appendingPathComponent("work/hotel-prices")
        try FileManager.default.createDirectory(at: folder.appendingPathComponent("steps"), withIntermediateDirectories: true)
        for file in ["work/hotel-prices/steps/clean.py", "work/hotel-prices-old.py", "secret"] { try Data().write(to: house.root.appendingPathComponent(file)) }
        try FileManager.default.createSymbolicLink(at: folder.appendingPathComponent("out"), withDestinationURL: house.root.appendingPathComponent("secret"))
        try house.write(#"{"folder": "\#(folder.path)"}"#, to: "pipelines/hotel-prices/link.json")
        let no = BridgeAnswer.failed("Racky only opens files of your pipelines.")
        #expect(await mac.answer(.openFile(path: folder.path + "/steps/clean.py", line: 3), port: 1) == .done())
        for path in ["/work/x", folder.path, folder.path + "/../hotel-prices-old.py", folder.path + "/out", folder.path + "/gone.py", "steps/clean.py"] {
            #expect(await mac.answer(.openFile(path: path, line: nil), port: 1) == no, "\(path)")
        }
        #expect(await window.files == [folder.path + "/steps/clean.py:3"])
    }

    @Test func theCloudLoginRunsTheProgramItselfWithNothingAroundIt() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let window = NotedMac(), mac = mac(house, window), programs = house.root.appendingPathComponent("programs")
        try FileManager.default.createDirectory(at: programs, withIntermediateDirectories: true)
        try Data("#!/bin/sh\n".utf8).write(to: programs.appendingPathComponent("aws"))
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: programs.path + "/aws")
        let args = ["sso", "login", "--profile", "a b; rm -rf ~ $(id)"]
        #expect(await mac.answer(.terminalOpen(title: "Sign in to AWS", program: .aws, args: args), port: 1) == .done())
        #expect(await window.terminals == [["Sign in to AWS", programs.path + "/aws"] + args])
        #expect(await mac.answer(.terminalOpen(title: "x", program: .az, args: []), port: 1) == .failed("The Azure tool is not on this Mac. Install it, then try again."))
    }

    @Test func aConfirmationIsAskedOnceAndClosesWhenNobodyWaitsForIt() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let window = NotedMac(), mac = mac(house, window), ask = BridgeRequest.Operation.personConfirm(title: "Create 9 things in AWS", lines: ["1 queue"])
        #expect(await mac.answer(ask, port: 1) == .confirmed(true))
        await window.set(answer: false)
        #expect(await mac.answer(ask, port: 1) == .confirmed(false))
        await window.set(answer: nil)
        let waiting = Task { await mac.answer(ask, port: 1) }
        try await eventually("it is on the screen") { await window.asked.count == 3 }
        #expect(await mac.answer(ask, port: 1) == .failed("Racky is already asking you to confirm something on this Mac. Answer that first."))
        waiting.cancel()
        #expect(await waiting.value == .confirmed(false))
        #expect(await window.closed == 1)
        #expect(await Set(window.asked) == ["Create 9 things in AWS | 1 queue"])

        let hurried = PipelineMac(host: window, home: house.home, patience: .milliseconds(20)) { [:] }
        #expect(await hurried.answer(ask, port: 1) == .confirmed(false), "past the time the service waits, a yes is worth nothing")
        #expect(await window.closed == 2)
    }

    @Test func aSignInWindowOpensOnlyWebsitesAndOneAtATime() async throws {
        let house = try PipelineHouse()
        defer { house.remove() }
        let window = NotedMac(), mac = mac(house, window)
        func enter(_ address: String) throws -> BridgeRequest.Operation { .windowSignIn(title: "Sign in to Hotels", address: try #require(URL(string: address)), hosts: ["hotels.example"]) }
        #expect(await mac.answer(try enter("http://hotels.example/"), port: 1) == .failed("Racky does not open this address."))
        #expect(await mac.answer(try enter("https://me:pw@hotels.example/"), port: 1) == .failed("Racky does not open this address."))
        #expect(await window.asked.isEmpty)
        #expect(await mac.answer(try enter("https://hotels.example/login"), port: 1) == .closed)
        let cookie = BridgeCookie(name: "sid", value: "v", domain: "hotels.example", path: "/", expires: nil, httpOnly: true, secure: true, sameSite: .lax)
        await window.set(signed: ([cookie], agent: "Safari", at: "https://hotels.example/home"))
        #expect(await mac.answer(try enter("https://hotels.example/login"), port: 1) == .cookies([cookie], agent: "Safari", at: "https://hotels.example/home"))
        await window.set(answer: nil)
        let operation = try enter("https://hotels.example/login"), waiting = Task { await mac.answer(operation, port: 1) }
        try await eventually("it is on the screen") { await window.asked.count == 3 }
        #expect(await mac.answer(operation, port: 1) == .failed("Another sign-in window is open on this Mac. Finish that one first."))
        waiting.cancel()
        #expect(await waiting.value == .closed)
        #expect(await window.closed == 1)
    }

    @Test(arguments: [
        ("hotels.example", "hotels.example", true), (".hotels.example", "hotels.example", true), (".hotels.example", "app.hotels.example", true),
        ("hotels.example", "app.hotels.example", false), ("app.hotels.example", "hotels.example", false), (".evilhotels.example", "hotels.example", false),
        ("hotels.example", "hotels.example:8443", true), ("eu.hotels.example", "*.hotels.example", true), (".hotels.example", "*.hotels.example", true),
        ("hotels.example", "*.hotels.example", false), ("tracker.example", "*.hotels.example", false), (".0.0.1", "127.0.0.1", false),
    ])
    func onlyCookiesThatAListedAddressWouldReceiveComeBack(domain: String, host: String, comes: Bool) {
        let cookie = BridgeCookie(name: "sid", value: "v", domain: domain, path: "/", expires: nil, httpOnly: true, secure: true, sameSite: .lax)
        #expect(cookie.reaches([host]) == comes)
    }

    private func mac(_ house: PipelineHouse, _ window: NotedMac) -> PipelineMac { PipelineMac(host: window, home: house.home) { [environment = house.environment] in environment } }
}

@Suite(.timeLimit(.minutes(2))) struct PipelineBridgeHostTests {
    /// Uma parte de um agente seguinte.
    private struct Sessions: PipelineBridgePart {
        func answer(_ operation: BridgeRequest.Operation, port: Int) async -> BridgeAnswer? {
            guard case .chatStop = operation else { return nil }
            return .failed("Nothing is running on port \(port).")
        }
        func current() async -> [BridgePush] { [.sessions([]), .computers([])] }
    }

    @Test func eachPartAnswersItsOwnAndEveryConnectionStartsWithEverything() async throws {
        let service = try await FakePipelineService { request in
            request.method == "GET" ? .lines([#"{"ping": 1}"#, #"{"id": "a", "op": "chat.stop", "args": {"session": "s-1"}}"#, #"{"id": "b", "op": "dance", "args": {}}"#]) : .whole(#"{"ok": true}"#)
        }
        defer { service.stop() }
        let host = PipelineBridgeHost(), port = service.port
        await host.use([Sessions()])
        await host.push(.sessions([]))
        let serving = Task { await host.serve(PipelineClient { PipelineEndpoint(port: port, key: "k") }, port: port) {} }
        @Sendable func said(_ path: String) -> [String] { service.requests.filter { $0.path == path }.map(\.body) }
        try await eventually("answers and the whole picture") { said("/api/bridge/a").count == 1 && said("/api/bridge/b").count == 1 && said("/api/bridge/push").count == 2 }
        #expect(said("/api/bridge/a")[0].contains("Nothing is running on port \(port)."))
        #expect(said("/api/bridge/b")[0].contains("Update Racky to do this."))

        await host.push(.session("s-1", .init(state: .idle, text: "Done", said: "")))
        try await eventually("a change is told") { said("/api/bridge/push").last?.contains("s-1") == true }
        service.hangUp()
        try await eventually("everything again after a fall") { said("/api/bridge/push").count == 5 }
        serving.cancel()
        await serving.value
    }

    /// Começou, parou e o serviço caiu: ele ouve os dois na ordem, e quando volta ouve de novo como está cada sessão aberta.
    @Test func everyTurnOfASessionIsToldInOrderAndAgainWhenTheServiceIsBack() async throws {
        let service = try await FakePipelineService { $0.method == "GET" ? .lines([#"{"ping": 1}"#]) : .whole(#"{"ok": true}"#) }
        defer { service.stop() }
        let host = PipelineBridgeHost(), port = service.port, desk = await MainActor.run { NotedSessions() }
        let sessions = await PipelineSessions(host: desk) { await host.push($0) }
        await host.use([sessions])
        let serving = Task { await host.serve(PipelineClient { PipelineEndpoint(port: port, key: "k") }, port: port) {} }
        @Sendable func said() -> [String] {
            service.requests.filter { $0.path == "/api/bridge/push" }.compactMap { one in ["starting", "working", "idle"].first { one.body.contains("\"\($0)\"") } }
        }
        try await eventually("connected") { await host.linked }
        for state in [BridgePush.SessionState.State.starting, .working, .idle] {
            await MainActor.run {
                desk.all["t1"] = PipelineSessionLook(state: state, said: state == .idle ? "Fixed." : "", agent: "Claude Code", live: true)
                sessions.changed()
            }
        }
        try await eventually("each one") { said() == ["starting", "working", "idle"] }
        service.hangUp()
        try await eventually("again, as it is now") { said() == ["starting", "working", "idle", "idle"] }
        serving.cancel()
        await serving.value
    }
}
