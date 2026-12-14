import RackyPlatform
import Foundation
import GRDB

/// Backups, verificação de integridade e recuperação (08 AR-321, AR-330, AR-331).
enum Backups {
    /// 3 e 3 (eram 7 e 5): com os datasets no mesmo arquivo um banco de 1,1 GB ocupava até ~13 GB de backups.
    static let dailyKeep = 3
    static let preMigrationKeep = 3
    private static let log = LogFacade(.app, category: "store")

    // MARK: Assinatura do arquivo

    /// Tamanho e data de modificação (ns) de um arquivo. Leituras não mudam nenhum dos dois; uma escrita muda o `-wal` e, no
    /// checkpoint, o arquivo principal. (O contador de mudanças do cabeçalho não serve: em WAL o SQLite não o atualiza a cada
    /// transação; e `data_version` só vale dentro de uma conexão.)
    struct FileSignature: Codable, Equatable, Sendable {
        var size: Int64
        var modifiedNanos: Int64
    }

    static func signature(_ path: String) -> FileSignature? {
        var info = stat()
        guard stat(path, &info) == 0 else { return nil }
        let nanos = Int64(info.st_mtimespec.tv_sec) * 1_000_000_000 + Int64(info.st_mtimespec.tv_nsec)
        return FileSignature(size: Int64(info.st_size), modifiedNanos: nanos)
    }

    /// `-wal` ausente ou vazio: tudo o que foi gravado está no arquivo principal.
    static func walIsEmpty(_ paths: StorePaths) -> Bool { (signature(paths.databaseFile.path + "-wal")?.size ?? 0) == 0 }

    // MARK: Fechamento limpo (AR-331)

    /// Depois de fechar o banco sem erro: grava a assinatura do arquivo. Com `-wal` sobrando (outra conexão aberta) não grava.
    static func recordCleanClose(_ paths: StorePaths) {
        guard walIsEmpty(paths), let current = signature(paths.databaseFile.path),
              let data = try? JSONEncoder().encode(current) else { return }
        let url = paths.cleanCloseFile
        guard FileManager.default.createFile(atPath: url.path, contents: data, attributes: [.posixPermissions: 0o600]) else { return }
    }

    /// No boot: lê e apaga a marca (um crash depois disto deixa o próximo boot sem ela). `true` só se o arquivo continua
    /// exatamente como foi fechado: mesmo tamanho, mesma data de modificação e sem `-wal` pendente.
    static func takeCleanClose(_ paths: StorePaths) -> Bool {
        let url = paths.cleanCloseFile
        defer { unlink(url.path) }
        guard let data = try? Data(contentsOf: url), let recorded = try? JSONDecoder().decode(FileSignature.self, from: data) else {
            return false
        }
        return walIsEmpty(paths) && signature(paths.databaseFile.path) == recorded
    }

    // MARK: Espaço em disco

    /// Bytes livres para o usuário no volume de `url` (`statfs`), ou `nil` se não deu para ler.
    static func availableBytes(_ url: URL) -> Int64? {
        var info = statfs()
        guard statfs(url.path, &info) == 0 else { return nil }
        return Int64(info.f_bavail) * Int64(info.f_bsize)
    }

    /// Cabe mais uma cópia e ainda sobra o dobro do banco? Sem leitura do espaço livre, segue (como antes).
    static func hasRoomForBackup(_ paths: StorePaths, freeBytes: (URL) -> Int64?) -> Bool {
        let size = (signature(paths.databaseFile.path)?.size ?? 0) + (signature(paths.databaseFile.path + "-wal")?.size ?? 0)
        guard let free = freeBytes(paths.backupsDirectory) else { return true }
        return free - size >= 2 * size
    }

    static func isDamage(_ error: Error) -> Bool {
        guard let e = error as? DatabaseError else { return false }
        return e.resultCode == .SQLITE_CORRUPT || e.resultCode == .SQLITE_NOTADB
    }

    /// Conexão de leitura. Um banco em modo WAL sem `-shm` não abre com `readonly` (CANTOPEN); nesse caso usa uma conexão
    /// comum, que o chamador nunca usa para escrever (o `mode` do store barra as escritas).
    static func readerQueue(_ url: URL) throws -> DatabaseQueue {
        var config = Configuration()
        config.readonly = true
        do {
            return try DatabaseQueue(path: url.path, configuration: config)
        } catch let error as DatabaseError where error.resultCode == .SQLITE_CANTOPEN {
            return try DatabaseQueue(path: url.path)
        }
    }

    /// `true` se o arquivo abre e `check` devolve "ok". Só danos de arquivo contam como falha; outros erros propagam.
    static func passes(_ url: URL, pragma: String) throws -> Bool {
        do {
            let queue = try readerQueue(url)
            defer { try? queue.close() }
            let rows = try queue.read { try String.fetchAll($0, sql: "PRAGMA \(pragma)") }
            return rows == ["ok"]
        } catch {
            if isDamage(error) { return false }
            throw error
        }
    }

    static func stamp(_ date: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "yyyyMMdd'T'HHmmssSSS'Z'"
        return f.string(from: date)
    }

    static func dayStamp(_ date: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyyMMdd"
        return f.string(from: date)
    }

    static func vacuumInto(_ writer: any DatabaseWriter, to url: URL) throws {
        try writer.writeWithoutTransaction { db in
            try db.execute(sql: "VACUUM INTO ?", arguments: [url.path])
        }
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }

    static func files(in dir: URL, prefix: String) -> [(url: URL, modified: Date)] {
        let urls = (try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: [.contentModificationDateKey])) ?? []
        return urls
            .filter { $0.lastPathComponent.hasPrefix(prefix) && $0.pathExtension == "sqlite" }
            .map { ($0, (try? $0.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast) }
            .sorted { $0.modified > $1.modified }
    }

    static func prune(_ dir: URL, prefix: String, keep: Int) {
        for old in files(in: dir, prefix: prefix).dropFirst(keep) { try? FileManager.default.removeItem(at: old.url) }
    }

    /// Marca "nada foi gravado desde o backup diário X" (`backups/last-daily`, com o nome do backup). A primeira escrita de
    /// dados depois dele a apaga (`RackyStore.write`), assim como migrações e recuperação. A assinatura do arquivo não serve para
    /// isso: o GRDB cria e apaga uma tabela a cada abertura do pool (grdb_issue_102), e o arquivo muda sem mudar nada.
    static func forgetUnchangedSinceDaily(_ paths: StorePaths) { unlink(paths.dailyStateFile.path) }

    /// Backup diário (`daily-YYYYMMDD.sqlite`), no máximo um por dia; mantém os 3 mais novos. Não copia se nada mudou desde o
    /// último (o backup de antes ainda existe e o banco tem a mesma assinatura), nem se faltaria disco (sobra < 2× o banco).
    @discardableResult
    static func dailyIfNeeded(
        _ writer: any DatabaseWriter, paths: StorePaths, now: Date, freeBytes: (URL) -> Int64? = availableBytes,
        lowDisk: () -> Void = {}
    ) throws -> URL? {
        let target = paths.backupsDirectory.appendingPathComponent("daily-\(dayStamp(now)).sqlite")
        guard !FileManager.default.fileExists(atPath: target.path) else { return nil }
        if let last = try? String(contentsOf: paths.dailyStateFile, encoding: .utf8), !last.isEmpty,
           FileManager.default.fileExists(atPath: paths.backupsDirectory.appendingPathComponent(last).path) {
            return nil
        }
        guard hasRoomForBackup(paths, freeBytes: freeBytes) else {
            log.publicError("daily backup skipped: less than twice the database size would be left on disk")
            lowDisk()
            return nil
        }
        forgetUnchangedSinceDaily(paths)
        try vacuumInto(writer, to: target)
        prune(paths.backupsDirectory, prefix: "daily-", keep: dailyKeep)
        FileManager.default.createFile(atPath: paths.dailyStateFile.path, contents: Data(target.lastPathComponent.utf8),
                                       attributes: [.posixPermissions: 0o600])
        return target
    }

    /// Backup antes de aplicar migrações pendentes; mantém os 3 mais novos. Sem disco (sobra < 2× o banco) a migração segue sem
    /// ele, com aviso no log.
    @discardableResult
    static func preMigration(
        _ writer: any DatabaseWriter, paths: StorePaths, migrationID: String, now: Date, freeBytes: (URL) -> Int64? = availableBytes,
        lowDisk: () -> Void = {}
    ) throws -> URL? {
        guard hasRoomForBackup(paths, freeBytes: freeBytes) else {
            log.publicError("pre-migration backup skipped: less than twice the database size would be left on disk")
            lowDisk()
            return nil
        }
        let target = paths.backupsDirectory.appendingPathComponent("pre-migration-\(migrationID)-\(stamp(now)).sqlite")
        try vacuumInto(writer, to: target)
        prune(paths.backupsDirectory, prefix: "pre-migration-", keep: preMigrationKeep)
        return target
    }

    static func newestPreMigration(_ paths: StorePaths) -> URL? {
        files(in: paths.backupsDirectory, prefix: "pre-migration-").first?.url
    }

    /// Mais novo backup (diário ou pré-migração) que passa em `integrity_check`.
    static func newestValid(_ paths: StorePaths) throws -> (url: URL, modified: Date)? {
        let all = (files(in: paths.backupsDirectory, prefix: "daily-") + files(in: paths.backupsDirectory, prefix: "pre-migration-"))
            .sorted { $0.modified > $1.modified }
        for candidate in all where try passes(candidate.url, pragma: "integrity_check") { return candidate }
        return nil
    }

    /// Move `racky.sqlite*` para `db/corrupt-<ts>/` e restaura o backup válido mais novo (ou deixa vazio).
    static func recover(_ paths: StorePaths, now: Date) throws -> StoreNotice {
        let fm = FileManager.default
        forgetUnchangedSinceDaily(paths)
        let corruptDir = paths.corruptDirectory(stamp: stamp(now))
        try fm.createDirectory(at: corruptDir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        for suffix in ["", "-wal", "-shm"] {
            let src = URL(fileURLWithPath: paths.databaseFile.path + suffix)
            if fm.fileExists(atPath: src.path) {
                try fm.moveItem(at: src, to: corruptDir.appendingPathComponent(src.lastPathComponent))
            }
        }
        let movedFile = corruptDir.appendingPathComponent(paths.databaseFile.lastPathComponent)
        if let backup = try newestValid(paths) {
            try fm.copyItem(at: backup.url, to: paths.databaseFile)
            try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: paths.databaseFile.path)
            return .restoredFromBackup(backupDate: backup.modified, corruptPath: movedFile)
        }
        return .recoveredEmpty(corruptPath: movedFile)
    }
}
