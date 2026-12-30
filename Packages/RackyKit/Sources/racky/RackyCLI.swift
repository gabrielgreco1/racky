// Helper `racky` (subcomandos `ctl`, `hook`, `mcp`, `files` e `pipeline`).
import RackyPlatform
import RackyProtocol
import ArgumentParser

@main
struct RackyCLI: AsyncParsableCommand {
    static let configuration = CommandConfiguration(
        commandName: "racky",
        abstract: "Racky helper (mcp, hook, ctl, memory, pipeline).",
        subcommands: [CtlCommand.self, HookCommand.self, HookGuardCommand.self, McpCommand.self, FilesCommand.self, MemoryCommand.self, PipelineCommand.self]
    )
}
