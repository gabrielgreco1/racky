import RackyCore
import RackyProtocol
import Foundation

extension PipelinesController {
    func register(in registry: ActionRegistry) throws {
        try registry.register(.pagePipelines) { [unowned self] _ in showPage(.pipelines); return nil }
        try registry.register(.pageConnections) { [unowned self] _ in showPage(.connections); return nil }
        try registry.register(.pipelinesOpen) { [unowned self] argument in
            open(try name(argument, .pipelinesOpen))
            return nil
        }
        try registry.register(.pipelinesView) { [unowned self] argument in
            let parts = try parts(argument, 2, .pipelinesView)
            open(view: parts[1], of: parts[0])
            return nil
        }
        try registry.register(.pipelinesSelect) { [unowned self] argument in
            let parts = try parts(argument, 2, .pipelinesSelect)
            let page = page(parts[0]), before = page.panelPlace
            page.select(parts[1], tab: parts.count > 2 ? parts[2] : nil)
            // Janela baixa: a aba abre o corpo, e a mesma aba de novo o fecha.
            if parts.count > 2, page.isLow { page.isPanelOpen = page.panelPlace != before || !page.isPanelOpen }
            return nil
        }
        try registry.register(.pipelinesDo) { [unowned self] argument in
            guard let command = PipelineCommand(argument) else { throw Self.unclear(.pipelinesDo) }
            return try await press(command)
        }
        try registry.register(.pipelinesConfirm) { [unowned self] _ in try await confirm() }
        try registry.register(.pipelinesCancel) { [unowned self] _ in cancelAsk(); return nil }
        try registry.register(.pipelinesMove) { [unowned self] argument in
            let parts = try parts(argument, 4, .pipelinesMove)
            guard let x = Int(parts[2]), let y = Int(parts[3]) else { throw Self.unclear(.pipelinesMove) }
            _ = pages[parts[0]]?.canvas?.put(parts[1], at: CGPoint(x: x, y: y))
            return try await drop(parts[1], of: parts[0], sending: "move", ["x": .whole(x), "y": .whole(y)])
        }
        try registry.register(.pipelinesPlace) { [unowned self] argument in
            let parts = try parts(argument, 3, .pipelinesPlace)
            // Escolher onde um passo roda abre o plano dele no painel, que é onde está o preço e o porquê.
            page(parts[0]).select(parts[1], tab: page(parts[0]).selection?.tab ?? "plan")
            return try await drop(parts[1], of: parts[0], sending: "place.step", ["runs": .text(parts[2]), "why": .text("")])
        }
        for (id, act) in [
            (ActionID.pipelinesZoomIn, { $0.zoomStep(true) }), (.pipelinesZoomOut, { $0.zoomStep(false) }), (.pipelinesFit, { $0.fitWhole() }),
        ] as [(ActionID, (PipelineCanvas) -> Void)] {
            try registry.register(id) { [unowned self] _ in
                guard case .one(let name) = place, let canvas = pages[name]?.canvas else { throw ActionError.failed(id, message: String(localized: "Open a pipeline first.", bundle: .module)) }
                act(canvas)
                return nil
            }
        }
        try registry.register(.pipelinesToggleAgent) { [unowned self] argument in
            let page = page(try name(argument, .pipelinesToggleAgent))
            page.isAgentOpen.toggle()
            return nil
        }
        try registry.register(.pipelinesTogglePanel) { [unowned self] argument in
            let page = page(try name(argument, .pipelinesTogglePanel))
            page.isPanelOpen.toggle()
            return nil
        }
        try registry.register(.pipelinesMore) { [unowned self] argument in
            try await list(try name(argument, .pipelinesMore))
            return nil
        }
        try registry.register(.pipelinesRow) { [unowned self] argument in
            let (name, key) = try pair(argument, .pipelinesRow)
            page(name).panel.choose(row: key)
            return nil
        }
        try registry.register(.pipelinesFile) { [unowned self] argument in
            let (name, path) = try pair(argument, .pipelinesFile), page = page(name)
            if case .code = page.panel.doc?.body { page.panel.choose(file: path); return nil }
            guard let node = page.selection?.node else { return nil }
            page.panel.open(with: path)
            page.select(node, tab: "code")
            return nil
        }
        try registry.register(.pipelinesSetting) { [unowned self] argument in
            let parts = try parts(argument, 4, .pipelinesSetting), value = parts.dropFirst(3).joined(separator: "|")
            guard let value = try? JSONDecoder().decode(DocValue.self, from: Data(value.utf8)) else { throw Self.unclear(.pipelinesSetting) }
            drafts.set(parts[2], to: value, of: parts[1], in: parts[0])
            return nil
        }
        try registry.register(.pipelinesAsk) { [unowned self] argument in
            let parts = try parts(argument, 1, .pipelinesAsk)
            return try await ask(parts[0], parts.count > 1 ? parts.dropFirst().joined(separator: "|") : nil)
        }
        try registry.register(.pipelinesAnswer) { [unowned self] argument in
            let parts = try parts(argument, 2, .pipelinesAnswer)
            return try await answer(parts[1], of: parts[0], parts.count > 2 ? parts.dropFirst(2).joined(separator: "|") : nil)
        }
        try registry.register(.pipelinesShowAll) { [unowned self] argument in
            let (name, list) = try pair(argument, .pipelinesShowAll)
            page(name).showAll(list)
            return nil
        }
        try registry.register(.pipelinesAdd) { [unowned self] argument in
            guard let command = PipelineCommand(argument) else { throw Self.unclear(.pipelinesAdd) }
            return try await add(command)
        }
        try registry.register(.pipelinesCreate) { [unowned self] _ in try await create() }
        try registry.register(.pipelinesBuild) { [unowned self] _ in try await buildConnector() }
        try registry.register(.pipelinesChoose) { [unowned self] argument in
            let (field, value) = try pair(argument, .pipelinesChoose)
            switch field {
            case "place": drafts.new.place = value
            case "agent": drafts.new.agent = value
            case "client": drafts.new.client = drafts.new.client == value ? "" : value
            case "pipeline": drafts.connector.pipeline = value
            default: throw Self.unclear(.pipelinesChoose)
            }
            return nil
        }
        try registry.register(.pipelinesCloseSheet) { [unowned self] _ in leaveSheet(); return nil }
        try registry.register(.pipelinesCopyCode) { [unowned self] _ in copyCode(); return nil }
        try registry.register(.pipelinesRetry) { [unowned self] _ in await retry(); return nil }
        try registry.register(.pipelinesOpenLog) { [unowned self] _ in try await openLog(); return nil }
    }

    /// Só a automação chega aqui: os botões mandam o argumento inteiro.
    private static func unclear(_ id: ActionID) -> ActionError { .failed(id, message: String(localized: "Racky could not read that request.", bundle: .module)) }

    private func list(_ name: String) async throws {
        do { try await page(name).panel.more() } catch let problem as PipelineProblem { throw ActionError.failed(.pipelinesMore, message: problem.text) }
    }

    /// O primeiro pedaço é o nome; o resto vai inteiro, mesmo com um traço no meio.
    private func pair(_ argument: ActionArgument, _ id: ActionID) throws -> (String, String) {
        let parts = try parts(argument, 2, id)
        return (parts[0], parts.dropFirst().joined(separator: "|"))
    }

    private func name(_ argument: ActionArgument, _ id: ActionID) throws -> String {
        if let name = argument.value, !name.isEmpty { return name }
        guard case .one(let name) = place else { throw Self.unclear(id) }
        return name
    }

    private func parts(_ argument: ActionArgument, _ least: Int, _ id: ActionID) throws -> [String] {
        let parts = (argument.value ?? "").split(separator: "|", omittingEmptySubsequences: false).map(String.init)
        guard parts.count >= least, parts.prefix(least).allSatisfy({ !$0.isEmpty }) else { throw Self.unclear(id) }
        return parts
    }
}
