import RackyCore
import RackyProtocol
import AppKit
import Foundation
import Testing

@testable import RackyUI

/// As telas de Pipelines dentro da janela do app: página do centro, voltar, barra lateral, barra de baixo, painel direito e Esc.
@MainActor
@Suite(.serialized, .offscreenAppKit, .tags(.integration), .timeLimit(.minutes(2)))
struct PipelineAppTests {
    private func open(_ extra: [String: String] = [:]) async throws -> (env: AppEnvironment, window: MainWindowController, home: URL) {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("racky-pipelines-\(UUID().uuidString.lowercased())", isDirectory: true)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        let env = AppEnvironment(environment: [
            "RACKY_SKIP_ONBOARDING": "1", "RACKY_HOME": home.path, "RACKY_USER_HOME": home.path, "RACKY_AGENTS_ROOT": home.appending(path: "agents").path, "RACKY_TEST_HEADLESS": "1",
        ].merging(extra) { $1 })
        return (env, await EmptyWindowTreeTests.host(env, size: NSSize(width: 1440, height: 900)), home)
    }

    private func wait(_ what: String, _ condition: () -> Bool) async throws {
        for _ in 0..<400 where !condition() { try await Task.sleep(for: .milliseconds(25)) }
        #expect(condition(), "\(what)")
    }

    private func key(_ text: String, _ code: UInt16, in window: NSWindow? = nil) throws -> NSEvent {
        try #require(NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window?.windowNumber ?? 0, context: nil,
            characters: text, charactersIgnoringModifiers: text, isARepeat: false, keyCode: code))
    }
    private func escape() throws -> NSEvent { try key("\u{1b}", 53) }

    @Test func aPipelineIsAPageOfTheWindow() async throws {
        let (env, controller, home) = try await open()
        defer { controller.window?.close(); try? FileManager.default.removeItem(at: home) }
        let pipelines = env.pipelines
        pipelines.hear(.document(.home, .home(try PipelineExample.read("home"))), isHome: true)
        #expect(env.statusBar.pipelines() == "1 cloud computer running")

        _ = try await env.registry.perform(.pagePipelines, .press)
        #expect(env.computers.page == .pipelines)
        #expect(env.rightPanel.givesWay)
        await VisualBatchTests.settle(200)
        for id in [A11yID.sidebarPipeline("hotel-prices"), .sidebarNeed(try #require(pipelines.home?.needs.first?.id)), .statusBarPipelines] {
            #expect(env.elements.snapshot().find(id)?.frame != nil, "\(id)")
        }

        _ = try await env.registry.perform(.pipelinesOpen, .select("hotel-prices"))
        #expect(env.computers.page == .pipeline("hotel-prices"))
        pipelines.hear(.document(.pipeline("hotel-prices", view: "steps"), .pipeline(try PipelineExample.pipeline("hotel-prices.review"))), isHome: false)
        await VisualBatchTests.settle(200)
        #expect(env.elements.snapshot().find(.pipelinesNode("hotels"))?.frame != nil)
        #expect(!pipelines.isDown, "sem serviço ainda, a tela espera: não diz que ele parou")

        // Esc solta a caixa, e só depois fecha a página.
        let page = pipelines.page("hotel-prices")
        _ = try await env.registry.perform(.pipelinesSelect, .select("hotel-prices|clean-prices"))
        #expect(controller.closePageOnEscape(try escape()))
        #expect(page.selection == nil)
        #expect(env.computers.page == .pipeline("hotel-prices"))
        _ = try await env.registry.perform(.navBack, .press)
        #expect(env.computers.page == .pipelines)
        #expect(controller.closePageOnEscape(try escape()))
        #expect(env.computers.page == .workspace)
        #expect(!env.rightPanel.givesWay)
    }

    /// Cada folha é um cartão da janela, com o nome dela, e Esc a fecha sem apagar o rascunho.
    @Test func theSheetsAreCardsOfTheWindow() async throws {
        let (env, controller, home) = try await open()
        defer { controller.window?.close(); try? FileManager.default.removeItem(at: home) }
        let pipelines = env.pipelines, new: NewDoc = try PipelineExample.read("new"), add: AddDoc = try PipelineExample.read("add")
        pipelines.source.new = { new }
        pipelines.source.add = { _, _, _, _ in add }
        pipelines.present(.new)
        try await wait("New pipeline na tela") { env.elements.snapshot().find(.overlayPipelineNewCreate)?.frame != nil }
        #expect(env.overlays.top?.spec.name == "pipelineNew")
        pipelines.drafts.new.ask = "Every order"
        _ = try await env.registry.perform(.pipelinesCloseSheet, .press)
        #expect(pipelines.sheet.kind == nil)
        #expect(pipelines.drafts.new.ask == "Every order")
        try await wait("fechou") { env.overlays.top == nil }

        // Quem fecha todos os cartões da janela também acaba com a folha: o botão abre de novo.
        pipelines.present(.new)
        try await wait("aberta") { env.overlays.top?.spec.name == "pipelineNew" }
        env.overlays.dismissAll()
        try await wait("a folha acabou") { pipelines.sheet.kind == nil }

        pipelines.present(.add(pipeline: "hotel-prices", kind: "step", after: nil))
        try await wait("Add na tela") { env.elements.snapshot().find(.overlayPipelineAddSearch)?.frame != nil }
        // Uma folha pede outra: a primeira dá o lugar.
        pipelines.present(.signIn("s1"))
        pipelines.hear(.document(.signIn("s1"), .signIn(try PipelineExample.read("sign-in.key"))), isHome: false)
        try await wait("o login na tela") { env.overlays.top?.spec.name == "pipelineSignIn" }
        #expect(pipelines.sheet.kind == .signIn("s1"))
        pipelines.leaveSheet()
        try await wait("fechou") { env.overlays.top == nil }
    }

    /// Return na busca escolhe o que a pessoa escreveu, e não o primeiro da lista de uma letra atrás.
    @Test func returnWaitsForTheListOfWhatIsWritten() async throws {
        let (env, controller, home) = try await open()
        defer { controller.window?.close(); try? FileManager.default.removeItem(at: home) }
        let pipelines = env.pipelines, add: AddDoc = try PipelineExample.read("add")
        var other = add
        other.items.removeFirst()
        pipelines.source.add = { [other] _, _, _, words in
            if words == "broken" { throw PipelineProblem(.slow) }
            try await Task.sleep(for: .milliseconds(50))
            return words == nil ? add : other
        }
        pipelines.present(.add(pipeline: "hotel-prices", kind: "app", after: nil))
        try await wait("a lista") { pipelines.sheet.addDoc == add }
        #expect(await pipelines.found() == nil, "nothing written, nothing to choose")
        pipelines.sheet.search = "shop"
        pipelines.search()
        #expect(await pipelines.found() == other)
        pipelines.sheet.search = "broken"
        pipelines.search()
        #expect(await pipelines.found() == nil, "the list on the screen is of the search before")
    }

    /// Um login é digitado de ponta a ponta com o Tab: nem a senha nem o que vem depois dela pode cair no vazio.
    @Test func tabWalksThroughTheFieldsOfASignIn() async throws {
        let (env, controller, home) = try await open()
        let window = try #require(controller.window)
        defer { window.close(); try? FileManager.default.removeItem(at: home) }
        env.pipelines.open("hotel-prices")
        env.pipelines.hear(.document(.pipeline("hotel-prices", view: "steps"), .pipeline(try PipelineExample.pipeline("hotel-prices.review"))), isHome: false)
        env.pipelines.hear(.document(.agent("hotel-prices"), .agent(try PipelineExample.read("hotel-prices.agent.review"))), isHome: false)
        await VisualBatchTests.settle(200)
        env.pipelines.present(.signIn("s1"))
        // Como a caixa de e-mail: um segredo entre dois campos comuns.
        var form = try #require(try JSONSerialization.jsonObject(with: PipelineExample.data("sign-in.key")) as? [String: Any])
        let one = try #require((form["fields"] as? [[String: Any]])?.first)
        form["fields"] = [("user", false), ("password", true), ("host", false)].map { id, secret in one.merging(["id": id, "secret": secret]) { $1 } }
        let doc = try JSONDecoder().decode(SignInDoc.self, from: JSONSerialization.data(withJSONObject: form)), fields = doc.fields.map(\.id)
        env.pipelines.hear(.document(.signIn("s1"), .signIn(doc)), isHome: false)
        try await wait("the form") { env.elements.snapshot().find(.overlayPipelineSignInField(fields[0]))?.frame != nil }
        OffscreenAppKit.makeKeyBehind(window)
        func typing() -> AnyObject? { (window.firstResponder as? NSText)?.delegate }
        try await wait("a field has the keyboard") { typing() != nil }
        for (index, field) in fields.enumerated() {
            window.sendEvent(try key(String(index), 0, in: window))
            try await wait("typed in \(field)") { env.pipelines.sheet.typed[field] == String(index) }
            let before = typing()
            window.sendEvent(try key("\t", 48, in: window))
            try await wait("Tab leaves \(field)") { typing() != nil && typing() !== before }
        }
        let first = typing()
        window.sendEvent(try key("\u{19}", 48, in: window))
        try await wait("Shift-Tab goes back, around the first field") { typing() != nil && typing() !== first }
        window.sendEvent(try key("z", 6, in: window))
        try await wait("typed in the last field") { env.pipelines.sheet.typed[fields[fields.count - 1]]?.contains("z") == true }
    }

    /// O canvas é uma parada só do Tab: dentro dele andam as setas, Enter escolhe, 0, + e - aproximam.
    @Test func theCanvasIsUsedWithTheKeyboard() async throws {
        let (env, controller, home) = try await open()
        let window = try #require(controller.window)
        defer { window.close(); try? FileManager.default.removeItem(at: home) }
        env.pipelines.open("hotel-prices")
        env.pipelines.hear(.document(.pipeline("hotel-prices", view: "steps"), .pipeline(try PipelineExample.pipeline("hotel-prices.review"))), isHome: false)
        let page = env.pipelines.page("hotel-prices"), canvas = try #require(page.canvas)
        await VisualBatchTests.settle(300)
        OffscreenAppKit.makeKeyBehind(window)
        env.pipelines.focusCanvas()
        await VisualBatchTests.settle(200)
        func press(_ text: String, _ code: UInt16) async throws {
            window.sendEvent(try key(text, code, in: window))
            await VisualBatchTests.settle(100)
        }
        #expect(canvas.cursor == "hotels", "sai da caixa escolhida")
        try await press("\u{F703}", 124)
        #expect(canvas.cursor == "clean-prices")
        #expect(canvas.showsCursor)
        #expect(page.selection?.node == "hotels", "andar não troca o painel")
        try await press("\r", 36)
        #expect(page.selection?.node == "clean-prices")
        // Enter leva ao painel, e Esc de lá traz de volta sem soltar a caixa.
        try await press("\u{1b}", 53)
        #expect(page.selection?.node == "clean-prices")
        try await press("+", 24)
        #expect(canvas.isZoomed)
        // Quem escreve ao agente escreve: os mesmos sinais só valem com o foco no desenho.
        env.pipelines.hear(.document(.agent("hotel-prices"), .agent(try PipelineExample.read("hotel-prices.agent.review"))), isHome: false)
        await VisualBatchTests.settle(200)
        let scale = canvas.scale, field = try #require(Self.fields(window.contentView).max { $0.convert($0.bounds, to: nil).minX < $1.convert($1.bounds, to: nil).minX })
        #expect(window.makeFirstResponder(field))
        await VisualBatchTests.settle(100)
        for (text, code) in [("0", 29), ("-", 27), ("+", 24)] as [(String, UInt16)] { try await press(text, code) }
        #expect(canvas.scale == scale)
        #expect(env.pipelines.drafts.texts[PipelineDrafts.agent("hotel-prices")] == "0-+")
        env.pipelines.focusCanvas()
        await VisualBatchTests.settle(200)
        try await press("0", 29)
        #expect(!canvas.isZoomed)
    }

    private static func fields(_ view: NSView?) -> [NSTextView] {
        guard let view else { return [] }
        return ((view as? NSTextView).map { $0.isEditable ? [$0] : [] } ?? []) + view.subviews.flatMap { fields($0) }
    }

    /// O mouse de verdade: um clique escolhe, e arrastar em "Where it runs" manda o passo para a outra faixa.
    @Test func theMouseSelectsAndMoves() async throws {
        let (env, controller, home) = try await open()
        let window = try #require(controller.window)
        defer { window.close(); try? FileManager.default.removeItem(at: home) }
        var asked: [String] = []
        env.pipelines.act = { id, args, _ in
            asked.append("\(id) \(args["node"] ?? .null) \(args["runs"] ?? .null)")
            return try JSONDecoder().decode(ActionReply.self, from: Data("{}".utf8))
        }
        env.pipelines.open("hotel-prices")
        env.pipelines.open(view: "where", of: "hotel-prices")
        env.pipelines.hear(.document(.pipeline("hotel-prices", view: "where"), .pipeline(try PipelineExample.pipeline("hotel-prices.where"))), isHome: false)
        let page = env.pipelines.page("hotel-prices"), canvas = try #require(page.canvas)
        await VisualBatchTests.settle(300)
        OffscreenAppKit.makeKeyBehind(window)
        let frame = try #require(env.elements.frame(of: .pipelinesNode("clean-prices"))), height = window.contentView?.bounds.height ?? 0
        func mouse(_ type: NSEvent.EventType, down: CGFloat = 0) async throws {
            window.sendEvent(try #require(NSEvent.mouseEvent(
                with: type, location: CGPoint(x: frame.midX, y: height - frame.midY - down), modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
                windowNumber: window.windowNumber, context: nil, eventNumber: 0, clickCount: 1, pressure: type == .leftMouseUp ? 0 : 1)))
            await VisualBatchTests.settle(30)
        }
        try await mouse(.leftMouseDown)
        try await mouse(.leftMouseUp)
        try await wait("a click selects") { page.selection?.node == "clean-prices" }

        try await mouse(.leftMouseDown)
        for step in 1...10 { try await mouse(.leftMouseDragged, down: CGFloat(step) * 9.8 * canvas.scale) }
        #expect(canvas.hand == PipelineCanvas.Hand(node: "clean-prices", lane: "job"))
        try await mouse(.leftMouseUp, down: 98 * canvas.scale)
        try await wait("the drop is sent") { !asked.isEmpty }
        #expect(asked == ["place.step \(DocValue.text("clean-prices")) \(DocValue.text("job"))"])
    }

    /// Rolar, `⌘` com a roda e o gesto de aproximar valem em cima do desenho, no ponto do mouse, e em mais nenhum lugar da página.
    @Test func theWheelAndThePinchMoveTheDrawing() async throws {
        let (env, controller, home) = try await open()
        let window = try #require(controller.window)
        defer { window.close(); try? FileManager.default.removeItem(at: home) }
        env.pipelines.open("acme-everything")
        env.pipelines.hear(.document(.pipeline("acme-everything", view: "steps"), .pipeline(try PipelineExample.pipeline("acme-everything"))), isHome: false)
        let canvas = try #require(env.pipelines.page("acme-everything").canvas)
        await VisualBatchTests.settle(300)
        func find(_ view: NSView) -> PipelinePageHost? { view as? PipelinePageHost ?? view.subviews.lazy.compactMap(find).first }
        let content = try #require(window.contentView), page = try #require(find(content)), event = Gesture(), whole = canvas.scale
        event.place = CGPoint(x: canvas.place.midX, y: content.bounds.height - canvas.place.midY)
        event.pinch = 0.5
        page.magnify(with: event)
        #expect(canvas.isZoomed && abs(canvas.scale - whole * 1.5) < 0.01)
        let before = canvas.origin
        event.delta = CGSize(width: -30, height: -20)
        page.scrollWheel(with: event)
        #expect(canvas.origin == CGPoint(x: before.x - 30, y: before.y - 20))
        event.keys = .command
        event.delta = CGSize(width: 0, height: 40)
        page.scrollWheel(with: event)
        #expect(canvas.scale > whole * 1.5)
        page.smartMagnify(with: event)
        #expect(!canvas.isZoomed)
        event.place.y = content.bounds.height - canvas.place.minY + 60  // o cabeçalho
        #expect(page.target(event) == nil)
    }

    nonisolated private final class Gesture: NSEvent {
        var place = CGPoint.zero
        var delta = CGSize.zero
        var pinch: CGFloat = 0
        var keys: NSEvent.ModifierFlags = []
        override var locationInWindow: NSPoint { place }
        override var scrollingDeltaX: CGFloat { delta.width }
        override var scrollingDeltaY: CGFloat { delta.height }
        override var hasPreciseScrollingDeltas: Bool { true }
        override var magnification: CGFloat { pinch }
        override var modifierFlags: NSEvent.ModifierFlags { keys }
    }

    /// Com `python3 -m fixtures.serve --live` ligado por fora: `RACKY_PIPELINES_EXAMPLES=<porta>:<chave>`.
    @Test(.enabled(if: ProcessInfo.processInfo.environment["RACKY_PIPELINES_EXAMPLES"] != nil))
    func theExamplesServerFeedsTheScreens() async throws {
        let (env, controller, home) = try await open([
            "RACKY_CONTROL_DEV": "1", "RACKY_PIPELINES_EXAMPLES": try #require(ProcessInfo.processInfo.environment["RACKY_PIPELINES_EXAMPLES"]),
        ])
        defer { controller.window?.close(); try? FileManager.default.removeItem(at: home) }
        let pipelines = env.pipelines
        try await wait("home") { pipelines.home?.pipelines.isEmpty == false }
        _ = try await env.registry.perform(.pipelinesOpen, .select("customer-360"))
        let page = pipelines.page("customer-360")
        try await wait("the drawing") { page.canvas != nil }
        try await wait("a live event") { page.last != nil }
        PipelineScreen.save(try #require(controller.window?.contentView), "live", scale: 2)
        _ = try await env.registry.perform(.pipelinesView, .select("customer-360|where"))
        try await wait("the other view") { page.canvas?.stage.kind == .where }
        _ = try await env.registry.perform(.pipelinesOpen, .select("hotel-prices"))
        try await wait("the other pipeline") { pipelines.page("hotel-prices").canvas != nil }
        await VisualBatchTests.settle(500)
        PipelineScreen.save(try #require(controller.window?.contentView), "examples", scale: 2)

        // O painel, o conserto aprovado, a conversa, as folhas e Connections, com o serviço respondendo.
        let hotels = pipelines.page("hotel-prices")
        try await wait("the agent") { hotels.agent != nil }
        try await wait("the fix") { hotels.panel.doc?.body.hash != nil }
        let approve = try #require(hotels.panel.doc?.actions.first { $0.id == "fix.approve" })
        pipelines.refusesApprovals = false
        _ = try await env.registry.perform(.pipelinesDo, PipelineCommand(approve, on: .pipeline("hotel-prices")).argument)
        try await wait("the run goes on") { hotels.header?.badge?.text != "Waiting for you" }
        for tab in ["data", "code", "logs", "settings"] {
            _ = try await env.registry.perform(.pipelinesSelect, .select("hotel-prices|hotels|\(tab)"))
            try await wait(tab) { hotels.panel.doc?.tab == tab }
        }
        _ = try await env.registry.perform(.pipelinesAsk, .set("hotel-prices|Alert me"))

        pipelines.present(.new)
        try await wait("New pipeline") { pipelines.sheet.newDoc != nil }
        pipelines.drafts.new.ask = "Every order"
        _ = try await env.registry.perform(.pipelinesCreate, .press)
        try await wait("the new pipeline") { pipelines.place == .one("new-pipeline") && pipelines.page("new-pipeline").canvas != nil }
        pipelines.present(.add(pipeline: "new-pipeline", kind: "source", after: nil))
        try await wait("Add an app") { pipelines.sheet.addDoc != nil }
        pipelines.leaveSheet()

        _ = try await env.registry.perform(.pipelinesOpen, .select("customer-360"))
        pipelines.present(.replay(pipeline: "customer-360"))
        try await wait("the replay") { page.replay != nil }
        #expect(pipelines.escape())

        pipelines.showPage(.connections)
        try await wait("Connections") { pipelines.connections != nil }
        pipelines.open(topic: .signIn("key"))
        try await wait("a login") { pipelines.sheet.signIn?.fields.isEmpty == false }
        let next = try #require(pipelines.sheet.signIn?.actions.first { $0.id == "sign_in.next" })
        pipelines.sheet.typed["key"] = "x"
        _ = try await env.registry.perform(.pipelinesDo, PipelineCommand(next, on: .signIn("key")).argument)
        try await wait("signed in") { pipelines.sheet.signIn?.state == .done }
        try await wait("it closes by itself") { pipelines.sheet.kind == nil }
    }
}
