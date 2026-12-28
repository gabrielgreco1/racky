import AppKit
import RackyCore
import RackyDesignSystem
import RackyProtocol
import SwiftUI
import WebKit

/// "Sign in to a website" (03 §16.3.2): a pessoa entra num site numa janela sem passado e que não guarda nada. O endereço está sempre à vista, e
/// só saem daqui os cookies que o navegador mandaria aos `hosts`.
@MainActor @Observable
final class SignInWindow {
    /// `at`: a página em que a pessoa estava ao dizer que entrou, sem o que vem depois do `?`: ali pode haver um segredo.
    typealias Signed = (cookies: [BridgeCookie], agent: String, at: String)

    /// Os testes desligam: nenhuma janela vai para a tela de quem roda a suíte.
    static var orderingEnabled = true
    /// Num ensaio: a janela existe e funciona, e quem usa este Mac não a vê.
    static var isOutOfSight = false
    /// Observada: os botões da janela são desenhados antes de ela valer, e é isto que os acende.
    private(set) var page: SignInPage?
    @ObservationIgnored private weak var registry: ActionRegistry?

    func register(in registry: ActionRegistry) throws {
        self.registry = registry
        let shown: ActionRegistry.Enablement = { [weak self] in self?.page == nil ? .disabled(reason: String(localized: "No website is asking you to sign in", bundle: .module)) : .enabled }
        try registry.register(.signInCancel, enablement: shown) { [weak self] _ in self?.page?.finish(nil); return nil }
        try registry.register(.signInDone, enablement: shown) { [weak self] _ in await self?.page?.keep(); return nil }
        try registry.register(.signInReload, enablement: shown) { [weak self] _ in self?.page?.view.reload(); return nil }
        try registry.register(
            .signInBack, enablement: { [weak self] in
                if case .disabled(let why) = shown() { return .disabled(reason: why) }
                return self?.page?.canGoBack == true ? .enabled : .disabled(reason: String(localized: "This is the first page", bundle: .module))
            }
        ) { [weak self] _ in self?.page?.goBack(); return nil }
    }

    /// Uma por vez: quem pergunta garante. nil = a pessoa fechou. Cancelada, fecha a janela.
    func ask(title: String, address: URL, hosts: [String], inFront: Bool) async throws -> Signed? {
        guard page == nil else { throw CancellationError() }
        let page = SignInPage(title: title, hosts: hosts, registry: registry)
        self.page = page
        defer { self.page = nil }
        if Self.orderingEnabled {
            page.window.center()
            if Self.isOutOfSight { page.window.hideInPlainSight() }
            if inFront { page.window.makeKeyAndOrderFront(nil) } else { page.window.orderBack(nil) }
        }
        page.view.load(URLRequest(url: address))
        let signed = await withTaskCancellationHandler {
            await withCheckedContinuation { page.waiting = $0; if Task.isCancelled { page.finish(nil) } }
        } onCancel: { Task { @MainActor in page.finish(nil) } }
        try Task.checkCancellation()
        return signed
    }
}

/// Uma janela aberta, do começo ao fim. Nada dela serve para a próxima.
@MainActor @Observable
final class SignInPage: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    @ObservationIgnored let window: NSWindow
    let hosts: [String]
    /// O endereço da página que está na tela. O de uma página que ainda carrega não conta: um site mostraria o endereço de outro em cima do próprio texto.
    private(set) var address: URL?
    private(set) var loading = false
    private(set) var problem: String?
    /// A pessoa disse que entrou e não havia nada para guardar.
    private(set) var nothing = false
    /// A página, e as que ela abriu por cima ("Sign in with…").
    private(set) var pages: [WKWebView] = []
    @ObservationIgnored fileprivate var waiting: CheckedContinuation<SignInWindow.Signed?, Never>?
    @ObservationIgnored private var watching: [NSKeyValueObservation] = []

    var view: WKWebView { pages[pages.count - 1] }
    private(set) var canGoBack = false

    fileprivate init(title: String, hosts: [String], registry: ActionRegistry?) {
        self.hosts = hosts
        window = SignInPanel(contentRect: NSRect(origin: .zero, size: SignInMetrics.window), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: true)
        super.init()
        let setup = WKWebViewConfiguration()
        setup.websiteDataStore = .nonPersistent()
        push(WKWebView(frame: .zero, configuration: setup))
        window.isReleasedWhenClosed = false
        window.title = title
        window.contentMinSize = SignInMetrics.smallest
        window.appearance = NSAppearance(named: .darkAqua)
        let view = ChromeHostingView(content: SignInView(page: self).environment(\.actionRegistry, registry))
        view.sizingOptions = []  // o tamanho é o desta janela: a menor altura do SwiftUI conta o rodapé com uma palavra por linha, e o botão saía da tela
        window.contentView = view
        window.delegate = self
    }

    private func push(_ view: WKWebView) {
        view.navigationDelegate = self
        view.uiDelegate = self
        view.allowsBackForwardNavigationGestures = true
        pages.append(view)
        address = nil
        // Um site que troca de tela sem carregar outra página muda só o endereço.
        watching.append(view.observe(\.url) { [weak self] view, _ in MainActor.assumeIsolated { if view.isLoading == false { self?.show(view) } } })
    }

    private func show(_ view: WKWebView) {
        guard view === self.view else { return }
        address = view.url
        canGoBack = pages.count > 1 || view.canGoBack
        nothing = false
    }

    func goBack() {
        if view.canGoBack { view.goBack() } else if pages.count > 1 { pop() }
    }

    private func pop() {
        watching.removeLast()
        pages.removeLast().stopLoading()
        show(view)
        loading = view.isLoading
    }

    // MARK: Fim

    func keep() async {
        // Num mundo separado do da página: ela não troca o que `navigator` responde aqui.
        let agent = try? await view.evaluateJavaScript("navigator.userAgent", in: nil, contentWorld: .defaultClient) as? String
        let cookies = await view.configuration.websiteDataStore.httpCookieStore.allCookies().map(BridgeCookie.init).filter { $0.reaches(hosts) }
        guard !cookies.isEmpty else { return nothing = true }
        finish((cookies, agent ?? "", pages[0].url.flatMap(Self.plain) ?? ""))
    }

    private static func plain(_ url: URL) -> String? {
        guard var parts = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return nil }
        parts.query = nil
        parts.fragment = nil
        parts.user = nil
        parts.password = nil
        return parts.string
    }

    func finish(_ signed: SignInWindow.Signed?) {
        guard let waiting else { return }
        self.waiting = nil
        watching = []
        pages.forEach { $0.stopLoading() }
        window.delegate = nil
        window.close()
        window.contentView = nil
        waiting.resume(returning: signed)
    }

    func windowWillClose(_ notification: Notification) { finish(nil) }

    // MARK: O site

    func webView(_ view: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        // Um site não abre outro programa deste Mac. Uma página comum sem TLS o próprio macOS recusa.
        ["https", "http", "about", "blob", "data"].contains(action.request.url?.scheme?.lowercased() ?? "") && !action.shouldPerformDownload ? .allow : .cancel
    }

    func webView(_ view: WKWebView, decidePolicyFor response: WKNavigationResponse) async -> WKNavigationResponsePolicy { response.canShowMIMEType ? .allow : .cancel }

    func webView(_ view: WKWebView, didStartProvisionalNavigation navigation: WKNavigation?) {
        guard view === self.view else { return }
        loading = true
        problem = nil
    }

    func webView(_ view: WKWebView, didCommit navigation: WKNavigation?) { show(view) }

    func webView(_ view: WKWebView, didFinish navigation: WKNavigation?) {
        guard view === self.view else { return }
        loading = false
        show(view)
    }

    func webView(_ view: WKWebView, didFail navigation: WKNavigation?, withError error: any Error) { failed(view, error) }
    func webView(_ view: WKWebView, didFailProvisionalNavigation navigation: WKNavigation?, withError error: any Error) { failed(view, error) }

    private func failed(_ view: WKWebView, _ error: any Error) {
        guard view === self.view else { return }
        loading = false
        let error = error as NSError
        // Parada pela própria página, ou por nós ao recusar um endereço.
        guard !(error.domain == NSURLErrorDomain && error.code == NSURLErrorCancelled), error.domain != "WebKitErrorDomain" else { return }
        problem = error.code == NSURLErrorAppTransportSecurityRequiresSecureConnection
            ? String(localized: "This page has no secure connection, so Racky did not open it.", bundle: .module) : error.localizedDescription
    }

    func webView(_ view: WKWebView, createWebViewWith setup: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        guard view === self.view, pages.count < SignInMetrics.deepest else { return nil }
        push(WKWebView(frame: view.bounds, configuration: setup))
        return self.view
    }

    func webViewDidClose(_ view: WKWebView) {
        if pages.count > 1, view === self.view { pop() }
    }

    func webView(
        _ view: WKWebView, decideMediaCapturePermissionsFor origin: WKSecurityOrigin, initiatedBy frame: WKFrameInfo, type: WKMediaCaptureType
    ) async -> WKPermissionDecision { .deny }
}

/// O ⌘W do menu fecharia a aba da janela principal.
private final class SignInPanel: NSWindow {
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.modifierFlags.intersection(.deviceIndependentFlagsMask) == .command, event.charactersIgnoringModifiers == "w" {
            performClose(nil)
            return true
        }
        return super.performKeyEquivalent(with: event)
    }
}

private enum SignInMetrics {
    static let window = NSSize(width: 900, height: 720)
    static let smallest = NSSize(width: 520, height: 420)
    /// Janelas que um site abre por cima.
    static let deepest = 4
}

private struct SignInView: View {
    let page: SignInPage

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: DS.Space.s2) {
                DSIconButton(.signInBack, id: .signInBack, symbol: "chevron.left", name: String(localized: "Back", bundle: .module))
                DSIconButton(.signInReload, id: .signInReload, symbol: "arrow.clockwise", name: String(localized: "Reload", bundle: .module))
                address
            }
            .padding(.horizontal, DS.Space.s3)
            .padding(.vertical, DS.Space.s2)
            Rectangle().fill(DS.Color.border).frame(height: DSMetrics.hairline)
            if let problem = page.problem {
                Text(verbatim: problem)
                    .dsFont(DS.Font.dialogBody)
                    .foregroundStyle(DS.Color.textSecondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                Site(view: page.view)
            }
            Rectangle().fill(DS.Color.border).frame(height: DSMetrics.hairline)
            HStack(spacing: DS.Space.s2) {
                Group {
                    if page.nothing {
                        Text("You are not signed in to \(names) yet.", bundle: .module).foregroundStyle(DS.Color.textPrimary)
                    } else {
                        Text("Racky keeps the sign-in for \(names). Your password stays on the website.", bundle: .module).foregroundStyle(DS.Color.textSecondary)
                    }
                }
                .dsFont(DS.Font.small)
                .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: DS.Space.s2)
                DSButton(.signInCancel, id: .signInCancel, "Cancel", variant: .outline)
                DSButton(.signInDone, id: .signInDone, "I'm signed in", variant: .primary)
            }
            .padding(DS.Space.s3)
        }
        .background(DS.Color.canvas)
    }

    private var names: String { page.hosts.formatted(.list(type: .and)) }

    /// O domínio fica inteiro à direita: `accounts.google.com.evil.example` cortado no fim enganaria.
    private var address: some View {
        let host = page.address?.host(percentEncoded: true) ?? "", private_ = page.address?.scheme == "https"
        let rest = page.address.map { ($0.port.map { ":\($0)" } ?? "") + $0.path(percentEncoded: true) } ?? ""
        return HStack(spacing: 0) {
            if !host.isEmpty, !private_ {
                Text("Not secure", bundle: .module).foregroundStyle(DS.Color.warning).padding(.trailing, DS.Space.s2)
            }
            Text(verbatim: host.isEmpty ? page.address?.absoluteString ?? "" : host).foregroundStyle(DS.Color.textPrimary).truncationMode(.head).layoutPriority(1)
            Text(verbatim: rest).foregroundStyle(DS.Color.textTertiary).truncationMode(.tail)
            Spacer(minLength: DS.Space.s2)
            if page.loading { DSSpinner() }
        }
        .lineLimit(1)
        .dsFont(DS.Font.small)
        .textSelection(.enabled)
        .padding(.horizontal, DS.Space.s3)
        .padding(.vertical, DS.Space.s2)
        .background(DS.Color.panel, in: RoundedRectangle(cornerRadius: DS.Radius.md))
        .a11y(.signInAddress, kind: "text", label: String(localized: "Address of this page", bundle: .module), value: page.address?.absoluteString)
    }

    private struct Site: NSViewRepresentable {
        let view: WKWebView
        func makeNSView(context: Context) -> NSView { NSView() }
        func updateNSView(_ box: NSView, context: Context) {
            guard view.superview !== box else { return }
            box.subviews.forEach { $0.removeFromSuperview() }
            view.frame = box.bounds
            view.autoresizingMask = [.width, .height]
            box.addSubview(view)
        }
    }
}
