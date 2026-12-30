import Foundation
import Testing

@testable import RackyPlatform

/// Home descartável com um `~/.claude` de verdade dentro. Nunca a home de quem roda os testes.
struct AccountHome {
    let home: URL
    var registry: AccountRegistry { AccountRegistry(home: home) }

    init() throws {
        home = FileManager.default.temporaryDirectory.appendingPathComponent("rk-acct-\(UUID().uuidString)").resolvingSymlinksInPath()
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
    }

    func write(_ path: String, _ text: String) throws {
        let url = home.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: url)
    }

    func folder(_ path: String) throws -> String {
        let url = home.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return AccountPaths.canonical(url.path)
    }

    func object() throws -> [String: Any] {
        try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: registry.file)) as? [String: Any])
    }

    func clean() { try? FileManager.default.removeItem(at: home) }
}

struct AccountRegistryTests {
    @Test func withoutTheFileThereIsOneAccountAndNothingIsCreated() throws {
        let world = try AccountHome()
        defer { world.clean() }
        let snapshot = world.registry.load()
        #expect(snapshot.accounts.map(\.id) == ["default"])
        #expect(!snapshot.hasChoice && !snapshot.isDamaged && snapshot.current.isMain)
        #expect(world.registry.environmentValue(directory: world.home.path) == nil)
        #expect(try FileManager.default.contentsOfDirectory(atPath: world.home.path).isEmpty)
    }

    @Test func nearestFolderWinsThenEverywhere() throws {
        let world = try AccountHome()
        defer { world.clean() }
        let work = try world.registry.add(name: "Work").account, other = try world.registry.add(name: "Client").account
        let repo = try world.folder("code/repo"), deep = try world.folder("code/repo/a/b"), sibling = try world.folder("code/repo-two")
        try world.registry.use(id: work.id, inFolder: world.home.appendingPathComponent("code").path)
        try world.registry.use(id: other.id, inFolder: repo)
        let snapshot = world.registry.load()
        #expect(snapshot.resolve(directory: deep) == AccountResolution(account: other, reason: .folder(repo)))
        #expect(snapshot.resolve(directory: sibling).account == work, "prefixo de nome não é pasta de cima")
        #expect(snapshot.resolve(directory: world.home.path) == AccountResolution(account: snapshot.main, reason: .everywhere))
        try world.registry.use(id: other.id)
        #expect(world.registry.load().resolve(directory: world.home.path).account == other)
        try world.registry.use(id: AgentAccount.mainID, inFolder: deep)
        #expect(world.registry.environmentValue(directory: deep) == nil, "a principal também pode ser a escolha da pasta")
        try world.registry.use(id: nil, inFolder: repo)
        #expect(world.registry.load().resolve(directory: repo).account == work)
        #expect(world.registry.environmentValue(directory: repo) == work.folder.path)
    }

    @Test func aGitWorktreeFollowsItsRepository() throws {
        let world = try AccountHome()
        defer { world.clean() }
        let work = try world.registry.add(name: "Work").account
        let repo = try world.folder("repo"), tree = try world.folder("elsewhere/tree/src")
        try world.write("elsewhere/tree/.git", "gitdir: \(repo)/.git/worktrees/tree\n")
        try world.registry.use(id: work.id, inFolder: repo)
        #expect(world.registry.load().resolve(directory: tree).account == work)
        try world.registry.use(id: AgentAccount.mainID, inFolder: world.home.appendingPathComponent("elsewhere/tree").path)
        #expect(world.registry.load().resolve(directory: tree).account.isMain, "a escolha da própria worktree vem antes")
    }

    @Test func aFolderReachedThroughALinkIsTheSameFolder() throws {
        let world = try AccountHome()
        defer { world.clean() }
        let work = try world.registry.add(name: "Work").account
        let repo = try world.folder("repo"), link = world.home.appendingPathComponent("link").path
        try FileManager.default.createSymbolicLink(atPath: link, withDestinationPath: repo)
        try world.registry.use(id: work.id, inFolder: link)
        #expect(world.registry.load().resolve(directory: repo).account == work)
    }

    @Test func aBrokenFileMeansTheFirstAccountAndIsNeverOverwritten() throws {
        let world = try AccountHome()
        defer { world.clean() }
        try world.write(".claude-accounts/accounts.json", "{ \"accounts\": [")
        #expect(world.registry.load().isDamaged && world.registry.load().current.isMain)
        #expect(throws: AccountError.damaged(world.registry.file.path)) { try world.registry.add(name: "Work") }
        #expect(throws: AccountError.damaged(world.registry.file.path)) { try world.registry.use(id: "default") }
        #expect(try String(contentsOf: world.registry.file, encoding: .utf8) == "{ \"accounts\": [")
    }

    @Test func strangeEntriesAreSkippedAndUnknownFieldsStay() throws {
        let world = try AccountHome()
        defer { world.clean() }
        try world.write(".claude-accounts/accounts.json", """
        {"version": 7, "later": {"a": 1}, "current": "gone", "folders": {"/x": 3, "/y": "work"},
         "accounts": [5, {"id": "../evil"}, {"id": "work", "name": "Work", "color": "red"}, {"id": "work", "name": "Twin"}]}
        """)
        let snapshot = world.registry.load()
        #expect(snapshot.accounts.map(\.id) == ["default", "work"])
        #expect(snapshot.current.isMain, "global apontando para uma conta que não existe")
        #expect(snapshot.folders == ["/y": "work"])
        try world.registry.rename(id: "work", to: "Job")
        try world.registry.use(id: "work")
        let object = try world.object()
        #expect((object["later"] as? [String: Any])?["a"] as? Int == 1 && object["version"] as? Int == 7)
        let entry = try #require((object["accounts"] as? [Any])?.compactMap { $0 as? [String: Any] }.first { $0["id"] as? String == "work" })
        #expect(entry["color"] as? String == "red" && entry["name"] as? String == "Job")
    }

    @Test func namesAreCheckedAndBecomeSafeFolders() throws {
        let world = try AccountHome()
        defer { world.clean() }
        #expect(try world.registry.add(name: "  Açaí & Co. ").account == AgentAccount(id: "acai-co", name: "Açaí & Co.", folder: world.registry.defaultFolder("acai-co")))
        #expect(try world.registry.add(name: "日本").account.id == "account")
        #expect(try world.registry.add(name: "../..").account.id == "account-2")
        #expect(throws: AccountError.nameTaken("Açaí & Co.")) { try world.registry.add(name: "AÇAÍ & CO.") }
        #expect(throws: AccountError.nameTaken("Default")) { try world.registry.add(name: "default") }
        for bad in ["", "   ", "a\nb", String(repeating: "x", count: 41)] {
            #expect(throws: AccountError.invalidName) { try world.registry.add(name: bad) }
        }
        #expect(throws: AccountError.nameTaken("日本")) { try world.registry.rename(id: "acai-co", to: "日本") }
        try world.registry.rename(id: "default", to: "Personal")
        #expect(world.registry.load().main.name == "Personal" && world.registry.load().account(named: "personal")?.isMain == true)
    }

    @Test func anAccountAddedByEmailIsCalledByTheEmail() throws {
        let world = try AccountHome()
        defer { world.clean() }
        let work = try world.registry.add(name: " me@company.example ").account
        #expect(work.name == "me@company.example" && work.givenName == nil && work.id == "me-company-example")
        #expect(world.registry.load().main.name == "Default", "a principal nunca ganha um nome sozinha")
        #expect(throws: AccountError.nameTaken("me@company.example")) { try world.registry.add(name: "ME@company.example") }
        // O que o Claude diz vence, menos quando a pessoa deu um nome.
        try world.registry.remember(emails: ["default": "me@example.com", work.id: "other@company.example", "gone": "x@example.com"])
        #expect(world.registry.load().accounts.map(\.name) == ["me@example.com", "other@company.example"])
        try world.registry.rename(id: work.id, to: "Work")
        try world.registry.remember(emails: [work.id: "new@company.example"])
        let named = try #require(world.registry.load().account(named: "new@company.example"))
        #expect(named.name == "Work" && named.email == "new@company.example")
        try world.registry.rename(id: work.id, to: "new@company.example")
        #expect(world.registry.load().account(id: work.id)?.givenName == nil, "voltar ao e-mail tira o nome próprio")
    }

    @Test func emailsAreNeverArgumentsNorCreateTheRegistry() throws {
        let world = try AccountHome()
        defer { world.clean() }
        try world.registry.remember(emails: ["default": "me@example.com"])
        #expect(!world.registry.isPresent, "com uma conta só nada é criado")
        for bad in ["--sso@x.dev", "-a@x.dev", "a b@x.dev", "a@b", "a@@b.dev", "@x.dev", ""] { #expect(AccountRegistry.cleanEmail(bad) == nil, "\(bad)") }
    }

    @Test func concurrentWritersLoseNothing() async throws {
        let world = try AccountHome()
        defer { world.clean() }
        let registry = world.registry
        try await withThrowingTaskGroup(of: Void.self) { group in
            for n in 0 ..< 24 { group.addTask { try registry.add(name: "Account \(n)") } }
            try await group.waitForAll()
        }
        #expect(Set(registry.load().accounts.map(\.name)) == Set((0 ..< 24).map { "Account \($0)" } + ["Default"]))
    }

    @Test func removingGoesToTheTrashAndTheFolderNameNeverComesBack() throws {
        let world = try AccountHome()
        defer { world.clean() }
        try world.write(".claude/projects/p/one.jsonl", "talk")
        let work = try world.registry.add(name: "Work").account
        try world.registry.use(id: work.id)
        try world.registry.use(id: work.id, inFolder: world.home.path)
        let environment = ["RACKY_USER_HOME": world.home.path]
        try world.registry.remove(id: work.id) { try AccountRegistry.moveToTrash($0, environment: environment) }
        let snapshot = world.registry.load()
        #expect(!snapshot.hasChoice && snapshot.current.isMain && snapshot.folders.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: work.folder.path))
        #expect(try FileManager.default.contentsOfDirectory(atPath: world.home.appendingPathComponent(".Trash").path).count == 1)
        #expect(FileManager.default.fileExists(atPath: world.home.appendingPathComponent(".claude/projects/p/one.jsonl").path), "as conversas ficam")
        #expect(try world.registry.add(name: "Work").account.id == "work-2", "o login antigo é preso ao caminho antigo")
        #expect(throws: AccountError.mainCannotBeRemoved) { try world.registry.remove(id: "default") { _ in } }
        #expect(throws: AccountError.notFound("nope")) { try world.registry.remove(id: "nope") { _ in } }
    }

    @Test func ifTheTrashFailsTheAccountStays() throws {
        let world = try AccountHome()
        defer { world.clean() }
        let work = try world.registry.add(name: "Work").account
        #expect(throws: AccountError.self) { try world.registry.remove(id: work.id) { _ in throw CocoaError(.fileWriteNoPermission) } }
        #expect(world.registry.load().account(id: work.id) == work)
    }
}

struct AccountFolderTests {
    @Test func sharesWhatIsThePersonsAndKeepsTheRestApart() throws {
        let world = try AccountHome()
        defer { world.clean() }
        try world.write(".claude/settings.json", "{\"model\":\"opus\"}")
        try world.write(".claude/skills/a/SKILL.md", "a")
        try world.write(".claude/history.jsonl", "secret prompt")
        try world.write(".claude.json", "{\"oauthAccount\":{\"emailAddress\":\"a@b.c\"},\"userID\":\"u\"}")
        let before = try String(contentsOf: world.home.appendingPathComponent(".claude.json"), encoding: .utf8)
        let (account, _) = try world.registry.add(name: "Work")
        let names = try Set(FileManager.default.contentsOfDirectory(atPath: account.folder.path))
        #expect(names == ["settings.json", "skills", "projects"], "só o que existe, e nada da conta principal")
        #expect(try FileManager.default.destinationOfSymbolicLink(atPath: account.folder.appendingPathComponent("skills").path)
            == world.home.appendingPathComponent(".claude/skills").path)
        #expect(try String(contentsOf: world.home.appendingPathComponent(".claude.json"), encoding: .utf8) == before)
        let mode = try FileManager.default.attributesOfItem(atPath: account.folder.path)[.posixPermissions] as? Int
        #expect(mode == 0o700)
    }

    @Test func missingLinksAreRepairedAndRealFilesStay() throws {
        let world = try AccountHome()
        defer { world.clean() }
        let (account, _) = try world.registry.add(name: "Work")
        let folder = AccountFolder(registry: world.registry)
        try world.write(".claude/CLAUDE.md", "shared")
        try world.write(".claude/settings.json", "{}")
        try Data("own".utf8).write(to: account.folder.appendingPathComponent("settings.json"))
        try FileManager.default.removeItem(at: world.home.appendingPathComponent(".claude/projects"))
        try world.registry.use(id: account.id)
        #expect(world.registry.environmentValue(directory: "/") == account.folder.path)
        #expect(try String(contentsOf: account.folder.appendingPathComponent("CLAUDE.md"), encoding: .utf8) == "shared")
        #expect(try String(contentsOf: account.folder.appendingPathComponent("settings.json"), encoding: .utf8) == "own")
        #expect(folder.ownItems(account.folder) == ["settings.json"])
        var isFolder: ObjCBool = false
        #expect(FileManager.default.fileExists(atPath: account.folder.appendingPathComponent("projects").path, isDirectory: &isFolder) && isFolder.boolValue,
            "link quebrado aqui faria o Claude não gravar a conversa")
    }

    @Test func mcpServersComeAlongExceptTheOnesWithASecret() throws {
        let world = try AccountHome()
        defer { world.clean() }
        try world.write(".claude.json", """
        {"userID":"u","oauthAccount":{"x":1},"mcpServers":{
          "plain":{"type":"stdio","command":"npx","args":["-y","@scope/server-files","/Users/x/code"],"env":{"LOG_LEVEL":"info"}},
          "web":{"type":"http","url":"https://mcp.example.com/mcp","headers":{}},
          "reference":{"type":"http","url":"https://x.dev","headers":{"Authorization":"Bearer ${MY_TOKEN}"}},
          "header":{"type":"http","url":"https://x.dev","headers":{"Authorization":"Bearer abc"}},
          "env":{"command":"a","env":{"API_KEY":"1"}},
          "flag":{"command":"a","args":["--api-key","abc"]},
          "inline":{"command":"a","args":["--token=abc"]},
          "query":{"type":"http","url":"https://x.dev/mcp?api_key=abc"},
          "userinfo":{"command":"a","args":["postgres://me:pw@host/db"]},
          "shape":{"command":"a","env":{"VALUE":"sk-ant-abcdefghijkl"}}}}
        """)
        let (account, report) = try world.registry.add(name: "Work")
        #expect(report.mcpServers == ["plain", "reference", "web"])
        #expect(report.skippedMCPServers == ["env", "flag", "header", "inline", "query", "shape", "userinfo"])
        let state = try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: account.folder.appendingPathComponent(".claude.json"))) as? [String: Any])
        #expect(Array(state.keys) == ["mcpServers"])
        #expect((state["mcpServers"] as? [String: Any])?.keys.sorted() == report.mcpServers)
    }

    @Test func aSignInSetInSettingsIsReportedByNameOnly() throws {
        let world = try AccountHome()
        defer { world.clean() }
        try world.write(".claude/settings.json", "{\"apiKeyHelper\":\"/x\",\"env\":{\"ANTHROPIC_API_KEY\":\"v\",\"FOO\":\"1\"}}")
        #expect(try world.registry.add(name: "Work").report.sharedSignIn == ["apiKeyHelper", "ANTHROPIC_API_KEY"])
    }
}

struct AccountShellTests {
    @Test func installsOnceReplacesItsOwnBlockAndKeepsTheRest() throws {
        let world = try AccountHome()
        defer { world.clean() }
        try world.write("dotfiles/zshrc", "export A=1")
        let rc = world.home.appendingPathComponent(".zshrc")
        try FileManager.default.createSymbolicLink(at: rc, withDestinationURL: world.home.appendingPathComponent("dotfiles/zshrc"))
        #expect(!AccountShell.isInstalled(in: rc))
        try AccountShell.install(AccountShell.function(helper: "/old/racky"), in: rc)
        try Data((try String(contentsOf: rc, encoding: .utf8) + "export B=2\n").utf8).write(to: rc)
        try AccountShell.install(AccountShell.function(helper: "/new/racky"), in: rc)
        let text = try String(contentsOf: rc, encoding: .utf8)
        #expect(text == "export A=1\n\n" + AccountShell.function(helper: "/new/racky") + "\nexport B=2\n")
        #expect(AccountShell.isInstalled(in: rc))
        #expect((try? FileManager.default.destinationOfSymbolicLink(atPath: rc.path)) != nil, "o link de dotfiles continua link")
    }

    /// As linhas de verdade, em zsh e bash, com um `claude` e um `racky` falsos.
    @Test(arguments: ["/bin/zsh", "/bin/bash"]) func theFunctionPicksTheAccount(shell: String) throws {
        let world = try AccountHome()
        defer { world.clean() }
        try world.write("bin/claude", "#!/bin/sh\necho \"dir=${CLAUDE_CONFIG_DIR-unset} args=$*\"\n")
        try world.write("it's here/racky", "#!/bin/sh\n[ \"$1 $2\" = 'account path' ] && cat \"$HOME/answer\"\n")
        for file in ["bin/claude", "it's here/racky"] {
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: world.home.appendingPathComponent(file).path)
        }
        let function = AccountShell.function(helper: world.home.appendingPathComponent("it's here/racky").path)
        func run(_ environment: [String: String] = [:]) throws -> String {
            let process = Process(), out = Pipe()
            process.executableURL = URL(fileURLWithPath: shell)
            process.arguments = ["-c", function + "\nclaude 'a b' c"]
            process.environment = ["PATH": world.home.path + "/bin:/usr/bin:/bin", "HOME": world.home.path].merging(environment) { $1 }
            process.standardOutput = out
            try process.run()
            let data = out.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            return String(decoding: data, as: UTF8.self)
        }
        try world.write("answer", "")
        #expect(try run() == "dir=unset args=a b c\n")
        try world.write("answer", "/x/my work\n")
        #expect(try run() == "dir=/x/my work args=a b c\n")
        #expect(try run(["CLAUDE_CONFIG_DIR": "/mine"]) == "dir=/mine args=a b c\n")
        #expect(try run(["CLAUDECODE": "1"]) == "dir=unset args=a b c\n")
    }
}
