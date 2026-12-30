import Foundation

/// As contas da pessoa. Tópico `connections`.
public struct ConnectionsDoc: Decodable, Equatable, Sendable {
    public struct Card: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var mark: DocMark
        public var title: String
        public var text: String
        public var mono: Bool
        public var state: DocBadge?
        public var action: DocAction?
        /// Um aviso curto no lugar do botão: "Never copied".
        public var note: String?
        public var selected: Bool
        /// O que "Connected" abre.
        public var menu: [DocAction]
        /// Só nas contas de IA: onde o login está.
        public var places: [String]

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            mark = doc.mark("mark")
            title = doc.maybe("title") ?? id
            text = doc.text("text")
            mono = doc.flag("mono")
            state = doc.maybe("state")
            action = doc.maybe("action")
            note = doc.maybe("note")
            selected = doc.flag("selected")
            menu = doc.list("menu")
            places = doc.list("places")
        }
    }

    /// O que já existe na conta de nuvem da pessoa.
    public struct Found: Decodable, Equatable, Sendable {
        public var mark: DocMark
        /// Em três partes, porque o logo entra no meio da frase: "Found in your", "AWS", "account".
        public var title: [String]
        public var text: String
        public var items: [Card]

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            mark = doc.mark("mark")
            title = doc.list("title")
            text = doc.text("text")
            items = doc.list("items")
        }
    }

    public var rev: Int
    public var title: String
    public var text: String
    public var ai: [Card]
    public var aiNote: String
    public var clouds: [Card]
    public var cloudsText: String
    public var found: Found?
    public var foundNote: String?
    public var databases: [Card]
    public var databasesAdd: DocAction?
    public var others: [Card]
    /// Páginas abertas no navegador, com o botão que fecha todas.
    public var pages: DocOffer?

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        rev = doc.count("rev")
        title = doc.text("title")
        text = doc.text("text")
        ai = doc.list("ai")
        aiNote = doc.text("ai_note")
        clouds = doc.list("clouds")
        cloudsText = doc.text("clouds_text")
        found = doc.maybe("found")
        foundNote = doc.maybe("found_note")
        databases = doc.list("databases")
        databasesAdd = doc.maybe("databases_add")
        others = doc.list("others")
        pages = doc.maybe("pages")
    }
}

/// Um login em andamento. Tópico `sign-in/<id>`.
public struct SignInDoc: Decodable, Equatable, Sendable {
    public enum State: String, DocWord {
        case install, app, browser, code, key, window, checking, confirm, done, failed
        /// Só título, texto e os botões que vieram: nada roda e nada é dado como pronto.
        public static let strange = Self.browser
    }

    public struct Step: Decodable, Equatable, Sendable {
        public var text: String
        public var url: URL?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            text = try doc.need("text")
            url = doc.link("url")
        }
    }

    public struct Field: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var label: String
        /// Campo de segredo: o que se digita não aparece, não volta e não é guardado no app.
        public var secret: Bool
        public var help: String?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            label = doc.maybe("label") ?? id
            secret = doc.maybe("secret") ?? true  // na dúvida, esconde
            help = doc.maybe("help")
        }
    }

    /// Para onde vai o que a pessoa digitar. Aparece sempre antes do botão.
    public struct Destination: Decodable, Equatable, Sendable {
        public var text: String
        public var by: String?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            text = try doc.need("text")
            by = doc.maybe("by")
        }
    }

    public var rev: Int
    public var id: String
    public var mark: DocMark
    public var title: String
    public var state: State
    public var text: String?
    public var steps: [Step]
    public var url: URL?
    public var code: String?
    public var fields: [Field]
    public var account: String?
    public var goesTo: Destination?
    public var actions: [DocAction]

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        rev = doc.count("rev")
        id = try doc.need("id")
        mark = doc.mark("mark")
        title = doc.text("title")
        state = doc.word("state")
        text = doc.maybe("text")
        steps = doc.list("steps")
        url = doc.link("url")
        code = doc.maybe("code")
        fields = doc.list("fields")
        account = doc.maybe("account")
        goesTo = try doc.sure("goes_to")  // sem saber para onde vai o segredo, a folha não abre
        actions = doc.list("actions")
    }
}
