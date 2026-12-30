import RackyCore
import RackyDesignSystem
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
        let window = try #require(controller.window), sheet = env.pipelines.sheet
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

        /// O campo que está com o teclado, pelo lugar dele na janela: é a resposta da janela, e não a da tela.
        func holder() -> String? {
            guard let text = window.firstResponder as? NSText, let owner = text.delegate as? NSView ?? text as NSView?, let height = window.contentView?.bounds.height else { return nil }
            let at = owner.convert(owner.bounds, to: nil), middle = CGPoint(x: at.midX, y: height - at.midY)
            return fields.first { env.elements.frame(of: .overlayPipelineSignInField($0))?.contains(middle) == true }
        }
        /// O que cada campo tem, na ordem deles.
        func typed() -> [String] { fields.map { sheet.typed[$0] ?? "" } }
        func press(_ text: String, _ code: UInt16 = 0) throws { window.sendEvent(try key(text, code, in: window)) }

        try await wait("the first field has the keyboard") { holder() == "user" }
        try press("a")
        try await wait("typed in the first") { typed() == ["a", "", ""] }
        try press("b")
        try await wait("without Tab the next letter stays there") { typed() == ["ab", "", ""] }
        #expect(holder() == "user")
        // Quem chega a um campo cheio o encontra todo escolhido, como em qualquer app: a letra troca o que havia.
        for (letter, place, after) in [("c", "password", ["ab", "c", ""]), ("d", "host", ["ab", "c", "d"]), ("e", "user", ["e", "c", "d"])] {
            try press("\t", 48)
            try await wait("Tab goes to \(place)") { holder() == place }
            #expect(!typed().contains { $0.contains("\t") }, "Tab writes nothing")
            try press(letter)
            try await wait("typed in \(place)") { typed() == after }
        }
        for (letter, place, after) in [("f", "host", ["e", "c", "f"]), ("g", "password", ["e", "g", "f"]), ("h", "user", ["h", "g", "f"])] {
            try press("\u{19}", 48)
            try await wait("Shift-Tab goes back to \(place)") { holder() == place }
            try press(letter)
            try await wait("typed in \(place)") { typed() == after }
        }
    }

    /// Uma recusa se lê e sai sozinha, como os outros avisos do app. Só o que ainda pede algo à pessoa espera por ela.
    @Test func whatPipelinesSaysLeavesByItself() async throws {
        let (env, controller, home) = try await open()
        defer { controller.window?.close(); try? FileManager.default.removeItem(at: home) }
        let scheduler = ManualScheduler()
        env.toasts.sleep = scheduler.sleep
        env.pipelines.act = { _, _, _ in throw PipelineProblem(.refused(status: 409), text: "A run is going. Wait for it, or stop it.") }
        let run = PipelineCommand(DocAction(id: "run", label: "Run now", args: [:]), on: .pipeline("hotel-prices"))
        await env.registry.performFromUI(.pipelinesDo, run.argument, named: "Run now")
        env.pipelines.warn("The sign-in ended.")
        #expect(env.toasts.items.map(\.kind) == [.error, .error])
        #expect(env.toasts.items.first?.detail == "A run is going. Wait for it, or stop it.")
        await scheduler.waitForSleepers(2)
        await scheduler.advance(by: 4)
        #expect(env.toasts.items.count == 2, "time to read a sentence")
        await scheduler.advance(by: 6)
        #expect(env.toasts.items.isEmpty)

        // O resto do app fica como era.
        env.registry.onUIFailure?(.pageLibrary, nil, "No")
        let waiting = env.toasts.show(kind: .error, title: "It stopped", action: ToastAction(.pipelinesOpenLog, title: "Open the log"), duration: .some(nil))
        await scheduler.waitForSleepers()
        await scheduler.advance(by: 30)
        #expect(env.toasts.items.count == 2)
        await scheduler.advance(by: 40)
        #expect(env.toasts.items.map(\.id) == [waiting])
    }

    /// A pergunta do macOS vem quando a pessoa liga ou aprova um pipeline, e em mais nenhuma hora.
    @Test func theFirstApprovalAsksToNotify() async throws {
        let (env, controller, home) = try await open()
        defer { controller.window?.close(); try? FileManager.default.removeItem(at: home) }
        let notifier = try #require(env.fakeNotifier), pipelines = env.pipelines
        final class Service { var refuses = true }
        let service = Service()
        pipelines.act = { _, _, _ in
            if service.refuses { throw PipelineProblem(.refused(status: 409), text: "The plan changed.") }
            return try JSONDecoder().decode(ActionReply.self, from: Data("{}".utf8))
        }
        func press(_ id: String, _ style: DocAction.Style = .primary) async {
            await env.registry.performFromUI(.pipelinesDo, PipelineCommand(DocAction(id: id, label: "Go", style: style, args: [:]), on: .pipeline("hotel-prices")).argument)
            await VisualBatchTests.settle(100)
        }
        pipelines.hear(.document(.home, .home(try PipelineExample.read("home"))), isHome: true)
        pipelines.open("hotel-prices")
        await press("plan.approve")
        #expect(notifier.requestCount == 0, "nothing was approved")
        service.refuses = false
        for id in ["run", "plan.make", "pause", "plan.discard"] { await press(id) }
        await press("plan.approve", .danger)
        #expect(notifier.requestCount == 0, "seeing, running and deleting ask nothing")
        await press("plan.approve")
        #expect(notifier.requestCount == 1)
        #expect(env.settings.notificationAuthorization == .authorized, "Settings knows the answer")
        await press("fix.approve")
        #expect(notifier.requestCount == 1, "once")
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

    /// A caixa inteira responde ao clique, de canto a canto, e não só onde há letra.
    @Test func everyCornerOfABoxAnswersAClick() async throws {
        let (env, controller, home) = try await open()
        let window = try #require(controller.window)
        defer { window.close(); try? FileManager.default.removeItem(at: home) }
        let doc = try PipelineExample.pipeline("hotel-prices.review")
        env.pipelines.open("hotel-prices")
        env.pipelines.hear(.document(.pipeline("hotel-prices", view: doc.view), .pipeline(doc)), isHome: false)
        let page = env.pipelines.page("hotel-prices"), height = window.contentView?.bounds.height ?? 0
        await VisualBatchTests.settle(300)
        OffscreenAppKit.makeKeyBehind(window)
        for node in doc.canvas.nodes where node.action == nil && node.shape != .service {
            let frame = try #require(env.elements.frame(of: .pipelinesNode(node.id))).insetBy(dx: 2, dy: 2)
            for at in [CGPoint(x: frame.minX, y: frame.minY), CGPoint(x: frame.midX, y: frame.midY), CGPoint(x: frame.maxX, y: frame.maxY)] {
                page.clearSelection()
                for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
                    window.sendEvent(try #require(NSEvent.mouseEvent(
                        with: type, location: CGPoint(x: at.x, y: height - at.y), modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
                        windowNumber: window.windowNumber, context: nil, eventNumber: 0, clickCount: 1, pressure: type == .leftMouseUp ? 0 : 1)))
                    await VisualBatchTests.settle(20)
                }
                try await wait("\(node.id) at \(at)") { page.selection?.node == node.id }
            }
        }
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
