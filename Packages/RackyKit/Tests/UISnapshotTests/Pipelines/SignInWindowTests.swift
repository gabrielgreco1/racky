import RackyCore
import RackyProtocol
import AppKit
import Foundation
import Network
import Testing
import WebKit

@testable import RackyUI

/// Um site de mentira neste Mac: cada página põe um cookie.
private final class Website: Sendable {
    private let door: NWListener
    init() throws {
        door = try NWListener(using: .tcp, on: .any)
        door.newConnectionHandler = { one in
            one.start(queue: .global())
            one.receive(minimumIncompleteLength: 1, maximumLength: 1 << 16) { data, _, _, _ in
                let path = String(decoding: data ?? Data(), as: UTF8.self).split(separator: " ").dropFirst().first.map(String.init) ?? "/"
                let page = """
                    <title>Hotels</title><body style="font:16px -apple-system;margin:80px auto;width:320px"><h2>Hotels</h2><p>Welcome back.</p>
                    <script>Object.defineProperty(navigator, "userAgent", {get: () => "a name the page made up"});
                    if (location.pathname == "/open") window.open("/child")</script>
                    """
                let cookie = path == "/plain" ? "" : "Set-Cookie: sid=\(path.dropFirst()); Path=/; HttpOnly; SameSite=Strict\r\n"
                let head = "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\(cookie)Content-Length: \(page.utf8.count)\r\nConnection: close\r\n\r\n"
                one.send(content: Data((head + page).utf8), completion: .contentProcessed { _ in one.cancel() })
            }
        }
        door.start(queue: .global())
    }
    deinit { door.cancel() }
    func address(_ path: String, on host: String = "127.0.0.1") async throws -> URL {
        for _ in 0 ..< 400 where door.port == nil || door.port == 0 { try await Task.sleep(for: .milliseconds(10)) }
        return try #require(URL(string: "http://\(host):\(door.port?.rawValue ?? 0)\(path)"))
    }
}

@MainActor
@Suite(.serialized, .offscreenAppKit, .tags(.integration), .timeLimit(.minutes(2))) struct SignInWindowTests {
    private func wait(_ what: String, _ condition: () -> Bool) async throws {
        for _ in 0 ..< 400 where !condition() { try await Task.sleep(for: .milliseconds(25)) }
        #expect(condition(), "\(what)")
    }

    private func open(_ address: URL, _ hosts: [String] = ["127.0.0.1"]) async throws -> (SignInWindow, ActionRegistry, Task<SignInWindow.Signed?, any Error>) {
        SignInWindow.orderingEnabled = false
        let window = SignInWindow(), registry = ActionRegistry(flags: SliceFlags(current: .slice4), surface: FakeSurface())
        try window.register(in: registry)
        let asked = Task { try await window.ask(title: "Sign in to Hotels", address: address, hosts: hosts, inFront: false) }
        try await wait("the page is on the screen") { window.page?.address != nil && window.page?.loading == false }
        return (window, registry, asked)
    }

    @Test func onlyTheCookiesOfTheWebsiteAndTheNameOfTheWindowComeBack() async throws {
        let site = try Website()
        let (window, registry, asked) = try await open(try await site.address("/other", on: "localhost"))
        let page = try #require(window.page), login = try await site.address("/login")
        #expect(page.address?.host() == "localhost")
        page.window.layoutIfNeeded()
        #expect(page.window.contentLayoutRect.size == NSSize(width: 900, height: 720), "taller than a laptop, the button that ends the sign-in is off the screen")
        _ = try await registry.perform(.signInDone, .press)
        #expect(page.nothing, "a cookie of another website is not a sign-in to this one")
        page.view.load(URLRequest(url: login))
        try await wait("the address follows the page") { page.address == login && !page.loading }
        #expect(!page.nothing)
        await capture(page)
        _ = try await registry.perform(.signInDone, .press)
        let signed = try #require(try await asked.value)
        #expect(signed.cookies.map { "\($0.domain) \($0.name)=\($0.value) \($0.expires) \($0.httpOnly) \($0.sameSite.rawValue)" } == ["127.0.0.1 sid=login -1.0 true Strict"])
        #expect(signed.agent.contains("AppleWebKit"), "the page does not choose the name: \(signed.agent)")
        #expect(signed.at == login.absoluteString, "where the site left the person")
        #expect(window.page == nil && !page.window.isVisible)
        // A janela seguinte não sabe de nada.
        let (next, _, again) = try await open(try await site.address("/plain"))
        #expect(await next.page?.view.configuration.websiteDataStore.httpCookieStore.allCookies().isEmpty == true)
        next.page?.window.close()
        #expect(try await again.value == nil, "closing the window is a no")
    }

    /// Quem clicou cedo demais abre a janela de novo: o botão que termina o login funciona em todas.
    @Test func theButtonThatEndsTheSignInWorksInEveryWindow() async throws {
        SignInWindow.orderingEnabled = false
        let site = try Website(), address = try await site.address("/login")
        let window = SignInWindow(), registry = ActionRegistry(flags: SliceFlags(current: .slice4), surface: FakeSurface())
        try window.register(in: registry)
        for turn in 1...3 {
            let asked = Task { try await window.ask(title: "Sign in to Hotels", address: address, hosts: ["127.0.0.1"], inFront: false) }
            try await wait("the page is on the screen") { window.page?.address != nil && window.page?.loading == false }
            let shown = try #require(window.page?.window)
            OffscreenAppKit.makeKeyBehind(shown)
            await VisualBatchTests.settle(200)
            for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
                shown.sendEvent(try #require(NSEvent.mouseEvent(
                    with: type, location: NSPoint(x: 840, y: 28), modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: shown.windowNumber,
                    context: nil, eventNumber: turn, clickCount: 1, pressure: 1)))
            }
            try await wait("window \(turn) ends with a click on its button") { window.page == nil }
            asked.cancel()
            #expect(try await asked.value?.cookies.count == 1)
        }
    }

    @Test func aWindowTheWebsiteOpensShowsItsOwnAddressAndBackLeavesIt() async throws {
        let site = try Website()
        let (window, registry, asked) = try await open(try await site.address("/plain"))
        let page = try #require(window.page)
        #expect(registry.availability(of: .signInBack) != .enabled)
        // O WebKit só deixa uma página abrir outra num clique; aqui não há clique.
        page.view.configuration.preferences.javaScriptCanOpenWindowsAutomatically = true
        page.view.load(URLRequest(url: try await site.address("/open")))
        try await wait("the second page") { page.pages.count == 2 && page.address?.path() == "/child" }
        _ = try await registry.perform(.signInBack, .press)
        #expect(page.pages.count == 1 && page.address?.path() == "/open")
        asked.cancel()
        await #expect(throws: CancellationError.self) { try await asked.value }
        #expect(window.page == nil)
    }

    /// Só com `RACKY_CAPTURE_DIR`: a janela, com a página desenhada pelo WebKit no lugar dela.
    private func capture(_ page: SignInPage) async {
        guard let folder = ProcessInfo.processInfo.environment["RACKY_CAPTURE_DIR"], let view = page.window.contentView else { return }
        await VisualBatchTests.settle(700)
        view.layoutSubtreeIfNeeded()
        guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
        view.cacheDisplay(in: view.bounds, to: rep)
        guard let site = try? await page.view.takeSnapshot(configuration: nil), let context = NSGraphicsContext(bitmapImageRep: rep) else { return }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        let place = page.view.convert(page.view.bounds, to: view)
        site.draw(in: view.isFlipped ? NSRect(x: place.minX, y: view.bounds.height - place.maxY, width: place.width, height: place.height) : place)
        NSGraphicsContext.restoreGraphicsState()
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: folder).appendingPathComponent("sign-in-window.png"))
    }
}
