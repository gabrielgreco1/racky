import RackyProtocol
import RackyStore
import AppKit
import Foundation
import Testing

@testable import RackyUI

/// A faixa do banco (`window.databaseBanner`, 03 §1.4) na janela de verdade: o que o boot recuperou aparece no topo do centro,
/// Reveal mostra o arquivo danificado, ✕ fecha o que só informa, e o dano em execução chega depois do boot e fica.
@MainActor
@Suite(.serialized, .offscreenAppKit, .tags(.integration)) struct StoreNoticeBannerTests {
    /// Um banco ilegível sem backup: o `open` move o arquivo para `db/corrupt-*` e começa vazio (`recoveredEmpty`).
    private func damagedStore(_ home: URL) async throws -> RackyStore {
        let paths = StorePaths(root: home)
        try await (try await RackyStore.open(paths: paths)).close()
        try Data((0..<16_384).map { _ in UInt8.random(in: 0...255) }).write(to: paths.databaseFile)
        for suffix in ["-wal", "-shm"] { try? FileManager.default.removeItem(atPath: paths.databaseFile.path + suffix) }
        for name in (try? FileManager.default.contentsOfDirectory(atPath: paths.backupsDirectory.path)) ?? [] {
            try FileManager.default.removeItem(at: paths.backupsDirectory.appendingPathComponent(name))
        }
        return try await RackyStore.open(paths: paths)
    }

    @Test func aRecoveryAtLaunchShowsTheBannerRevealsTheFileAndDismisses() async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("racky-store-banner-\(UUID().uuidString.lowercased())", isDirectory: true)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let store = try await damagedStore(home)
        defer { Task { try? await store.close() } }
        guard case .recoveredEmpty(let corrupt) = store.openNotices.first else {
            Issue.record("expected recoveredEmpty, got \(store.openNotices)"); return
        }

        let env = AppEnvironment(environment: ["RACKY_SKIP_ONBOARDING": "1", "RACKY_HOME": home.path, "RACKY_TEST_HEADLESS": "1"])
        let c = await EmptyWindowTreeTests.host(env, size: NSSize(width: 1200, height: 800))
        defer { c.window?.close() }
        #expect(env.elements.frame(of: .windowDatabaseBanner) == nil, "sem aviso, sem faixa")

        var revealed: [URL] = []
        env.storeNotices.reveal = { revealed.append($0) }
        env.storeNotices.attach(store, registry: env.registry)
        #expect(await AttentionIntegrationTests.wait { env.elements.frame(of: .windowDatabaseBanner) != nil }, "a faixa aparece com o aviso do boot")
        let banner = try #require(env.elements.frame(of: .windowDatabaseBanner))
        #expect(banner.height == PaneMetrics.banner)
        #expect(StoreNoticeModel.text(env.storeNotices.current!).hasPrefix("The database was damaged and no backup was available."))

        _ = try await env.registry.perform(.appRevealCorruptFile, .press)
        #expect(revealed == [corrupt])
        #expect(FileManager.default.fileExists(atPath: corrupt.path))

        _ = try await env.registry.perform(.appDismissDatabaseNotice, .press)
        #expect(env.storeNotices.current == nil)
        #expect(await AttentionIntegrationTests.wait { env.elements.frame(of: .windowDatabaseBanner) == nil }, "✕ fecha a faixa")
    }

    @Test func damageFoundWhileRunningShowsAStateBannerThatCannotBeDismissed() async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("racky-store-banner-\(UUID().uuidString.lowercased())", isDirectory: true)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let env = AppEnvironment(environment: ["RACKY_SKIP_ONBOARDING": "1", "RACKY_HOME": home.path, "RACKY_TEST_HEADLESS": "1"])
        let c = await EmptyWindowTreeTests.host(env, size: NSSize(width: 1200, height: 800))
        defer { c.window?.close() }

        env.storeNotices.show(.backupSkippedLowDisk)
        env.storeNotices.show(.runtimeCorruption)
        #expect(await AttentionIntegrationTests.wait { env.elements.frame(of: .windowDatabaseBanner) != nil })
        #expect(StoreNoticeModel.text(env.storeNotices.current!) == "The database was damaged while running. Changes are not being saved.")
        await #expect(throws: (any Error).self, "o aviso de estado não fecha") {
            _ = try await env.registry.perform(.appDismissDatabaseNotice, .press)
        }
        #expect(env.storeNotices.current == .runtimeCorruption)
        await #expect(throws: (any Error).self, "sem arquivo para mostrar") {
            _ = try await env.registry.perform(.appRevealCorruptFile, .press)
        }
        // A mesma notícia de novo não duplica; o aviso de disco por baixo continua lá.
        env.storeNotices.show(.runtimeCorruption)
        #expect(env.storeNotices.notices == [.backupSkippedLowDisk, .runtimeCorruption])
    }

    @Test func everyNoticeHasACatalogSentence() {
        let notices: [StoreNotice] = [
            .restoredFromBackup(backupDate: Date(timeIntervalSince1970: 1_800_000_000), corruptPath: URL(fileURLWithPath: "/tmp/x")),
            .recoveredEmpty(corruptPath: URL(fileURLWithPath: "/tmp/x")), .newerDatabase(suggestedBackup: nil),
            .migrationFailed(message: "x"), .runtimeCorruption, .backupSkippedLowDisk,
        ]
        for notice in notices {
            let text = StoreNoticeModel.text(notice)
            #expect(!text.isEmpty && text.hasSuffix("."), "\(notice): \(text)")
        }
        #expect(StoreNoticeModel.text(notices[0]).hasPrefix("Restored from the backup of "))
    }
}
