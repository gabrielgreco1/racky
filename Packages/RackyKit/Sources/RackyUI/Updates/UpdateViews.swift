import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

enum UpdateMetrics {
    static let noticeIcon: CGFloat = 13
    static let notesMaxHeight: CGFloat = 168
}

/// O aviso no rodapé da sidebar: neutro e pequeno (o azul claro é só do que pede uma ação sobre um agente; uma versão nova
/// não é isso). Não pisca, não tem ponto, não abre nada sozinho: o clique abre o sheet.
struct UpdateNoticeButton: View {
    let controller: UpdateController

    var body: some View {
        if let release = controller.notice {
            ActionButton(.appShowUpdate, id: .sidebarFooterUpdate, tooltip: String(localized: "Racky \(release.version.description) is available", bundle: .module)) {
                HStack(spacing: DS.Space.s1_5) {
                    Image(systemName: "arrow.down.circle").font(.system(size: UpdateMetrics.noticeIcon))
                    Text("Update available", bundle: .module).dsFont(DS.Font.label)
                }
                .foregroundStyle(DS.Color.textSecondary)
                .lineLimit(1)
                .padding(.horizontal, DS.Space.s1)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
        }
    }
}

/// O sheet da versão nova (overlay de 512 pt): versão, título e notas da release, o comando do instalador com `Copy`, a página
/// da release, o que esperar dos agentes e terminais durante a atualização e `Skip This Version`.
struct UpdateSheetContent: View {
    let model: UpdateSheetModel

    var body: some View {
        VStack(alignment: .leading, spacing: DSMetrics.overlayGap) {
            header
            notes
            command
            expectation
            HStack(spacing: DS.Space.s2) {
                DSButton(.dialogUpdateSkip, id: .overlayUpdateSkip, "Skip This Version", variant: .ghost)
                Spacer(minLength: DS.Space.s2)
                DSButton(.dialogUpdateOpenRelease, id: .overlayUpdateOpenRelease, "Open Release Page", variant: .outline)
                DSButton(.dialogUpdateClose, id: .overlayUpdateClose, "Not Now", variant: .outline)
            }
        }
        .padding(DSMetrics.overlayPadding)
    }

    private var header: some View {
        HStack(alignment: .top, spacing: DS.Space.s3) {
            Image(systemName: "arrow.down.circle")
                .font(.system(size: DSMetrics.confirmationIcon))
                .foregroundStyle(DS.Color.textPrimary)
                .frame(width: DSMetrics.confirmationTile, height: DSMetrics.confirmationTile)
                .background(RoundedRectangle(cornerRadius: DS.Radius.card).fill(DS.Color.secondary))
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: DS.Space.s0_5) {
                Text("Racky \(model.release.version.description) is available", bundle: .module)
                    .dsFont(DS.Font.dialogTitle)
                    .foregroundStyle(DS.Color.textPrimary)
                    .accessibilityAddTraits(.isHeader)
                Text("You have \(model.installed).", bundle: .module)
                    .dsFont(DS.Font.dialogBody)
                    .foregroundStyle(DS.Color.textSecondary)
            }
        }
    }

    /// Título e notas da release, em texto puro. Notas longas rolam dentro de uma altura fixa: o sheet não cresce com elas.
    @ViewBuilder private var notes: some View {
        VStack(alignment: .leading, spacing: DS.Space.s1_5) {
            Text(verbatim: model.release.title)
                .dsFont(DS.Font.bodyStrong)
                .foregroundStyle(DS.Color.textPrimary)
                .lineLimit(2)
            if model.release.notes.isEmpty {
                Text("This release has no notes.", bundle: .module).dsFont(DS.Font.body).foregroundStyle(DS.Color.textTertiary)
            } else {
                ScrollView(.vertical) {
                    Text(verbatim: model.release.notes)
                        .dsFont(DS.Font.body)
                        .foregroundStyle(DS.Color.textSecondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
                .frame(maxHeight: UpdateMetrics.notesMaxHeight)
                .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var command: some View {
        VStack(alignment: .leading, spacing: DS.Space.s1_5) {
            Text("Update from Terminal", bundle: .module).dsFont(DS.Font.bodyStrong).foregroundStyle(DS.Color.textPrimary)
            HStack(alignment: .center, spacing: DS.Space.s2) {
                Text(verbatim: UpdateSource.installCommand)
                    .dsFont(DS.Font.monoCell)
                    .foregroundStyle(DS.Color.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, DS.Space.s2)
                    .padding(.vertical, DS.Space.s1_5)
                    .background(RoundedRectangle(cornerRadius: DS.Radius.control).fill(DS.Color.secondary))
                    .overlay(RoundedRectangle(cornerRadius: DS.Radius.control).strokeBorder(DS.Color.border, lineWidth: DSMetrics.hairline))
                // O catálogo já tem "Copy…" e o Xcode recusa duas chaves com o mesmo símbolo: o texto vem de `String(localized:)`.
                DSButton(
                    .dialogUpdateCopyCommand, id: .overlayUpdateCopyCommand, LocalizedStringKey(String(localized: "Copy", bundle: .module)),
                    variant: .primary, symbol: "doc.on.doc")
                    .keyboardShortcut(.defaultAction)
            }
            Text("It downloads the new version, checks its SHA-256, installs it in Applications and opens it.", bundle: .module)
                .dsFont(DS.Font.small)
                .foregroundStyle(DS.Color.textTertiary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    /// O que acontece com o que está rodando. As frases seguem o código: `QuitPolicy` (o Quit que o instalador pede), o daemon
    /// que segue com os terminais e é adotado pela versão nova (`BackgroundAgentHost`, `DaemonUpgradePolicy`) e as VMs dos
    /// computadores, que vivem no processo do app e param com ele (`AppEnvironment.tearDownComputers`).
    @ViewBuilder private var expectation: some View {
        VStack(alignment: .leading, spacing: DS.Space.s1_5) {
            Text(verbatim: UpdateExpectation.sentence(keepsAgentsRunning: model.keepsAgentsRunning))
                .dsFont(DS.Font.small)
                .foregroundStyle(DS.Color.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            if let step = UpdateExpectation.quitStep(keepsAgentsRunning: model.keepsAgentsRunning, runningAgents: model.runningAgents) {
                Text(verbatim: step)
                    .dsFont(DS.Font.small)
                    .foregroundStyle(DS.Color.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

/// O que o usuário pode esperar dos agentes, terminais e computadores quando atualiza.
enum UpdateExpectation {
    static func sentence(keepsAgentsRunning: Bool) -> String {
        keepsAgentsRunning
            ? String(localized: "Agents and terminals keep running in the background during the update and come back when Racky reopens; computers stop when Racky quits.", bundle: .module)
            : String(localized: "Updating quits Racky, and with \"Keep agents running when you quit\" turned off that stops your agents and terminals; computers stop too.", bundle: .module)
    }

    /// Com agentes vivos e "Keep agents running" ligado, o Quit que o instalador pede deixa o app em segundo plano (ou pergunta)
    /// e o processo não sai: o instalador espera 30 s e para com "Racky is still open". Só `Quit Racky Completely` encerra o
    /// processo deixando os agentes.
    static func quitStep(keepsAgentsRunning: Bool, runningAgents: Int) -> String? {
        guard keepsAgentsRunning, runningAgents > 0 else { return nil }
        return runningAgents == 1
            ? String(localized: "1 agent is running: first choose Quit Racky Completely from the Racky icon in the menu bar. A normal quit keeps Racky open in the background and the installer stops with \"Racky is still open\".", bundle: .module)
            : String(localized: "\(runningAgents) agents are running: first choose Quit Racky Completely from the Racky icon in the menu bar. A normal quit keeps Racky open in the background and the installer stops with \"Racky is still open\".", bundle: .module)
    }
}
