import Darwin
import Foundation
import RackyStore
import Testing

@testable import RackyCore

/// Biblioteca sintética do tamanho da meta (1.000 itens distintos, uma skill de 65 KB) no padrão real de duplicação: cópia física
/// em `~/.claude/skills`, outra igual em `~/.agents/skills` e symlinks em `~/.cursor/skills` e `~/.config/opencode/skills`.
/// Todos os nomes são inventados. Quem cria a pasta apaga a pasta.
struct LibraryScaleFixture {
    static let uniqueClaude = 500, mirrored = 300, uniqueAgents = 300, agents = 200
    let base: URL
    var home: URL { base.appendingPathComponent("home", isDirectory: true) }
    var bigSkill: URL { home.appendingPathComponent(".claude/skills/skill-0000/SKILL.md") }

    init() throws {
        base = FileManager.default.temporaryDirectory.appendingPathComponent("racky-library-scale-\(UUID().uuidString)", isDirectory: true)
        let fm = FileManager.default
        func write(_ relative: String, _ text: String) throws {
            let url = home.appendingPathComponent(relative)
            try fm.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try Data(text.utf8).write(to: url)
        }
        func skill(_ n: Int, body: String? = nil) -> String {
            let text = body ?? (0 ..< 40).map { "Step \($0) of skill \(n): read the input, check the result, write it down." }.joined(separator: "\n")
            return "---\nname: skill-\(String(format: "%04d", n))\ndescription: Synthetic skill number \(n) for the library benchmark\n---\n# Skill \(n)\n\(text)\n"
        }
        // 65 KB: o maior SKILL.md medido no Mac do dono tinha esse tamanho.
        let big = (0 ..< 900).map { "Line \($0): a long instruction that keeps going so the file reaches sixty five kilobytes." }.joined(separator: "\n")
        for n in 0 ..< Self.uniqueClaude {
            let text = n == 0 ? skill(n, body: big) : skill(n)
            try write(".claude/skills/skill-\(String(format: "%04d", n))/SKILL.md", text)
            try write(".claude/skills/skill-\(String(format: "%04d", n))/references/notes.md", "notes for \(n)\n")
            if n < Self.mirrored {
                try write(".agents/skills/skill-\(String(format: "%04d", n))/SKILL.md", text)
                try write(".agents/skills/skill-\(String(format: "%04d", n))/references/notes.md", "notes for \(n)\n")
                for linkRoot in [".cursor/skills", ".config/opencode/skills"] {
                    let dir = home.appendingPathComponent(linkRoot, isDirectory: true)
                    try fm.createDirectory(at: dir, withIntermediateDirectories: true)
                    try fm.createSymbolicLink(at: dir.appendingPathComponent("skill-\(String(format: "%04d", n))"),
                                              withDestinationURL: home.appendingPathComponent(".claude/skills/skill-\(String(format: "%04d", n))"))
                }
            }
        }
        for n in Self.uniqueClaude ..< Self.uniqueClaude + Self.uniqueAgents {
            try write(".agents/skills/skill-\(String(format: "%04d", n))/SKILL.md", skill(n))
        }
        for n in 0 ..< Self.agents {
            try write(".claude/agents/agent-\(String(format: "%04d", n)).md",
                      "---\nname: agent-\(String(format: "%04d", n))\ndescription: Synthetic agent \(n) that reviews things\nmodel: sonnet\n---\nYou review things.\n")
        }
    }

    func remove() { try? FileManager.default.removeItem(at: base) }
}

enum BenchClock {
    static func ms(_ d: Duration) -> Double { Double(d.components.seconds) * 1000 + Double(d.components.attoseconds) / 1e15 }

    /// Mediana de `runs` execuções, em ms.
    static func median(_ runs: Int = 7, _ body: () -> Void) -> Double {
        let clock = ContinuousClock()
        var samples: [Double] = []
        for _ in 0 ..< runs {
            let t = clock.now
            body()
            samples.append(ms(clock.now - t))
        }
        return samples.sorted()[samples.count / 2]
    }

    static func say(_ label: String, _ value: Double, unit: String = "ms") {
        FileHandle.standardError.write(Data("MEASURE \(label.padding(toLength: 64, withPad: " ", startingAt: 0)) \(String(format: "%9.2f", value)) \(unit)\n".utf8))
    }

    /// Memória do processo como o Activity Monitor conta (`phys_footprint`), em MB.
    static func footprintMB() -> Double {
        var info = task_vm_info_data_t()
        var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<integer_t>.size)
        let result = withUnsafeMutablePointer(to: &info) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) { task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count) }
        }
        return result == KERN_SUCCESS ? Double(info.phys_footprint) / 1_048_576 : 0
    }
}

/// O caminho antigo da lista, como a view o fazia a cada tecla: `visibleItems` calculado (filtro + `mergedByName`) uma vez para
/// saber se está vazio, uma para o `ForEach`, uma por linha desenhada em `duplicateFolder` (~20 numa janela comum), e `counts`
/// sete vezes para as fontes presentes mais uma para o menu.
enum LegacyLibraryList {
    static func visible(_ items: [LibraryEntry], query: String) -> [LibraryEntry] {
        LibraryIndex.mergedByName(LibraryIndex.filter(items, kind: .skill, category: nil, query: query))
    }

    static func keystroke(_ items: [LibraryEntry], query: String, renderedRows: Int = 20) -> Int {
        var work = 0
        let list = visible(items, query: query)
        work += visible(items, query: query).isEmpty ? 0 : 1
        for item in list.prefix(renderedRows) {
            work += visible(items, query: query).contains(where: { $0.name == item.name && $0.id != item.id }) ? 1 : 0
        }
        for _ in 0 ..< LibraryCategory.allCases.count + 1 { work += LibraryIndex.counts(items, kind: .skill).count }
        return work + list.count
    }
}

/// Só roda com `RACKY_LIBRARY_BENCH=1`; só imprime (os números vão para o relatório). As metas com folga para o build de debug
/// estão em `LibraryPerformanceTests`, que roda sempre.
@Suite(.serialized, .enabled(if: ProcessInfo.processInfo.environment["RACKY_LIBRARY_BENCH"] == "1"))
struct LibraryScaleBench {
    @Test func measureScanListAndSelect() throws {
        let fixture = try LibraryScaleFixture(); defer { fixture.remove() }
        let memoryBefore = BenchClock.footprintMB()
        let roots = CatalogRoots(home: fixture.home)
        var scan = CatalogScanner.scan(roots)
        BenchClock.say("scan, cold (\(scan.items.count) rows)", BenchClock.median(3) { scan = CatalogScanner.scan(roots) })
        let previous = scan.items
        BenchClock.say("rescan, nothing changed (incremental)", BenchClock.median(3) { scan = CatalogScanner.scan(roots, previous: previous) })
        let entries = LibraryIndex.items(from: scan.items)
        var entities: [LibraryEntity] = []
        BenchClock.say("group into one row per item (\(LibraryIdentity.items(from: entries).count) items)", BenchClock.median(3) { entities = LibraryIdentity.items(from: entries) })
        BenchClock.say("old list on the same folders: rows shown in Skills", Double(LegacyLibraryList.visible(entries, query: "").count), unit: "rows")
        BenchClock.say("new list: rows shown in Skills", Double(LibraryIndex.visible(entities, kind: .skill, category: nil, query: "").count), unit: "rows")
        for query in ["", "re", "skill-01"] {
            BenchClock.say("old list, one keystroke, search \"\(query)\"", BenchClock.median { _ = LegacyLibraryList.keystroke(entries, query: query) })
            BenchClock.say("new list, one keystroke, search \"\(query)\"", BenchClock.median { _ = LibraryPerformance.keystroke(entities, query: query) })
        }
        let big = try #require(entries.first { $0.path.hasSuffix("/.claude/skills/skill-0000/SKILL.md") })
        var preview = LibraryPreview()
        BenchClock.say("select the 65 KB skill: read the preview", BenchClock.median { preview = LibraryPreviewLoader.load(big) })
        BenchClock.say("characters handed to the detail Text", Double(preview.body.count), unit: "chars")
        BenchClock.say("process footprint growth (scan + items + preview)", BenchClock.footprintMB() - memoryBefore, unit: "MB")
        withExtendedLifetime((scan, entities, preview)) {}
    }
}

/// Memória só do caminho novo, num processo sozinho (`--filter LibraryMemoryBench`): o que a Library guarda depois de varrer,
/// agrupar e abrir o preview do item grande. O teste de cima mistura o lixo da lista antiga e não serve para isto.
@Suite(.serialized, .enabled(if: ProcessInfo.processInfo.environment["RACKY_LIBRARY_BENCH"] == "1"))
struct LibraryMemoryBench {
    @Test func measureWhatTheNewLibraryKeeps() throws {
        let fixture = try LibraryScaleFixture(); defer { fixture.remove() }
        let roots = CatalogRoots(home: fixture.home)
        let before = BenchClock.footprintMB()
        let scan = CatalogScanner.scan(roots)
        BenchClock.say("footprint growth after the scan", BenchClock.footprintMB() - before, unit: "MB")
        let entries = LibraryIndex.items(from: scan.items)
        BenchClock.say("footprint growth after the entries", BenchClock.footprintMB() - before, unit: "MB")
        let entities = LibraryIdentity.items(from: entries)
        BenchClock.say("footprint growth after grouping", BenchClock.footprintMB() - before, unit: "MB")
        let big = try #require(entities.first { $0.primary.path.hasSuffix("/skill-0000/SKILL.md") })
        let preview = LibraryPreviewLoader.load(big.primary)
        BenchClock.say("footprint growth, new path (scan + items + preview)", BenchClock.footprintMB() - before, unit: "MB")
        let rescan = CatalogScanner.scan(roots, previous: scan.items)
        BenchClock.say("footprint growth after an incremental rescan", BenchClock.footprintMB() - before, unit: "MB")
        withExtendedLifetime(rescan) {}
        BenchClock.say("catalog rows kept", Double(scan.items.count), unit: "rows")
        withExtendedLifetime((scan, entries, entities, preview)) {}
    }
}

/// O caminho novo da lista a cada tecla: uma passada de filtro (o texto de busca já está em minúsculas) e as contagens.
enum LibraryPerformance {
    static func keystroke(_ items: [LibraryEntity], query: String) -> Int {
        LibraryIndex.visible(items, kind: .skill, category: nil, query: query).count + LibraryIndex.counts(items, kind: .skill).count
    }
}

/// Metas do passo 1 (library.md §2.8) com a folga do build de debug e da máquina carregada: a tecla mede ≤ 8 ms em release; aqui o
/// teto é 3x. Selecionar lê o preview em ≤ 50 ms e o `Text` recebe no máximo o teto do preview. Teto de relógio: roda na fase em
/// série (`.integration`); no meio das ~2.500 da fase paralela a mesma medida chegou a 67 ms com a máquina parada.
@Suite(.serialized, .tags(.integration)) struct LibraryPerformanceTests {
    @Test func keystrokeAndSelectStayWithinTheTargetsAtAThousandItems() throws {
        let fixture = try LibraryScaleFixture(); defer { fixture.remove() }
        let roots = CatalogRoots(home: fixture.home)
        let first = CatalogScanner.scan(roots)
        let entities = LibraryIdentity.items(from: LibraryIndex.items(from: first.items))
        #expect(entities.count == LibraryScaleFixture.uniqueClaude + LibraryScaleFixture.uniqueAgents + LibraryScaleFixture.agents, "1.000 itens, um por skill")
        let skillRows = LibraryIndex.visible(entities, kind: .skill, category: nil, query: "")
        #expect(skillRows.count == 800 && skillRows.filter { $0.copies.count == 2 }.count == LibraryScaleFixture.mirrored)
        for query in ["", "re", "skill-01"] {
            let ms = BenchClock.median(9) { _ = LibraryPerformance.keystroke(entities, query: query) }
            #expect(ms <= 24, "tecla com \"\(query)\": \(ms) ms")
        }
        let big = try #require(entities.first { $0.primary.path.hasSuffix("/skill-0000/SKILL.md") })
        var preview = LibraryPreview()
        let selectMs = BenchClock.median(5) { preview = LibraryPreviewLoader.load(big.primary) }
        #expect(selectMs <= 50, "ler o preview do SKILL.md de 65 KB: \(selectMs) ms")
        #expect(preview.truncated && preview.body.count <= LibraryPreviewLoader.bodyLimit)
        // Revarredura sem mudança: só `stat`, nenhum arquivo aberto (o hash plantado sobrevive).
        var planted = first.items
        for i in planted.indices { planted[i].treeHash = "planted" }
        #expect(CatalogScanner.scan(roots, previous: planted).items.allSatisfy { $0.treeHash == "planted" || $0.kind == "instructions" })
    }
}
