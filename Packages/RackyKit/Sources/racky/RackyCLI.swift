// Helper `racky` (subcomandos `ctl`, `hook`, `mcp`, `memory` e `account`).
import RackyPlatform
import RackyProtocol
import ArgumentParser

@main
struct RackyCLI: AsyncParsableCommand {
    static let configuration = CommandConfiguration(
        commandName: "racky",
        abstract: "Racky helper (mcp, hook, ctl, memory, account).",
        subcommands: [CtlCommand.self, HookCommand.self, HookGuardCommand.self, McpCommand.self, MemoryCommand.self, AccountCommand.self]
    )
}
