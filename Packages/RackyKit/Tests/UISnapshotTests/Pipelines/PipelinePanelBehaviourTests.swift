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
