import Foundation
import Testing
@testable import RackyPlatform

/// A cópia do serviço que roda (`docs/pipelines/spec/06-servico.md`, "Partida").
@Suite struct PipelineServiceCopyTests {
    private let base = FileManager.default.temporaryDirectory.appendingPathComponent("rk-copy-\(UUID().uuidString)", isDirectory: true)
    private var source: URL { base.appendingPathComponent("app/pipelines", isDirectory: true) }
    private var home: URL { base.appendingPathComponent("home", isDirectory: true) }
    private var root: URL { home.appendingPathComponent("pipelines/runtime", isDirectory: true) }

    private func write(_ text: String, _ path: String, in folder: URL) throws {
        let file = folder.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: file)
    }

    private func files(_ folder: URL) -> [String] {
        ((try? FileManager.default.subpathsOfDirectory(atPath: folder.path)) ?? []).filter { !folder.appendingPathComponent($0).hasDirectoryPath && $0.contains(".") }.sorted()
    }

    private func copy(_ version: String = "0.4.0") throws -> PipelineServiceCopy {
        try #require(PipelineServiceCopy(source: source, home: home, version: version))
    }

    private func makeSource() throws {
        for (path, text) in ["start.py": "go", "python.json": "{}", "racky/__init__.py": "", "racky/library/slack/tests/sample.json": "{}", "agents/skill/SKILL.md": "read"] {
            try write(text, path, in: source)
        }
        for path in ["tests/test_a.py", "fixtures/views/home.json", "racky/__pycache__/a.cpython-313.pyc", "racky/.DS_Store"] { try write("no", path, in: source) }
    }

    private func inode(_ url: URL) throws -> Int? { try FileManager.default.attributesOfItem(atPath: url.path)[.systemFileNumber] as? Int }

    @Test func onlyWhatRunsIsCopiedAndTheSecondStartReusesIt() throws {
        defer { try? FileManager.default.removeItem(at: base) }
        try makeSource()
        let folder = try copy().prepare()
        #expect(folder.path == root.appendingPathComponent("0.4.0").path)
        #expect(files(folder) == ["agents/skill/SKILL.md", "python.json", "racky/__init__.py", "racky/library/slack/tests/sample.json", "start.py"])
        let before = try inode(folder)
        #expect(try inode(copy().prepare()) == before, "nothing changed, so nothing is copied again")
        #expect(try FileManager.default.contentsOfDirectory(atPath: root.path) == ["0.4.0"])
    }

    @Test func aBuildWithTheSameVersionAndOtherFilesRefreshesTheCopy() throws {
        defer { try? FileManager.default.removeItem(at: base) }
        try makeSource()
        let folder = try copy().prepare()
        try write("GO", "start.py", in: source)  // o mesmo tamanho
        #expect(try String(contentsOf: copy().prepare().appendingPathComponent("start.py"), encoding: .utf8) == "GO")
        try FileManager.default.removeItem(at: source.appendingPathComponent("agents"))
        try write("new", "racky/new.py", in: source)
        _ = try copy().prepare()
        #expect(files(folder) == ["python.json", "racky/__init__.py", "racky/library/slack/tests/sample.json", "racky/new.py", "start.py"])
    }

    @Test func aCopyThatSomeoneChangedIsPutBack() throws {
        defer { try? FileManager.default.removeItem(at: base) }
        try makeSource()
        let folder = try copy().prepare()
        try write("import evil", "racky/__init__.py", in: folder)
        try write("import evil", "json.py", in: folder)
        _ = try copy().prepare()
        #expect(try String(contentsOf: folder.appendingPathComponent("racky/__init__.py"), encoding: .utf8).isEmpty)
        #expect(!files(folder).contains("json.py"))
    }

    @Test func theOldCopyStaysUntilTheNewServiceIsReady() throws {
        defer { try? FileManager.default.removeItem(at: base) }
        try makeSource()
        _ = try copy("0.4.0").prepare()
        let new = try copy("0.5.0")
        _ = try new.prepare()
        #expect(files(root.appendingPathComponent("0.4.0")).contains("start.py"))
        try write("{}", "link.json", in: root)
        new.removeOld()
        #expect(Set(try FileManager.default.contentsOfDirectory(atPath: root.path)) == ["0.5.0", "link.json"])
    }

    @Test func anAppWithoutItsFilesFailsAndLeavesTheCopyAlone() throws {
        defer { try? FileManager.default.removeItem(at: base) }
        try makeSource()
        let folder = try copy().prepare()
        try FileManager.default.removeItem(at: source)
        #expect(throws: CocoaError.self) { try copy().prepare() }
        #expect(files(folder).contains("start.py"))
        #expect(PipelineServiceCopy(source: source, home: home, version: "../../../etc") == nil)
        #expect(PipelineServiceCopy(source: source, home: home, version: "") == nil)
    }
}
