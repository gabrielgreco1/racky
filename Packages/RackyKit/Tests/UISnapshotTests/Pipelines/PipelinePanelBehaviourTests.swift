import RackyCore
@testable import RackyDesignSystem
import RackyProtocol
import AppKit
import SwiftUI
import Testing

@testable import RackyUI

/// O que o painel, a coluna do agente e as folhas prometem à pessoa, sem serviço de verdade.
@MainActor
@Suite(.serialized, .offscreenAppKit, .timeLimit(.minutes(2)))
struct PipelinePanelBehaviourTests {
    private final class Service {
        var asked: [(id: String, args: [String: DocValue])] = []
        var refuses: PipelineProblem?
    }

    private func screen(_ example: String) throws -> (PipelineScreen, PipelinePage, Service) {
        let screen = try PipelineScreen(), page = try screen.open(example), service = Service()
        screen.controller.act = { id, args, _ in
            service.asked.append((id, args))
            if let refuses = service.refuses { throw refuses }
            return try JSONDecoder().decode(ActionReply.self, from: Data("{}".utf8))
        }
        return (screen, page, service)
    }

    private func wait(_ what: String, _ condition: () -> Bool) async throws {
        for _ in 0..<200 where !condition() { try await Task.sleep(for: .milliseconds(20)) }
        #expect(condition(), "\(what)")
    }

    /// A tela toda numa janela, com a árvore de automação para achar os botões.
    private func host(_ screen: PipelineScreen, _ view: some View, size: CGSize = PipelineCaptureTests.approved) -> (window: NSWindow, elements: UIElementStore) {
        let elements = UIElementStore()
        let dressed = view.environment(\.pipelineLogos, screen.controller.logos).environment(\.actionRegistry, screen.registry).environment(\.elementStore, elements)
            .environment(\.colorScheme, .dark)
        return (PipelineScreen.host(dressed, size: size).0, elements)
    }

    private static func inputs(_ view: NSView?) -> [NSTextField] {
        guard let view else { return [] }
        return ((view as? NSTextField).map { $0.isEditable ? [$0] : [] } ?? []) + view.subviews.flatMap(inputs)
    }

    /// Uma tabela de verdade tem vinte colunas. Espremidas na largura do painel, não se lê nenhuma: ela anda para o lado.
    @Test func aTableWithManyColumnsCanStillBeRead() async throws {
        let (screen, page, _) = try screen("customer-360")
        var doc = try #require(try JSONSerialization.jsonObject(with: PipelineExample.data("hotel-prices.panel.data")) as? [String: Any])
        func show(_ columns: Int) async throws -> CGFloat {
            var body = try #require(doc["body"] as? [String: Any])
            body["columns"] = (0..<columns).map { ["id": "c\($0)", "label": "column \($0)", "align": "left", "mono": false] as [String: Any] }
            body["rows"] = [["key": "k0", "cells": (0..<columns).map { "a value \($0)" }] as [String: Any]]
            doc["body"] = body
            page.select("customers", tab: "data")
            page.panel.heard(
                .init(view: page.view, node: "customers", tab: "data"), try JSONDecoder().decode(PanelDoc.self, from: JSONSerialization.data(withJSONObject: doc)))
            let (window, elements) = host(screen, PipelinePageView(controller: screen.controller, page: page), size: CGSize(width: 820, height: 860))
            defer { window.close() }
            try await wait("the row is on the screen") { (elements.snapshot().find(.pipelinesData("k0"))?.frame?.width ?? 0) > 0 }
            return try #require(elements.snapshot().find(.pipelinesData("k0"))?.frame).width
        }
        let few = try await show(4), many = try await show(20)
        #expect(few < 820, "four columns fit, and nothing moves")
        #expect(many > 20 * PipelinePanelMetrics.dataLeast, "every column has room for its own text")
    }

    // MARK: Cabeçalho e caixas

    /// A janela de 1440 com a lateral de fábrica (280) e a coluna do agente: sobra isto para o cabeçalho.
    @Test(arguments: ["hotel-prices.review", "hotel-prices.where", "customer-360", "customer-360.where", "customer-360.limit", "acme-everything", "acme-everything.where"])
    func theHeaderIsOneRowWithTheDefaultSidebar(_ example: String) throws {
        let (screen, page, _) = try screen(example)
        let (window, elements) = host(screen, PipelinePageView(controller: screen.controller, page: page), size: CGSize(width: 1440 - 280, height: 860))
        defer { window.close() }
        let tree = elements.snapshot()
        #expect(try #require(tree.find(.pipelinesHeader)?.frame).height < PipelineMetrics.headerHeight + 1)
        #expect(page.header?.places?.allSatisfy { tree.find(.pipelinesPlace($0.id))?.frame != nil } ?? true)
    }

    /// Uma cor não se ouve: cada caixa fala o nome, o estado e tudo que está escrito nela.
    @Test(arguments: ["hotel-prices.review", "hotel-prices.running", "hotel-prices.fixing", "hotel-prices.where", "customer-360", "customer-360.where", "orders-sync"])
    func everyBoxSaysItsNameItsStateAndWhatItShows(_ example: String) throws {
        for node in try PipelineExample.pipeline(example).canvas.nodes {
            let value = PipelineSpoken.value(node)
            #expect(!node.name.isEmpty)
            #expect(node.state == .idle || !value.isEmpty, "\(node.id)")
            for text in ([node.text, node.foot?.text] + node.rows.map(\.text)).compactMap(\.self) where !text.isEmpty { #expect(value.contains(text), "\(node.id): \(value)") }
        }
    }

    @Test func whatABoxSaysIsASentenceAPersonWouldFollow() throws {
        func said(_ example: String, _ id: String) throws -> String {
            PipelineSpoken.value(try #require(try PipelineExample.pipeline(example).canvas.nodes.first { $0.id == id }))
        }
        #expect(try said("hotel-prices.review", "hotels")
            == "Needs You, Cloud computer, hotels.example/floripa, Praia Norte R$ 412, Lagoa Inn R$ 298, Casa do Morro R$ 530, GET /api/v2/rates 200, Fix ready for you")
        #expect(try said("hotel-prices.review", "prices-look-right") == "3 checks, Waiting: price above zero, Waiting: no repeated hotel, Waiting: rows within 10%, Waiting")
        #expect(try said("customer-360", "shopify") == "Connected")
    }

    /// "See them" abre a aba de um incidente: ela fica marcada enquanto o documento vem, depois que ele chega e quando o incidente acaba, e as setas saem dela.
    @Test func theTabOfAnIncidentStaysChosen() async throws {
        let (screen, page, _) = try screen("customer-360.holding"), panel = page.panel
        let text = try #require(String(data: try PipelineExample.data("customer-360.panel.held"), encoding: .utf8))
        func held(_ tab: String, on shown: String? = nil) throws -> PanelDoc {
            let one = text.replacingOccurrences(of: "\"tab\": \"held\"", with: "\"tab\": \"\(shown ?? tab)\"").replacingOccurrences(of: "\"held\"", with: "\"\(tab)\"")
            return try JSONDecoder().decode(PanelDoc.self, from: Data(one.utf8))
        }
        page.select("shopify", tab: "arrives")
        panel.heard(try #require(page.panelPlace), try held("held", on: "arrives"))
        screen.controller.open(topic: .panel("customer-360", view: "steps", node: "shopify", tab: "held:i-9"))
        let at = try #require(page.panelPlace)
        #expect(at.tab == "held:i-9")
        let before = try #require(panel.tabs)
        #expect(panel.doc == nil && before.tab == "arrives" && panel.tab(of: before) == "held", "one tab for every incident")
        #expect(panel.tab(of: try held("held:i-9", on: "arrives")) == "held:i-9", "one tab for each")

        let doc = try held("held:i-9")
        panel.heard(at, doc)
        #expect(panel.doc == doc && panel.tab(of: doc) == "held:i-9")
        #expect(page.selection?.tab == "held:i-9")

        let (window, _) = host(screen, PipelinePanelArea(controller: screen.controller, page: page, isLow: false), size: CGSize(width: 870, height: 292))
        defer { window.close() }
        OffscreenAppKit.makeKeyBehind(window)
        screen.controller.focusPanel()
        try await wait("the tabs have the keyboard") { screen.controller.isInPanel }
        window.sendEvent(try #require(NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil,
            characters: "\u{F703}", charactersIgnoringModifiers: "\u{F703}", isARepeat: false, keyCode: 124)))
        try await wait("the next tab") { page.selection?.tab == "arrives" }
    }

    /// O painel é uma parada do Tab: o anel é dele, e nenhuma aba nem botão de dentro diz que também está com o teclado. Um clique não acende anel nenhum.
    @Test(arguments: ["customer-360.panel.needs", "customer-360.panel.settings"]) func onlyThePanelSaysItHasTheKeyboard(_ example: String) async throws {
        let (screen, page, _) = try screen("customer-360"), size = CGSize(width: 870, height: 292)
        try screen.show(panel: example, on: page)
        let (window, _) = host(screen, PipelinePanelArea(controller: screen.controller, page: page, isLow: false), size: size)
        defer { window.close() }
        let view = try #require(window.contentView), whole = view.bounds, inside = whole.insetBy(dx: 4, dy: 12)  // o painel fica no meio da janela
        let before = try Self.blue(view, in: inside)
        OffscreenAppKit.makeKeyBehind(window)
        PipelineScreen.settle(view)
        #expect(try Self.blue(view, in: whole) == before, "the window gives the focus to the first that takes it: nobody asked")
        for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
            window.sendEvent(try #require(NSEvent.mouseEvent(
                with: type, location: NSPoint(x: size.width - 30, y: 30), modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
                context: nil, eventNumber: 1, clickCount: 1, pressure: 1)))
        }
        PipelineScreen.settle(view)
        #expect(!screen.controller.isInPanel, "a click is not the keyboard")
        #expect(try Self.blue(view, in: whole) == before)

        screen.controller.focusPanel()
        try await wait("the panel has the keyboard") { screen.controller.isInPanel }
        PipelineScreen.settle(view)
        #expect(try Self.blue(view, in: whole) > before + 1_000, "the ring of the panel")
        #expect(try Self.blue(view, in: inside) == before, "nothing inside it")
    }

    /// O desenho também é uma parada só: "Fit", que mora em cima dele, não acende junto.
    @Test func fitDoesNotShineWithTheDrawing() async throws {
        let (screen, page, _) = try screen("customer-360"), canvas = try #require(page.canvas)
        let (window, _) = host(screen, PipelineCanvasView(controller: screen.controller, page: page, canvas: canvas), size: CGSize(width: 870, height: 420))
        defer { window.close() }
        let view = try #require(window.contentView)
        canvas.zoom(by: 1.6, around: .zero)
        PipelineScreen.settle(view)
        try #require(canvas.isZoomed)
        let corner = CGRect(x: 0, y: view.bounds.height - 80, width: 80, height: 80), before = try Self.blue(view, in: corner)
        OffscreenAppKit.makeKeyBehind(window)
        screen.controller.focusCanvas()
        PipelineScreen.settle(view, turns: 10)
        #expect(try Self.blue(view, in: corner) == before)
    }

    /// Quantos pontos da cor do anel (`DS.Color.locate`) a parte da tela tem.
    private static func blue(_ view: NSView, in rect: CGRect) throws -> Int {
        let rep = try #require(PipelineScreen.picture(view, scale: 1)), dots = try #require(rep.bitmapData), ring = [0x8A, 0xB4, 0xFF]
        return (Int(rect.minY)..<Int(rect.maxY)).reduce(0) { sum, y in
            sum + (Int(rect.minX)..<Int(rect.maxX)).count { x in (0..<3).allSatisfy { abs(Int(dots[y * rep.bytesPerRow + x * 4 + $0]) - ring[$0]) < 14 } }
        }
    }

    // MARK: Aprovar

    private func other(_ example: String, hash: String) throws -> PanelDoc {
        let text = try #require(String(data: try PipelineExample.data(example), encoding: .utf8)), now = try PipelineExample.read(example, as: PanelDoc.self).body.hash
        return try JSONDecoder().decode(PanelDoc.self, from: Data(text.replacingOccurrences(of: "\"\(try #require(now))\"", with: "\"\(hash)\"").utf8))
    }

    @Test(arguments: ["hotel-prices.panel.fix", "hotel-prices.panel.plan"])
    func whatIsUnderReviewNeverChangesUnderThePerson(_ example: String) async throws {
        let (screen, page, _) = try screen(example.hasSuffix("plan") ? "hotel-prices.where" : "hotel-prices.review")
        try screen.show(panel: example, on: page)
        let first = try #require(page.panel.doc), at = try #require(page.panelPlace), mine = first.body.hash
        let next = try other(example, hash: "outro")
        var shown: [String?] = []
        page.panel.load = { _, query in shown.append(query.shown); return next }
        page.panel.heard(at, next)
        #expect(page.panel.doc == first, "nada muda enquanto o serviço não responde")
        try await wait("a resposta chegou") { page.panel.doc != first }
        #expect(shown == [first.reviewed], "o pedido diz o que está na tela")
        #expect(page.panel.doc?.body.hash == mine)
        #expect(page.panel.doc?.isApprovable == false, "o que está na tela já não vale: não há o que aprovar")
        #expect(page.panel.doc?.newer?.action != nil)
        // Só o clique em "Show it" troca.
        page.panel.renew()
        #expect(page.panel.doc?.body.hash == "outro")
        #expect(page.panel.doc?.isApprovable == true)
    }

    @Test(arguments: ["hotel-prices.panel.fix", "hotel-prices.panel.plan"])
    func theYesCarriesTheHashOnScreenAndHasNoShortcut(_ example: String) async throws {
        let (screen, page, service) = try screen(example.hasSuffix("plan") ? "hotel-prices.where" : "hotel-prices.review")
        try screen.show(panel: example, on: page)
        let hash = try #require(page.panel.doc?.body.hash)
        let (window, elements) = host(screen, PipelinePanelArea(controller: screen.controller, page: page, isLow: false), size: CGSize(width: 870, height: 292))
        defer { window.close() }
        let ids = elements.snapshot().flattened().map(\.id.rawValue).filter { $0.contains("approve") }
        #expect(ids.count == 1, "\(ids)")
        for (text, code) in [("\r", 36), ("\u{3}", 76), (" ", 49)] as [(String, UInt16)] {
            for flags in [NSEvent.ModifierFlags(), .command] {
                guard let event = NSEvent.keyEvent(
                    with: .keyDown, location: .zero, modifierFlags: flags, timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil,
                    characters: text, charactersIgnoringModifiers: text, isARepeat: false, keyCode: code) else { continue }
                _ = window.performKeyEquivalent(with: event)
            }
        }
        try await Task.sleep(for: .milliseconds(60))
        #expect(service.asked.isEmpty)
        let approve = try #require(page.panel.doc?.actions.first { PipelinesController.approvals.contains($0.id) })
        _ = try await screen.registry.perform(.pipelinesDo, PipelineCommand(approve, on: .pipeline("hotel-prices")).argument)
        #expect(service.asked.last?.args["hash"] == .text(hash))
    }

    // MARK: Rascunhos

    @Test func aDraftSurvivesTheSheetThePipelineAndARefusal() async throws {
        let (screen, page, service) = try screen("hotel-prices.review"), controller = screen.controller
        controller.present = controller.show
        controller.drafts.texts[PipelineDrafts.agent("hotel-prices")] = "Alert me"
        try screen.open("customer-360")
        try screen.open("hotel-prices.review")
        #expect(controller.drafts.texts[PipelineDrafts.agent("hotel-prices")] == "Alert me")
        service.refuses = PipelineProblem(.refused(status: 409), text: "Claude is busy.")
        await #expect(throws: ActionError.self) { _ = try await screen.registry.perform(.pipelinesAsk, .select("hotel-prices")) }
        #expect(controller.drafts.texts[PipelineDrafts.agent("hotel-prices")] == "Alert me", "um não devolve o texto")
        service.refuses = nil
        _ = try await screen.registry.perform(.pipelinesAsk, .select("hotel-prices"))
        #expect(service.asked.last?.args["text"] == .text("Alert me"))
        #expect(controller.drafts.texts[PipelineDrafts.agent("hotel-prices")] == nil)
        #expect(page.name == "hotel-prices")

        let doc: NewDoc = try PipelineExample.read("new")
        controller.source.new = { doc }
        controller.present(.new)
        try await wait("a folha chegou") { controller.sheet.newDoc != nil }
        controller.drafts.new.ask = "Every order"
        _ = try await screen.registry.perform(.pipelinesChoose, .select("place|mac"))
        controller.leaveSheet()
        #expect(controller.sheet.kind == nil)
        controller.present(.new)
        #expect(controller.drafts.new.ask == "Every order")
        #expect(controller.drafts.new.place == "mac")
        try await wait("a folha voltou") { controller.sheet.newDoc != nil }
        var made: [NewPipeline] = []
        controller.source.make = { made.append($0); return "orders" }
        _ = try await screen.registry.perform(.pipelinesCreate, .press)
        #expect(made.map(\.ask) == ["Every order"])
        #expect(made.first?.place == "mac")
        #expect(controller.drafts.new == .init())
        #expect(screen.shown.last == .pipeline("orders"))
    }

    /// Criar um pipeline é um clique que abre um agente. O serviço pode pedir a sessão antes ou depois de o nome chegar aqui.
    @Test func theAgentOfANewPipelineCameFromAClick() async throws {
        let (screen, _, _) = try screen("hotel-prices.review"), controller = screen.controller, doc: NewDoc = try PipelineExample.read("new")
        controller.present = controller.show
        controller.source.new = { doc }
        func asks(_ name: String, _ mode: String = "build") throws -> Bool {
            controller.wasClicked(try JSONDecoder().decode(BridgeRequest.SessionStart.self, from: Data(
                #"{"pipeline": "\#(name)", "mode": "\#(mode)", "folder": "/tmp/x", "title": "x", "provider": "claude", "prompt": "x"}"#.utf8)))
        }
        func create(_ make: @escaping (NewPipeline) async throws -> String) async throws {
            controller.present(.new)
            try await wait("a folha chegou") { controller.sheet.newDoc != nil }
            controller.drafts.new.ask = "Every order"
            controller.source.make = make
            _ = try await screen.registry.perform(.pipelinesCreate, .press)
        }
        var early: [Bool] = []
        try await create { _ in
            early = [try asks("hotel-prices", "repair"), try asks("orders")]
            return "orders"
        }
        #expect(early == [false, true], "um conserto que começou sozinho não é o clique")
        #expect(try !asks("orders"), "uma vez por clique")

        try await create { _ in "bookings" }
        #expect(try !asks("hotel-prices") && asks("bookings"))

        try await create { _ in "stock" }
        controller.showPage(.connections)
        #expect(try !asks("stock"), "quem já foi para outro lugar fica lá")

        await #expect(throws: ActionError.self) { try await create { _ in throw PipelineProblem(.refused(status: 409), text: "There is already a pipeline with this name.") } }
        controller.showPage(.pipelines)
        #expect(try !asks("prices"), "nada foi criado")
    }

    @Test func aSettingWaitsForSaveAndOnlyWhatChangedGoes() async throws {
        let (screen, page, service) = try screen("customer-360"), drafts = screen.controller.drafts
        try screen.show(panel: "customer-360.panel.settings", on: page)
        let doc = try #require(page.panel.doc)
        guard case .settings(let groups) = doc.body else { return #expect(Bool(false), "não são ajustes") }
        #expect(drafts.changes(groups, of: doc.node, in: page.name).isEmpty)
        let field = try #require(groups.flatMap(\.fields).first { if case .flag = $0.value { true } else { false } })
        guard case .flag(let was) = field.value else { return }
        _ = try await screen.registry.perform(.pipelinesSetting, .set("\(page.name)|\(doc.node)|\(field.id)|\(!was)"))
        #expect(drafts.changes(groups, of: doc.node, in: page.name) == [field.id: .flag(!was)])
        #expect(service.asked.isEmpty)
        try screen.open("hotel-prices.review")
        #expect(drafts.changes(groups, of: doc.node, in: page.name).count == 1)
    }

    // MARK: Segredos

    @Test func aTypedSecretGoesToTheServiceAndNowhereElse() async throws {
        let (screen, _, _) = try screen("customer-360"), controller = screen.controller, secret = "rk_test_7Qz"
        var sent: [[String: DocValue]] = []
        controller.source.step = { _, _, values in
            sent.append(values ?? [:])
            throw PipelineProblem(.refused(status: 400), text: "Stripe said no.")
        }
        controller.show(.signIn("s1"))
        controller.hear(.document(.signIn("s1"), .signIn(try PipelineExample.read("sign-in.key"))), isHome: false)
        let field = try #require(controller.sheet.signIn?.fields.first)
        #expect(field.secret)
        let (window, elements) = host(screen, PipelineSheetView(controller: controller), size: CGSize(width: 520, height: 420))
        defer { window.close() }
        OffscreenAppKit.makeKeyBehind(window)
        let input = try #require(Self.inputs(window.contentView).first)
        #expect(input is NSSecureTextField)
        try await wait("o campo já nasce com o foco") { input.currentEditor() != nil }
        let editor = try #require(input.currentEditor() as? NSTextView)
        editor.insertText(secret, replacementRange: NSRange(location: NSNotFound, length: 0))
        PipelineScreen.settle(try #require(window.contentView))
        #expect(controller.sheet.typed[field.id] == secret)
        #expect(!editor.allowsUndo)
        #expect(editor.undoManager?.canUndo != true && window.undoManager?.canUndo != true, "nada para desfazer")
        #expect(!String(describing: elements.snapshot()).contains(secret))
        let overlay = try #require(OverlaySpec.pipelineSheet(controller))
        #expect(!overlay.dismissOnScrim(), "um clique fora não joga fora o que foi digitado")

        let next = try #require(controller.sheet.signIn?.actions.first { $0.id == "sign_in.next" }), command = PipelineCommand(next, on: .signIn("s1")).argument
        #expect(!String(describing: command).contains(secret))
        await #expect(throws: ActionError.failed(.pipelinesDo, message: "Stripe said no.")) { _ = try await screen.registry.perform(.pipelinesDo, command) }
        #expect(sent == [[field.id: .text(secret)]])
        #expect(controller.sheet.typed[field.id] == nil, "mandado, o segredo sai da memória")
        #expect(!String(describing: controller.drafts.texts).contains(secret))
        PipelineScreen.settle(try #require(window.contentView))
        #expect(Self.inputs(window.contentView).allSatisfy { !$0.stringValue.contains(secret) })
    }

    @Test func leavingASignInCancelsItOnceAndForgetsWhatWasTyped() async throws {
        let (screen, _, _) = try screen("customer-360"), controller = screen.controller
        var steps: [String] = [], closed = 0
        controller.source.step = { _, action, _ in steps.append(action.id); return try JSONDecoder().decode(ActionReply.self, from: Data("{}".utf8)) }
        controller.closeSheet = { closed += 1 }
        controller.show(.signIn("s1"))
        controller.hear(.document(.signIn("s1"), .signIn(try PipelineExample.read("sign-in.key"))), isHome: false)
        controller.sheet.typed["key"] = "x"
        let cancel = try #require(controller.sheet.signIn?.actions.first { $0.id == "sign_in.cancel" })
        _ = try await screen.registry.perform(.pipelinesDo, PipelineCommand(cancel, on: .signIn("s1")).argument)
        #expect(steps == ["sign_in.cancel"])
        #expect(closed == 1)
        #expect(controller.sheet.kind == nil && controller.sheet.typed.isEmpty)
    }

    // MARK: Ver sendo construído, e o texto de fora

    @Test func theReplayIsDrawnOverTheCanvasAndEscapeLeavesIt() async throws {
        let (screen, page, _) = try screen("customer-360"), controller = screen.controller, build: BuildDoc = try PipelineExample.read("customer-360.build")
        controller.source.build = { _ in build }
        controller.present = controller.show
        controller.present(.replay(pipeline: "customer-360"))
        try await wait("começou") { page.replay != nil }
        try await wait("o desenho mostra o passado") { page.canvas?.boxes.contains { $0.past != nil } == true }
        #expect(controller.escape())
        #expect(page.replay == nil)
        #expect(page.canvas?.boxes.allSatisfy { $0.past == nil } == true)
    }

    @Test func textFromOutsideIsOnlyText() throws {
        let screen = try PipelineScreen(), hostile = "**bold** [x](https://evil.example) <script>1</script> %@ \u{202E}abc"
        let text = PipelineWrap(hostile, .body).frame(width: 600)
        let (window, _) = PipelineScreen.host(screen.dressed(text), size: CGSize(width: 600, height: 40))
        defer { window.close() }
        #expect(String(describing: PipelineWrap(hostile, .body).body).contains("https://evil.example"), "sem Markdown: o endereço continua escrito")
    }

    // MARK: Janela pequena

    @Test func aLowWindowOpensThePanelFromItsTabsAndEscapeClosesIt() async throws {
        let (screen, page, _) = try screen("hotel-prices.review")
        try screen.show(panel: "hotel-prices.panel.fix", on: page)
        let (window, _) = host(screen, PipelinePageView(controller: screen.controller, page: page), size: CGSize(width: 760, height: 480))
        defer { window.close() }
        #expect(page.isPanelOpen == false)
        _ = try await screen.registry.perform(.pipelinesSelect, .select("hotel-prices|hotels|fix"))
        #expect(page.isPanelOpen)
        #expect(screen.controller.escape())
        #expect(!page.isPanelOpen)
    }
}
