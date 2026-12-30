import RackyCore
import RackyPlatform
import RackyProtocol
import Foundation
import Observation

/// As telas de Pipelines: os documentos que o serviço local manda, o que a pessoa clica e o que o app diz quando o serviço não está de pé.
/// Não conhece janela, navegador nem processo: isso entra pelos fechamentos, ligados em `PipelinesWiring.swift`.
@MainActor @Observable
public final class PipelinesController {
    /// O que a página do centro mostra.
    public enum Place: Equatable, Sendable {
        case all
        case one(String)
        case connections

        init?(_ page: CenterPage) {
            switch page {
            case .pipelines: self = .all
            case .pipeline(let name): self = .one(name)
            case .connections: self = .connections
            default: return nil
            }
        }
    }

    /// Telas que abrem por cima, feitas em outro lugar.
    public enum Sheet: Equatable, Sendable {
        case new
        case add(pipeline: String, kind: String, after: String?)
        case signIn(String)
        /// "Watch it being built" por cima do desenho.
        case replay(pipeline: String)
        /// O texto vai para o campo do agente, com o foco nele.
        case write(pipeline: String, String)
        case buildConnector
    }

    public private(set) var service = PipelineServer.State.off
    public private(set) var home: HomeDoc?
    /// A ligação com o serviço caiu depois de ter funcionado: o último desenho fica, apagado, e a tela diz isso.
    private(set) var isDown = false
    private(set) var place: Place?
    /// A lista ou um pipeline está no centro.
    var isOpen: Bool { place != nil && place != .connections }
    private(set) var pages: [String: PipelinePage] = [:]
    /// Os botões que esperam resposta.
    private(set) var busy: [PipelineCommand] = []
    /// A ação que espera o sim da pessoa.
    private(set) var asking: PipelineCommand?
    /// Sobe quando o foco do teclado deve ir para o desenho ou para o painel.
    private(set) var canvasFocus = 0
    private(set) var panelFocus = 0
    let logos = PipelineLogos()
    let drafts = PipelineDrafts()
    let sheet = PipelineSheetModel()
    private(set) var connections: ConnectionsDoc?
    /// Por que Connections não abriu.
    private(set) var connectionsProblem: PipelineProblem?
    /// Sobe quando o foco vai para o campo do agente.
    private(set) var agentFocus = 0
    @ObservationIgnored var agentFocusTaken = 0

    // MARK: Ligações

    @ObservationIgnored var showPage: (CenterPage) -> Void = { _ in }
    /// Traz para a frente o terminal de uma conversa.
    @ObservationIgnored var showSession: (String) -> Void = { _ in }
    /// A pessoa abriu uma tela daqui.
    @ObservationIgnored var visited: () -> Void = {}
    @ObservationIgnored var present: (Sheet) -> Void = { _ in }
    /// Mostra e fecha a confirmação de `asking`.
    @ObservationIgnored var presentAsk: (ConfirmationModel) -> Bool = { _ in true }
    @ObservationIgnored var closeAsk: () -> Void = {}
    @ObservationIgnored var say: (String) -> Void = { _ in }
    /// Uma folha que não abriu, ou um login que acabou sem a pessoa pedir.
    @ObservationIgnored var warn: (String) -> Void = { _ in }
    /// Mostra e fecha a folha de `sheet`.
    @ObservationIgnored var presentSheet: () -> Bool = { true }
    @ObservationIgnored var closeSheet: () -> Void = {}
    @ObservationIgnored var copy: (String) -> Void = { _ in }
    @ObservationIgnored var onHome: (HomeDoc) -> Void = { _ in }
    @ObservationIgnored var openWeb: (URL) -> Void = { _ in }
    @ObservationIgnored var openLog: () async throws -> Void = {}
    /// Quem não conseguiu nem baixar o Python ainda não tem registro para abrir.
    @ObservationIgnored var hasLog: () -> Bool = { true }
    /// A pessoa ligou um pipeline ou aprovou uma mudança, e o serviço aceitou.
    @ObservationIgnored var approved: () -> Void = {}
    /// Com o canal de automação ligado, um agente que testa o app não aprova o próprio plano: aprovar é da pessoa.
    @ObservationIgnored var refusesApprovals = false
    @ObservationIgnored private(set) var client: PipelineClient?
    /// Um pedido que muda alguma coisa. Trocado nos testes.
    @ObservationIgnored var act: @MainActor (_ id: String, _ args: [String: DocValue], _ target: PipelineClient.Target) async throws -> ActionReply = { _, _, _ in
        throw PipelineProblem(.stopped)
    }
    /// O clique que abre uma sessão de agente: ela vem para a frente. Nenhuma outra tira a pessoa de onde está.
    @ObservationIgnored private var clicked: (pipeline: String?, until: ContinuousClock.Instant)?
    @ObservationIgnored private var server: PipelineServer?
    @ObservationIgnored private var homeStream: PipelineStream?
    @ObservationIgnored private var pageStream: PipelineStream?
    @ObservationIgnored private var panelStream: PipelineStream?
    @ObservationIgnored private var sheetStream: PipelineStream?
    /// O que se pede ao serviço sem ser um botão de documento. Trocado nos testes.
    @ObservationIgnored var source = PipelineSource()
    @ObservationIgnored private var searching: Task<Void, Never>?
    /// O que estava escrito quando veio a lista que está na folha.
    @ObservationIgnored private var listed: String?
    @ObservationIgnored private var listeners: [Task<Void, Never>] = []
    @ObservationIgnored private var watched: [PipelineTopic] = []

    public init() {}

    /// Liga a tela ao serviço do app.
    func attach(_ server: PipelineServer) {
        guard client == nil else { return }  // já sobre os exemplos
        self.server = server
        attach(server.client)
        listeners.append(Task { [weak self] in
            for await state in await server.states() {
                guard let self else { return }
                hear(state)
            }
        })
    }

    /// Só o cliente, sem ninguém cuidando do processo: o desenvolvimento e os testes, com `fixtures.serve`.
    func attach(_ client: PipelineClient) {
        self.client = client
        act = { try await client.act($0, args: $1, on: $2) }
        source = PipelineSource(client)
        if server == nil { service = .on }
        logos.load = { id in try? await client.logo(id, dark: true) }
        let home = PipelineStream(client: client), page = PipelineStream(client: client)
        let panel = PipelineStream(client: client), sheet = PipelineStream(client: client)
        homeStream = home
        pageStream = page
        panelStream = panel
        sheetStream = sheet
        listeners = [home, page, panel, sheet].map { stream in
            Task { [weak self] in
                for await event in stream.events {
                    guard let self else { return }
                    if case .link = event, stream === panel || stream === sheet { continue }  // quem diz se caiu é a página
                    hear(event, isHome: stream === home)
                }
            }
        }
        watch()
    }

    func stop() {
        listeners.forEach { $0.cancel() }
        listeners = []
    }

    isolated deinit { stop() }

    // MARK: O que chega

    func hear(_ state: PipelineServer.State) {
        guard service != state else { return }
        service = state
        if state == .on {
            logos.askAgain()
            Task { [homeStream, pageStream, panelStream, sheetStream] in
                for stream in [homeStream, pageStream, panelStream, sheetStream] { await stream?.retry() }
            }
        }
        watch()
    }

    func hear(_ event: PipelineStream.Event, isHome: Bool) {
        switch event {
        case .link(let link):
            guard !isHome || place == nil || place == .all else { return }  // a faixa da tela segue a ligação da tela
            let down = if case .down = link { hasSomethingToShow } else { false }
            if isDown != down { isDown = down }
            if case .open = link { pages.values.forEach { $0.forgetPulses() } }
        case .document(_, .home(let doc)):
            guard home != doc else { return }
            home = doc
            onHome(doc)
        case .document(_, .pipeline(let doc)): page(doc.name).show(doc)
        case .document(.agent(let name), .agent(let doc)): page(name).show(doc)
        case .document(.panel(let name, let view, let node, let tab), .panel(let doc)): page(name).panel.heard(.init(view: view, node: node, tab: tab), doc)
        case .document(_, .connections(let doc)):
            connectionsProblem = nil
            if connections != doc { connections = doc }
        case .document(.signIn(let id), .signIn(let doc)): show(doc, of: id)
        case .document: break
        case .gone(.pipeline(let name, _)): page(name).gone()
        case .gone(.panel(let name, let view, let node, let tab)): page(name).panel.gone(.init(view: view, node: node, tab: tab))
        case .gone(.signIn(let id)): if sheet.kind == .signIn(id) { leaveSheet() }
        case .gone: break
        case .refused(.panel(let name, let view, let node, let tab), let why): page(name).panel.refused(.init(view: view, node: node, tab: tab), why)
        case .refused(.connections, let why): if connections == nil { connectionsProblem = why }
        case .refused(.signIn(let id), let why):
            guard sheet.kind == .signIn(id), sheet.signIn == nil else { return }
            leaveSheet()
            warn(why.text)
        case .refused: break
        case .pulse(let name, let pulse): pages[name]?.pulse(pulse)
        }
    }

    private var hasSomethingToShow: Bool {
        switch place {
        case .one(let name): pages[name]?.canvas != nil
        case .all, nil: home != nil
        case .connections: connections != nil
        }
    }

    /// A frase do app enquanto o serviço não volta.
    var downNotice: DocNotice { DocNotice(tone: .warn, text: String(localized: "Pipelines stopped. Starting again.", bundle: .module)) }

    // MARK: Onde a pessoa está

    /// O pipeline aberto, ou um novo em folha.
    func page(_ name: String) -> PipelinePage {
        if let page = pages[name] { return page }
        let page = PipelinePage(name: name)
        pages[name] = page
        page.panel.load = { [weak self] place, query in
            guard let self else { throw PipelineProblem(.stopped) }
            return try await source.panel(name, place, query)
        }
        page.moved = { [weak self] in self?.watchPanel() }
        return page
    }

    /// A página do centro mudou. `nil` = outra parte do app: nada mais chega, e a tela não gasta nada.
    func visit(_ place: Place?) {
        guard self.place != place else { return }
        if case .one(let name) = self.place { pages[name]?.forgetPulses() }
        self.place = place
        if case .one(let name) = place { _ = page(name) }
        if isDown { isDown = hasSomethingToShow }
        if place != nil { visited() }
        watch()
    }

    /// A lateral acompanha `home` enquanto o serviço está de pé; ninguém o liga só para isso.
    private func watch() {
        let topics: [PipelineTopic] = switch place {
        case .one(let name): [.pipeline(name, view: page(name).view), .agent(name), .pulse(name)]
        case .connections: [.connections]
        default: []
        }
        let homeTopics: [PipelineTopic] = place != nil || service == .on ? [.home] : []
        watched = topics
        Task { [homeStream, pageStream] in
            await homeStream?.watch(homeTopics)
            await pageStream?.watch(topics)
        }
        watchPanel()
    }

    /// A caixa, a aba ou a corrida mudou. O painel tem ligação própria: trocar de aba não mexe na da tela.
    private func watchPanel() {
        guard case .one(let name) = place else {
            Task { [panelStream] in await panelStream?.watch([]) }
            return
        }
        let page = page(name), at = page.panelPlace
        page.panel.watch(at, run: page.selection?.run)
        let topics: [PipelineTopic] = at.map { [.panel(name, view: $0.view, node: $0.node, tab: $0.tab)] } ?? []
        Task { [panelStream] in await panelStream?.watch(topics) }
    }

    func open(_ name: String) { showPage(.pipeline(name)) }

    func open(view: String, of name: String) { if page(name).open(view: view) { watch() } }

    /// Esc: fecha o que está por cima, volta do painel para o desenho, e só depois solta a caixa escolhida. `false` = não havia nada, e a página é que fecha.
    func escape() -> Bool {
        guard case .one(let name) = place, let page = pages[name] else { return false }
        if page.replay != nil {
            page.stopReplay()
        } else if page.isAgentOpen {
            page.isAgentOpen = false
        } else if page.isLow, page.isPanelOpen {
            page.isPanelOpen = false
        } else if !isInPanel {
            guard page.selection != nil else { return false }
            page.clearSelection()
        }
        focusCanvas()
        return true
    }

    /// O foco está no painel, e não em algo dentro dele.
    @ObservationIgnored var isInPanel = false
    func focusPanel() { panelFocus += 1 }
    func focusCanvas() { canvasFocus += 1 }

    // MARK: Fazer

    /// Um clique num botão de documento.
    func press(_ command: PipelineCommand) async throws -> String? {
        if let off = command.action.off { throw ActionError.failed(.pipelinesDo, message: off) }
        if refusesApprovals, Self.approvals.contains(command.action.id) {
            throw ActionError.failed(.pipelinesDo, message: String(localized: "Only a person can approve this.", bundle: .module))
        }
        if let ask = command.action.ask {
            guard presentAsk(Self.confirmation(ask, for: command.action)) else { return nil }
            asking = command
            return nil
        }
        return try await run(command)
    }

    static let approvals: Set<String> = ["plan.approve", "fix.approve", "auto_fix", "session.trust"]

    /// A pergunta em cima, o resto embaixo.
    static func confirmation(_ ask: String, for action: DocAction) -> ConfirmationModel {
        let end = ask.firstIndex(of: "?").map(ask.index(after:)) ?? ask.endIndex
        return ConfirmationModel(
            name: "pipelineAsk", rootID: .overlayPipelineAsk, title: String(ask[..<end]), message: ask[end...].trimmingCharacters(in: .whitespaces),
            confirmTitle: "\(action.label)", confirmAction: .pipelinesConfirm, confirmID: .overlayPipelineAskConfirm, cancelAction: .pipelinesCancel,
            cancelID: .overlayPipelineAskCancel, destructive: action.style == .danger)
    }

    func confirm() async throws -> String? {
        guard let command = asking else { return nil }
        asking = nil
        closeAsk()
        return try await run(command)
    }

    func cancelAsk() {
        asking = nil
        closeAsk()
    }

    /// O que a tela faz sozinha, ou um pedido ao serviço.
    private func run(_ command: PipelineCommand) async throws -> String? {
        guard let client = command.action.client else { return try await send(command) }
        return try await go(client, for: command)
    }

    /// O que troca o plano ou o conserto que a própria pessoa tem na tela: o novo entra sem perguntar.
    private static func swaps(_ id: String) -> Bool { id.hasPrefix("place.") || ["plan.make", "plan.discard", "remove", "fix.discard", "fix.keep"].contains(id) }

    private func send(_ command: PipelineCommand) async throws -> String? {
        if case .signIn(let id) = command.target { return try await step(command, of: id) }
        guard let target = command.target.client else { throw ActionError.failed(.pipelinesDo, message: PipelineProblem(.stopped).text) }
        guard !busy.contains(command) else { return nil }  // segundo clique no mesmo botão antes da resposta
        busy.append(command)
        if command.action.id == "fix.start", let name = command.target.pipeline { noteClick(on: name) }
        defer { busy.removeAll { $0 == command } }
        let panel = Self.swaps(command.action.id) ? command.target.pipeline.map { page($0).panel } : nil
        panel?.expect()
        do {
            let reply = try await act(command.action.id, command.action.args, target)
            if command.action.id == "settings.save" { saved(command) }
            if ["plan.approve", "fix.approve"].contains(command.action.id), command.action.style != .danger { approved() }  // o plano de apagar também se aprova
            hear(reply)
            return reply.say
        } catch let problem as PipelineProblem {
            panel?.expect(false)
            throw ActionError.failed(.pipelinesDo, message: problem.text)
        }
    }

    /// Este clique vai abrir o agente deste pipeline. O serviço leva até 20 s para pedir. nil = o pipeline que está sendo criado: a sessão dele pode ser
    /// pedida antes de o nome chegar aqui.
    func noteClick(on pipeline: String?) { clicked = (pipeline, .now + .seconds(20)) }

    /// Uma vez por clique.
    func wasClicked(_ start: BridgeRequest.SessionStart) -> Bool {
        guard let last = clicked, last.until > .now, last.pipeline.map({ $0 == start.pipeline }) ?? (start.mode == .build) else { return false }
        clicked = nil
        // Quem criou e já foi para outro lugar fica lá.
        return start.mode != .build || last.pipeline == nil || place == .one(start.pipeline)
    }

    func hear(_ reply: ActionReply) {
        reply.say.map(say)
        reply.open.map(open(topic:))
    }

    /// Uma tela daqui, pedida por um botão, uma resposta ou uma notificação.
    func open(topic: PipelineTopic) {
        switch topic {
        case .home: showPage(.pipelines)
        case .connections: showPage(.connections)
        case .pipeline(let name, let view):
            open(view: view, of: name)
            open(name)
        case .agent(let name), .pulse(let name):
            page(name).isAgentOpen = true
            open(name)
        case .panel(let name, let view, let node, let tab):
            open(view: view, of: name)
            page(name).select(node, tab: tab)
            page(name).isPanelOpen = true
            open(name)
        case .signIn(let id): present(.signIn(id))
        case .computers: showPage(.computers)
        case .library: showPage(.library)
        case .data: showPage(.datasets)
        case .chat(let id): showSession(id)  // aqui a conversa inteira é o terminal dela
        case .sessions: showPage(.workspace)
        }
    }

    /// O que o app faz sozinho (`ui.*`).
    private func go(_ action: ClientAction, for command: PipelineCommand) async throws -> String? {
        let target = command.target
        switch action {
        case .select(let pipeline, let view, let node, let tab, let run):
            guard let name = pipeline ?? target.pipeline else { return nil }
            let page = page(name)
            if let view { open(view: view, of: name) }
            if let node { page.select(node, tab: tab, run: run) } else if let tab, let node = page.selection?.node { page.select(node, tab: tab, run: run) }
            if tab != nil {  // pediu uma aba: quer ver o que há nela, e o de agora
                page.isPanelOpen = true
                page.panel.renew()
            }
            if place != .one(name) { open(name) }
        case .new: present(.new)
        case .add(let kind, let after): if let name = target.pipeline { present(.add(pipeline: name, kind: kind, after: after)) }
        case .openPage(let url): openWeb(url)
        case .openTopic(let topic): open(topic: topic)
        case .openFile: return try await send(command)  // o serviço sabe onde fica a pasta, e pede ao app para abrir no editor
        case .openWeb:
            guard let client else { return nil }
            do {
                openWeb(try await client.page(target.pipeline.map { PipelineClient.address(of: $0, view: page($0).view) } ?? ""))
            } catch let problem as PipelineProblem { throw ActionError.failed(.pipelinesDo, message: problem.text) }
        case .replayBuild: if let name = target.pipeline { present(.replay(pipeline: name)) }
        case .holdView: if let name = target.pipeline { page(name).toggleHold() }
        case .buildConnector: present(.buildConnector)
        case .write(let text): if let name = target.pipeline { present(.write(pipeline: name, text)) }
        }
        return nil
    }

    /// Uma caixa que a pessoa largou em outro lugar. Fica onde ela soltou até o serviço dizer; recusado, volta.
    func drop(_ node: String, of name: String, sending id: String, _ args: [String: DocValue]) async throws -> String? {
        let canvas = pages[name]?.canvas, panel = Self.swaps(id) ? pages[name]?.panel : nil
        panel?.expect()
        do {
            let reply = try await act(id, args.merging(["node": .text(node)]) { $1 }, .pipeline(name))
            canvas?.settle(node, accepted: true)
            hear(reply)
            return reply.say
        } catch let problem as PipelineProblem {
            canvas?.settle(node, accepted: false)
            panel?.expect(false)
            throw ActionError.failed(id == "move" ? .pipelinesMove : .pipelinesPlace, message: problem.text)
        }
    }

    // MARK: O painel e o agente

    private func saved(_ command: PipelineCommand) {
        guard let name = command.target.pipeline, let node = command.action.args["node"]?.text, case .object(let values)? = command.action.args["values"] else { return }
        // Até o documento novo chegar, o rascunho segura o valor na tela.
        Task { [drafts] in
            try? await Task.sleep(for: .seconds(1))
            drafts.saved(values, of: node, in: name)
        }
    }

    /// Escreve para o agente. Sem `text`, vai o que está no campo, que só esvazia quando o serviço aceita.
    func ask(_ name: String, _ text: String?) async throws -> String? {
        try await tell(name, "ask", [:], text, draft: PipelineDrafts.agent(name), as: .pipelinesAsk)
    }

    func answer(_ question: String, of name: String, _ text: String?) async throws -> String? {
        try await tell(name, "answer", ["question": .text(question)], text, draft: PipelineDrafts.answer(name, question), as: .pipelinesAnswer)
    }

    private func tell(_ name: String, _ id: String, _ args: [String: DocValue], _ text: String?, draft: String, as action: ActionID) async throws -> String? {
        let before = drafts.texts[draft], words = (text ?? before ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !words.isEmpty else { return nil }
        let command = PipelineCommand(DocAction(id: id, label: "", args: args.merging(["text": .text(words)]) { $1 }), on: .pipeline(name))
        guard !busy.contains(command) else { return nil }
        busy.append(command)
        defer { busy.removeAll { $0 == command } }
        do {
            let reply = try await act(id, command.action.args, .pipeline(name))
            if text == nil, drafts.texts[draft] == before { drafts.texts[draft] = nil }  // o que a pessoa escreveu enquanto isso fica
            hear(reply)
            return reply.say
        } catch let problem as PipelineProblem {
            throw ActionError.failed(action, message: problem.text)
        }
    }

    // MARK: Folhas

    /// Abre o que `present` pede. Quem liga isto à janela é `PipelinesWiring.swift`.
    func show(_ wanted: Sheet) {
        switch wanted {
        case .new: open(.new)
        case .add(let pipeline, let kind, let after): open(.add(pipeline: pipeline, kind: kind, after: after))
        case .buildConnector: open(.connector)
        case .signIn(let id): open(.signIn(id))
        case .write(let name, let text):
            drafts.texts[PipelineDrafts.agent(name)] = text
            page(name).isAgentOpen = true
            if place != .one(name) { open(name) }
            agentFocus += 1
        case .replay(let name):
            Task {
                do {
                    let build = try await source.build(name)
                    if place == .one(name) { page(name).play(build) }
                } catch let why as PipelineProblem { warn(why.text) } catch {}
            }
        }
    }

    /// Uma folha nossa por vez: a que pede outra dá o lugar.
    private func open(_ kind: PipelineSheetModel.Kind) {
        guard sheet.kind != kind else { return }
        if sheet.kind != nil { leaveSheet() }
        sheet.open(kind)
        guard presentSheet() else { return sheet.close() }
        switch kind {
        case .new: fetch(kind) { [source] in try await source.new() } then: { $0.newDoc = $1 }
        case .add: search(after: .zero)
        case .connector: break
        case .signIn(let id): Task { [sheetStream] in await sheetStream?.watch([.signIn(id)]) }
        }
    }

    private func fetch<T: Sendable>(_ kind: PipelineSheetModel.Kind, _ load: @escaping () async throws -> T, then: @escaping (PipelineSheetModel, T) -> Void) {
        Task {
            do {
                let doc = try await load()
                if sheet.kind == kind { then(sheet, doc) }
            } catch let why as PipelineProblem {
                guard sheet.kind == kind else { return }
                leaveSheet()
                warn(why.text)
            } catch {}
        }
    }

    /// A busca é do serviço: é ele que sabe oferecer um conector que ainda não existe.
    /// A lista do que está escrito agora: a da tela pode ainda ser a de uma letra atrás. nil = nada escrito, ou a pessoa escreveu mais.
    func found() async -> AddDoc? {
        let words = sheet.search, kind = sheet.kind
        guard words.contains(where: { !$0.isWhitespace }) else { return nil }
        var seen: Task<Void, Never>?
        while let last = searching, last != seen {  // a busca da última letra troca a de antes enquanto se espera
            await last.value
            seen = last
        }
        return sheet.search == words && sheet.kind == kind && listed == words ? sheet.addDoc : nil
    }

    func search(after wait: Duration = .milliseconds(200)) {
        guard let kind = sheet.kind, case .add(let name, let what, let after) = kind else { return }
        searching?.cancel()
        searching = Task {
            if wait > .zero { try? await Task.sleep(for: wait) }
            guard !Task.isCancelled else { return }
            let words = sheet.search
            do {
                let doc = try await source.add(name, what, after, words.isEmpty ? nil : words)
                if !Task.isCancelled, sheet.kind == kind { (sheet.addDoc, listed) = (doc, words) }
            } catch let why as PipelineProblem {
                guard !Task.isCancelled, sheet.kind == kind else { return }
                if sheet.addDoc == nil { leaveSheet() }
                warn(why.text)
            } catch {}
        }
    }

    func leaveSheet() {
        guard let kind = sheet.kind else { return }
        searching?.cancel()
        sheet.close()
        closeSheet()
        if case .signIn = kind { Task { [sheetStream] in await sheetStream?.watch([]) } }
    }

    /// Uma linha de "Add". Um `ui.*` leva a outro lugar, então a folha sai antes; o resto espera o sim do serviço, e um não deixa a folha aberta.
    func add(_ command: PipelineCommand) async throws -> String? {
        let mine = sheet.kind
        if command.action.client != nil { leaveSheet() }
        let said = try await press(command)
        if sheet.kind == mine { leaveSheet() }
        return said
    }

    func create() async throws -> String? {
        let mine = drafts.new, ask = mine.ask.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let doc = sheet.newDoc, !ask.isEmpty, !sheet.isBusy else { return nil }
        guard let place = mine.chosenPlace(doc), let agent = mine.chosenAgent(doc) else { return nil }
        sheet.isBusy = true
        defer { sheet.isBusy = false }
        noteClick(on: nil)
        do {
            let name = try await source.make(NewPipeline(
                ask: ask, place: place, client: mine.client.trimmingCharacters(in: .whitespaces), name: mine.name.trimmingCharacters(in: .whitespaces), agent: agent))
            if clicked != nil { noteClick(on: name) }
            if drafts.new == mine { drafts.new = .init() }
            leaveSheet()
            open(name)
        } catch let problem as PipelineProblem {
            clicked = nil
            throw ActionError.failed(.pipelinesCreate, message: problem.text)
        }
        return nil
    }

    /// O pedido vai para o agente daquele pipeline, e a página vai junto para a conversa ficar à vista.
    func buildConnector() async throws -> String? {
        let mine = drafts.connector, app = mine.app.trimmingCharacters(in: .whitespaces)
        guard !app.isEmpty, !sheet.isBusy, let name = mine.pipeline ?? home?.pipelines.first?.name else { return nil }
        sheet.isBusy = true
        defer { sheet.isBusy = false }
        do {
            let reply = try await act("connector.build", ["name": .text(app)], .pipeline(name))
            if drafts.connector == mine { drafts.connector = .init() }
            leaveSheet()
            open(name)
            hear(reply)
            return reply.say
        } catch let problem as PipelineProblem {
            throw ActionError.failed(.pipelinesBuild, message: problem.text)
        }
    }

    // MARK: Entrar numa conta

    private func show(_ doc: SignInDoc, of id: String) {
        guard sheet.kind == .signIn(id) else { return }
        sheet.show(doc)
        guard doc.state == .done, doc.steps.isEmpty else { return }
        // "This closes by itself": tempo para ler em que conta entrou.
        Task {
            try? await Task.sleep(for: .seconds(6))
            guard sheet.kind == .signIn(id), sheet.signIn == doc else { return }
            if let close = doc.actions.first { _ = try? await step(PipelineCommand(close, on: .signIn(id)), of: id) } else { leaveSheet() }
        }
    }

    /// Um botão da folha de login. O que foi digitado vai no pedido e em nenhum outro lugar.
    private func step(_ command: PipelineCommand, of id: String) async throws -> String? {
        let name = command.action.id
        if ["sign_in.cancel", "sign_in.close"].contains(name) {  // sai na hora; se o serviço já esqueceu este login, tanto faz
            if sheet.kind == .signIn(id) { leaveSheet() }
            _ = try? await source.step(id, command.action, nil)
            return nil
        }
        guard !busy.contains(command) else { return nil }
        busy.append(command)
        defer { busy.removeAll { $0 == command } }
        let isNext = name == "sign_in.next" && sheet.signIn?.fields.isEmpty == false
        do {
            let reply = try await source.step(id, command.action, isNext ? sheet.takeTyped() : nil)
            if name == "sign_in.refuse", sheet.kind == .signIn(id) { leaveSheet() }
            hear(reply)
            return reply.say
        } catch let problem as PipelineProblem {
            if isNext { sheet.focusAgain() }
            throw ActionError.failed(.pipelinesDo, message: problem.text)
        }
    }

    func copyCode() {
        guard let code = sheet.signIn?.code else { return }
        copy(code)
        say(String(localized: "Copied", bundle: .module))
    }

    func retry() async { await server?.retry() }
}

/// Os pedidos que não são um botão de documento.
struct PipelineSource {
    typealias Values = [String: DocValue]
    var panel: (_ name: String, PipelinePanel.Place, PipelineClient.PanelQuery) async throws -> PanelDoc = { _, _, _ in throw PipelineProblem(.stopped) }
    var new: () async throws -> NewDoc = { throw PipelineProblem(.stopped) }
    var add: (_ name: String, _ kind: String, _ after: String?, _ words: String?) async throws -> AddDoc = { _, _, _, _ in throw PipelineProblem(.stopped) }
    var build: (_ name: String) async throws -> BuildDoc = { _ in throw PipelineProblem(.stopped) }
    var make: (NewPipeline) async throws -> String = { _ in throw PipelineProblem(.stopped) }
    /// Um passo da folha de login, com o que foi digitado.
    var step: (_ id: String, DocAction, Values?) async throws -> ActionReply = { _, _, _ in throw PipelineProblem(.stopped) }

    init() {}

    init(_ client: PipelineClient) {
        panel = { try await client.panel($0, view: $1.view, node: $1.node, tab: $1.tab, query: $2) }
        new = { try await client.newPipeline() }
        add = { try await client.add($0, kind: $1, after: $2, words: $3) }
        build = { try await client.build($0) }
        make = { try await client.create($0) }
        step = { try await client.act($1, on: .signIn($0), values: $2) }
    }
}

extension PipelineDrafts.New {
    func chosenPlace(_ doc: NewDoc) -> String? { place ?? doc.places.first { $0.selected && $0.off == nil }?.id ?? doc.places.first { $0.off == nil }?.id }
    func chosenAgent(_ doc: NewDoc) -> String? { agent ?? doc.agents.first { $0.selected && $0.off == nil }?.id ?? doc.agents.first { $0.off == nil }?.id }
}
