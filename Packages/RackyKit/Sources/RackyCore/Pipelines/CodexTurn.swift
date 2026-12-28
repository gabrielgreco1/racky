import RackyPlatform
import Foundation

/// O que a conversa do Codex diz de si no arquivo dela (`rollout-*.jsonl`): o Codex não avisa o Racky como o Claude Code. Só leitura.
/// Um pedido de permissão não vai para o arquivo: quem olha a tela é que o vê.
public struct CodexTurn: Equatable, Sendable {
    public var working = false
    /// A última fala do agente.
    public var said = ""
    /// Por que o último turno acabou antes do fim: o limite do plano, por exemplo, com a hora em que volta.
    public var trouble = ""

    public init() {}

    /// Uma linha do arquivo. As que não falam do turno são puladas, também as de uma versão que este Racky não conhece.
    mutating func read(_ line: Data) {
        // A maioria das linhas é saída de comando; o parse delas custa caro e não diz nada.
        guard line.range(of: Data(#""event_msg""#.utf8)) != nil,
              let object = try? JSONSerialization.jsonObject(with: line) as? [String: Any], object["type"] as? String == "event_msg",
              let payload = object["payload"] as? [String: Any] else { return }
        switch payload["type"] as? String {
        case "task_started", "user_message": (working, trouble) = (true, "")
        case "task_complete":
            working = false
            trouble = (payload["error"] as? [String: Any])?["message"] as? String ?? ""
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

    /// Quem lê uma conversa e guarda onde parou. Bloqueia.
    public struct Reader: Sendable {
        public private(set) var turn = CodexTurn()
        private let conversation: String, root: URL
        private var file: URL?
        private var cursor: FileCursor?
        /// A conversa já tem um arquivo, e ele foi lido.
        public var hasRead: Bool { cursor != nil }

        public init(_ conversation: String, in root: URL) { self.conversation = conversation; self.root = root }

        /// Lê o que chegou. Diz se há o que contar: a primeira leitura, ou o turno mudou.
        public mutating func read() -> Bool {
            if file == nil { file = CodexTurn.file(of: conversation, in: root) }
            guard let path = file?.path else { return false }
            var next = turn
            let from = cursor
            cursor = JSONLReader.readLines(path: path, cursor: from) { next.read(Data($0)) }
            defer { turn = next }
            return next != turn || from == nil && cursor != nil
        }
    }

    /// Como vai a conversa a cada mudança, até quem lê parar; também agora, se este leitor ainda não leu nada. Uma conversa sem turno ainda não aparece.
    public static func follow(_ reader: Reader, every pause: Duration = .milliseconds(500)) -> AsyncStream<CodexTurn> {
        AsyncStream { out in
            let reading = Task { @concurrent in
                var reader = reader
                while !Task.isCancelled {
                    let last = reader
                    let (next, isNew) = await BlockingIOBridge.run {
                        var reader = last
                        let isNew = reader.read()
                        return (reader, isNew)
                    }
                    reader = next
                    if isNew { out.yield(reader.turn) }
                    try? await Task.sleep(for: reader.hasRead ? pause : max(pause, .seconds(1)))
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
