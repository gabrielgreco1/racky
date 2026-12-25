import Foundation

/// A coluna do agente. Tópico `agent/<name>`.
public struct AgentDoc: Decodable, Equatable, Sendable {
    public struct Agent: Decodable, Equatable, Sendable {
        /// `claude` ou `codex`.
        public var id: String
        public var title: String
        public var text: String
        /// A sessão do Racky em que ele trabalha; nil = ainda não há.
        public var session: String?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = doc.text("id")
            title = doc.text("title")
            text = doc.text("text")
            session = doc.maybe("session")
        }
    }

    /// "Being built now".
    public struct Building: Decodable, Equatable, Identifiable, Sendable {
        public var node: String
        public var mark: DocMark
        public var title: String
        public var stage: String
        public var progress: Double
        public var by: DocAgent?
        public var id: String { node }

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            node = try doc.need("node")
            mark = doc.mark("mark")
            title = doc.maybe("title") ?? node
            stage = doc.text("stage")
            progress = min(1, max(0, doc.number("progress")))
            by = doc.maybe("by")
        }
    }

    /// Uma pergunta do agente. A primeira opção é a escolha dele.
    public struct Question: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var mark: DocMark?
        public var text: String
        public var options: [String]
        public var answer: String?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            mark = doc.maybe("mark")
            text = try doc.need("text")
            options = doc.list("options")
            answer = doc.maybe("answer")
        }
    }

    public struct Need: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var mark: DocMark
        public var text: String
        public var action: DocAction?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            mark = doc.mark("mark")
            text = doc.text("text")
            action = doc.maybe("action")
        }
    }

    /// "Apply fixes without asking". Sem a frase da confirmação (`ask`) o botão não aparece.
    public struct AutoFix: Decodable, Equatable, Sendable {
        public var on: Bool
        public var title: String
        public var text: String
        public var ask: String
    }

    public struct Suggestion: Decodable, Equatable, Sendable {
        public var mark: DocMark?
        public var text: String

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            mark = doc.maybe("mark")
            text = try doc.need("text")
        }
    }

    public var rev: Int
    public var agent: Agent?
    public var state: DocBadge?
    public var building: [Building]
    public var messages: [DocMessage]
    public var questions: [Question]
    public var needs: [Need]
    public var autoFix: AutoFix?
    public var suggestion: Suggestion?
    public var ask: DocPrompt

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        rev = doc.count("rev")
        agent = doc.maybe("agent")
        state = doc.maybe("state")
        building = doc.list("building")
        messages = doc.list("messages")
        questions = doc.list("questions")
        needs = doc.list("needs")
        autoFix = doc.maybe("auto_fix")
        suggestion = doc.maybe("suggestion")
        ask = doc.maybe("ask") ?? DocPrompt(placeholder: "")
    }
}

/// O campo em que a pessoa escreve para o agente. `off` = por que não dá agora.
public struct DocPrompt: Codable, Equatable, Sendable {
    public var placeholder: String
    public var off: String?

    public init(placeholder: String, off: String? = nil) { self.placeholder = placeholder; self.off = off }

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        placeholder = doc.text("placeholder")
        off = doc.maybe("off")
    }
}

/// "Watch it being built" (`GET /api/pipelines/<name>/build`): o cliente toca por cima do desenho e volta para ele.
public struct BuildDoc: Decodable, Equatable, Sendable {
    public struct Look: Decodable, Equatable, Sendable {
        public var state: DocState
        public var progress: Double?
        public var by: DocAgent?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            state = doc.word("state")
            progress = doc.maybe("progress", as: Double.self).map { min(1, max(0, $0)) }
            by = doc.maybe("by")
        }
    }
    public struct Frame: Decodable, Equatable, Sendable {
        /// Em segundos, desde o começo.
        public var time: Double
        public var nodes: [String: Look]
        public var message: DocMessage?
        public var badge: DocBadge?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            time = try doc.need("t")
            nodes = doc.table("nodes")
            message = doc.maybe("message")
            badge = doc.maybe("badge")
        }
    }
    public var seconds: Double
    public var frames: [Frame]

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        seconds = max(0, doc.number("seconds"))
        frames = doc.list("frames")
    }
}
