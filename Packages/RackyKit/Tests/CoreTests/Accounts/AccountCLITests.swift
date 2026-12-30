import RackyPlatform
import Foundation
import Testing

/// `racky account` de verdade, como processo, com `RACKY_USER_HOME` numa pasta temporária.
struct AccountCLITests {
    private func binary() -> URL {
        for bundle in Bundle.allBundles where bundle.bundleURL.pathExtension == "xctest" {
            return bundle.bundleURL.deletingLastPathComponent().appendingPathComponent("racky")
        }
        return URL(fileURLWithPath: ".build/debug/racky")
    }

    private func run(_ arguments: [String], home: URL, in folder: URL, answer: String = "") throws -> (status: Int32, out: String, err: String) {
        let process = Process(), out = Pipe(), err = Pipe(), input = Pipe()
        process.executableURL = binary()
        process.arguments = ["account"] + arguments
        process.environment = ["PATH": "/usr/bin:/bin", "HOME": home.path, "RACKY_USER_HOME": home.path]
        process.currentDirectoryURL = folder
        process.standardOutput = out
        process.standardError = err
        process.standardInput = input
        try process.run()
        try? input.fileHandleForWriting.write(contentsOf: Data(answer.utf8))
        try? input.fileHandleForWriting.close()
        let text = String(decoding: out.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
        let error = String(decoding: err.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
        process.waitUntilExit()
        return (process.terminationStatus, text, error)
    }

    @Test func theWholeLifeOfAnAccount() throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("rk-cli-\(UUID().uuidString)").resolvingSymlinksInPath()
        let repo = home.appendingPathComponent("repo"), deep = repo.appendingPathComponent("src")
        try FileManager.default.createDirectory(at: deep, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }

        #expect(try run([], home: home, in: repo).out == "* Default  ~/.claude\n")
        #expect(try run(["path"], home: home, in: repo).out == "")
        #expect(try FileManager.default.contentsOfDirectory(atPath: home.path) == ["repo"], "só olhar não cria nada")

        let added = try run(["add", "Work"], home: home, in: repo)
        #expect(added.status == 0 && added.out.hasPrefix("Added Work in ~/.claude-accounts/work.\n"))
        #expect(added.out.contains("CLAUDE_CONFIG_DIR=\"\(home.path)/.claude-accounts/work\" claude auth login"))
        #expect(try run(["add", "work"], home: home, in: repo).err.contains("There is already an account called Work."))

        #expect(try run(["use", "work"], home: home, in: repo).out == "Using Work everywhere.\n")
        #expect(try run(["path"], home: home, in: deep).out == "\(home.path)/.claude-accounts/work\n")
        #expect(try run(["use", "default", "--here"], home: home, in: repo).out == "Using Default in ~/repo.\n")
        #expect(try run(["path"], home: home, in: deep).out == "", "--here vence a global")
        #expect(try run(["path"], home: home, in: home).out == "\(home.path)/.claude-accounts/work\n")
        #expect(try run([], home: home, in: deep).out == """
        * Default  ~/.claude  (chosen in ~/repo)
          Work     ~/.claude-accounts/work  (everywhere)

        """)
        #expect(try FileManager.default.contentsOfDirectory(atPath: repo.path) == ["src"], "nada é escrito no repositório")
        #expect(try run(["use", "--clear"], home: home, in: deep).out == "~/repo uses Work again.\n")

        #expect(try run(["use", "nope"], home: home, in: repo).status != 0)
        #expect(try run(["remove", "default", "--yes"], home: home, in: repo).status != 0)
        let refused = try run(["remove", "Work"], home: home, in: repo, answer: "n\n")
        #expect(refused.status == 1 && AccountRegistry(home: home).load().hasChoice)
        let removed = try run(["remove", "Work"], home: home, in: repo, answer: "y\n")
        #expect(removed.status == 0 && removed.out.hasSuffix("Removed Work.\n"))
        #expect(!AccountRegistry(home: home).load().hasChoice)
        #expect(try run(["path"], home: home, in: repo).out == "")
        #expect(try run(["add", "me@company.example"], home: home, in: repo).out.hasSuffix("claude auth login --email me@company.example\n"))
    }

    @Test func shellPrintsAFunctionThatCallsThisBinary() throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("rk-cli-\(UUID().uuidString)").resolvingSymlinksInPath()
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let out = try run(["shell"], home: home, in: home).out
        #expect(out == AccountShell.function(helper: binary().resolvingSymlinksInPath().path) + "\n")
        #expect(try FileManager.default.contentsOfDirectory(atPath: home.path).isEmpty)
    }
}
