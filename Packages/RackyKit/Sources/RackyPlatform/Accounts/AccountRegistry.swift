import Darwin
import Foundation

/// Uma conta: a principal é a pasta de sempre do CLI, usada como está; as outras têm pasta própria.
public struct AgentAccount: Sendable, Equatable, Identifiable {
    /// ID da conta principal (`~/.claude`, sem variável de ambiente).
    public static let mainID = "default"

    public var id: String
    /// Nome que a pessoa escolheu; sem ele a conta se chama pelo e-mail.
    public var givenName: String?
    /// E-mail do login: o que a pessoa digitou ao adicionar, depois o que o Claude disse por último.
    public var email: String?
    /// Pasta da conta. Na principal é só informação: ela é usada sem a variável.
    public var folder: URL
    public var isMain: Bool { id == Self.mainID }

    /// Como ela aparece em toda tela.
    public var name: String { givenName ?? email ?? (isMain ? "Default" : id) }

    public init(id: String, name: String?, email: String? = nil, folder: URL) {
        self.id = id; givenName = name; self.email = email; self.folder = folder
    }
}

/// Qual conta vale numa pasta, e por quê.
public struct AccountResolution: Sendable, Equatable {
    public enum Reason: Sendable, Equatable {
        /// Escolhida para esta pasta (ou uma acima dela): o caminho da escolha.
        case folder(String)
        case everywhere
    }

    public var account: AgentAccount
    public var reason: Reason
    public var localFolder: String? { if case .folder(let path) = reason { path } else { nil } }
}

public enum AccountError: Error, Equatable, LocalizedError {
    case invalidName
    case nameTaken(String)
    case notFound(String)
    case mainCannotBeRemoved
    /// `accounts.json` existe mas não dá para ler: nada é gravado por cima dele.
    case damaged(String)
    case io(String)

    public var errorDescription: String? {
        switch self {
        case .invalidName: "Type an email, or a name with up to 40 characters."
        case .nameTaken(let name): "There is already an account called \(name)."
        case .notFound(let name): "No account called \(name)."
        case .mainCannotBeRemoved: "The first account is your normal Claude folder and can't be removed."
        case .damaged(let path): "\(path) can't be read. Fix or delete it, then try again."
        case .io(let detail): detail
        }
    }
}

/// O que está em `accounts.json` numa leitura.
public struct AccountSnapshot: Sendable, Equatable {
    /// A principal primeiro, depois as outras na ordem em que foram criadas.
    public var accounts: [AgentAccount]
    /// A conta de todo lugar.
    public var currentID: String
    /// Escolhas por pasta (caminho absoluto → ID).
    public var folders: [String: String]
    public var isDamaged: Bool

    /// Só com duas contas algo muda no app e nos lançamentos.
    public var hasChoice: Bool { accounts.count > 1 }
    public var main: AgentAccount { accounts[0] }
    public var current: AgentAccount { account(id: currentID) ?? main }

    public func account(id: String) -> AgentAccount? { accounts.first { $0.id == id } }

    /// Pelo nome ou e-mail (sem diferenciar maiúsculas), ou pelo ID.
    public func account(named text: String) -> AgentAccount? {
        let wanted = text.trimmingCharacters(in: .whitespacesAndNewlines)
        func same(_ other: String?) -> Bool { other?.compare(wanted, options: .caseInsensitive) == .orderedSame }
        return accounts.first { same($0.name) } ?? accounts.first { same($0.email) } ?? accounts.first { $0.id == wanted.lowercased() }
    }

    /// Local vence global: a escolha da pasta mais próxima, senão a de todo lugar.
    public func resolve(directory: String) -> AccountResolution {
        if !folders.isEmpty {
            for path in AccountPaths.candidates(for: directory) {
                if let id = folders[path], let account = account(id: id) { return AccountResolution(account: account, reason: .folder(path)) }
            }
        }
        return AccountResolution(account: current, reason: .everywhere)
    }
}

/// Caminhos das escolhas por pasta.
enum AccountPaths {
    static func canonical(_ path: String) -> String {
        if let real = realpath(path, nil) {
            defer { free(real) }
            return String(cString: real)
        }
        return URL(fileURLWithPath: path).standardizedFileURL.path
    }

    /// A pasta e as de cima, da mais próxima para a mais distante. Uma worktree do Git vale também pelo repositório dela, como a
    /// configuração local do Git: logo depois da raiz da worktree entram o repositório principal e as pastas acima dele.
    static func candidates(for directory: String) -> [String] {
        var out: [String] = []
        var seen = Set<String>()
        func walk(_ start: String) {
            var path = start
            while seen.insert(path).inserted {
                out.append(path)
                if let repo = mainRepository(ofWorktree: path) { walk(repo) }
                if path == "/" { return }
                path = (path as NSString).deletingLastPathComponent
            }
        }
        walk(canonical(directory))
        return out
    }

    /// Numa worktree `.git` é um arquivo com `gitdir: <repo>/.git/worktrees/<nome>`.
    static func mainRepository(ofWorktree path: String) -> String? {
        let file = (path as NSString).appendingPathComponent(".git")
        var info = stat()
        guard lstat(file, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_size < 8192,
              let text = try? String(contentsOfFile: file, encoding: .utf8), text.hasPrefix("gitdir:") else { return nil }
        let target = text.dropFirst("gitdir:".count).trimmingCharacters(in: .whitespacesAndNewlines)
        guard let range = target.range(of: "/.git/worktrees/", options: .backwards) else { return nil }
        let repo = String(target[..<range.lowerBound])
        return repo.hasPrefix("/") ? canonical(repo) : nil
    }
}

/// As contas de um agente, em `~/.claude-accounts/accounts.json`: quais existem, a de todo lugar e as escolhas por pasta. Vale sozinho,
/// como o `git config`: o app e o `racky account` são duas telas do mesmo arquivo. Nunca lê, copia nem guarda um login.
///
/// Sem o arquivo existe só a conta principal e nada é criado. Leitura tolerante, gravação atômica sob trava entre processos, e os
/// campos que esta versão não conhece ficam como estavam.
public struct AccountRegistry: Sendable {
    public let home: URL
    public let kind: AccountKind

    public init(home: URL, kind: AccountKind = .claude) {
        self.home = home; self.kind = kind
    }

    /// Home do processo: `RACKY_USER_HOME` (testes), senão `HOME`, senão a do sistema.
    public static func processHome(_ environment: [String: String] = ProcessInfo.processInfo.environment) -> URL {
        for key in ["RACKY_USER_HOME", "HOME"] {
            if let path = environment[key], path.hasPrefix("/") { return URL(fileURLWithPath: path, isDirectory: true) }
        }
        return FileManager.default.homeDirectoryForCurrentUser
    }

    public var mainFolder: URL { home.appendingPathComponent(kind.mainFolder, isDirectory: true) }
    public var root: URL { home.appendingPathComponent(kind.registryFolder, isDirectory: true) }
    public var file: URL { root.appendingPathComponent("accounts.json") }

    // MARK: Leitura

    public func load() -> AccountSnapshot {
        switch read() {
        case .missing: snapshot([:])
        case .damaged: snapshot([:], damaged: true)
        case .object(let object): snapshot(object)
        }
    }

    private enum Contents { case missing, damaged, object([String: Any]) }

    private func read() -> Contents {
        guard let data = FileManager.default.contents(atPath: file.path) else {
            return FileManager.default.fileExists(atPath: file.path) ? .damaged : .missing
        }
        guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return .damaged }
        return .object(object)
    }

    private func snapshot(_ object: [String: Any], damaged: Bool = false) -> AccountSnapshot {
        var accounts: [AgentAccount] = []
        var main = AgentAccount(id: AgentAccount.mainID, name: nil, folder: mainFolder)
        for entry in (object["accounts"] as? [Any])?.compactMap({ $0 as? [String: Any] }) ?? [] {
            guard let id = entry["id"] as? String, Self.isValidID(id) else { continue }
            let name = (entry["name"] as? String).flatMap(Self.cleanName), email = (entry["email"] as? String).flatMap(Self.cleanEmail)
            if id == AgentAccount.mainID {
                // "Default" foi gravado por versões que davam nome à principal sozinhas.
                main.givenName = name == "Default" ? nil : name
                main.email = email
                continue
            }
            guard !accounts.contains(where: { $0.id == id }) else { continue }
            let folder = (entry["folder"] as? String).flatMap { $0.hasPrefix("/") ? URL(fileURLWithPath: $0, isDirectory: true) : nil } ?? defaultFolder(id)
            accounts.append(AgentAccount(id: id, name: name, email: email, folder: folder))
        }
        let folders = (object["folders"] as? [String: Any])?.compactMapValues { $0 as? String } ?? [:]
        return AccountSnapshot(
            accounts: [main] + accounts, currentID: object["current"] as? String ?? AgentAccount.mainID, folders: folders, isDamaged: damaged)
    }

    public func defaultFolder(_ id: String) -> URL { root.appendingPathComponent(id, isDirectory: true) }

    /// Pasta de uma conta que uma sessão guardou: a do registro ou, com o registro ilegível, a pasta com o ID dela. `nil` = não existe mais.
    public func folder(ofAccount id: String, in snapshot: AccountSnapshot) -> URL? {
        let folder = snapshot.account(id: id)?.folder ?? (Self.isValidID(id) && snapshot.isDamaged ? defaultFolder(id) : nil)
        guard let folder, FileManager.default.fileExists(atPath: folder.path) else { return nil }
        return folder
    }

    // MARK: Nomes

    /// ID é nome de pasta: minúsculas, dígitos e hífen.
    static func isValidID(_ id: String) -> Bool {
        !id.isEmpty && id.utf8.count <= 64 && id.utf8.allSatisfy { (97 ... 122).contains($0) || (48 ... 57).contains($0) || $0 == 45 }
    }

    static func cleanName(_ text: String) -> String? {
        let name = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, name.count <= 40, !name.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else { return nil }
        return name
    }

    /// Algo com cara de e-mail. Nunca começa com hífen: vira argumento de `claude auth login --email`.
    static func cleanEmail(_ text: String) -> String? {
        let email = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return email.count <= 254 && email.range(of: #"^[A-Za-z0-9][^\s@]*@[^\s@]+\.[^\s@]+$"#, options: .regularExpression) != nil ? email : nil
    }

    static func slug(_ name: String) -> String {
        let folded = name.folding(options: [.diacriticInsensitive, .caseInsensitive, .widthInsensitive], locale: Locale(identifier: "en_US_POSIX")).lowercased()
        let mapped = String(folded.unicodeScalars.map { $0.isASCII && CharacterSet.alphanumerics.contains($0) ? Character($0) : "-" })
        let slug = mapped.split(separator: "-").joined(separator: "-")
        return slug.isEmpty ? "account" : String(slug.prefix(40))
    }

    // MARK: Gravação

    /// Lê, muda e grava sob a trava entre processos (`flock`): dois `racky account` ao mesmo tempo não perdem nada.
    private func mutate<T>(_ body: (inout [String: Any], AccountSnapshot) throws -> T) throws -> T {
        do {
            try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        } catch { throw AccountError.io("Couldn't create \(root.path).") }
        let lock = open(root.appendingPathComponent(".lock").path, O_CREAT | O_RDWR | O_CLOEXEC, 0o600)
        guard lock >= 0 else { throw AccountError.io("Couldn't write to \(root.path).") }
        defer { close(lock) }
        while flock(lock, LOCK_EX) != 0 {
            guard errno == EINTR else { throw AccountError.io("Couldn't lock \(root.path).") }
        }
        var object: [String: Any]
        switch read() {
        case .missing: object = ["version": 1]
        case .damaged: throw AccountError.damaged(file.path)
        case .object(let existing): object = existing
        }
        let result = try body(&object, snapshot(object))
        do {
            let data = try JSONSerialization.data(withJSONObject: object, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
            try data.write(to: file, options: .atomic)
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
        } catch { throw AccountError.io("Couldn't write \(file.path).") }
        return result
    }

    /// Troca os campos conhecidos de uma conta e deixa os outros; cria a entrada se não havia.
    private static func set(_ account: AgentAccount, in object: inout [String: Any]) {
        var list = object["accounts"] as? [Any] ?? []
        let index = list.firstIndex { ($0 as? [String: Any])?["id"] as? String == account.id }
        var entry = index.flatMap { list[$0] as? [String: Any] } ?? [:]
        entry["id"] = account.id
        entry["name"] = account.givenName
        entry["email"] = account.email
        entry["folder"] = account.folder.path
        if let index { list[index] = entry } else if account.isMain { list.insert(entry, at: 0) } else { list.append(entry) }
        object["accounts"] = list
    }

    /// Conta nova com pasta própria, pelo e-mail dela ou por um nome. Quem chama entrega o que fazer com a pasta (`AccountFolder.create`); se falhar, nada é registrado.
    @discardableResult
    public func add(name raw: String) throws -> (account: AgentAccount, report: AccountFolder.Report) {
        let email = Self.cleanEmail(raw)
        guard let name = email ?? Self.cleanName(raw) else { throw AccountError.invalidName }
        return try mutate { object, snapshot in
            if let taken = snapshot.account(named: name) { throw AccountError.nameTaken(taken.name) }
            // O login no Keychain é preso ao caminho: o ID de uma conta removida não volta, senão a nova nasceria com o login da antiga.
            let used = Set(snapshot.accounts.map(\.id) + (object["removed"] as? [String] ?? []))
            let base = Self.slug(name)
            var id = base, n = 2
            while used.contains(id) || id == AgentAccount.mainID || FileManager.default.fileExists(atPath: defaultFolder(id).path) {
                id = "\(base)-\(n)"
                n += 1
            }
            let account = AgentAccount(id: id, name: email == nil ? name : nil, email: email, folder: defaultFolder(id))
            let report = try AccountFolder(registry: self).create(account)
            Self.set(snapshot.main, in: &object)
            Self.set(account, in: &object)
            if object["current"] == nil { object["current"] = AgentAccount.mainID }
            return (account, report)
        }
    }

    public func rename(id: String, to raw: String) throws {
        guard let name = Self.cleanEmail(raw) ?? Self.cleanName(raw) else { throw AccountError.invalidName }
        try mutate { object, snapshot in
            guard var account = snapshot.account(id: id) else { throw AccountError.notFound(id) }
            if let other = snapshot.account(named: name), other.id != id { throw AccountError.nameTaken(other.name) }
            // Voltar ao e-mail é ficar sem nome próprio.
            account.givenName = name == account.email ? nil : name
            Self.set(account, in: &object)
        }
    }

    /// Guarda o e-mail que o Claude disse de cada conta, para o nome dela nunca ficar para trás. Sem registro (uma conta só) nada é criado.
    public func remember(emails: [String: String]) throws {
        let known = load()
        guard case .object = read(), emails.contains(where: { id, email in known.account(id: id).map { $0.email != email } ?? false }) else { return }
        try mutate { object, snapshot in
            for (id, email) in emails {
                guard var account = snapshot.account(id: id), account.email != email, let email = Self.cleanEmail(email) else { continue }
                account.email = email
                Self.set(account, in: &object)
            }
        }
    }

    /// A conta de todo lugar.
    public func use(id: String) throws {
        try mutate { object, snapshot in
            guard snapshot.account(id: id) != nil else { throw AccountError.notFound(id) }
            object["current"] = id
        }
    }

    /// A conta desta pasta e do que está dentro dela; `nil` esquece a escolha. Fica no registro, nunca dentro da pasta.
    public func use(id: String?, inFolder path: String) throws {
        let key = AccountPaths.canonical(path)
        try mutate { object, snapshot in
            var folders = object["folders"] as? [String: Any] ?? [:]
            if let id {
                guard snapshot.account(id: id) != nil else { throw AccountError.notFound(id) }
                folders[key] = id
            } else {
                folders[key] = nil
            }
            object["folders"] = folders
        }
    }

    /// Tira a conta do registro e entrega a pasta a `trash` (o Lixo). As escolhas que apontavam para ela somem; se era a de todo
    /// lugar, volta a principal. O login que o Claude guardou no Keychain não é tocado.
    public func remove(id: String, trash: (URL) throws -> Void) throws {
        guard id != AgentAccount.mainID else { throw AccountError.mainCannotBeRemoved }
        try mutate { object, snapshot in
            guard let account = snapshot.account(id: id) else { throw AccountError.notFound(id) }
            // Só vai para o Lixo o que nasceu aqui: uma pasta apontada à mão em `accounts.json` fica onde está.
            if account.folder.standardizedFileURL.path == defaultFolder(id).standardizedFileURL.path, FileManager.default.fileExists(atPath: account.folder.path) {
                do { try trash(account.folder) } catch { throw AccountError.io("Couldn't move \(account.folder.path) to the Trash.") }
            }
            object["accounts"] = (object["accounts"] as? [Any] ?? []).filter { ($0 as? [String: Any])?["id"] as? String != id }
            if object["current"] as? String == id { object["current"] = AgentAccount.mainID }
            object["folders"] = (object["folders"] as? [String: Any] ?? [:]).filter { $0.value as? String != id }
            object["removed"] = (object["removed"] as? [String] ?? []) + [id]
        }
    }

    /// Há pasta do registro? Com uma conta só, não.
    public var isPresent: Bool { FileManager.default.fileExists(atPath: root.path) }

    /// Manda uma pasta para o Lixo da home deste registro.
    public func moveToTrash(_ folder: URL) throws {
        let redirected = home.path != FileManager.default.homeDirectoryForCurrentUser.path
        try Self.moveToTrash(folder, environment: redirected ? ["RACKY_USER_HOME": home.path] : [:])
    }

    /// Move para o Lixo. Com a home trocada (`RACKY_USER_HOME`), para o `.Trash` dela, nunca para o de quem roda os testes.
    public static func moveToTrash(_ url: URL, environment: [String: String] = ProcessInfo.processInfo.environment) throws {
        guard let home = environment["RACKY_USER_HOME"], !home.isEmpty else {
            try FileManager.default.trashItem(at: url, resultingItemURL: nil)
            return
        }
        let trash = URL(fileURLWithPath: home, isDirectory: true).appendingPathComponent(".Trash", isDirectory: true)
        try FileManager.default.createDirectory(at: trash, withIntermediateDirectories: true)
        try FileManager.default.moveItem(at: url, to: trash.appendingPathComponent("\(url.lastPathComponent)-\(UUID().uuidString.prefix(8))"))
    }

    /// A pasta em que "só nesta pasta" grava: numa worktree, o repositório dela (senão a próxima worktree não herdaria a escolha).
    public func choiceFolder(for directory: String) -> String {
        let path = AccountPaths.canonical(directory)
        return AccountPaths.mainRepository(ofWorktree: path) ?? path
    }

    // MARK: Lançamento

    /// Valor da variável para rodar o CLI nesta pasta; `nil` = a principal (sem a variável). Refaz os links que faltam.
    public func environmentValue(directory: String) -> String? {
        let snapshot = load()
        guard snapshot.hasChoice else { return nil }
        let account = snapshot.resolve(directory: directory).account
        guard !account.isMain, let folder = folder(ofAccount: account.id, in: snapshot) else { return nil }
        AccountFolder(registry: self).repairLinks(folder)
        return folder.path
    }
}
