import RackyCore
import RackyPlatform
import RackyProtocol
import AppKit
import Foundation

extension AppEnvironment {
    /// Monta o aviso de versão nova. Só o produto (`.app`, com `CFBundleShortVersionString` de verdade) tem versão para comparar:
    /// fora do bundle (`swift run`, testes), em instância headless e em telas de fixture o verificador nasce sem versão, e sem
    /// versão ele não fala com a rede nem anuncia nada.
    static func makeUpdates(environment: [String: String], storeRoot: URL, overlays: OverlayRouter, toasts: ToastCenter) -> UpdateController {
        let bundle = Bundle.main
        let product = bundle.bundleURL.pathExtension == "app" && environment["RACKY_TEST_HEADLESS"] != "1" && environment["RACKY_SCREEN"] == nil
        let installed = product ? InstalledVersion(bundleVersion: bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) : nil
        let checker = UpdateChecker(installed: installed, store: UpdateStateStore(url: storeRoot.appendingPathComponent("update-check.json")))
        let controller = UpdateController(checker: checker, overlays: overlays, toasts: toasts)
        // Automação (e2e, XCUITest), pasta de dados de teste e builds descartáveis não checam sozinhos: só `Check for Updates…`.
        controller.schedules = environment["RACKY_AUTOMATION"] != "1" && environment["RACKY_HOME"] == nil && !isTemporaryBundle(bundle.bundleURL)
        return controller
    }

    /// Liga o aviso ao resto do app: o toggle de Settings › General, o que o sheet diz sobre agentes vivos, copiar e abrir o
    /// navegador, o item do rodapé da sidebar e as ações `app.checkForUpdates`, `app.showUpdate` e `dialog.update.*`.
    func wireUpdates() {
        updates.automaticEnabled = { [settings] in settings.settings.general.checkForUpdates }
        updates.keepsAgentsRunning = { [settings] in settings.settings.general.keepAgentsRunning }
        updates.runningAgents = { [weak self] in self?.lifecycle.cachedCounts.agents ?? 0 }
        updates.openURL = { NSWorkspace.shared.open($0) }
        updates.copyText = { text in
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        }
        sidebar.updates = updates
        do { try updates.register(in: registry) } catch { LogFacade(.app, category: "ui").publicError("duplicate update action registration") }
    }
}
