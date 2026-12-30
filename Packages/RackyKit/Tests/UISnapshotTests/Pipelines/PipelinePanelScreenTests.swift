import RackyCore
import RackyDesignSystem
import RackyProtocol
import AppKit
import SnapshotTesting
import SwiftUI
import Testing

@testable import RackyUI

/// Uma imagem de cada documento de exemplo do painel, do agente, das folhas e de Connections.
@MainActor
@Suite(.serialized, .offscreenAppKit)
struct PipelinePanelScreenTests {
    init() { DSFonts.registerIfNeeded() }

    /// O desenho do pipeline deste exemplo, na vista em que o painel dele existe.
    static func drawing(_ example: String) throws -> String {
        let name = String(example.prefix { $0 != "." })
        if name == "hotel-prices", example.contains(".plan") || example.contains(".terminal") { return "hotel-prices.where" }
        if name == "hotel-prices" { return "hotel-prices.review" }
        return name == "orders-sync" ? "orders-sync.where" : name
    }

    @Test(arguments: PipelineExample.panels)
    func panel(_ example: String) async throws {
        let screen = try PipelineScreen(), page = try screen.open(Self.drawing(example))
        try screen.show(panel: example, on: page)
        #expect(page.panel.doc != nil)
        let area = PipelinePanelArea(controller: screen.controller, page: page, isLow: false).environment(\.pipelineLogos, screen.controller.logos)
        try await PipelineScreenTests.picture(screen.dressed(area), example, size: CGSize(width: 870, height: example.hasSuffix(".held") ? 316 : page.isLive ? 275 : 292), testName: "panel")
    }

    @Test(arguments: PipelineExample.agents)
    func agent(_ example: String) async throws {
        let screen = try PipelineScreen(), page = try screen.open(Self.drawing(example))
        try screen.show(agent: example, on: page)
        let area = PipelineAgentArea(controller: screen.controller, page: page).environment(\.pipelineLogos, screen.controller.logos)
        try await PipelineScreenTests.picture(screen.dressed(area), example, size: CGSize(width: 340, height: 856), testName: "agent")
    }

    @Test(arguments: ["connections", "connections.databases"])
    func connections(_ example: String) async throws {
        let screen = try PipelineScreen()
        screen.controller.visit(.connections)
        screen.controller.hear(.document(.connections, .connections(try PipelineExample.read(example))), isHome: false)
        try await PipelineScreenTests.picture(
            screen.dressed(PipelineConnectionsPageView(controller: screen.controller)), example, size: CGSize(width: 1211, height: 1000), testName: "connections")
    }

    /// Uma folha no cartão dela, sobre o cinza do app.
    private func sheet(_ screen: PipelineScreen, _ kind: PipelineSheetModel.Kind, _ name: String, fill: (PipelineSheetModel) throws -> Void) async throws {
        screen.controller.sheet.open(kind)
        try fill(screen.controller.sheet)
        let spec = try #require(OverlaySpec.pipelineSheet(screen.controller))
        let card = spec.content().frame(width: spec.width).fixedSize(horizontal: false, vertical: true)
            .background(RoundedRectangle(cornerRadius: spec.cornerRadius).fill(DS.Color.overlaySolid)).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            .background(DS.Color.canvas)
        try await PipelineScreenTests.picture(screen.dressed(card), name, size: CGSize(width: spec.width, height: name == "new" ? 780 : name.hasPrefix("add") ? 640 : 520), testName: "sheet")
    }

    @Test(arguments: PipelineExample.signIns)
    func signIn(_ example: String) async throws {
        try await sheet(try PipelineScreen(), .signIn("si-1"), example) { $0.show(try PipelineExample.read(example)) }
    }

    @Test func sheets() async throws {
        let screen = try PipelineScreen()
        screen.controller.hear(.document(.home, .home(try PipelineExample.read("home"))), isHome: true)
        try await sheet(screen, .new, "new") { $0.newDoc = try PipelineExample.read("new") }
        try await sheet(screen, .add(pipeline: "customer-360", kind: "source", after: nil), "add") { $0.addDoc = try PipelineExample.read("add") }
        try await sheet(screen, .add(pipeline: "hotel-prices", kind: "step", after: nil), "add-step") { $0.addDoc = try PipelineExample.read("add.step") }
        try await sheet(screen, .connector, "connector") { _ in }
    }
}
