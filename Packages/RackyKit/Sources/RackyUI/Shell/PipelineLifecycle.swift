import RackyCore
import RackyPlatform
import RackyProtocol
import AppKit
import Foundation

/// Um pipeline deste Mac só roda com o Racky aberto: ele conta como trabalho vivo, e o app se oferece para abrir junto com o Mac.
extension AppEnvironment {
    private static let loginOfferKey = "openAtLogin.offered"

    func wirePipelineLifecycle() {
        pipelines.onHome = { [weak self] home in
            guard let self else { return }
            lifecycle.update(pipelines: home.here)
            guard !home.here.isEmpty else { return }
            Task { await self.offerOpenAtLogin() }
        }
        do {
            try registry.register(.dialogQuitNow) { [unowned self] _ in lifecycle.choose(.quit); return nil }
            try registry.register(.dialogOpenAtLoginConfirm) { [unowned self] _ in
                overlays.dismiss(.action)
                try openAtLogin()
                return nil
            }
            try registry.register(.dialogOpenAtLoginCancel) { [unowned self] _ in overlays.dismiss(.action); return nil }
        } catch { LogFacade(.app, category: "pipelines").publicError("duplicate lifecycle registration") }
    }

    /// O app instalado, numa sessão normal. Automação, testes e cópias de desenvolvimento nunca mexem nos Itens de Início.
    static func makeLoginItem(environment: [String: String], storeRoot: URL) -> (any BackgroundAgentService)? {
        environment["RACKY_LAUNCHD"] == "1" || makeBackgroundAgent(environment: environment, storeRoot: storeRoot) == nil ? nil : SMLoginItemService()
    }

    /// Uma vez na vida, quando o primeiro liga. Com outra janela por cima, fica para o próximo sinal dos pipelines.
    func offerOpenAtLogin() async {
        guard !lifecycle.isBackgroundOnly, !offeringLogin, let item = loginItem, item.status != .enabled, let store else { return }
        offeringLogin = true
        defer { offeringLogin = false }
        guard (try? await store.uiState(Self.loginOfferKey, as: Bool.self)) != true, overlays.present(.confirmation(.openAtLogin())) else { return }
        try? await store.setUIState(Self.loginOfferKey, true)
    }

    private func openAtLogin() throws {
        guard let loginItem else { return }
        do { try loginItem.register() } catch where loginItem.status != .requiresApproval {
            throw ActionError.failed(.dialogOpenAtLoginConfirm, message: String(localized: "macOS did not allow it. Add Racky in System Settings, General, Login Items.", bundle: .module))
        }
        if loginItem.status == .requiresApproval { loginItem.openLoginItemsSettings() }
    }

    /// Mostra a janela, também quando o Racky só estava na barra de menus.
    func comeForward() {
        if lifecycle.isBackgroundOnly { lifecycle.leaveBackground() }
        NSApp?.activate()
    }
}
