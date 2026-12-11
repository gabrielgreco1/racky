import RackyPlatform
import Foundation
import Synchronization
import Testing

@testable import RackyUI

/// F41: relançado logo após o quit, o app espera a instância anterior soltar `app.sock` em vez de ficar sem hub (agentes viam
/// "Racky is not running").
@MainActor
@Suite struct AppSockHandoverTests {
    @Test func hubStartsOnceThePreviousInstanceReleasesTheSocket() async throws {
        let path = "/tmp/abx-handover-\(UInt32.random(in: 0 ... 0xFFFFFF)).sock"
        defer { unlink(path) }
        let previous = AppSockServer(path: path) { { _ in AppSockReply() } }
        try await previous.start()
        let next = AppSockServer(path: path) { { _ in AppSockReply() } }
        // A instância anterior sai depois da primeira tentativa recusada, não depois de 400 ms de relógio: com a suíte em paralelo a
        // tarefa que a parava atrasava até o fim do prazo e o teste falhava sem nada errado na troca. O prazo longo só limita quanto
        // esperar; desistir no prazo é o teste de baixo.
        let refused = Mutex(0)
        let stopper = Task {
            while refused.withLock({ $0 }) == 0 { try? await Task.sleep(for: .milliseconds(10)) }
            await previous.stop()
        }
        let started = await AppEnvironment.startRetryingWhileAnotherInstanceExits(
            socketPath: path,
            start: {
                do { try await next.start() } catch {
                    refused.withLock { $0 += 1 }
                    throw error
                }
            },
            log: LogFacade(.app, category: "test"), timeout: .seconds(120), interval: .milliseconds(50))
        await stopper.value
        #expect(refused.withLock { $0 } >= 1, "the first attempt found the previous instance")
        #expect(started)
        #expect(await next.isRunning)
        await next.stop()
    }

    @Test func givesUpAfterTheTimeoutWhenTheSocketStaysTaken() async throws {
        let path = "/tmp/abx-handover-\(UInt32.random(in: 0 ... 0xFFFFFF)).sock"
        defer { unlink(path) }
        let holder = AppSockServer(path: path) { { _ in AppSockReply() } }
        try await holder.start()
        let next = AppSockServer(path: path) { { _ in AppSockReply() } }
        let started = await AppEnvironment.startRetryingWhileAnotherInstanceExits(
            socketPath: path, start: { try await next.start() }, log: LogFacade(.app, category: "test"), timeout: .milliseconds(300), interval: .milliseconds(50))
        #expect(!started)
        await holder.stop()
    }
}
