import RackyCore
import RackyDesignSystem
import RackyProtocol
import Foundation
import Observation
import SwiftUI

/// O que o sheet da versão nova mostra. Só dados: a view não lê o controlador (snapshots e previews montam um destes).
struct UpdateSheetModel: Equatable {
    var release: AppRelease
    /// Versão deste build (`0.2.0`).
    var installed: String
    /// Settings › General › "Keep agents running when you quit": decide o que acontece com os terminais quando o instalador fecha o app.
    var keepsAgentsRunning = true
    /// Agentes vivos agora. Com algum vivo, o Quit comum não encerra o processo (fica em segundo plano) e o instalador desiste.
    var runningAgents = 0
}

/// Aviso de versão nova: o item discreto do rodapé da sidebar, o sheet e `Check for Updates…`.
///
/// A checagem é do `UpdateChecker` (RackyCore). Aqui ficam o relógio (pouco depois de abrir e uma vez por dia), o que a UI
/// mostra e as ações. O app nunca se substitui nem baixa nada: o sheet entrega o comando do instalador e a página da release.
@MainActor @Observable
final class UpdateController {
    /// Release anunciada no rodapé da sidebar: mais nova que este build e não pulada. `nil` = nenhum aviso.
    private(set) var notice: AppRelease?
    /// Checagem pedida pelo menu em curso.
    private(set) var checking = false
    /// O que o sheet aberto mostra.
    private(set) var sheet: UpdateSheetModel?

    @ObservationIgnored let checker: UpdateChecker
    @ObservationIgnored private let overlays: OverlayRouter
    @ObservationIgnored private let toasts: ToastCenter
    /// Settings › General › "Check for updates automatically". Lido a cada volta do relógio.
    @ObservationIgnored var automaticEnabled: @MainActor () -> Bool = { true }
    /// `false` em automação, pasta de dados de teste e builds descartáveis: o relógio não roda; só o menu checa.
    @ObservationIgnored var schedules = true
    @ObservationIgnored var keepsAgentsRunning: @MainActor () -> Bool = { true }
    @ObservationIgnored var runningAgents: @MainActor () -> Int = { 0 }
    @ObservationIgnored var openURL: @MainActor (URL) -> Void = { _ in }
    @ObservationIgnored var copyText: @MainActor (String) -> Void = { _ in }
    /// Espera do relógio; os testes trocam por uma que eles controlam.
    @ObservationIgnored var pause: @Sendable (Duration) async -> Void = { try? await Task.sleep(for: $0) }
    /// Depois de abrir, quanto esperar pela primeira checagem (o lançamento tem coisa mais urgente para fazer).
    @ObservationIgnored var launchDelay: Duration = .seconds(15)
    /// De quanto em quanto tempo o relógio acorda para ver se já é hora (a hora é do `UpdateChecker`, pelo relógio de parede:
    /// um Mac que dormiu dois dias checa na primeira volta depois de acordar).
    @ObservationIgnored var tick: Duration = .seconds(3600)
    @ObservationIgnored private var loop: Task<Void, Never>?

    static let overlayName = "update"

    init(checker: UpdateChecker, overlays: OverlayRouter, toasts: ToastCenter) {
        self.checker = checker
        self.overlays = overlays
        self.toasts = toasts
    }

    /// Estado fixo para previews e snapshots: o aviso aparece sem verificador nem rede.
    func preview(notice release: AppRelease?) { notice = release }

    /// Build com versão de verdade. Sem ela não há aviso, nem relógio, e `Check for Updates…` fica desabilitado com o motivo.
    var isAvailable: Bool { checker.installed != nil }

    // MARK: Relógio

    /// Mostra o aviso que já era conhecido (sem rede) e liga o relógio: uma checagem pouco depois de abrir e depois uma por dia.
    func start() {
        guard loop == nil, isAvailable else { return }
        let pause = self.pause, launchDelay = self.launchDelay, tick = self.tick
        loop = Task { [weak self] in
            await self?.refreshNotice()
            guard self?.schedules == true else { return }
            await pause(launchDelay)
            guard !Task.isCancelled else { return }
            await self?.automaticCheck(minimumAge: UpdateChecker.launchFloor)
            while !Task.isCancelled {
                await pause(tick)
                guard !Task.isCancelled, let self else { return }
                await self.automaticCheck(minimumAge: UpdateChecker.interval)
            }
        }
    }

    func stop() {
        loop?.cancel()
        loop = nil
    }

    /// Checagem do relógio: respeita o toggle, só vai à rede se for hora e nunca avisa de falha (a próxima volta tenta de novo).
    func automaticCheck(minimumAge: TimeInterval) async {
        guard isAvailable, automaticEnabled() else { return }
        _ = await checker.checkIfDue(minimumAge: minimumAge)
        await refreshNotice()
    }

    func refreshNotice() async {
        let next = await checker.notice()
        if next != notice { notice = next }
    }

    // MARK: Ações

    func register(in registry: ActionRegistry) throws {
        try registry.register(
            .appCheckForUpdates,
            enablement: { [unowned self] in
                guard isAvailable else { return .disabled(reason: String(localized: "This build has no version to compare.", bundle: .module)) }
                return checking ? .disabled(reason: String(localized: "Already checking for updates.", bundle: .module)) : .enabled
            }
        ) { [unowned self] _ in await checkNow() }
        try registry.register(
            .appShowUpdate,
            enablement: { [unowned self] in notice != nil ? .enabled : .disabled(reason: String(localized: "No update is known.", bundle: .module)) }
        ) { [unowned self] _ in
            guard let release = notice else { throw ActionError.failed(.appShowUpdate, message: String(localized: "No update is known.", bundle: .module)) }
            return present(release, from: .sidebarFooterUpdate) ? release.version.description : "busy"
        }
        try registry.register(.dialogUpdateCopyCommand) { [unowned self] _ in
            copyText(UpdateSource.installCommand)
            toasts.show(
                kind: .success, title: String(localized: "Install command copied", bundle: .module),
                detail: String(localized: "Paste it into Terminal.", bundle: .module))
            return "copied"
        }
        try registry.register(.dialogUpdateOpenRelease) { [unowned self] _ in
            guard let release = sheet?.release else { throw ActionError.failed(.dialogUpdateOpenRelease, message: "No update is open.") }
            openURL(release.pageURL)
            close()
            return release.pageURL.absoluteString
        }
        try registry.register(.dialogUpdateSkip) { [unowned self] _ in
            guard let release = sheet?.release else { throw ActionError.failed(.dialogUpdateSkip, message: "No update is open.") }
            await checker.skip(release.version)
            await refreshNotice()
            close()
            return "skipped \(release.version)"
        }
        try registry.register(.dialogUpdateClose) { [unowned self] _ in
            close()
            return nil
        }
    }

    /// `Check for Updates…`: checa na hora e sempre responde: o sheet (mesmo de uma versão pulada), "You're up to date" ou o
    /// aviso de que o GitHub não respondeu.
    func checkNow() async -> String {
        checking = true
        defer { checking = false }
        let result = await checker.check()
        await refreshNotice()
        switch result {
        case .updateAvailable(let release):
            return present(release, from: nil) ? "update \(release.version)" : "busy"
        case .upToDate:
            let version = checker.installed?.version.description ?? ""
            toasts.show(
                kind: .success, title: String(localized: "You're up to date", bundle: .module),
                detail: String(localized: "Racky \(version) is the newest version.", bundle: .module))
            return "upToDate"
        case .failed:
            toasts.show(
                kind: .warning, title: String(localized: "Couldn't check for updates", bundle: .module),
                detail: String(localized: "GitHub didn't answer. Try again in a while.", bundle: .module))
            return "failed"
        case .unavailable:
            return "unavailable"
        }
    }

    // MARK: Sheet

    func sheetModel(for release: AppRelease) -> UpdateSheetModel {
        UpdateSheetModel(
            release: release, installed: checker.installed?.version.description ?? "", keepsAgentsRunning: keepsAgentsRunning(),
            runningAgents: runningAgents())
    }

    /// Abre o sheet. Já aberto, só troca o conteúdo. `false` = há dois overlays na frente (o usuário está no meio de outra coisa).
    @discardableResult
    private func present(_ release: AppRelease, from origin: A11yID?) -> Bool {
        sheet = sheetModel(for: release)
        if overlays.live.contains(where: { $0.spec.name == Self.overlayName }) { return true }
        let spec = OverlaySpec(name: Self.overlayName, id: .overlayUpdate, width: DS.Layout.dialogWidth, cancelAction: .dialogUpdateClose) { [weak self] in
            AnyView(UpdateSheetHost(controller: self))
        }
        guard overlays.present(spec, from: origin) else {
            sheet = nil
            return false
        }
        return true
    }

    private func close() {
        if overlays.top?.spec.name == Self.overlayName { overlays.dismiss(.action) }
        sheet = nil
    }
}

/// Conteúdo do overlay ligado ao controlador (o cartão segue a animação de saída mesmo depois de `sheet` virar `nil`).
private struct UpdateSheetHost: View {
    weak var controller: UpdateController?
    @State private var last: UpdateSheetModel?

    var body: some View {
        let model = controller?.sheet ?? last
        Group {
            if let model { UpdateSheetContent(model: model) }
        }
        .onChange(of: controller?.sheet, initial: true) { _, new in
            if let new { last = new }
        }
    }
}
