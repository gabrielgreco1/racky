import RackyDesignSystem
import RackyPlatform
import RackyProtocol
import SwiftUI

/// "Confirm on this Mac" (03 §16.3.1): o que a página web pediu, as linhas do serviço, e depois Touch ID ou a senha.
@MainActor
final class MacConfirmation {
    static let overlayName = "confirmOnMac"
    /// O overlay ou o macOS não puderam perguntar. A frase vai para a página.
    enum Trouble: Error { case busy, noPassword }

    private let overlays: OverlayRouter
    /// Trocado nos testes: nenhum deles pede a senha do Mac.
    var owner: OwnerCheck
    private var click: CheckedContinuation<Bool, Never>?
    /// O pedido da vez: a tela do anterior ainda está sumindo quando o seguinte aparece.
    private var turn = 0

    init(overlays: OverlayRouter, owner: OwnerCheck) { self.overlays = overlays; self.owner = owner }

    func register(in registry: ActionRegistry) throws {
        try registry.register(.dialogConfirmOnMacCancel) { [weak self] _ in self?.clicked(false); return nil }
        try registry.register(.dialogConfirmOnMacConfirm) { [weak self] _ in self?.clicked(true); return nil }
    }

    /// Uma por vez: quem pergunta garante. Cancelada, fecha o overlay ou o diálogo do macOS.
    func ask(title: String, lines: [String]) async throws -> Bool {
        guard click == nil else { throw Trouble.busy }
        turn += 1
        let mine = turn
        let spec = OverlaySpec(
            name: Self.overlayName, id: .overlayConfirmOnMac, width: DS.Layout.confirmationWidth, cancelAction: .dialogConfirmOnMacCancel,
            dismissOnScrim: { false },
            // Fechado por outro caminho (⌘Q, `dismissAll`): vale um não.
            content: { [weak self] in AnyView(MacConfirmView(title: title, lines: lines).onDisappear { if self?.turn == mine { self?.clicked(false) } }) })
        guard overlays.present(spec) else { throw Trouble.busy }
        let wants = await withTaskCancellationHandler {
            await withCheckedContinuation { click = $0; if Task.isCancelled { clicked(false) } }
        } onCancel: { Task { @MainActor in if self.turn == mine { self.clicked(false) } } }
        try Task.checkCancellation()
        guard wants else { return false }
        switch await owner.ask(String(localized: "approve this from the pipelines page: \(title)", bundle: .module)) {
        case .yes: try Task.checkCancellation(); return true
        case .no: return false
        case .noPassword: throw Trouble.noPassword
        }
    }

    private func clicked(_ yes: Bool) {
        if overlays.top?.spec.name == Self.overlayName { overlays.dismiss(.action) }
        guard let click else { return }
        self.click = nil
        click.resume(returning: yes)
    }
}

private enum MacConfirmMetrics {
    /// Até 40 linhas do serviço: o cartão cabe numa janela pequena.
    static let list: CGFloat = 260
}

private struct MacConfirmView: View {
    let title: String
    let lines: [String]
    @FocusState private var onCancel: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: DSMetrics.overlayGap) {
            VStack(alignment: .leading, spacing: DS.Space.s2) {
                Text(verbatim: title)
                    .dsFont(DS.Font.dialogTitle)
                    .foregroundStyle(DS.Color.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                Text("Asked from the pipelines page in your browser.", bundle: .module)
                    .dsFont(DS.Font.dialogBody)
                    .foregroundStyle(DS.Color.textSecondary)
            }
            if !lines.isEmpty {
                ScrollView {
                    VStack(alignment: .leading, spacing: DS.Space.s2) {
                        ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                            Text(verbatim: line)
                                .dsFont(DS.Font.dialogBody)
                                .foregroundStyle(DS.Color.textPrimary)
                                .textSelection(.enabled)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .scrollBounceBehavior(.basedOnSize)
                .frame(maxHeight: MacConfirmMetrics.list)
                .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: DS.Space.s2) {
                Spacer(minLength: DS.Space.s2)
                DSButton(.dialogConfirmOnMacCancel, id: .overlayConfirmOnMacCancel, "Cancel", variant: .outline).focused($onCancel)
                DSButton(.dialogConfirmOnMacConfirm, id: .overlayConfirmOnMacConfirm, "Continue", variant: .primary)
            }
        }
        .padding(DSMetrics.overlayPadding)
        .task {
            // O pedido chega de fora, no meio do que a pessoa digita: um Return não pode aprovar.
            await Task.yield()
            onCancel = true
        }
    }
}
