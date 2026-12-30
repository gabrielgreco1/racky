import RackyPlatform
import ArgumentParser
import Foundation

/// `racky account`: as contas do Claude, a de todo lugar e a de cada pasta, como `git config --global` e `--local`. O mesmo registro do app.
struct AccountCommand: AsyncParsableCommand {
    static let configuration = CommandConfiguration(
        commandName: "account", abstract: "Choose which Claude account to use, everywhere or in one folder.",
        subcommands: [List.self, Use.self, Add.self, Remove.self, Path.self, Shell.self], defaultSubcommand: List.self)

    static func write(_ text: String) { FileHandle.standardOutput.write(Data((text + "\n").utf8)) }
    static var registry: AccountRegistry { AccountRegistry(home: AccountRegistry.processHome()) }
    static var here: String { FileManager.default.currentDirectoryPath }

    static func short(_ path: String) -> String {
        // A escolha guarda o caminho real; a home pode ter vindo por um link.
        let homes = [registry.home.path, registry.choiceFolder(for: registry.home.path)]
        guard let home = homes.first(where: { path == $0 || path.hasPrefix($0 + "/") }) else { return path }
        return "~" + path.dropFirst(home.count)
    }

    static func account(_ name: String, in snapshot: AccountSnapshot) throws -> AgentAccount {
        if snapshot.isDamaged { throw AccountError.damaged(registry.file.path) }
        guard let account = snapshot.account(named: name) else { throw AccountError.notFound(name) }
        return account
    }

    struct List: AsyncParsableCommand {
        static let configuration = CommandConfiguration(abstract: "List the accounts. * marks the one used in this folder.")
        func run() async throws {
            let snapshot = registry.load()
            if snapshot.isDamaged { throw AccountError.damaged(registry.file.path) }
            let used = snapshot.resolve(directory: here)
            let width = snapshot.accounts.map(\.name.count).max() ?? 0
            for account in snapshot.accounts {
                var notes: [String] = []
                if account.givenName != nil, let email = account.email { notes.append(email) }
                if account.id == used.account.id, let folder = used.localFolder { notes.append("chosen in \(short(folder))") }
                if snapshot.hasChoice, account.id == snapshot.current.id { notes.append("everywhere") }
                let mark = account.id == used.account.id ? "*" : " "
                let name = account.name.padding(toLength: width, withPad: " ", startingAt: 0)
                write("\(mark) \(name)  \(short(account.folder.path))" + (notes.isEmpty ? "" : "  (\(notes.joined(separator: ", ")))"))
            }
        }
    }

    struct Use: AsyncParsableCommand {
        static let configuration = CommandConfiguration(abstract: "Use an account everywhere, or only in this folder with --here.")
        @Argument(help: "The account name.") var name: String?
        @Flag(name: .long, help: "Only in this folder and the ones inside it.") var here = false
        @Flag(name: .long, help: "Forget the choice made for this folder.") var clear = false

        func validate() throws {
            if clear, name != nil { throw ValidationError("--clear takes no account name.") }
            if !clear, name == nil { throw ValidationError("Which account? Run `racky account` to list them.") }
        }

        func run() async throws {
            let registry = AccountCommand.registry, folder = AccountCommand.here
            if clear {
                let snapshot = registry.load()
                guard case .folder(let path) = snapshot.resolve(directory: folder).reason else {
                    write("No account was chosen for this folder.")
                    return
                }
                try registry.use(id: nil, inFolder: path)
                write("\(short(path)) uses \(registry.load().resolve(directory: folder).account.name) again.")
                return
            }
            let account = try AccountCommand.account(name ?? "", in: registry.load())
            if here {
                try registry.use(id: account.id, inFolder: folder)
                write("Using \(account.name) in \(short(folder)).")
            } else {
                try registry.use(id: account.id)
                write("Using \(account.name) everywhere.")
                if case .folder(let path) = registry.load().resolve(directory: folder).reason {
                    write("\(short(path)) keeps its own choice. Run `racky account use --clear` to forget it.")
                }
            }
        }
    }

    struct Add: AsyncParsableCommand {
        static let configuration = CommandConfiguration(abstract: "Add an account with its own folder. You sign in inside Claude.")
        @Argument(help: "Its email, or a name like Work.") var name: String
        func run() async throws {
            let (account, report) = try registry.add(name: name)
            write("Added \(account.name) in \(short(account.folder.path)).")
            if !report.skippedMCPServers.isEmpty {
                write("These MCP servers carry a secret and were left out: \(report.skippedMCPServers.joined(separator: ", ")).")
            }
            if !report.sharedSignIn.isEmpty {
                write("Your settings.json sets \(report.sharedSignIn.joined(separator: ", ")), so every account signs in with it.")
            }
            write("Sign in with:\n  CLAUDE_CONFIG_DIR=\"\(account.folder.path)\" claude auth login\(account.email.map { " --email \($0)" } ?? "")")
        }
    }

    struct Remove: AsyncParsableCommand {
        static let configuration = CommandConfiguration(abstract: "Remove an account and move its folder to the Trash.")
        @Argument(help: "The account name.") var name: String
        @Flag(name: [.customShort("y"), .long], help: "Don't ask.") var yes = false
        func run() async throws {
            let account = try AccountCommand.account(name, in: registry.load())
            if account.isMain { throw AccountError.mainCannotBeRemoved }
            if !yes {
                FileHandle.standardOutput.write(Data("Move \(short(account.folder.path)) to the Trash? Conversations, settings and skills stay. [y/N] ".utf8))
                guard let answer = readLine()?.lowercased(), ["y", "yes"].contains(answer) else {
                    write("Nothing changed.")
                    throw ExitCode(1)
                }
            }
            try registry.remove(id: account.id) { try AccountRegistry.moveToTrash($0) }
            write("Removed \(account.name).")
        }
    }

    struct Path: AsyncParsableCommand {
        static let configuration = CommandConfiguration(abstract: "Print the folder of the account used here. Empty for the first account.")
        func run() async throws {
            if let path = registry.environmentValue(directory: here) { write(path) }
        }
    }

    struct Shell: AsyncParsableCommand {
        static let configuration = CommandConfiguration(abstract: "Print a claude function for ~/.zshrc that uses the chosen account.")
        func run() async throws {
            let helper = Bundle.main.executableURL?.resolvingSymlinksInPath().path ?? CommandLine.arguments[0]
            write(AccountShell.function(helper: helper))
        }
    }
}
