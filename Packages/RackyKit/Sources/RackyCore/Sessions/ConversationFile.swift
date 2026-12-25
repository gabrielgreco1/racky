import RackyProtocol
import Foundation

/// De qual conversa se trata. O caminho que o próprio agente avisou vale mais que o id: um `/clear` troca de conversa sem avisar o terminal.
public struct ConversationPlace: Equatable, Hashable, Sendable {
    public var provider: TerminalProvider
    public var id: String?
    public var transcript: String?
    public var folder: String

    public init(provider: TerminalProvider, id: String?, transcript: String? = nil, folder: String) {
        self.provider = provider; self.id = id; self.transcript = transcript; self.folder = folder
    }
}

/// Uma página de falas, a mais antiga primeiro.
struct ConversationPage: Equatable {
    var messages: [BridgeChat.Message] = []
    /// O pedido que traz as falas de antes; nil = é o começo.
    var older: String?
    var stopped = false
}

/// O arquivo de uma conversa: as últimas falas, enquanto ele cresce, e as de antes quando alguém as pede. Só leitura, e tudo aqui bloqueia.
struct ConversationFile {
    /// Uma página: falas, e bytes do texto delas (a resposta inteira tem de caber em 2 MB, com cada aspa escrita em dobro).
    static let most = 200, heaviest = 900_000
    private static let step: UInt64 = 1 << 20, deepest: UInt64 = 64 << 20

    let path: String
    private var parser: ConversationParser
    /// O arquivo antes daqui não foi lido.
    private var from: UInt64 = 0
    private var end: UInt64 = 0
    private var file: UInt64 = 0

    init(path: String, provider: TerminalProvider) { self.path = path; parser = ConversationParser(provider) }

    // MARK: Onde está

    static func find(_ place: ConversationPlace, claudeProjects: URL, codexSessions: URL) -> String? {
        let files = FileManager.default
        if let told = place.transcript, told.hasPrefix("/"), told.hasSuffix(".jsonl"), files.fileExists(atPath: told) { return told }
        guard let id = place.id, UUID(uuidString: id) != nil else { return nil }
        if place.provider == .codex { return CodexTurn.file(of: id, in: codexSessions)?.path }
        let here = ConversationHistory.variants(of: place.folder).map(ConversationHistory.claudeDirectoryName(forCwd:))
        let all = here + ((try? files.contentsOfDirectory(atPath: claudeProjects.path)) ?? [])
        return all.lazy.map { claudeProjects.appendingPathComponent("\($0)/\(id).jsonl").path }.first { files.fileExists(atPath: $0) }
    }

    // MARK: As últimas falas

    var page: ConversationPage {
        let first = Self.first(parser)
        return ConversationPage(
            messages: Array(parser.messages[first...]), older: first > 0 || from > 0 ? cursor(first < parser.starts.count ? parser.starts[first] : from) : nil, stopped: parser.stopped)
    }

    /// Lê o que chegou. Devolve se alguma coisa mudou. Um arquivo trocado ou encurtado começa de novo.
    mutating func refresh() -> Bool {
        guard let handle = FileHandle(forReadingAtPath: path) else { return false }
        defer { try? handle.close() }
        var now = stat()
        guard fstat(handle.fileDescriptor, &now) == 0 else { return false }
        let size = UInt64(now.st_size)
        if file != UInt64(now.st_ino) || size < end || size - end > Self.deepest {
            (parser, from, end) = Self.last(of: handle, until: size, parser.provider)
            file = UInt64(now.st_ino)
            return true
        }
        guard size > end else { return false }
        var next = parser
        let read = Self.lines(handle, end, size) { next.read($0, at: $1) }
        end = read
        if next.messages.count > Self.most * 2 {
            next.drop(next.messages.count - Self.most)
            from = next.starts[0]
        }
        let changed = next.messages != parser.messages || next.stopped != parser.stopped
        parser = next
        return changed
    }

    // MARK: As de antes

    private var name: String { ((path as NSString).lastPathComponent as NSString).deletingPathExtension }
    private func cursor(_ start: UInt64) -> String { "\(name.suffix(36)):\(start)" }

    /// nil = este pedido é de outra conversa, ou não é nosso.
    func older(_ cursor: String) -> ConversationPage? {
        let parts = cursor.split(separator: ":", maxSplits: 1)
        guard parts.count == 2, parts[0] == name.suffix(36), let until = UInt64(parts[1]), let handle = FileHandle(forReadingAtPath: path) else { return nil }
        defer { try? handle.close() }
        let size = (try? handle.seekToEnd()) ?? 0
        guard until <= size else { return nil }
        var (parser, from, _) = Self.last(of: handle, until: until, parser.provider)
        // A resposta de uma ferramenta do fim desta página pode estar na seguinte.
        if parser.messages.contains(where: { $0.tool?.state == .running }) {
            _ = Self.lines(handle, until, min(size, until + Self.step), whole: true) { parser.read($0, at: $1, answers: true) }
        }
        let first = Self.first(parser)
        let more = first > 0 || from > 0
        return ConversationPage(messages: Array(parser.messages[first...]), older: more ? self.cursor(first < parser.starts.count ? parser.starts[first] : from) : nil)
    }

    // MARK: Contas

    /// A primeira fala da página: as últimas que cabem.
    private static func first(_ parser: ConversationParser) -> Int {
        var at = parser.messages.count, weight = 0
        while at > 0, parser.messages.count - at < most {
            let one = parser.messages[at - 1]
            weight += 200 + (one.text?.utf8.count ?? 0) + (one.tool.map { $0.title.utf8.count + ($0.text?.utf8.count ?? 0) + ($0.out?.utf8.count ?? 0) } ?? 0)
            if weight > heaviest { break }
            at -= 1
        }
        return at
    }

    /// Lê do fim para trás até juntar uma página.
    private static func last(of handle: FileHandle, until end: UInt64, _ provider: TerminalProvider) -> (ConversationParser, from: UInt64, end: UInt64) {
        var size = step
        while true {
            let from = end > size ? end - size : 0
            var parser = ConversationParser(provider), begins: UInt64?
            let read = lines(handle, from, end, whole: from == 0) { line, start in
                if begins == nil { begins = start }
                parser.read(line, at: start)
            }
            if from == 0 || parser.messages.count >= most || size >= deepest { return (parser, from == 0 ? 0 : begins ?? from, read) }
            size *= 4
        }
    }

    /// As linhas inteiras deste pedaço, e onde a última acaba. Sem `whole`, o pedaço pode começar no meio de uma linha, que fica de fora.
    private static func lines(_ handle: FileHandle, _ from: UInt64, _ end: UInt64, whole: Bool = true, _ body: (UnsafeRawBufferPointer, UInt64) -> Void) -> UInt64 {
        guard end > from, (try? handle.seek(toOffset: from)) != nil, let data = try? handle.read(upToCount: Int(end - from)) else { return from }
        return data.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return from }
            var at = 0, skip = !whole
            while at < raw.count, let found = memchr(base + at, 0x0A, raw.count - at) {
                let stop = base.distance(to: UnsafeRawPointer(found))
                if !skip, stop > at { autoreleasepool { body(UnsafeRawBufferPointer(rebasing: raw[at ..< stop]), from + UInt64(at)) } }
                skip = false
                at = stop + 1
            }
            return from + UInt64(at)
        }
    }
}
