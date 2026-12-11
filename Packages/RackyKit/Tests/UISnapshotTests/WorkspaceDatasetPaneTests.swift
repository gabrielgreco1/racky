import RackyProtocol
import RackyStore
import AppKit
import Foundation
import Testing

@testable import RackyUI

/// Dataset como tab da sessão e como pane ao lado do agente: abrir, dividir, arrastar, virar tab própria, fechar e persistir.
extension WorkspaceModelTests {
    @Test func aDatasetOpensAsItsOwnTabAndReusesIt() async throws {
        let rig = try await make(tabs: 1)
        defer { Task { await cleanup(rig) } }
        rig.model.contentSize = CGSize(width: 1400, height: 800)
        rig.model.datasetTitle = { $0 == "DS1" ? "books" : nil }
        let agentTab = try #require(rig.model.activeTabID)
        let pane = try #require(rig.model.openDataset("DS1"))
        #expect(rig.model.tabs.count == 2 && rig.model.activeTab?.layout.datasetIDs == ["DS1"])
        #expect(rig.model.activeTab.map { rig.model.displayTitle(of: $0) } == "books", "the tab is named after the dataset")
        rig.model.selectTab(agentTab)
        #expect(rig.model.openDataset("DS1") == pane && rig.model.tabs.count == 2, "opening again focuses the same tab")
        await rig.model.settlePersistence()
        let stored = try await rig.store.tabs(sessionID: rig.session.id)
        #expect(stored.contains { $0.layout.datasetIDs == ["DS1"] }, "the dataset tab is saved with the session")
    }

    @Test func aDatasetTabRenamesLikeAnyTab() async throws {
        let rig = try await make(tabs: 1)
        defer { Task { await cleanup(rig) } }
        rig.model.contentSize = CGSize(width: 1400, height: 800)
        var names = ["DS1": "books2"]
        rig.model.datasetTitle = { names[$0] }
        rig.model.renameDataset = { id, name in names[id] = name }
        _ = rig.model.openDataset("DS1")
        let tab = try #require(rig.model.activeTab)
        #expect(rig.model.beginRename(tab.id))
        rig.model.commitRename("Livros do teste")
        // Renomear a tab de um dataset renomeia o dataset; a tab não fixa o título (segue o nome do dataset).
        #expect(names["DS1"] == "Livros do teste")
        #expect(rig.model.activeTab?.titleLocked == false)
        #expect(rig.model.activeTab.map { rig.model.displayTitle(of: $0) } == "Livros do teste")
    }

    /// Tab de agentes já cheia (três panes, janela estreita): "ao lado do agente" põe a tabela embaixo de um pane em vez de desistir.
    @Test func besideTheAgentFindsRoomWhenTheAgentTabIsFull() async throws {
        let rig = try await make(tabs: 1)
        defer { Task { await cleanup(rig) } }
        rig.model.contentSize = CGSize(width: 1000, height: 800)
        rig.model.datasetTitle = { $0 == "DS1" ? "books2" : nil }
        _ = rig.model.split(.horizontal)
        _ = rig.model.split(.vertical)
        let agents = try #require(rig.model.activeTab)
        #expect(agents.layout.leafCount == 3)
        _ = rig.model.openDataset("DS1", beside: true)
        let after = try #require(rig.model.tab(agents.id))
        #expect(after.layout.pane(forDataset: "DS1") != nil, "the table should join the agents' tab")
        #expect(rig.model.tabs.count == 1)
    }

    /// A tela do computador de um subagente é uma tab da sessão como as outras: abre, reabre a mesma e vai para o lado do agente.
    @Test func aComputerScreenIsATabOfTheSessionAndGoesBesideTheAgent() async throws {
        let rig = try await make(tabs: 1)
        defer { Task { await cleanup(rig) } }
        rig.model.contentSize = CGSize(width: 1400, height: 800)
        rig.model.computerTitle = { "\($0) · computer" }
        let agents = try #require(rig.model.activeTab)
        let pane = try #require(rig.model.openComputer("books-p13"))
        let tab = try #require(rig.model.activeTab)
        #expect(tab.id != agents.id && tab.layout.panes.first?.content == .computer("books-p13"))
        #expect(rig.model.displayTitle(of: tab) == "books-p13 · computer")
        #expect(rig.model.openComputer("books-p13") == pane && rig.model.tabs.count == 2, "opening again focuses the same tab")
        rig.model.selectTab(agents.id)
        _ = rig.model.openComputer("books-p13", beside: true)
        let joined = try #require(rig.model.tab(agents.id))
        #expect(joined.layout.panes.contains { $0.content == .computer("books-p13") }, "beside the agent joins the agent's tab")
        #expect(rig.model.tabs.count == 1)
    }

    /// Soltar a tab do dataset no centro do pane do agente troca os dois de tab: a tab que fica com o agente não herda o nome do dataset.
    @Test func swappingADatasetTabWithTheAgentDoesNotLeaveTheDatasetNameOnTheAgentTab() async throws {
        let rig = try await make(tabs: 1)
        defer { Task { await cleanup(rig) } }
        rig.model.contentSize = CGSize(width: 1400, height: 800)
        rig.model.datasetTitle = { $0 == "DS1" ? "books2" : nil }
        let agentTab = try #require(rig.model.activeTab)
        let agentPane = agentTab.layout.firstPane.id
        _ = rig.model.openDataset("DS1")
        let datasetTab = try #require(rig.model.activeTab)
        // Um título fixado antes (como faziam as versões antigas ao renomear a tab do dataset).
        #expect(rig.model.beginRename(datasetTab.id))
        rig.model.commitRename("books2")
        _ = rig.model.performDrop(.tab(datasetTab.id), onPane: agentPane, zone: .center)
        for tab in rig.model.tabs where !tab.layout.terminalIDs.isEmpty {
            #expect(rig.model.displayTitle(of: tab) != "books2", "the tab with the agent must not be called books2")
            #expect(!tab.titleLocked)
        }
    }

    @Test func besideTheAgentSplitsTheActiveTabAndMovesAnExistingDatasetTabIn() async throws {
        let rig = try await make(tabs: 1)
        defer { Task { await cleanup(rig) } }
        rig.model.contentSize = CGSize(width: 1400, height: 800)
        let agentTab = try #require(rig.model.activeTabID)
        let terminal = try #require(rig.model.activeTab?.layout.terminalIDs.first)
        // Já aberto numa tab própria: "beside" junta essa tab à do agente.
        _ = rig.model.openDataset("DS1")
        rig.model.selectTab(agentTab)
        _ = rig.model.openDataset("DS1", beside: true)
        #expect(rig.model.tabs.count == 1 && rig.model.activeTabID == agentTab)
        guard case .split(let axis, _, let first, let second)? = rig.model.activeTab?.layout else { Issue.record("expected a split"); return }
        #expect(axis == .horizontal && first.terminalIDs == [terminal] && second.datasetIDs == ["DS1"], "agent left, table right")
        #expect(rig.model.focusedTerminalID == terminal, "the agent keeps the keyboard")
        // Outro dataset ao lado, direto.
        _ = rig.model.openDataset("DS2", beside: true)
        #expect(rig.model.activeTab?.layout.datasetIDs.sorted() == ["DS1", "DS2"] && rig.model.tabs.count == 1)
    }

    @Test func aDatasetPaneDragsBetweenSidesTabsAndItsOwnTab() async throws {
        let rig = try await make(tabs: 2)
        defer { Task { await cleanup(rig) } }
        rig.model.contentSize = CGSize(width: 1400, height: 800)
        let tabs = rig.model.tabs
        let agent = try #require(tabs[0].layout.terminalIDs.first)
        let agentPane = try #require(tabs[0].layout.pane(forTerminal: agent)?.id)
        rig.model.selectTab(tabs[0].id)
        let pane = try #require(rig.model.openDataset("DS1", beside: true))
        // Para baixo do agente (vertical).
        #expect(rig.model.performDrop(.otherPane(pane), onPane: agentPane, zone: .bottom) == .applied)
        guard case .split(let axis, _, _, let second)? = rig.model.tab(tabs[0].id)?.layout else { Issue.record("split"); return }
        #expect(axis == .vertical && second.datasetIDs == ["DS1"])
        // Sobre o pane do agente da outra tab: vai para lá.
        let other = try #require(tabs[1].layout.terminalIDs.first)
        rig.model.selectTab(tabs[1].id)
        #expect(rig.model.performDrop(.otherPane(pane), onTerminal: other, zone: .left) == .applied)
        #expect(rig.model.tab(tabs[1].id)?.layout.datasetIDs == ["DS1"] && rig.model.tab(tabs[0].id)?.layout.datasetIDs == [])
        // Para a tab row: vira tab própria.
        #expect(rig.model.detachPane(paneID: pane, toIndex: 0) == .applied)
        #expect(rig.model.tabs.first?.layout.datasetIDs == ["DS1"] && rig.model.tabs.count == 3)
        // Um terminal arrastado para cima do pane do dataset também divide.
        #expect(rig.model.performDrop(.pane(agent), onPane: pane, zone: .right) == .applied)
        #expect(rig.model.tabs.first?.layout.terminalIDs == [agent] && rig.model.tabs.first?.layout.datasetIDs == ["DS1"])
        #expect(rig.model.performDrop(.otherPane(pane), onPane: pane, zone: .left) == .invalid, "a pane can't drop on itself")
    }

    @Test func closingADatasetPaneKeepsTheAgentAndClosingItsTabRemovesIt() async throws {
        let rig = try await make(tabs: 1)
        defer { Task { await cleanup(rig) } }
        rig.model.contentSize = CGSize(width: 1400, height: 800)
        let agentTab = try #require(rig.model.activeTabID)
        let terminal = try #require(rig.model.activeTab?.layout.terminalIDs.first)
        let beside = try #require(rig.model.openDataset("DS1", beside: true))
        rig.model.closePane(id: beside)
        #expect(rig.model.tabs.count == 1 && rig.model.activeTab?.layout.terminalIDs == [terminal] && rig.model.activeTab?.layout.datasetIDs == [])
        _ = rig.model.openDataset("DS1")
        let datasetTab = try #require(rig.model.activeTabID)
        #expect(datasetTab != agentTab)
        rig.model.closeTab(datasetTab)
        #expect(rig.model.tabs.map(\.id) == [agentTab], "a dataset-only tab closes without asking")
        await rig.model.settlePersistence()
        #expect(try await rig.store.tab(id: datasetTab)?.closedAt != nil)
    }

    @Test func paneContentRoundTripsThroughJSON() throws {
        let layout = PaneLayout.split(
            axis: .horizontal, ratio: 0.5, first: .leaf(Pane(content: .terminal(UUID()))), second: .leaf(Pane(content: .dataset("01DATASET"))))
        let decoded = try JSONDecoder().decode(PaneLayout.self, from: JSONEncoder().encode(layout))
        #expect(decoded == layout && decoded.datasetIDs == ["01DATASET"])
    }

    // MARK: Fechar tabs e panes sem terminal

    /// Fechar terminal passa por uma consulta assíncrona ao runtime (processo vivo?): espera o resultado em vez de dormir fixo.
    func settle(_ rig: Rig, until condition: () -> Bool) async throws {
        for _ in 0 ..< 250 where !condition() { try await Task.sleep(for: .milliseconds(20)) }
    }

    /// ⌘W numa tab que só tem uma tabela não fazia nada (procurava um terminal focado).
    @Test func commandWClosesATabThatHasNoTerminal() async throws {
        let rig = try await make(tabs: 1)
        defer { Task { await cleanup(rig) } }
        rig.model.contentSize = CGSize(width: 1400, height: 800)
        _ = try #require(rig.model.openDataset("DS1"))
        #expect(rig.model.tabs.count == 2 && rig.model.activeTab?.layout.terminalIDs.isEmpty == true)
        _ = try await rig.env.registry.perform(.paneClose, .press)
        try await settle(rig) { rig.model.tabs.count == 1 }
        #expect(rig.model.tabs.count == 1 && rig.model.activeTab?.layout.terminalIDs.count == 1)
    }

    /// Tab mista: ⌘W fecha o pane em que o usuário clicou, não sempre o terminal.
    @Test func commandWInAMixedTabClosesThePaneThatWasClicked() async throws {
        let rig = try await make(tabs: 1)
        defer { Task { await cleanup(rig) } }
        rig.model.contentSize = CGSize(width: 1400, height: 800)
        let terminal = try #require(rig.model.focusedTerminalID)
        let pane = try #require(rig.model.openDataset("DS1", beside: true))
        #expect(rig.model.activeTab?.layout.leafCount == 2)

        rig.model.noteClick(onOtherPane: pane)  // o que a área de panes anota ao clique na tabela
        _ = try await rig.env.registry.perform(.paneClose, .press)
        #expect(rig.model.activeTab?.layout.datasetIDs.isEmpty == true, "a tabela fecha")
        #expect(rig.model.activeTab?.layout.terminalIDs == [terminal], "o terminal fica")

        // Clicar no terminal devolve o ⌘W a ele.
        let again = try #require(rig.model.openDataset("DS1", beside: true))
        rig.model.noteClick(onOtherPane: again)
        rig.model.noteClick(onOtherPane: nil)
        _ = try await rig.env.registry.perform(.paneClose, .press)
        try await settle(rig) { rig.model.activeTab?.layout.terminalIDs.isEmpty == true }
        #expect(rig.model.activeTab?.layout.datasetIDs == ["DS1"], "o terminal fecha e a tabela fica")
        #expect(rig.model.activeTab?.layout.terminalIDs.isEmpty == true)
    }

    /// Close Other Tabs e Close Tabs to the Right só juntavam terminais: tabs de tabela ficavam para trás.
    @Test func closingOtherTabsOrTabsToTheRightAlsoClosesTabsWithoutATerminal() async throws {
        let rig = try await make(tabs: 2)
        defer { Task { await cleanup(rig) } }
        rig.model.contentSize = CGSize(width: 1400, height: 800)
        let first = try #require(rig.model.tabs.first?.id)
        _ = try #require(rig.model.openDataset("DS1"))
        _ = try #require(rig.model.openDataset("DS2"))
        #expect(rig.model.tabs.count == 4)
        _ = try await rig.env.registry.perform(.tabCloseRight, .select(first.uuidString))
        try await settle(rig) { rig.model.tabs.count == 1 }
        #expect(rig.model.tabs.map(\.id) == [first])

        _ = try #require(rig.model.openDataset("DS1"))
        _ = try #require(rig.model.openDataset("DS2"))
        #expect(rig.model.tabs.count == 3)
        _ = try await rig.env.registry.perform(.tabCloseOthers, .select(first.uuidString))
        #expect(rig.model.tabs.map(\.id) == [first])
    }

    /// O menu de contexto de uma tab decide "Close Tabs to the Right" e "Reset Title" pela tab clicada, não pela ativa.
    @Test func theTabContextMenuFollowsTheTabThatWasRightClicked() async throws {
        let rig = try await make(tabs: 3)
        defer { Task { await cleanup(rig) } }
        let tabs = rig.model.tabs
        rig.model.selectTab(tabs[2].id)  // ativa = a última
        func reason(_ action: ActionID, tab: RackyProtocol.Tab) -> String? {
            let entries = ContextMenuStyle.entries(groups: TabMenuItems(model: rig.model, tab: tab).groups(), registry: rig.env.registry)
            for case .item(let item) in entries where item.action == action { return item.disabledReason }
            Issue.record("no \(action.rawValue) item")
            return nil
        }
        #expect(reason(.tabCloseRight, tab: tabs[0]) == nil, "a primeira tem tabs à direita, mesmo com a última ativa")
        #expect(reason(.tabCloseRight, tab: tabs[2]) == "No tabs to the right")
        rig.model.selectTab(tabs[0].id)  // ativa = a primeira
        #expect(reason(.tabCloseRight, tab: tabs[2]) == "No tabs to the right", "a última não tem, mesmo com a primeira ativa")

        // Reset Title: só a tab renomeada o oferece.
        #expect(rig.model.beginRename(tabs[1].id))
        rig.model.commitRename("mine")
        let renamed = try #require(rig.model.tab(tabs[1].id))
        #expect(reason(.tabResetTitle, tab: renamed) == nil)
        #expect(reason(.tabResetTitle, tab: tabs[2]) == "Title isn't customized")

        _ = try await rig.env.registry.perform(.tabCloseRight, .select(tabs[0].id.uuidString))
        try await settle(rig) { rig.model.tabs.count == 1 }
        #expect(rig.model.tabs.map(\.id) == [tabs[0].id])
    }
}
