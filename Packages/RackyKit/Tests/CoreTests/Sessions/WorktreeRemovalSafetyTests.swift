import Foundation
import Testing

@testable import RackyCore

/// O que apagar (ou arquivar) um worktree leva junto: arquivos que o Git ignora (`.env`, um banco local, dados baixados) contam como
/// dados a perder, e um worktree com submódulo inicializado e limpo sai sem erro. Repositórios temporários, nunca os do usuário.
@Suite struct WorktreeRemovalSafetyTests {
    private func makeWorktree(_ sandbox: GitSandbox, _ repo: URL, _ slug: String = "wt") async throws -> GitWorktreeCreation {
        try await sandbox.service.createWorktree(GitWorktreeRequest(
            repositoryURL: repo, source: .newBranch(slug: slug, prefix: .gitUsername("me"), baseRef: nil),
            worktreeRoot: sandbox.root.appendingPathComponent("workspaces")))
    }

    private func write(_ path: String, _ text: String = "x\n", in dir: URL) throws {
        let url = dir.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try text.write(to: url, atomically: true, encoding: .utf8)
    }

    /// Repositório cujo `.gitignore` (commitado e publicado) ignora segredos, dados e as pastas que se refazem.
    private func repoWithIgnores(_ sandbox: GitSandbox) async throws -> URL {
        let (repo, _) = try await sandbox.makeRepoWithOrigin()
        try sandbox.write(".gitignore", ".env\n*.sqlite\ndata/\nnode_modules/\n.venv/\nbuild/\n__pycache__/\n*.pyc\n.DS_Store\n", in: repo)
        try await sandbox.git(["add", ".gitignore"], in: repo)
        try await sandbox.git(["commit", "-q", "-m", "ignore"], in: repo)
        try await sandbox.git(["push", "-q", "origin", "main"], in: repo)
        return repo
    }

    /// Repositório com um submódulo (`sub`) commitado e publicado. O submódulo ignora `.env`.
    private func repoWithSubmodule(_ sandbox: GitSandbox) async throws -> URL {
        let library = try await sandbox.makeRepo("library")
        try sandbox.write(".gitignore", ".env\n", in: library)
        try await sandbox.git(["add", "."], in: library)
        try await sandbox.git(["commit", "-q", "-m", "ignore"], in: library)
        let (repo, _) = try await sandbox.makeRepoWithOrigin()
        try await sandbox.git(["-c", "protocol.file.allow=always", "submodule", "add", "-q", library.path, "sub"], in: repo)
        try await sandbox.git(["commit", "-q", "-m", "add submodule"], in: repo)
        try await sandbox.git(["push", "-q", "origin", "main"], in: repo)
        return repo
    }

    private func initSubmodules(_ sandbox: GitSandbox, in worktree: URL) async throws {
        try await sandbox.git(["-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init"], in: worktree)
        #expect(FileManager.default.fileExists(atPath: worktree.appendingPathComponent("sub/README.md").path))
    }

    // MARK: Achado 5: arquivos ignorados

    /// Só arquivos ignorados no worktree: o Git o considera limpo e `git worktree remove` apagaria tudo sem avisar.
    @Test func ignoredFilesAreDataToLoseListedByName() async throws {
        let sandbox = try GitSandbox()
        let repo = try await repoWithIgnores(sandbox)
        let wt = try await makeWorktree(sandbox, repo)
        try write(".env", "TOKEN=abc\n", in: wt.path)
        try write("local.sqlite", in: wt.path)
        try write("data/fetched.json", in: wt.path)
        try write("node_modules/left-pad/index.js", in: wt.path)
        try write(".venv/bin/python", in: wt.path)
        try write("build/out.o", in: wt.path)
        try write("src/__pycache__/mod.pyc", in: wt.path)
        try write(".DS_Store", in: wt.path)

        let removal = SessionRemovalService(service: sandbox.service)
        let preview = try await removal.preview(repositoryURL: repo, worktreePath: wt.path)
        #expect(preview.losesData && preview.ignoredFiles == 3 && !preview.hasUncommittedChanges, "ignored files exist only in this folder")
        #expect(preview.lossSummary == "3 ignored files go to the Trash with the folder. If the folder can't be moved to the Trash, they are deleted for good.")
        #expect(Set(preview.samplePaths) == [".env", "local.sqlite", "data/"], "caches and dependency folders are left out")

        // Arquivar com "apagar worktrees arquivados" não tira a pasta do disco...
        #expect(await !removal.removeIfClean(repositoryURL: repo, worktreePath: wt.path))
        #expect(try String(contentsOf: wt.path.appendingPathComponent(".env"), encoding: .utf8) == "TOKEN=abc\n")
        // ...e sem a confirmação do diálogo (force) o serviço recusa.
        await #expect(throws: GitError.self) {
            _ = try await removal.remove(repositoryURL: repo, worktreePath: wt.path, deleteBranch: false, force: false)
        }
        #expect(FileManager.default.fileExists(atPath: wt.path.appendingPathComponent("data/fetched.json").path))
        _ = try await removal.remove(repositoryURL: repo, worktreePath: wt.path, deleteBranch: false, force: true)
        #expect(!FileManager.default.fileExists(atPath: wt.path.path))
    }

    /// Muitos arquivos novos não escondem os ignorados: a lista do diálogo sempre mostra o nome de algum.
    @Test func ignoredFilesStayVisibleNextToManyUncommittedFiles() async throws {
        let sandbox = try GitSandbox()
        let repo = try await repoWithIgnores(sandbox)
        let wt = try await makeWorktree(sandbox, repo)
        for index in 1...9 { try write("new-\(index).txt", in: wt.path) }
        try write(".env", in: wt.path)
        let preview = try await SessionRemovalService(service: sandbox.service).preview(repositoryURL: repo, worktreePath: wt.path)
        #expect(preview.lossSummary
            == "9 uncommitted files and 1 ignored file go to the Trash with the folder. If the folder can't be moved to the Trash, they are deleted for good.")
        #expect(preview.samplePaths.count == 6 && preview.samplePaths.contains(".env"))
        #expect(preview.localOnlyFiles - preview.samplePaths.count == 4, "the dialog's \"and 4 more\"")
    }

    /// Só o que se refaz (dependências, caches, saídas de build): nada a perder, e o worktree arquivado sai do disco.
    @Test func cachesAndDependencyFoldersAloneLoseNothing() async throws {
        let sandbox = try GitSandbox()
        let repo = try await repoWithIgnores(sandbox)
        let wt = try await makeWorktree(sandbox, repo)
        try write("node_modules/left-pad/index.js", in: wt.path)
        try write(".venv/bin/python", in: wt.path)
        try write("build/out.o", in: wt.path)
        try write("src/__pycache__/mod.pyc", in: wt.path)
        try write(".DS_Store", in: wt.path)
        let removal = SessionRemovalService(service: sandbox.service)
        let preview = try await removal.preview(repositoryURL: repo, worktreePath: wt.path)
        #expect(!preview.losesData && preview.lossSummary == nil && preview.samplePaths.isEmpty)
        #expect(await removal.removeIfClean(repositoryURL: repo, worktreePath: wt.path))
        #expect(!FileManager.default.fileExists(atPath: wt.path.path))
    }

    /// Apagar pela tela move a pasta para o Lixo: o `.env` e o que mais o Git não guarda continuam recuperáveis. O registro do
    /// worktree sai do Git e a branch é apagada como antes.
    @Test func deletingMovesTheFolderToTheTrashWithEverythingInIt() async throws {
        let sandbox = try GitSandbox()
        let repo = try await repoWithIgnores(sandbox)
        let wt = try await makeWorktree(sandbox, repo)
        try write(".env", "TOKEN=abc\n", in: wt.path)
        try write("notes.txt", "draft\n", in: wt.path)
        let bin = try sandbox.dir("trash")
        let removal = SessionRemovalService(service: sandbox.service)
        let outcome = try await removal.remove(repositoryURL: repo, worktreePath: wt.path, deleteBranch: true, force: true) { url in
            try FileManager.default.moveItem(at: url, to: bin.appendingPathComponent(url.lastPathComponent))
        }
        #expect(outcome.movedToTrash && outcome.branchDeleted)
        #expect(!FileManager.default.fileExists(atPath: wt.path.path))
        #expect(try String(contentsOf: bin.appendingPathComponent("wt/.env"), encoding: .utf8) == "TOKEN=abc\n")
        #expect(try String(contentsOf: bin.appendingPathComponent("wt/notes.txt"), encoding: .utf8) == "draft\n")
        #expect(try await sandbox.service.listWorktrees(in: repo).count == 1, "the worktree is no longer registered in Git")
        #expect(try await sandbox.git(["branch", "--list", "me/wt"], in: repo).isEmpty)
    }

    /// Volume sem Lixo (ou o Lixo falhou): a remoção, já confirmada, segue pelo Git. Sem a confirmação nada é movido.
    @Test func withoutATrashTheConfirmedRemovalFallsBackToGit() async throws {
        struct NoTrash: Error {}
        let sandbox = try GitSandbox()
        let repo = try await repoWithIgnores(sandbox)
        let removal = SessionRemovalService(service: sandbox.service)
        let wt = try await makeWorktree(sandbox, repo)
        try write(".env", in: wt.path)
        await #expect(throws: GitError.self) {
            _ = try await removal.remove(repositoryURL: repo, worktreePath: wt.path, deleteBranch: false, force: false) { url in
                try FileManager.default.removeItem(at: url)
            }
        }
        #expect(FileManager.default.fileExists(atPath: wt.path.appendingPathComponent(".env").path), "refused before anything moves")
        let outcome = try await removal.remove(repositoryURL: repo, worktreePath: wt.path, deleteBranch: false, force: true) { _ in throw NoTrash() }
        #expect(!outcome.movedToTrash && !FileManager.default.fileExists(atPath: wt.path.path))
        #expect(try await sandbox.service.listWorktrees(in: repo).count == 1)
    }

    @Test func whatCountsAsDisposableAmongIgnoredFiles() {
        for path in ["node_modules/", "packages/web/node_modules/", ".venv/", "build/", "dist/", "target/", "src/__pycache__/", "a/b.pyc", ".DS_Store",
                     "docs/.DS_Store", ".next/", ".pytest_cache/", "App.xcodeproj/xcuserdata/", ".claude/settings.local.json"] {
            #expect(GitIgnoredFiles.isDisposable(path), "\(path)")
        }
        for path in [".env", ".env.local", "local.sqlite", "data/", "out/", "results.csv", "logs/run.log", "secrets/key.pem", "tmp/", ".vscode/",
                     "notes/build.md", ".claude/notes.md"] {
            #expect(!GitIgnoredFiles.isDisposable(path), "\(path)")
        }
    }

    @Test func lossSummaryNamesIgnoredFiles() {
        let fate = "to the Trash with the folder. If the folder can't be moved to the Trash,"
        #expect(SessionRemovalPreview(worktreePath: "/x", branch: nil, ignoredFiles: 1).lossSummary == "1 ignored file goes \(fate) it is deleted for good.")
        #expect(SessionRemovalPreview(worktreePath: "/x", branch: nil, changedFiles: 2, ignoredFiles: 3).lossSummary
            == "2 uncommitted files and 3 ignored files go \(fate) they are deleted for good.")
        #expect(SessionRemovalPreview(worktreePath: "/x", branch: "me/wt", untrackedFiles: 1, unpublishedCommits: 2, ignoredFiles: 1).lossSummary
            == "1 uncommitted file and 1 ignored file go \(fate) they are deleted for good. 2 unpushed commits stay in the local repository.")
    }

    // MARK: Achado 4: submódulos

    /// O agente rodou `git submodule update --init`. O worktree está limpo, mas o Git recusa remover worktree com submódulo sem
    /// `--force` ("working trees containing submodules cannot be moved or removed"): a sessão não podia ser apagada nunca.
    @Test func aCleanWorktreeWithAnInitialisedSubmoduleIsRemoved() async throws {
        let sandbox = try GitSandbox()
        let repo = try await repoWithSubmodule(sandbox)
        let removal = SessionRemovalService(service: sandbox.service)

        let deleted = try await makeWorktree(sandbox, repo, "deleted")
        try await initSubmodules(sandbox, in: deleted.path)
        let preview = try await removal.preview(repositoryURL: repo, worktreePath: deleted.path)
        #expect(!preview.losesData, "nothing changed: the submodule is at the recorded commit")
        let outcome = try await removal.remove(repositoryURL: repo, worktreePath: deleted.path, deleteBranch: true, force: false)
        #expect(outcome.branchDeleted && !FileManager.default.fileExists(atPath: deleted.path.path))

        let archived = try await makeWorktree(sandbox, repo, "archived")
        try await initSubmodules(sandbox, in: archived.path)
        #expect(await removal.removeIfClean(repositoryURL: repo, worktreePath: archived.path), "archive cleanup frees it too")
        #expect(!FileManager.default.fileExists(atPath: archived.path.path))
        #expect(try await sandbox.service.listWorktrees(in: repo).count == 1)
    }

    /// "Limpo" inclui os submódulos: arquivo alterado, arquivo novo, commit novo ou arquivo ignorado dentro de um submódulo é
    /// trabalho a perder, e sem a confirmação nada é removido (o `--force` do caso limpo não passa por cima disso).
    @Test func changesInsideASubmoduleAreWorkToLose() async throws {
        let sandbox = try GitSandbox()
        let repo = try await repoWithSubmodule(sandbox)
        let removal = SessionRemovalService(service: sandbox.service)
        let cases: [(String, (URL) async throws -> Void)] = [
            ("modified", { wt in try self.write("sub/README.md", "changed\n", in: wt) }),
            ("untracked", { wt in try self.write("sub/notes.txt", in: wt) }),
            ("ignored", { wt in try self.write("sub/.env", "TOKEN=abc\n", in: wt) }),
            ("committed", { wt in
                try self.write("sub/new.txt", in: wt)
                try await sandbox.git(["add", "."], in: wt.appendingPathComponent("sub"))
                try await sandbox.git(["commit", "-q", "-m", "local work"], in: wt.appendingPathComponent("sub"))
            }),
        ]
        for (slug, change) in cases {
            let wt = try await makeWorktree(sandbox, repo, slug)
            try await initSubmodules(sandbox, in: wt.path)
            try await change(wt.path)
            let preview = try await removal.preview(repositoryURL: repo, worktreePath: wt.path)
            #expect(preview.losesData, "\(slug): a change inside the submodule is work to lose")
            if slug == "ignored" { #expect(preview.samplePaths == ["sub/.env"]) }
            #expect(await !removal.removeIfClean(repositoryURL: repo, worktreePath: wt.path), "\(slug)")
            await #expect(throws: GitError.self, "\(slug)") {
                _ = try await removal.remove(repositoryURL: repo, worktreePath: wt.path, deleteBranch: false, force: false)
            }
            #expect(FileManager.default.fileExists(atPath: wt.path.appendingPathComponent("sub/README.md").path), "\(slug)")
            // Com a confirmação explícita sai.
            _ = try await removal.remove(repositoryURL: repo, worktreePath: wt.path, deleteBranch: false, force: true)
            #expect(!FileManager.default.fileExists(atPath: wt.path.path), "\(slug)")
        }
    }
}
