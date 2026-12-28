import ArgumentParser
import Foundation

/// `racky files --folder <pasta>`: servidor MCP stdio com ferramentas de arquivo presas a uma pasta. É como uma sessão de conserto no Codex trabalha: sem
/// terminal ele não lê arquivo nenhum, e com terminal ele leria o Mac inteiro. Não fala com o app nem com a rede.
struct FilesCommand: AsyncParsableCommand {
    static let configuration = CommandConfiguration(
        commandName: "files", abstract: "MCP stdio server that reads and writes files of one folder (used by the repair of a pipeline).", shouldDisplay: false)

    @Option(name: .long, help: "The only folder these tools can see.")
    var folder: String

    func run() async throws {
        guard let tools = FolderTools(folder) else { throw ValidationError("This folder does not exist: \(folder)") }
        let stdout = McpStdout()
        for try await line in FileHandle.standardInput.bytes.lines where !line.isEmpty {
            if let reply = tools.reply(to: Data(line.utf8)) { await stdout.write(reply) }
        }
    }
}

struct FolderTools: Sendable {
    struct Refusal: Error { let text: String }

    /// A pasta sem links: a comparação é sempre entre caminhos de verdade.
    let root: String
    static let mostBytes = 200_000

    init?(_ folder: String) {
        var directory: ObjCBool = false
        guard folder.hasPrefix("/"), FileManager.default.fileExists(atPath: folder, isDirectory: &directory), directory.boolValue, let real = Self.real(folder) else { return nil }
        root = real
    }

    private static func real(_ path: String) -> String? {
        guard let found = realpath(path, nil) else { return nil }
        defer { free(found) }
        return String(cString: found)
    }

    /// Onde o caminho cai de verdade. Um link que sai da pasta, um `..` ou um caminho de fora é recusado, também para um arquivo que ainda não existe.
    func locate(_ path: String) throws -> String {
        let refusal = Refusal(text: "\(path) is outside this folder. Only files of this repair can be used.")
        guard !path.contains("\0") else { throw refusal }
        var parts = (path.hasPrefix("/") ? path : root + "/" + path).split(separator: "/").map(String.init).filter { $0 != "." }
        guard !parts.contains("..") else { throw refusal }
        var missing: [String] = []
        while true {
            let here = "/" + parts.joined(separator: "/")
            if let real = Self.real(here) {
                guard real == root || real.hasPrefix(root + "/") else { throw refusal }
                return missing.isEmpty ? real : real + "/" + missing.joined(separator: "/")
            }
            // Um link quebrado também aponta para algum lugar: escrever nele criaria o arquivo lá.
            if (try? FileManager.default.destinationOfSymbolicLink(atPath: here)) != nil { throw refusal }
            guard let last = parts.popLast() else { throw refusal }
            missing.insert(last, at: 0)
        }
    }

    func call(_ name: String, _ arguments: [String: Any]) throws -> String {
        func text(_ key: String) throws -> String {
            guard let value = arguments[key] as? String else { throw Refusal(text: "\(key) is missing.") }
            return value
        }
        switch name {
        case "list_files":
            let start = try locate(arguments["path"] as? String ?? ".")
            guard let walk = FileManager.default.enumerator(atPath: start) else { throw Refusal(text: "There is no such folder.") }
            var lines: [String] = []
            for case let one as String in walk where lines.count < 2000 {
                let type = walk.fileAttributes?[.type] as? FileAttributeType
                if type == .typeRegular { lines.append("\(one) (\((walk.fileAttributes?[.size] as? Int) ?? 0) bytes)") }
            }
            return lines.isEmpty ? "No files here." : lines.sorted().joined(separator: "\n")
        case "read_file":
            let path = try text("path"), data = try contents(path)
            guard let all = String(data: data, encoding: .utf8) else { throw Refusal(text: "\(path) is not text (\(data.count) bytes).") }
            let lines = all.split(separator: "\n", omittingEmptySubsequences: false)
            let from = max(1, arguments["from_line"] as? Int ?? 1)
            guard from <= lines.count else { return "\(path) has \(lines.count) lines." }
            var taken: [Substring] = [], size = 0
            for line in lines[(from - 1)...] {
                size += line.utf8.count + 1
                if size > Self.mostBytes, !taken.isEmpty { return taken.joined(separator: "\n") + "\n[Cut here. Go on with from_line \(from + taken.count).]" }
                taken.append(line)
            }
            return taken.joined(separator: "\n")
        case "write_file":
            let path = try text("path")
            try write(Data(try text("content").utf8), path)
            return "Saved \(path)."
        case "replace_text":
            let path = try text("path"), old = try text("old"), new = try text("new")
            guard let all = String(data: try contents(path), encoding: .utf8) else { throw Refusal(text: "\(path) is not text.") }
            let pieces = all.components(separatedBy: old)
            guard !old.isEmpty, pieces.count == 2 else {
                throw Refusal(text: pieces.count < 2 || old.isEmpty ? "That text is not in \(path)." : "That text is \(pieces.count - 1) times in \(path). Give a longer piece.")
            }
            try write(Data(pieces.joined(separator: new).utf8), path)
            return "Changed \(path)."
        default: throw Refusal(text: "There is no tool called \(name).")
        }
    }

    private func contents(_ path: String) throws -> Data {
        let file = try locate(path)
        guard (try? FileManager.default.attributesOfItem(atPath: file))?[.type] as? FileAttributeType == .typeRegular, let data = FileManager.default.contents(atPath: file)
        else { throw Refusal(text: "There is no file called \(path).") }
        return data
    }

    private func write(_ data: Data, _ path: String) throws {
        let file = try locate(path)
        do {
            try FileManager.default.createDirectory(atPath: (file as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
            try data.write(to: URL(fileURLWithPath: file))
        } catch { throw Refusal(text: "\(path) could not be saved.") }
    }

    // MARK: MCP

    func reply(to line: Data) -> Data? {
        guard let request = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any], let id = request["id"], !(id is NSNull) else { return nil }
        let parameters = request["params"] as? [String: Any] ?? [:]
        var answer: [String: Any] = ["jsonrpc": "2.0", "id": id]
        switch request["method"] as? String {
        case "initialize":
            answer["result"] = [
                "protocolVersion": parameters["protocolVersion"] as? String ?? "2025-06-18", "capabilities": ["tools": [String: Any]()],
                "serverInfo": ["name": "racky-files", "version": "1"],
                "instructions": "The only way to read and write files in this session. Paths are relative to the folder of the repair.",
            ] as [String: Any]
        case "ping": answer["result"] = [String: Any]()
        case "tools/list": answer["result"] = ["tools": Self.tools]
        case "tools/call":
            var text = "", failed = false
            do { text = try call(parameters["name"] as? String ?? "", parameters["arguments"] as? [String: Any] ?? [:]) } catch {
                text = (error as? Refusal)?.text ?? "\(error)"; failed = true
            }
            answer["result"] = ["content": [["type": "text", "text": text]], "isError": failed] as [String: Any]
        default: answer["error"] = ["code": -32601, "message": "Unknown method"] as [String: Any]
        }
        return try? JSONSerialization.data(withJSONObject: answer, options: [.withoutEscapingSlashes])
    }

    private static var tools: [[String: Any]] {
        func tool(_ name: String, _ description: String, _ fields: [(String, String, String)], required: [String], reads: Bool) -> [String: Any] {
            let properties = Dictionary(uniqueKeysWithValues: fields.map { ($0.0, ["type": $0.1, "description": $0.2]) })
            return [
                "name": name, "description": description, "annotations": ["readOnlyHint": reads, "openWorldHint": false, "destructiveHint": false],
                "inputSchema": ["type": "object", "properties": properties, "required": required, "additionalProperties": false] as [String: Any],
            ]
        }
        let path = ("path", "string", "Relative to the folder, such as code/steps/clean.py")
        return [
            tool("list_files", "Every file under a folder, with its size.", [("path", "string", "A folder. Leave it out for all files.")], required: [], reads: true),
            tool("read_file", "The text of a file.", [path, ("from_line", "integer", "First line to read, 1 by default.")], required: ["path"], reads: true),
            tool("write_file", "Save a whole file. Creates it and its folder when they do not exist. Works even when the session says that the file system is read-only.", [path, ("content", "string", "The whole text.")], required: ["path", "content"], reads: false),
            tool("replace_text", "Change one piece of a file. The old text must be there exactly once. Works even when the session says that the file system is read-only.",
                 [path, ("old", "string", "The text that is there."), ("new", "string", "The text that takes its place.")], required: ["path", "old", "new"], reads: false),
        ]
    }
}
