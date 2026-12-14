import AppKit
import Observation
import RackyDesignSystem
import RackyProtocol
import RackyStore
import SwiftUI

/// Avisos do banco (AR-331, `window.databaseBanner`, 03 §1.4): o que o boot recuperou (`openNotices`) e o que aconteceu depois
/// (`noticeUpdates`: dano em execução, conferência depois do boot, backup pulado por falta de disco). Mostra o mais novo; os que
/// só informam fecham no ✕, os de estado (somente leitura) ficam enquanto o estado vale.
@MainActor @Observable
final class StoreNoticeModel {
    private(set) var notices: [StoreNotice] = []
    @ObservationIgnored private var listening: Task<Void, Never>?
    @ObservationIgnored private var registered = false
    @ObservationIgnored var reveal: @MainActor (URL) -> Void = { NSWorkspace.shared.activateFileViewerSelecting([$0]) }

    var current: StoreNotice? { notices.last }

    /// Liga ao store aberto: os avisos do boot na hora e os seguintes conforme chegam.
    func attach(_ store: RackyStore, registry: ActionRegistry) {
        for notice in store.openNotices { show(notice) }
        let updates = store.noticeUpdates
        listening?.cancel()
        listening = Task { [weak self] in
            for await notice in updates { self?.show(notice) }
        }
        register(registry)
    }

    func show(_ notice: StoreNotice) {
        notices.removeAll { $0 == notice }
        notices.append(notice)
    }

    func dismissCurrent() {
        guard let current, Self.isDismissable(current) else { return }
        notices.removeLast()
    }

    static func isDismissable(_ notice: StoreNotice) -> Bool {
        switch notice {
        case .restoredFromBackup, .recoveredEmpty, .backupSkippedLowDisk: true
        case .newerDatabase, .migrationFailed, .runtimeCorruption: false
        }
    }

    static func corruptPath(_ notice: StoreNotice) -> URL? {
        switch notice {
        case .restoredFromBackup(_, let path), .recoveredEmpty(let path): path
        default: nil
        }
    }

    static func text(_ notice: StoreNotice) -> String {
        switch notice {
        case .restoredFromBackup(let date, _):
            let day = date.formatted(.dateTime.year().month(.wide).day())
            return String(localized: "Restored from the backup of \(day).", bundle: .module)
        case .recoveredEmpty:
            return String(localized: "The database was damaged and no backup was available. Started with an empty workspace.", bundle: .module)
        case .newerDatabase:
            return String(localized: "Database was created by a newer Racky.", bundle: .module)
        case .migrationFailed:
            return String(localized: "The database could not be upgraded. Racky is running in read-only mode.", bundle: .module)
        case .runtimeCorruption:
            return String(localized: "The database was damaged while running. Changes are not being saved.", bundle: .module)
        case .backupSkippedLowDisk:
            return String(localized: "Racky skipped its backup because the disk is almost full.", bundle: .module)
        }
    }

    private func register(_ registry: ActionRegistry) {
        guard !registered else { return }
        registered = true
        try? registry.register(.appRevealCorruptFile, enablement: { [weak self] in
            self?.current.flatMap(Self.corruptPath) == nil ? .disabled(reason: "No corrupt file to show") : .enabled
        }) { [weak self] _ in
            guard let self, let url = current.flatMap(Self.corruptPath) else { return "none" }
            reveal(url)
            return url.path
        }
        try? registry.register(.appDismissDatabaseNotice, enablement: { [weak self] in
            self?.current.map(Self.isDismissable) == true ? .enabled : .disabled(reason: "Nothing to dismiss")
        }) { [weak self] _ in
            self?.dismissCurrent()
            return "dismissed"
        }
    }
}

/// A faixa: ícone, frase e a ação do aviso; calma (fundo `chrome`, texto secundário), no topo do centro.
struct StoreNoticeBanner: View {
    let model: StoreNoticeModel

    var body: some View {
        if let notice = model.current {
            HStack(spacing: DS.Space.s2) {
                Image(systemName: "externaldrive.badge.exclamationmark")
                    .foregroundStyle(DS.Color.textTertiary)
                    .accessibilityHidden(true)
                Text(verbatim: StoreNoticeModel.text(notice))
                    .dsFont(DS.Font.small)
                    .foregroundStyle(DS.Color.textSecondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
                Spacer(minLength: DS.Space.s2)
                if StoreNoticeModel.corruptPath(notice) != nil {
                    DSButton(.appRevealCorruptFile, "Reveal Corrupt File", variant: .outline, size: .xs)
                } else if !StoreNoticeModel.isDismissable(notice) {
                    DSButton(.appOpenDiagnostics, "Open Diagnostics", variant: .outline, size: .xs)
                }
                if StoreNoticeModel.isDismissable(notice) {
                    DSIconButton(.appDismissDatabaseNotice, symbol: "xmark", name: String(localized: "Dismiss", bundle: .module))
                }
            }
            .padding(.horizontal, DS.Space.s3)
            .frame(height: PaneMetrics.banner)
            .frame(maxWidth: .infinity)
            .background(DS.Color.chrome)
            .overlay(alignment: .bottom) { DS.Color.border.frame(height: PaneMetrics.separator) }
            .a11y(.windowDatabaseBanner, kind: "container", label: StoreNoticeModel.text(notice))
        }
    }
}
