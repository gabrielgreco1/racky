import RackyProtocol
import Foundation

/// As falas de uma conversa do Claude Code ou do Codex, das linhas do arquivo que o programa escreve. O formato é interno deles e muda: o que este
/// Racky não conhece é pulado.
struct ConversationParser {
    let provider: TerminalProvider
    private(set) var messages: [BridgeChat.Message] = []
    /// Onde começa, no arquivo, a linha de cada fala.
    private(set) var starts: [UInt64] = []
    /// A pessoa interrompeu e nada veio depois.
    private(set) var stopped = false
    private var places: [String: Int] = [:]
    /// Uma resposta do Claude Code vem numa linha por bloco.
    private var reply = ""

    static let longest = 20_000, longestOut = 4_000

    init(_ provider: TerminalProvider) { self.provider = provider }

    /// Só o fim interessa daqui em diante.
    mutating func drop(_ count: Int) {
        guard count > 0 else { return }
        messages.removeFirst(count)
        starts.removeFirst(count)
        places = Dictionary(zip(messages.map(\.id), messages.indices), uniquingKeysWith: { $1 })
        reply = ""
    }

    /// - Parameter answers: só o resultado de ferramentas já vistas; as falas são de outra página.
    mutating func read(_ line: UnsafeRawBufferPointer, at start: UInt64, answers: Bool = false) {
        // A maior parte de um arquivo destes são cópias do pedido ao modelo: não vale o parse.
        let mine = provider == .codex ? JSONLReader.contains(#""event_msg""#, in: line)
            : JSONLReader.contains(#""type":"user""#, in: line) || !answers && JSONLReader.contains(#""type":"assistant""#, in: line)
        guard mine, let object = JSONLReader.object(line) else { return }
        let at = (object["timestamp"] as? String).flatMap(Self.date) ?? messages.last.map { Date(timeIntervalSince1970: $0.at) } ?? .distantPast
        if provider == .codex { codex(object, start, at, answers) } else { claude(object, start, at, answers) }
    }

    private mutating func add(_ message: BridgeChat.Message, _ start: UInt64) {
        guard places[message.id] == nil else { return }  // uma conversa retomada pode repetir linhas
        places[message.id] = messages.count
        messages.append(message)
        starts.append(start)
        stopped = false
    }

    private mutating func interrupted(_ id: String, _ start: UInt64, _ at: Date) {
        guard !stopped else { return }
        add(.init(id: id, role: .note, text: "Stopped by you", at: at), start)
        stopped = true
    }

    private mutating func finish(_ tool: String, ok: Bool, out: String?) {
        guard let place = places[tool], messages[place].tool != nil else { return }
        messages[place].tool?.state = ok ? .ok : .bad
        messages[place].tool?.out = out.flatMap { $0.isEmpty ? nil : Self.cut($0, Self.longestOut) }
    }

    // MARK: Claude Code

    private mutating func claude(_ object: [String: Any], _ start: UInt64, _ at: Date, _ answers: Bool) {
        let type = object["type"] as? String
        guard type == "user" || type == "assistant", let message = object["message"] as? [String: Any],
              !["isMeta", "isSidechain", "isCompactSummary", "isVisibleInTranscriptOnly"].contains(where: { object[$0] as? Bool == true }) else { return }
        let id = object["uuid"] as? String ?? "at-\(start)"
        let parts = message["content"] as? [[String: Any]] ?? (message["content"] as? String).map { [["type": "text", "text": $0]] } ?? []
        if type == "assistant" {
            guard !answers else { return }
            let from = message["id"] as? String ?? id
            for part in parts {
                switch part["type"] as? String {
                case "text":
                    guard let text = Self.words(part["text"]) else { continue }
                    if reply == from, let last = messages.last, last.role == .assistant {
                        if last.id != id { messages[messages.count - 1].text = Self.cut((last.text ?? "") + "\n\n" + text, Self.longest) }
                    } else { add(.init(id: id, role: .assistant, text: Self.cut(text, Self.longest), at: at), start) }
                    reply = from
                case "tool_use":
                    let tool = Self.claudeTool(part["name"] as? String ?? "Tool", part["input"] as? [String: Any] ?? [:])
                    add(.init(id: part["id"] as? String ?? id, role: .tool, tool: tool, at: at), start)
                default: break
                }
            }
            return
        }
        for part in parts where part["type"] as? String == "tool_result" {
            finish(part["tool_use_id"] as? String ?? "", ok: part["is_error"] as? Bool != true, out: Self.plain(part["content"]))
        }
        guard !answers else { return }
        let said = parts.compactMap { $0["type"] as? String == "text" ? $0["text"] as? String : nil }.joined(separator: "\n")
        let pictures = parts.count { $0["type"] as? String == "image" }
        if said.hasPrefix("[Request interrupted by user") { return interrupted(id, start, at) }
        guard let (role, text) = Self.typed(said) ?? (pictures > 0 ? (.user, "") : nil) else { return }
        let shown = [text, pictures == 0 ? "" : pictures == 1 ? "(1 picture)" : "(\(pictures) pictures)"].filter { !$0.isEmpty }.joined(separator: "\n")
        add(.init(id: id, role: role, text: Self.cut(shown, Self.longest), at: at), start)
    }

    /// O que a pessoa escreveu, sem as etiquetas que o programa põe em volta. nil = não foi ela.
    static func typed(_ text: String) -> (role: ChatDoc.Message.Role, text: String)? {
        guard let text = words(text) else { return nil }
        if let command = inside("command-name", text) {
            return (.user, [command, inside("command-args", text) ?? ""].filter { !$0.isEmpty }.joined(separator: " "))
        }
        if let command = inside("bash-input", text) { return (.user, "! " + command) }
        if text.hasPrefix("<local-command-stdout>") || text.hasPrefix("<bash-stdout>") {
            let out = (inside("local-command-stdout", text) ?? inside("bash-stdout", text) ?? "").replacing(/\u{1B}\[[0-9;?]*[A-Za-z]/, with: "")
            return out.isEmpty ? nil : (.note, out)
        }
        return text.prefixMatch(of: /<[a-z]+[-_][a-z_-]+>/) == nil ? (.user, text) : nil
    }

    private static func inside(_ tag: String, _ text: String) -> String? {
        guard let open = text.range(of: "<\(tag)>"), let close = text.range(of: "</\(tag)>", range: open.upperBound ..< text.endIndex) else { return nil }
        return String(text[open.upperBound ..< close.lowerBound]).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// O texto de um conteúdo que pode ser uma frase ou uma lista de partes.
    private static func plain(_ content: Any?) -> String? {
        if let text = content as? String { return text }
        return (content as? [[String: Any]])?.compactMap { ($0["type"] as? String)?.lowercased() == "text" ? $0["text"] as? String : nil }.joined(separator: "\n")
    }

    private static func claudeTool(_ name: String, _ input: [String: Any]) -> ChatDoc.Message.Tool {
        func text(_ key: String) -> String? { words(input[key]) }
        let file = (text("file_path") ?? text("notebook_path")).map { ($0 as NSString).lastPathComponent } ?? "a file"
        let path = text("file_path") ?? text("notebook_path")
        let (title, detail): (String, String?) = switch name {
        case "Bash": (text("description") ?? "Ran a command", text("command"))
        case "Read": ("Read \(file)", path)
        case "Write": ("Wrote \(file)", path)
        case "Edit", "MultiEdit", "NotebookEdit": ("Changed \(file)", path)
        case "Grep", "Glob": ("Searched the files", text("pattern"))
        case "WebFetch": ("Opened \(text("url").flatMap { URL(string: $0)?.host() } ?? "a page")", text("url"))
        case "WebSearch": ("Searched the web", text("query"))
        case "Task", "Agent": (text("description") ?? "Started an agent", text("subagent_type"))
        case "TodoWrite", "TaskCreate", "TaskUpdate": ("Updated its list", text("subject"))
        case "Skill": ("Read its instructions", text("skill"))
        case "AskUserQuestion": ("Asked you a question", ((input["questions"] as? [[String: Any]])?.first?["question"] as? String))
        default: named(name)
        }
        return .init(name: name, title: cut(title, 200), text: detail.map { cut($0, longestOut) }, state: .running)
    }

    /// `mcp__racky__boxes_reserve` é "boxes reserve", do racky.
    private static func named(_ name: String) -> (String, String?) {
        let parts = name.components(separatedBy: "__")
        guard parts.count >= 3, parts[0] == "mcp" else { return (name, nil) }
        return ("Used " + parts[2...].joined(separator: " ").replacing("_", with: " "), parts[1])
    }

    // MARK: Codex

    private mutating func codex(_ object: [String: Any], _ start: UInt64, _ at: Date, _ answers: Bool) {
        guard object["type"] as? String == "event_msg", let payload = object["payload"] as? [String: Any], let type = payload["type"] as? String else { return }
        if let (mine, said) = Self.codexSaid(payload) {
            guard !answers, let (role, text) = mine ? Self.typed(said) : (.assistant, said) else { return }
            add(.init(id: (payload["item"] as? [String: Any])?["id"] as? String ?? "at-\(start)", role: role, text: Self.cut(text, Self.longest), at: at), start)
            return
        }
        switch type {
        case "turn_aborted": if !answers { interrupted("at-\(start)", start, at) }
        case "item_started", "item_completed":
            guard let item = payload["item"] as? [String: Any], let tool = Self.codexTool(item) else { return }
            let id = item["id"] as? String ?? "at-\(start)", over = type == "item_completed"
            if !answers { add(.init(id: id, role: .tool, tool: tool, at: at), start) }
            if over { finish(id, ok: Self.worked(item), out: Self.words(item["aggregated_output"]) ?? Self.plain((item["result"] as? [String: Any])?["content"])) }
        default: break
        }
    }

    /// O que a pessoa ou o Codex disse nesta linha. Até a 0.121 vinha solto; hoje é um item com partes ("text" na pessoa, "Text" no agente).
    static func codexSaid(_ payload: [String: Any]) -> (mine: Bool, text: String)? {
        switch payload["type"] as? String {
        case "user_message": return words(payload["message"]).map { (true, $0) }
        case "agent_message": return words(payload["message"]).map { (false, $0) }
        case "item_completed":
            guard let item = payload["item"] as? [String: Any] else { return nil }
            switch (item["type"] as? String)?.lowercased() {
            case "usermessage": return words(plain(item["content"])).map { (true, $0) }
            case "agentmessage": return words(plain(item["content"])).map { (false, $0) }
            case "plan": return words(item["text"]).map { (false, $0) }
            default: return nil
            }
        default: return nil
        }
    }

    private static func codexTool(_ item: [String: Any]) -> ChatDoc.Message.Tool? {
        let found: (name: String, title: String, text: String?)? = switch (item["type"] as? String)?.lowercased() {
        case "commandexecution":
            // `["bash", "-lc", "make"]`: o que interessa é o fim.
            ("Bash", "Ran a command", words(item["command"]) ?? (item["command"] as? [String]).flatMap { $0.count > 2 && $0[1].hasPrefix("-") ? $0.last : $0.joined(separator: " ") })
        case "filechange":
            changed((item["changes"] as? [String: Any]).map { $0.keys.sorted() } ?? (item["changes"] as? [[String: Any]])?.compactMap { $0["path"] as? String } ?? [])
        case "mcptoolcall": ("MCP", "Used " + (words(item["tool"]) ?? "a tool").replacing("_", with: " "), words(item["server"]))
        case "websearch": ("WebSearch", "Searched the web", words(item["query"]))
        case "imageview": ("Read", "Looked at a picture", words(item["path"]))
        case "subagentactivity", "collabagenttoolcall": ("Agent", "Worked with another agent", nil)
        default: nil
        }
        return found.map { .init(name: $0.name, title: cut($0.title, 200), text: $0.text.map { cut($0, longestOut) }, state: .running) }
    }

    private static func changed(_ files: [String]) -> (String, String, String?) {
        let title = files.count == 1 ? (files[0] as NSString).lastPathComponent : files.isEmpty ? "files" : "\(files.count) files"
        return ("Edit", "Changed \(title)", files.isEmpty ? nil : files.joined(separator: "\n"))
    }

    private static func worked(_ item: [String: Any]) -> Bool {
        if let code = (item["exit_code"] as? NSNumber)?.intValue { return code == 0 }
        return !["failed", "declined", "error"].contains((item["status"] as? String)?.lowercased() ?? "")
    }

    // MARK: Contas

    private static func words(_ value: Any?) -> String? {
        guard let text = (value as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else { return nil }
        return text
    }

    static func cut(_ text: String, _ most: Int) -> String { text.count <= most ? text : text.prefix(most) + "…" }

    static func date(_ text: String) -> Date? {
        (try? Date(text, strategy: Date.ISO8601FormatStyle(includingFractionalSeconds: true))) ?? (try? Date(text, strategy: .iso8601))
    }
}
