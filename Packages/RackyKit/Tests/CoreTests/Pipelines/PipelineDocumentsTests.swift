import CoreGraphics
import Foundation
import Testing

@testable import RackyCore

/// Os tipos dos documentos das telas de pipelines, contra os exemplos que todas as telas usam.
struct PipelineDocumentsTests {
    // MARK: Nada do exemplo se perde

    /// Chaves dos exemplos que nenhum tipo em Swift guarda, de propósito. Hoje não há nenhuma.
    static let leftOut: Set<String> = []

    /// Troca cada valor de cada exemplo, um por vez, e confere que o documento lido muda. Uma chave que nenhum tipo lê não muda nada, e uma palavra
    /// (`tone`, `state`...) que o app não conhece também não: as duas aparecem aqui com o caminho.
    @Test(arguments: PipelineExamples.documents.keys.sorted())
    func everyValueOfEveryExampleReachesTheApp(kind: String) throws {
        let read = try #require(PipelineExamples.documents[kind])
        let examples = try PipelineExamples.names.filter { PipelineExamples.kind($0) == kind }
            .map { (name: $0, data: try PipelineExamples.data($0)) }.sorted { $0.data.count < $1.data.count }
        #expect(!examples.isEmpty, "there is no example of \(kind)")
        var tried = Set<String>(), patterns = Set<String>(), empty: [(ExampleLeaf, DocValue, AnyDocument, String)] = [], lost: [String] = []

        func reaches(_ leaf: ExampleLeaf, _ tries: [DocValue], _ whole: DocValue, _ same: AnyDocument) throws -> Bool {
            for new in tries {
                let changed = try? read(JSONEncoder().encode(leaf.swapped(new, in: whole)))
                if changed != same { return true }  // nil também conta: a chave é exigida
            }
            return false
        }

        for (name, data) in examples {
            let whole = try JSONDecoder().decode(DocValue.self, from: data), same = try read(data)
            for leaf in ExampleLeaf.all(of: whole) {
                if leaf.value == .null || leaf.value == .list([]) || leaf.value == .object([:]) { empty.append((leaf, whole, same, name)); continue }
                patterns.insert(leaf.pattern)
                // Cada palavra curta é conferida uma vez em cada lugar em que aparece; de um texto livre basta um.
                let word = leaf.value.text.flatMap { $0.count <= 12 && $0.allSatisfy { $0.isLowercase || $0 == "_" } ? $0 : nil } ?? ""
                guard tried.insert(leaf.pattern + "=" + word).inserted else { continue }
                if try !reaches(leaf, Self.others(than: leaf.value), whole, same) { lost.append("\(leaf.pattern) = \(leaf.value) in \(name)") }
            }
        }
        // O que está vazio num exemplo costuma estar cheio em outro. O que é vazio em todos ganha um valor inventado.
        for (leaf, whole, same, name) in empty where !patterns.contains(where: { $0.hasPrefix(leaf.pattern) }) {
            guard tried.insert(leaf.pattern).inserted else { continue }
            if try !reaches(leaf, Self.made, whole, same) { lost.append("\(leaf.pattern) (empty in every example) in \(name)") }
        }
        lost.removeAll { line in Self.leftOut.contains { line.hasPrefix($0 + " ") } }
        #expect(lost.isEmpty, "keys that no type reads, or words the app does not know:\n\(lost.joined(separator: "\n"))")
    }

    @Test func thereIsAnExampleForEveryDocument() {
        #expect(PipelineExamples.names.count >= 79)
        #expect(Set(PipelineExamples.names.map(PipelineExamples.kind)) == Set(PipelineExamples.documents.keys))
    }

    /// As palavras que são o valor neutro do grupo delas: trocá-las por uma desconhecida não muda nada, então a prova é trocar por outra conhecida.
    private static let neutral: Set<String> = [
        "neutral", "idle", "waiting", "runs", "steps", "card", "solid", "normal", "outline", "left", "step", "note", "ok", "browser",
    ]

    private static func others(than value: DocValue) -> [DocValue] {
        switch value {
        case .text(let text): [.text(text + "~")] + (neutral.contains(text) ? ["bad", "failed", "live", "tile", "dots", "dim", "primary", "right", "user"].map(DocValue.text) : [])
        case .whole(let number): [.whole(number + 1), .whole(number - 1)]
        case .number(let number): [.number(number + 0.1), .number(number - 0.1), .number(number * 0.9)]
        case .flag(let flag): [.flag(!flag)]
        case .null, .list, .object: []
        }
    }

    private static let made: [DocValue] = {
        let thing = DocValue.object(["id": .text("x"), "text": .text("x"), "title": .text("x"), "label": .text("x"), "logo": .text("x"), "path": .text("x")])
        return [.text("x"), .text("claude"), .text("+"), .text("https://example.com/x"), .whole(1), .flag(true), thing, .list([.text("x")]), .list([thing])]
    }()

    // MARK: Cada valor no lugar certo

    @Test func theLivePictureHasItsParts() throws {
        let doc: PipelineDoc = try PipelineExamples.read("customer-360")
        #expect(doc.name == "customer-360" && doc.mode == .live && doc.view == "steps" && doc.places == nil)
        #expect(doc.client?.name == "Acme" && doc.client?.letter == "A" && doc.client?.color == "#5b5fd6")
        #expect(doc.badge == DocBadge(text: "7 of 10 connected", tone: .ai))
        #expect(doc.views.map(\.label) == ["Steps", "Where it runs"])
        guard case .live(let strip) = doc.strip else { Issue.record("no live strip"); return }
        #expect(strip.on && strip.mark == .logo("shopify") && strip.title == "Shopify" && strip.action?.client == .holdView)
        #expect(doc.canvas.kind == .live && doc.canvas.dots && doc.canvas.titles.first?.text == "Webhooks")

        let nodes = Dictionary(uniqueKeysWithValues: doc.canvas.nodes.map { ($0.id, $0) })
        let postgres = try #require(nodes["postgres"])
        #expect(postgres.shape == .tile && postgres.state == .building && postgres.by == .claude && postgres.progress != nil && postgres.label == "Postgres")
        #expect(postgres.frame == CGRect(x: 19, y: 190, width: 48, height: 48))
        #expect(nodes["linkedin"]?.state == .needsYou)
        let service = try #require(nodes["service:webhooks"])
        #expect(service.shape == .service && service.rows.map(\.title) == ["Lambda", "SQS"] && service.name == "Lambda, SQS", "it can be spoken")
        #expect(nodes["add"]?.shape == .ghost && nodes["add"]?.action?.client == .add(kind: "source", after: nil))
        guard case .changes(let changes)? = nodes["clean"]?.body.first else { Issue.record("Clean shows what it changed"); return }
        #expect(changes.first?.before == "R$ 249,90" && changes.first?.after == "249.90" && changes.first?.mark == .logo("google_sheets"))

        let pulse = try #require(doc.canvas.pulses["shopify"])
        #expect(pulse.color == "#95BF47" && pulse.milliseconds > 0 && !pulse.path.cgPath.isEmpty)
        #expect(doc.canvas.flow["service:webhooks"]?.contains { $0.flash == "customers" } == true)
    }

    @Test func theRunsPictureHasItsBarsAndTheChoiceOfPlace() throws {
        let steps: PipelineDoc = try PipelineExamples.read("hotel-prices.review")
        guard case .runs(let strip)? = steps.strip else { Issue.record("no runs"); return }
        #expect(strip.label == "Last 30 runs" && strip.bars.count == 30 && strip.bars.last?.run == 213 && strip.bars.last?.height == 22)
        #expect(steps.select?.node == "hotels" && steps.select?.tab == "fix")
        #expect(steps.canvas.wires.first { $0.id == "start:hotels" }?.curve == .side)

        let place: PipelineDoc = try PipelineExamples.read("hotel-prices.where")
        #expect(place.canvas.kind == .where && place.places?.map(\.id) == ["aws", "gcp", "azure", "mac"] && place.places?.first?.selected == true)
        #expect(place.canvas.lanes.map(\.drop) == [nil, "browser", "function", "job", nil])
        #expect(place.canvas.lanes[1].empty?.text == "Empty, costs nothing" && place.canvas.lanes[1].y == 66 && place.canvas.lanes[1].height == 98)
        #expect(place.canvas.nodes.first { $0.id == "hotels" }?.drag == true)
        guard case .places(let compare)? = place.strip else { Issue.record("nothing to compare"); return }
        #expect(compare.selected == "claude" && compare.options.map(\.label) == ["Today", "Claude's choice"])
    }

    /// O nome do arquivo diz o corpo que ele mostra.
    @Test func everyPanelOpensTheRightBody() throws {
        for name in PipelineExamples.names where PipelineExamples.kind(name) == "panel" {
            let panel: PanelDoc = try PipelineExamples.read(name)
            #expect(panel.body != .unknown, "\(name)")
            #expect(panel.tabs.contains { $0.id == panel.tab }, "\(name): the open tab is one of the tabs")
        }
        let fix: PanelDoc = try PipelineExamples.read("hotel-prices.panel.fix")
        guard case .fix(let change) = fix.body else { Issue.record("not a fix"); return }
        #expect(change.files.first?.file == "hotel_prices.py" && change.files.first?.lines.contains { $0.op == .added } == true)
        #expect(!change.tested.isEmpty && change.tested.allSatisfy { $0.state == .ok } && change.hosts.isEmpty)
        #expect(fix.actions.contains { $0.id == "fix.approve" && $0.args["hash"]?.text == change.hash }, "the yes is for what is on the screen")

        let plan: PanelDoc = try PipelineExamples.read("hotel-prices.panel.plan")
        guard case .plan(let list) = plan.body else { Issue.record("not a plan"); return }
        #expect(list.does == .create && list.columns == ["Will create", "Name", "Detail"] && list.rows.allSatisfy { $0.change == .create && $0.state == .todo })
        #expect(list.question?.options.first { $0.selected }?.text == "Claude's choice")

        guard case .plan(let update) = try PipelineExamples.read("hotel-prices.panel.plan.update", as: PanelDoc.self).body else { Issue.record("not a plan"); return }
        #expect(list.steps.isEmpty && update.steps.map(\.action?.label) == ["Open Amazon Bedrock"])
        #expect(update.steps.first?.action?.args["url"]?.text?.hasPrefix("https://") == true)

        let settings: PanelDoc = try PipelineExamples.read("hotel-prices.panel.start")
        guard case .settings(let groups) = settings.body else { Issue.record("no settings"); return }
        let fields = groups.flatMap(\.fields)
        #expect(fields.first { $0.id == "at" }?.value == .text("06:00") && fields.first { $0.id == "at" }?.type == .time)
        #expect(fields.first { $0.id == "days" }?.value.texts?.count == 7)

        let data: PanelDoc = try PipelineExamples.read("hotel-prices.panel.data")
        guard case .data(let rows) = data.body else { Issue.record("no data"); return }
        #expect(rows.table.rows.allSatisfy { $0.cells.count == rows.table.columns.count } && rows.table.rows.contains { $0.key == rows.selected })
        #expect(rows.table.columns.contains { $0.align == .right } && rows.source?.title == "Where this row came from")
    }

    @Test func theOtherScreensHaveTheirParts() throws {
        let home: HomeDoc = try PipelineExamples.read("home.late")
        #expect(home.status == "1 cloud computer running" && home.here == ["orders-sync", "ads-spend"] && home.new?.client == .new && home.empty == nil)
        // O que trava tudo vem antes: sem o Keychain nada mais anda.
        #expect(home.needs.first?.pipeline == nil && home.needs.first?.action?.id == "vault.unlock" && home.needs.first?.action?.client == nil)
        #expect(home.needs[1].pipeline == "orders-sync" && home.needs[1].action?.args["node"]?.text?.isEmpty == false && home.needs[1].other == nil)
        // O que foi consertado com o Mac fechado: ver a diferença, ou voltar à versão de antes depois de uma pergunta.
        let fixed = try #require(home.needs.last)
        #expect(fixed.action?.args["tab"]?.text == "fix" && fixed.other?.id == "rollback" && fixed.other?.ask?.hasPrefix("Go back to version 1?") == true)
        #expect(home.pipelines.map(\.marks.count) == [3, 0, 0, 0, 0] && home.pipelines.map(\.bars.count) == [0, 7, 7, 7, 7])
        #expect(home.pipelines.map(\.dot) == [nil, nil, .warn, nil, nil])
        #expect(home.pipelines.first?.menu.first?.ask?.hasPrefix("Pause customer-360?") == true)

        let agent: AgentDoc = try PipelineExamples.read("customer-360.agent.questions")
        #expect(agent.agent?.session == "s-1" && agent.ask.placeholder == "Ask for a change")
        #expect(agent.questions.contains { $0.options.count > 1 } && agent.questions.contains { $0.options.isEmpty })
        #expect(try PipelineExamples.read("hotel-prices.agent.review", as: AgentDoc.self).autoFix?.ask.isEmpty == false)

        let build: BuildDoc = try PipelineExamples.read("customer-360.build")
        #expect(build.seconds == 14 && build.frames.map(\.time) == build.frames.map(\.time).sorted() && build.frames.contains { $0.nodes["stripe"]?.state == .building })

        let accounts: ConnectionsDoc = try PipelineExamples.read("connections")
        #expect(accounts.ai.map(\.title) == ["Claude Code", "Codex"] && accounts.ai.first?.places == ["This Mac", "Your cloud machine"])
        #expect(accounts.found?.title == ["Found in your", "AWS", "account"] && accounts.clouds.count == 3 && accounts.databasesAdd?.id == "sign_in")

        let new: NewDoc = try PipelineExamples.read("new")
        #expect(new.places.map(\.logo) == [.logo("aws"), .logo("gcp"), .logo("azure"), .logo("mac")] && new.placeholder.isEmpty == false && new.clients.count == 2)
        #expect(try PipelineExamples.read("add.step", as: AddDoc.self).items.contains { if case .write? = $0.action?.client { true } else { false } })

        let chat: ChatDoc = try PipelineExamples.read("chat.asks")
        #expect(chat.messages.compactMap(\.tool).map(\.state) == [.ok, .running] && chat.asks?.where == "Answer in Racky" && chat.ask.off == "Answer the question first.")
        #expect(try PipelineExamples.read("computers", as: ComputersDoc.self).items.map(\.where) == ["This Mac", "AWS, us-east-1"])
    }

    @Test func everyStateOfASignInHasAnExample() throws {
        let docs: [SignInDoc] = try PipelineExamples.names.filter { $0.hasPrefix("sign-in.") }.map { try PipelineExamples.read($0) }
        #expect(Set(docs.map(\.state)) == Set(SignInDoc.State.allCases))
        #expect(docs.first { $0.state == .code }?.code == "WDJB-MJHT")
        #expect(docs.first { $0.state == .key }?.fields.first?.secret == true && docs.first { $0.state == .key }?.goesTo?.text.contains("api.stripe.com") == true)
    }

    // MARK: O que este Racky não conhece

    private func decode<T: Decodable>(_ json: String, as type: T.Type = T.self) throws -> T { try JSONDecoder().decode(type, from: Data(json.utf8)) }

    /// As palavras escritas no contrato (`control/views/shapes.py`) são as que o app conhece: uma nova lá aparece aqui.
    @Test func theWordsAreTheOnesOfTheContract() throws {
        let shapes = try String(contentsOf: PipelineExamples.runtime.appendingPathComponent("racky/control/views/shapes.py"), encoding: .utf8)
        func words(_ name: String) throws -> Set<String> {
            let start = try #require(shapes.range(of: "\n\(name) = words("), "\(name) is not in shapes.py")
            let end = try #require(shapes.range(of: ")", range: start.upperBound..<shapes.endIndex))
            return Set(shapes[start.upperBound..<end.lowerBound].split(separator: "\"").map(String.init).filter { $0.contains { $0.isLetter } })
        }
        #expect(try words("tone") == Set(DocTone.allCases.map(\.rawValue)))
        #expect(try words("state") == Set(DocState.allCases.map(\.rawValue)))
        #expect(try words("icon") == Set(DocIcon.allCases.map(\.rawValue)))
    }

    @Test func aStrangeBoxNeverTakesTheOthersDown() throws {
        let whole = try JSONDecoder().decode(DocValue.self, from: PipelineExamples.data("customer-360"))
        guard case .object(var doc) = whole, case .object(var canvas)? = doc["canvas"], case .list(let nodes)? = canvas["nodes"] else { Issue.record("not a drawing"); return }
        let strange: [DocValue] = [
            .null, .text("not a box"), .object([:]), .object(["id": .text("nowhere")]),
            .object(["id": .text("flat"), "shape": .text("card"), "x": .whole(0), "y": .whole(0), "w": .whole(0), "h": .whole(10)]),
            nodes[0],  // o mesmo id de novo
            .object([
                "id": .text("future"), "shape": .text("hexagon"), "x": .whole(900), "y": .number(10.5), "w": .whole(100), "h": .whole(50), "state": .text("teleporting"),
                "title": .text("A new kind of box"), "text": .whole(5), "mark": .object(["picture": .text("cat")]), "progress": .text("half"), "colour": .text("red"),
                "body": .list([.object(["type": .text("hologram")]), .object(["type": .text("count"), "value": .text("7"), "label": .text("rows")])]),
                "foot": .object(["text": .text("Shining"), "tone": .text("pink")]), "action": .object(["id": .text("ui.dance"), "label": .text("Dance")]),
            ]),
        ]
        canvas["nodes"] = .list(strange + nodes + strange)
        canvas["wires"] = .list([.object(["id": .text("to nowhere"), "style": .text("solid")]), .object(["id": .text("broken"), "path": .list([.list([.text("Z")])])])])
        canvas["size"] = .text("big")
        doc["canvas"] = .object(canvas)
        doc["strip"] = .object(["kind": .text("weather")])
        doc["from the future"] = .list([.whole(1)])
        let read = try JSONDecoder().decode(PipelineDoc.self, from: JSONEncoder().encode(DocValue.object(doc)))
        let good: PipelineDoc = try PipelineExamples.read("customer-360")

        #expect(Set(read.canvas.nodes.map(\.id)) == Set(good.canvas.nodes.map(\.id) + ["future"]) && read.canvas.nodes.count == good.canvas.nodes.count + 1)
        let future = try #require(read.canvas.nodes.first { $0.id == "future" })
        #expect(future.shape == .card && future.state == .idle && future.mark == .unknown && future.title == "A new kind of box" && future.text == nil && future.progress == nil)
        #expect(future.body == [.count(value: "7", label: "rows")] && future.foot == DocBadge(text: "Shining", tone: .neutral) && future.action == nil)
        #expect(read.canvas.wires.isEmpty && read.strip == nil)
        #expect(read.canvas.size.width >= 1000 && read.canvas.size.height > 0, "without a size, the boxes say how big it is")
    }

    @Test func aBodyFromTheFutureShowsNothingToPress() throws {
        let panel: PanelDoc = try decode(#"{"rev": 1, "node": "a", "mark": {"icon": "dragon"}, "title": "A", "tabs": [], "tab": "x", "actions": [{"id": "run", "label": "Run", "style": "loud"}], "body": {"kind": "map"}}"#)
        #expect(panel.body == .unknown && panel.actions.isEmpty && panel.mark == .unknown)
    }

    /// O sim vale para o que está na tela: uma linha do plano ou do conserto que não deu para ler não some, ela tira o botão.
    @Test(arguments: ["hotel-prices.panel.plan", "hotel-prices.panel.plan.remove", "hotel-prices.panel.fix", "hotel-prices.panel.change"])
    func nobodyApprovesWhatIsNotOnTheScreen(name: String) throws {
        let good: PanelDoc = try PipelineExamples.read(name)
        #expect(good.body != .unknown && !good.actions.isEmpty)
        let whole = try JSONDecoder().decode(DocValue.self, from: PipelineExamples.data(name))
        let lists = name.contains("plan") ? [".body<plan>.rows[].change", ".body<plan>.rows[].public", ".body<plan>.rows[].name"] : [".body<fix>.files[].lines[].op", ".body<fix>.files[].lines[].text", ".body<fix>.files[].file"]
        for pattern in lists + [name.contains("plan") ? ".body<plan>.hash" : ".body<fix>.hash"] {
            let leaf = try #require(ExampleLeaf.all(of: whole).last { $0.pattern == pattern }, "\(pattern)")
            for odd in [DocValue.null, .whole(7)] {
                let panel = try JSONDecoder().decode(PanelDoc.self, from: JSONEncoder().encode(leaf.swapped(odd, in: whole)))
                #expect(panel.body == .unknown && panel.actions.isEmpty, "\(pattern) = \(odd)")
            }
        }
    }

    @Test func aButtonThatWouldDoTheWrongThingIsNotThere() throws {
        struct Buttons: Decodable { let actions: Lossy<DocAction> }
        let read: Buttons = try decode(#"""
            {"actions": [
              {"id": "run", "label": "Run now", "style": "neon", "icon": "unicorn"},
              {"id": "ui.levitate", "label": "Levitate", "style": "plain"},
              {"id": "ui.open", "label": "Open", "style": "plain", "args": {"url": "http://example.com"}},
              {"id": "ui.open", "label": "Open", "style": "plain", "args": {"url": "file:///etc/passwd"}},
              {"id": "ui.open", "label": "Open", "style": "plain", "args": {"topic": "moon/1"}},
              {"id": "remove", "label": "Remove", "style": "danger", "ask": 5},
              {"id": "remove", "label": "Remove", "style": "danger", "args": "all"},
              {"label": "Nameless", "style": "plain"},
              {"id": "ui.open", "label": "Site", "style": "plain", "args": {"url": "https://example.com/a"}},
              {"id": "ui.open", "label": "Chat", "style": "plain", "args": {"topic": "chat/s-1"}},
              {"id": "ui.select", "label": "Run 213", "style": "plain", "args": {"run": 213, "tab": "logs"}},
              {"id": "ui.open_file", "label": "Editor", "style": "plain", "args": {"path": "steps/clean.py", "line": 12}}
            ]}
            """#)
        #expect(read.actions.items.map(\.label) == ["Run now", "Site", "Chat", "Run 213", "Editor"])
        #expect(read.actions.items[0].style == .outline && read.actions.items[0].icon == nil && read.actions.items[0].client == nil)
        #expect(read.actions.items[1].client == .openPage(try #require(URL(string: "https://example.com/a"))) && read.actions.items[2].client == .openTopic(.chat("s-1")))
        #expect(read.actions.items[3].client == .select(pipeline: nil, view: nil, node: nil, tab: "logs", run: 213))
        #expect(read.actions.items[4].client == .openFile(path: "steps/clean.py", line: 12))
    }

    @Test func aMarkIsALogoAnIconOrLetters() throws {
        #expect(try decode(#"{"logo": "@hotel-prices/hotels_example"}"#) == DocMark.logo("@hotel-prices/hotels_example"))
        #expect(try decode(#"{"icon": "clock"}"#) == DocMark.icon(.clock))
        #expect(try decode(#"{"letters": "AE"}"#) == DocMark.letters("AE"))
        #expect(try decode(#"{"icon": "dragon"}"#) == DocMark.logo("app"), "the neutral drawing of an app")
    }

    @Test func anUnknownCheckIsNeverShownAsPassed() throws {
        let check: DocCheck = try decode(#"{"text": "price above zero", "state": "probably"}"#)
        #expect(check.state == .waiting)
        let field: SignInDoc.Field = try decode(#"{"id": "key", "label": "Key"}"#)
        #expect(field.secret, "a field that does not say so is hidden")
    }

    // MARK: Endereços

    @Test func aTopicIsReadAndWrittenTheSameWay() {
        for text in ["home", "connections", "sessions", "computers", "data", "library", "pipeline/hotel-prices/where", "agent/hotel-prices", "panel/customer-360/steps/service:webhooks/live", "pulse/customer-360",
                     "sign-in/si-1", "chat/s-1"] {
            #expect(PipelineTopic(text)?.text == text)
        }
        for text in ["", "/", "moon", "home/", "pipeline/hotel-prices", "panel/a/b/c", "agent/", "chat/a/b"] { #expect(PipelineTopic(text) == nil, "\(text)") }
        #expect(PipelineTopic("panel/a/steps/n/fix")?.pipeline == "a" && PipelineTopic.home.pipeline == nil)
    }

    /// Trocar um número não troca o tipo dele: `run` 213 volta para o serviço como 213, e não como 213.0.
    @Test func whatAButtonSendsIsWhatTheServiceWrote() throws {
        let text = #"{"after":null,"hash":"9d1c","many":[1,"a",false],"ratio":0.5,"run":213}"#
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        #expect(String(decoding: try encoder.encode(try decode(text, as: DocValue.self)), as: UTF8.self) == text)
    }
}
