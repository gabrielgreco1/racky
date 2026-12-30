import Foundation

/// A lateral e a página de Pipelines. Tópico `home`.
public struct HomeDoc: Decodable, Equatable, Sendable {
    /// Uma linha de Needs You.
    public struct Need: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        /// nil = não é de um pipeline só, como o Keychain trancado.
        public var pipeline: String?
        public var title: String
        public var text: String
        public var tone: DocTone
        public var action: DocAction?
        /// O segundo botão, como "Go back" num conserto que entrou no ar com o Mac fechado.
        public var other: DocAction?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            pipeline = doc.maybe("pipeline")
            title = doc.text("title")
            text = doc.text("text")
            tone = doc.word("tone")
            action = doc.maybe("action")
            other = doc.maybe("other")
        }
    }

    public struct Pipeline: Decodable, Equatable, Identifiable, Sendable {
        public struct Bar: Decodable, Equatable, Sendable {
            public var height: Double
            public var tone: DocTone

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                height = max(0, doc.number("h"))
                tone = doc.word("tone")
            }
        }
        public var name: String
        public var text: String
        /// Ao vivo mostra logos; de corridas mostra barras.
        public var marks: [DocMark]
        public var bars: [Bar]
        public var dot: DocTone?
        public var menu: [DocAction]
        public var id: String { name }

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            name = try doc.need("name")
            text = doc.text("text")
            marks = doc.list("marks")
            bars = doc.list("bars")
            dot = doc.maybe("dot")
            menu = doc.list("menu")
        }
    }

    public struct Agent: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var mark: DocMark
        public var title: String

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            mark = doc.mark("mark")
            title = doc.maybe("title") ?? id
        }
    }

    public var rev: Int
    /// A frase da barra de status; nil = nada para dizer.
    public var status: String?
    /// Pipelines ligados neste Mac: param junto com o app (`LiveProcessCounts.pipelines`).
    public var here: [String]
    public var needs: [Need]
    public var new: DocAction?
    public var pipelines: [Pipeline]
    public var agents: [Agent]
    public var empty: DocEmpty?

    private struct Status: Decodable { let text: String }

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        rev = doc.count("rev")
        status = doc.maybe("status", as: Status.self)?.text
        here = doc.list("here")
        needs = doc.list("needs")
        new = doc.maybe("new")
        pipelines = doc.list("pipelines")
        agents = doc.list("agents")
        empty = doc.maybe("empty")
    }
}

/// A folha "New pipeline" (`GET /api/new`). O que ela manda é `NewPipeline`.
public struct NewDoc: Decodable, Equatable, Sendable {
    public struct Agent: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var label: String
        public var logo: DocMark
        public var selected: Bool
        public var off: String?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            label = doc.maybe("label") ?? id
            logo = doc.maybe("logo", as: String.self).map(DocMark.logo) ?? .unknown
            selected = doc.flag("selected")
            off = doc.maybe("off")
        }
    }

    public struct NameField: Decodable, Equatable, Sendable {
        public var label: String
        public var help: String

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            label = doc.text("label")
            help = doc.text("help")
        }
    }

    public var title: String
    public var placeholder: String
    public var name: NameField?
    public var clients: [PipelineDoc.Client]
    public var places: [PipelineDoc.Place]
    public var agents: [Agent]
    public var action: DocAction?

    private struct Ask: Decodable { let placeholder: String }

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        title = doc.text("title")
        placeholder = doc.maybe("ask", as: Ask.self)?.placeholder ?? ""
        name = doc.maybe("name")
        clients = doc.list("clients")
        places = doc.list("places")
        agents = doc.list("agents")
        action = doc.maybe("action")
    }
}

/// A folha "Add an app" ou "Add a step" (`GET /api/pipelines/<name>/add`).
public struct AddDoc: Decodable, Equatable, Sendable {
    public var title: String
    public var items: [DocItem]
    public var more: DocOffer?
    public var ask: DocOffer?

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        title = doc.text("title")
        items = doc.list("items")
        more = doc.maybe("more")
        ask = doc.maybe("ask")
    }
}
