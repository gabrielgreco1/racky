import AppKit
import RackyCore
import RackyPlatform
import RackyProtocol
import RackyStore
import RackyTerminalCore
import Foundation

/// As sessões de agente que o serviço dos pipelines abre, com quem fala e que mostra, em cima do `WorkspaceModel`.
@MainActor
final class PipelineSessionWindow: PipelineSessionHost, PipelineChatHost {
    private let workspace: WorkspaceModel
    private let sidebar: SidebarModel
    private let store: RackyStore
    private weak var attention: AttentionCoordinator?
    /// O perfil de quem abriria a sessão à mão.
    var profile: (TerminalProvider) -> UUID? = { _ in nil }
    /// O pedido veio de um clique de agora há pouco no app: a sessão abre na frente.
    var wasClicked: (BridgeRequest.SessionStart) -> Bool = { _ in false }
    /// Fecha a página que estiver por cima do terminal.
    var uncover: () -> Void = {}
    var bringForward: () -> Void = { NSApp?.activate() }
    /// Avisa que alguma coisa pode ter mudado.
    var changed: () -> Void = {}

    private var codex: [UUID: (conversation: String, reading: Task<Void, Never>)] = [:]
    private var turns: [UUID: CodexTurn] = [:]
    /// O Codex parado numa pergunta que só a tela mostra, e quem olha a tela.
    private var asked: Set<UUID> = []
    private var watching: [UUID: Task<Void, Never>] = [:]
    /// O que já foi lido de cada conversa quando o serviço ligou.
    private var woken: [UUID: CodexTurn.Reader] = [:]

    init(workspace: WorkspaceModel, sidebar: SidebarModel, store: RackyStore, attention: AttentionCoordinator?) {
        self.workspace = workspace; self.sidebar = sidebar; self.store = store; self.attention = attention
    }

    isolated deinit { rest() }

    // MARK: Abrir

    func open(_ start: BridgeRequest.SessionStart) async throws -> String {
        let provider: TerminalProvider = start.provider == .claude ? .claude : .codex
        var spec = LaunchSpec(provider: provider, profileID: profile(provider), initialPrompt: start.prompt)
        let mode: PipelineLaunch.Mode = switch start.mode {
        case .build: .build
        case .repair: .repair
        case .worker: .worker
        }
        spec.pipeline = PipelineLaunch(mode: mode, pipeline: start.pipeline, folder: start.folder)
        let sessionID = UUID.v7(), tabID = UUID.v7(), terminalID = UUID.v7()
        var session = Session(id: sessionID, kind: .clean, folderPath: start.folder, title: start.title)
        session.managedFolder = false
        session.subagentComputers = .off  // o pipeline tem os próprios subagentes, e ninguém está ali para responder "posso criar um computador?"
        var terminal = Terminal(id: terminalID, tabID: tabID, provider: provider, title: start.title, cwd: start.folder, launchSpec: spec)
        terminal.titleSource = .user
        let tab = Tab(id: tabID, sessionID: sessionID, title: start.title, layout: .leaf(Pane(content: .terminal(terminalID))), focusedTerminalID: terminalID)
        let clicked = wasClicked(start)
        try await store.saveBundle(session: session, tabs: [tab], terminals: [terminal])
        guard await workspace.startInBackground(terminalID, session: sessionID) else {
            throw PipelineMac.Refusal(String(localized: "Racky could not open a terminal. Try again.", bundle: .module))
        }
        let id = terminalID.uuidString.lowercased()
        // Quem acabou de criar um pipeline está na página dele, com a conversa ao lado: a sessão fica escolhida, e a página não sai.
        if clicked { if start.mode == .build { sidebar.selectBehind(sessionID) } else { _ = show(id) } }
        return id
    }

    // MARK: Olhar

    /// O serviço conhece o terminal; uma tela dele pode conhecer só a sessão.
    private func find(_ id: String) -> Terminal? {
        guard let id = UUID(uuidString: id) else { return nil }
        let all = workspace.agentTerminals
        return all.first { $0.id == id } ?? all.first { workspace.sessionID(of: $0) == id }
    }

    func look(_ id: String) -> PipelineSessionLook? { find(id).map(look) }

    func looks() -> [String: PipelineSessionLook] {
        let all = workspace.agentTerminals
        follow(all)
        // As conversas antigas da pessoa não interessam a ninguém; as que o serviço abriu ele quer saber que acabaram.
        let told = all.filter { $0.launchSpec.pipeline != nil || [.launching, .running].contains($0.state) }
        return Dictionary(told.map { ($0.id.uuidString.lowercased(), look($0)) }, uniquingKeysWith: { a, _ in a })
    }

    private func look(_ terminal: Terminal) -> PipelineSessionLook {
        let id = terminal.id
        // Uma sessão que ninguém abriu desde que o app subiu só tem o que está gravado.
        let pane = workspace.terminal(id) != nil ? workspace.paneState(id) : nil
        let status = status(of: terminal)
        var activity = status?.activity, said = status?.lastMessage ?? "", trouble = status?.reason ?? ""
        if terminal.provider == .codex, let turn = turns[id] {
            activity = asked.contains(id) ? .needsInput(.other) : turn.working ? .working : turn.trouble.isEmpty ? .idle : .failed
            (said, trouble) = (turn.said, turn.trouble)
        }
        var process = terminal.state
        switch pane {
        case .starting? where process != .running: activity = nil
        case .exited?: process = .exited
        case .interrupted?: process = .interrupted
        case .failed(let detail)?: process = .failedToStart; trouble = detail
        case .closing?: process = .killed
        default: break
        }
        let live = switch process {
        case .notStarted, .launching, .running: true
        default: false
        }
        let state = PipelineSessionLook.state(process: process, activity: activity)
        return PipelineSessionLook(
            state: state, text: state == .failed ? trouble : "", said: said, agent: ProviderAdapters.name(terminal.provider), live: live,
            writing: workspace.runtime.existingEntry(for: id)?.binding?.draft.now.state == .writing, ours: terminal.launchSpec.pipeline != nil)
    }

    private func status(of terminal: Terminal) -> TerminalActivity? {
        attention?.center.statuses[terminal.id].flatMap { $0.runID == nil || $0.runID == terminal.currentRunID ? $0 : nil }
    }

    // MARK: A conversa

    func chats() -> [PipelineChatLook] {
        // O id conta a hora em que o terminal nasceu.
        workspace.agentTerminals.filter { [.launching, .running].contains($0.state) }.sorted { $0.id.uuidString > $1.id.uuidString }.map(chat)
    }

    func chat(_ id: String) -> PipelineChatLook? { find(id).map(chat) }

    private func chat(_ terminal: Terminal) -> PipelineChatLook {
        let status = status(of: terminal), look = look(terminal), launch = terminal.launchSpec.pipeline, folder = launch?.folder ?? terminal.cwd
        return PipelineChatLook(
            id: terminal.id.uuidString.lowercased(), title: terminal.title.isEmpty ? (folder as NSString).lastPathComponent : terminal.title,
            text: PipelineChatLook.text(agent: look.agent, launch: launch, folder: folder), session: look, question: look.state == .asks ? status?.reason ?? "" : "",
            place: ConversationPlace(provider: terminal.provider, id: status?.conversation ?? terminal.nativeConversationID, transcript: status?.transcript, folder: folder),
            since: status?.changedAt)
    }

    func screen(of id: String) async -> String? {
        guard let terminal = find(id) else { return nil }
        return try? await workspace.runtime.screenText(of: terminal, lines: Self.screen)
    }

    func interrupt(_ id: String) async {
        if let terminal = find(id) { await workspace.runtime.stopTurn(terminal) }
    }

    /// A conversa de quem abriu um computador: a do primeiro agente da sessão.
    func chat(ofSession session: UUID) -> String? {
        workspace.agentTerminals.filter { workspace.sessionID(of: $0) == session }.map(\.id.uuidString).min()?.lowercased()
    }

    /// Os agentes rodando que não são de um pipeline.
    var others: [BridgePush.AppStatus.Row] {
        chats().filter { !$0.session.ours }.map { .init(id: $0.id, mark: PipelineChats.mark($0.place.provider), title: $0.title) }
    }

    /// Os Codex com o programa rodando, e a conversa de cada um.
    private static func followed(_ all: [Terminal]) -> [Terminal] {
        all.filter { $0.provider == .codex && $0.state == .running && $0.nativeConversationID != nil }
    }

    func wake() async {
        let root = workspace.runtime.codexRoot
        for terminal in Self.followed(workspace.agentTerminals) {
            guard let conversation = terminal.nativeConversationID else { continue }
            let reader = await BlockingIOBridge.run {
                var reader = CodexTurn.Reader(conversation, in: root)
                _ = reader.read()
                return reader
            }
            woken[terminal.id] = reader
            if reader.turn.working, await isChoosing(terminal.id) == true { asked.insert(terminal.id) }
        }
    }

    /// Alguma conversa ou tela está sendo acompanhada.
    var isReading: Bool { !codex.isEmpty || !watching.isEmpty }

    func rest() {
        codex.values.forEach { $0.reading.cancel() }
        watching.values.forEach { $0.cancel() }
        codex = [:]
        watching = [:]
        turns = [:]
        woken = [:]
        asked = []
    }

    /// Um leitor por conversa.
    private func follow(_ all: [Terminal]) {
        let live = Self.followed(all)
        for (id, one) in codex where !live.contains(where: { $0.id == id && $0.nativeConversationID == one.conversation }) {
            one.reading.cancel()
            watching.removeValue(forKey: id)?.cancel()
            codex[id] = nil
            turns[id] = nil
            asked.remove(id)
        }
        for terminal in live where codex[terminal.id] == nil {
            guard let conversation = terminal.nativeConversationID else { continue }
            let id = terminal.id, reader = woken.removeValue(forKey: id) ?? CodexTurn.Reader(conversation, in: workspace.runtime.codexRoot)
            if reader.hasRead { hear(reader.turn, of: id) }
            codex[id] = (conversation, Task { [weak self] in
                for await turn in CodexTurn.follow(reader) {
                    guard let self, !Task.isCancelled else { return }
                    asked.remove(id)
                    hear(turn, of: id)
                    changed()
                }
            })
        }
    }

    private func hear(_ turn: CodexTurn, of id: UUID) {
        turns[id] = turn
        watching.removeValue(forKey: id)?.cancel()
        if turn.working { watching[id] = Task { [weak self] in await self?.watch(id) } }
    }

    private static let screen = 60

    /// Trabalhando e calado: pode ser um comando demorado ou uma pergunta aberta.
    private func watch(_ id: UUID) async {
        while (try? await Task.sleep(for: .seconds(2))) != nil {
            guard let choosing = await isChoosing(id), !Task.isCancelled else { return }
            guard choosing != asked.contains(id) else { continue }
            if asked.remove(id) == nil { asked.insert(id) }
            changed()
        }
    }

    /// A tela do terminal mostra uma pergunta. nil = não há tela para olhar.
    private func isChoosing(_ id: UUID) async -> Bool? {
        guard let terminal = workspace.terminal(id), let screen = try? await workspace.runtime.screenText(of: terminal, lines: Self.screen) else { return nil }
        return InputDraft.choosing(screen)
    }

    // MARK: Falar, mostrar e encerrar

    func type(_ text: String, into id: String) async -> PipelineTyping {
        guard let found = find(id), let terminal = workspace.load(sessionOf: found.id) else { return .busy }
        workspace.paneReady(terminal.id)  // religa o que o daemon manteve vivo e ninguém abriu ainda
        return await workspace.runtime.submit(text, to: terminal) { [weak self] in
            guard let state = self?.look(id)?.state else { return false }
            return [.idle, .working, .failed].contains(state)
        }
    }

    func isFree(_ id: String) async -> Bool {
        guard let found = find(id), [.idle, .working, .failed].contains(look(found).state), let terminal = workspace.load(sessionOf: found.id) else { return false }
        return await workspace.runtime.takesText(terminal)
    }

    func resume(_ id: String, with text: String) {
        guard let found = find(id), let terminal = workspace.load(sessionOf: found.id) else { return }
        workspace.resume(terminal.id, with: text)
    }

    func show(_ id: String) -> Bool {
        guard let terminal = find(id), let session = workspace.sessionID(of: terminal), sidebar.select(session) else { return false }
        uncover()
        workspace.show(terminalID: terminal.id)
        bringForward()
        return true
    }

    func asksTrust(_ id: String) async -> Bool {
        guard let terminal = find(id) else { return false }
        return await workspace.runtime.asksTrust(terminal)
    }

    func trust(_ id: String) async -> Bool {
        guard let found = find(id), let terminal = workspace.load(sessionOf: found.id) else { return false }
        workspace.paneReady(terminal.id)
        return await workspace.runtime.trust(terminal)
    }

    func end(_ id: String) async {
        guard let found = find(id), let terminal = workspace.load(sessionOf: found.id), let session = workspace.sessionID(of: terminal) else { return }
        // Ainda abrindo não há processo para encerrar: desiste do que falta.
        guard ![.notStarted, .launching].contains(terminal.state) else { return workspace.cancelLaunch(terminal.id) }
        await workspace.stopTerminals(ofSession: session)
    }
}

extension AppEnvironment {
    /// A parte das sessões, ligada a tudo que muda uma delas.
    func makePipelineSessions(store: RackyStore) -> PipelineSessions {
        let window = PipelineSessionWindow(workspace: workspace, sidebar: sidebar, store: store, attention: attention)
        window.profile = { [settings] in settings.defaultProfile(for: $0)?.id }
        window.wasClicked = { [pipelines] in pipelines.wasClicked($0) }
        window.uncover = { [weak self] in
            guard let self else { return }
            if settings.isOpen { settings.close() }
            if computers.page != .workspace { computers.closePage() }
        }
        window.bringForward = pipelineWindow.bringForward
        let server = pipelineServer
        let part = PipelineSessions(host: window) { await server.bridge.push($0) }
        let changed = { [weak self, weak part] in
            part?.changed()
            self?.pipelineChats?.changed()
        }
        window.changed = changed
        workspace.addListener(changed)
        attention?.addListener(changed)
        pipelineSessionWindow = window
        pipelines.showSession = { [weak window] in _ = window?.show($0) }
        return part
    }

    /// A conversa dos agentes na página da web, e o que o app conta das sessões.
    func makePipelineChats(sessions: PipelineSessions) -> [any PipelineBridgePart] {
        guard let window = pipelineSessionWindow else { return [] }
        let server = pipelineServer
        let part = PipelineChats(
            host: window, sessions: sessions, claudeProjects: userHome.url.appendingPathComponent(".claude/projects", isDirectory: true), codexSessions: workspace.runtime.codexRoot,
            status: { [weak self] in await self?.pipelineStatus() ?? .init(computers: 0, agents: [], rows: []) }) { await server.bridge.push($0) }
        pipelineChats = part
        watch { [weak self] in _ = self?.settings.agents } then: { [weak part] in part?.changed() }
        return [part]
    }

    func pipelineStatus() async -> BridgePush.AppStatus {
        let agents: [BridgePush.AppStatus.Agent] = settings.agents.compactMap { one in
            guard let id: DocAgent = one.provider == .claude ? .claude : one.provider == .codex ? .codex : nil else { return nil }
            return switch one.phase {
            case .checking: nil
            case .notInstalled: .init(id, .missing)
            // O que não dá para conferir costuma ser uma chave de acesso, que serve.
            case .installed: .init(id, one.isLoggedOut ? .out : .in)
            }
        }
        // Ninguém olhou ainda. Quando a resposta vem, `settings.agents` muda e a gente conta de novo.
        if settings.agents.contains(where: { $0.phase == .checking }), !probingForPipelines {
            probingForPipelines = true
            Task { await settings.refreshAgents(force: false) }
        }
        // O rodapé diz "cloud computer": é o que custa. Os deste Mac, com os das corridas, só aparecem na lista.
        return .init(computers: settings.cloudActive ? pipelineComputerLooks().count : 0, agents: agents, rows: pipelineSessionWindow?.others ?? [])
    }

    // MARK: Os computadores

    /// `home`: onde o serviço guarda a pasta de cada corrida.
    func makePipelineComputers(home: URL) -> PipelineComputers {
        let server = pipelineServer, holder = orchestratorHolder
        let part = PipelineComputers(home: home, scheduler: { holder.value?.scheduler }, agents: { [weak self] in await self?.pipelineComputerLooks() ?? [] }) { [weak self] push in
            await server.bridge.push(push)
            await self?.pipelineChats?.changed()  // a contagem do `status`
        }
        pipelineComputers = part
        watch { [weak self] in _ = self?.computers.model.rows } then: { [weak part] in Task { await part?.changed() } }
        // Só quem já usou Pipelines pode ter deixado um para trás: para os outros é uma pergunta a mais ao Docker em toda partida.
        if let scheduler = holder.value?.scheduler {
            Task { if await BlockingIOBridge.run({ PipelineServer.isUsed(home) }) { await scheduler.removeLeftGuests() } }
        }
        return part
    }

    private func pipelineComputerLooks() -> [PipelineComputerLook] {
        let model = computers.model
        return model.rows.compactMap { row in
            PipelineComputerLook(
                row, agent: model.computerAgentNames[row.id] ?? model.agentNames[row.id] ?? AgentInfo.displayName(.claude), inCloud: settings.cloudActive,
                session: model.sessionIDs[row.id].flatMap { pipelineSessionWindow?.chat(ofSession: $0) })
        }
    }

    /// Chama `then` a cada mudança do que `read` leu, enquanto o app viver.
    private func watch(_ read: @escaping @MainActor () -> Void, then: @escaping @MainActor () -> Void) {
        withObservationTracking(read) { [weak self] in
            Task { @MainActor in
                then()
                self?.watch(read, then: then)
            }
        }
    }

    /// O que cada lançamento de uma sessão de pipeline leva. Lido do disco a cada vez: o Racky pode ter sido atualizado.
    static func pipelineInjection(
        environment: [String: String], userHome: UserHome, storeRoot: URL
    ) -> @Sendable @concurrent (PipelineLaunch, TerminalProvider, [String: String]) async throws -> PipelineInjection {
        let helper = helperPath(environment), home = userHome.url, bundle = Bundle.main.bundleURL
        return { launch, provider, login in
            guard let helper else { throw PipelineInjection.Failure.notFound }
            let codex = login["CODEX_HOME"].map { URL(fileURLWithPath: $0, isDirectory: true) } ?? home.appendingPathComponent(".codex", isDirectory: true)
            return try await BlockingIOBridge.run {
                Result {
                    try PipelineAgentFiles.injection(
                        for: launch, root: RuntimeContextLocator.root(environment: environment, bundleURL: bundle)?.appendingPathComponent("pipelines/agents", isDirectory: true),
                        home: storeRoot, work: home.appendingPathComponent("Racky/pipelines", isDirectory: true), codexConfigs: [codex.appendingPathComponent("config.toml"), URL(fileURLWithPath: "/etc/codex/config.toml")],
                        helperPath: helper, provider: provider)
                }
            }.get()
        }
    }
}
