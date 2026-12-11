import Foundation
import Testing

@testable import RackyCore

/// Aviso de versão nova: comparação de versões, leitura da lista de releases, pedido condicional e estado em disco.
/// Nenhum teste fala com o GitHub: o transporte é um closure com respostas fixture.

/// Transporte de mentira: guarda os pedidos e responde com a fila de respostas (a última se repete).
private final class FakeGitHub: @unchecked Sendable {
    struct Reply { var status: Int; var body: String; var etag: String? }
    private let lock = NSLock()
    private var _requests: [URLRequest] = []
    private var replies: [Reply]
    private var failing = false

    init(_ replies: [Reply]) { self.replies = replies }

    var requests: [URLRequest] { lock.withLock { _requests } }
    /// Sem rede: o transporte lança.
    func setFailing(_ on: Bool) { lock.withLock { failing = on } }
    /// A próxima resposta, uma vez só; depois a fila segue.
    func once(_ reply: Reply) { lock.withLock { replies.insert(reply, at: 0) } }
    /// Daqui em diante, sempre esta resposta.
    func always(_ reply: Reply) { lock.withLock { replies = [reply] } }

    var transport: UpdateTransport {
        { [self] request in
            let reply: Reply? = lock.withLock {
                _requests.append(request)
                if failing { return nil }
                return replies.count > 1 ? replies.removeFirst() : replies.first
            }
            guard let reply, let url = request.url else { throw URLError(.notConnectedToInternet) }
            var headers = ["Content-Type": "application/json"]
            if let etag = reply.etag { headers["ETag"] = etag }
            guard let response = HTTPURLResponse(url: url, statusCode: reply.status, httpVersion: "HTTP/1.1", headerFields: headers) else {
                throw URLError(.badServerResponse)
            }
            return (Data(reply.body.utf8), response)
        }
    }
}

/// Relógio de mentira.
private final class FakeClock: @unchecked Sendable {
    private let lock = NSLock()
    private var value: Date
    init(_ start: Date = Date(timeIntervalSince1970: 1_800_000_000)) { value = start }
    var now: Date { lock.withLock { value } }
    func advance(_ seconds: TimeInterval) { lock.withLock { value += seconds } }
}

private enum Fixtures {
    static func release(_ tag: String, name: String? = nil, body: String = "", draft: Bool = false, prerelease: Bool = false) -> String {
        let fields: [String: Any] = [
            "tag_name": tag, "name": name ?? tag, "body": body, "draft": draft, "prerelease": prerelease,
            "html_url": "https://example.invalid/not-used", "assets": [["name": "Racky.dmg", "download_count": 7]],
        ]
        let data = (try? JSONSerialization.data(withJSONObject: fields)) ?? Data()
        return String(decoding: data, as: UTF8.self)
    }

    static func list(_ releases: String...) -> String { "[" + releases.joined(separator: ",") + "]" }

    /// A lista como o repositório a devolve: a release do runtime é a mais recente e leva o rótulo "latest".
    static let mixed = list(
        release("runtime-0.4.0", name: "Computer runtime 0.4.0"),
        release("v0.3.0-rc1", name: "Racky 0.3.0 RC 1", prerelease: true),
        release("v0.2.1", name: "Racky 0.2.1", body: "## What's Changed\r\n* Terminals reconnect after sleep by @someone in https://github.com/gabrielgreco1/racky/pull/12\r\n\r\n**Full Changelog**: https://github.com/gabrielgreco1/racky/compare/v0.2.0...v0.2.1"),
        release("v0.9.0", name: "Draft of the future", draft: true),
        release("v0.2.0", name: "Racky 0.2.0"))
}

private func temporaryStore() -> UpdateStateStore {
    UpdateStateStore(url: FileManager.default.temporaryDirectory.appendingPathComponent("racky-update-\(UUID().uuidString)/update-check.json"))
}

private func installed(_ text: String) -> InstalledVersion? { InstalledVersion(bundleVersion: text) }

@Suite struct AppVersionTests {
    @Test func comparesByNumberNotByText() throws {
        let ten = try #require(AppVersion(releaseTag: "v0.10.0"))
        let nine = try #require(AppVersion(releaseTag: "v0.9.9"))
        #expect(ten > nine, "0.10.0 é mais novo que 0.9.9 (comparação de texto diria o contrário)")
        #expect(try #require(AppVersion(releaseTag: "v1.0.0")) > ten)
        #expect(try #require(AppVersion(releaseTag: "v0.10.1")) > ten)
        #expect(try #require(AppVersion(releaseTag: "v2.0.0")) > #require(AppVersion(releaseTag: "v1.99.99")))
        #expect(AppVersion(releaseTag: "v0.2.0") == AppVersion(0, 2, 0))
        #expect(AppVersion(0, 2, 0).tag == "v0.2.0")
    }

    @Test func onlyExactAppTagsAreVersions() {
        for tag in [
            "runtime-0.4.0", "runtime-v1.0.0", "0.2.0", "v0.2", "v0.2.0.1", "v0.2.0-rc1", "v0.2.0-beta", "v0.2.x", "v.1.2.3", "V1.2.3", "v1..3",
            "v01.2.3", "v1.2.03", "v1.2.3 ", " v1.2.3", "v-1.2.3", "v1.2.3\n", "v99999999999999999999.0.0", "v١.٢.٣", "", "v", "latest",
        ] {
            #expect(AppVersion(releaseTag: tag) == nil, "\(tag.debugDescription) não é uma release do app")
        }
    }

    @Test func aBuildWithoutARealVersionHasNoInstalledVersion() {
        for text in [nil, "", "  ", "dev", "1.0 (dev)", "1.0", "1", "v0.2.0", "0.2.0rc1", "abc.def.ghi"] as [String?] {
            #expect(InstalledVersion(bundleVersion: text) == nil, "\(text ?? "nil")")
        }
        #expect(installed("0.2.0") == InstalledVersion(version: AppVersion(0, 2, 0)))
    }

    @Test func aPrereleaseBuildIsOlderThanItsFinalRelease() throws {
        let rc = try #require(installed("0.3.0-rc1"))
        #expect(rc.isPrerelease && rc.version == AppVersion(0, 3, 0))
        #expect(try #require(installed("0.3.0.rc1")).isPrerelease)
        #expect(rc.isOlder(than: AppVersion(0, 3, 0)))
        #expect(!rc.isOlder(than: AppVersion(0, 2, 9)))
        let final = try #require(installed("0.3.0"))
        #expect(!final.isOlder(than: AppVersion(0, 3, 0)) && final.isOlder(than: AppVersion(0, 3, 1)))
        #expect(try #require(installed("0.9.9")).isOlder(than: AppVersion(0, 10, 0)))
        #expect(try !#require(installed("0.10.0")).isOlder(than: AppVersion(0, 9, 9)))
    }
}

@Suite struct GitHubReleaseListTests {
    @Test func picksTheHighestAppVersionIgnoringRuntimePrereleaseAndDraft() throws {
        let latest = try #require(GitHubReleaseList.latestAppRelease(in: Data(Fixtures.mixed.utf8)) ?? nil)
        #expect(latest.version == AppVersion(0, 2, 1))
        #expect(latest.title == "Racky 0.2.1")
        #expect(latest.pageURL.absoluteString == "https://github.com/gabrielgreco1/racky/releases/tag/v0.2.1", "o link vem da versão, não do html_url")
    }

    @Test func theHighestVersionWinsWhateverTheOrder() throws {
        let body = Fixtures.list(Fixtures.release("v0.9.9"), Fixtures.release("v0.10.0"), Fixtures.release("v0.2.0"))
        #expect(try #require(GitHubReleaseList.latestAppRelease(in: Data(body.utf8)) ?? nil).version == AppVersion(0, 10, 0))
    }

    @Test func aListWithoutAppReleasesIsNotAnError() {
        let body = Fixtures.list(Fixtures.release("runtime-0.4.0"), Fixtures.release("v0.3.0-rc1", prerelease: true))
        #expect(GitHubReleaseList.latestAppRelease(in: Data(body.utf8)) == .some(nil))
        #expect(GitHubReleaseList.latestAppRelease(in: Data("[]".utf8)) == .some(nil))
    }

    @Test func somethingThatIsNotAListIsUnreadable() {
        #expect(GitHubReleaseList.latestAppRelease(in: Data(#"{"message":"API rate limit exceeded"}"#.utf8)) == nil)
        #expect(GitHubReleaseList.latestAppRelease(in: Data("<html>".utf8)) == nil)
    }

    @Test func aReleaseMissingItsFlagsOrWithAStrangeShapeIsSkipped() {
        let body = #"[{"tag_name":"v9.0.0","name":"no flags"}, "text", 3, {"tag_name":7,"draft":false,"prerelease":false}, {"tag_name":"v0.2.0","draft":false,"prerelease":false}]"#
        #expect((GitHubReleaseList.latestAppRelease(in: Data(body.utf8)) ?? nil)?.version == AppVersion(0, 2, 0))
    }

    @Test func aReleaseWithoutATitleIsNamedByItsVersion() {
        let body = #"[{"tag_name":"v0.2.0","name":null,"body":null,"draft":false,"prerelease":false}]"#
        let release = GitHubReleaseList.latestAppRelease(in: Data(body.utf8)) ?? nil
        #expect(release?.title == "Racky 0.2.0" && release?.notes == "")
    }

    @Test func notesBecomePlainTrimmedText() throws {
        let latest = try #require(GitHubReleaseList.latestAppRelease(in: Data(Fixtures.mixed.utf8)) ?? nil)
        #expect(
            latest.notes == """
                What's Changed
                • Terminals reconnect after sleep by @someone in https://github.com/gabrielgreco1/racky/pull/12

                Full Changelog: https://github.com/gabrielgreco1/racky/compare/v0.2.0...v0.2.1
                """)
        let markdown = "<!-- Release notes generated using configuration in .github/release.yml -->\n\n\n# Title\n\n\n- one `code`\n+ [two](https://example.com)\n\n\n"
        #expect(ReleaseNotes.plainText(markdown) == "Title\n\n• one code\n• two")
    }

    @Test func longNotesAreCutAtALineWithAnEllipsis() {
        let long = (1...200).map { "* change number \($0)" }.joined(separator: "\n")
        let text = ReleaseNotes.plainText(long, limit: 100)
        #expect(text.count <= 101 && text.hasSuffix("…"))
        #expect(text.split(separator: "\n").dropLast().allSatisfy { $0.hasPrefix("• change number ") })
        #expect(!text.dropLast().hasSuffix("\n"))
    }
}

@Suite struct UpdateCheckerTests {
    private func checker(_ github: FakeGitHub, installed version: String? = "0.2.0", store: UpdateStateStore = temporaryStore(), clock: FakeClock = FakeClock()) -> UpdateChecker {
        UpdateChecker(installed: InstalledVersion(bundleVersion: version), store: store, transport: github.transport, now: { clock.now })
    }

    @Test func findsTheNewerReleaseAndAnnouncesIt() async throws {
        let github = FakeGitHub([.init(status: 200, body: Fixtures.mixed, etag: "W/\"abc\"")])
        let checker = checker(github)
        guard case .updateAvailable(let release) = await checker.check() else { Issue.record("expected an update"); return }
        #expect(release.version == AppVersion(0, 2, 1))
        #expect(await checker.notice() == release)
    }

    @Test func sameOrOlderReleaseMeansUpToDate() async {
        let github = FakeGitHub([.init(status: 200, body: Fixtures.mixed, etag: nil)])
        #expect(await checker(github, installed: "0.2.1").check() == .upToDate)
        #expect(await checker(github, installed: "0.10.0").check() == .upToDate)
        let none = checker(github, installed: "1.0.0")
        #expect(await none.check() == .upToDate)
        #expect(await none.notice() == nil)
    }

    /// O pedido não leva nada do usuário nem do app: URL fixa, sem versão; cabeçalhos fixos; sem cookies.
    @Test func theRequestCarriesNothingAboutTheUser() async throws {
        let github = FakeGitHub([.init(status: 200, body: Fixtures.mixed, etag: nil)])
        _ = await checker(github, installed: "0.2.0").check()
        let request = try #require(github.requests.first)
        #expect(request.url?.absoluteString == "https://api.github.com/repos/gabrielgreco1/racky/releases?per_page=30")
        #expect(request.httpMethod == "GET" && request.httpBody == nil && !request.httpShouldHandleCookies)
        #expect(request.allHTTPHeaderFields == [
            "Accept": "application/vnd.github+json", "Accept-Language": "en", "User-Agent": "Racky", "X-GitHub-Api-Version": "2022-11-28",
        ])
        #expect(request.cachePolicy == .reloadIgnoringLocalCacheData)
        let text = "\(request.url?.absoluteString ?? "") \(request.allHTTPHeaderFields ?? [:])"
        #expect(!text.contains("0.2.0"), "a versão instalada não vai no pedido")
    }

    /// Pedido condicional: a segunda checagem manda o `ETag` da primeira; um `304` mantém a resposta já lida.
    @Test func theSecondCheckIsConditionalAndA304KeepsTheKnownRelease() async throws {
        let github = FakeGitHub([.init(status: 200, body: Fixtures.mixed, etag: "W/\"abc\""), .init(status: 304, body: "", etag: "W/\"abc\"")])
        let checker = checker(github)
        _ = await checker.check()
        #expect(github.requests[0].value(forHTTPHeaderField: "If-None-Match") == nil)
        guard case .updateAvailable(let release) = await checker.check() else { Issue.record("a 304 keeps the update"); return }
        #expect(release.version == AppVersion(0, 2, 1))
        #expect(github.requests[1].value(forHTTPHeaderField: "If-None-Match") == "W/\"abc\"")
    }

    /// O `ETag` e a resposta sobrevivem a fechar o app: o primeiro pedido depois de reabrir já é condicional.
    @Test func theETagAndTheAnswerSurviveARelaunch() async throws {
        let store = temporaryStore()
        let first = FakeGitHub([.init(status: 200, body: Fixtures.mixed, etag: "\"e1\"")])
        _ = await checker(first, store: store).check()
        let second = FakeGitHub([.init(status: 304, body: "", etag: "\"e1\"")])
        let reopened = checker(second, store: store)
        #expect(await reopened.notice()?.version == AppVersion(0, 2, 1), "o aviso volta sem ir à rede")
        #expect(second.requests.isEmpty)
        guard case .updateAvailable = await reopened.check() else { Issue.record("expected the cached update"); return }
        #expect(second.requests.first?.value(forHTTPHeaderField: "If-None-Match") == "\"e1\"")
        // Depois de atualizar o app, a mesma resposta guardada não anuncia mais nada.
        let updated = checker(second, installed: "0.2.1", store: store)
        #expect(await updated.notice() == nil)
        #expect(await updated.check() == .upToDate)
    }

    @Test func a304WithoutAStoredETagIsAFailureNotAnAnswer() async {
        let github = FakeGitHub([.init(status: 304, body: "", etag: nil)])
        #expect(await checker(github).check() == .failed)
    }

    @Test func aNewListReplacesTheOldAnswerAndTheETag() async throws {
        let github = FakeGitHub([
            .init(status: 200, body: Fixtures.mixed, etag: "\"e1\""),
            .init(status: 200, body: Fixtures.list(Fixtures.release("v0.10.0", name: "Racky 0.10.0"), Fixtures.release("v0.9.9")), etag: "\"e2\""),
            .init(status: 304, body: "", etag: "\"e2\""),
        ])
        let checker = checker(github, installed: "0.9.9")
        #expect(await checker.check() == .upToDate, "0.2.1 não é mais novo que 0.9.9")
        guard case .updateAvailable(let release) = await checker.check() else { Issue.record("0.10.0 is newer than 0.9.9"); return }
        #expect(release.version == AppVersion(0, 10, 0))
        _ = await checker.check()
        #expect(github.requests[2].value(forHTTPHeaderField: "If-None-Match") == "\"e2\"")
    }

    /// Toda falha é silenciosa e não apaga o que já se sabia.
    @Test func failuresKeepTheKnownStateAndReturnFailed() async throws {
        let store = temporaryStore()
        let github = FakeGitHub([.init(status: 200, body: Fixtures.mixed, etag: "\"e1\"")])
        let checker = checker(github, store: store)
        _ = await checker.check()
        let saved = store.load()
        let bad: [FakeGitHub.Reply] = [
            .init(status: 403, body: #"{"message":"API rate limit exceeded"}"#, etag: nil), .init(status: 429, body: "", etag: nil),
            .init(status: 500, body: "", etag: nil), .init(status: 404, body: #"{"message":"Not Found"}"#, etag: nil),
            .init(status: 200, body: "not json", etag: "\"bad\""), .init(status: 200, body: "{}", etag: "\"bad\""),
        ]
        for reply in bad {
            github.once(reply)
            #expect(await checker.check() == .failed, "status \(reply.status) body \(reply.body)")
            #expect(store.load() == saved, "uma falha não muda o estado gravado")
            #expect(await checker.notice()?.version == AppVersion(0, 2, 1))
        }
        github.setFailing(true)
        #expect(await checker.check() == .failed, "sem rede")
        #expect(await checker.notice()?.version == AppVersion(0, 2, 1))
    }

    /// Build de desenvolvimento ou de teste (sem versão de verdade): nenhum pedido, nenhum aviso, nunca "na hora".
    @Test func aDevelopmentBuildNeverAsksAndNeverAnnounces() async {
        let store = temporaryStore()
        store.save(UpdateCheckState(etag: "\"e1\"", latest: AppRelease(version: AppVersion(9, 0, 0), title: "Racky 9.0.0", notes: ""), lastCheckedAt: nil))
        let github = FakeGitHub([.init(status: 200, body: Fixtures.mixed, etag: nil)])
        for version in [nil, "dev", "1.0 (dev)", ""] as [String?] {
            let checker = checker(github, installed: version, store: store)
            #expect(await checker.check() == .unavailable)
            #expect(await checker.checkIfDue(minimumAge: 0) == nil)
            #expect(await checker.isDue(minimumAge: 0) == false)
            #expect(await checker.notice() == nil)
            #expect(await checker.knownUpdate() == nil)
        }
        #expect(github.requests.isEmpty, "um build sem versão não fala com o GitHub")
    }

    /// "Skip This Version": o aviso some até aparecer uma versão maior; a checagem pedida pelo menu continua mostrando.
    @Test func skippingHidesTheNoticeUntilANewerVersionAppears() async throws {
        let store = temporaryStore()
        let github = FakeGitHub([.init(status: 200, body: Fixtures.mixed, etag: "\"e1\"")])
        let checker = checker(github, store: store)
        _ = await checker.check()
        await checker.skip(AppVersion(0, 2, 1))
        #expect(await checker.notice() == nil)
        #expect(await checker.knownUpdate()?.version == AppVersion(0, 2, 1))
        guard case .updateAvailable = await checker.check() else { Issue.record("a manual check still finds the skipped version"); return }
        #expect(await checker.notice() == nil, "checar de novo não desfaz o pulo")
        // Fechar e abrir: o pulo ficou gravado.
        #expect(await self.checker(github, store: store).notice() == nil)
        // Uma versão maior aparece: o aviso volta.
        github.always(.init(status: 200, body: Fixtures.list(Fixtures.release("v0.2.2", name: "Racky 0.2.2"), Fixtures.release("v0.2.1")), etag: "\"e2\""))
        _ = await checker.check()
        #expect(await checker.notice()?.version == AppVersion(0, 2, 2))
    }

    /// Ao abrir e depois uma vez por dia; uma falha tenta de novo em uma hora.
    @Test func automaticChecksFollowTheClock() async throws {
        let clock = FakeClock()
        let store = temporaryStore()
        let github = FakeGitHub([.init(status: 200, body: Fixtures.mixed, etag: "\"e1\""), .init(status: 304, body: "", etag: "\"e1\"")])
        let checker = checker(github, store: store, clock: clock)
        #expect(await checker.checkIfDue(minimumAge: UpdateChecker.launchFloor) != nil, "nunca checou: checa ao abrir")
        #expect(github.requests.count == 1)
        clock.advance(10 * 60)
        #expect(await checker.checkIfDue(minimumAge: UpdateChecker.launchFloor) == nil, "reabrir dez minutos depois não repete o pedido")
        // O estado é do disco: outra instância (o app reaberto) respeita o mesmo piso.
        #expect(await self.checker(github, store: store, clock: clock).checkIfDue(minimumAge: UpdateChecker.launchFloor) == nil)
        clock.advance(60 * 60)
        #expect(await checker.checkIfDue(minimumAge: UpdateChecker.interval) == nil, "com o app aberto, só uma vez por dia")
        #expect(github.requests.count == 1)
        clock.advance(23 * 60 * 60)
        #expect(await checker.checkIfDue(minimumAge: UpdateChecker.interval) != nil)
        #expect(github.requests.count == 2)
        // Falha: silenciosa, e a próxima tentativa espera uma hora.
        clock.advance(UpdateChecker.interval)
        github.setFailing(true)
        #expect(await checker.checkIfDue(minimumAge: UpdateChecker.interval) == .failed)
        clock.advance(30 * 60)
        #expect(await checker.checkIfDue(minimumAge: UpdateChecker.interval) == nil)
        #expect(github.requests.count == 3)
        clock.advance(31 * 60)
        github.setFailing(false)
        #expect(await checker.checkIfDue(minimumAge: UpdateChecker.interval) != nil)
        #expect(github.requests.count == 4)
    }

    @Test func anUnreadableStateFileIsAnEmptyState() throws {
        let store = temporaryStore()
        try FileManager.default.createDirectory(at: store.url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data("{ not json".utf8).write(to: store.url)
        #expect(store.load() == UpdateCheckState())
    }

    /// O comando do sheet é o mesmo do site, do README e do cabeçalho do instalador: se um mudar sozinho, este teste falha.
    @Test func installCommandMatchesTheLandingPageAndTheReadme() throws {
        var root = URL(fileURLWithPath: #filePath)
        for _ in 0..<6 { root.deleteLastPathComponent() }  // arquivo, Updates, CoreTests, Tests, RackyKit, Packages
        let command = UpdateSource.installCommand
        #expect(command == "curl -fsSL https://github.com/gabrielgreco1/racky/releases/latest/download/install.sh | bash")
        for file in ["site/index.html", "README.md", "site/install.sh"] {
            let text = try String(contentsOf: root.appendingPathComponent(file), encoding: .utf8)
            #expect(text.contains(command), "\(file) mostra outro comando de instalação")
        }
        let installer = try String(contentsOf: root.appendingPathComponent("site/install.sh"), encoding: .utf8)
        #expect(installer.contains("REPO=\"\(UpdateSource.repository)\""), "o instalador baixa de outro repositório")
    }
}
