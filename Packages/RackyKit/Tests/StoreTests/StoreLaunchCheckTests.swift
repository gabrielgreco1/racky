import RackyProtocol
import Foundation
import GRDB
import Testing
@testable import RackyStore

/// O `quick_check` do boot só é adiado depois de um fechamento limpo com o arquivo intacto; a conferência completa roda depois
/// do boot de qualquer jeito (AR-331).
@Suite struct LaunchIntegrityCheckTests {
    /// Banco com algumas páginas de dados, fechado (o fechamento grava a marca).
    private func closedStore(_ home: TempHome) async throws {
        let store = try await home.openStore()
        for i in 0..<40 { try await store.save(Fixture.project(i)) }
        try await store.close()
    }

    @Test func aCleanCloseWithTheFileUnchangedSkipsTheLaunchCheck() async throws {
        let home = try TempHome(); defer { home.remove() }
        try await closedStore(home)
        #expect(FileManager.default.fileExists(atPath: home.paths.cleanCloseFile.path))

        let store = try await home.openStore()
        #expect(store.launchCheck == .skippedAfterCleanClose)
        #expect(!FileManager.default.fileExists(atPath: home.paths.cleanCloseFile.path), "o boot consome a marca")
        #expect(await store.verifyIntegrity(), "a conferência adiada roda depois do boot")
        #expect(await store.mode == .readWrite)
        try await store.close()
    }

    @Test func withoutACleanCloseTheLaunchChecks() async throws {
        let home = try TempHome(); defer { home.remove() }
        try await closedStore(home)
        unlink(home.paths.cleanCloseFile.path)
        let store = try await home.openStore()
        #expect(store.launchCheck == .checked)
        try await store.close()
    }

    @Test func aCrashAfterTheMarkerWasReadMakesTheNextLaunchCheck() async throws {
        let home = try TempHome(); defer { home.remove() }
        try await closedStore(home)
        let crashed = try await home.openStore()  // consome a marca e "cai" sem fechar
        #expect(crashed.launchCheck == .skippedAfterCleanClose)
        try await crashed.save(Fixture.project(500))
        let next = try await home.openStore()
        #expect(next.launchCheck == .checked)
        try await next.close()
        try await crashed.close()
    }

    @Test(arguments: ["size", "mtime"])
    func aFileChangedAfterTheCleanCloseIsCheckedAtLaunch(change: String) async throws {
        let home = try TempHome(); defer { home.remove() }
        try await closedStore(home)
        let db = home.paths.databaseFile
        if change == "size" {
            let handle = try FileHandle(forWritingTo: db)
            try handle.seekToEnd()
            try handle.write(contentsOf: Data(count: 4096))  // página a mais, banco ainda válido
            try handle.close()
        } else {
            let attrs = try FileManager.default.attributesOfItem(atPath: db.path)
            let modified = try #require(attrs[.modificationDate] as? Date)
            try FileManager.default.setAttributes([.modificationDate: modified.addingTimeInterval(-60)], ofItemAtPath: db.path)
        }
        let store = try await home.openStore()
        #expect(store.launchCheck == .checked)
        try await store.close()
    }

    /// Dano que não mexe em tamanho nem data (o caso que o boot não pega): a conferência depois do boot pega, o store vira
    /// somente leitura com o mesmo aviso do dano em tempo de execução, e o próximo boot confere antes e recupera do backup.
    @Test func damageTheLaunchSkippedIsFoundInTheBackgroundAndRecoveredNextLaunch() async throws {
        let home = try TempHome(); defer { home.remove() }
        try await closedStore(home)
        let db = home.paths.databaseFile
        let modified = try #require(try FileManager.default.attributesOfItem(atPath: db.path)[.modificationDate] as? Date)
        var data = try Data(contentsOf: db)
        let page = 4096, last = data.count - page
        for i in last..<data.count { data[i] = 0xFF }  // a última página (dados dos projetos), mesmo tamanho
        try data.write(to: db)
        try FileManager.default.setAttributes([.modificationDate: modified], ofItemAtPath: db.path)

        let store = try await home.openStore()
        if store.launchCheck == .skippedAfterCleanClose {
            var notices = store.noticeUpdates.makeAsyncIterator()
            #expect(await store.verifyIntegrity() == false)
            #expect(await store.mode == .readOnly)
            #expect(await notices.next() == .runtimeCorruption)
            try await store.close()
            #expect(!FileManager.default.fileExists(atPath: home.paths.cleanCloseFile.path), "somente leitura não marca fechamento limpo")
            let next = try await home.openStore()
            #expect(next.launchCheck == .checked)
            #expect(next.openNotices.contains { if case .restoredFromBackup = $0 { true } else { false } })
            try await next.close()
        } else {
            // A primeira leitura do boot já bateu no dano: a conferência foi feita ali, com a recuperação de sempre.
            #expect(store.launchCheck == .checked)
            #expect(!store.openNotices.isEmpty)
            try await store.close()
        }
    }

    @Test func recordCleanExitEmptiesTheWALAndALaterWriteVoidsIt() async throws {
        let home = try TempHome(); defer { home.remove() }
        let store = try await home.openStore()
        try await store.save(Fixture.project())
        await store.recordCleanExit()
        #expect(Backups.walIsEmpty(home.paths))
        #expect(Backups.takeCleanClose(home.paths), "sem escrita depois da marca, o arquivo é o mesmo")

        await store.recordCleanExit()
        try await store.save(Fixture.project(2))
        #expect(!Backups.takeCleanClose(home.paths), "uma escrita depois da marca enche o -wal")
        try await store.close()
    }
}

@Suite struct BackupSpaceAndChangeTests {
    @Test func aDayWithoutWritesMakesNoNewDailyCopy() async throws {
        let home = try TempHome(); defer { home.remove() }
        let s0 = try await home.openStore(day: 0)
        try await s0.save(Fixture.project())
        try await s0.close()
        let s1 = try await home.openStore(day: 1)  // copia: houve escrita desde o backup do dia 0
        try await s1.close()
        let afterDay1 = home.backups.filter { $0.hasPrefix("daily-") && $0.hasSuffix(".sqlite") }
        #expect(afterDay1.count == 2)

        let s2 = try await home.openStore(day: 2)  // nada mudou desde o backup do dia 1
        try await s2.close()
        #expect(home.backups.filter { $0.hasPrefix("daily-") && $0.hasSuffix(".sqlite") } == afterDay1)

        let s3 = try await home.openStore(day: 3)
        try await s3.save(Fixture.project(2))
        try await s3.close()
        let s4 = try await home.openStore(day: 4)  // houve escrita no dia 3: copia
        try await s4.close()
        #expect(home.backups.filter { $0.hasPrefix("daily-") && $0.hasSuffix(".sqlite") }.count == 3)
    }

    @Test func aDeletedLastBackupIsMadeAgainEvenIfNothingChanged() async throws {
        let home = try TempHome(); defer { home.remove() }
        try await (try await home.openStore(day: 0)).close()
        try await (try await home.openStore(day: 1)).close()
        for b in home.backups where b.hasPrefix("daily-") {
            try FileManager.default.removeItem(at: home.paths.backupsDirectory.appendingPathComponent(b))
        }
        try await (try await home.openStore(day: 2)).close()
        #expect(home.backups.filter { $0.hasPrefix("daily-") && $0.hasSuffix(".sqlite") }.count == 1)
    }

    @Test func onlyUIStateWrittenSinceTheBackupMakesNoNewCopy() async throws {
        let home = try TempHome(); defer { home.remove() }
        try await (try await home.openStore(day: 0)).close()
        let s1 = try await home.openStore(day: 1)
        try await s1.setUIState("restore", ["appRunning": true])  // o que todo boot e toda saída gravam
        try await s1.scheduleUIState("sidebar", ["selected": "x"])
        try await s1.close()
        try await (try await home.openStore(day: 2)).close()
        #expect(home.backups.filter { $0.hasPrefix("daily-") && $0.hasSuffix(".sqlite") }.count == 1)
    }

    @Test func aMigrationMakesTheNextDailyCopy() async throws {
        let home = try TempHome(); defer { home.remove() }
        try await (try await home.openStore(day: 0)).close()
        var migrations = StoreMigrations.all
        migrations.append(StoreMigration(id: "v_test_extra") { db in
            try db.execute(sql: "CREATE TABLE extra (id TEXT PRIMARY KEY NOT NULL) STRICT")
        })
        try await (try await home.openStore(day: 1, migrations: migrations)).close()
        #expect(home.backups.filter { $0.hasPrefix("daily-") && $0.hasSuffix(".sqlite") }.count == 2)
    }

    @Test func noBackupWhenLessThanTwiceTheStoreWouldRemain() async throws {
        let home = try TempHome(); defer { home.remove() }
        let store = try await home.openStore(day: 0)
        for i in 0..<40 { try await store.save(Fixture.project(i)) }
        let before = home.backups

        var lowDisk = 0
        #expect(try Backups.dailyIfNeeded(store.writer, paths: home.paths, now: TempHome.date(day: 1), freeBytes: { _ in 0 }, lowDisk: { lowDisk += 1 }) == nil)
        #expect(try Backups.preMigration(store.writer, paths: home.paths, migrationID: "v_x", now: TempHome.date(day: 1),
                                         freeBytes: { _ in 0 }, lowDisk: { lowDisk += 1 }) == nil)
        #expect(lowDisk == 2, "cada backup pulado avisa (a faixa do banco mostra `backupSkippedLowDisk`)")
        #expect(home.backups == before, "nenhuma cópia sem espaço")

        #expect(try Backups.dailyIfNeeded(store.writer, paths: home.paths, now: TempHome.date(day: 1), freeBytes: { _ in 1 << 40 }) != nil)
        #expect(try Backups.preMigration(store.writer, paths: home.paths, migrationID: "v_x", now: TempHome.date(day: 1),
                                         freeBytes: { _ in 1 << 40 }) != nil)
        try await store.close()
    }

    /// A regra exata: depois da cópia (do tamanho do banco) ainda sobram pelo menos 2× o banco.
    @Test func theSpaceRuleNeedsTheCopyPlusTwiceTheStore() async throws {
        let home = try TempHome(); defer { home.remove() }
        try await (try await home.openStore()).close()
        let size = try #require(Backups.signature(home.paths.databaseFile.path)?.size)
        #expect(Backups.hasRoomForBackup(home.paths) { _ in 3 * size })
        #expect(!Backups.hasRoomForBackup(home.paths) { _ in 3 * size - 1 })
        #expect(Backups.hasRoomForBackup(home.paths) { _ in nil }, "sem leitura do espaço livre, segue como antes")
    }

    @Test func freeSpaceIsReadFromTheBackupsVolume() throws {
        let home = try TempHome(); defer { home.remove() }
        try home.paths.createDirectories()
        #expect((Backups.availableBytes(home.paths.backupsDirectory) ?? 0) > 0)
    }
}
