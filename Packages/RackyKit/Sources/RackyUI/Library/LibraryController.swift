import RackyCore
import RackyPlatform
import RackyProtocol
import RackyStore
import Foundation
import Observation

extension SliceFlags {
    /// Controles da Fatia 4: ligados com `RACKY_SLICE=4` ou no app sem restrição de fatia (padrão do produto, F13).
    var offersSlice4: Bool { isEnabled(.slice4) || !restricted }
}

/// Sessão em foco para a Library: onde "Enable in This Session" liga o item.
struct LibrarySessionTarget: Equatable, Sendable {
    var id: UUID
    var title: String
    /// Pasta da sessão: decide se um item de projeto já vale nela ("Always on").
    var folder: String?
}

/// Library só leitura (03 §13, T4-02): Agents, Skills e Profiles. Fonte da verdade são os arquivos nativos dos CLIs; o app indexa
/// por referência (`CatalogService`), mostra o preview lido sob demanda, abre no editor e liga itens só numa sessão
/// (`SessionActivationStore` → plugin gerado no próximo lançamento). Nada é escrito em pasta nativa.
@MainActor @Observable
final class LibraryController {
    enum Section: String, CaseIterable, Sendable {
        case agents, skills, profiles

        var kind: LibraryKind? {
            switch self {
            case .agents: .agent
            case .skills: .skill
            case .profiles: nil
            }
        }
    }

    static let sectionStateKey = "library.section"

    /// Uma linha por skill ou agente (library.md §2.2), já com as cópias e o estado.
    private(set) var libraryItems: [LibraryEntity] = []
    /// A cópia principal de cada item: é o que a aba Context, o Insert in Prompt e a paleta recebem (um por skill, não um por pasta).
    private(set) var items: [LibraryEntry] = []
    /// Todos os caminhos encontrados (uma entrada por pasta), para achar um item pelo id de qualquer cópia.
    private(set) var entries: [LibraryEntry] = []
    private(set) var isLoading = false
    private(set) var loaded = false
    private(set) var section: Section = .agents
    private(set) var query = ""
    private(set) var category: LibraryCategory?
    /// Linha aberta no detalhe: ID do item, ou do perfil.
    private(set) var selectedID: String?
    /// Lista visível: guardada e recalculada só quando os itens, a seção, a busca ou a fonte mudam (nunca a cada render).
    private(set) var visibleItems: [LibraryEntity] = []
    /// Quantos itens da seção têm cópia em cada fonte (a busca não conta: o número é do que existe no disco).
    private(set) var counts: [LibraryCategory: Int] = [:]
    /// O que o detalhe mostra: o item anterior fica até o novo estar pronto (sem "Loading…" para arquivo pequeno).
    private(set) var detail: LibraryDetail?
    /// Itens ligados na sessão em foco e o aviso de mudança que espera o próximo lançamento.
    private(set) var added: Set<String> = []
    private(set) var hasPendingChange = false
    private(set) var target: LibrarySessionTarget?

    @ObservationIgnored let activations: SessionActivationStore
    /// Linhas do catálogo (índice do app). Recebe as pastas dos projetos abertos; não deve varrer o disco (serve o índice salvo).
    @ObservationIgnored var loadRows: @Sendable ([URL]) async -> [CatalogRow] = { _ in [] }
    @ObservationIgnored var projectRoots: @MainActor () -> [URL] = { [] }
    @ObservationIgnored var currentSession: @MainActor () -> LibrarySessionTarget? = { nil }
    @ObservationIgnored var profiles: @MainActor () -> [LaunchProfile] = { [] }
    /// Agentes criados no Racky (`~/Racky/agents`), como itens da Library (já em memória).
    @ObservationIgnored var rackyAgents: @MainActor () -> [LibraryEntry] = { [] }
    /// Skills do Racky (`~/Racky/skills`): lidas fora do main actor.
    @ObservationIgnored var rackySkills: @Sendable () async -> [LibraryEntry] = { [] }
    /// Cópia escolhida pelo usuário por item (`library_choice`).
    @ObservationIgnored var loadChoices: @Sendable () async -> [String: String] = { [:] }
    /// `Open in Editor` e `Reveal in Finder` (efeitos de sistema, trocáveis nos testes).
    @ObservationIgnored var openFile: @MainActor (URL) async throws -> Void = { _ in }
    @ObservationIgnored var reveal: @MainActor (URL) -> Void = { _ in }
    @ObservationIgnored var showPage: @MainActor () -> Void = {}
    @ObservationIgnored var hidePage: @MainActor () -> Void = {}
    @ObservationIgnored var isPageOpen: @MainActor () -> Bool = { false }
    @ObservationIgnored var openSettings: @MainActor (String) -> Void = { _ in }
    @ObservationIgnored private var store: RackyStore?
    @ObservationIgnored private var previewTask: Task<Void, Never>?
    @ObservationIgnored private var changes: Task<Void, Never>?
    @ObservationIgnored private var itemIndex: [String: Int] = [:]
    @ObservationIgnored private var copyToItem: [String: String] = [:]
    @ObservationIgnored private var lastInputs: LibraryInputs?
    @ObservationIgnored private var reloadAgain = false
    @ObservationIgnored private var previewCache = LibraryPreviewCache(capacity: 16)
    /// Depois disto sem o preview pronto, o detalhe troca para o item novo com o indicador de carregando.
    static let slowPreview: Duration = .milliseconds(150)

    init(activations: SessionActivationStore = SessionActivationStore()) { self.activations = activations }

    // MARK: Ciclo de vida

    func attach(store: RackyStore) async {
        self.store = store
        await activations.attach(store: store)
        if let raw = try? await store.uiState(Self.sectionStateKey, as: String.self), let saved = Section(rawValue: raw) { section = saved }
        startObserving()
    }

    /// Reage a mudanças de ativação (Context e Library mostram o mesmo estado) e ao lançamento de um agente.
    func startObserving() {
        guard changes == nil else { return }
        changes = Task { [weak self, activations] in
            for await _ in await activations.changes() {
                guard let self else { return }
                await self.refreshSession()
            }
        }
    }

    /// Relê o índice (a página abriu, ou uma pasta nativa mudou). Itens vêm do catálogo (sem varrer o disco); a identidade (uma
    /// linha por item) é montada fora do main actor e só quando as linhas mudaram.
    func reload() async {
        // Um aviso do watch durante um reload não se perde: o reload em curso roda mais uma vez no fim.
        guard !isLoading else { reloadAgain = true; return }
        isLoading = true
        defer { isLoading = false; loaded = true }
        repeat {
            reloadAgain = false
            let rows = await loadRows(projectRoots())
            let racky = rackyAgents()
            let skills = await rackySkills()
            let choices = await loadChoices()
            let inputs = LibraryInputs(rows: rows, racky: racky + skills, choices: choices)
            if inputs != lastInputs {
                lastInputs = inputs
                let built = await BlockingIOBridge.run { LibraryInputs.build(inputs) }
                apply(entries: built.entries, items: built.items)
            }
        } while reloadAgain
        await refreshSession()
        if selectedID == nil { select(firstVisible()?.id) }
    }

    /// Troca os itens mantendo a seleção: se a cópia principal mudou (outra ficou mais nova), segue para o item que tem a cópia.
    private func apply(entries newEntries: [LibraryEntry], items newItems: [LibraryEntity]) {
        entries = newEntries
        libraryItems = newItems
        items = newItems.map(\.primary)
        itemIndex = Dictionary(newItems.enumerated().map { ($1.id, $0) }, uniquingKeysWith: { a, _ in a })
        var copies: [String: String] = [:]
        for item in newItems { for copy in item.copies { for location in copy.locations { copies[location.id] = item.id } } }
        copyToItem = copies
        recompute()
        if let selectedID, section.kind != nil {
            if itemIndex[selectedID] == nil {
                select(copyToItem[selectedID] ?? visibleItems.first?.id)
            } else if let item = selectedLibraryItem, detail?.item.id == item.id, detail?.item != item {
                select(item.id)   // o item mudou no disco: relê o preview
            }
        }
    }

    /// Recalcula a lista visível e as contagens da seção: uma passada sobre o texto de busca já em minúsculas.
    private func recompute() {
        guard let kind else { visibleItems = []; counts = [:]; return }
        visibleItems = LibraryIndex.visible(libraryItems, kind: kind, category: category, query: query)
        counts = LibraryIndex.counts(libraryItems, kind: kind)
    }

    /// Sessão em foco, itens ligados e se há mudança esperando o próximo lançamento.
    func refreshSession() async {
        target = currentSession()
        if let target {
            added = await activations.ids(for: target.id)
            hasPendingChange = await activations.hasPendingChange(session: target.id)
        } else {
            added = []
            hasPendingChange = false
        }
    }

    // MARK: Lista

    var kind: LibraryKind? { section.kind }
    var allOfSection: [LibraryEntry] { kind.map { k in items.filter { $0.kind == k } } ?? [] }
    var presentCategories: [LibraryCategory] { LibraryCategory.allCases.filter { (counts[$0] ?? 0) > 0 } }
    var selectedLibraryItem: LibraryEntity? { selectedID.flatMap { itemIndex[$0] }.map { libraryItems[$0] } }
    /// A cópia principal do item selecionado (o que as ações usam).
    var selectedItem: LibraryEntry? { selectedLibraryItem?.primary }
    /// Preview do item selecionado, quando já carregou.
    var preview: LibraryPreview? { detail?.item.id == selectedID ? detail?.preview : nil }
    var profileList: [LaunchProfile] { profiles() }
    var selectedProfile: LaunchProfile? { selectedID.flatMap { id in profileList.first { $0.id.uuidString == id } } }

    func firstVisible() -> (id: String, _: Void)? {
        if section == .profiles { return profileList.first.map { ($0.id.uuidString, ()) } }
        return visibleItems.first.map { ($0.id, ()) }
    }

    func activation(of item: LibraryEntry) -> LibraryActivation {
        item.activation(sessionFolder: target?.folder, added: added)
    }

    /// O item da Library que contém a cópia com esse id (ou o próprio item).
    func libraryItem(forCopy id: String) -> LibraryEntity? {
        (itemIndex[id] ?? copyToItem[id].flatMap { itemIndex[$0] }).map { libraryItems[$0] }
    }

    // MARK: Mudanças de estado (as ações chamam estas)

    func setSection(_ value: Section) {
        guard value != section else { return }
        section = value
        category = nil
        query = ""
        recompute()
        select(firstVisible()?.id)
        if let store { Task { try? await store.setUIState(Self.sectionStateKey, value.rawValue) } }
    }

    func setQuery(_ text: String) {
        guard text != query else { return }
        query = text
        recompute()
        keepSelectionVisible()
    }

    func setCategory(_ value: LibraryCategory?) {
        guard value != category else { return }
        category = value
        recompute()
        keepSelectionVisible()
    }

    private func keepSelectionVisible() {
        guard section.kind != nil, let selectedID, !visibleItems.contains(where: { $0.id == selectedID }) else { return }
        select(visibleItems.first?.id)
    }

    func select(_ id: String?) {
        previewTask?.cancel()
        selectedID = id.map { itemIndex[$0] != nil ? $0 : (copyToItem[$0] ?? $0) }
        guard let item = selectedLibraryItem else {
            if section.kind != nil || selectedID == nil { detail = nil }
            return
        }
        let entry = item.primary
        if let cached = previewCache.value(for: entry) {
            detail = LibraryDetail(item: item, preview: cached)
            return
        }
        if detail == nil { detail = LibraryDetail(item: item, preview: nil) }
        previewTask = Task { [weak self] in
            let slow = Task { @MainActor [weak self] in
                try? await Task.sleep(for: Self.slowPreview)
                guard !Task.isCancelled, let self, self.selectedID == item.id, self.detail?.item.id != item.id else { return }
                self.detail = LibraryDetail(item: item, preview: nil)
            }
            let loaded = await LibraryPreviewRunner.load(entry)
            slow.cancel()
            guard !Task.isCancelled, let self, self.selectedID == item.id else { return }
            self.previewCache.store(loaded, for: entry)
            self.detail = LibraryDetail(item: item, preview: loaded)
        }
    }

    /// Liga ou desliga um item só na sessão em foco. `nil` = inverte.
    @discardableResult
    func setInSession(_ item: LibraryEntry, on: Bool?) async throws -> Bool {
        guard let target else { throw ActionError.failed(.libraryToggleInSession, message: String(localized: "Select a session first.", bundle: .module)) }
        switch activation(of: item) {
        case .alwaysOn:
            throw ActionError.failed(.libraryToggleInSession, message: String(localized: "Claude Code loads global skills in every session", bundle: .module))
        case .unavailable(let reason):
            throw ActionError.failed(.libraryToggleInSession, message: reason)
        case .thisSession, .off: break
        }
        let want = on ?? !added.contains(item.id)
        await activations.set(ActivationRef(item), on: want, session: target.id)
        await refreshSession()
        return want
    }

    // MARK: Ações

    func item(for arg: ActionArgument, _ action: ActionID) throws -> LibraryEntry {
        if arg.kind == .select, let id = arg.value, !id.isEmpty {
            if let hit = libraryItem(forCopy: id)?.primary { return hit }
            guard let copy = entries.first(where: { $0.id == id }) else { throw ActionError.failed(action, message: String(localized: "No such item.", bundle: .module)) }
            return copy
        }
        guard let selectedItem else { throw ActionError.failed(action, message: String(localized: "Select an item first.", bundle: .module)) }
        return selectedItem
    }

    func register(in registry: ActionRegistry) throws {
        try registry.register(.pageLibrary) { [unowned self] _ in
            if !isPageOpen() { showPage() }
            return "open"
        }
        try registry.register(.librarySetSection) { [unowned self] arg in
            guard arg.kind == .select, let raw = arg.value, let value = Section(rawValue: raw) else {
                throw ActionError.failed(.librarySetSection, message: "expected select(agents|skills|profiles)")
            }
            setSection(value)
            return value.rawValue
        }
        try registry.register(.librarySetSearch) { [unowned self] arg in
            guard arg.kind == .set else { throw ActionError.failed(.librarySetSearch, message: "expected set(<text>)") }
            setQuery(arg.value ?? "")
            return "\(visibleItems.count)"
        }
        try registry.register(.librarySetSource) { [unowned self] arg in
            guard arg.kind == .select, let raw = arg.value else { throw ActionError.failed(.librarySetSource, message: "expected select(all|<source>)") }
            if raw == "all" { setCategory(nil); return "all" }
            guard let value = LibraryCategory(rawValue: raw) else { throw ActionError.failed(.librarySetSource, message: "unknown source \(raw)") }
            setCategory(value)
            return value.rawValue
        }
        try registry.register(.librarySelectItem) { [unowned self] arg in
            guard arg.kind == .select, let raw = arg.value, !raw.isEmpty else { throw ActionError.failed(.librarySelectItem, message: "expected select(<id>)") }
            guard libraryItem(forCopy: raw) != nil || profileList.contains(where: { $0.id.uuidString == raw }) else {
                throw ActionError.failed(.librarySelectItem, message: String(localized: "No such item.", bundle: .module))
            }
            select(raw)
            return raw
        }
        try registry.register(
            .libraryToggleInSession,
            enablement: { [unowned self] in
                target == nil ? .disabled(reason: String(localized: "Select a session first.", bundle: .module)) : .enabled
            }
        ) { [unowned self] arg in
            let item = try item(for: arg, .libraryToggleInSession)
            let want = arg.kind == .set ? arg.value.map { $0 == "on" } : nil
            return try await setInSession(item, on: want) ? "on" : "off"
        }
        try registry.register(.libraryOpenInEditor) { [unowned self] arg in
            let item = try item(for: arg, .libraryOpenInEditor)
            do { try await openFile(item.url) } catch let error as ActionError { throw error } catch {
                throw ActionError.failed(.libraryOpenInEditor, message: error.localizedDescription)
            }
            return item.path
        }
        try registry.register(.libraryReveal) { [unowned self] arg in
            let item = try item(for: arg, .libraryReveal)
            reveal(item.url)
            return item.path
        }
        try registry.register(.libraryEditProfiles) { [unowned self] _ in
            openSettings("agents")
            return "agents"
        }
    }
}

/// O que o detalhe da Library mostra: o item e o preview dele (nil = ainda carregando, passado o tempo de espera).
struct LibraryDetail: Equatable {
    var item: LibraryEntity
    var preview: LibraryPreview?
}

/// Entradas da identidade: só refaz o agrupamento quando uma delas mudou.
nonisolated struct LibraryInputs: Equatable, Sendable {
    var rows: [CatalogRow]
    var racky: [LibraryEntry]
    var choices: [String: String]

    /// Fora do main actor: as cópias do Racky ganham hashes (leitura do arquivo) e tudo vira uma linha por item.
    static func build(_ inputs: LibraryInputs) -> (entries: [LibraryEntry], items: [LibraryEntity]) {
        let entries = LibraryIndex.items(from: inputs.rows) + inputs.racky.map(LibraryIdentity.fingerprinted)
        return (entries, LibraryIdentity.items(from: entries, choices: inputs.choices))
    }
}

/// Os últimos previews lidos (16), por cópia e conteúdo: voltar a um item já visto não relê o arquivo.
struct LibraryPreviewCache {
    let capacity: Int
    private var order: [String] = []
    private var values: [String: LibraryPreview] = [:]

    init(capacity: Int) { self.capacity = capacity }

    private func key(_ entry: LibraryEntry) -> String { "\(entry.id)|\(entry.treeHash ?? entry.contentHash ?? "")" }

    func value(for entry: LibraryEntry) -> LibraryPreview? { values[key(entry)] }

    mutating func store(_ preview: LibraryPreview, for entry: LibraryEntry) {
        let k = key(entry)
        if values.updateValue(preview, forKey: k) == nil { order.append(k) }
        while order.count > capacity { values[order.removeFirst()] = nil }
    }
}

/// Lê o preview fora da thread principal (arquivos de skill podem ser grandes).
enum LibraryPreviewRunner {
    static func load(_ item: LibraryEntry) async -> LibraryPreview {
        await BlockingIOBridge.run { LibraryPreviewLoader.load(item) }
    }
}
