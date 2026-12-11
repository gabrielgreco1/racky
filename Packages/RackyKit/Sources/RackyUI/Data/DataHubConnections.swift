import Foundation
import RackyCore
import RackyPlatform
import RackyProtocol
import RackyStore

/// O que a tela de flow runs mostra.
public enum PrefectRunsFilter: String, CaseIterable, Sendable {
    case running, scheduled, failed

    var states: [PrefectClient.StateType] {
        switch self {
        case .running: [.running, .pending, .cancelling]
        case .scheduled: [.scheduled]
        case .failed: [.failed, .crashed]
        }
    }

    /// Falhas: só as das últimas 24 h; agendados: os próximos (a partir de agora).
    func since(now: Date) -> Date? {
        switch self {
        case .running: nil
        case .scheduled: now
        case .failed: now.addingTimeInterval(-86_400)
        }
    }
}

/// Última leitura dos flow runs de um Prefect.
public struct PrefectRunsState: Equatable, Sendable {
    public var rows: [PrefectClient.FlowRun] = []
    public var deployments: [String: String] = [:]
    public var error: String?
    public var loadedAt: Date?
    public var loading = false
}

/// Um segredo salvo que o cofre não entregou, com a frase já pronta para a tela (o que houve e o que fazer).
struct SavedCredentialUnavailable: Error, Equatable {
    let message: String
}

extension DataHubController {
    static let savedKey = "data.connections"

    /// A frase para um segredo salvo que não pôde ser lido. O Keychain negar o acesso não é "o segredo sumiu": dizer "remova a conexão"
    /// nesse caso levava o usuário a apagar uma credencial que está intacta.
    static func vaultMessage(_ error: any Error, missing: String) -> String {
        switch SecretReadFailure(error) {
        case .keyUnavailable:
            String(localized: "Racky can't read its vault key from the Keychain, so it can't use this saved credential. Nothing was lost. Quit and reopen Racky, then choose Always Allow when macOS asks for the login keychain password.", bundle: .module)
        case .undecryptable:
            String(localized: "The saved credential can't be decrypted with the vault key in this Mac's Keychain. Remove the connection and add it again.", bundle: .module)
        case .missing: missing
        }
    }

    /// O login salvo de um Prefect. Uma conexão que tem credencial nunca lê sem ela: se o cofre não a entrega, é erro (antes o pedido
    /// saía sem login e a tela mostrava o 401 do servidor como se a senha estivesse errada).
    func prefectAuth(_ entry: SavedConnection) async throws -> PrefectClient.Auth {
        guard let secretID = entry.secretID else { return .none }
        let missing = String(localized: "The saved login of this connection is not in the vault. Remove the connection and add it again.", bundle: .module)
        guard let vault else { throw SavedCredentialUnavailable(message: missing) }
        do {
            let value = try await vault.reveal(id: secretID)
            return entry.auth == .basic ? .basic(value.text) : .apiKey(value.text)
        } catch {
            throw SavedCredentialUnavailable(message: Self.vaultMessage(error, missing: missing))
        }
    }

    static func describePrefect(_ error: any Error) -> String {
        if let failure = error as? PrefectClient.Failure { return failure.description }
        if let failure = error as? SavedCredentialUnavailable { return failure.message }
        return error.localizedDescription
    }

    /// Liga o banco do app: carrega as conexões salvas e abre o cofre das senhas.
    public func attach(store: RackyStore, vault: SecretVault? = nil) async {
        self.store = store
        self.vault = vault ?? SecretVault(store: store, keyring: .system)
        saved = (try? await store.uiState(Self.savedKey, as: [SavedConnection].self)) ?? []
        rebuildConnections()
    }

    /// Exemplo (se ligado) + as salvas + os bancos dos computadores.
    func rebuildConnections() {
        connections = (isDemo ? DataHubFixtures.connections : []) + saved.map { savedConnection($0) } + computerDatabases.map { computerConnection($0) }
    }

    /// Id da conexão de um banco de computador (estável enquanto o cluster vive no mesmo lugar).
    static func computerConnectionID(_ database: ComputerDatabase) -> String { "cdb:\(database.id)" }

    func computerDatabase(_ connection: String) -> ComputerDatabase? {
        computerDatabases.first { Self.computerConnectionID($0) == connection }
    }

    private func computerConnection(_ database: ComputerDatabase) -> DataConnection {
        let id = Self.computerConnectionID(database)
        let entry = SavedConnection(id: id, kind: .postgres, name: "\(database.computer) · \(database.path)", url: "", auth: .none, secretID: nil)
        var c = entry.connection
        c.address = String(localized: "In computer \(database.computer)", bundle: .module)
        c.tags = [String(localized: "computer", bundle: .module)]
        c.children = postgresChildren(of: entry)
        return c
    }

    /// O app achou (ou perdeu) bancos nos computadores: entram na árvore e os novos têm o catálogo lido.
    public func setComputerDatabases(_ databases: [ComputerDatabase]) async {
        guard databases != computerDatabases else { return }  // a passada de 10 s repete a lista: só muda a árvore quando muda
        let before = Set(computerDatabases.map(Self.computerConnectionID))
        computerDatabases = databases
        rebuildConnections()
        for database in databases where !before.contains(Self.computerConnectionID(database)) {
            await loadCatalog(Self.computerConnectionID(database))
        }
    }

    private func savedConnection(_ s: SavedConnection) -> DataConnection {
        var c = s.connection
        if s.kind == .prefect {
            c.children = [DataNode(id: "\(s.id)/runs", kind: .runs, name: String(localized: "Flow runs", bundle: .module))]
        } else if s.kind.speaksLiveSQL {
            c.children = postgresChildren(of: s)
        }
        if s.kind == .s3 { c.children = s3RootChildren(s) }
        return c
    }

    // MARK: Formulário

    func startConnecting(_ kind: DataConnectionKind?) {
        connecting = kind
        connectError = nil
        connectDraft = ConnectDraft()  // cada formulário começa vazio; ao voltar, o que foi digitado some
    }

    /// Os campos do formulário de conexão aberto. O formulário escreve aqui e "Test and connect" lê daqui.
    struct ConnectDraft: Equatable {
        var name = ""
        var url = ""
        var auth = SavedConnection.AuthKind.basic
        var user = ""
        var secret = ""
        var host = ""
        var database = ""
        // Amazon S3. Abre no perfil do AWS CLI: em empresa o acesso costuma ser por SSO.
        var s3Mode = S3Settings.Mode.profile
        var accessKey = ""
        var sessionToken = ""
        var profile = ""
        var region = "us-east-1"
        var bucket = ""

        /// O que cada formulário manda: Postgres só a connection string; os do helper, campos soltos ou a URL; Prefect, URL e login.
        func form(for kind: DataConnectionKind?) -> ConnectForm {
            if kind?.speaksPostgres == true {
                return ConnectForm(name: name, url: "", auth: .connectionString, user: "", secret: secret)
            }
            if kind?.speaksHelper == true {
                return ConnectForm(name: name, url: url, auth: .connectionString, user: user, secret: secret, host: host, database: database)
            }
            return ConnectForm(name: name, url: url, auth: auth, user: user, secret: secret)
        }

        var s3Form: S3ConnectForm {
            S3ConnectForm(
                name: name, mode: s3Mode, region: region, bucket: bucket, accessKey: accessKey, secret: secret, sessionToken: sessionToken,
                profile: profile)
        }
    }

    /// O que o formulário manda: testa e, se responder, salva (a senha vai para o cofre, aqui só o id).
    struct ConnectForm: Decodable {
        var name: String
        var url: String
        var auth: SavedConnection.AuthKind
        var user: String?
        var secret: String?
        /// MySQL, SQL Server, Oracle: campos soltos (a senha vem em `secret`); `url` colada tem a vez.
        var host: String?
        var database: String?
    }

    func saveConnection(_ form: ConnectForm) async -> Bool {
        if let kind = connecting, kind.speaksLiveSQL { return await savePostgres(form, kind: kind) }
        guard let kind = connecting, kind == .prefect else { connectError = String(localized: "This connection type is not available yet.", bundle: .module); return false }
        guard let url = PrefectClient.apiURL(from: form.url) else { connectError = String(localized: "The server URL is not valid.", bundle: .module); return false }
        let auth: PrefectClient.Auth
        switch form.auth {
        case .none: auth = .none
        case .basic: auth = .basic("\(form.user ?? ""):\(form.secret ?? "")")
        case .apiKey: auth = .apiKey(form.secret ?? "")
        case .connectionString: auth = .none
        }
        connectBusy = true
        defer { connectBusy = false }
        do {
            try await PrefectClient(baseURL: url, auth: auth, transport: prefectTransport).check()
        } catch {
            connectError = (error as? PrefectClient.Failure)?.description ?? error.localizedDescription
            return false
        }
        let id = "conn-\(UUID().uuidString.lowercased().prefix(8))"
        // A senha tem de estar no cofre antes de a conexão existir: salva sem ela, a conexão passava a ler sem login nenhum.
        var secretID: UUID?
        if form.auth != .none {
            let value = form.auth == .basic ? "\(form.user ?? ""):\(form.secret ?? "")" : (form.secret ?? "")
            let name = form.name.isEmpty ? kind.title : form.name
            guard let vault else {
                connectError = String(localized: "The secure vault is not available, so the password cannot be stored. Nothing was saved.", bundle: .module)
                return false
            }
            do {
                secretID = try await vault.create(NewSecret(
                    name: "\(name) · \(kind.title) connection (\(id))", value: value, kind: .envVar, delivery: .sidecarOnly,
                    note: String(localized: "Data connection credential: only Racky reads it, never an agent's terminal.", bundle: .module))).id
            } catch {
                connectError = String(localized: "The password could not be stored in this Mac's secure vault, so the connection was not saved. Try again.", bundle: .module)
                return false
            }
        }
        let entry = SavedConnection(
            id: id, kind: kind, name: form.name.isEmpty ? kind.title : form.name, url: url.absoluteString, auth: form.auth, secretID: secretID)
        saved.append(entry)
        try? await store?.setUIState(Self.savedKey, saved)
        rebuildConnections()
        connecting = nil
        connectError = nil
        showingConnect = false
        expanded.insert(id)
        open(.runs(connection: id))
        return true
    }

    func removeConnection(_ id: String) async {
        guard let entry = saved.first(where: { $0.id == id }) else { return }
        if let secretID = entry.secretID { try? await vault?.delete(id: secretID) }
        saved.removeAll { $0.id == id }
        try? await store?.setUIState(Self.savedKey, saved)
        for object in tabs where object.connectionID == id { close(object) }
        runs[id] = nil
        forgetPostgres(id)
        forgetS3(id)
        rebuildConnections()
    }

    // MARK: Prefect

    func filter(of connection: String) -> PrefectRunsFilter { runsFilter[connection] ?? .running }

    func setRunsFilter(_ filter: PrefectRunsFilter, for connection: String) async {
        runsFilter[connection] = filter
        await refreshRuns(connection)
    }

    /// Relê os flow runs do filtro escolhido (a tela chama a cada 5 s enquanto está aberta).
    func refreshRuns(_ connection: String) async {
        guard let entry = saved.first(where: { $0.id == connection }), let url = URL(string: entry.url) else { return }
        var state = runs[connection] ?? PrefectRunsState()
        state.loading = true
        runs[connection] = state
        let filter = filter(of: connection)
        do {
            let client = PrefectClient(baseURL: url, auth: try await prefectAuth(entry), transport: prefectTransport)
            let rows = try await client.flowRuns(states: filter.states, since: filter.since(now: now()), limit: 100)
            let missing = Set(rows.compactMap(\.deploymentID)).subtracting(state.deployments.keys)
            if !missing.isEmpty, let names = try? await client.deploymentNames(ids: Array(missing)) {
                state.deployments.merge(names) { $1 }
            }
            state.rows = rows
            state.error = nil
            state.loadedAt = now()
        } catch {
            state.error = Self.describePrefect(error)
        }
        state.loading = false
        runs[connection] = state
    }
}

// MARK: Saúde das conexões

/// Se uma conexão responde, para o explorer mostrar ao lado do nome sem precisar abrir. `short` cabe na linha; `message` vai no tooltip.
public enum ConnectionHealth: Equatable, Sendable {
    case checking
    /// Respondeu; o detalhe é o que vale mostrar ("41 tables").
    case ok(String?)
    /// Nada respondeu no endereço (servidor desligado, porta errada, rede).
    case offline(String)
    /// Respondeu mas recusou as credenciais.
    case refused(String)
    /// Outro erro (TLS, resposta estranha, cofre).
    case failed(String)

    public var short: String {
        switch self {
        case .checking: String(localized: "Checking…", bundle: .module)
        case .ok(let detail): detail ?? String(localized: "Connected", bundle: .module)
        case .offline: String(localized: "Not running", bundle: .module)
        case .refused: String(localized: "Login refused", bundle: .module)
        case .failed: String(localized: "Error", bundle: .module)
        }
    }

    public var message: String {
        switch self {
        case .checking: String(localized: "Racky is checking this connection.", bundle: .module)
        case .ok: String(localized: "This connection answers.", bundle: .module)
        case .offline(let why), .refused(let why), .failed(let why): why
        }
    }

    public var isOK: Bool { if case .ok = self { true } else { false } }

    init(postgres error: Error) {
        let text = DataHubController.describe(error)
        switch error as? PostgresConnector.Failure {
        case .unreachable?, .timeout?: self = .offline(text)
        case .auth?: self = .refused(text)
        default: self = .failed(text)
        }
    }

    init(prefect error: Error) {
        switch error as? PrefectClient.Failure {
        case .unreachable(let why)?: self = .offline(String(localized: "Nothing answers at this address (\(why)). Start the server with prefect server start.", bundle: .module))
        case .unauthorized?: self = .refused(PrefectClient.Failure.unauthorized.description)
        case let failure?: self = .failed(failure.description)
        case nil: self = .failed(DataHubController.describePrefect(error))
        }
    }
}

extension DataHubController {
    /// Quanto esperar entre checagens: quem falhou é olhado de novo logo; quem está bem, de vez em quando.
    static let healthRetry: TimeInterval = 30
    static let healthRefresh: TimeInterval = 300

    /// Começa a checar as conexões salvas (uma vez agora e depois a cada 30 s, só o que venceu).
    public func startHealthChecks() {
        guard healthTask == nil else { return }
        healthTask = Task { [weak self] in
            while !Task.isCancelled {
                await self?.checkConnections()
                try? await Task.sleep(for: .seconds(Self.healthRetry))
            }
        }
    }

    /// Checa as conexões cuja última checagem venceu. Postgres/Supabase e os bancos do helper leem o catálogo (o que também enche a árvore); Prefect lê 1 run.
    func checkConnections() async {
        let current = now()
        for entry in saved {
            let due = (health[entry.id]?.isOK ?? false) ? Self.healthRefresh : Self.healthRetry
            if let last = healthCheckedAt[entry.id], current.timeIntervalSince(last) < due { continue }
            // Ler o segredo desta conexão pode ser a primeira leitura do Keychain, e no app atualizado ela abre o diálogo de senha do
            // macOS. Quem abre esse diálogo é um gesto do usuário, não esta checagem ao iniciar: ela espera (sem contar como feita).
            if entry.secretID != nil, !(await backgroundMayReadVault()) { continue }
            healthCheckedAt[entry.id] = current
            if entry.kind.speaksLiveSQL {
                await loadCatalog(entry.id, openFirstSchema: false)
            } else if entry.kind == .prefect {
                await checkPrefect(entry)
            }
        }
    }

    /// A checagem de segundo plano pode ler o cofre? Sim se o usuário já abriu a área Data nesta execução, ou se a chave já foi lida
    /// (ou negada: aí a leitura falha na hora, sem diálogo). Só com o Keychain ainda intocado ela espera.
    func backgroundMayReadVault() async -> Bool {
        if dataPageWasShown { return true }
        guard let vault else { return true }
        return await vault.keyAccess() != .notRead
    }

    /// A área Data apareceu (o usuário a abriu): a checagem das conexões roda já e, daqui em diante, pode ler o cofre.
    public func dataPageShown() async {
        guard !dataPageWasShown else { return }
        dataPageWasShown = true
        await checkConnections()
    }

    func checkPrefect(_ entry: SavedConnection) async {
        guard let url = URL(string: entry.url) else { health[entry.id] = .failed(PrefectClient.Failure.badURL.description); return }
        if health[entry.id] == nil { health[entry.id] = .checking }
        do {
            try await PrefectClient(baseURL: url, auth: try await prefectAuth(entry), transport: prefectTransport).check()
            health[entry.id] = .ok(nil)
        } catch {
            health[entry.id] = ConnectionHealth(prefect: error)
        }
    }
}
