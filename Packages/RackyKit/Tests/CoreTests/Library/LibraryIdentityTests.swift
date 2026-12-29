import Foundation
import RackyPlatform
import RackyStore
import Testing

@testable import RackyCore

// Passo 1 da Library nova (docs/design/library.md §2.2, §4): pastas do Cursor e do OpenCode, symlink = mesma cópia, identidade pelo
// nome do frontmatter, os quatro estados e os logos acesos pela tabela de pastas. Tudo em home temporário com nomes inventados.

private func skill(_ name: String, description: String = "Does a thing", body: String) -> String {
    "---\nname: \(name)\ndescription: \(description)\n---\n\(body)\n"
}

private let tenSteps = (1 ... 10).map { "Step \($0): do the part number \($0) carefully." }.joined(separator: "\n")

private func link(_ f: CatalogFixture, _ at: String, to target: String) throws {
    let url = f.home.appendingPathComponent(at)
    try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
    try FileManager.default.createSymbolicLink(at: url, withDestinationURL: f.home.appendingPathComponent(target))
}

private func entities(_ f: CatalogFixture, projects: [URL] = []) -> [LibraryEntity] {
    LibraryIdentity.items(from: LibraryIndex.items(from: CatalogScanner.scan(CatalogRoots(home: f.home, projectRoots: projects)).items))
}

@Suite struct ToolFoldersTests {
    @Test func eachToolLightsOnlyForTheFoldersItReads() {
        let home = URL(fileURLWithPath: "/h", isDirectory: true)
        let roots = CatalogRoots(home: home, projectRoots: [URL(fileURLWithPath: "/repo", isDirectory: true)])
        func reach(_ p: String) -> Set<LibraryTool> { ToolFolders.reach(of: p, roots: roots) }
        #expect(reach("/h/.claude/skills/x/SKILL.md") == [.claude, .cursor, .opencode])
        #expect(reach("/h/.agents/skills/x/SKILL.md") == [.codex, .cursor, .opencode])
        #expect(reach("/h/.codex/skills/x/SKILL.md") == [.codex, .cursor])
        #expect(reach("/h/.codex/skills/.system/x/SKILL.md") == [.codex], "a pasta mais específica vence")
        #expect(reach("/h/.cursor/skills/x/SKILL.md") == [.cursor])
        #expect(reach("/h/.cursor/skills-cursor/x/SKILL.md") == [.cursor])
        #expect(reach("/h/.config/opencode/skills/x/SKILL.md") == [.opencode])
        #expect(reach("/h/.claude/agents/a.md") == [.claude])
        #expect(reach("/repo/.claude/agents/a.md") == [.claude, .cursor])
        #expect(reach("/repo/.agents/skills/x/SKILL.md") == [.codex, .cursor, .opencode])
        #expect(reach("/h/elsewhere/x/SKILL.md").isEmpty)
    }

    @Test func theWatchCoversSkillAndAgentFoldersButNotTheWholeToolFolders() {
        let roots = CatalogRoots(home: URL(fileURLWithPath: "/h", isDirectory: true))
        let paths = roots.watchedPaths
        #expect(paths.contains("/h/.claude/skills") && paths.contains("/h/.cursor/skills") && paths.contains("/h/.config/opencode/skills"))
        #expect(paths.contains("/h/.agents/.skill-lock.json") && paths.contains("/h/.claude/plugins/installed_plugins.json"))
        #expect(!paths.contains("/h/.claude") && !paths.contains("/h/.codex") && !paths.contains("/h/.cursor"))
        #expect(!paths.contains { $0.hasSuffix(".md") }, "CLAUDE.md e AGENTS.md não são observados")
    }
}

@Suite struct CatalogIdentityScanTests {
    @Test func readsCursorAndOpenCodeFoldersBuiltInsAndTheLockProvenance() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".cursor/skills/cursor-only/SKILL.md", skill("cursor-only", body: "x"))
        try f.write(".cursor/agents/cursor-agent.md", "---\nname: cursor-agent\ndescription: An agent for Cursor\n---\nHi\n")
        try f.write(".cursor/skills-cursor/bundled/SKILL.md", skill("bundled", body: "x"))
        try f.write(".codex/skills/.system/creator/SKILL.md", skill("creator", body: "x"))
        try f.write(".config/opencode/skills/oc-only/SKILL.md", skill("oc-only", body: "x"))
        try f.write(".agents/skills/fetched/SKILL.md", skill("fetched", body: "x"))
        try f.write(".agents/.skill-lock.json", #"{"version":3,"skills":{"fetched":{"source":"acme/agent-skills","sourceType":"github","sourceUrl":"https://github.com/acme/agent-skills.git","skillPath":"skills/fetched/SKILL.md","skillFolderHash":"abc","installedAt":"2026-11-01T00:00:00Z","updatedAt":"2026-11-02T00:00:00Z"}},"dismissed":{}}"#)
        let scan = CatalogScanner.scan(CatalogRoots(home: f.home))
        func row(_ name: String) throws -> CatalogRow { try #require(scan.items.first { $0.name == name }) }
        #expect(try row("cursor-only").source == "cursor" && row("cursor-only").clients == ["cursor"])
        #expect(try row("cursor-agent").kind == "agent" && row("cursor-agent").clients == ["cursor"])
        #expect(try row("bundled").scope == "builtin" && row("creator").scope == "builtin" && row("creator").clients == ["codex"])
        #expect(try row("oc-only").clients == ["opencode"])
        let provenance = try #require(SkillProvenance(json: try row("fetched").provenanceJSON))
        #expect(provenance.source == "acme/agent-skills" && provenance.summary == "acme/agent-skills on GitHub")
        #expect(try row("cursor-only").provenanceJSON == nil, "o lock só fala de ~/.agents/skills")
    }

    @Test func identityUsesTheFrontmatterNameNotTheFolderName() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".claude/skills/folder-name/SKILL.md", skill("front-name", body: tenSteps))
        try f.write(".agents/skills/front-name/SKILL.md", skill("front-name", body: tenSteps))
        let items = entities(f).filter { $0.kind == .skill }
        #expect(items.map(\.name) == ["front-name"] && items.first?.copies.count == 2 && items.first?.state == .inSync)
    }

    @Test func agentsAndSkillsWithTheSameNameStayApart() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".claude/skills/reviewer/SKILL.md", skill("reviewer", body: "Review as a skill."))
        try f.write(".claude/agents/reviewer.md", "---\nname: reviewer\ndescription: Reviews\n---\nReview as an agent.\n")
        let items = entities(f)
        #expect(items.filter { $0.name == "reviewer" }.map(\.kind).sorted { $0.rawValue < $1.rawValue } == [.agent, .skill])
    }

    @Test func symlinksToTheSameFolderAreOneCopyAndLightEveryToolThatReadsThem() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".claude/skills/shared/SKILL.md", skill("shared", body: tenSteps))
        try f.write(".claude/skills/shared/references/notes.md", "notes\n")
        try link(f, ".cursor/skills/shared", to: ".claude/skills/shared")
        try link(f, ".config/opencode/skills/shared", to: ".claude/skills/shared")
        let scan = CatalogScanner.scan(CatalogRoots(home: f.home))
        let rows = scan.items.filter { $0.name == "shared" }
        #expect(rows.count == 3 && Set(rows.compactMap(\.realPath)).count == 1, "três caminhos, uma pasta real")
        let item = try #require(entities(f).first { $0.name == "shared" })
        #expect(item.copies.count == 1 && item.state == .inSync && item.reach == [.claude, .cursor, .opencode])
        let copy = try #require(item.copies.first)
        #expect(copy.representative.path.contains("/.claude/skills/") && copy.linkedPaths.count == 2, "a pasta de verdade é a principal")
        #expect(item.copies(readBy: .cursor).count == 1, "o Cursor vê a mesma pasta por dois caminhos: uma cópia")
    }

    @Test func aPhysicalCopyInAnotherFolderIsASecondCopyOfTheSameItem() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".claude/skills/twin/SKILL.md", skill("twin", body: tenSteps))
        try f.write(".agents/skills/twin/SKILL.md", skill("twin", body: tenSteps))
        let item = try #require(entities(f).first { $0.name == "twin" })
        #expect(item.copies.count == 2 && item.state == .inSync && !item.needsAttention)
        #expect(item.reach == [.claude, .codex, .cursor, .opencode])
        #expect(item.copies(readBy: .cursor).count == 2 && item.copies(readBy: .claude).count == 1)
        #expect(item.primary.category == .agents, "em sincronia, ~/.agents vence ~/.claude")
    }

    @Test func rescanReusesUnchangedFoldersAndRereadsOnlyTheEditedOne() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".claude/skills/a/SKILL.md", skill("a", body: "one"))
        try f.write(".claude/skills/b/SKILL.md", skill("b", body: "two"))
        let roots = CatalogRoots(home: f.home)
        let first = CatalogScanner.scan(roots)
        // Uma linha anterior com um hash "plantado": se a varredura reaproveitar, o valor plantado continua.
        var planted = first.items
        for i in planted.indices { planted[i].treeHash = "planted-\(planted[i].name)" }
        let again = CatalogScanner.scan(roots, previous: planted)
        #expect(again.items.map(\.treeHash) == ["planted-a", "planted-b"], "nada mudou: nenhum arquivo relido")
        try f.write(".claude/skills/b/references/extra.md", "new file\n")
        let edited = CatalogScanner.scan(roots, previous: planted)
        #expect(edited.items.first { $0.name == "a" }?.treeHash == "planted-a")
        let b = try #require(edited.items.first { $0.name == "b" })
        #expect(b.treeHash != "planted-b" && b.treeHash == CatalogScanner.scan(roots).items.first { $0.name == "b" }?.treeHash)
        #expect(b.bodyHash == first.items.first { $0.name == "b" }?.bodyHash, "arquivo de apoio novo não muda o corpo")
    }

    @Test func scanningCursorAndOpenCodeNeverWrites() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.populate()
        try f.write(".cursor/skills/c/SKILL.md", skill("c", body: "x"))
        try link(f, ".config/opencode/skills/c", to: ".cursor/skills/c")
        let before = f.fingerprint()
        _ = entities(f, projects: [f.project])
        #expect(f.fingerprint() == before)
    }
}

@Suite struct LibraryIdentityTests {
    private func pair(_ f: CatalogFixture, claude: String, agents: String) throws -> LibraryEntity? {
        try f.write(".claude/skills/pair/SKILL.md", claude)
        try f.write(".agents/skills/pair/SKILL.md", agents)
        return entities(f).first { $0.name == "pair" }
    }

    @Test func identicalCopiesAreInSync() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        let item = try #require(try pair(f, claude: skill("pair", body: tenSteps), agents: skill("pair", body: tenSteps)))
        #expect(item.state == .inSync && item.copies.allSatisfy { $0.state == .inSync })
    }

    @Test func onlyTheDescriptionDiffersIsMetaDiffersWithoutTheDot() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        let item = try #require(try pair(f, claude: skill("pair", description: "Old words", body: tenSteps), agents: skill("pair", description: "New words", body: tenSteps)))
        #expect(item.state == .metaDiffers && !item.needsAttention && item.clashesWith.isEmpty)
    }

    @Test func trailingSpaceAndLineEndingsAloneAreMetaDiffers() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        let spaced = skill("pair", body: tenSteps.replacingOccurrences(of: "\n", with: "   \r\n") + "\n\n\n")
        let item = try #require(try pair(f, claude: skill("pair", body: tenSteps), agents: spaced))
        #expect(item.state == .metaDiffers && !item.needsAttention)
    }

    @Test func aSupportingFileAloneIsMetaDiffers() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".agents/skills/pair/scripts/run.sh", "echo hi\n")
        let item = try #require(try pair(f, claude: skill("pair", body: tenSteps), agents: skill("pair", body: tenSteps)))
        #expect(item.state == .metaDiffers)
    }

    @Test func editedInstructionsWithMostLinesSharedDifferAndLightTheDot() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        let edited = tenSteps.replacingOccurrences(of: "Step 3: do the part number 3 carefully.", with: "Step 3: skip this part.")
        let item = try #require(try pair(f, claude: skill("pair", body: tenSteps), agents: skill("pair", body: edited)))
        #expect(item.state == .differs && item.needsAttention && item.clashesWith.isEmpty && item.copies.count == 2)
        #expect(item.copies.filter { $0.state == .differs }.count == 1)
    }

    @Test func lessThanHalfInCommonIsAClashAndBecomesTwoItems() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        let other = (1 ... 10).map { "Totally different line \($0)." }.joined(separator: "\n")
        try f.write(".claude/skills/pair/SKILL.md", skill("pair", body: tenSteps))
        try f.write(".agents/skills/pair/SKILL.md", skill("pair", body: other))
        let items = entities(f).filter { $0.name == "pair" }
        #expect(items.count == 2 && items.allSatisfy { $0.needsAttention && $0.clashesWith.count == 1 && $0.copies.count == 1 })
        #expect(Set(items.map(\.key)).count == 1, "a mesma chave: as duas brigam pelo nome")
        #expect(Set(items.map(\.id)).count == 2)
    }

    @Test func agentMarkdownAndTomlAreComparedByTheirParsedFields() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".claude/agents/porter.md", "---\nname: porter\ndescription: Moves files\n---\n\(tenSteps)\n")
        try f.write(".codex/agents/porter.toml", "name = \"porter\"\ndescription = \"Moves files\"\ndeveloper_instructions = \"\"\"\n\(tenSteps)\n\"\"\"\n")
        let item = try #require(entities(f).first { $0.name == "porter" })
        #expect(item.copies.count == 2 && item.state == .metaDiffers, "mesmas instruções em formatos diferentes")
        #expect(item.reach == [.claude, .codex])
    }

    @Test func theNewestCopyIsTheMainOneWhenTheyDiffer() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        let edited = tenSteps + "\nStep 11: one more."
        let old = try f.write(".agents/skills/pair/SKILL.md", skill("pair", body: tenSteps))
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: -86_400)], ofItemAtPath: old.path)
        try f.write(".claude/skills/pair/SKILL.md", skill("pair", body: edited))
        let item = try #require(entities(f).first { $0.name == "pair" })
        #expect(item.state == .differs && item.primary.category == .claude)
    }

    @Test func theUsersChoiceWinsOverTheNewestCopy() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".agents/skills/pair/SKILL.md", skill("pair", body: tenSteps))
        try f.write(".claude/skills/pair/SKILL.md", skill("pair", body: tenSteps + "\nStep 11."))
        let entries = LibraryIndex.items(from: CatalogScanner.scan(CatalogRoots(home: f.home)).items)
        let agentsCopy = try #require(entries.first { $0.category == .agents })
        let item = try #require(LibraryIdentity.items(from: entries, choices: ["skill:pair": agentsCopy.id]).first)
        #expect(item.primary.id == agentsCopy.id)
    }

    @Test func aRackyAgentIsTheMainCopyAndNeverSplitsOff() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".claude/agents/scout.md", "---\nname: scout\ndescription: Finds\n---\n\((1 ... 10).map { "Claude line \($0)" }.joined(separator: "\n"))\n")
        let rackyFile = try f.write("racky/agents/scout/agent.md", "---\nname: scout\ndescription: Finds\n---\nSomething else entirely.\n")
        let racky = LibraryEntry(id: "racky:scout", kind: .agent, name: "scout", path: rackyFile.path, category: .racky, source: "racky", scope: "racky",
                                 clients: [.claude, .codex, .opencode])
        let entries = LibraryIndex.items(from: CatalogScanner.scan(CatalogRoots(home: f.home)).items) + [LibraryIdentity.fingerprinted(racky)]
        let items = LibraryIdentity.items(from: entries).filter { $0.name == "scout" }
        #expect(items.count == 1 && items.first?.primary.category == .racky && items.first?.state == .differs)
        #expect(items.first?.reach == [.claude, .codex, .opencode])
    }

    @Test func projectItemsStayPerRepositoryAndBuiltInsStayApart() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".claude/skills/same/SKILL.md", skill("same", body: tenSteps))
        try f.write(".claude/skills/same/SKILL.md", skill("same", body: tenSteps), under: f.project)
        try f.write(".cursor/skills-cursor/same/SKILL.md", skill("same", body: tenSteps))
        let items = entities(f, projects: [f.project]).filter { $0.name == "same" }
        #expect(items.count == 3 && Set(items.map(\.category)) == [.claude, .project, .builtin])
    }

    @Test func sharedRatioCountsTheLongestCommonRun() {
        #expect(LibraryBody.sharedRatio([], []) == 1)
        #expect(LibraryBody.sharedRatio(["a", "b", "c", "d"], ["a", "b", "x", "d"]) == 0.75)
        #expect(LibraryBody.sharedRatio(["a", "b"], ["c", "d", "e"]) == 0)
        #expect(LibraryBody.lines("\n\n  one  \r\ntwo\t\n\n") == ["  one", "two"])
    }

    @Test func searchIsOnePassOverPrecomputedTextAndSourcesCountItemsNotFolders() throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.write(".claude/skills/twin/SKILL.md", skill("twin", description: "Formats invoices", body: tenSteps))
        try f.write(".agents/skills/twin/SKILL.md", skill("twin", description: "Formats invoices", body: tenSteps))
        try f.write(".cursor/skills/solo/SKILL.md", skill("solo", description: "Cursor only", body: "x"))
        let items = entities(f)
        #expect(LibraryIndex.visible(items, kind: .skill, category: nil, query: "INVOICES").map(\.name) == ["twin"])
        #expect(LibraryIndex.visible(items, kind: .skill, category: .cursor, query: "").map(\.name) == ["solo"])
        #expect(LibraryIndex.visible(items, kind: .skill, category: .claude, query: "").map(\.name) == ["twin"])
        #expect(LibraryIndex.counts(items, kind: .skill) == [.claude: 1, .agents: 1, .cursor: 1])
    }
}

/// O watch novo: um stream FSEvents só nas pastas de skill e agente, uma varredura por rajada, e nenhuma varredura ao abrir.
@Suite(.serialized) struct LibraryWatchTests {
    private func open(_ f: CatalogFixture) async throws -> (RackyStore, CatalogService) {
        let store = try await RackyStore.open(paths: StorePaths(root: f.base.appendingPathComponent("ab", isDirectory: true)))
        return (store, CatalogService(store: store, roots: CatalogRoots(home: f.home), debounce: .milliseconds(300)))
    }

    private func settle(_ service: CatalogService, for wait: Duration = .milliseconds(1500)) async throws -> Int {
        try await Task.sleep(for: wait)
        return await service.scanCount
    }

    @Test func churnInTheToolFoldersOutsideSkillsAndAgentsDoesNotRescan() async throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.populate()
        try f.write(".cursor/skills/c/SKILL.md", skill("c", body: "x"))
        let (store, service) = try await open(f)
        _ = try await service.startWatching()
        let afterStart = await service.scanCount
        #expect(afterStart == 1)
        // O que os CLIs escrevem o tempo todo: histórico, logs, sessões, locks.
        try f.write(".claude/history.jsonl", "{\"n\":1}\n")
        try f.write(".claude/projects/p/session.jsonl", "{}\n")
        try f.write(".codex/log/codex-tui.log", "line\n")
        try f.write(".cursor/projects/p/state.json", "{}\n")
        #expect(try await settle(service) == afterStart, "nenhuma varredura por arquivo fora das pastas de skill e agente")
        let observed = await service.observedPaths
        #expect(!observed.contains { $0.hasSuffix("/home/.claude") || $0.hasSuffix("/home/.codex") })
        await service.stopWatching()
        try await store.close()
    }

    @Test func aBurstOfEditsInASkillFolderIsOneScan() async throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.populate()
        let (store, service) = try await open(f)
        let changes = try await service.startWatching()
        let before = await service.scanCount
        for n in 0 ..< 5 { try f.write(".claude/skills/burst/file\(n).md", "\(n)\n") }
        try f.write(".claude/skills/burst/SKILL.md", skill("burst", body: "x"))
        var got: CatalogDiff?
        for await diff in changes where !diff.added.isEmpty { got = diff; break }
        #expect(got?.added.count == 1)
        #expect(try await settle(service, for: .milliseconds(800)) == before + 1, "uma varredura para a rajada inteira")
        await service.stopWatching()
        try await store.close()
    }

    @Test func aSkillFolderCreatedAfterTheWatchStartedIsSeen() async throws {
        let f = try CatalogFixture(); defer { f.remove() }
        let (store, service) = try await open(f)   // nenhuma pasta de skill existe ainda
        let changes = try await service.startWatching()
        try f.write(".config/opencode/skills/late/SKILL.md", skill("late", body: "x"))
        let deadline = ContinuousClock.now + .seconds(5)
        var seen = false
        while ContinuousClock.now < deadline, !seen {
            seen = try await store.catalogItems().contains { $0.name == "late" }
            if !seen { try await Task.sleep(for: .milliseconds(100)) }
        }
        #expect(seen, "o FSEvents avisa de uma pasta da tabela que ainda não existia")
        _ = changes
        await service.stopWatching()
        try await store.close()
    }

    @Test func reopeningWithTheSameProjectsDoesNotScan() async throws {
        let f = try CatalogFixture(); defer { f.remove() }
        try f.populate()
        let (store, service) = try await open(f)
        _ = try await service.startWatching()
        let count = await service.scanCount
        #expect(await service.updateProjectRoots([]) == false)
        #expect(await service.scanCount == count, "abrir a Library lê o índice, não varre")
        #expect(await service.updateProjectRoots([f.project]) == true)
        let end = ContinuousClock.now + .seconds(30)
        while await service.scanCount == count, .now < end { try await Task.sleep(for: .milliseconds(20)) }
        #expect(try await settle(service, for: .milliseconds(500)) == count + 1, "projeto novo: uma varredura em segundo plano")
        await service.stopWatching()
        try await store.close()
    }
}
