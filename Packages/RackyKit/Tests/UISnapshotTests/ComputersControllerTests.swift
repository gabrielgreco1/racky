import RackyCore
import RackyDocker
import RackyProtocol
import Foundation
import Testing

@testable import RackyUI

/// Backend mínimo (T3-05): lease por ACK programável, resto vazio.
actor LeaseBackend: ComputerBackend {
    var calls: [String] = []
    var ack = true
    /// Chamadas (`lease:give`, `lease:force_take`) que o runtime não responde: falham, ou ficam presas até `release()`.
    var failing: Set<String> = []
    var holding: Set<String> = []
    private var held: [CheckedContinuation<Void, Never>] = []

    func setAck(_ value: Bool) { ack = value }
    func fail(_ calls: Set<String>) { failing = calls }
    func hold(_ calls: Set<String>) { holding = calls }
    func release() {
        holding = []
        for waiter in held { waiter.resume() }
        held = []
    }
    var heldCount: Int { held.count }

    func runtime(_ operation: String, _ args: JSON, timeout: TimeInterval) async throws -> JSON {
        let call = operation + (args["action"]?.string.map { ":" + $0 } ?? "")
        calls.append(call)
        if holding.contains(call) { await withCheckedContinuation { held.append($0) } }
        if failing.contains(call) { throw ToolError(.timeout, "the runtime did not answer in \(Int(timeout)) s") }
        if operation == "lease" { return ["lease": .string(ack ? "human" : "revoking"), "ack": .bool(ack)] }
        if operation == "frame" { return ["jpeg_b64": .string(Data([0xFF, 0xD8, 9]).base64EncodedString()), "url": "http://aca.example.test/search"] }
        return ["ok": true, "url": "http://aca.example.test/search", "title": "t", "cookies": [], "tabs": []]
    }
    func execRun(_ request: BackendExec, timeout: Duration) async throws -> BackendExecOutcome { BackendExecOutcome() }
    func execStart(_ request: BackendExec) async throws -> String { "job" }
    func execPoll(jobID: String, wait: Duration) async throws -> BackendExecOutcome { BackendExecOutcome() }
    func execCancel(jobID: String) async throws -> BackendExecOutcome { BackendExecOutcome() }
    func ingest(_ payload: JSON) async throws -> String { "id" }
    func switchProxy(to proxy: String, country: String?) async throws -> Int { 0 }
    func proxyInfo() async throws -> JSON { [:] }
    func usage() async throws -> JSON { [:] }
    func render(_ payload: JSON) async throws -> JSON { [:] }
    func vncEndpoint() async throws -> URL { URL(string: "ws://127.0.0.1:1/vnc?ticket=t")! }
}

@MainActor
@Suite("T3-05 - controlador de computadores e ações", .serialized, .offscreenAppKit)
struct ComputersControllerTests {
    struct Fixture {
        let controller = ComputersController()
        let registry: ActionRegistry
        let backend: LeaseBackend
        let notifier = RecordingHelpNotifier()
        let computer: ManagedComputer
        let folder: URL
    }

    func make() async throws -> Fixture {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("abx-ctl-\(UUID().uuidString.lowercased())", isDirectory: true)
        let flags = SliceFlags(current: .slice3)
        let registry = ActionRegistry(flags: flags, surface: FakeSurface())
        let backend = LeaseBackend()
        let computer = try ManagedComputer(name: "phoenix-az", display: .headless, run: RunFolder(root: folder), backend: backend)
        let fixture = Fixture(registry: registry, backend: backend, computer: computer, folder: folder)
        try fixture.controller.register(in: registry)
        fixture.controller.notifier = fixture.notifier
        return fixture
    }

    @Test func actionsAreDisabledWithAReasonUntilThereIsAComputer() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        if case .disabled(let reason) = f.registry.availability(of: .computerTakeOver) { #expect(reason == "No computers yet.") } else { Issue.record("takeOver should be disabled") }
        if case .disabled(let reason) = f.registry.availability(of: .computerHandBack) { #expect(reason == "Open a computer first.") } else { Issue.record("handBack should be disabled") }
        if case .disabled(let reason) = f.registry.availability(of: .computerPaste) { #expect(reason == "Take over first.") } else { Issue.record("paste should be disabled") }
        await f.controller.add(f.computer)
        #expect(f.registry.availability(of: .computerTakeOver).isEnabled)
        #expect(f.registry.availability(of: .computerOpenViewer).isEnabled)
    }

    @Test func openingTheViewerAndClosingItNeverTouchesLeaseOrComputer() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        _ = try await f.registry.perform(.computerOpenViewer, .select("phoenix-az"))
        #expect(f.controller.page == .viewer("phoenix-az") && f.controller.activeViewer?.name == "phoenix-az")
        _ = try await f.registry.perform(.pageClose, nil)
        #expect(f.controller.page == .workspace && f.controller.activeViewer == nil)
        #expect(await f.computer.lease == .agent)  // CS-405
        #expect(await f.computer.state == .ready)
        let calls = await f.backend.calls
        #expect(!calls.contains { $0.hasPrefix("lease") })
    }

    /// Bug real: o Take Over do "Needs You" (sidebar) num computador de sessão abria o pane, que só nasce no próximo layout, e a
    /// ação não achava viewer nenhum. Agora o viewer é criado na hora e o controle passa para você.
    @Test func takeOverFromTheSidebarWorksForASessionComputer() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        f.controller.model.sessionIDs["phoenix-az"] = UUID()
        var openedInSession: [String] = []
        f.controller.openInSession = { name, _ in openedInSession.append(name); return true }
        let taken = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        #expect(taken.message == "human" && openedInSession == ["phoenix-az"])
        #expect(f.controller.page == .workspace, "abre como tab da sessão, não na página Computers")
        #expect(await f.computer.lease == .human)
    }

    /// Bug real: com o computador como pane da sessão (a página continua o workspace), o Take Over não achava viewer "ativo" e
    /// falhava com "no viewer is open". O botão passa o nome, e o ⇧⌘R/Hand Back sem argumento usam o viewer desse pane.
    @Test func takeOverWorksFromAViewerPaneInsideTheSession() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        let pane = try #require(f.controller.ensureViewer("phoenix-az"))
        #expect(f.controller.page == .workspace)
        let taken = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        #expect(taken.message == "human" && f.controller.page == .workspace, "o pane continua na sessão, sem abrir a página")
        #expect(await f.computer.lease == .human)
        #expect(f.controller.activeViewer === pane)
        // ⇧⌘R de novo (sem argumento) devolve pelo mesmo viewer.
        _ = try await f.registry.perform(.computerHandBack, nil)
        #expect(pane.model.handBackNoteVisible)
    }

    @Test func takeOverFromOutsideOpensTheViewerThenTakesControlAndHandBackReturnsIt() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        let result = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        #expect(result.message == "human")
        #expect(f.controller.page == .viewer("phoenix-az"))
        #expect(await f.computer.lease == .human)
        // Hand Back abre o campo de nota; a confirmação devolve com a nota
        _ = try await f.registry.perform(.computerHandBack, nil)
        #expect(f.controller.activeViewer?.model.handBackNoteVisible == true)
        f.controller.activeViewer?.model.handBackNote = "continue from page 3"
        let back = try await f.registry.perform(.computerHandBack, .select("confirm"))
        #expect(back.message == "agent")
        #expect(await f.computer.lease == .agent)
        let calls = await f.backend.calls
        #expect(calls.filter { $0.hasPrefix("lease") } == ["lease:force_take", "lease:give"])
    }

    @Test func helpRequestReachesInboxBadgeAndNotificationOnceAndOpeningMarksItRead() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        await f.controller.hub.registerChild(id: "c1", capability: "cap")
        let service = ComputerToolService(hub: f.controller.hub)
        _ = await service.call("box_claim", arguments: ["name": "phoenix-az", "wait_s": 0], child: "c1")
        func ask(_ reason: String) async -> String {
            let out = await service.call("help_request", arguments: ["kind": "captcha", "reason": .string(reason), "url": "http://aca-prod.accela.com/search"], child: "c1")
            return (try? JSON.parse(out.content.first?["text"]?.string ?? ""))?["request_id"]?.string ?? ""
        }
        let requestID = await ask("hCaptcha")
        for _ in 0..<100 where f.controller.model.inbox.isEmpty { try await Task.sleep(for: .milliseconds(30)) }
        #expect(f.controller.model.inbox.count == 1 && f.notifier.delivered.count == 1)
        #expect(f.notifier.delivered[0].content.body == "CAPTCHA on aca-prod.accela.com")
        #expect(await ask("again") == requestID)
        try await Task.sleep(for: .milliseconds(150))
        #expect(f.notifier.delivered.count == 1)
        // clique na notificação: abre o viewer e marca lido; o Inbox lista o pedido
        #expect(f.controller.model.unreadCount == 1)
        f.controller.openViewer("phoenix-az")
        #expect(f.controller.model.unreadCount == 0 && f.controller.page == .viewer("phoenix-az"))
        await f.controller.activeViewer?.model.refresh()
        #expect(f.controller.activeViewer?.model.help?.id == requestID)
        // resolver: o help_wait do filho retorna
        try await f.computer.resolveHelp(requestID, note: "done")
        for _ in 0..<100 where f.controller.model.attentionCount != 0 { try await Task.sleep(for: .milliseconds(30)) }
        #expect(f.controller.model.attentionCount == 0)
        #expect(await f.computer.help(requestID)?.status == .resolved)
    }

    @Test func pagesTogglePanelOpensAndTheCloseHookWorks() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        _ = try await f.registry.perform(.pageComputers, nil)
        #expect(f.controller.page == .computers)
        // Clicar de novo no item não volta para a sessão: a página continua aberta (page.close fecha).
        _ = try await f.registry.perform(.pageComputers, nil)
        #expect(f.controller.page == .computers)
        _ = try await f.registry.perform(.pageClose, nil)
        #expect(f.controller.page == .workspace)
        var opened: [Bool] = []
        f.controller.onPanelChange = { opened.append($0) }
        _ = try await f.registry.perform(.panelComputers, nil)
        _ = try await f.registry.perform(.panelComputers, nil)
        #expect(opened == [true, false])
    }

    // MARK: F28 - sair do viewer com o controle na mão

    @Test func leavingTheViewerWhileHoldingControlAsksBeforeClosingOnEveryPath() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        _ = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        #expect(await f.computer.lease == .human)
        // tab, sidebar, Esc, ⌘W e ← chegam todos por show/closePage
        for leave in [{ f.controller.closePage() }, { f.controller.show(.workspace) }, { f.controller.show(.computers) }] {
            leave()
            #expect(f.controller.page == .viewer("phoenix-az"))
            #expect(f.controller.pendingExit?.computer == "phoenix-az")
            _ = try await f.registry.perform(.computerHandBack, .select("exit-stay"))  // Esc no overlay
            #expect(f.controller.pendingExit == nil && f.controller.page == .viewer("phoenix-az") && f.controller.activeViewer?.model.control == .human)
        }
        // Keep control: sai, o lease continua com o humano
        f.controller.closePage()
        let kept = try await f.registry.perform(.computerHandBack, .select("exit-keep"))
        #expect(kept.message == "left" && f.controller.page == .workspace && f.controller.pendingExit == nil)
        #expect(await f.computer.lease == .human)
    }

    @Test func handBackOnExitReturnsControlThenLeaves() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        _ = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        f.controller.show(.computers)
        #expect(f.controller.pendingExit?.target == .computers)
        let done = try await f.registry.perform(.computerHandBack, .select("exit-handback"))
        #expect(done.message == "left" && f.controller.page == .computers)
        #expect(await f.computer.lease == .agent)
        let calls = await f.backend.calls
        #expect(calls.filter { $0.hasPrefix("lease") } == ["lease:force_take", "lease:give"])
    }

    @Test func removingTheComputerDismissesTheViewerChromeAndClosesThePage() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        _ = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        f.controller.show(.workspace)  // pergunta `Hand back to <Agent>?`
        #expect(f.controller.pendingExit?.computer == "phoenix-az")
        // O subagente liberou o computador com o humano no controle: nada de diálogo por cima de outra aba.
        f.controller.computerRemoved("phoenix-az")
        #expect(f.controller.pendingExit == nil && f.controller.page == .workspace && f.controller.viewers["phoenix-az"] == nil)
        // Saída pendente para outro destino, estando o viewer aberto: o pedido some e a página fecha.
        await f.controller.add(f.computer)
        _ = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        f.controller.show(.computers)
        #expect(f.controller.pendingExit?.target == .computers)
        f.controller.computerRemoved("phoenix-az")
        #expect(f.controller.pendingExit == nil && f.controller.page == .workspace)
        // Outro computador removido não mexe na página aberta.
        await f.controller.add(f.computer)
        f.controller.openViewer("phoenix-az")
        f.controller.computerRemoved("other")
        #expect(f.controller.page == .viewer("phoenix-az"))
    }

    @Test func theViewerNamesTheParentAgent() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        #expect(f.controller.agentName(forComputer: "phoenix-az") == "Claude")
        f.controller.model.agentNames["phoenix-az"] = "Codex"
        #expect(f.controller.agentName(forComputer: "phoenix-az") == "Codex")
        f.controller.openViewer("phoenix-az")
        #expect(f.controller.viewers["phoenix-az"]?.model.agentName == "Codex")
    }

    @Test func leavingWithTheAgentInControlNeverAsks() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        f.controller.openViewer("phoenix-az")
        f.controller.closePage()
        #expect(f.controller.pendingExit == nil && f.controller.page == .workspace)
    }

    @Test func handBackNowWorksWithoutOpeningTheViewerAndIdleControlReturnsWithAToast() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        _ = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        f.controller.show(.workspace)  // pergunta
        await f.controller.resolveExit(handBack: false)  // sai com o controle
        #expect(f.controller.page == .workspace && f.controller.viewers["phoenix-az"] == nil)
        await f.controller.model.refresh()
        #expect(f.controller.model.rows.first?.snapshot.control == .human)  // a linha do subagente mostra "You have control"
        // 3 min sem input: volta sozinho e avisa
        var returned: [String] = []
        f.controller.onControlReturned = { computer, agent in returned.append("\(computer) -> \(agent)") }
        f.controller.model.startIdleReturns(now: Date().addingTimeInterval(181)) { f.controller.idleControlEnded($0, $1) }
        await f.controller.model.idleReturnsSettled()
        #expect(returned == ["phoenix-az -> Claude"])
        #expect(await f.computer.lease == .agent)
        #expect(f.controller.model.rows.first?.snapshot.control == .agent)
        // Hand Back direto (linha do subagente) quando o humano pegou de novo
        _ = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        f.controller.show(.workspace)
        await f.controller.resolveExit(handBack: false)
        await f.controller.model.refresh()
        let back = try await f.registry.perform(.computerHandBack, .select("now:phoenix-az"))
        #expect(back.message == "agent")
        #expect(await f.computer.lease == .agent)
    }

    // MARK: Take Over e Hand Back que o computador não confirma

    private func failure(_ body: () async throws -> ActionResult) async -> String? {
        do {
            _ = try await body()
            return nil
        } catch ActionError.failed(_, let message) {
            return message
        } catch {
            return "\(error)"
        }
    }

    /// Bug real: o `Hand Back` do diálogo de saída esperava o runtime, falhava e saía assim mesmo: viewer e nota descartados, lease
    /// ainda humano, agente bloqueado e nenhuma mensagem.
    @Test func aFailedHandBackOnExitStaysOnTheViewerKeepsTheNoteAndSaysSo() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        _ = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        let viewer = try #require(f.controller.viewers["phoenix-az"])
        viewer.model.handBackNote = "continue from page 3"
        await f.backend.fail(["lease:give"])
        f.controller.show(.computers)
        #expect(f.controller.pendingExit?.target == .computers)
        let message = await failure { try await f.registry.perform(.computerHandBack, .select("exit-handback")) }
        #expect(message?.contains("phoenix-az didn't confirm the hand back") == true && message?.contains("Claude is still waiting") == true)
        #expect(f.controller.page == .viewer("phoenix-az") && f.controller.pendingExit == nil, "fica no viewer, sem o diálogo")
        #expect(f.controller.viewers["phoenix-az"] === viewer)
        #expect(viewer.model.control == .human && viewer.model.controlFailure != nil)
        #expect(viewer.model.handBackNote == "continue from page 3" && viewer.model.handBackNoteVisible)
        #expect(await f.computer.lease == .human)
        // O computador voltou a responder: o Try Again do aviso devolve com a mesma nota, e sair não pergunta mais.
        await f.backend.fail([])
        let back = try await f.registry.perform(.computerHandBack, ViewerCommand.argument(.confirm, "phoenix-az"))
        #expect(back.message == "agent" && viewer.model.controlFailure == nil)
        #expect(await f.computer.lease == .agent)
        f.controller.show(.computers)
        #expect(f.controller.page == .computers)
    }

    /// Bug real: o `Hand Back` da linha do subagente engolia o erro (`try?`) e a linha seguia em "You have control".
    @Test func aFailedHandBackFromTheSubagentRowSaysSo() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        _ = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        f.controller.show(.workspace)
        await f.controller.resolveExit(handBack: false)  // sai com o controle: não há mais viewer
        #expect(f.controller.viewers.isEmpty)
        await f.controller.model.refresh()  // a linha do subagente mostra "You have control" e o Hand Back
        await f.backend.fail(["lease:give"])
        let message = await failure { try await f.registry.perform(.computerHandBack, ViewerCommand.argument(.now, "phoenix-az")) }
        #expect(message?.contains("didn't confirm the hand back") == true)
        #expect(f.controller.model.rows.first?.snapshot.control == .human && f.controller.handingBack.isEmpty)
        await f.backend.fail([])
        let back = try await f.registry.perform(.computerHandBack, .select("now:phoenix-az"))
        #expect(back.message == "agent")
        #expect(await f.computer.lease == .agent)
    }

    /// Bug real: o Take Over mostrava "Requesting control…" por uns 17 s e voltava a "Take Over" sem dizer nada.
    @Test func aFailedTakeOverSaysSo() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        await f.backend.fail(["lease:force_take"])
        let message = await failure { try await f.registry.perform(.computerTakeOver, .select("phoenix-az")) }
        #expect(message?.contains("phoenix-az didn't answer the take over") == true && message?.contains("Claude still has control") == true)
        let viewer = try #require(f.controller.viewers["phoenix-az"])
        #expect(viewer.model.control == .agent && viewer.model.controlFailure == .takeOver("the runtime did not answer in 17 s"))
        #expect(await f.computer.lease == .agent)
        await f.backend.fail([])
        let taken = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        #expect(taken.message == "human" && viewer.model.controlFailure == nil)
    }

    // MARK: Duas telas abertas

    /// Bug real: com dois panes de computador abertos não havia viewer "ativo" antes do primeiro Take Over (botões desabilitados
    /// com "Open a computer first.") e, depois de assumir A e B, o Hand Back do header de A abria a nota em B e devolvia B.
    @Test func withTwoScreensOpenEveryButtonActsOnItsOwnComputer() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        let otherBackend = LeaseBackend()
        let other = try ManagedComputer(
            name: "tulsa-ok", display: .headless, run: RunFolder(root: f.folder.appendingPathComponent("tulsa", isDirectory: true)), backend: otherBackend)
        await f.controller.add(f.computer)
        await f.controller.add(other)
        let a = try #require(f.controller.ensureViewer("phoenix-az"))
        let b = try #require(f.controller.ensureViewer("tulsa-ok"))
        f.controller.paneAppeared(a)
        f.controller.paneAppeared(b)
        for id in [ActionID.computerReconnect, .computerDeclineHelp, .computerPopOut, .computerCopySelection] {
            #expect(f.registry.availability(of: id).isEnabled, "\(id.rawValue) fica habilitado: o botão manda o nome do computador")
        }
        _ = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        _ = try await f.registry.perform(.computerTakeOver, .select("tulsa-ok"))
        #expect(a.model.control == .human && b.model.control == .human)
        // Hand Back do header de A: a nota abre em A e só A volta ao agente.
        _ = try await f.registry.perform(.computerHandBack, ViewerCommand.argument(.show, "phoenix-az"))
        #expect(a.model.handBackNoteVisible && !b.model.handBackNoteVisible)
        _ = try await f.registry.perform(.computerHandBack, ViewerCommand.argument(.cancel, "phoenix-az"))
        #expect(!a.model.handBackNoteVisible)
        a.model.handBackNote = "A is signed in"
        let back = try await f.registry.perform(.computerHandBack, ViewerCommand.argument(.confirm, "phoenix-az"))
        #expect(back.message == "agent")
        #expect(await f.computer.lease == .agent)
        #expect(await other.lease == .human && b.model.control == .human)
        #expect(await otherBackend.calls.contains("lease:give") == false)
        // Um nome que não está aberto nunca cai no outro viewer.
        let missing = await failure { try await f.registry.perform(.computerHandBack, ViewerCommand.argument(.confirm, "gone")) }
        #expect(missing == "Open a computer first.")
        #expect(await other.lease == .human)
        // O formulário de recusa também vai pelo nome.
        _ = try await f.registry.perform(.computerDeclineHelp, ViewerCommand.argument(.cancel, "tulsa-ok"))
        _ = try await f.registry.perform(.computerReconnect, .select("tulsa-ok"))
    }

    @Test func viewerCommandsCarryAnyComputerName() {
        for name in ["phoenix-az", "a:b", "now:x", "a|b", "confirm"] {
            for verb in ViewerCommand.Verb.allCases {
                let parsed = ViewerCommand(ViewerCommand.argument(verb, name).value)
                #expect(parsed == ViewerCommand(verb: verb, computer: name))
            }
        }
        #expect(ViewerCommand(nil) == ViewerCommand(verb: .show, computer: nil))
        #expect(ViewerCommand("confirm") == ViewerCommand(verb: .confirm, computer: nil))  // ⌘↵ e `ctl ui action` antigos: viewer ativo
        #expect(ViewerCommand("cancel") == ViewerCommand(verb: .cancel, computer: nil))
        #expect(ViewerCommand("phoenix-az") == ViewerCommand(verb: .show, computer: "phoenix-az"))
    }

    /// Fechar o pane tira o viewer do registro; trocar de tab só o pausa.
    @Test func closingASessionPaneDropsItsViewerAndSwitchingTabsKeepsIt() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        let paneID = UUID()
        var inLayout = true
        f.controller.sessionPane = { _ in inLayout ? paneID : nil }
        let pane = try #require(f.controller.ensureViewer("phoenix-az"))
        f.controller.paneAppeared(pane)
        f.controller.paneDisappeared(pane)  // tab trocada: o pane continua no layout
        #expect(f.controller.viewers["phoenix-az"] === pane)
        f.controller.paneAppeared(pane)
        inLayout = false
        f.controller.paneDisappeared(pane)  // pane fechado
        #expect(f.controller.viewers.isEmpty && f.controller.activeViewer == nil)
        #expect(await f.computer.lease == .agent)  // CS-405
        #expect(await f.computer.state == .ready)
        // O mesmo pane de volta (sessão recarregada com a view guardada) entra de novo no registro.
        inLayout = true
        f.controller.paneAppeared(pane)
        #expect(f.controller.viewers["phoenix-az"] === pane)
    }

    // MARK: Janela própria

    /// Bug real: a janela levava o mesmo viewer do pane da sessão; o pane ficava em branco e, ao sumir da tela, parava o stream da
    /// janela, que seguia dizendo "ao vivo".
    @Test func openInNewWindowGetsItsOwnViewerAndThePaneGoingAwayNeverStopsIt() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        ViewerPopOut.orderingEnabled = false
        defer { ViewerPopOut.orderingEnabled = true }
        await f.controller.add(f.computer)
        let paneID = UUID()
        var closed: [UUID] = []
        f.controller.sessionPane = { _ in closed.isEmpty ? paneID : nil }
        f.controller.closeSessionPane = { closed.append($0) }
        let pane = try #require(f.controller.ensureViewer("phoenix-az"))
        f.controller.paneAppeared(pane)
        pane.model.handBackNote = "half-typed note"
        let opened = try await f.registry.perform(.computerPopOut, .select("phoenix-az"))
        #expect(opened.message == "phoenix-az" && closed == [paneID], "o pane da sessão fecha: a tela agora é da janela")
        #expect(f.controller.poppedOut == ["phoenix-az"] && f.controller.viewers.isEmpty)
        let window = try #require(f.controller.viewer(named: "phoenix-az"))
        #expect(window !== pane && window.web !== pane.web && window.model.handBackNote == "half-typed note")
        await window.start()
        f.controller.paneDisappeared(pane)  // o `onDisappear` do pane que fechou
        #expect(window.isStarted && !pane.isStarted)
        // Abrir de novo traz a janela, sem um segundo viewer; os botões pelo nome agem no da janela.
        f.controller.openViewer("phoenix-az")
        #expect(f.controller.viewers.isEmpty && f.controller.ensureViewer("phoenix-az") === window && f.controller.page == .workspace)
        let taken = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        #expect(taken.message == "human" && window.model.control == .human && f.controller.activeViewer === window)
        // O computador sai: a janela fecha e nada fica para trás.
        f.controller.computerRemoved("phoenix-az")
        #expect(f.controller.poppedOut.isEmpty && f.controller.viewer(named: "phoenix-az") == nil && !window.isStarted)
    }

    // MARK: Retorno por ociosidade com o runtime sem responder

    /// Bug real: cada passada do laço de 1 Hz esperava os 15 s do `lease give` que falhava; linhas, miniaturas, resultados e lotes de
    /// todos os computadores passavam a atualizar a cada ~16 s, sem fim e sem mensagem.
    @Test func idleReturnAgainstADeadRuntimeNeverStallsTheRefreshAndEndsTellingTheUser() async throws {
        let f = try await make()
        defer { try? FileManager.default.removeItem(at: f.folder) }
        await f.controller.add(f.computer)
        _ = try await f.registry.perform(.computerTakeOver, .select("phoenix-az"))
        f.controller.show(.workspace)
        await f.controller.resolveExit(handBack: false)  // Keep control
        let start = Date()
        await f.computer.noteHumanActivity(at: start)
        await f.backend.fail(["lease:give"])
        await f.backend.hold(["lease:give"])
        var released: [String] = []
        var returned: [String] = []
        f.controller.onControlReleased = { computer, agent in released.append("\(computer) -> \(agent)") }
        f.controller.onControlReturned = { computer, _ in returned.append(computer) }
        func pass(_ seconds: TimeInterval) { f.controller.model.startIdleReturns(now: start.addingTimeInterval(seconds)) { f.controller.idleControlEnded($0, $1) } }

        pass(180)  // não espera: o `give` fica pendurado no runtime
        var waited = 0
        while await f.backend.heldCount == 0, waited < 300 { try await Task.sleep(for: .milliseconds(10)); waited += 1 }
        #expect(await f.backend.heldCount == 1)
        // Com o `give` pendurado o laço segue: as linhas atualizam e as passadas seguintes não abrem outra chamada.
        for second in 181...185 { pass(Double(second)) }
        await f.controller.model.refresh()
        #expect(f.controller.model.rows.first?.snapshot.control == .human)
        #expect(await f.backend.heldCount == 1)
        await f.backend.release()
        await f.controller.model.idleReturnsSettled()
        #expect(released.isEmpty && returned.isEmpty, "uma falha ainda não é notícia")
        #expect(await f.computer.lease == .human)
        // Recuo, mais duas falhas, e o controle é liberado aqui com o aviso.
        for seconds in [209.0, 210, 269, 270] {
            pass(seconds)
            await f.controller.model.idleReturnsSettled()
        }
        #expect(released == ["phoenix-az -> Claude"] && returned.isEmpty)
        #expect(await f.backend.calls.filter { $0 == "lease:give" }.count == 3)
        #expect(await f.computer.lease == .agent)
        #expect(f.controller.model.rows.first?.snapshot.control == .agent, "a linha deixa de dizer You have control")
    }
}
