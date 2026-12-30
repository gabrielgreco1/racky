import RackyPlatform
import RackyProtocol
import Foundation
import Testing

@testable import RackyCore

/// O que uma sessão de pipeline recebe e o que ela não pode, visto por um `claude` e um `codex` de mentira: o argv e o ambiente que chegaram ao programa.
@Suite(.timeLimit(.minutes(2))) struct PipelineLaunchTests {
    /// Uma casa com um pipeline, os textos de verdade dos agentes e os dois programas falsos, que gravam o que receberam.
    private final class House: Sendable {
        let root = URL(fileURLWithPath: "/tmp/rk-sessions-\(UUID().uuidString.prefix(8).lowercased())", isDirectory: true).resolvingSymlinksInPath()
        let gateway = FakeGateway()
        let agents = LaunchFixtures.directory.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("runtime/pipelines/agents", isDirectory: true)

        init() throws {
            for folder in ["bin", "home/pipelines/hotel-prices/work", "elsewhere", "app"] {
                try FileManager.default.createDirectory(at: root.appendingPathComponent(folder), withIntermediateDirectories: true)
            }
            for name in ["claude", "codex"] {
                let program = root.appendingPathComponent("bin/\(name)")
                try Data("""
                    #!/usr/bin/python3 -I
                    import json, os, sys
                    print(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd()}))
                    """.utf8).write(to: program)
                try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: program.path)
            }
        }

        var folder: String { root.appendingPathComponent("home/pipelines/hotel-prices/work").path }
        var helper: String { root.appendingPathComponent("app/racky").path }
        var codexConfig: URL { root.appendingPathComponent("config.toml") }
        func remove() { try? FileManager.default.removeItem(at: root) }

        func coordinator(removing: [String] = []) -> LaunchCoordinator {
            let root = root, agents = agents, helper = helper, config = codexConfig
            var setup = LaunchCoordinator.Configuration(
                launchRoot: root.appendingPathComponent("launch"), appSocketPath: "/tmp/none.sock",
                loginEnvironment: {
                    ["PATH": "/opt/homebrew/bin:/usr/bin:/bin", "HOME": "/Users/example", "AWS_PROFILE": "prod", "AWS_ACCESS_KEY_ID": "AKIA", "AWS_SESSION_TOKEN": "t",
                     "GOOGLE_APPLICATION_CREDENTIALS": "/Users/example/key.json", "AWS_CONFIG_FILE": "/Users/example/.aws/config"]
                },
                resolveExecutable: { name, _ in root.appendingPathComponent("bin/\(name)").path },
                capabilities: { provider, _ in LaunchSamples.helpCapabilities(provider, removing: removing) }, slice: .slice2,
                injection: { _ in LaunchInjection(helperPath: helper) })
            setup.pipeline = { launch, provider, _ in
                try PipelineAgentFiles.injection(for: launch, root: agents, home: root.appendingPathComponent("home"), work: root.appendingPathComponent("work"), codexConfigs: [config], helperPath: helper, provider: provider)
            }
            setup.helperPath = helper
            return LaunchCoordinator(daemon: gateway, configuration: setup)
        }

        /// Lança e roda o programa falso com o que o terminal rodaria.
        func start(_ provider: TerminalProvider, _ mode: PipelineLaunch.Mode, prompt: String = "Read the brief", folder: String? = nil, spec change: (inout LaunchSpec) -> Void = { _ in },
                   resume message: String? = nil, removing: [String] = []) async throws -> Seen {
            var spec = LaunchSpec(provider: provider, initialPrompt: prompt)
            spec.pipeline = PipelineLaunch(mode: mode, pipeline: "hotel-prices", folder: folder ?? self.folder)
            change(&spec)
            var job = LaunchJob(terminalID: UUID(), spec: spec, cwd: "/tmp")
            if let message {
                job.mode = .resume(nativeID: "11111111-2222-4333-8444-555555555555")
                job.spec.resumeOf = "11111111-2222-4333-8444-555555555555"
                job.spec.initialPrompt = nil
                job.resumeMessage = message
            }
            _ = try await coordinator(removing: removing).launch(job, onEvent: { _ in })
            let request = try #require(gateway.requests.last)
            var run = ProcessRequest(
                executable: URL(fileURLWithPath: request.argv[0]), arguments: Array(request.argv.dropFirst()), environment: request.env,
                currentDirectory: URL(fileURLWithPath: request.cwd), timeout: .seconds(30))
            run.inheritsEnvironment = false
            let ran = try await SystemCommandRunner().run(run)
            let object = try #require(try JSONSerialization.jsonObject(with: ran.stdout) as? [String: Any])
            return Seen(argv: object["argv"] as? [String] ?? [], env: object["env"] as? [String: String] ?? [:], cwd: object["cwd"] as? String ?? "")
        }
    }

    private struct Seen {
        var argv: [String]
        var env: [String: String]
        var cwd: String

        func after(_ flag: String) -> [String] { argv.indices.filter { argv[$0] == flag && $0 + 1 < argv.count }.map { argv[$0 + 1] } }
        func file(_ flag: String) throws -> [String: Any] {
            let path = try #require(after(flag).first)
            return try #require(try JSONSerialization.jsonObject(with: path.hasPrefix("{") ? Data(path.utf8) : Data(contentsOf: URL(fileURLWithPath: path))) as? [String: Any])
        }
    }

    private let types = ["racky-pipeline-cloud", "racky-pipeline-connector", "racky-pipeline-scraper", "racky-pipeline-steps", "racky-pipeline-tester"]

    @Test func aBuildInClaudeCodeGetsTheSkillTheTypesAndThePermissions() async throws {
        let house = try House()
        defer { house.remove() }
        let seen = try await house.start(.claude, .build)
        #expect(seen.cwd.hasSuffix(house.folder) && seen.argv.last == "Read the brief")
        let plugin = try #require(seen.after("--plugin-dir").first { $0.hasSuffix("plugin-pipelines") })
        let skill = plugin + "/skills/racky-pipelines"
        #expect(FileManager.default.contentsEqual(atPath: skill + "/SKILL.md", andPath: house.agents.appendingPathComponent("skill/SKILL.md").path))
        #expect(try FileManager.default.contentsOfDirectory(atPath: skill + "/reference").count == FileManager.default.contentsOfDirectory(atPath: house.agents.path + "/skill/reference").count)
        let agents = try seen.file("--agents")
        #expect(types.allSatisfy { ((agents[$0] as? [String: Any])?["disallowedTools"] as? [String]) == ["Skill", "Agent"] })
        let rules = try #require(try seen.file("--settings")["permissions"] as? [String: [String]])
        #expect(Set(["Bash(racky pipeline *)", "Edit(/\(house.folder)/**)", "WebFetch", "WebSearch"]).isSubset(of: rules["allow"] ?? []))
        #expect(Set(["Bash(aws *)", "Bash(gcloud *)", "Bash(az *)"]).isSubset(of: rules["deny"] ?? []))
    }

    @Test func aBuildInCodexGetsTheSameThings() async throws {
        let house = try House()
        defer { house.remove() }
        let pairs = try await house.start(.codex, .build).after("-c")
        #expect(pairs.contains("sandbox_workspace_write.network_access=true"))
        #expect(pairs.contains { $0.hasPrefix("developer_instructions=") && $0.contains("racky pipeline") })
        for type in types {
            #expect(pairs.contains { $0.hasPrefix("agents.\(type).description=") })
            let start = "agents.\(type).config_file="
            let line = try #require(pairs.first { $0.hasPrefix(start) })
            let file = try #require(line.split(separator: "\"").last)
            #expect(try String(contentsOfFile: String(file), encoding: .utf8).hasPrefix("developer_instructions = "))
        }
        #expect(pairs.contains(#"projects={"\#(house.folder)"={trust_level="trusted"}}"#))
        let theirs = try await house.start(.codex, .build, folder: house.root.appendingPathComponent("elsewhere").path).after("-c")
        #expect(!theirs.contains { $0.hasPrefix("projects=") }, "a folder of the person's is not trusted for them")
    }

    @Test(arguments: [TerminalProvider.claude, .codex], [PipelineLaunch.Mode.build, .worker, .repair])
    func noCloudSignInAndOurCommandFirst(_ provider: TerminalProvider, _ mode: PipelineLaunch.Mode) async throws {
        let house = try House()
        defer { house.remove() }
        // Nem por um perfil da pessoa.
        let env = try await house.start(provider, mode) { $0.envOverrides = ["AWS_SECRET_ACCESS_KEY": "s", "PATH": "/usr/bin"] }.env
        #expect(env["PATH"]?.hasPrefix(house.root.appendingPathComponent("app").path + ":") == true)
        #expect(["AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS"].allSatisfy { env[$0] == nil })
        for name in ["AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "CLOUDSDK_CONFIG", "AZURE_CONFIG_DIR"] {
            let path = try #require(env[name])
            #expect(path.hasPrefix(house.root.path) && !FileManager.default.fileExists(atPath: path), "\(name) points at nothing")
        }
    }

    /// Num terminal comum um agente também acha o `racky`, no fim do `PATH`: nada da pessoa fica atrás dele.
    @Test(arguments: [TerminalProvider.claude, .codex, .opencode, .shell])
    func ourCommandIsLastInAnOrdinaryTerminal(_ provider: TerminalProvider) async throws {
        let house = try House()
        defer { house.remove() }
        let coordinator = house.coordinator(), app = house.root.appendingPathComponent("app").path
        func path(_ theirs: String?) async throws -> String? {
            var spec = LaunchSpec(provider: provider)
            if let theirs { spec.envOverrides = ["PATH": theirs] }
            _ = try await coordinator.launch(LaunchJob(terminalID: UUID(), spec: spec, cwd: "/tmp"), onEvent: { _ in })
            return try #require(house.gateway.requests.last).env["PATH"]
        }
        #expect(try await path(nil) == "/opt/homebrew/bin:/usr/bin:/bin:" + app)
        #expect(try await path("/mine") == "/mine:" + app, "a profile's PATH too")
        #expect(try await path("/mine:\(app):/usr/bin") == "/mine:\(app):/usr/bin", "already there: nothing moves")
    }

    /// Só arquivos da própria pasta: nem o que o perfil da pessoa abriria.
    @Test func aRepairInClaudeCodeHasOnlyFileTools() async throws {
        let house = try House()
        defer { house.remove() }
        let seen = try await house.start(.claude, .repair) {
            $0.permissionMode = "bypassPermissions"
            $0.extraArgs = ["--mcp-config", "/tmp/mine.json", "--add-dir", "/Users/example"]
        }
        #expect(seen.after("--tools") == ["Read,Edit,Write,Glob,Grep"] && seen.after("--permission-mode") == ["acceptEdits"])
        #expect(["--restricted", "--strict-mcp-config", "--disable-slash-commands", "--no-chrome"].allSatisfy(seen.argv.contains))
        #expect(!["--dangerously-skip-permissions", "--add-dir", "--mcp-config", "--plugin-dir", "--agents", "/Users/example"].contains(where: seen.argv.contains))
        #expect(Array(seen.argv.suffix(2)) == ["--", "Read the brief"], "a list option does not swallow the request")
        let rules = try #require(try seen.file("--settings")["permissions"] as? [String: [String]])
        #expect(Set(["Bash", "WebFetch", "WebSearch", "Agent"]).isSubset(of: rules["deny"] ?? []))
    }

    @Test func aRepairInCodexHasOnlyOurFileTools() async throws {
        let house = try House()
        defer { house.remove() }
        try Data("""
            model = "x"
            [mcp_servers.github]
            command = "gh-mcp"
            [mcp_servers."my-db".env]
            KEY = "1"
            """.utf8).write(to: house.codexConfig)
        let seen = try await house.start(.codex, .repair) { $0.permissionMode = "bypassPermissions"; $0.extraArgs = ["--search"] }
        let pairs = seen.after("-c")
        #expect(seen.after("--sandbox") == ["read-only"] && seen.after("--ask-for-approval") == ["never"])
        #expect(["features.shell_tool=false", "features.unified_exec=false", "features.apps=false", #"web_search="disabled""#, "allow_login_shell=false"].allSatisfy(pairs.contains))
        #expect(["mcp_servers.github.enabled=false", "mcp_servers.my-db.enabled=false"].allSatisfy(pairs.contains))
        #expect(pairs.contains { $0.hasPrefix("mcp_servers.racky-files={command=\"\(house.helper)\",args=[\"files\",\"--folder\",\"\(house.folder)\"]") })
        #expect(!["--search", "--dangerously-bypass-approvals-and-sandbox"].contains(where: seen.argv.contains))
        #expect(!pairs.contains("sandbox_workspace_write.network_access=true"))
    }

    /// Uma trava que não existe não pode sumir em silêncio.
    @Test func aRepairDoesNotStartWithoutItsLocks() async throws {
        let house = try House()
        defer { house.remove() }
        for (provider, missing) in [(TerminalProvider.claude, "--restricted"), (.claude, "--tools"), (.codex, "--sandbox")] {
            await #expect(throws: LaunchFailure.self, "\(missing)") { _ = try await house.start(provider, .repair, removing: [missing]) }
        }
        try Data("[mcp_servers]\ngithub = { command = \"x\" }\n".utf8).write(to: house.codexConfig)
        await #expect(throws: LaunchFailure.self) { _ = try await house.start(.codex, .repair) }
        #expect(house.gateway.requests.isEmpty)
    }

    @Test(arguments: [TerminalProvider.claude, .codex]) func aMessageGoesWithTheResumedConversation(_ provider: TerminalProvider) async throws {
        let house = try House()
        defer { house.remove() }
        let seen = try await house.start(provider, .repair, resume: "The test failed again")
        #expect(seen.argv.last == "The test failed again" && !seen.argv.contains("Read the brief"))
        #expect(seen.argv.contains("11111111-2222-4333-8444-555555555555"))
        #expect(seen.argv.contains(provider == .claude ? "--restricted" : "read-only"), "a resumed fix is as locked as a new one")
    }

    @Test func theNamesOfTheServersComeOutOfAnyCommonConfig() throws {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent("rk-sessions-\(UUID()).toml")
        defer { try? FileManager.default.removeItem(at: file) }
        func names(_ text: String) throws -> [String] {
            try Data(text.utf8).write(to: file)
            return try PipelineAgentFiles.codexServers(in: [file])
        }
        #expect(try names("# [mcp_servers.off]\n[ mcp_servers . a ]\n[mcp_servers.'b'.env]\n[profiles.work.mcp_servers.c]\nnotes = \"mcp_servers are fun\"\n") == ["a", "b", "c"])
        #expect(try names("model = \"x\"\n") == [])
        for hidden in ["mcp_servers = { a = { command = \"x\" } }", "mcp_servers.a.command = \"x\"", "[mcp_servers.\"a b\"]", "[mcp_servers]\na.command = \"x\""] {
            #expect(throws: PipelineInjection.Failure.unreadableCodexConfig, "\(hidden)") { _ = try names(hidden) }
        }
    }

    /// O programa `racky` de verdade, falando o protocolo que o Codex fala: nada fora da pasta, nem por um link.
    @Test func theFileToolsOfAFixNeverLeaveItsFolder() async throws {
        let house = try House()
        defer { house.remove() }
        let folder = URL(fileURLWithPath: house.folder), secret = house.root.appendingPathComponent("elsewhere/secret")
        try Data("key".utf8).write(to: secret)
        try Data("price = 1\n".utf8).write(to: folder.appendingPathComponent("clean.py"))
        try FileManager.default.createSymbolicLink(at: folder.appendingPathComponent("out"), withDestinationURL: secret.deletingLastPathComponent())
        try FileManager.default.createSymbolicLink(at: folder.appendingPathComponent("new"), withDestinationURL: house.root.appendingPathComponent("elsewhere/not-yet"))
        let calls: [(String, [String: String])] = [
            ("read_file", ["path": "clean.py"]), ("replace_text", ["path": "clean.py", "old": "1", "new": "2"]), ("write_file", ["path": "tests/a/b.json", "content": "[]"]),
            ("read_file", ["path": "../../../../elsewhere/secret"]), ("read_file", ["path": secret.path]), ("read_file", ["path": "out/secret"]),
            ("write_file", ["path": "out/mine", "content": "x"]), ("write_file", ["path": "new", "content": "x"]), ("run", ["command": "id"]),
        ]
        let lines = try calls.enumerated().map { id, call in
            try JSONSerialization.data(withJSONObject: ["jsonrpc": "2.0", "id": id, "method": "tools/call", "params": ["name": call.0, "arguments": call.1]])
        }
        var run = ProcessRequest(executable: McpHelperProcessTests.binary(), arguments: ["files", "--folder", house.folder], environment: ["HOME": house.root.path], timeout: .seconds(30))
        run.stdin = Data(lines.joined(separator: Data("\n".utf8))) + Data("\n".utf8)
        let ran = try await SystemCommandRunner().run(run)
        let refused = try ran.stdout.split(separator: UInt8(ascii: "\n")).map { line in
            let reply = try #require(try JSONSerialization.jsonObject(with: Data(line)) as? [String: Any])
            return reply["error"] != nil || (reply["result"] as? [String: Any])?["isError"] as? Bool == true
        }
        #expect(refused == [false, false, false, true, true, true, true, true, true])
        #expect(try String(contentsOf: folder.appendingPathComponent("clean.py"), encoding: .utf8) == "price = 2\n")
        #expect(FileManager.default.fileExists(atPath: folder.path + "/tests/a/b.json"))
        #expect(try FileManager.default.contentsOfDirectory(atPath: secret.deletingLastPathComponent().path) == ["secret"])
    }
}
