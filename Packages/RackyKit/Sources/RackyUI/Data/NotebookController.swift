import Foundation
import Observation
import RackyCore
import RackyPlatform
import RackyProtocol
import RackyStore

/// Notebooks Python da área Data: cada notebook é uma pasta em `~/Library/Application Support/Racky/notebooks/<nome>` com o
/// `.ipynb` e os CSVs dos datasets marcados em `data/`. Um JupyterLab local (via `uv`, que baixa o JupyterLab e o pandas na
/// primeira vez) serve todas as pastas; a tab mostra o lab num web view e, à esquerda, os datasets que entram no notebook.
///
/// Aqui fica só o estado da tela. Os arquivos são do `NotebookLibrary` e o processo do Jupyter é do `JupyterServer`, os dois no
/// RackyCore.
@MainActor @Observable
public final class NotebookController {
    public enum Status: Equatable {
        case idle
        case starting(String)
        case ready(URL)
        case failed(String)
    }

    public struct Notebook: Equatable, Identifiable {
        public var id: String
        /// Datasets marcados (ids); `loaded` = os que já têm célula no `.ipynb`.
        public var selected: [String]
        public var loaded: [String]
        public var status: Status = .idle
        /// Muda quando o `.ipynb` ganha células, para o web view recarregar.
        public var revision = 0
        /// Uma carga em andamento ("Load into notebook" ou a primeira abertura).
        public var busy = false
    }

    public private(set) var notebooks: [String: Notebook] = [:]
    public private(set) var server: Status = .idle

    @ObservationIgnored private let datasets: DatasetsController
    @ObservationIgnored private let library: NotebookLibrary
    @ObservationIgnored private let runtime: JupyterServer
    @ObservationIgnored private var endpoint: JupyterServer.Endpoint?
    /// O JupyterLab de cada notebook na tela: pede a ele para salvar o que o usuário digitou antes de o `.ipynb` mudar no disco.
    /// (Por notebook e por página: o mesmo notebook pode estar na área Data e num pane da sessão.)
    @ObservationIgnored private var pageSavers: [String: [UUID: @MainActor () async -> Bool]] = [:]

    func setPageSaver(_ saver: (@MainActor () async -> Bool)?, notebook id: String, page: UUID) {
        pageSavers[id, default: [:]][page] = saver
    }

    private func savePages(_ id: String) async {
        for save in (pageSavers[id] ?? [:]).values { _ = await save() }
    }

    public init(datasets: DatasetsController, library: NotebookLibrary = NotebookLibrary(), server: JupyterServer? = nil) {
        self.datasets = datasets
        self.library = library
        runtime = server ?? JupyterServer(root: library.root)
    }

    /// Nome do notebook a partir do dataset (só `a-z 0-9 _ -`).
    static func notebookID(for name: String) -> String { NotebookLibrary.notebookID(for: name) }

    /// Variável Python do dataset no notebook.
    static func variable(for name: String) -> String { NotebookLibrary.variable(for: name) }

    nonisolated static func uvPath() -> String? { JupyterServer.uvPath() }

    /// Abre (ou reabre) o notebook do dataset: marca o dataset, exporta, escreve o `.ipynb` e garante o servidor.
    public func open(datasetID: String) async throws -> String {
        guard let name = datasets.name(of: datasetID) else { throw ActionError.failed(.datasetNotebook, message: "No such dataset.") }
        let id = Self.notebookID(for: name)
        if notebooks[id] == nil { notebooks[id] = Notebook(id: id, selected: [datasetID], loaded: []) }
        try await apply(id)
        return id
    }

    /// Tab de notebook reaberta depois de reiniciar o app: o estado em memória sumiu, mas a pasta continua. Os datasets com CSV em
    /// `data/` voltam marcados e carregados; sem CSV, o dataset que deu nome ao notebook. Sem pasta nem dataset, nada muda.
    @discardableResult
    public func restore(_ id: String) -> Bool { restore(id, in: library) }

    @discardableResult
    func restore(_ id: String, root: URL) -> Bool { restore(id, in: NotebookLibrary(root: root)) }

    private func restore(_ id: String, in library: NotebookLibrary) -> Bool {
        guard notebooks[id] == nil else { return true }
        let files = library.exportedFiles(id)
        let all = datasets.summaries
        guard !all.isEmpty else { return false }  // datasets ainda carregando: a view tenta de novo quando chegarem
        var found = all.filter { files.contains("\(Self.notebookID(for: $0.dataset.name)).csv") }.map(\.id)
        let loaded = found
        if found.isEmpty { found = all.filter { Self.notebookID(for: $0.dataset.name) == id }.map(\.id) }
        guard !found.isEmpty || library.exists(id) else { return false }
        notebooks[id] = Notebook(id: id, selected: found, loaded: loaded)
        return true
    }

    public func toggle(_ id: String, dataset: String) throws {
        restore(id)
        guard var notebook = notebooks[id] else { throw ActionError.failed(.notebookToggleDataset, message: "No such notebook.") }
        if let index = notebook.selected.firstIndex(of: dataset) { notebook.selected.remove(at: index) } else { notebook.selected.append(dataset) }
        notebooks[id] = notebook
    }

    /// Dataset solto no notebook (arrastado da coluna Data): entra marcado na lista; já estando lá, nada muda.
    public func add(_ id: String, dataset: String) throws {
        restore(id)
        guard var notebook = notebooks[id] else { throw ActionError.failed(.notebookAddDataset, message: "No such notebook.") }
        guard datasets.name(of: dataset) != nil else { throw ActionError.failed(.notebookAddDataset, message: "No such dataset.") }
        guard !notebook.selected.contains(dataset) else { return }
        notebook.selected.append(dataset)
        notebooks[id] = notebook
    }

    /// O JupyterLab deste notebook está na tela (há o que o usuário possa perder)?
    private func isShowing(_ id: String) -> Bool { if case .ready = notebooks[id]?.status { true } else { false } }

    /// Exporta os datasets marcados para `data/`, garante o servidor e acrescenta ao `.ipynb` uma célula por dataset novo.
    ///
    /// Só as células geradas rodam (num rascunho à parte): o notebook do usuário nunca é rodado por uma carga, porque as células
    /// dele podem demorar, gravar arquivos ou chamar a rede. Com o JupyterLab já na tela, ele continua na tela: sem dataset novo o
    /// `.ipynb` nem é tocado (só os CSVs são refeitos); com dataset novo, o JupyterLab salva o que estava digitado, o arquivo ganha as
    /// células e a página recarrega.
    public func apply(_ id: String) async throws {
        restore(id)
        guard let notebook = notebooks[id] else { throw ActionError.failed(.notebookApply, message: "No such notebook.") }
        guard let store = datasets.store else { throw ActionError.failed(.notebookApply, message: "The data store is not open.") }
        guard !notebook.busy else { return }  // um segundo clique enquanto a carga roda
        notebooks[id]?.busy = true
        defer { notebooks[id]?.busy = false }
        do {
            let exported = try await library.export(store: store, datasetIDs: notebook.selected, into: id)
            let endpoint = try await ensureServer()
            let fresh = await library.missing(exported.map(\.cell), in: id)
            var changed = false
            if !fresh.isEmpty || !library.hasFile(id) {
                // Primeira carga (nada na tela ainda): diz o que está fazendo. Com o JupyterLab na tela, ele fica onde está.
                if !isShowing(id) { notebooks[id]?.status = .starting(String(localized: "Loading the datasets into the notebook…", bundle: .module)) }
                var outputs: NotebookFile.Outputs = [:]
                if !fresh.isEmpty, let uv = runtime.uvExecutable() { outputs = await library.run(cells: fresh, in: id, uv: uv) }
                // Salvar vem por último, logo antes de o arquivo mudar: o que foi digitado enquanto as células rodavam também entra.
                if isShowing(id) { await savePages(id) }
                changed = try await library.append(cells: fresh, outputs: outputs, to: id)
            }
            let loaded = exported.map(\.datasetID)
            let known = notebooks[id]?.loaded ?? []
            notebooks[id]?.loaded.append(contentsOf: loaded.filter { !known.contains($0) })
            if changed { notebooks[id]?.revision += 1 }
            notebooks[id]?.status = .ready(endpoint.labURL(notebook: id))
        } catch {
            // Com o JupyterLab na tela, a falha de uma carga não o tira dali (o erro sai pelo aviso da ação).
            if !isShowing(id) { notebooks[id]?.status = .failed(Self.describe(error)) }
            throw error
        }
    }

    // MARK: Servidor

    private func ensureServer() async throws -> JupyterServer.Endpoint {
        do {
            let ready = try await runtime.ensure { [weak self] in await self?.serverStarting() }
            if endpoint != ready || server != .ready(ready.base) {
                endpoint = ready
                server = .ready(ready.base)
                publishServerStatus()
            }
            return ready
        } catch {
            let message = Self.describe(error)
            endpoint = nil
            server = .failed(message)
            publishServerStatus()
            throw ActionError.failed(.datasetNotebook, message: message)
        }
    }

    private func serverStarting() {
        endpoint = nil
        server = .starting(String(localized: "Starting Jupyter… the first time it downloads JupyterLab and pandas.", bundle: .module))
        publishServerStatus()
    }

    /// Todo notebook aponta para o servidor atual: porta e token mudam quando ele reinicia. Um notebook no meio da própria carga só
    /// fica pronto quando ela termina (o `.ipynb` dele pode nem existir ainda).
    private func publishServerStatus() {
        for id in notebooks.keys {
            if case .ready = server, let endpoint {
                if notebooks[id]?.busy != true { notebooks[id]?.status = .ready(endpoint.labURL(notebook: id)) }
            } else {
                notebooks[id]?.status = server
            }
        }
    }

    public func stop() async {
        endpoint = nil
        server = .idle
        await runtime.stop()
    }

    /// A frase que o usuário vê quando o notebook não abre: o motivo de verdade e o que fazer.
    static func describe(_ error: Error) -> String {
        if let failure = error as? JupyterServer.Failure { return message(for: failure) }
        if case ActionError.failed(_, let message) = error { return message }
        return error.localizedDescription
    }

    static func message(for failure: JupyterServer.Failure) -> String {
        switch failure {
        case .uvMissing:
            return String(localized: "Notebooks need uv, which is not installed on this Mac. Install it in a terminal with: curl -LsSf https://astral.sh/uv/install.sh | sh (or: brew install uv). Then open the notebook again.", bundle: .module)
        case .offline(let detail):
            return String(localized: "Jupyter could not be downloaded: this Mac seems to be offline. The first notebook needs the internet once, to download JupyterLab and pandas. Connect and open the notebook again. (\(detail))", bundle: .module)
        case .portTaken:
            return String(localized: "Jupyter could not start because another program took its port. Open the notebook again.", bundle: .module)
        case .stopped(let detail):
            return detail.isEmpty
                ? String(localized: "Jupyter stopped while starting and left no message. Open the notebook again.", bundle: .module)
                : String(localized: "Jupyter stopped while starting: \(detail)", bundle: .module)
        case .noAnswer(let minutes, let detail):
            return detail.isEmpty
                ? String(localized: "Jupyter did not answer after \(minutes) minutes. Open the notebook again.", bundle: .module)
                : String(localized: "Jupyter did not answer after \(minutes) minutes. Its last message: \(detail)", bundle: .module)
        case .launch(let why):
            return String(localized: "Jupyter could not be started: \(why)", bundle: .module)
        }
    }

    // MARK: Ações

    /// `openTab(id, inSession)`: `select(<datasetId>|session)` vem de um dataset aberto numa sessão e abre o notebook ali.
    public func register(in registry: ActionRegistry, openTab: @escaping @MainActor (String, Bool) -> Void) throws {
        try registry.register(.datasetNotebook) { [unowned self] arg in
            let parts = (arg.value ?? "").split(separator: "|", maxSplits: 1).map(String.init)
            guard arg.kind == .select, let datasetID = parts.first, !datasetID.isEmpty else {
                throw ActionError.failed(.datasetNotebook, message: "expected select(<datasetId>) or select(<datasetId>|session)")
            }
            let inSession = parts.count == 2 && parts[1] == "session"
            guard let name = datasets.name(of: datasetID) else { throw ActionError.failed(.datasetNotebook, message: "No such dataset.") }
            let id = Self.notebookID(for: name)
            if notebooks[id] == nil { notebooks[id] = Notebook(id: id, selected: [datasetID], loaded: [], status: .starting("")) }
            openTab(id, inSession)
            // `apply` já deixa o motivo no notebook quando a abertura falha.
            Task { [weak self] in _ = try? await self?.open(datasetID: datasetID) }
            return id
        }
        try registry.register(.notebookToggleDataset) { [unowned self] arg in
            guard arg.kind == .select, let raw = arg.value, let bar = raw.firstIndex(of: "|") else {
                throw ActionError.failed(.notebookToggleDataset, message: "expected select(<notebookId>|<datasetId>)")
            }
            try toggle(String(raw[..<bar]), dataset: String(raw[raw.index(after: bar)...]))
            return raw
        }
        try registry.register(.notebookAddDataset) { [unowned self] arg in
            guard arg.kind == .select, let raw = arg.value, let bar = raw.firstIndex(of: "|") else {
                throw ActionError.failed(.notebookAddDataset, message: "expected select(<notebookId>|<datasetId>)")
            }
            try add(String(raw[..<bar]), dataset: String(raw[raw.index(after: bar)...]))
            return raw
        }
        try registry.register(.notebookApply) { [unowned self] arg in
            guard arg.kind == .select, let id = arg.value else { throw ActionError.failed(.notebookApply, message: "expected select(<notebookId>)") }
            try await apply(id)
            return id
        }
    }
}
