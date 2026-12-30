import CoreGraphics
import Foundation

// As peças que se repetem nos documentos das telas (docs/pipelines/spec/05-telas.md, "Regras dos documentos"). A tela só desenha o que está
// aqui: não formata número, não decide texto, não calcula posição.

/// `info` = azul, precisa da pessoa. `ai` = violeta, feito por agente.
public enum DocTone: String, DocWord {
    case neutral, good, warn, bad, info, ai
    public static let strange = Self.neutral
}

/// Como está uma caixa do desenho.
public enum DocState: String, DocWord {
    case idle, waiting, running, ok, failed, fixing, building, new, paused
    case needsYou = "needs_you"
    public static let strange = Self.idle
}

/// Uma conferência: passou, reprovou ou ainda não rodou. A que não se conhece nunca aparece como aprovada.
public enum DocResult: String, DocWord {
    case ok, bad, waiting
    public static let strange = Self.waiting
}

public enum DocIcon: String, Codable, CaseIterable, Hashable, Sendable {
    case clock, monitor, shield, plus, play, pause, replay, lock, check, cross, pencil, mail, bolt, file, table, folder, terminal, gear, alert, arrow, eye, webhook
}

/// O desenho de uma coisa: logo oficial, ícone nosso ou as iniciais de quem não tem logo.
public enum DocMark: Codable, Hashable, Sendable {
    /// Um id de `brands.json`, ou `@<pipeline>/<conector>` para o logo salvo na pasta do pipeline.
    case logo(String)
    case icon(DocIcon)
    case letters(String)

    /// O desenho neutro de "um app", que o Racky sempre tem.
    public static let unknown = DocMark.logo("app")

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        if let logo = doc.maybe("logo", as: String.self), !logo.isEmpty { self = .logo(logo) }
        else if let icon = doc.maybe("icon", as: DocIcon.self) { self = .icon(icon) }
        else if let letters = doc.maybe("letters", as: String.self), !letters.isEmpty { self = .letters(String(letters.prefix(3))) }
        else { self = .unknown }
    }

    public func encode(to encoder: any Encoder) throws {
        var box = encoder.container(keyedBy: DocKey.self)
        switch self {
        case .logo(let id): try box.encode(id, forKey: "logo")
        case .icon(let icon): try box.encode(icon.rawValue, forKey: "icon")
        case .letters(let letters): try box.encode(letters, forKey: "letters")
        }
    }
}

public struct DocBadge: Codable, Equatable, Sendable {
    public var text: String
    public var tone: DocTone

    public init(text: String, tone: DocTone) { self.text = text; self.tone = tone }

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        text = try doc.need("text")
        tone = doc.word("tone")
    }
}

/// Um botão ou item de menu. Quem tem `client` é do próprio app (`ui.*`); o resto vai para o serviço com `PipelineClient.act`.
/// Um `ui.*` que este Racky não conhece, ou uma confirmação (`ask`) que não deu para ler, faz o botão inteiro não aparecer: nunca um botão que
/// não faz nada, nem um que apaga sem perguntar.
public struct DocAction: Codable, Hashable, Sendable {
    public enum Style: String, DocWord {
        case primary, outline, plain, danger
        public static let strange = Self.outline
    }

    public var id: String
    public var label: String
    public var style: Style
    public var icon: DocIcon?
    public var args: [String: DocValue]
    /// O texto da confirmação: com ele, nada acontece antes do sim.
    public var ask: String?
    /// Por que não dá para clicar agora.
    public var off: String?
    public var client: ClientAction?

    public init(id: String, label: String, style: Style = .outline, icon: DocIcon? = nil, args: [String: DocValue] = [:], ask: String? = nil, off: String? = nil) {
        self.id = id; self.label = label; self.style = style; self.icon = icon; self.args = args; self.ask = ask; self.off = off
        client = ClientAction(id: id, args: args)
    }

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        self.init(
            id: try doc.need("id"), label: try doc.need("label"), style: doc.word("style"), icon: doc.maybe("icon"),
            args: try doc.sure("args") ?? [:], ask: try doc.sure("ask"), off: try doc.sure("off"))
        if id.hasPrefix("ui."), client == nil { throw doc.wrong("id", "this Racky does not know \(id)") }
    }

    /// Só o que está no contrato: `client` é a nossa leitura de `id` e `args`.
    private enum CodingKeys: CodingKey { case id, label, style, icon, args, ask, off }
}

/// O que o app faz sozinho quando a pessoa clica (a tabela dos `ui.*` de 05-telas.md), já com os argumentos lidos.
public enum ClientAction: Hashable, Sendable {
    /// Vai até ali; o que é nil fica como está.
    case select(pipeline: String?, view: String?, node: String?, tab: String?, run: Int?)
    case new
    /// `kind`: `source` ou `step`. `after`: o nó de onde a pessoa puxou, se puxou de um.
    case add(kind: String, after: String?)
    case openPage(URL)
    case openTopic(PipelineTopic)
    case openFile(path: String, line: Int?)
    case openWeb
    case replayBuild
    case holdView
    case buildConnector
    case write(String)

    init?(id: String, args: [String: DocValue]) {
        func text(_ name: String) -> String? { args[name]?.text }
        switch id {
        case "ui.select": self = .select(pipeline: text("pipeline"), view: text("view"), node: text("node"), tab: text("tab"), run: args["run"]?.whole)
        case "ui.new": self = .new
        case "ui.add": self = .add(kind: text("kind") ?? "source", after: text("after"))
        case "ui.open":
            if let page = text("url").flatMap(URL.init(webPage:)) { self = .openPage(page) }
            else if let topic = text("topic").flatMap(PipelineTopic.init) { self = .openTopic(topic) }
            else { return nil }
        case "ui.open_file":
            guard let path = text("path") else { return nil }
            self = .openFile(path: path, line: args["line"]?.whole)
        case "ui.open_web": self = .openWeb
        case "ui.replay_build": self = .replayBuild
        case "ui.hold_view": self = .holdView
        case "ui.build_connector": self = .buildConnector
        case "ui.write":
            guard let words = text("text") else { return nil }
            self = .write(words)
        default: return nil
        }
    }
}

/// Uma linha entre a faixa e o canvas. O app também escreve a dele, quando o serviço cai.
public struct DocNotice: Decodable, Equatable, Sendable {
    public var tone: DocTone
    public var text: String
    public var action: DocAction?

    public init(tone: DocTone, text: String, action: DocAction? = nil) { self.tone = tone; self.text = text; self.action = action }

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        tone = doc.word("tone")
        text = try doc.need("text")
        action = doc.maybe("action")
    }
}

/// Uma frase com um botão: "The plan changed", "All connectors", "1 page is open in your browser".
public struct DocOffer: Decodable, Equatable, Sendable {
    public var text: String
    public var action: DocAction?

    public init(text: String, action: DocAction? = nil) { self.text = text; self.action = action }

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        text = try doc.need("text")
        action = doc.maybe("action")
    }
}

/// O que uma tela ou um painel sem nada mostra no centro.
public struct DocEmpty: Decodable, Equatable, Sendable {
    public var title: String
    public var text: String
    public var action: DocAction?

    public init(title: String, text: String = "", action: DocAction? = nil) { self.title = title; self.text = text; self.action = action }

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        title = doc.text("title")
        text = doc.text("text")
        action = doc.maybe("action")
    }
}

/// Uma opção: aba, vista, valor de um campo.
public struct DocChoice: Codable, Hashable, Identifiable, Sendable {
    public var id: String
    public var label: String

    public init(id: String, label: String) { self.id = id; self.label = label }

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        id = try doc.need("id")
        label = doc.maybe("label") ?? id
    }
}

public struct DocCheck: Decodable, Equatable, Sendable {
    public var text: String
    public var state: DocResult

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        text = try doc.need("text")
        state = doc.word("state")
    }
}

public struct DocFile: Decodable, Hashable, Identifiable, Sendable {
    public var path: String
    public var label: String
    public var id: String { path }

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        path = try doc.need("path")
        label = doc.maybe("label") ?? path
    }
}

/// Uma linha de uma lista de coisas: título, uma linha embaixo e um desenho.
public struct DocItem: Decodable, Equatable, Identifiable, Sendable {
    public var id: String
    public var mark: DocMark
    public var title: String
    public var text: String
    /// Só na Library: "webhook", "database".
    public var kind: String?
    /// Só no AddDoc: o que clicar nela faz.
    public var action: DocAction?

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        id = try doc.need("id")
        mark = doc.mark("mark")
        title = doc.maybe("title") ?? id
        text = doc.text("text")
        kind = doc.maybe("kind")
        action = doc.maybe("action")
    }
}

/// Uma tabela de dados, com os valores já escritos como aparecem.
public struct DocTable: Decodable, Equatable, Sendable {
    public struct Column: Decodable, Equatable, Identifiable, Sendable {
        public enum Align: String, DocWord {
            case left, right
            public static let strange = Self.left
        }
        public var id: String
        public var label: String
        public var align: Align
        public var mono: Bool

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            label = doc.maybe("label") ?? id
            align = doc.word("align")
            mono = doc.flag("mono")
        }
    }
    public struct Row: Decodable, Equatable, Identifiable, Sendable {
        public var key: String
        public var cells: [String]
        public var id: String { key }

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            key = try doc.need("key")
            cells = try doc.need("cells")  // uma célula a menos empurraria as outras para a coluna errada
        }
    }

    public var caption: String?
    public var columns: [Column]
    public var rows: [Row]
    /// De onde continuar (`after`); nil = acabou.
    public var more: String?

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        caption = doc.maybe("caption")
        columns = doc.list("columns")
        rows = doc.list("rows")
        more = doc.maybe("more")
    }
}

/// Uma linha da coluna do agente.
public struct DocMessage: Decodable, Equatable, Identifiable, Sendable {
    public enum Kind: String, DocWord {
        case user, step, say
        public static let strange = Self.step
    }
    public var id: String
    public var kind: Kind
    public var title: String?
    public var text: String?
    public var tone: DocTone
    public var mark: DocMark?

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        id = try doc.need("id")
        kind = doc.word("kind")
        title = doc.maybe("title")
        text = doc.maybe("text")
        tone = doc.word("tone")
        mark = doc.maybe("mark")
    }
}

/// Quem está construindo uma parte: vira o selo do agente no tile.
public enum DocAgent: String, Codable, CaseIterable, Hashable, Sendable {
    case claude, codex
}

/// Um caminho pronto do serviço: `[["M", x, y], ["C", x1, y1, x2, y2, x, y], ...]`.
public struct DocPath: Decodable, Equatable, Sendable {
    public enum Step: Equatable, Sendable {
        case move(CGPoint)
        case line(CGPoint)
        case quad(CGPoint, to: CGPoint)
        case curve(CGPoint, CGPoint, to: CGPoint)
    }

    public var steps: [Step]

    public init(_ steps: [Step]) { self.steps = steps }

    public init(from decoder: any Decoder) throws {
        var list = try decoder.unkeyedContainer()
        var steps: [Step] = []
        while !list.isAtEnd {
            var part = try list.nestedUnkeyedContainer()
            let letter = try part.decode(String.self)
            func point() throws -> CGPoint { CGPoint(x: try part.decode(Double.self), y: try part.decode(Double.self)) }
            switch letter {
            case "M": steps.append(.move(try point()))
            case "L": steps.append(.line(try point()))
            case "Q": steps.append(.quad(try point(), to: try point()))
            case "C": steps.append(.curve(try point(), try point(), to: try point()))
            default: throw DecodingError.dataCorruptedError(in: part, debugDescription: "this Racky does not know \(letter)")
            }
        }
        // Sem um ponto de partida o Core Graphics reclama e não desenha.
        guard case .move? = steps.first else { throw DecodingError.dataCorruptedError(in: list, debugDescription: "a path starts with M") }
        self.steps = steps
    }

    public var cgPath: CGPath {
        let path = CGMutablePath()
        for step in steps {
            switch step {
            case .move(let point): path.move(to: point)
            case .line(let point): path.addLine(to: point)
            case .quad(let control, let point): path.addQuadCurve(to: point, control: control)
            case .curve(let one, let two, let point): path.addCurve(to: point, control1: one, control2: two)
            }
        }
        return path
    }
}
