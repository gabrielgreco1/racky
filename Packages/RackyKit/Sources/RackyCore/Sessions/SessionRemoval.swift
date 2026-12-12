import Foundation

/// O que apagar uma sessão de worktree vai perder (03 §16.5, 06 §5.2): lido antes de qualquer ação.
public struct SessionRemovalPreview: Sendable, Equatable {
    public let worktreePath: String
    public let branch: String?
    public let changedFiles: Int
    public let untrackedFiles: Int
    public let conflictedFiles: Int
    /// `nil` = desconhecido (sem upstream nem base).
    public let unpublishedCommits: Int?
    /// Primeiros caminhos alterados, não rastreados ou ignorados (para a lista do diálogo).
    public let samplePaths: [String]
    /// O worktree já não existe no disco: só o registro some.
    public let missingOnDisk: Bool
    /// Arquivos e pastas que o Git ignora e que só existem nesta pasta (`.env`, um banco local, dados baixados), sem dependências,
    /// caches e saídas de build. O Git não os guarda em lugar nenhum: saem com a pasta.
    public let ignoredFiles: Int

    public init(worktreePath: String, branch: String?, changedFiles: Int = 0, untrackedFiles: Int = 0, conflictedFiles: Int = 0,
                unpublishedCommits: Int? = nil, samplePaths: [String] = [], missingOnDisk: Bool = false, ignoredFiles: Int = 0) {
        self.worktreePath = worktreePath
        self.branch = branch
        self.changedFiles = changedFiles
        self.untrackedFiles = untrackedFiles
        self.conflictedFiles = conflictedFiles
        self.unpublishedCommits = unpublishedCommits
        self.samplePaths = samplePaths
        self.missingOnDisk = missingOnDisk
        self.ignoredFiles = ignoredFiles
    }

    public var uncommittedFiles: Int { changedFiles + untrackedFiles + conflictedFiles }
    public var hasUncommittedChanges: Bool { uncommittedFiles > 0 }
    /// Arquivos que só existem nesta pasta: os não commitados e os ignorados. Com algum, remover exige a confirmação do diálogo.
    public var localOnlyFiles: Int { uncommittedFiles + ignoredFiles }
    public var hasLocalOnlyFiles: Bool { localOnlyFiles > 0 }
    public var unpublished: Int { unpublishedCommits ?? 0 }
    /// Há trabalho que só existe neste worktree: o diálogo mostra o aviso `destructive` e não oferece "Don't ask again".
    public var losesData: Bool { hasLocalOnlyFiles || unpublished > 0 }

    /// O que acontece com o trabalho que só existe neste worktree (03 §16.5); `nil` sem nada a dizer.
    ///
    /// Diz o que o app faz de verdade. Os arquivos saem com a pasta: ela vai para o Lixo (dá para recuperar) e só é apagada pelo
    /// Git quando não pode ser movida para lá (volume sem Lixo). Os commits não enviados não estão na pasta: continuam no
    /// repositório, porque a branch fica ou só é apagada com `git branch -d`, que recusa uma branch não mesclada. Só um
    /// worktree sem branch (HEAD solto) os perde. Antes o texto dizia "will be lost" para tudo.
    public var lossSummary: String? {
        var sentences: [String] = []
        var files: [String] = []
        if uncommittedFiles > 0 { files.append(uncommittedFiles == 1 ? "1 uncommitted file" : "\(uncommittedFiles) uncommitted files") }
        if ignoredFiles > 0 { files.append(ignoredFiles == 1 ? "1 ignored file" : "\(ignoredFiles) ignored files") }
        if let last = files.popLast() {
            let one = files.isEmpty && localOnlyFiles == 1
            let list = files.isEmpty ? last : files.joined(separator: ", ") + " and " + last
            sentences.append(
                "\(list) \(one ? "goes" : "go") to the Trash with the folder. If the folder can't be moved to the Trash, \(one ? "it is" : "they are") deleted for good.")
        }
        if unpublished > 0 {
            let commits = unpublished == 1 ? "1 unpushed commit" : "\(unpublished) unpushed commits"
            sentences.append(
                branch == nil
                    ? "\(commits) \(unpublished == 1 ? "is" : "are") on no branch and will be lost."
                    : "\(commits) \(unpublished == 1 ? "stays" : "stay") in the local repository.")
        }
        return sentences.isEmpty ? nil : sentences.joined(separator: " ")
    }
}

/// Consultas ao disco para a UI (que não usa `FileManager`, AR-210).
public enum SessionFolderProbe {
    public static func isDirectory(_ path: String) -> Bool {
        var isDirectory: ObjCBool = false
        return FileManager.default.fileExists(atPath: path, isDirectory: &isDirectory) && isDirectory.boolValue
    }

    /// Quais destes caminhos não existem mais no disco. Roda fora da main: a sidebar pergunta a cada snapshot.
    @concurrent
    public static func missing(among paths: Set<String>) async -> Set<String> {
        Set(paths.filter { !$0.isEmpty && !FileManager.default.fileExists(atPath: $0) })
    }
}

/// Resultado de remover o worktree de uma sessão.
public struct SessionRemovalOutcome: Sendable, Equatable {
    public let removedPath: String
    public let branch: String?
    public let branchDeleted: Bool
    /// O Git recusou apagar a branch por não estar mesclada; a branch ficou (apagar à força é decisão do usuário, fora daqui).
    public let branchNotMerged: Bool
    public let wasMissing: Bool
    /// A pasta foi para o Lixo (recuperável) em vez de ser apagada.
    public var movedToTrash = false
}

/// Remoção de worktree por sessão (T1-27): checagem prévia (`inspectRemoval`) e remoção pelo `GitService`. Sem `force`, um worktree com
/// mudanças não commitadas ou com arquivos ignorados que não se refazem é recusado (`GitError.worktreeHasChanges`); o `force` só vem do
/// botão de confirmação do diálogo que listou o que se perde. Nunca stash, reset nem clean.
public struct SessionRemovalService: Sendable {
    private let service: GitService

    public init(service: GitService = GitService()) { self.service = service }

    public func preview(repositoryURL: URL, worktreePath: URL, sampleLimit: Int = 6) async throws -> SessionRemovalPreview {
        guard FileManager.default.fileExists(atPath: worktreePath.path) else {
            return SessionRemovalPreview(worktreePath: worktreePath.path, branch: nil, missingOnDisk: true)
        }
        let report = try await service.inspectRemoval(repositoryURL: repositoryURL, worktreePath: worktreePath)
        // Os ignorados entram na lista pelo nome: é pelo nome (`.env`, `data/`) que o usuário sabe o que vai embora. Havendo também
        // arquivos não commitados, metade das linhas fica para os ignorados (senão uma pasta cheia de mudanças os esconderia).
        let ignoredShown = min(report.ignoredPaths.count, report.hasUncommittedChanges ? sampleLimit / 2 : sampleLimit)
        var sample = report.hasUncommittedChanges ? ((try? await service.changedPaths(at: worktreePath, limit: sampleLimit - ignoredShown)) ?? []) : []
        sample += report.ignoredPaths.prefix(max(0, sampleLimit - sample.count))
        return SessionRemovalPreview(
            worktreePath: report.path, branch: report.branch, changedFiles: report.changedFiles, untrackedFiles: report.untrackedFiles,
            conflictedFiles: report.conflictedFiles, unpublishedCommits: report.unpublishedCommits, samplePaths: sample,
            ignoredFiles: report.ignoredPaths.count)
    }

    /// Settings › Storage › Worktrees of archived sessions: tira o checkout do disco só quando nada se perde (sem mudanças, sem arquivo
    /// ignorado que não se refaz, nada sem publicar e upstream conhecido); a branch fica para o Restore. `false` quando o worktree ficou.
    /// Aqui a pasta é apagada de verdade (o objetivo é liberar disco), por isso só o que nada tem a perder passa.
    public func removeIfClean(repositoryURL: URL, worktreePath: URL) async -> Bool {
        guard let preview = try? await preview(repositoryURL: repositoryURL, worktreePath: worktreePath, sampleLimit: 0), !preview.missingOnDisk,
              !preview.hasLocalOnlyFiles, preview.unpublishedCommits == 0 else { return false }
        return (try? await remove(repositoryURL: repositoryURL, worktreePath: worktreePath, deleteBranch: false, force: false)) != nil
    }

    /// Restore de uma sessão arquivada cujo checkout saiu: volta a branch na mesma pasta. Pasta já existente fica como está.
    public func restoreIfMissing(repositoryURL: URL, worktreePath: URL, branch: String) async throws {
        guard !FileManager.default.fileExists(atPath: worktreePath.path) else { return }
        try await service.checkoutWorktree(repositoryURL: repositoryURL, path: worktreePath, branch: branch)
    }

    /// `trash`: move a pasta para o Lixo (recuperável) em vez de apagá-la; sem ele, ou se ele falhar, o Git a apaga.
    public func remove(
        repositoryURL: URL, worktreePath: URL, deleteBranch: Bool, force: Bool, trash: (@Sendable (URL) async throws -> Void)? = nil
    ) async throws -> SessionRemovalOutcome {
        guard FileManager.default.fileExists(atPath: worktreePath.path) else {
            // Já sumiu do disco: limpa a referência do Git e segue (o registro é removido por quem chama).
            try? await service.pruneWorktrees(in: repositoryURL)
            return SessionRemovalOutcome(removedPath: worktreePath.path, branch: nil, branchDeleted: false, branchNotMerged: false, wasMissing: true)
        }
        let result = try await service.removeWorktree(
            repositoryURL: repositoryURL, worktreePath: worktreePath, options: .init(force: force, deleteBranch: deleteBranch), trash: trash)
        return SessionRemovalOutcome(
            removedPath: result.removedPath, branch: result.branch, branchDeleted: result.branchDeleted,
            branchNotMerged: result.branchNotMerged, wasMissing: false, movedToTrash: result.movedToTrash)
    }
}
