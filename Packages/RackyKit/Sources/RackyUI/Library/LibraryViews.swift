import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI

enum LibraryMetrics {
    static let listWidth: CGFloat = 320
    static let rowHeight: CGFloat = 48
    static let logo: CGFloat = 16
    static let chipLogo: CGFloat = 10
    static let metaLabel: CGFloat = 96
    static let separator: CGFloat = 1
    static let detailMaxWidth: CGFloat = 720
    static let codeMinHeight: CGFloat = 160
    static let dot: CGFloat = 6
    /// Logo de ferramenta que não carrega o item (aceso = carrega).
    static let unlitOpacity: Double = 0.16
}

extension LibraryClient {
    var agentKind: DSAgentKind {
        switch self {
        case .claude: .claude
        case .codex: .codex
        case .opencode: .opencode
        }
    }
}

extension LibraryTool {
    var agentKind: DSAgentKind {
        switch self {
        case .claude: .claude
        case .codex: .codex
        case .cursor: .cursor
        case .opencode: .opencode
        }
    }
}

/// Os quatro logos de ferramenta, acesos os que carregam o item.
struct LibraryToolMarks: View {
    let reach: [LibraryTool]
    var size: CGFloat = LibraryMetrics.chipLogo

    var body: some View {
        HStack(spacing: DS.Space.s1) {
            ForEach(LibraryTool.allCases, id: \.rawValue) { tool in
                DSAgentLogo(tool.agentKind, size: size).saturation(reach.contains(tool) ? 1 : 0)
                    .opacity(reach.contains(tool) ? 1 : LibraryMetrics.unlitOpacity)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: reach.map(\.displayName).joined(separator: ", ")))
    }
}

enum LibraryPathFormat {
    /// `~/.claude/skills/x` em vez do caminho inteiro.
    static func short(_ path: String) -> String {
        let home = NSHomeDirectory()
        return path.hasPrefix(home + "/") ? "~" + path.dropFirst(home.count) : path
    }

    /// A pasta da tabela onde o caminho está (`~/.codex`, `~/.config/opencode`): rótulo das linhas de um nome em conflito.
    static func topFolder(_ path: String) -> String {
        let short = short(path)
        let parts = short.split(separator: "/")
        let depth = parts.count > 2 && parts[1] == ".config" ? 3 : 2
        return parts.prefix(depth).joined(separator: "/")
    }
}

/// Página Library (03 §13): cabeçalho com `Agents · Skills · Profiles`, lista de 320 e detalhe ao lado (M-112).
struct LibraryPageView: View {
    let controller: LibraryController

    var body: some View {
        VStack(spacing: 0) {
            PageHeader(title: "Library") {
                DSSegmented(
                    [.init("agents", "Agents"), .init("skills", "Skills"), .init("profiles", "Profiles")], selection: controller.section.rawValue,
                    action: .librarySetSection, id: .librarySection)
            }
            HStack(spacing: 0) {
                LibraryListView(controller: controller).frame(width: LibraryMetrics.listWidth)
                DS.Color.border.frame(width: LibraryMetrics.separator)
                LibraryDetailView(controller: controller).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .background(DS.Color.canvas)
        .a11y(.libraryPage, kind: "page")
        .task { await controller.reload() }
    }
}

// MARK: Lista

struct LibraryListView: View {
    let controller: LibraryController

    private var placeholder: LocalizedStringKey {
        switch controller.section {
        case .agents: "Search agents…"
        case .skills: "Search skills…"
        case .profiles: "Search profiles…"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: DS.Space.s2) {
                DSTextField(placeholder, text: Binding(get: { controller.query }, set: { controller.setQuery($0) }), id: .librarySearch, action: .librarySetSearch, compact: true)
                if controller.section != .profiles { DSCombobox(id: .librarySource, selection: controller.category?.rawValue ?? "all", entries: sourceEntries, action: .librarySetSource) }
            }
            .padding(DS.Space.s3)
            DS.Color.border.frame(height: LibraryMetrics.separator)
            content
        }
        .background(DS.Color.panel)
    }

    /// `All Sources` e uma entrada por fonte presente, com a contagem do que existe no disco.
    private var sourceEntries: [DSMenuEntry] {
        let counts = controller.counts
        let total = counts.values.reduce(0, +)
        var entries: [DSMenuEntry] = [.item(DSMenuItem("all", String(localized: "All Sources", bundle: .module), detail: "\(total)"))]
        for category in controller.presentCategories {
            entries.append(.item(DSMenuItem(category.rawValue, category.label, detail: "\(counts[category] ?? 0)")))
        }
        return entries
    }

    @ViewBuilder private var content: some View {
        if controller.section == .profiles {
            profiles
        } else if controller.visibleItems.isEmpty {
            Text(verbatim: emptyText).dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary).padding(DS.Space.s3)
                .frame(maxWidth: .infinity, alignment: .leading)
                .a11y(.libraryEmpty, kind: "text")
            Spacer(minLength: 0)
        } else {
            ScrollView {
                LazyVStack(spacing: DS.Space.s0_5) {
                    ForEach(controller.visibleItems) { item in
                        if item.kind == .agent {
                            row(item).draggable(AgentsController.dragPayload(item.name))
                        } else {
                            row(item)
                        }
                    }
                }
                .padding(DS.Space.s2)
            }
        }
    }

    private var emptyText: String {
        if controller.isLoading, !controller.loaded { return String(localized: "Loading…", bundle: .module) }
        if !controller.query.isEmpty || controller.category != nil { return String(localized: "No results", bundle: .module) }
        return controller.section == .agents
            ? String(localized: "No agents found in ~/.claude/agents or ~/.codex/agents.", bundle: .module)
            : String(localized: "No skills found in ~/.claude/skills or ~/.agents/skills.", bundle: .module)
    }

    /// Uma linha por item: nome (com a pasta quando outro item briga pelo mesmo nome), descrição, ponto azul quando as cópias
    /// diferem e os logos das ferramentas que carregam o item. Nada aqui percorre a lista (a linha era O(n) por render).
    private func row(_ item: LibraryEntity) -> some View {
        DSListRow(.librarySelectItem, id: .libraryRow(item.kind.rawValue, item.id), selected: item.id == controller.selectedID, argument: .select(item.id)) {
            HStack(spacing: DS.Space.s2) {
                VStack(alignment: .leading, spacing: DS.Space.s0_5) {
                    HStack(spacing: DS.Space.s1) {
                        Text(verbatim: item.name).dsFont(DS.Font.label).foregroundStyle(DS.Color.textPrimary).lineLimit(1)
                        if !item.clashesWith.isEmpty {
                            Text(verbatim: LibraryPathFormat.topFolder(item.primary.path)).dsFont(DS.Font.monoMicro).foregroundStyle(DS.Color.textTertiary)
                                .lineLimit(1).fixedSize()
                        }
                    }
                    Text(verbatim: item.summary ?? item.category.label).dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary).lineLimit(1)
                }
                Spacer(minLength: DS.Space.s1)
                if item.needsAttention {
                    Circle().fill(DS.Color.unread).frame(width: LibraryMetrics.dot, height: LibraryMetrics.dot)
                        .dsTooltip(String(localized: "The copies of this item differ", bundle: .module))
                }
                LibraryToolMarks(reach: item.reach)
            }
            .padding(.horizontal, DS.Space.s2)
            .frame(maxWidth: .infinity, minHeight: LibraryMetrics.rowHeight, alignment: .leading)
        }
    }

    @ViewBuilder private var profiles: some View {
        let all = controller.profileList.filter { query.isEmpty || $0.name.lowercased().contains(query) }
        if all.isEmpty {
            Text("No results", bundle: .module).dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary).padding(DS.Space.s3)
                .frame(maxWidth: .infinity, alignment: .leading)
            Spacer(minLength: 0)
        } else {
            ScrollView {
                LazyVStack(spacing: DS.Space.s0_5) {
                    ForEach(all) { profile in
                        DSListRow(.librarySelectItem, id: .libraryProfileRow(profile.id.uuidString), selected: profile.id.uuidString == controller.selectedID, argument: .select(profile.id.uuidString)) {
                            HStack(spacing: DS.Space.s2) {
                                DSAgentLogo(profile.provider.dsKind, size: LibraryMetrics.logo)
                                VStack(alignment: .leading, spacing: DS.Space.s0_5) {
                                    Text(verbatim: profile.name).dsFont(DS.Font.label).foregroundStyle(DS.Color.textPrimary).lineLimit(1)
                                    Text(verbatim: LibraryProfileFormat.summary(profile)).dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary).lineLimit(1)
                                }
                                Spacer(minLength: DS.Space.s1)
                                if LibraryProfileFormat.isBuiltin(profile) { Text("Built-in", bundle: .module).dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary) }
                            }
                            .padding(.horizontal, DS.Space.s2)
                            .frame(maxWidth: .infinity, minHeight: LibraryMetrics.rowHeight, alignment: .leading)
                        }
                    }
                }
                .padding(DS.Space.s2)
            }
        }
    }

    private var query: String { controller.query.trimmingCharacters(in: .whitespaces).lowercased() }
}

extension TerminalProvider {
    var dsKind: DSAgentKind {
        switch self {
        case .claude: .claude
        case .codex: .codex
        case .opencode: .opencode
        case .shell, .custom: .shell
        }
    }
}

enum LibraryProfileFormat {
    static func isBuiltin(_ profile: LaunchProfile) -> Bool { BuiltinProfiles.all.contains { $0.id == profile.id } }

    static func summary(_ profile: LaunchProfile) -> String {
        var parts = [AgentInfo.displayName(profile.provider)]
        parts.append(profile.model ?? "Default model")
        switch profile.permissionMode {
        case "bypassPermissions", "bypass": parts.append("Skip permissions")
        case "acceptEdits": parts.append("Accept edits")
        default: break
        }
        return parts.joined(separator: " · ")
    }

    static func permissions(_ profile: LaunchProfile) -> String {
        switch profile.permissionMode {
        case "bypassPermissions", "bypass": "Skip Permissions"
        case "acceptEdits": "Accept Edits"
        case nil, "", "default": "Ask"
        case let other?: other
        }
    }
}

// MARK: Detalhe

struct LibraryDetailView: View {
    let controller: LibraryController

    var body: some View {
        Group {
            if controller.section == .profiles {
                if let profile = controller.selectedProfile { LibraryProfileDetail(controller: controller, profile: profile) } else { placeholder }
            } else if let detail = controller.detail {
                // O item anterior fica até o novo estar pronto; sem animação (trocar um corpo grande animado era o soluço).
                LibraryItemDetail(controller: controller, libraryItem: detail.item, preview: detail.preview)
            } else {
                placeholder
            }
        }
    }

    private var placeholder: some View {
        Text("Select an item to see its details.", bundle: .module).dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// Quebra de linha para chips (skills, servidores MCP).
struct ChipFlow: Layout {
    var spacing: CGFloat = DS.Space.s1

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        arrange(proposal.width ?? .infinity, subviews).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let result = arrange(bounds.width, subviews)
        for (index, origin) in result.origins.enumerated() {
            subviews[index].place(at: CGPoint(x: bounds.minX + origin.x, y: bounds.minY + origin.y), proposal: .unspecified)
        }
    }

    /// Itens de alturas diferentes (seta e chip) ficam centrados na linha.
    private func arrange(_ width: CGFloat, _ subviews: Subviews) -> (size: CGSize, origins: [CGPoint]) {
        var origins: [CGPoint] = []
        var rows: [(start: Int, height: CGFloat)] = []
        var sizes: [CGSize] = []
        var x: CGFloat = 0, y: CGFloat = 0, rowHeight: CGFloat = 0, maxX: CGFloat = 0, rowStart = 0
        for (index, view) in subviews.enumerated() {
            let size = view.sizeThatFits(.unspecified)
            if x > 0, x + size.width > width {
                rows.append((rowStart, rowHeight)); rowStart = index
                x = 0; y += rowHeight + spacing; rowHeight = 0
            }
            origins.append(CGPoint(x: x, y: y))
            sizes.append(size)
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
            maxX = max(maxX, x - spacing)
        }
        rows.append((rowStart, rowHeight))
        for (r, row) in rows.enumerated() {
            let end = r + 1 < rows.count ? rows[r + 1].start : origins.count
            for i in row.start ..< end { origins[i].y += (row.height - sizes[i].height) / 2 }
        }
        return (CGSize(width: maxX, height: y + rowHeight), origins)
    }
}

private struct MetaRow<Content: View>: View {
    let label: LocalizedStringKey
    @ViewBuilder let content: Content

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: DS.Space.s2) {
            Text(label, bundle: .module).dsFont(DS.Font.small).foregroundStyle(DS.Color.textSecondary)
                .frame(width: LibraryMetrics.metaLabel, alignment: .leading)
            content.frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

struct LibraryItemDetail: View {
    let controller: LibraryController
    let libraryItem: LibraryEntity
    let preview: LibraryPreview?

    private var item: LibraryEntry { libraryItem.primary }
    private var activation: LibraryActivation { controller.activation(of: item) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DS.Space.s4) {
                header
                if controller.hasPendingChange, activation == .thisSession || controller.added.isEmpty == false { pendingBanner }
                if libraryItem.needsAttention { differBanner }
                meta
                LibraryInstalledIn(item: libraryItem)
                if libraryItem.copies.count > 1 || !libraryItem.copies.allSatisfy({ $0.linkedPaths.isEmpty }) { LibraryCopiesList(item: libraryItem) }
                actions
                if item.kind == .skill, let preview, !preview.files.isEmpty { files(preview) }
                content
            }
            .padding(DS.Space.s4)
            .frame(maxWidth: LibraryMetrics.detailMaxWidth, alignment: .leading)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: DS.Space.s1_5) {
            HStack(spacing: DS.Space.s2) {
                Text(verbatim: item.name).dsFont(DS.Font.pageTitle).foregroundStyle(DS.Color.textPrimary).lineLimit(2)
                if let shadow = item.shadowedBy.flatMap({ id in controller.entries.first { $0.id == id } }) {
                    DSBadge(String(localized: "Shadowed by \(shadow.category.label)", bundle: .module), variant: .neutral)
                }
            }
            if let summary = item.summary {
                Text(verbatim: summary).dsFont(DS.Font.body).foregroundStyle(DS.Color.textSecondary).fixedSize(horizontal: false, vertical: true)
            }
            if let error = item.parseError ?? preview?.error {
                DSBadge(error, variant: .warning)
            }
        }
    }

    private var pendingBanner: some View {
        HStack(spacing: DS.Space.s2) {
            Text("Applies on next launch", bundle: .module).dsFont(DS.Font.small).foregroundStyle(DS.Color.textSecondary)
            Spacer(minLength: DS.Space.s2)
            DSButton(.contextRestartWithResume, id: .libraryDetailRestart, "Restart Agents with Resume", variant: .outline, size: .xs)
        }
        .padding(DS.Space.s2)
        .background(RoundedRectangle(cornerRadius: DS.Radius.md).fill(DS.Color.fg5))
    }

    /// As cópias diferem (instruções) ou outra skill briga pelo nome. Só texto: escolher a cópia que vale é do passo 2.
    private var differBanner: some View {
        HStack(alignment: .firstTextBaseline, spacing: DS.Space.s2) {
            Circle().fill(DS.Color.unread).frame(width: LibraryMetrics.dot, height: LibraryMetrics.dot)
            Text(verbatim: libraryItem.clashesWith.isEmpty
                ? String(localized: "The instructions differ between copies. Each tool loads the copy in the folders it reads.", bundle: .module)
                : String(localized: "Another item with this name has different instructions. Tools that read both folders pick one in their own order.", bundle: .module))
                .dsFont(DS.Font.small).foregroundStyle(DS.Color.textSecondary).fixedSize(horizontal: false, vertical: true)
        }
        .padding(DS.Space.s2)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: DS.Radius.md).fill(DS.Color.fg5))
    }

    private var meta: some View {
        VStack(alignment: .leading, spacing: DS.Space.s1_5) {
            MetaRow(label: "Source") {
                VStack(alignment: .leading, spacing: DS.Space.s0_5) {
                    Text(verbatim: item.category.label).dsFont(DS.Font.small).foregroundStyle(DS.Color.textPrimary)
                    Text(verbatim: item.path).dsFont(DS.Font.monoMicro).foregroundStyle(DS.Color.textTertiary).lineLimit(2).truncationMode(.middle)
                        .textSelection(.enabled)
                    if let origin = libraryItem.provenance?.summary {
                        Text(verbatim: String(localized: "Installed from \(origin)", bundle: .module)).dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary)
                    }
                }
            }
            if item.kind == .skill {
                MetaRow(label: "Activation") { Text(verbatim: activationText).dsFont(DS.Font.small).foregroundStyle(DS.Color.textPrimary) }
            }
            if item.kind == .agent {
                if let model = item.model { MetaRow(label: "Model") { Text(verbatim: model).dsFont(DS.Font.small).foregroundStyle(DS.Color.textPrimary) } }
                if !item.tools.isEmpty { MetaRow(label: "Tools") { chips(item.tools) } }
                if !item.skills.isEmpty { MetaRow(label: "Skills") { chips(item.skills) } }
                if !item.mcpServers.isEmpty { MetaRow(label: "MCP Servers") { chips(item.mcpServers, highlight: "racky") } }
                MetaRow(label: "Activation") { Text(verbatim: activationText).dsFont(DS.Font.small).foregroundStyle(DS.Color.textPrimary) }
            }
        }
    }

    private var activationText: String {
        switch activation {
        case .alwaysOn: String(localized: "Always on (global)", bundle: .module)
        case .thisSession: String(localized: "On in this session", bundle: .module)
        case .off: String(localized: "Off", bundle: .module)
        case .unavailable(let reason): reason
        }
    }

    private func chips(_ values: [String], highlight: String? = nil) -> some View {
        ChipFlow {
            ForEach(values, id: \.self) { value in
                DSBadge(value, variant: value == highlight ? .pill : .mono)
            }
        }
    }

    private var actions: some View {
        VStack(alignment: .leading, spacing: DS.Space.s2) {
            HStack(spacing: DS.Space.s2) {
                if activation.canToggle {
                    DSButton(
                        .libraryToggleInSession, id: .libraryDetailEnable, activation == .thisSession ? "Disable in This Session" : "Enable in This Session",
                        variant: .outline, size: .sm, argument: .select(item.id))
                }
                DSButton(.promptInsertItem, id: .libraryDetailInsert, "Insert in Prompt", variant: .ghost, size: .sm, argument: .select(item.id))
                DSButton(.libraryOpenInEditor, id: .libraryDetailOpenInEditor, "Open in Editor", variant: .ghost, size: .sm, argument: .select(item.id))
                DSButton(.libraryReveal, id: .libraryDetailReveal, "Reveal in Finder", variant: .ghost, size: .sm, argument: .select(item.id))
            }
            if case .alwaysOn = activation {
                Text(verbatim: item.kind == .skill
                    ? String(localized: "Global skills load in every Claude Code session.", bundle: .module)
                    : String(localized: "Global agents load in every Claude Code session.", bundle: .module))
                    .dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary)
            }
            if case .unavailable(let reason) = activation {
                Text(verbatim: reason).dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary)
            }
        }
    }

    private func files(_ preview: LibraryPreview) -> some View {
        VStack(alignment: .leading, spacing: DS.Space.s1) {
            Text("Files", bundle: .module).dsFont(DS.Font.sectionLabel).foregroundStyle(DS.Color.textSecondary)
            ForEach(preview.files) { file in
                HStack(spacing: DS.Space.s1_5) {
                    if file.isScript {
                        Image(systemName: "exclamationmark.triangle").font(.system(size: DS.Space.s3)).foregroundStyle(DS.Color.warning)
                            .dsTooltip(String(localized: "Contains executable scripts", bundle: .module))
                    }
                    Text(verbatim: file.path).dsFont(DS.Font.monoMicro).foregroundStyle(DS.Color.textPrimary).lineLimit(1)
                    Spacer(minLength: DS.Space.s1)
                    Text(verbatim: ByteCountFormatter.string(fromByteCount: file.size, countStyle: .file)).dsFont(DS.Font.microNumeric).foregroundStyle(DS.Color.textTertiary)
                }
            }
        }
    }

    @ViewBuilder private var content: some View {
        if let preview {
            VStack(alignment: .leading, spacing: DS.Space.s1) {
                Text(verbatim: item.isSkillFolder ? "SKILL.md" : item.url.lastPathComponent).dsFont(DS.Font.sectionLabel).foregroundStyle(DS.Color.textSecondary)
                // No máximo `LibraryPreviewLoader.bodyLimit` caracteres: o renderizador por blocos chega no passo 2.
                Text(verbatim: preview.body.isEmpty ? " " : preview.body)
                    .font(DS.Font.monoMicro.font)
                    .foregroundStyle(DS.Color.textPrimary)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, minHeight: LibraryMetrics.codeMinHeight, alignment: .topLeading)
                    .padding(DS.Space.s3)
                    .background(RoundedRectangle(cornerRadius: DS.Radius.md).fill(DS.Color.editor))
                    .overlay(RoundedRectangle(cornerRadius: DS.Radius.md).strokeBorder(DS.Color.border, lineWidth: DSMetrics.hairline))
                if preview.truncated {
                    Text("Showing the first part of this file. Open it in the editor to read the rest.", bundle: .module)
                        .dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary)
                }
            }
        } else {
            HStack(spacing: DS.Space.s2) {
                DSSpinner(size: DS.Space.s4, delayed: true)
                Text("Loading…", bundle: .module).dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary)
            }
        }
    }
}

/// "Installed in": uma linha por ferramenta, acesa quando ela carrega o item, com a pasta que ela lê e quantas cópias vê.
struct LibraryInstalledIn: View {
    let item: LibraryEntity

    var body: some View {
        VStack(alignment: .leading, spacing: DS.Space.s1) {
            Text("Installed in", bundle: .module).dsFont(DS.Font.sectionLabel).foregroundStyle(DS.Color.textSecondary)
            ForEach(LibraryTool.allCases, id: \.rawValue) { tool in
                let seen = item.copies(readBy: tool)
                HStack(alignment: .firstTextBaseline, spacing: DS.Space.s2) {
                    DSAgentLogo(tool.agentKind, size: LibraryMetrics.chipLogo).saturation(seen.isEmpty ? 0 : 1)
                        .opacity(seen.isEmpty ? LibraryMetrics.unlitOpacity : 1)
                    VStack(alignment: .leading, spacing: DS.Space.s0_5) {
                        Text(verbatim: tool.displayName).dsFont(DS.Font.small).foregroundStyle(seen.isEmpty ? DS.Color.textTertiary : DS.Color.textPrimary)
                        Text(verbatim: paths(seen, tool)).dsFont(seen.isEmpty ? DS.Font.small : DS.Font.monoMicro).foregroundStyle(DS.Color.textTertiary)
                            .lineLimit(2).truncationMode(.middle)
                    }
                    Spacer(minLength: DS.Space.s2)
                    if let status = status(seen) {
                        Text(verbatim: status).dsFont(DS.Font.small).foregroundStyle(seen.contains { $0.state != .inSync } ? DS.Color.unread : DS.Color.textTertiary)
                    }
                }
            }
        }
    }

    /// Os caminhos pelos quais a ferramenta chega ao item.
    private func paths(_ seen: [LibraryCopy], _ tool: LibraryTool) -> String {
        guard !seen.isEmpty else { return String(localized: "Not installed", bundle: .module) }
        let paths = seen.flatMap { copy in copy.locations.filter { $0.reach.contains(tool) }.map { LibraryPathFormat.short($0.isSkillFolder ? $0.folderURL.path : $0.path) } }
        return paths.joined(separator: ", ")
    }

    private func status(_ seen: [LibraryCopy]) -> String? {
        guard seen.count > 1 else { return nil }
        return seen.contains { $0.state == .differs }
            ? String(localized: "Sees \(seen.count) versions", bundle: .module)
            : String(localized: "Sees \(seen.count) copies", bundle: .module)
    }
}

/// As cópias físicas do item: onde cada uma vive, os symlinks que levam a ela e como ela se compara com a principal.
struct LibraryCopiesList: View {
    let item: LibraryEntity

    var body: some View {
        VStack(alignment: .leading, spacing: DS.Space.s1_5) {
            Text("Copies", bundle: .module).dsFont(DS.Font.sectionLabel).foregroundStyle(DS.Color.textSecondary)
            ForEach(item.copies) { copy in
                VStack(alignment: .leading, spacing: DS.Space.s0_5) {
                    HStack(alignment: .firstTextBaseline, spacing: DS.Space.s2) {
                        Text(verbatim: LibraryPathFormat.short(copy.realPath)).dsFont(DS.Font.monoMicro).foregroundStyle(DS.Color.textPrimary)
                            .lineLimit(2).truncationMode(.middle).textSelection(.enabled)
                        Spacer(minLength: DS.Space.s2)
                        Text(verbatim: state(copy)).dsFont(DS.Font.small).foregroundStyle(copy.state == .differs ? DS.Color.unread : DS.Color.textTertiary)
                    }
                    ForEach(copy.locations.filter { copy.isLinked($0) }, id: \.id) { link in
                        Text(verbatim: String(localized: "Linked from \(LibraryPathFormat.short(link.isSkillFolder ? link.folderURL.path : link.path))", bundle: .module))
                            .dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary).lineLimit(1).truncationMode(.middle)
                    }
                    if let mtime = copy.mtime {
                        Text(verbatim: String(localized: "Changed \(mtime.formatted(date: .abbreviated, time: .omitted))", bundle: .module))
                            .dsFont(DS.Font.small).foregroundStyle(DS.Color.textTertiary)
                    }
                }
            }
        }
    }

    private func state(_ copy: LibraryCopy) -> String {
        if copy.isPrimary { return String(localized: "Main copy", bundle: .module) }
        switch copy.state {
        case .inSync: return String(localized: "In sync", bundle: .module)
        case .metaDiffers: return String(localized: "Same instructions, other details differ", bundle: .module)
        case .differs, .clash: return String(localized: "Instructions differ", bundle: .module)
        }
    }
}

struct LibraryProfileDetail: View {
    let controller: LibraryController
    let profile: LaunchProfile

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DS.Space.s4) {
                HStack(spacing: DS.Space.s2) {
                    Text(verbatim: profile.name).dsFont(DS.Font.pageTitle).foregroundStyle(DS.Color.textPrimary).lineLimit(2)
                    if LibraryProfileFormat.isBuiltin(profile) { DSBadge(String(localized: "Built-in", bundle: .module)) }
                }
                VStack(alignment: .leading, spacing: DS.Space.s1_5) {
                    MetaRow(label: "Agent") { Text(verbatim: AgentInfo.displayName(profile.provider)).dsFont(DS.Font.small).foregroundStyle(DS.Color.textPrimary) }
                    MetaRow(label: "Model") { Text(verbatim: profile.model ?? "Default").dsFont(DS.Font.small).foregroundStyle(DS.Color.textPrimary) }
                    MetaRow(label: "Permissions") { Text(verbatim: LibraryProfileFormat.permissions(profile)).dsFont(DS.Font.small).foregroundStyle(DS.Color.textPrimary) }
                    if !profile.extraArgs.isEmpty {
                        MetaRow(label: "Extra arguments") { Text(verbatim: profile.extraArgs.joined(separator: " ")).dsFont(DS.Font.monoMicro).foregroundStyle(DS.Color.textPrimary) }
                    }
                    if !profile.env.isEmpty {
                        MetaRow(label: "Environment") { Text(verbatim: profile.env.keys.sorted().joined(separator: ", ")).dsFont(DS.Font.monoMicro).foregroundStyle(DS.Color.textPrimary) }
                    }
                    MetaRow(label: "Default for agent") { Text(verbatim: profile.isDefault ? "Yes" : "No").dsFont(DS.Font.small).foregroundStyle(DS.Color.textPrimary) }
                }
                Text(verbatim: LibraryProfileLine.commandLine(for: profile)).font(DS.Font.monoMicro.font).foregroundStyle(DS.Color.textSecondary).textSelection(.enabled)
                DSButton(.libraryEditProfiles, id: .libraryProfileEdit, "Edit Profiles…", variant: .outline, size: .sm)
            }
            .padding(DS.Space.s4)
            .frame(maxWidth: LibraryMetrics.detailMaxWidth, alignment: .leading)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}
