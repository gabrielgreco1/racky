import RackyCore
@testable import RackyDesignSystem
import RackyProtocol
import AppKit
import SwiftUI
import Testing

@testable import RackyUI

/// O que cada clique, tecla e documento faz nas telas de Pipelines, sem serviço de verdade.
@MainActor
@Suite(.serialized, .offscreenAppKit)
struct PipelineBehaviourTests {
    /// O que o serviço recebeu, e o que ele responde.
    private final class Service {
        var asked: [(id: String, args: [String: DocValue], target: PipelineClient.Target)] = []
        var answer: Result<String, PipelineProblem> = .success("{}")
    }

    private func screen(_ example: String) throws -> (PipelineScreen, PipelinePage, Service) {
        let screen = try PipelineScreen(), page = try screen.open(example), service = Service()
        screen.controller.act = { id, args, target in
            service.asked.append((id, args, target))
            return try JSONDecoder().decode(ActionReply.self, from: Data(try service.answer.get().utf8))
        }
        return (screen, page, service)
    }

    private func command(_ json: String, _ target: PipelineCommand.Target) throws -> ActionArgument {
        PipelineCommand(try JSONDecoder().decode(DocAction.self, from: Data(json.utf8)), on: target).argument
    }

    // MARK: Botões

    @Test func aButtonSendsItsActionOnceAndOpensWhatTheServiceSays() async throws {
        let (screen, _, service) = try screen("hotel-prices.review")
        var said: [String] = []
        screen.controller.say = { said.append($0) }
        service.answer = .success(#"{"say": "Run 214 started", "open": "pipeline/orders-sync/steps"}"#)
        _ = try await screen.registry.perform(.pipelinesDo, try command(#"{"id": "run", "label": "Run now", "args": {"test": true}}"#, .pipeline("hotel-prices")))
        #expect(service.asked.map(\.id) == ["run"])
        #expect(service.asked.first?.args == ["test": .flag(true)])
        #expect(service.asked.first?.target == .pipeline("hotel-prices"))
        #expect(said == ["Run 214 started"])
        #expect(screen.shown == [.pipeline("orders-sync")])
        #expect(screen.controller.busy.isEmpty)
    }

    @Test func answerOpensTheConversationOfTheAgent() async throws {
        let (screen, _, service) = try screen("hotel-prices.review")
        var opened: [String] = []
        screen.controller.showSession = { opened.append($0) }
        _ = try await screen.registry.perform(.pipelinesDo, try command(#"{"id": "ui.open", "label": "Answer", "args": {"topic": "chat/s-1"}}"#, .pipeline("hotel-prices")))
        #expect(opened == ["s-1"] && service.asked.isEmpty)
    }

    @Test func aRefusalIsTheSentenceOfTheService() async throws {
        let (screen, _, service) = try screen("hotel-prices.review")
        service.answer = .failure(PipelineProblem(.refused(status: 409), text: "A run is going. Wait for it, or stop it."))
        await #expect(throws: ActionError.failed(.pipelinesDo, message: "A run is going. Wait for it, or stop it.")) {
            _ = try await screen.registry.perform(.pipelinesDo, try command(#"{"id": "run", "label": "Run now"}"#, .pipeline("hotel-prices")))
        }
        #expect(screen.controller.busy.isEmpty)
    }

    @Test func anActionThatAsksWaitsForTheYes() async throws {
        let (screen, _, service) = try screen("hotel-prices.review")
        var shown: [ConfirmationModel] = [], closed = 0
        screen.controller.presentAsk = { shown.append($0); return true }
        screen.controller.closeAsk = { closed += 1 }
        let delete = try command(
            #"{"id": "delete", "label": "Delete", "style": "danger", "ask": "Delete hotel-prices? Its 9 things in AWS are deleted too."}"#, .pipeline("hotel-prices"))
        _ = try await screen.registry.perform(.pipelinesDo, delete)
        #expect(service.asked.isEmpty)
        #expect(shown.first?.title == "Delete hotel-prices?")
        #expect(shown.first?.message == "Its 9 things in AWS are deleted too.")
        #expect(shown.first?.destructive == true)
        _ = try await screen.registry.perform(.pipelinesCancel, .press)
        _ = try await screen.registry.perform(.pipelinesConfirm, .press)
        #expect(service.asked.isEmpty, "um não é um não, mesmo com um sim depois")
        _ = try await screen.registry.perform(.pipelinesDo, delete)
        _ = try await screen.registry.perform(.pipelinesConfirm, .press)
        _ = try await screen.registry.perform(.pipelinesConfirm, .press)
        #expect(service.asked.map(\.id) == ["delete"])
        #expect(closed == 2)
    }

    @Test func aTestingAgentCannotApprove() async throws {
        let (screen, _, service) = try screen("hotel-prices.where")
        screen.controller.refusesApprovals = true
        for id in ["plan.approve", "fix.approve", "auto_fix", "session.trust"] {
            await #expect(throws: ActionError.self) {
                _ = try await screen.registry.perform(.pipelinesDo, try command(#"{"id": "\#(id)", "label": "Approve"}"#, .pipeline("hotel-prices")))
            }
        }
        #expect(service.asked.isEmpty)
    }

    @Test func anOffButtonSaysWhy() async throws {
        let (screen, _, service) = try screen("hotel-prices.review")
        await #expect(throws: ActionError.failed(.pipelinesDo, message: "Run 213 stopped before it read everything.")) {
            _ = try await screen.registry.perform(
                .pipelinesDo, try command(#"{"id": "replay", "label": "Replay", "off": "Run 213 stopped before it read everything."}"#, .pipeline("hotel-prices")))
        }
        #expect(service.asked.isEmpty)
    }

    // MARK: Vistas e seleção

    @Test func theSelectionFollowsThePersonFromOneViewToTheOther() async throws {
        let (screen, page, _) = try screen("hotel-prices.review")
        _ = try await screen.registry.perform(.pipelinesSelect, .select("hotel-prices|exchange-rates|config"))
        #expect(page.selection == PipelinePage.Selection(node: "exchange-rates", tab: "config", run: nil))
        #expect(page.canvas?.box("exchange-rates")?.isSelected == true)
        #expect(page.canvas?.box("hotels")?.isSelected == false)
        _ = try await screen.registry.perform(.pipelinesView, .select("hotel-prices|where"))
        #expect(page.view == "where")
        #expect(page.canvas == nil, "a outra vista ainda não chegou")
        page.show(try PipelineExample.pipeline("hotel-prices.where"))
        #expect(page.canvas?.selected == "exchange-rates")
        _ = try await screen.registry.perform(.pipelinesView, .select("hotel-prices|steps"))
        #expect(page.canvas != nil, "voltar mostra o último desenho na hora")
        #expect(screen.controller.escape())
        #expect(page.selection == nil)
        #expect(!screen.controller.escape(), "sem nada para fechar, a página é que fecha")
    }

    /// Cada caixa abre na aba dela, e quem volta encontra a que deixou: a aba de uma caixa não vai junto para a outra.
    @Test func everyBoxKeepsItsOwnTab() async throws {
        let (screen, page, _) = try screen("hotel-prices.review")
        func choose(_ node: String, _ tab: String? = nil) async throws -> String? {
            _ = try await screen.registry.perform(.pipelinesSelect, .select(["hotel-prices", node, tab].compactMap(\.self).joined(separator: "|")))
            return page.selection?.tab
        }
        #expect(try await choose("clean-prices", "code") == "code")
        #expect(try await choose("exchange-rates") == "data", "its own first tab, not the one of the box before")
        #expect(try await choose("exchange-rates", "logs") == "logs")
        #expect(try await choose("clean-prices") == "code", "where the person left it")
        #expect(try await choose("exchange-rates") == "logs")

        // Cada vista tem as abas dela.
        _ = try await screen.registry.perform(.pipelinesView, .select("hotel-prices|where"))
        page.show(try PipelineExample.pipeline("hotel-prices.where"))
        #expect(page.panelPlace?.tab == "plan")
        #expect(try await choose("clean-prices", "terminal") == "terminal")
        #expect(try await choose("hotels") == "plan")
        #expect(try await choose("clean-prices") == "terminal")
        _ = try await screen.registry.perform(.pipelinesView, .select("hotel-prices|steps"))
        #expect(try await choose("clean-prices") == "code")
        #expect(screen.controller.escape())
        #expect(try await choose("exchange-rates") == "logs", "letting go of a box forgets nothing")
    }

    /// Um conserto que chegou é o que a pessoa precisa ver primeiro, mesmo onde ela tinha deixado outra aba.
    @Test func aBoxThatNeedsThePersonOpensOnTheFix() async throws {
        let (_, page, _) = try screen("hotel-prices.review")
        #expect(page.canvas?.box("hotels")?.node.state == .needsYou)
        page.select("hotels", tab: "logs")
        page.select("clean-prices")
        page.select("hotels")
        #expect(page.selection?.tab == "logs", "the person saw the fix and chose another tab")
        var doc = try PipelineExample.pipeline("hotel-prices.review")
        let index = try #require(doc.canvas.nodes.firstIndex { $0.id == "clean-prices" })
        page.select("clean-prices", tab: "code")
        page.select("exchange-rates")
        doc.canvas.nodes[index].state = .needsYou
        page.show(doc)
        page.select("clean-prices")
        #expect(page.selection?.tab == "fix", "the tab was left before the fix came")
    }

    @Test func movingABoxOpensItsOwnPlan() async throws {
        let (screen, page, _) = try screen("hotel-prices.where")
        page.select("hotels", tab: "terminal")
        _ = try await screen.registry.perform(.pipelinesPlace, .set("hotel-prices|clean-prices|job"))
        #expect(page.selection == PipelinePage.Selection(node: "clean-prices", tab: "plan", run: nil))
    }

    @Test func aDocumentTouchesOnlyTheBoxThatChanged() throws {
        let (_, page, _) = try screen("hotel-prices.review")
        let canvas = try #require(page.canvas), before = canvas.boxes
        var doc = try PipelineExample.pipeline("hotel-prices.review")
        let index = try #require(doc.canvas.nodes.firstIndex { $0.id == "clean-prices" })
        doc.canvas.nodes[index].title = "Clean the prices"
        var changed: [String] = []
        for box in before { withObservationTracking { _ = (box.node, box.origin, box.isSelected, box.lit) } onChange: { MainActor.assumeIsolated { changed.append(box.id) } } }
        page.show(doc)
        #expect(changed == ["clean-prices"])
        #expect(zip(before, canvas.boxes).allSatisfy { $0 === $1 })
    }

    // MARK: Arrastar e aproximar

    @Test func aBoxDroppedInAnotherPlaceMovesThere() async throws {
        let (screen, page, service) = try screen("hotel-prices.where")
        let canvas = try #require(page.canvas)
        canvas.resize(CGSize(width: 870, height: 464))
        let box = try #require(canvas.box("clean-prices")), home = box.origin
        #expect(box.node.drag)
        canvas.drag(box.id, from: home, by: CGSize(width: 0, height: 98 * canvas.scale))
        #expect(canvas.hand != nil)
        let drop = try #require(canvas.drop())
        #expect(drop == .placed(node: "clean-prices", lane: "job"))
        _ = try await screen.registry.perform(.pipelinesPlace, .set("hotel-prices|clean-prices|job"))
        #expect(service.asked.map(\.id) == ["place.step"])
        #expect(service.asked.first?.args["runs"] == .text("job"))
        #expect(service.asked.first?.args["node"] == .text("clean-prices"))
        #expect(page.selection?.tab == "plan")
    }

    @Test func aRefusedDropGoesBack() async throws {
        let (screen, page, service) = try screen("hotel-prices.where")
        let canvas = try #require(page.canvas)
        canvas.resize(CGSize(width: 870, height: 464))
        let box = try #require(canvas.box("clean-prices")), home = box.origin
        service.answer = .failure(PipelineProblem(.refused(status: 409), text: "Clean prices needs 6 GB."))
        canvas.drag(box.id, from: home, by: CGSize(width: 0, height: 98 * canvas.scale))
        _ = canvas.drop()
        #expect(box.origin != home)
        await #expect(throws: ActionError.self) { _ = try await screen.registry.perform(.pipelinesPlace, .set("hotel-prices|clean-prices|job")) }
        #expect(box.origin == home)
    }

    @Test func thePointUnderTheMouseStaysWhileZooming() throws {
        let (_, page, _) = try screen("acme-everything")
        let canvas = try #require(page.canvas)
        canvas.resize(CGSize(width: 870, height: 480))
        let mouse = CGPoint(x: 600, y: 300)
        func under() -> CGPoint { CGPoint(x: (mouse.x - canvas.origin.x) / canvas.scale, y: (mouse.y - canvas.origin.y) / canvas.scale) }
        canvas.zoom(by: 1.6, around: mouse)
        let point = under()
        canvas.zoom(by: 1.25, around: mouse)
        #expect(abs(under().x - point.x) < 1.5 && abs(under().y - point.y) < 1.5)
        #expect(canvas.isZoomed)
        #expect(canvas.scroll(by: CGSize(width: -40, height: -30)))
        canvas.fitWhole()
        #expect(!canvas.isZoomed)
        #expect(canvas.drawn.width <= 870 && canvas.drawn.height <= 480)
        #expect(!canvas.scroll(by: CGSize(width: -40, height: 0)), "inteiro na área, não rola: o gesto é da página")
    }

    // MARK: Ao vivo

    @Test func aPulseLightsWhatItTouchesAndAHeldScreenIgnoresIt() async throws {
        let (_, page, _) = try screen("customer-360")
        let canvas = try #require(page.canvas), pulse: PulseDoc = try PipelineExample.read("customer-360.pulse")
        page.pulse(pulse)
        #expect(page.last == pulse)
        #expect(canvas.box(pulse.source)?.lit == 1)
        page.toggleHold()
        page.pulse(pulse)
        #expect(canvas.box(pulse.source)?.lit == 1)
        #expect(page.last == nil)
    }

    @Test func aServiceBoxExplainsItselfInWhereItRuns() async throws {
        let (screen, page, _) = try screen("customer-360")
        _ = try await screen.registry.perform(
            .pipelinesDo, try command(#"{"id": "ui.select", "label": "Lambda", "args": {"view": "where", "node": "service:webhooks"}}"#, .pipeline("customer-360")))
        #expect(page.view == "where")
        #expect(page.selection?.node == "service:webhooks")
    }

    @Test func sheetsAndPagesOpenFromTheirActions() async throws {
        let (screen, _, service) = try screen("hotel-prices.review")
        var sheets: [PipelinesController.Sheet] = []
        screen.controller.present = { sheets.append($0) }
        for (json, target) in [
            (#"{"id": "ui.new", "label": "New"}"#, PipelineCommand.Target.none), (#"{"id": "ui.add", "label": "Add", "args": {"kind": "step", "after": "hotels"}}"#, .pipeline("hotel-prices")),
            (#"{"id": "ui.replay_build", "label": "Watch"}"#, .pipeline("hotel-prices")),
        ] { _ = try await screen.registry.perform(.pipelinesDo, try command(json, target)) }
        #expect(sheets == [.new, .add(pipeline: "hotel-prices", kind: "step", after: "hotels"), .replay(pipeline: "hotel-prices")])
        #expect(service.asked.isEmpty)
        screen.controller.open(topic: .signIn("s1"))
        screen.controller.open(topic: .connections)
        #expect(sheets.last == .signIn("s1"))
        #expect(screen.shown.last == .connections)
    }

    // MARK: Logos

    /// Todo logo que um exemplo pede existe no app. Os `@pipeline/conector` vêm do serviço.
    @Test func everyLogoOfTheExamplesIsInTheApp() throws {
        func logos(_ value: Any) -> [String] {
            switch value {
            case let object as [String: Any]: (object["logo"] as? String).map { [$0] } ?? [] + object.values.flatMap(logos)
            case let list as [Any]: list.flatMap(logos)
            default: []
            }
        }
        let asked = Set(try PipelineExample.names.flatMap { logos(try JSONSerialization.jsonObject(with: try PipelineExample.data($0))) }).filter { !$0.hasPrefix("@") }
        #expect(asked.count > 30)
        #expect(asked.filter { DSAppBrand(rawValue: $0) == nil }.sorted() == [])
    }
}
