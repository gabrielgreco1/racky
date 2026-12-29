import RackyCore
import Foundation
import Observation

/// Um pipeline aberto: o que a tela mostra agora, cortado em partes. Um documento novo troca só as que mudaram. Continua aqui quando a pessoa
/// vai a outra página: na volta estão a mesma vista, a mesma caixa e o mesmo zoom.
@MainActor @Observable
final class PipelinePage {
    struct Header: Equatable {
        var client: PipelineDoc.Client?
        var place: String
        var badge: DocBadge?
        var views: [DocChoice]
        var places: [PipelineDoc.Place]?
        var actions: [DocAction]
        var menu: [DocAction]
    }

    struct Selection: Equatable {
        var node: String
        var tab: String?
        var run: Int?
    }

    let name: String
    /// A vista que a pessoa pediu.
    private(set) var view: String { didSet { if view != oldValue { moved() } } }
    private(set) var header: Header?
    private(set) var strip: PipelineDoc.Strip?
    private(set) var notice: DocNotice?
    /// nil = o documento desta vista ainda não chegou.
    private(set) var canvas: PipelineCanvas?
    private(set) var selection: Selection? { didSet { if selection != oldValue { moved() } } }
    /// O painel tem outra coisa para mostrar.
    @ObservationIgnored var moved: () -> Void = {}
    /// O agente já desenhou alguma coisa. Antes disso não há o que abrir embaixo, e o desenho fica com a altura toda.
    private(set) var isDrawn = true
    /// O último evento que passou, para a faixa ao vivo.
    private(set) var last: PulseDoc?
    /// `ui.hold_view`: a pessoa parou a animação da faixa.
    private(set) var isHeld = false
    /// Este pipeline não existe mais.
    private(set) var isGone = false
    /// Janela estreita: a coluna do agente por cima do desenho. Janela baixa: o painel de baixo levantado.
    var isAgentOpen = false
    var isPanelOpen = false
    /// Janela baixa, dita pela tela: só nela o painel abre e fecha.
    @ObservationIgnored var isLow = false
    private(set) var agent: AgentDoc?
    /// As listas curtas da coluna do agente que a pessoa abriu inteiras.
    private(set) var opened: Set<String> = []
    /// "Watch it being built" tocando por cima do desenho.
    private(set) var replay: PipelineReplay?
    let panel = PipelinePanel()

    @ObservationIgnored private var canvases: [String: PipelineCanvas] = [:]
    /// O que estava escolhido em cada vista.
    @ObservationIgnored private var picks: [String: Selection] = [:]
    /// A aba que a pessoa deixou em cada caixa de cada vista, e se a caixa já esperava por ela.
    @ObservationIgnored private var left: [String: (tab: String, wasWaiting: Bool)] = [:]
    @ObservationIgnored private var strips: [String: PipelineDoc.Strip] = [:]
    @ObservationIgnored private var travel: [Int: Task<Void, Never>] = [:]
    @ObservationIgnored private var trips = 0
    @ObservationIgnored private var playing: Task<Void, Never>?

    init(name: String, view: String = "steps") {
        self.name = name
        self.view = view
    }

    /// O agente espera a pessoa: uma pergunta sem resposta ou algo que só ela faz.
    var agentWaits: Bool { agent.map { $0.questions.contains { $0.answer == nil } || !$0.needs.isEmpty } ?? false }
    var isLive: Bool { canvas?.stage.kind == .live }

    // MARK: O que chega

    func show(_ doc: PipelineDoc, animated: Bool = true) {
        if isGone { isGone = false }
        guard doc.view == view else { return }
        let header = Header(
            client: doc.client, place: doc.place, badge: doc.badge, views: doc.views, places: doc.places, actions: doc.actions, menu: doc.menu)
        if self.header != header { self.header = header }
        if isDrawn != (doc.select != nil) { isDrawn = doc.select != nil }
        strips[view] = doc.strip
        if strip != doc.strip { strip = doc.strip }
        if notice != doc.notice { notice = doc.notice }
        if let known = canvases[view] { known.show(doc.canvas) } else { canvases[view] = PipelineCanvas(doc.canvas) }
        if canvas !== canvases[view] { canvas = canvases[view] }
        // Nada escolhido, ou uma caixa que esta vista não tem.
        if selection.map({ $0.node != "pipeline" && canvas?.box($0.node) == nil }) ?? true, let first = doc.select { selection = Selection(node: first.node, tab: first.tab) }
        canvas?.select(selection?.node)
        canvas?.show(replay?.nodes)
    }

    func show(_ doc: AgentDoc) { if agent != doc { agent = doc } }

    /// O painel que a escolha de agora pede; nil = nenhuma caixa escolhida.
    var panelPlace: PipelinePanel.Place? {
        selection.map { .init(view: view, node: $0.node, tab: $0.tab ?? tab(for: $0.node)) }
    }

    /// A aba que abre com uma caixa: a que a pessoa deixou nela, ou a primeira dela. As que existem quem diz é o documento do painel.
    private func tab(for id: String) -> String {
        let node = canvas?.box(id)?.node, isWaiting = node?.state == .needsYou
        if view != "where", node?.state == .building { return "build" }
        if let left = left["\(view)/\(id)"], left.wasWaiting || !isWaiting { return left.tab }  // o que chegou depois vem primeiro
        if id == "pipeline" || id == "start" && view != "where" { return "settings" }
        if view == "where" { return "plan" }
        if node?.shape == .tile { return "arrives" }
        return isWaiting ? "fix" : "data"
    }

    /// Antes de sair de uma caixa.
    private func remember() {
        guard let selection, let tab = selection.tab, tab != "build" else { return }
        left["\(view)/\(selection.node)"] = (tab, canvas?.box(selection.node)?.node.state == .needsYou)
    }

    func gone() { isGone = true }

    /// O serviço voltou: o que passou enquanto ele estava fora não vale mais.
    func forgetPulses() {
        travel.values.forEach { $0.cancel() }
        travel = [:]
        last = nil
    }

    // MARK: O que a pessoa faz

    /// `true` = outra vista, e os documentos a acompanhar mudam.
    @discardableResult func open(view: String) -> Bool {
        guard self.view != view else { return false }
        remember()
        let old = self.view
        canvas?.letGo()
        stopReplay()
        self.view = view
        // A caixa vai junto; as abas da outra vista são outras.
        selection = selection.map { mine in
            defer { picks[old] = mine }
            return picks[view].flatMap { $0.node == mine.node ? $0 : nil } ?? Selection(node: mine.node)
        }
        canvas = canvases[view]
        strip = strips[view]
        canvas?.select(selection?.node)
        return true
    }

    func select(_ node: String, tab: String? = nil, run: Int? = nil) {
        remember()
        let next = Selection(node: node, tab: tab ?? self.tab(for: node), run: run)
        if selection != next { selection = next }
        canvas?.select(node)
    }

    func clearSelection() {
        remember()
        selection = nil
        canvas?.select(nil)
    }

    func showAll(_ list: String) { opened.insert(list) }

    // MARK: "Watch it being built"

    /// Toca por cima do desenho de agora e volta para ele. Só isto pinta algo que não está acontecendo, e só quando a pessoa pede.
    func play(_ build: BuildDoc) {
        stopReplay()
        guard canvas != nil, !build.frames.isEmpty else { return }
        replay = PipelineReplay()
        canvas?.show([:])
        playing = Task { [weak self] in
            var now = 0.0
            for frame in build.frames {
                if frame.time > now {
                    try? await Task.sleep(for: .seconds(frame.time - now))
                    now = frame.time
                }
                guard !Task.isCancelled, let self else { return }
                replay?.add(frame)
                canvas?.show(replay?.nodes)
            }
            if build.seconds > now { try? await Task.sleep(for: .seconds(build.seconds - now)) }
            if !Task.isCancelled { self?.stopReplay() }
        }
    }

    func stopReplay() {
        playing?.cancel()
        playing = nil
        guard replay != nil else { return }
        replay = nil
        canvas?.show(nil)
    }

    func toggleHold() {
        isHeld.toggle()
        if isHeld { forgetPulses() }
    }

    // MARK: Um evento ao vivo

    /// Quanto do caminho já passou quando a caixa da frente acende e o trecho seguinte sai.
    static let handOver = 0.86

    /// Acende o app, corre pelo fio, acende o serviço e cada caixa por onde o evento passou. Só um evento de verdade chama isto.
    func pulse(_ pulse: PulseDoc) {
        guard !isHeld else { return }
        if last != pulse { last = pulse }
        guard let canvas, let first = canvas.doc.pulses[pulse.source], canvas.motion?.isSeen ?? true else { return }
        canvas.light(pulse.source)
        let service = first.path.last.flatMap(canvas.service(touching:))
        var legs = [(path: first.path, milliseconds: first.milliseconds, lights: service?.id)]
        legs += (service.flatMap { canvas.doc.flow[$0.id] } ?? []).map { ($0.path, $0.milliseconds, $0.flash) }
        trips += 1
        let trip = trips
        let color = PipelineMotionView.color(first.color)
        travel[trip] = Task { [weak self, weak canvas] in
            defer { self?.travel[trip] = nil }
            for leg in legs {
                canvas?.motion?.travel(leg.path, color: color, milliseconds: leg.milliseconds)
                try? await Task.sleep(for: .milliseconds(leg.milliseconds * Self.handOver))
                if Task.isCancelled { return }
                if let id = leg.lights { canvas?.light(id) }
            }
        }
    }
}
