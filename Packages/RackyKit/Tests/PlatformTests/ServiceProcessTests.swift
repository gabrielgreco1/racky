import Darwin
import Foundation
import Testing
@testable import RackyPlatform

/// O contrato de `docs/pipelines/spec/06-servico.md`, "Partida", com um `/bin/sh` no papel do serviço.
@Suite(.tags(.integration), .timeLimit(.minutes(1))) struct ServiceProcessTests {
    private func service(_ script: String, environment: [String: String] = [:]) throws -> ServiceProcess {
        try ServiceProcess.launch(executable: URL(fileURLWithPath: "/bin/sh"), arguments: ["-c", script], environment: environment)
    }

    /// Um zumbi ainda responde a `kill(pid, 0)`; só quem foi recolhido some.
    private func isGone(_ pid: Int32) -> Bool { kill(pid, 0) == -1 && errno == ESRCH }

    private func eventually(_ condition: () -> Bool) async throws -> Bool {
        for _ in 0..<200 {
            if condition() { return true }
            try await Task.sleep(for: .milliseconds(50))
        }
        return condition()
    }

    // MARK: Partida

    @Test func hearsTheFirstLineAndTheInputStaysOpenUntilStop() async throws {
        let service = try service(#"read -r line; echo "got $line"; read -r more; echo "input closed" >&2; exit 0"#)
        try service.send(#"{"app_key": "k", "version": "0.4.0"}"#)
        #expect(try await service.firstLine(within: .seconds(15)) == #"got {"app_key": "k", "version": "0.4.0"}"#)
        #expect(try await service.firstLine(within: .seconds(15)).hasPrefix("got"), "asking again gives the same line")
        try await Task.sleep(for: .milliseconds(300))
        #expect(!isGone(service.pid), "an open input is what keeps it running")
        await service.stop()
        #expect(await service.waitUntilExit() == 0)
        #expect(service.errorTail == "input closed\n")
    }

    @Test func nothingOfTheAppIsInItsEnvironment() async throws {
        #expect(ProcessInfo.processInfo.environment["HOME"] != nil)
        let service = try service(#"echo "given=$GIVEN home=[$HOME] user=[$USER]"; read -r _"#, environment: ["GIVEN": "1"])
        #expect(try await service.firstLine(within: .seconds(15)) == "given=1 home=[] user=[]")
        await service.stop()
    }

    @Test func aServiceThatSaysNothingIsReportedAndKeepsRunningUntilStopped() async throws {
        let service = try service("echo thinking >&2; read -r _")
        #expect(try await eventually { service.errorTail == "thinking\n" })
        await #expect(throws: ServiceProcess.Failure.silent(error: "thinking\n")) { try await service.firstLine(within: .milliseconds(200)) }
        #expect(!isGone(service.pid))
        await service.stop()
        #expect(isGone(service.pid))
    }

    @Test func aServiceThatFailsBeforeTheFirstLineTellsItsLastError() async throws {
        let service = try service("echo 'Another Racky is using this folder.' >&2; exit 3")
        await #expect(throws: ServiceProcess.Failure.ended(status: 3, error: "Another Racky is using this folder.\n")) {
            try await service.firstLine(within: .seconds(15))
        }
    }

    @Test func theAnswerOfAServiceThatLeavesRightAfterItIsNotLost() async throws {
        for _ in 0..<20 {
            let service = try service(#"echo '{"ready": false, "error": "No room."}'; echo why >&2; exit 1"#)
            #expect(try await service.firstLine(within: .seconds(15)) == #"{"ready": false, "error": "No room."}"#)
            #expect(await service.waitUntilExit() == 1)
            #expect(service.errorTail == "why\n", "the end is told only after its last words were read")
        }
    }

    @Test func aMissingProgramFailsAtOnceAndLeaksNothing() async throws {
        let before = Usage.now
        for _ in 0..<60 {
            #expect(throws: ServiceProcess.Failure.self) {
                try ServiceProcess.launch(executable: URL(fileURLWithPath: "/nonexistent/python3"), arguments: [], environment: [:])
            }
        }
        #expect(try await eventually { Usage.now.descriptors - before.descriptors < 20 })
    }

    // MARK: Enquanto roda

    @Test func aServiceThatWritesALotIsNeverStoppedByAFullPipe() async throws {
        let service = try service(#"echo ready; head -c 5000000 /dev/zero; head -c 5000000 /dev/zero | tr '\0' e >&2; echo last >&2; exit 7"#)
        #expect(try await service.firstLine(within: .seconds(15)) == "ready")
        #expect(await service.waitUntilExit() == 7)
        #expect(service.errorTail.utf8.count == 4096 && service.errorTail.hasSuffix("eee" + "last\n"))
    }

    @Test func writingToAServiceThatDoesNotListenFailsWithoutBlockingOrKillingTheApp() async throws {
        let deaf = try service("exec 0<&-; echo ready; sleep 30")
        _ = try await deaf.firstLine(within: .seconds(15))
        #expect(throws: ServiceProcess.Failure.notListening) { try deaf.send("hello") }
        await deaf.stop(grace: .zero)

        let slow = try service("echo ready; sleep 30")
        _ = try await slow.firstLine(within: .seconds(15))
        #expect(throws: ServiceProcess.Failure.notListening) { try slow.send(String(repeating: "x", count: 1 << 20)) }
        await slow.stop(grace: .zero)
        #expect(throws: ServiceProcess.Failure.notListening) { try slow.send("after the end") }
    }

    @Test func aCrashIsToldWithItsSignal() async throws {
        let service = try service("echo ready; kill -SEGV $$")
        #expect(await service.waitUntilExit() == 128 + SIGSEGV)
    }

    @Test func aGrandchildHoldingTheOutputDoesNotHideTheEnd() async throws {
        let service = try service("sleep 40 & echo $!; exit 4")
        let grandchild = try #require(Int32(try await service.firstLine(within: .seconds(15))))
        defer { kill(grandchild, SIGKILL) }
        #expect(await service.waitUntilExit() == 4)
        #expect(!isGone(grandchild), "told while the grandchild still held the pipes")
    }

    // MARK: Parar

    @Test func stoppingGivesItTimeToSaveEverything() async throws {
        let saved = FileManager.default.temporaryDirectory.appendingPathComponent("rk-saved-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: saved) }
        let service = try service(#"echo ready; read -r _; sleep 1; echo done > "$SAVED""#, environment: ["SAVED": saved.path, "PATH": "/bin:/usr/bin"])
        _ = try await service.firstLine(within: .seconds(15))
        await service.stop()
        #expect(await service.waitUntilExit() == 0)
        #expect(try String(contentsOf: saved, encoding: .utf8) == "done\n")
    }

    @Test func aServiceThatIgnoresTheClosedInputIsTerminatedWithWhatItStarted() async throws {
        let service = try service("sleep 60 & echo $!; wait")
        let child = try #require(Int32(try await service.firstLine(within: .seconds(15))))
        await service.stop(grace: .milliseconds(200))
        #expect(await service.waitUntilExit() == 128 + SIGTERM)
        #expect(try await eventually { isGone(child) })
    }

    @Test func aServiceThatIgnoresEverythingIsKilledEvenIfTheCallerGaveUpWaiting() async throws {
        let service = try service("trap '' TERM; echo ready; while :; do sleep 1; done")
        _ = try await service.firstLine(within: .seconds(15))
        let stopping = Task { await service.stop(grace: .milliseconds(200)) }
        stopping.cancel()
        await stopping.value
        #expect(await service.waitUntilExit() == 128 + SIGKILL)
    }

    @Test func aForgottenServiceEndsByItself() async throws {
        var forgotten: ServiceProcess? = try service("echo ready; read -r _")
        _ = try await forgotten?.firstLine(within: .seconds(15))
        let pid = try #require(forgotten?.pid)
        forgotten = nil
        #expect(try await eventually { isGone(pid) })
    }

    /// Outro programa iniciado pelo app, sem os cuidados do `Process`, herdaria o lado de escrita da entrada: com o app morto, o serviço
    /// nunca saberia, e ao parar levaria um sinal em vez de guardar tudo.
    @Test func anotherChildOfTheAppDoesNotKeepTheInputOpen() async throws {
        let service = try service("echo ready; read -r _; exit 0")
        _ = try await service.firstLine(within: .seconds(15))
        var other: pid_t = 0
        let arguments: [UnsafeMutablePointer<CChar>?] = [strdup("sleep"), strdup("20"), nil]
        defer { arguments.forEach { free($0) } }
        #expect(posix_spawn(&other, "/bin/sleep", nil, nil, arguments, nil) == 0)
        await service.stop(grace: .seconds(4))
        kill(other, SIGKILL)
        waitpid(other, nil, 0)
        #expect(await service.waitUntilExit() == 0)
    }

    @Test func aHundredStartsLeaveNoZombieThreadOrDescriptor() async throws {
        let warm = try service("echo ready; read -r _")
        await warm.stop()
        let before = Usage.now
        var pids: [Int32] = []
        for _ in 0..<100 {
            let service = try service("read -r line; echo $line; read -r _")
            try service.send("hello")
            #expect(try await service.firstLine(within: .seconds(15)) == "hello")
            pids.append(service.pid)
            await service.stop()
        }
        #expect(pids.allSatisfy(isGone))
        // Medido: sem soltar os canos são 3 descritores por partida. A folga cobre as threads do GCD.
        #expect(try await eventually { Usage.now.descriptors - before.descriptors < 20 && Usage.now.threads - before.threads < 20 })
    }
}

/// Descritores e threads deste processo.
private struct Usage {
    var descriptors: Int
    var threads: Int

    static var now: Usage {
        var list: thread_act_array_t?
        var count: mach_msg_type_number_t = 0
        if task_threads(mach_task_self_, &list, &count) == KERN_SUCCESS, let list {
            for index in 0..<Int(count) { mach_port_deallocate(mach_task_self_, list[index]) }
            vm_deallocate(mach_task_self_, vm_address_t(bitPattern: list), vm_size_t(Int(count) * MemoryLayout<thread_t>.stride))
        }
        return Usage(descriptors: (try? FileManager.default.contentsOfDirectory(atPath: "/dev/fd").count) ?? 0, threads: Int(count))
    }
}
