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
        pipelines.warn = { [toasts] text in _ = toasts.show(kind: .error, title: text) }
        pipelines.copy = { text in
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        }
        pipelines.present = { [pipelines] sheet in pipelines.show(sheet) }
        pipelines.presentSheet = { [overlays, pipelines] in OverlaySpec.pipelineSheet(pipelines).map { overlays.present($0) } ?? false }
        pipelines.closeSheet = { [overlays] in if let top = overlays.top?.spec.name, OverlaySpec.pipelineSheets.contains(top) { overlays.dismiss() } }
        pipelines.presentAsk = { [overlays] model in overlays.present(.confirmation(model)) }
        pipelines.closeAsk = { [overlays] in overlays.dismiss() }
        pipelines.refusesApprovals = automationEnabled && !(environmentVariables["RACKY_CONTROL_DEV"] == "1" && userHome.isRedirected)
        pipelines.openLog = { [weak self] in
            guard let self else { return }
            let log = StorePaths.default(environment: environmentVariables).root.appendingPathComponent("pipelines/service.log")
            _ = try await openIn?.openFile(log, target: nil)
        }
        do { try pipelines.register(in: registry) } catch { LogFacade(.app, category: "pipelines").publicError("duplicate pipelines registration") }
        attachPipelineExamples()
    }

    /// Só em desenvolvimento, numa casa de mentira: as telas sobre os documentos de exemplo. `python3 -m fixtures.serve --live` escreve a porta e a
    /// chave dele, e `RACKY_PIPELINES_EXAMPLES=<porta>:<chave>` as usa no lugar do serviço de verdade.
    private func attachPipelineExamples() {
        guard environmentVariables["RACKY_CONTROL_DEV"] == "1", userHome.isRedirected else { return }
        let parts = (environmentVariables["RACKY_PIPELINES_EXAMPLES"] ?? "").split(separator: ":", maxSplits: 1).map(String.init)
        guard parts.count == 2, let port = Int(parts[0]) else { return }
        pipelines.attach(PipelineClient { PipelineEndpoint(port: port, key: parts[1]) })
    }
}
