import Foundation

// As páginas que a web tem e o app já tinha: Sessions, Computers, Data, Library e a conversa. O app monta as linhas de `sessions` e `computers` e
// manda pela ponte (`BridgePush`); por isso essas também se escrevem. A conversa ele manda em `BridgeChat`.

public struct SessionsDoc: Decodable, Equatable, Sendable {
    public struct Row: Codable, Equatable, Identifiable, Sendable {
        public var id: String
        public var mark: DocMark
        public var title: String
        public var text: String
        public var state: DocBadge

        public init(id: String, mark: DocMark, title: String, text: String, state: DocBadge) {
            self.id = id; self.mark = mark; self.title = title; self.text = text; self.state = state
        }

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            self.init(id: try doc.need("id"), mark: doc.mark("mark"), title: doc.text("title"), text: doc.text("text"), state: doc.maybe("state") ?? DocBadge(text: "", tone: .neutral))
        }
    }

    public var rev: Int
    public var title: String
    public var text: String
    /// Por que a página não funciona agora: "Open Racky to use this."
    public var off: String?
    public var empty: DocEmpty?
    public var rows: [Row]

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        rev = doc.count("rev")
        title = doc.text("title")
        text = doc.text("text")
        off = doc.maybe("off")
        empty = doc.maybe("empty")
        rows = doc.list("rows")
    }
}

public struct ComputersDoc: Decodable, Equatable, Sendable {
    public struct Item: Codable, Equatable, Identifiable, Sendable {
        public var id: String
        public var title: String
        public var text: String
        /// "This Mac", "AWS, us-east-1".
        public var `where`: String
        public var state: DocBadge
        public var session: String?
        /// A versão da foto, em `/api/computers/<id>/picture?v=`; nil = sem foto.
        public var picture: String?

        public init(id: String, title: String, text: String, where place: String, state: DocBadge, session: String? = nil, picture: String? = nil) {
            self.id = id; self.title = title; self.text = text; self.where = place; self.state = state; self.session = session; self.picture = picture
        }

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            self.init(
                id: try doc.need("id"), title: doc.text("title"), text: doc.text("text"), where: doc.text("where"),
                state: doc.maybe("state") ?? DocBadge(text: "", tone: .neutral), session: doc.maybe("session"), picture: doc.maybe("picture"))
        }
    }

    public var rev: Int
    public var title: String
    public var text: String
    public var off: String?
    public var empty: DocEmpty?
    public var items: [Item]

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        rev = doc.count("rev")
        title = doc.text("title")
        text = doc.text("text")
        off = doc.maybe("off")
        empty = doc.maybe("empty")
        items = doc.list("items")
    }
}

public struct DataDoc: Decodable, Equatable, Sendable {
    public var rev: Int
    public var title: String
    public var text: String
    public var off: String?
    public var empty: DocEmpty?
    public var items: [DocItem]
    public var selected: String?
    public var table: DocTable?

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        rev = doc.count("rev")
        title = doc.text("title")
        text = doc.text("text")
        off = doc.maybe("off")
        empty = doc.maybe("empty")
        items = doc.list("items")
        selected = doc.maybe("selected")
        table = doc.maybe("table")
    }
}

public struct LibraryDoc: Decodable, Equatable, Sendable {
    public var rev: Int
    public var title: String
    public var text: String
    public var off: String?
    public var empty: DocEmpty?
    /// Os conectores que vêm com o Racky, e os que os agentes da pessoa fizeram.
    public var items: [DocItem]
    public var yours: [DocItem]
    public var action: DocAction?

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        rev = doc.count("rev")
        title = doc.text("title")
        text = doc.text("text")
        off = doc.maybe("off")
        empty = doc.maybe("empty")
        items = doc.list("items")
        yours = doc.list("yours")
        action = doc.maybe("action")
    }
}

/// A conversa de uma sessão (docs/pipelines/spec/06-servico.md, "Ponte com o app"), como a página web a desenha.
public struct ChatDoc: Decodable, Equatable, Sendable {
    public struct Message: Decodable, Equatable, Identifiable, Sendable {
        public enum Role: String, DocWord {
            case user, assistant, tool, note
            public static let strange = Self.note
        }
        public struct Tool: Codable, Equatable, Sendable {
            public enum State: String, DocWord {
                case running, ok, bad
                public static let strange = Self.ok
            }
            public var name: String
            public var title: String
            public var text: String?
            public var state: State
            public var out: String?

            public init(name: String, title: String, text: String? = nil, state: State, out: String? = nil) {
                self.name = name; self.title = title; self.text = text; self.state = state; self.out = out
            }

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                self.init(name: doc.text("name"), title: doc.text("title"), text: doc.maybe("text"), state: doc.word("state"), out: doc.maybe("out"))
            }
        }

        public var id: String
        public var role: Role
        /// Markdown só no assistente; nos outros é texto puro.
        public var text: String?
        public var tool: Tool?
        public var at: String

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            role = doc.word("role")
            text = doc.maybe("text")
            tool = doc.maybe("tool")
            at = doc.text("at")
        }
    }

    /// O agente parou para perguntar algo que só se responde no terminal.
    public struct Asks: Codable, Equatable, Sendable {
        public var text: String
        public var options: [DocChoice]
        public var `where`: String

        public init(text: String, options: [DocChoice] = [], where place: String) { self.text = text; self.options = options; self.where = place }

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            self.init(text: try doc.need("text"), options: doc.list("options"), where: doc.text("where"))
        }
    }

    public var rev: Int
    public var id: String
    public var title: String
    public var mark: DocMark
    public var state: DocBadge
    public var messages: [Message]
    /// O `before` do pedido que traz as falas de antes; nil = é o começo.
    public var older: String?
    public var asks: Asks?
    public var ask: DocPrompt

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        rev = doc.count("rev")
        id = try doc.need("id")
        title = doc.text("title")
        mark = doc.mark("mark")
        state = doc.maybe("state") ?? DocBadge(text: "", tone: .neutral)
        messages = doc.list("messages")
        older = doc.maybe("older")
        asks = doc.maybe("asks")
        ask = doc.maybe("ask") ?? DocPrompt(placeholder: "")
    }
}
