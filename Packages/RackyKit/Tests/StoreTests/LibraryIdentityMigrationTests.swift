import Foundation
import GRDB
import Testing
@testable import RackyStore

/// `v12_library_identity` (docs/design/library.md §2.9): `catalog_item` recriada para aceitar `cursor` e `builtin`, com as colunas da
/// identidade (caminho real, carimbo, hashes, origem), sem perder linha; `library_choice` nova.
@Suite struct LibraryIdentityMigrationTests {
    private let upToV11 = Array(StoreMigrations.all.prefix { $0.id != "v12_library_identity" })

    @Test func migratesFromV11KeepingEveryCatalogRowAndItsIndex() async throws {
        let home = try TempHome(); defer { home.remove() }
        let before = try await home.openStore(day: 0, migrations: upToV11)
        try await before.write { db in
            try db.execute(sql: """
                INSERT INTO catalog_item(id, source, kind, path, name, description, content_hash, clients_json, discovered_at, missing_at,
                                         scope, mtime, frontmatter_json, parse_error, shadowed_by)
                VALUES ('c1','claude','skill','/h/.claude/skills/a/SKILL.md','a','desc','abc','["claude"]',1,NULL,'user',5,'{"name":"a"}',NULL,NULL),
                       ('c2','codex','agent','/h/.codex/agents/b.toml','b',NULL,NULL,'["codex"]',2,9,'user',NULL,NULL,'bad','c1')
                """)
        }
        try await before.close()

        let after = try await home.openStore(day: 1)
        let mode = await after.mode
        #expect(mode == .readWrite && after.openNotices.isEmpty)
        let rows = try await after.catalogItems(includeMissing: true)
        #expect(rows.map(\.id) == ["c2", "c1"] || rows.map(\.id) == ["c1", "c2"])
        let a = try #require(rows.first { $0.id == "c1" })
        #expect(a.name == "a" && a.description == "desc" && a.contentHash == "abc" && a.clients == ["claude"] && a.scope == "user")
        #expect(a.frontmatterJSON == #"{"name":"a"}"# && a.mtime != nil && a.realPath == nil && a.treeHash == nil && a.provenanceJSON == nil)
        let b = try #require(rows.first { $0.id == "c2" })
        #expect(b.missingAt != nil && b.parseError == "bad" && b.shadowedBy == "c1")
        try await after.read { db in
            let indexes = try String.fetchAll(db, sql: "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'catalog_item' ORDER BY name")
            #expect(indexes.contains("catalog_item_name") && indexes.contains("catalog_item_real_path"))
            #expect(try String.fetchAll(db, sql: "SELECT name FROM sqlite_master WHERE name = 'catalog_item_v12'").isEmpty)
            #expect(try Int.fetchOne(db, sql: "SELECT count(*) FROM library_choice") == 0)
        }
        try await after.close()
        #expect(home.backups.filter { $0.hasPrefix("pre-migration-v12_library_identity-") }.count == 1, "backup antes de migrar")
    }

    @Test func newSourcesAndScopesAreAcceptedAndBadOnesStillRejected() async throws {
        let home = try TempHome(); defer { home.remove() }
        let store = try await home.openStore()
        try await store.write { db in
            try db.execute(sql: "INSERT INTO catalog_item(id, source, kind, path, name, discovered_at, scope) VALUES ('x','cursor','skill','/p','n',1,'builtin')")
        }
        await #expect(throws: DatabaseError.self) {
            try await store.write { db in
                try db.execute(sql: "INSERT INTO catalog_item(id, source, kind, path, name, discovered_at) VALUES ('y','gemini','skill','/p','n',1)")
            }
        }
        await #expect(throws: DatabaseError.self) {
            try await store.write { db in
                try db.execute(sql: "INSERT INTO catalog_item(id, source, kind, path, name, discovered_at, provenance_json) VALUES ('z','claude','skill','/p','n',1,'{bad')")
            }
        }
        try await store.close()
    }

    @Test func reconcileStoresTheIdentityColumnsAndRewritesOnlyWhatChanged() async throws {
        let home = try TempHome(); defer { home.remove() }
        let store = try await home.openStore()
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        var row = CatalogRow(id: "s1", source: "cursor", kind: "skill", scope: "user", path: "/h/.cursor/skills/x/SKILL.md", name: "x",
                             description: "d", contentHash: "c", clients: ["cursor"], mtime: now, frontmatterJSON: nil, parseError: nil,
                             discoveredAt: now, realPath: "/h/.claude/skills/x", size: 42, treeStamp: "2:42:1", treeHash: "t", bodyHash: "b",
                             metaHash: "m", provenanceJSON: #"{"source":"acme/skills"}"#)
        #expect(try await store.reconcileCatalog([row], at: now).added == ["s1"])
        #expect(try await store.catalogItems() == [row])
        #expect(try await store.reconcileCatalog([row], at: now).isEmpty, "nada mudou: nada reescrito")
        row.bodyHash = "b2"; row.treeHash = "t2"; row.treeStamp = "2:43:2"
        #expect(try await store.reconcileCatalog([row], at: now).changed == ["s1"])
        #expect(try await store.catalogItems().first?.bodyHash == "b2")

        try await store.setLibraryChoice(entityKey: "skill:x", copyID: "s1", at: now)
        #expect(try await store.libraryChoices() == ["skill:x": "s1"])
        try await store.setLibraryChoice(entityKey: "skill:x", copyID: nil, at: now)
        #expect(try await store.libraryChoices().isEmpty)
        try await store.close()
    }
}
