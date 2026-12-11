import RackyDocker
import Foundation

extension ComputerToolService {
    static let tailLimit = 16 * 1024
    static func validName(_ name: String) -> Bool {
        guard let first = name.unicodeScalars.first, first == "_" || (first.isASCII && first.properties.isAlphabetic) else { return false }
        return name.unicodeScalars.allSatisfy { $0 == "_" || ($0.isASCII && ($0.properties.isAlphabetic || ("0"..."9").contains($0))) }
    }

    /// `argv` XOR `shell`, `cwd` dentro de `/work` sem symlink, nomes de env e de segredo válidos.
    func buildExec(_ args: Args, _ c: ManagedComputer, stdin: Data? = nil) throws -> BackendExec {
        let cwd = try PathGuard.boxPath(args.string("cwd") ?? "/work", hostRoot: c.run.work)
        let env = args.stringMap("env") ?? [:]
        for key in env.keys where !Self.validName(key) { throw ToolError.invalid("env name \(key) is not a valid variable name") }
        let secrets = args.strings("secret_env") ?? []
        for key in secrets where !Self.validName(key) { throw ToolError.invalid("secret_env name \(key) is not a valid variable name") }
        return BackendExec(argv: args.strings("argv"), shell: args.string("shell"), cwd: cwd, stdin: stdin, env: env, secretEnv: secrets)
    }

    /// Últimos `limit` bytes como texto, sem cortar um caractere no meio.
    static func tail(_ data: Data, limit: Int = tailLimit) -> (text: String, truncated: Bool) {
        guard data.count > limit else { return (String(decoding: data, as: UTF8.self), false) }
        var slice = data.suffix(limit)
        while let first = slice.first, first & 0xC0 == 0x80 { slice = slice.dropFirst() }  // continuação UTF-8 órfã
        return (String(decoding: slice, as: UTF8.self), true)
    }

    /// Onde fica o log de um comando (`logs/commands/0007.log`); também é a base dos arquivos de transbordo da saída (`BackendExec.spill`).
    static func commandLogFile(_ c: ManagedComputer, number: Int) -> URL {
        c.run.commandsDirectory.appendingPathComponent(String(format: "%04d", number) + ".log")
    }

    /// Um fluxo no log: o começo guardado em memória, o que transbordou para o disco enquanto o comando rodava e, se nem tudo coube
    /// (teto do transbordo ou comando sem transbordo), um aviso com quantos bytes faltam e o fim da saída.
    static func appendStream(to log: FileHandle, head: Data, tail: Data?, total: Int, spill: URL?) throws {
        try log.write(contentsOf: head)
        var written = head.count
        if let spill, let input = try? FileHandle(forReadingFrom: spill) {
            defer { try? input.close(); try? FileManager.default.removeItem(at: spill) }
            while let chunk = try input.read(upToCount: 1 << 20), !chunk.isEmpty {
                try log.write(contentsOf: chunk)
                written += chunk.count
            }
        }
        guard total > written else { return }
        let kept = (tail ?? Data()).suffix(total - written)
        let missing = total - written - kept.count
        if missing > 0 { try log.write(contentsOf: Data("\n[... \(missing) bytes of output not kept ...]\n".utf8)) }
        try log.write(contentsOf: kept)
    }

    func writeCommandLog(_ c: ManagedComputer, number: Int, tool: String, request: BackendExec, outcome: BackendExecOutcome, started: Date) async -> String {
        let logID = String(format: "%04d", number)
        let file = Self.commandLogFile(c, number: number)
        try? FileManager.default.createDirectory(at: c.run.commandsDirectory, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: file.path, contents: nil)
        if let log = try? FileHandle(forWritingTo: file) {
            defer { try? log.close() }
            try? Self.appendStream(
                to: log, head: outcome.stdout, tail: outcome.stdoutTail, total: outcome.stdoutBytes, spill: request.spill.map(BackendExec.stdoutSpill))
            if outcome.stderrBytes > 0 {
                try? log.write(contentsOf: Data("\n--- stderr ---\n".utf8))
                try? Self.appendStream(
                    to: log, head: outcome.stderr, tail: outcome.stderrTail, total: outcome.stderrBytes, spill: request.spill.map(BackendExec.stderrSpill))
            }
        }
        var entry: [String: JSON] = [
            "command": .int(number), "tool": .string(tool), "ts": .double(started.timeIntervalSince1970),
            "ended": .double(Date().timeIntervalSince1970), "ms": .int(outcome.durationMs), "cwd": .string(request.cwd),
            "output_bytes": .int(outcome.stdoutBytes + outcome.stderrBytes), "log_id": .string(logID),
        ]
        if let argv = request.argv { entry["argv"] = .array(argv.map { .string($0) }) }
        if let shell = request.shell { entry["shell"] = .string(shell) }
        if let exit = outcome.exitCode { entry["exit"] = .int(exit) }
        if outcome.timedOut { entry["timed_out"] = true }
        if !request.secretEnv.isEmpty { entry["secret_env"] = .array(request.secretEnv.map { .string($0) }) }  // só os NOMES
        if let stdin = request.stdin { entry["stdin_bytes"] = .int(stdin.count) }
        _ = try? await c.commands.append(entry)
        return logID
    }

    /// Fim de cada fluxo para a resposta da ferramenta (o fim de verdade, mesmo quando a saída passou do teto de memória).
    static func tails(_ outcome: BackendExecOutcome) -> (out: (text: String, truncated: Bool), err: (text: String, truncated: Bool)) {
        var out = tail(outcome.stdoutTail ?? outcome.stdout), err = tail(outcome.stderrTail ?? outcome.stderr)
        if outcome.stdoutTail != nil { out.truncated = true }
        if outcome.stderrTail != nil { err.truncated = true }
        return (out, err)
    }

    func exec(_ args: Args, _ c: ManagedComputer) async throws -> ToolResult {
        var request = try buildExec(args, c, stdin: args.string("stdin").map { Data($0.utf8) })
        let timeout = min(args.double("timeout_s") ?? 45, 50)
        let number = await c.nextCommandNumber()
        request.spill = Self.commandLogFile(c, number: number)
        let started = Date()
        let outcome = try await c.backend.execRun(request, timeout: .milliseconds(Int(timeout * 1000)))
        let logID = await writeCommandLog(c, number: number, tool: "exec", request: request, outcome: outcome, started: started)
        let (out, err) = Self.tails(outcome)
        if outcome.timedOut {
            throw ToolError(.timeout, "the command did not finish in \(timeout) s and was terminated; use exec_start for long commands", details: [
                "log_id": .string(logID), "stdout_tail": .string(out.text), "stderr_tail": .string(err.text),
            ])
        }
        return ToolResult(["exit_code": .int(outcome.exitCode ?? -1), "stdout_tail": .string(out.text), "stderr_tail": .string(err.text),
                           "truncated": .bool(out.truncated || err.truncated), "log_id": .string(logID), "duration_ms": .int(outcome.durationMs)])
    }

    func execStart(_ args: Args, _ c: ManagedComputer) async throws -> ToolResult {
        var request = try buildExec(args, c)
        let number = await c.nextCommandNumber()
        request.spill = Self.commandLogFile(c, number: number)
        let jobID = try await c.backend.execStart(request)
        jobs[jobID] = JobMeta(computer: c.name, number: number, request: request, started: Date())
        return ToolResult(["job_id": .string(jobID), "log_id": .string(String(format: "%04d", number))])
    }

    private func job(_ id: String, _ c: ManagedComputer) throws -> JobMeta {
        guard let meta = jobs[id], meta.computer == c.name else { throw ToolError(.notFound, "no job \(id) on this computer") }
        return meta
    }

    func execPoll(_ args: Args, _ c: ManagedComputer) async throws -> ToolResult {
        let id = args.string("job_id") ?? ""
        if let final = try job(id, c).final { return ToolResult(.object(final)) }
        let wait = min(max(args.double("wait_s") ?? 30, 0), 50)
        let outcome = try await c.backend.execPoll(jobID: id, wait: .milliseconds(Int(wait * 1000)))
        return try await jobResult(id, outcome, c)
    }

    func execCancel(_ args: Args, _ c: ManagedComputer) async throws -> ToolResult {
        let id = args.string("job_id") ?? ""
        if let final = try job(id, c).final { return ToolResult(["cancelled": true, "exit_code": final["exit_code"] ?? .null]) }  // já terminado e registrado
        let outcome = try await c.backend.execCancel(jobID: id)
        _ = try await jobResult(id, outcome, c)
        return ToolResult(["cancelled": true, "exit_code": outcome.exitCode.map { .int($0) } ?? .null])
    }

    private func jobResult(_ id: String, _ outcome: BackendExecOutcome, _ c: ManagedComputer) async throws -> ToolResult {
        let (out, err) = Self.tails(outcome)
        var json: [String: JSON] = ["running": .bool(outcome.running), "stdout_tail": .string(out.text), "stderr_tail": .string(err.text)]
        if !outcome.running {
            json["exit_code"] = outcome.exitCode.map { .int($0) } ?? .null
            if var meta = jobs[id], !meta.logged {
                meta.logged = true
                meta.final = json
                jobs[id] = meta
                _ = await writeCommandLog(c, number: meta.number, tool: "exec_start", request: meta.request, outcome: outcome, started: meta.started)
                // Registrado: o backend solta a saída (antes um job terminado ficava na memória do app enquanto o computador vivesse).
                await c.backend.execForget(jobID: id)
            }
        }
        return ToolResult(.object(json))
    }

    /// Ao liberar o computador: jobs que terminaram sem ninguém consultar entram no log de comandos.
    func flushJobLogs(_ c: ManagedComputer) async throws {
        for (id, meta) in jobs where meta.computer == c.name && !meta.logged {
            guard let outcome = try? await c.backend.execPoll(jobID: id, wait: .zero), !outcome.running else { continue }
            _ = try? await jobResult(id, outcome, c)
        }
    }
}
