import RackyCore
import RackyPlatform
import RackyProtocol
import RackyStore
import AppKit
import Foundation
import Synchronization
import Testing

@testable import RackyUI

/// O que o serviço dos pipelines pede à janela, e a vida dele com a do app.
@MainActor
@Suite(.serialized, .offscreenAppKit, .tags(.integration), .timeLimit(.minutes(2))) struct PipelineWindowTests {
    private let lines = ["1 queue and 2 functions, in us-east-1", "It costs about $4 a month", "Stripe and Slack are read with your saved logins"]
    private let title = "Create 9 things in AWS for hotel-prices"

    private func open(_ extra: [String: String] = [:]) -> (env: AppEnvironment, home: URL) {
        let home = URL(fileURLWithPath: "/tmp/rk-server-\(UUID().uuidString.prefix(8).lowercased())", isDirectory: true)
        return (AppEnvironment(environment: ["RACKY_HOME": home.path, "RACKY_SKIP_ONBOARDING": "1", "RACKY_TEST_HEADLESS": "1"].merging(extra) { $1 }), home)
    }

    private func wait(_ what: String, _ condition: () -> Bool) async throws {
        for _ in 0..<800 where !condition() { try await Task.sleep(for: .milliseconds(25)) }
        #expect(condition(), "\(what)")
    }

    @Test func thePersonSeesWhatWillBeDoneAndThenProvesWhoTheyAre() async throws {
        let (env, home) = open()
        defer { try? FileManager.default.removeItem(at: home) }
        let window = env.pipelineWindow, asked = Mutex<[String]>([]), says = Mutex(OwnerCheck.Answer.yes)
        window.refusesApprovals = false
        window.confirmation.owner = OwnerCheck { reason in asked.withLock { $0.append(reason) }; return says.withLock { $0 } }
        let shown = await EmptyWindowTreeTests.host(env, size: NSSize(width: 1180, height: 760))
        defer { shown.window?.close() }
        func ask(_ click: ActionID) async throws -> Bool {
            let answer = Task { try await window.confirm(title: title, lines: lines) }
            try await wait("on the screen") { env.overlays.top?.spec.id == .overlayConfirmOnMac }
            #expect(asked.withLock { $0.count } == before, "the Mac asks only after Continue")
            await VisualBatchTests.settle(500)  // o anterior termina de sumir com este na tela
            if click == .dialogConfirmOnMacConfirm { await capture(shown.window) }
            _ = try await env.registry.perform(click, .press)
            let said = try await answer.value
            #expect(env.overlays.live.isEmpty)
            return said
        }
        var before = 0
        #expect(try await !ask(.dialogConfirmOnMacCancel))
        #expect(try await ask(.dialogConfirmOnMacConfirm))
        #expect(asked.withLock { $0 } == ["approve this from the pipelines page: \(title)"])
        before = 1
        says.withLock { $0 = .no }
        #expect(try await !ask(.dialogConfirmOnMacConfirm), "a no to Touch ID is a no")
        before = 2
        says.withLock { $0 = .noPassword }
        await #expect(throws: PipelineMac.Refusal("This Mac has no password, so Racky cannot check that it is you. Approve this in Racky instead.")) {
            _ = try await ask(.dialogConfirmOnMacConfirm)
        }

        // O serviço deixou de esperar, e alguém fechou tudo: nada fica preso na tela.
        let late = Task { try await window.confirm(title: title, lines: lines) }
        try await wait("on the screen") { env.overlays.isPresenting }
        late.cancel()
        await #expect(throws: CancellationError.self) { try await late.value }
        try await wait("closed") { !env.overlays.isPresenting }
        let gone = Task { try await window.confirm(title: title, lines: lines) }
        try await wait("on the screen") { env.overlays.isPresenting }
        env.overlays.dismissAll()
        #expect(try await gone.value == false)
        await env.stop()
    }

    @Test func nobodyApprovesForThePersonWhileRackyIsAutomated() async throws {
        let (env, home) = open(["RACKY_AUTOMATION": "1"])
        defer { try? FileManager.default.removeItem(at: home) }
        await #expect(throws: PipelineMac.Refusal("Approvals are off while Racky is being automated. Approve it in a normal Racky window.")) {
            _ = try await env.pipelineWindow.confirm(title: title, lines: lines)
        }
        #expect(!env.overlays.isPresenting)
        await #expect(throws: PipelineMac.Refusal("Sign-in windows are off while Racky is being automated. Sign in from a normal Racky window.")) {
            _ = try await env.pipelineWindow.signIn(title: "Sign in to Hotels", address: URL(filePath: "/"), hosts: ["hotels.example"])
        }
        #expect(env.pipelineWindow.signInWindow.page == nil)
        await env.stop()
    }

    /// O `AppEnvironment` inteiro: o comando acha o app pelo socket, o app liga o serviço, e sair do app o encerra.
    @Test func theServiceLivesAndDiesWithTheApp() async throws {
        let home = URL(fileURLWithPath: "/tmp/rk-server-\(UUID().uuidString.prefix(8).lowercased())", isDirectory: true), files = FileManager.default
        defer { try? files.removeItem(at: home) }
        let runtime = home.appendingPathComponent("app")
        for folder in ["computer", "pipelines"] { try files.createDirectory(at: runtime.appendingPathComponent(folder), withIntermediateDirectories: true) }
        try Data().write(to: runtime.appendingPathComponent("computer/Dockerfile"))
        try Data().write(to: runtime.appendingPathComponent("pipelines/start.py"))
        // Um processo qualquer serve: o que se prova aqui é que o app o liga com o que é dele e o vê acabar.
        let program = runtime.appendingPathComponent("python")
        try Data("#!/bin/sh\necho $$ > \"$HOME/pid\"\nread line\necho '{\"ready\": false, \"error\": \"Seen by the app.\"}'\ncat > /dev/null\n".utf8).write(to: program)
        try files.setAttributes([.posixPermissions: 0o755], ofItemAtPath: program.path)
        let env = AppEnvironment(environment: [
            "RACKY_HOME": home.path, "RACKY_SKIP_ONBOARDING": "1", "RACKY_TEST_HEADLESS": "1", "RACKY_RUNTIME_ROOT": runtime.path,
            "RACKY_CONTROL_DEV": "1", "RACKY_PIPELINES_PYTHON": program.path,
        ])
        await env.start()
        #expect(!files.fileExists(atPath: home.path + "/pid"), "the app opens without it")
        #expect(await env.pipelineChats?.answer(.chatList, port: 1) == .sessions([]))
        #expect(await env.pipelineComputers?.answer(.computersList, port: 1) == .computers([]))
        let connection = try AppSockClient.connect(path: home.path + "/run/app.sock")
        try await connection.send(CtlCodec.encoder().encode(AppSockHello(service: .pipelines)))
        #expect(try CtlCodec.decoder().decode(AppSockHelloReply.self, from: await connection.receive()).ok)
        try await connection.send(JSONEncoder().encode(PipelinesRequest()))
        let reply = try JSONDecoder().decode(PipelinesReply.self, from: await connection.receive())
        #expect(reply == PipelinesReply(state: .failed, text: "Seen by the app.", home: home.path))
        await connection.close()
        try await wait("the screen says it") { env.pipelines.service == .failed("Seen by the app.") }
        await env.tearDownComputers()
        let pid = try #require(Int32(try String(contentsOf: home.appendingPathComponent("pid"), encoding: .utf8).trimmingCharacters(in: .newlines)))
        #expect(kill(pid, 0) == -1)
        await env.stop()
    }

    /// O modo em que o "sim" e o mouse são de mentira pede as três coisas juntas, e nunca vale sobre a pasta de dados da pessoa.
    @Test func thePretendModeNeverRunsOverTheRealFolder() {
        let away = ["RACKY_USER_HOME": "/tmp/rk-pretend/user", "RACKY_CONTROL_DEV": "1"], real = StorePaths.default(environment: [:]).root.path
        func isOn(_ environment: [String: String], automation: Bool = true) -> Bool {
            AppEnvironment.isRehearsal(environment, automation: automation, userHome: .resolve(environment: environment))
        }
        #expect(isOn(away.merging(["RACKY_HOME": "/tmp/rk-pretend/data"]) { $1 }))
        #expect(!isOn(away.merging(["RACKY_HOME": "/tmp/rk-pretend/data"]) { $1 }, automation: false))
        #expect(!isOn(["RACKY_HOME": "/tmp/rk-pretend/data", "RACKY_CONTROL_DEV": "1"]), "the real home of the person")
        #expect(!isOn(["RACKY_HOME": "/tmp/rk-pretend/data", "RACKY_USER_HOME": "/tmp/rk-pretend/user"]), "not in development")
        #expect(!isOn(away), "no folder given is the real one")
        for same in [real, real + "/", real + "/run/..", real.uppercased()] {
            #expect(!isOn(away.merging(["RACKY_HOME": same]) { $1 }), "\(same) is the real folder")
        }
    }

    /// `RACKY_CAPTURE_DIR`: a tela, para olhar.
    private func capture(_ window: NSWindow?) async {
        guard let folder = ProcessInfo.processInfo.environment["RACKY_CAPTURE_DIR"], let view = window?.contentView else { return }
        await VisualBatchTests.settle(700)
        view.layoutSubtreeIfNeeded()
        guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
        view.cacheDisplay(in: view.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: folder).appendingPathComponent("confirm-on-mac.png"))
    }
}
