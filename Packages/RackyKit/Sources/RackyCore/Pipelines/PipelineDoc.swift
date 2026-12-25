import CoreGraphics
import Foundation

/// Uma tela de pipeline: cabeçalho, faixa e desenho. Tópico `pipeline/<name>/<view>`.
public struct PipelineDoc: Decodable, Equatable, Sendable {
    public enum Mode: String, DocWord {
        case live, runs
        /// `live` faz a tela esperar pulsos; sem saber, melhor a que fica parada.
        public static let strange = Self.runs
    }

    public struct Client: Decodable, Equatable, Sendable {
        public var name: String
        public var letter: String
        /// `#rrggbb`, para `DS.Color.fromDocument`.
        public var color: String

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            name = try doc.need("name")
            letter = doc.maybe("letter") ?? String(name.prefix(1))
            color = doc.text("color")
        }
    }

    /// Onde o pipeline pode rodar. Serve ao cabeçalho da vista `where` e aos cartões de "New pipeline", que têm uma linha a mais (`text`).
    public struct Place: Decodable, Equatable, Identifiable, Sendable {
        public var id: String
        public var label: String
        public var logo: DocMark
        public var text: String?
        public var selected: Bool
        public var off: String?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            label = doc.maybe("label") ?? id
            logo = doc.maybe("logo", as: String.self).map(DocMark.logo) ?? .unknown
            text = doc.maybe("text")
            selected = doc.flag("selected")
            off = doc.maybe("off")
        }
    }

    /// O que abre sozinho na primeira vez; depois vale a escolha da pessoa.
    public struct Selection: Decodable, Equatable, Sendable {
        public var node: String
        public var tab: String

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            node = try doc.need("node")
            tab = try doc.need("tab")
        }
    }

    public var rev: Int
    public var name: String
    public var client: Client?
    public var mode: Mode
    /// `aws`, `gcp`, `azure` ou `mac`.
    public var place: String
    public var badge: DocBadge?
    public var views: [DocChoice]
    public var view: String
    public var places: [Place]?
    public var actions: [DocAction]
    public var menu: [DocAction]
    public var strip: Strip?
    public var notice: DocNotice?
    public var canvas: Canvas
    public var select: Selection?

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        rev = doc.count("rev")
        name = try doc.need("name")
        client = doc.maybe("client")
        mode = doc.word("mode")
        place = doc.text("place")
        badge = doc.maybe("badge")
        views = doc.list("views")
        view = doc.text("view")
        places = doc.maybe("places", as: Lossy<Place>.self)?.items
        actions = doc.list("actions")
        menu = doc.list("menu")
        strip = doc.maybe("strip")
        notice = doc.maybe("notice")
        canvas = try doc.need("canvas")
        select = doc.maybe("select")
    }
}

// MARK: A faixa

extension PipelineDoc {
    /// A faixa entre o cabeçalho e o desenho. Um tipo de faixa que este Racky não conhece não aparece (`strip` fica nil).
    public enum Strip: Decodable, Equatable, Sendable {
        case live(Live)
        case runs(Runs)
        case places(Places)

        public struct Live: Decodable, Equatable, Sendable {
            public var on: Bool
            public var mark: DocMark?
            public var title: String?
            public var text: String?
            public var count: String
            public var action: DocAction?

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                on = doc.flag("on")
                mark = doc.maybe("mark")
                title = doc.maybe("title")
                text = doc.maybe("text")
                count = doc.text("count")
                action = doc.maybe("action")
            }
        }

        public struct Runs: Decodable, Equatable, Sendable {
            /// Uma corrida. Clicar abre os Logs dela.
            public struct Bar: Decodable, Equatable, Identifiable, Sendable {
                public var height: Double
                public var tone: DocTone
                public var run: Int
                public var title: String
                public var id: Int { run }

                public init(from decoder: any Decoder) throws {
                    let doc = try DocReader(decoder)
                    height = max(0, doc.number("h"))
                    tone = doc.word("tone")
                    run = try doc.need("run")
                    title = doc.text("title")
                }
            }
            public var label: String
            public var bars: [Bar]
            public var text: String
            public var action: DocAction?

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                label = doc.text("label")
                bars = doc.list("bars")
                text = doc.text("text")
                action = doc.maybe("action")
            }
        }

        /// A vista `where`: comparar como está hoje, a escolha do agente e a da pessoa.
        public struct Places: Decodable, Equatable, Sendable {
            public var options: [DocChoice]
            public var selected: String
            public var text: String

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                options = doc.list("options")
                selected = doc.text("selected")
                text = doc.text("text")
            }
        }

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            switch try doc.need("kind", as: String.self) {
            case "live": self = .live(try Live(from: decoder))
            case "runs": self = .runs(try Runs(from: decoder))
            case "where": self = .places(try Places(from: decoder))
            case let kind: throw doc.wrong("kind", "this Racky does not know \(kind)")
            }
        }
    }
}

// MARK: O desenho

extension PipelineDoc {
    public struct Canvas: Decodable, Equatable, Sendable {
        public enum Kind: String, DocWord {
            case live, steps, `where`
            public static let strange = Self.steps
        }

        public struct Title: Decodable, Equatable, Sendable {
            public var origin: CGPoint
            public var mark: DocMark
            public var text: String

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                origin = CGPoint(x: try doc.need("x", as: Double.self), y: try doc.need("y", as: Double.self))
                mark = doc.mark("mark")
                text = doc.text("text")
            }
        }

        /// Uma faixa de peça da nuvem, na largura toda do canvas.
        public struct Lane: Decodable, Equatable, Identifiable, Sendable {
            public struct Empty: Decodable, Equatable, Sendable {
                public var x: Double
                public var text: String

                public init(from decoder: any Decoder) throws {
                    let doc = try DocReader(decoder)
                    x = doc.number("x")
                    text = try doc.need("text")
                }
            }
            public var id: String
            public var y: Double
            public var height: Double
            public var mark: DocMark
            public var title: String
            public var text: String
            public var empty: Empty?
            /// O que soltar um passo aqui quer dizer (`function`, `job`, `browser`, em `place.step`); nil = não recebe passo.
            public var drop: String?

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                id = try doc.need("id")
                y = try doc.need("y")
                height = max(0, try doc.need("h", as: Double.self))
                mark = doc.mark("mark")
                title = doc.text("title")
                text = doc.text("text")
                empty = doc.maybe("empty")
                drop = doc.maybe("drop")
            }
        }

        /// O caminho que o traço de um evento corre, da fonte até o serviço.
        public struct Pulse: Decodable, Equatable, Sendable {
            public var color: String
            public var milliseconds: Double
            public var path: DocPath

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                color = doc.text("color")
                milliseconds = max(0, doc.number("ms"))
                path = try doc.need("path")
            }
        }

        /// Um trecho depois do serviço: corre o caminho e acende a caixa `flash`.
        public struct Hop: Decodable, Equatable, Sendable {
            public var path: DocPath
            public var milliseconds: Double
            public var flash: String

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                path = try doc.need("path")
                milliseconds = max(0, doc.number("ms"))
                flash = doc.text("flash")
            }
        }

        public var kind: Kind
        public var size: CGSize
        /// Entre quanto e quanto o desenho encolhe ou cresce para caber.
        public var fit: ClosedRange<Double>
        public var dots: Bool
        public var titles: [Title]
        public var lanes: [Lane]
        public var nodes: [Node]
        public var wires: [Wire]
        /// Por fonte (o id do tile).
        public var pulses: [String: Pulse]
        /// Por serviço (o id da caixa em que o pulso chega).
        public var flow: [String: [Hop]]

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            kind = doc.word("kind")
            dots = doc.flag("dots")
            titles = doc.list("titles")
            lanes = doc.list("lanes")
            var seen = Set<String>()
            nodes = doc.list("nodes").filter { (node: Node) in seen.insert(node.id).inserted }  // dois com o mesmo id quebram a lista de vistas
            wires = doc.list("wires")
            pulses = doc.table("pulses")
            flow = doc.table("flow").mapValues { (hops: Lossy<Hop>) in hops.items }
            let sides: [Double] = doc.list("size")
            if sides.count == 2, sides[0] > 0, sides[1] > 0 {
                size = CGSize(width: sides[0], height: sides[1])
            } else {
                let boxes = nodes.reduce(CGRect.null) { $0.union($1.frame) }
                size = boxes.isNull ? CGSize(width: 1, height: 1) : CGSize(width: boxes.maxX, height: boxes.maxY)
            }
            let limits: [Double] = doc.list("fit")
            fit = limits.count == 2 && limits[0] > 0 && limits[0] <= limits[1] ? limits[0]...limits[1] : 0.7...1.25
        }
    }

    public struct Node: Decodable, Equatable, Identifiable, Sendable {
        public enum Shape: String, DocWord {
            case tile, card, service, ghost, more
            /// Uma caixa com título serve para qualquer coisa.
            public static let strange = Self.card
        }

        /// Uma das duas peças de uma caixa de serviço.
        public struct Row: Decodable, Equatable, Sendable {
            public var mark: DocMark
            public var title: String
            public var text: String
            public var tone: DocTone

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                mark = doc.mark("mark")
                title = try doc.need("title")
                text = doc.text("text")
                tone = doc.word("tone")
            }
        }

        public var id: String
        public var shape: Shape
        public var frame: CGRect
        public var state: DocState
        /// O que o leitor de tela fala.
        public var name: String
        /// A pessoa pode arrastar.
        public var drag: Bool
        public var mark: DocMark
        public var title: String
        /// `tile`: o nome curto embaixo.
        public var label: String?
        /// `tile`: o anel de progresso, de 0 a 1.
        public var progress: Double?
        /// `tile`: o selo de quem está construindo.
        public var by: DocAgent?
        public var text: String?
        public var mono: Bool
        public var textTone: DocTone
        public var body: [Block]
        public var foot: DocBadge?
        /// `service`: as peças, ligadas por um risco vertical.
        public var rows: [Row]
        /// `ghost` e `more`: o que clicar faz.
        public var action: DocAction?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            shape = doc.word("shape")
            frame = CGRect(x: try doc.need("x", as: Double.self), y: try doc.need("y", as: Double.self), width: try doc.need("w", as: Double.self), height: try doc.need("h", as: Double.self))
            guard frame.size.width > 0, frame.size.height > 0 else { throw doc.wrong("w", "a box has a size") }
            state = doc.word("state")
            drag = doc.flag("drag")
            mark = doc.mark("mark")
            rows = doc.list("rows")
            title = doc.maybe("title") ?? rows.map(\.title).joined(separator: ", ")
            label = doc.maybe("label")
            progress = doc.maybe("progress", as: Double.self).map { min(1, max(0, $0)) }
            by = doc.maybe("by")
            text = doc.maybe("text")
            mono = doc.flag("mono")
            textTone = doc.word("text_tone")
            body = doc.list("body")
            foot = doc.maybe("foot")
            action = doc.maybe("action")
            name = doc.maybe("name") ?? (title.isEmpty ? id : title)
        }
    }

    /// O miolo de um cartão. Um bloco que este Racky não conhece fica de fora e o cartão aparece sem ele.
    public enum Block: Decodable, Equatable, Sendable {
        case changes([Change])
        case join([DocMark], to: String)
        case count(value: String, label: String)
        case checks([DocCheck])
        case pairs([[String]], dim: Bool)
        case marks([DocMark], more: Int)
        case page(address: String, lines: [[String]], bar: DocBadge?)

        public struct Change: Decodable, Equatable, Sendable {
            public var mark: DocMark
            public var before: String
            public var after: String

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                mark = doc.mark("mark")
                before = try doc.need("before")
                after = try doc.need("after")
            }
        }

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            switch try doc.need("type", as: String.self) {
            case "changes": self = .changes(doc.list("lines"))
            case "join": self = .join(doc.list("marks"), to: doc.text("to"))
            case "count": self = .count(value: doc.text("value"), label: doc.text("label"))
            case "checks": self = .checks(doc.list("lines"))
            case "pairs": self = .pairs(doc.list("lines"), dim: doc.flag("dim"))
            case "marks": self = .marks(doc.list("marks"), more: doc.count("more"))
            case "page": self = .page(address: doc.text("address"), lines: doc.list("lines"), bar: doc.maybe("bar"))
            case let type: throw doc.wrong("type", "this Racky does not know \(type)")
            }
        }
    }

    /// Um fio. Com `path`, o caminho vem pronto; com `curve`, sai das caixas, porque elas andam quando a pessoa arrasta (`Canvas.route`).
    public struct Wire: Decodable, Equatable, Identifiable, Sendable {
        public enum Curve: String, Decodable, Sendable { case side, down }
        public enum Style: String, DocWord {
            case solid, dots, dash
            public static let strange = Self.solid
        }
        public enum Tone: String, DocWord {
            case dim, normal, strong, live
            public static let strange = Self.normal
        }

        public var id: String
        public var from: String?
        public var to: String?
        public var path: DocPath?
        public var curve: Curve?
        public var style: Style
        public var tone: Tone
        public var arrow: Bool
        public var ports: Bool
        public var flow: Bool

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            id = try doc.need("id")
            from = doc.maybe("from")
            to = doc.maybe("to")
            path = doc.maybe("path")
            curve = doc.maybe("curve")
            style = doc.word("style")
            tone = doc.word("tone")
            arrow = doc.flag("arrow")
            ports = doc.flag("ports")
            flow = doc.flag("flow")
            if path == nil, curve == nil || from == nil || to == nil { throw doc.wrong("path", "a wire has a path or two ends") }
        }
    }
}

/// Um evento que terminou, para a tela ao vivo acender o caminho dele. Tópico `pulse/<name>`.
public struct PulseDoc: Decodable, Equatable, Sendable {
    public var source: String
    public var at: String
    public var text: String
    public var count: String
    public var tone: DocTone

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        source = try doc.need("source")
        at = doc.text("at")
        text = doc.text("text")
        count = doc.text("count")
        tone = doc.word("tone")
    }
}
