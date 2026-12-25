import RackyPlatform
import Foundation

/// O que a conversa do Codex diz de si no arquivo dela (`rollout-*.jsonl`): o Codex não avisa o Racky como o Claude Code. Só leitura.
/// Um pedido de permissão não vai para o arquivo: quem olha a tela é que o vê.
public struct CodexTurn: Equatable, Sendable {
    public var working = false
    /// A última fala do agente.
    public var said = ""

    public init() {}

    /// Uma linha do arquivo. As que não falam do turno são puladas, também as de uma versão que este Racky não conhece.
    mutating func read(_ line: Data) {
        // A maioria das linhas é saída de comando; o parse delas custa caro e não diz nada.
        guard line.range(of: Data(#""event_msg""#.utf8)) != nil,
              let object = try? JSONSerialization.jsonObject(with: line) as? [String: Any], object["type"] as? String == "event_msg",
              let payload = object["payload"] as? [String: Any] else { return }
        switch payload["type"] as? String {
        case "task_started", "user_message": working = true
        case "task_complete":
            working = false
            if let last = payload["last_agent_message"] as? String, !last.isEmpty { said = last }
        case "turn_aborted": working = false
        case "agent_message": if let text = payload["message"] as? String, !text.isEmpty { said = text }
        case "item_completed":
            guard let item = payload["item"] as? [String: Any], (item["type"] as? String)?.lowercased() == "agentmessage",
                  let parts = item["content"] as? [[String: Any]] else { return }
            let text = parts.compactMap { ($0["type"] as? String)?.lowercased() == "text" ? $0["text"] as? String : nil }.joined()
            if !text.isEmpty { said = text }
        default: break
        }
    }

    /// Como vai a conversa agora e a cada mudança, até quem lê parar. Uma conversa sem turno ainda não aparece.
    public static func follow(_ conversation: String, in root: URL, every pause: Duration = .milliseconds(500)) -> AsyncStream<CodexTurn> {
        AsyncStream { out in
            let reading = Task { @concurrent in
                var turn = CodexTurn(), file: URL?, cursor: FileCursor?
                while !Task.isCancelled {
                    if file == nil { file = await BlockingIOBridge.run { Self.file(of: conversation, in: root) } }
                    if let path = file?.path {
                        let from = cursor, before = turn
                        (turn, cursor) = await BlockingIOBridge.run {
                            var next = before
                            let end = JSONLReader.readLines(path: path, cursor: from) { next.read(Data($0)) }
                            return (next, end)
                        }
                        if turn != before || from == nil && cursor != nil { out.yield(turn) }
                    }
                    try? await Task.sleep(for: file == nil ? .seconds(1) : pause)
                }
                out.finish()
            }
            out.onTermination = { _ in reading.cancel() }
        }
    }

    /// `AAAA/MM/DD/rollout-<hora>-<conversa>.jsonl`. O dia sai do próprio id (UUIDv7), com um de folga para o fuso.
    static func file(of conversation: String, in root: URL) -> URL? {
        guard let id = UUID(uuidString: conversation) else { return nil }
        let bytes = id.uuid
        let born = [bytes.0, bytes.1, bytes.2, bytes.3, bytes.4, bytes.5].reduce(0.0) { $0 * 256 + Double($1) } / 1000
        for day in [0.0, -1, 1] {
            let date = Calendar.current.dateComponents([.year, .month, .day], from: Date(timeIntervalSince1970: born + day * 86_400))
            let folder = root.appendingPathComponent(String(format: "%04d/%02d/%02d", date.year ?? 0, date.month ?? 0, date.day ?? 0), isDirectory: true)
            let names = (try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? []
            if let name = names.first(where: { $0.hasPrefix("rollout-") && $0.hasSuffix("\(conversation).jsonl") }) { return folder.appendingPathComponent(name) }
        }
        return nil
    }
}
