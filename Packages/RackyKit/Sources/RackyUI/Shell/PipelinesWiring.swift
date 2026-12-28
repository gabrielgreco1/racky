import RackyCore
import RackyPlatform
import RackyProtocol
import RackyStore
import AppKit
import Foundation

extension AppEnvironment {
    /// Liga as telas de Pipelines ao app: página do centro, confirmação, avisos, navegador e as ações `pipelines.*`.
    func wirePipelines() {
        sidebar.pipelines = pipelines
        statusBar.pipelines = { [pipelines] in pipelines.home?.status }
        pipelines.showPage = { [computers, sidebar] page in
            sidebar.setInbox(open: false)
            computers.show(page)
        }
        pipelines.openWeb = { NSWorkspace.shared.open($0) }
        pipelines.say = { [toasts] text in _ = toasts.show(kind: .success, title: text) }
        pipelines.warn = { [toasts] text in _ = toasts.show(kind: .error, title: text, duration: Self.pipelineRefusal) }
        pipelines.copy = { text in
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        }
        pipelines.present = { [pipelines] sheet in pipelines.show(sheet) }
        pipelines.presentSheet = { [overlays, pipelines] in OverlaySpec.pipelineSheet(pipelines).map { overlays.present($0) } ?? false }
        pipelines.closeSheet = { [overlays] in if let top = overlays.top?.spec.name, OverlaySpec.pipelineSheets.contains(top) { overlays.dismiss() } }
        pipelines.presentAsk = { [overlays] model in overlays.present(.confirmation(model)) }
        pipelines.closeAsk = { [overlays] in overlays.dismiss() }
        pipelines.refusesApprovals = automationEnabled && !isRehearsal
        // Num ensaio o centro de notificações pode ser o de verdade, e a pergunta do macOS apareceria para quem usa o Mac.
        if !isRehearsal { pipelines.approved = { [weak self] in Task { await self?.askToNotifyOnce() } } }
        if let system = rehearsalSystem {
            pipelines.openWeb = { _ = system.openDefault($0) }
            pipelineWindow.openURL = system.openDefault
        }
        if isRehearsal {
            let hands = RehearsalHands(elements: elements)
            surface.hands = hands
            lifecycle.applyActivationPolicy = { _ in }
            SignInWindow.isOutOfSight = true
            do { try hands.register(in: registry) } catch { LogFacade(.app, category: "pipelines").publicError("duplicate rehearsal registration") }
        }
        let root = StorePaths.default(environment: environmentVariables).root
        pipelines.hasLog = { PipelineServer.log(in: root) != nil }
        pipelines.openLog = { [weak self] in
            guard let self, let log = PipelineServer.log(in: root) else { return }
            _ = try await openIn?.openFile(log, target: nil)
        }
        do { try pipelines.register(in: registry) } catch { LogFacade(.app, category: "pipelines").publicError("duplicate pipelines registration") }
        attachPipelineExamples()
    }

    /// Uma recusa de Pipelines é uma frase para ler, sem nada para fazer nela: sai sozinha.
    static let pipelineRefusal = 8.0

    /// Quem acabou de ligar ou aprovar um pipeline quer saber quando ele parar. O macOS só pergunta uma vez: já respondido, nada acontece.
    private func askToNotifyOnce() async {
        guard await attention?.notificationCenter.authorization() == .notDetermined else { return }
        await settings.requestNotificationAuthorization()
    }

    /// O app dirigido por quem o desenvolve, numa casa de mentira: o "sim" também é de mentira, e nada abre nem aparece neste Mac. Quem está usando o
    /// Mac tomaria a janela pelo Racky dele.
    var isRehearsal: Bool { Self.isRehearsal(environmentVariables, automation: automationEnabled, userHome: userHome) }
    /// Nunca sobre a pasta de dados de verdade: um agente com um terminal podia abrir o app assim e responder "sim" pela pessoa.
    static func isRehearsal(_ environment: [String: String], automation: Bool, userHome: UserHome) -> Bool {
        let place = { (paths: StorePaths) in paths.root.resolvingSymlinksInPath().standardizedFileURL.path.lowercased() }
        return automation && environment["RACKY_CONTROL_DEV"] == "1" && userHome.isRedirected && place(.default(environment: environment)) != place(.default(environment: [:]))
    }
    var rehearsalSystem: OpenInSystem? { isRehearsal ? userHome.programs.map { .pretend($0.appendingPathComponent("open")) } : nil }

    /// Só em desenvolvimento, numa casa de mentira: as telas sobre os documentos de exemplo. `python3 -m fixtures.serve --live` escreve a porta e a
    /// chave dele, e `RACKY_PIPELINES_EXAMPLES=<porta>:<chave>` as usa no lugar do serviço de verdade.
    private func attachPipelineExamples() {
        guard environmentVariables["RACKY_CONTROL_DEV"] == "1", userHome.isRedirected else { return }
        let parts = (environmentVariables["RACKY_PIPELINES_EXAMPLES"] ?? "").split(separator: ":", maxSplits: 1).map(String.init)
        guard parts.count == 2, let port = Int(parts[0]) else { return }
        pipelines.attach(PipelineClient { PipelineEndpoint(port: port, key: parts[1]) })
    }
}
