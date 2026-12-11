import Foundation

// MARK: - Aviso de versão nova
//
// O Racky sai como DMG nas releases do GitHub (`gabrielgreco1/racky`), sem notarização e sem feed assinado: o app não se
// atualiza sozinho. Aqui ele só PERGUNTA ao GitHub qual é a versão mais nova e avisa; quem atualiza é o usuário, com o comando
// do instalador ou pela página da release. O pedido não leva nada do usuário: sem identificador, sem versão, sem cookie, com um
// User-Agent fixo. O mesmo repositório guarda as releases do runtime (`runtime-<v>`), que já tiveram o rótulo "latest": por isso
// a lista inteira é lida e só contam as tags `v<major>.<minor>.<patch>` que não são rascunho nem pré-lançamento.

/// Uma release do app publicada no GitHub.
public struct AppRelease: Codable, Hashable, Sendable {
    public var version: AppVersion
    /// Título da release (`Racky 0.2.0`); sem título, o nome com a versão.
    public var title: String
    /// Notas em texto puro, aparadas (`ReleaseNotes.plainText`). Vazio quando a release não tem notas.
    public var notes: String

    public init(version: AppVersion, title: String, notes: String) { self.version = version; self.title = title; self.notes = notes }

    /// Página da release. Montada da versão, nunca copiada da resposta: o link que o app abre é sempre do repositório do Racky.
    public var pageURL: URL { UpdateSource.releasesPage.appendingPathComponent("tag").appendingPathComponent(version.tag) }
}

/// De onde vem a resposta e como atualizar.
public enum UpdateSource {
    public static let repository = "gabrielgreco1/racky"
    /// Lista de releases (a mais nova primeiro). Sem versão nem identificador na URL.
    public static let releasesAPI = URL(string: "https://api.github.com/repos/\(repository)/releases?per_page=30")!
    public static let releasesPage = URL(string: "https://github.com/\(repository)/releases")!
    /// O comando de uma linha do instalador. É o mesmo texto do `site/index.html`, do `README.md` e do cabeçalho do
    /// `site/install.sh`; o teste `installCommandMatchesTheLandingPageAndTheReadme` falha se algum deles mudar sozinho.
    public static let installCommand = "curl -fsSL https://github.com/\(repository)/releases/latest/download/install.sh | bash"
    /// Cabeçalhos do pedido, todos fixos. `User-Agent` e `Accept-Language` substituem os que o `URLSession` montaria com o nome
    /// do app, o build, a versão do sistema e os idiomas do usuário.
    public static let requestHeaders = [
        "Accept": "application/vnd.github+json",
        "Accept-Language": "en",
        "User-Agent": "Racky",
        "X-GitHub-Api-Version": "2022-11-28",
    ]
}

/// Lê a resposta de `GET /repos/<repo>/releases`. Puro: JSON entra, release sai.
public enum GitHubReleaseList {
    /// A release do app de maior versão. `nil` quando o JSON não é uma lista. `.some(nil)` quando a lista não tem release do app.
    public static func latestAppRelease(in data: Data) -> AppRelease?? {
        guard let list = (try? JSONSerialization.jsonObject(with: data)) as? [Any] else { return nil }
        var best: AppRelease?
        for case let item as [String: Any] in list {
            // `draft` e `prerelease` ausentes contam como verdadeiros: na dúvida, a release não é oferecida.
            guard let tag = item["tag_name"] as? String, let version = AppVersion(releaseTag: tag),
                  (item["draft"] as? Bool) == false, (item["prerelease"] as? Bool) == false else { continue }
            if let best, best.version >= version { continue }
            let name = (item["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            best = AppRelease(
                version: version, title: name.isEmpty ? "Racky \(version)" : ReleaseNotes.singleLine(name),
                notes: ReleaseNotes.plainText(item["body"] as? String ?? ""))
        }
        return .some(best)
    }
}

/// As notas de uma release chegam em Markdown (`gh release create --generate-notes`). O sheet mostra texto puro e curto.
public enum ReleaseNotes {
    public static let defaultLimit = 1_500

    public static func plainText(_ markdown: String, limit: Int = defaultLimit) -> String {
        var text = markdown.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
        text = text.replacingOccurrences(of: "<!--[\\s\\S]*?-->", with: "", options: .regularExpression)
        // [texto](url) vira só o texto; negrito, itálico de sublinhado duplo e crases saem.
        text = text.replacingOccurrences(of: "\\[([^\\]\\n]*)\\]\\([^)\\n]*\\)", with: "$1", options: .regularExpression)
        for mark in ["**", "__", "`"] { text = text.replacingOccurrences(of: mark, with: "") }
        var lines: [String] = []
        for raw in text.split(separator: "\n", omittingEmptySubsequences: false) {
            var line = raw.trimmingCharacters(in: .whitespaces)
            line = line.replacingOccurrences(of: "^#{1,6}\\s*", with: "", options: .regularExpression)
            line = line.replacingOccurrences(of: "^[*+-]\\s+", with: "• ", options: .regularExpression)
            if line.isEmpty, lines.last?.isEmpty ?? true { continue }  // uma linha em branco no máximo, nenhuma no começo
            lines.append(line)
        }
        while lines.last?.isEmpty == true { lines.removeLast() }
        return truncated(lines.joined(separator: "\n"), limit: limit)
    }

    /// Título numa linha só, sem controle nem quebra.
    static func singleLine(_ text: String) -> String {
        truncated(text.split(whereSeparator: \.isNewline).joined(separator: " "), limit: 120)
    }

    /// Corta no fim de uma linha (ou de uma palavra) e marca o corte com reticências.
    static func truncated(_ text: String, limit: Int) -> String {
        guard text.count > limit, limit > 0 else { return text }
        var head = String(text.prefix(limit))
        if let cut = head.lastIndex(where: \.isNewline) ?? head.lastIndex(of: " "), cut > head.startIndex { head = String(head[..<cut]) }
        return head.trimmingCharacters(in: .whitespacesAndNewlines) + "…"
    }
}

/// O que fica no disco entre uma checagem e outra. O `etag` só vale junto com o `latest` gravado com ele: um `304` quer dizer
/// "a lista é a mesma", então a resposta lida da última vez continua sendo a verdadeira.
public struct UpdateCheckState: Codable, Equatable, Sendable {
    public var etag: String?
    public var latest: AppRelease?
    public var lastCheckedAt: Date?
    /// "Skip This Version": o aviso fica escondido até aparecer uma versão maior que esta.
    public var skipped: AppVersion?

    public init(etag: String? = nil, latest: AppRelease? = nil, lastCheckedAt: Date? = nil, skipped: AppVersion? = nil) {
        self.etag = etag; self.latest = latest; self.lastCheckedAt = lastCheckedAt; self.skipped = skipped
    }
}

/// Arquivo JSON do estado. Só dados públicos da release e a escolha de pular; arquivo ilegível vale como estado vazio.
public struct UpdateStateStore: Sendable {
    public let url: URL
    public init(url: URL) { self.url = url }

    public func load() -> UpdateCheckState {
        guard let data = try? Data(contentsOf: url) else { return UpdateCheckState() }
        return (try? JSONDecoder().decode(UpdateCheckState.self, from: data)) ?? UpdateCheckState()
    }

    public func save(_ state: UpdateCheckState) {
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? JSONEncoder().encode(state).write(to: url, options: .atomic)
    }
}

public enum UpdateCheckResult: Sendable, Equatable {
    /// Existe uma release mais nova que este build (pulada ou não: quem pediu a checagem decide o que mostrar).
    case updateAvailable(AppRelease)
    case upToDate
    /// Sem rede, limite de pedidos, resposta inesperada. Nada muda no estado; a próxima checagem tenta de novo.
    case failed
    /// Build sem versão de verdade (desenvolvimento, testes): nenhum pedido é feito.
    case unavailable
}

/// Transporte HTTP injetável, com a mesma forma do `S3Client.Transport` e do `PrefectClient`: os testes passam um closure com
/// respostas fixture e nunca tocam a rede.
public typealias UpdateTransport = @Sendable (URLRequest) async throws -> (Data, HTTPURLResponse)

/// Pergunta ao GitHub pela release mais nova do app e guarda a resposta. Um pedido condicional (`If-None-Match`) por checagem.
public actor UpdateChecker {
    /// Entre duas checagens automáticas com o app aberto.
    public static let interval: TimeInterval = 24 * 3600
    /// Ao abrir, uma checagem feita há menos que isto não é repetida (abrir e fechar várias vezes não vira vários pedidos).
    public static let launchFloor: TimeInterval = 3600
    /// Depois de uma falha, quanto esperar. Um Mac que acorda sem rede falha na hora; sem isto ele só tentaria no dia seguinte.
    public static let retryAfterFailure: TimeInterval = 3600

    public nonisolated let installed: InstalledVersion?
    private let store: UpdateStateStore
    private let transport: UpdateTransport
    private let endpoint: URL
    private let now: @Sendable () -> Date
    private var loaded: UpdateCheckState?
    private var lastFailureAt: Date?

    public init(
        installed: InstalledVersion?, store: UpdateStateStore, transport: @escaping UpdateTransport = UpdateChecker.urlSession,
        endpoint: URL = UpdateSource.releasesAPI, now: @escaping @Sendable () -> Date = { Date() }
    ) {
        self.installed = installed; self.store = store; self.transport = transport; self.endpoint = endpoint; self.now = now
    }

    /// Sessão efêmera: sem cookies, sem cache em disco (o `ETag` é tratado aqui) e sem esperar a rede voltar.
    public static let urlSession: UpdateTransport = { request in
        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.urlCache = nil
        config.waitsForConnectivity = false
        let (data, response) = try await URLSession(configuration: config).data(for: request)
        guard let http = response as? HTTPURLResponse else { throw URLError(.badServerResponse) }
        return (data, http)
    }

    private var state: UpdateCheckState {
        get {
            if let loaded { return loaded }
            let fresh = store.load()
            loaded = fresh
            return fresh
        }
        set { loaded = newValue; store.save(newValue) }
    }

    /// A release a anunciar agora, sem ir à rede: a última conhecida, se for mais nova que este build e não tiver sido pulada.
    public func notice() -> AppRelease? {
        guard let release = knownUpdate() else { return nil }
        if let skipped = state.skipped, release.version <= skipped { return nil }
        return release
    }

    /// A última release conhecida, se for mais nova que este build (pulada ou não).
    public func knownUpdate() -> AppRelease? {
        guard let installed, let latest = state.latest, installed.isOlder(than: latest.version) else { return nil }
        return latest
    }

    /// "Skip This Version".
    public func skip(_ version: AppVersion) { state.skipped = version }

    /// Já passou `minimumAge` desde a última checagem que deu certo (e o prazo de nova tentativa desde a última falha)?
    public func isDue(minimumAge: TimeInterval) -> Bool {
        guard installed != nil else { return false }
        let time = now()
        if let failed = lastFailureAt, time.timeIntervalSince(failed) < Self.retryAfterFailure, time >= failed { return false }
        guard let last = state.lastCheckedAt, time >= last else { return true }  // relógio voltou para trás: checa
        return time.timeIntervalSince(last) >= minimumAge
    }

    /// Checagem automática: só vai à rede se estiver na hora. `nil` = não era hora.
    public func checkIfDue(minimumAge: TimeInterval) async -> UpdateCheckResult? {
        guard isDue(minimumAge: minimumAge) else { return nil }
        return await check()
    }

    /// Uma checagem agora: um pedido condicional. O estado só muda depois da resposta, então duas checagens ao mesmo tempo
    /// (a automática e a do menu) terminam gravando a mesma coisa.
    public func check() async -> UpdateCheckResult {
        guard installed != nil else { return .unavailable }
        var request = URLRequest(url: endpoint, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15)
        request.httpMethod = "GET"
        request.httpShouldHandleCookies = false
        for (name, value) in UpdateSource.requestHeaders { request.setValue(value, forHTTPHeaderField: name) }
        let sentETag = state.etag
        if let sentETag { request.setValue(sentETag, forHTTPHeaderField: "If-None-Match") }
        guard let (body, response) = try? await transport(request) else { return failed() }
        switch response.statusCode {
        case 304:
            // Só faz sentido para um pedido que levou o `ETag`; sem ele, a resposta não diz qual é a lista.
            guard sentETag != nil else { return failed() }
        case 200:
            guard let latest = GitHubReleaseList.latestAppRelease(in: body) else { return failed() }
            var next = state
            next.latest = latest
            next.etag = response.value(forHTTPHeaderField: "ETag")
            loaded = next
        default:
            return failed()
        }
        lastFailureAt = nil
        var next = state
        next.lastCheckedAt = now()
        state = next
        if let update = knownUpdate() { return .updateAvailable(update) }
        return .upToDate
    }

    private func failed() -> UpdateCheckResult {
        lastFailureAt = now()
        return .failed
    }
}
