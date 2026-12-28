import RackyCore
import AppKit
import SwiftUI
import Testing

@testable import RackyUI

/// O que o VoiceOver lê em cada tela de Pipelines, perguntado às próprias telas: ele nunca é ligado neste Mac.
@MainActor
@Suite(.serialized, .offscreenAppKit, .timeLimit(.minutes(3)))
struct PipelineAccessibilityTests {
    struct Spoken {
        var role: String
        var label: String
        var value: String
        var isSelected: Bool
        /// Do mais de fora para o de dentro.
        var parents: [String]
        /// O que a pessoa aperta ou preenche.
        var isControl: Bool { !["AXGroup", "AXOpaqueProviderGroup", "AXScrollArea", "AXStaticText", "AXHeading", "AXProgressIndicator", "AXBusyIndicator", "AXImage"].contains(role) }
    }

    private static func text(_ element: NSObject, _ key: String) -> String {
        guard element.responds(to: NSSelectorFromString(key)), let value = element.perform(NSSelectorFromString(key))?.takeUnretainedValue() else { return "" }
        return (value as? String) ?? (value as? NSAttributedString)?.string ?? "\(value)"
    }

    /// Na ordem em que se anda por elas. As barras de rolagem são do sistema.
    static func read(_ element: Any, parents: [String] = []) -> [Spoken] {
        guard let element = element as? NSObject else { return [] }
        let role = text(element, "accessibilityRole")
        guard role != "AXScrollBar" else { return [] }
        let label = text(element, "accessibilityLabel"), title = text(element, "accessibilityTitle")
        let me = Spoken(
            role: role, label: label.isEmpty ? title : label, value: text(element, "accessibilityValue"),
            isSelected: element.responds(to: #selector(NSAccessibilityElement.isAccessibilitySelected)) && element.value(forKey: "accessibilitySelected") as? Bool == true,
            parents: parents)
        let children = element.perform(#selector(NSAccessibilityElement.accessibilityChildren))?.takeUnretainedValue() as? [Any] ?? []
        return [me] + children.flatMap { read($0, parents: parents + [me.label]) }
    }

    /// O SwiftUI só monta a árvore quando alguém pergunta por ela. Aqui quem pergunta é este processo, e só a ele mesmo.
    private static func listen(_ isOn: Bool) {
        NSApp.perform(NSSelectorFromString("accessibilitySetValue:forAttribute:"), with: isOn as NSNumber, with: "AXEnhancedUserInterface")
    }

    private func spoken(_ view: some View) async throws -> [Spoken] {
        Self.listen(true)
        defer { Self.listen(false) }
        let (window, host) = PipelineScreen.host(view, size: PipelineCaptureTests.approved)
        defer { window.close() }
        try await Task.sleep(for: .milliseconds(200))
        PipelineScreen.settle(host)
        let all = Self.read(host)
        #expect(all.count > 3, "the tree is there")
        return all
    }

    /// Tudo tem um papel, e tudo que se aperta ou se preenche tem nome.
    private func check(_ all: [Spoken], _ screen: String) {
        for one in all {
            #expect(!one.role.isEmpty && one.role != "AXUnknown", "\(screen): \(one.label) has no role")
            if one.isControl { #expect(!one.label.isEmpty, "\(screen): a nameless \(one.role) in \(one.parents)") }
            if one.role == "AXStaticText" || one.role == "AXHeading" { #expect(!(one.label + one.value).isEmpty, "\(screen): an empty text in \(one.parents)") }
        }
    }

    @Test(arguments: PipelineCaptureTests.whole)
    func aPageIsReadFromTheTop(_ example: [String]) async throws {
        let screen = try PipelineScreen(), page = try screen.open(example[1])
        try screen.show(panel: example[2], on: page)
        try screen.show(agent: example[3], on: page)
        let all = try await spoken(screen.view(page)), doc = try PipelineExample.pipeline(example[1]), panel: PanelDoc = try PipelineExample.read(example[2])
        check(all, example[0])

        // Cabeçalho, desenho, painel e agente, um depois do outro.
        let marks = [doc.name, "View", "Drawing", panel.title, "Agent"].enumerated().map { index, name in
            all.firstIndex { $0.label == name && $0.parents.count == 1 && $0.role == (index == 0 ? "AXButton" : "AXGroup") } ?? -1
        }
        #expect(!marks.contains(-1) && marks == marks.sorted(), "\(marks)")

        // Cada caixa é um botão com o nome dela; os fios são só desenho.
        let drawing = all.filter { $0.parents.last == "Drawing" }
        #expect(drawing.filter { $0.role == "AXButton" }.map(\.label).sorted() == doc.canvas.nodes.map(\.name).sorted())
        #expect(drawing.filter { $0.role != "AXButton" }.allSatisfy { $0.role == "AXStaticText" }, "names of rows, and nothing else")
        #expect(drawing.filter(\.isSelected).map(\.label) == doc.canvas.nodes.filter { $0.id == page.selection?.node }.map(\.name))
        for lane in doc.canvas.lanes {
            for node in doc.canvas.nodes where lane.y <= node.frame.midY && node.frame.midY < lane.y + lane.height {
                #expect(drawing.first { $0.label == node.name && $0.role == "AXButton" }?.value.contains(lane.title) == true, "\(node.name) says where it runs")
            }
        }
        let tabs = all.filter { one in one.parents.last == panel.title && one.role == "AXButton" && panel.tabs.contains { $0.label == one.label } }
        #expect(tabs.map(\.label) == panel.tabs.map(\.label))
        #expect(tabs.filter(\.isSelected).map(\.label) == panel.tabs.filter { $0.id == panel.tab }.map(\.label))
    }

    @Test(arguments: PipelineExample.panels)
    func everythingInAPanelHasANameAndARole(_ example: String) async throws {
        let screen = try PipelineScreen(), page = try screen.open(try PipelinePanelScreenTests.drawing(example))
        try screen.show(panel: example, on: page)
        let all = try await spoken(screen.dressed(PipelinePanelArea(controller: screen.controller, page: page, isLow: false)))
        check(all, example)
        // O pedido inteiro, e só depois em que ele virou.
        if let columns = all.firstIndex(where: { $0.value == "Field, Column, Value" }) {
            #expect(try #require(all.firstIndex { $0.role == "AXTextArea" }) < columns)
        }
    }

    @Test(arguments: PipelineExample.agents)
    func everythingInTheAgentColumnHasANameAndARole(_ example: String) async throws {
        let screen = try PipelineScreen(), page = try screen.open(try PipelinePanelScreenTests.drawing(example))
        try screen.show(agent: example, on: page)
        check(try await spoken(screen.dressed(PipelineAgentArea(controller: screen.controller, page: page))), example)
    }

    @Test func connectionsAndTheListHaveNamesAndRoles() async throws {
        for name in PipelineExample.names where name == "connections" || name.hasPrefix("connections.") {
            let screen = try PipelineScreen()
            screen.controller.visit(.connections)
            screen.controller.hear(.document(.connections, .connections(try PipelineExample.read(name))), isHome: false)
            let all = try await spoken(screen.dressed(PipelineConnectionsPageView(controller: screen.controller)))
            check(all, name)
            #expect(all.first { $0.role == "AXHeading" }?.label == "Connections")
            #expect(all.contains { $0.role == "AXHeading" && $0.label == "Found in your AWS account" }, "one sentence")
        }
        for name in PipelineExample.homes {
            let screen = try PipelineScreen(), home: HomeDoc = try PipelineExample.read(name)
            screen.controller.visit(.all)
            screen.controller.hear(.document(.home, .home(home)), isHome: true)
            let all = try await spoken(screen.dressed(PipelinesHomeView(controller: screen.controller)))
            check(all, name)
            for pipeline in home.pipelines {
                let row = try #require(all.first { $0.role == "AXButton" && $0.label.hasPrefix(pipeline.name + ",") })
                #expect((row.value == "Needs You") == (pipeline.dot != nil), "\(pipeline.name): a dot is only a colour")
            }
        }
    }

    @Test(arguments: ["new", "add", "add.step", "connector"] + PipelineExample.signIns)
    func everythingInASheetHasANameAndARole(_ name: String) async throws {
        let screen = try PipelineScreen(), sheet = screen.controller.sheet
        screen.controller.hear(.document(.home, .home(try PipelineExample.read("home"))), isHome: true)
        switch name {
        case "new": sheet.open(.new); sheet.newDoc = try PipelineExample.read(name)
        case "add", "add.step": sheet.open(.add(pipeline: "hotel-prices", kind: name == "add" ? "source" : "step", after: nil)); sheet.addDoc = try PipelineExample.read(name)
        case "connector": sheet.open(.connector)
        default: sheet.open(.signIn("s1")); sheet.show(try PipelineExample.read(name))
        }
        let all = try await spoken(screen.dressed(PipelineSheetView(controller: screen.controller)))
        check(all, name)
        #expect(all.first { $0.isControl || $0.role == "AXHeading" }?.role == "AXHeading", "the title first")
        #expect(all.contains { $0.role == "AXButton" && $0.label == "Close" })
        #expect(all.filter(\.isControl).count > 1, "more than the way out")
    }
}
