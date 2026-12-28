import Foundation

/// O painel de baixo. Tópico `panel/<name>/<view>/<node>/<tab>`.
public struct PanelDoc: Decodable, Equatable, Sendable {
    public var rev: Int
    public var node: String
    public var mark: DocMark
    public var title: String
    public var tabs: [DocChoice]
    public var tab: String
    public var caption: String?
    public var actions: [DocAction]
    /// Chegou um plano ou conserto novo: o da tela só troca quando a pessoa clica.
    public var newer: DocOffer?
    public var body: Body

    public init(from decoder: any Decoder) throws {
        let doc = try DocReader(decoder)
        rev = doc.count("rev")
        node = doc.text("node")
        mark = doc.mark("mark")
        title = doc.text("title")
        tabs = doc.list("tabs")
        tab = doc.text("tab")
        caption = doc.maybe("caption")
        newer = doc.maybe("newer")
        body = doc.maybe("body") ?? .unknown
        // Ninguém aprova o que não está vendo: sem corpo, sem botão.
        actions = body == .unknown ? [] : doc.list("actions")
    }
}

extension PanelDoc {
    public enum Body: Decodable, Equatable, Sendable {
        case arrives(Arrives)
        case live(Live)
        case data(Rows)
        case code(Code)
        case logs(Logs)
        case fix(Fix)
        case plan(Plan)
        case terminal([TerminalLine])
        case settings([SettingsGroup])
        case held(Held)
        case versions([Version])
        case build(Build)
        case empty(DocEmpty)
        /// Um corpo que este Racky não sabe desenhar inteiro. A tela mostra "Update Racky to see this."
        case unknown

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            switch try doc.need("kind", as: String.self) {
            case "arrives": self = .arrives(try Arrives(from: decoder))
            case "live": self = .live(try Live(from: decoder))
            case "data": self = .data(try Rows(from: decoder))
            case "code": self = .code(try Code(from: decoder))
            case "logs": self = .logs(try Logs(from: decoder))
            case "fix": self = .fix(try Fix(from: decoder))
            case "plan": self = .plan(try Plan(from: decoder))
            case "terminal": self = .terminal(doc.list("lines"))
            case "settings": self = .settings(doc.list("groups"))
            case "held": self = .held(try Held(from: decoder))
            case "versions": self = .versions(doc.list("rows"))
            case "build": self = .build(try Build(from: decoder))
            case "empty": self = .empty(try DocEmpty(from: decoder))
            default: self = .unknown
            }
        }
    }

    // MARK: O que chega e o que passou

    public struct Arrives: Decodable, Equatable, Sendable {
        /// Uma parada do caminho do dado.
        public struct Stop: Decodable, Equatable, Sendable {
            public var mark: DocMark
            public var title: String
            public var text: String

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                mark = doc.mark("mark")
                title = try doc.need("title")
                text = doc.text("text")
            }
        }
        /// Um pedido de verdade. `used` = a linha que o pipeline aproveita.
        public struct Request: Decodable, Equatable, Sendable {
            public struct Line: Decodable, Equatable, Sendable {
                public var text: String
                public var used: Bool

                public init(from decoder: any Decoder) throws {
                    let doc = try DocReader(decoder)
                    text = try doc.need("text")
                    used = doc.flag("used")
                }
            }
            public var method: String
            public var address: String
            public var lines: [Line]

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                method = doc.text("method")
                address = doc.text("address")
                lines = doc.list("lines")
            }
        }
        public struct Fields: Decodable, Equatable, Sendable {
            public var columns: [String]
            public var rows: [[String]]

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                columns = doc.list("columns")
                rows = doc.list("rows")
            }
        }
        public struct Proof: Decodable, Equatable, Sendable {
            public var icon: DocIcon?
            public var text: String
            public var tone: DocTone

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                icon = doc.maybe("icon")
                text = try doc.need("text")
                tone = doc.word("tone")
            }
        }

        public var way: [Stop]
        public var request: Request?
        public var fields: Fields?
        public var proof: Proof?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            way = doc.list("way")
            request = doc.maybe("request")
            fields = doc.maybe("fields")
            proof = doc.maybe("proof")
        }
    }

    public struct Live: Decodable, Equatable, Sendable {
        public struct Row: Decodable, Equatable, Identifiable, Sendable {
            public var id: String
            public var mark: DocMark
            public var title: String
            public var event: String
            public var text: String
            public var at: String
            public var took: String?
            public var tone: DocTone
            public var markText: String?

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                id = try doc.need("id")
                mark = doc.mark("mark")
                title = doc.text("title")
                event = doc.text("event")
                text = doc.text("text")
                at = doc.text("at")
                took = doc.maybe("took")
                tone = doc.word("tone")
                markText = doc.maybe("mark_text")
            }
        }
        /// Os últimos 50, novos em cima.
        public var rows: [Row]
        public var more: String?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            rows = doc.list("rows")
            more = doc.maybe("more")
        }
    }

    /// As linhas de um nó, e de onde veio a escolhida.
    public struct Rows: Decodable, Equatable, Sendable {
        /// "Where this row came from".
        public struct Source: Decodable, Equatable, Sendable {
            public struct Item: Decodable, Equatable, Sendable {
                public var label: String
                public var marks: [DocMark]
                public var text: String
                public var mono: Bool

                public init(from decoder: any Decoder) throws {
                    let doc = try DocReader(decoder)
                    label = doc.text("label")
                    marks = doc.list("marks")
                    text = doc.text("text")
                    mono = doc.flag("mono")
                }
            }
            public var title: String
            public var items: [Item]

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                title = doc.text("title")
                items = doc.list("items")
            }
        }
        public var table: DocTable
        /// A `key` da linha escolhida.
        public var selected: String?
        public var source: Source?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            table = try DocTable(from: decoder)
            selected = doc.maybe("selected")
            source = doc.maybe("source")
        }
    }

    public struct Code: Decodable, Equatable, Sendable {
        public struct Line: Decodable, Equatable, Identifiable, Sendable {
            public var number: Int
            public var text: String
            public var op: LineChange
            /// Num diff, a linha que sai e a que entra têm o mesmo número.
            public var id: String { op.rawValue + String(number) }

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                number = doc.count("n")
                text = try doc.need("text")
                op = doc.maybe("op") ?? .same
            }
        }
        public var files: [DocFile]
        /// O `path` do arquivo aberto.
        public var file: String
        public var lines: [Line]
        public var editable: Bool

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            files = doc.list("files")
            file = doc.text("file")
            lines = doc.list("lines")
            editable = doc.flag("editable")
        }
    }

    public struct Logs: Decodable, Equatable, Sendable {
        public struct Line: Decodable, Equatable, Sendable {
            public var at: String
            public var text: String
            public var tone: DocTone

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                at = doc.text("at")
                text = try doc.need("text")
                tone = doc.word("tone")
            }
        }
        public var lines: [Line]
        public var more: String?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            lines = doc.list("lines")
            more = doc.maybe("more")
        }
    }

    public struct TerminalLine: Decodable, Equatable, Sendable {
        public var who: String
        public var mark: DocMark?
        public var text: String
        public var tone: DocTone

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            who = doc.text("who")
            mark = doc.maybe("mark")
            text = try doc.need("text")
            tone = doc.word("tone")
        }
    }

    /// Eventos segurados, esperando a pessoa.
    public struct Held: Decodable, Equatable, Sendable {
        public struct Row: Decodable, Equatable, Identifiable, Sendable {
            public var id: String
            public var mark: DocMark
            public var title: String
            public var text: String
            public var at: String

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                id = try doc.need("id")
                mark = doc.mark("mark")
                title = doc.text("title")
                text = doc.text("text")
                at = doc.text("at")
            }
        }
        public var rows: [Row]
        public var more: String?

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            rows = doc.list("rows")
            more = doc.maybe("more")
        }
    }

    public struct Version: Decodable, Equatable, Identifiable, Sendable {
        public var version: Int
        public var at: String
        public var by: String
        public var why: String
        public var current: Bool
        /// O que voltar para esta versão desfaz.
        public var text: String?
        public var action: DocAction?
        public var id: Int { version }

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            version = try doc.need("version")
            at = doc.text("at")
            by = doc.text("by")
            why = doc.text("why")
            current = doc.flag("current")
            text = doc.maybe("text")
            action = doc.maybe("action")
        }
    }

    /// Um app sendo construído.
    public struct Build: Decodable, Equatable, Sendable {
        public var checks: [DocCheck]
        public var progress: Double
        public var text: String

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            checks = doc.list("checks")
            progress = min(1, max(0, doc.number("progress")))
            text = doc.text("text")
        }
    }

    public struct SettingsGroup: Decodable, Equatable, Sendable {
        public struct Field: Decodable, Equatable, Identifiable, Sendable {
            public enum Kind: String, Decodable, CaseIterable, Sendable {
                case text, number, choice, list, time, `switch`
                case signIn = "sign_in"
            }
            public var id: String
            public var label: String
            public var help: String?
            public var type: Kind
            public var value: DocValue
            public var options: [DocChoice]
            public var error: String?

            /// Um tipo de campo desconhecido deixa o campo de fora: mostrar e gravar um valor que não se entende estragaria o ajuste.
            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                id = try doc.need("id")
                label = doc.maybe("label") ?? id
                help = doc.maybe("help")
                type = try doc.need("type")
                value = doc.maybe("value") ?? .null
                options = doc.list("options")
                error = doc.maybe("error")
            }
        }
        public var title: String
        public var fields: [Field]

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            title = doc.text("title")
            fields = doc.list("fields")
        }
    }

    // MARK: O que a pessoa aprova
    //
    // Aqui a leitura é exigente: uma linha que não deu para ler não some, ela derruba o corpo para `.unknown`, e com ele os botões.
    // O sim da pessoa vale só para o que estava na tela.

    /// Uma linha de código num diff.
    public enum LineChange: String, Decodable, Sendable {
        case same = " ", removed = "-", added = "+"
    }

    public struct Fix: Decodable, Equatable, Sendable {
        public struct File: Decodable, Equatable, Identifiable, Sendable {
            public struct Line: Decodable, Equatable, Sendable {
                public var op: LineChange
                public var text: String
            }
            public var mark: DocMark
            public var file: String
            public var note: String
            public var lines: [Line]
            public var id: String { file }

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                mark = doc.mark("mark")
                file = try doc.need("file")
                note = doc.text("note")
                lines = try doc.need("lines")
            }
        }
        /// Um endereço novo que o conserto passa a usar.
        public struct Host: Decodable, Equatable, Sendable {
            public var host: String
            public var text: String
        }
        /// O que mudou lá fora e o que foi feito, nas palavras de quem consertou.
        public var why: String?
        /// O que a pessoa precisa ler antes do sim: uma linha de aviso cada.
        public var warnings: [String]
        public var tested: [DocCheck]
        /// Todos os arquivos diferentes do que está rodando, o principal primeiro.
        public var files: [File]
        public var hosts: [Host]
        public var held: String?
        public var hash: String

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            why = try doc.sure("why")
            warnings = try doc.sure("warnings") ?? []
            tested = try doc.need("tested")
            files = try doc.need("files")
            hosts = try doc.sure("hosts") ?? []
            held = try doc.sure("held")
            hash = try doc.need("hash")
        }
    }

    public struct Plan: Decodable, Equatable, Sendable {
        public enum Does: String, Decodable, Sendable { case create, code, remove }

        /// Uma escolha que vem antes da lista: "Where hotels.example runs".
        public struct Question: Decodable, Equatable, Sendable {
            public struct Option: Decodable, Equatable, Identifiable, Sendable {
                public var id: String
                public var mark: DocMark
                public var title: String
                public var text: String?
                public var selected: Bool
            }
            public var title: String
            public var options: [Option]
            public var text: String?
        }

        public struct Row: Decodable, Equatable, Sendable {
            public enum Change: String, Decodable, Sendable { case create, update, replace, delete, keep }
            public enum State: String, Decodable, Sendable { case todo, doing, done, failed }
            public var mark: DocMark
            public var kind: String
            public var name: String
            public var detail: String
            public var change: Change
            public var state: State
            /// Fica aberto para a internet.
            public var isPublic: Bool
            /// Guarda dado da pessoa.
            public var keeps: Bool
            public var error: String?

            public init(from decoder: any Decoder) throws {
                let doc = try DocReader(decoder)
                mark = doc.mark("mark")
                kind = try doc.need("kind")
                name = try doc.need("name")
                detail = try doc.need("detail")
                change = try doc.need("change")
                state = try doc.need("state")
                isPublic = try doc.need("public")
                keeps = try doc.need("keeps")
                error = try doc.sure("error")
            }
        }

        public struct Account: Decodable, Equatable, Identifiable, Sendable {
            public var id: String
            public var label: String
            public var text: String
            public var selected: Bool
            public var off: String?
        }

        public struct Step: Decodable, Equatable, Sendable {
            public var text: String
            public var action: DocAction?
        }

        public struct KeepData: Decodable, Equatable, Sendable {
            public var on: Bool
            public var label: String
        }

        public var question: Question?
        public var does: Does
        public var columns: [String]
        public var rows: [Row]
        public var warnings: [String]
        /// O que só a pessoa pode fazer, com o botão que abre a página onde se faz.
        public var steps: [Step]
        public var accounts: [Account]
        public var files: [DocFile]
        /// Só ao apagar.
        public var keepData: KeepData?
        public var cost: String
        public var hash: String

        public init(from decoder: any Decoder) throws {
            let doc = try DocReader(decoder)
            question = try doc.sure("question")
            does = try doc.need("does")
            columns = try doc.need("columns")
            rows = try doc.need("rows")
            warnings = try doc.need("warnings")
            steps = try doc.sure("steps") ?? []
            accounts = try doc.need("accounts")
            files = try doc.need("files")
            keepData = try doc.sure("keep_data")
            cost = try doc.need("cost")
            hash = try doc.need("hash")
        }
    }
}
