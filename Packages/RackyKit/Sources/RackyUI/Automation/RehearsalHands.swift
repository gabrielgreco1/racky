import RackyProtocol
import AppKit
import WebKit

/// As mãos de quem ensaia o app numa casa de mentira: cliques e teclas de verdade nas janelas dele, sem o mouse nem o teclado deste Mac e sem vir para
/// a frente. O resto do `ctl` chama a ação direto; isto passa pelo mesmo caminho da pessoa, com foco, campos e as páginas dos outros.
@MainActor
final class RehearsalHands {
    private let elements: UIElementStore
    private weak var last: NSWindow?

    init(elements: UIElementStore) { self.elements = elements }

    func register(in registry: ActionRegistry) throws {
        try registry.register(.windowClick) { [unowned self] argument in try click(argument.value ?? ""); return nil }
        try registry.register(.windowType) { [unowned self] argument in try await type(argument.value ?? ""); return nil }
    }

    /// A janela que a pessoa teria na frente: a que o app abriu por cima da principal (entrar num site), e sem ela a principal.
    static func front(_ main: NSWindow?) -> NSWindow? {
        NSApp?.orderedWindows.first { $0 !== main && $0.isVisible && $0.styleMask.contains(.titled) && !$0.isSheet } ?? main
    }

    private func click(_ target: String) throws {
        let numbers = target.split(separator: ",").compactMap { Double($0) }
        let window: NSWindow?, point: CGPoint
        if numbers.count == 2 {
            (window, point) = (Self.front(elements.window), CGPoint(x: numbers[0], y: numbers[1]))
        } else {
            guard let id = A11yID(rawValue: target), let frame = elements.frame(of: id) else { throw ActionError.failed(.windowClick, message: "\(target) is not on screen") }
            (window, point) = (elements.window, CGPoint(x: frame.midX, y: frame.midY))
        }
        guard let window, let content = window.contentView else { throw ActionError.failed(.windowClick, message: "no window") }
        window.makeKey()
        last = window
        let place = NSPoint(x: point.x, y: content.bounds.height - point.y)
        func event(_ kind: NSEvent.EventType) -> NSEvent? {
            NSEvent.mouseEvent(
                with: kind, location: place, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil,
                eventNumber: 0, clickCount: 1, pressure: kind == .leftMouseDown ? 1 : 0)
        }
        guard let down = event(.leftMouseDown), let up = event(.leftMouseUp) else { return }
        // O dedo fica no botão o tempo de um dedo. É um relógio, e não uma espera daqui: um botão do AppKit só volta do começo do clique no fim dele.
        nonisolated(unsafe) let end = up  // SAFETY: o relógio toca na linha principal, a mesma daqui.
        let clock = Timer(timeInterval: 0.08, repeats: false) { _ in MainActor.assumeIsolated { NSApp?.postEvent(end, atStart: false) } }
        RunLoop.main.add(clock, forMode: .common)
        window.sendEvent(down)
    }

    private static let keys: [Character: UInt16] = ["\t": 48, "\r": 36, "\u{1b}": 53, "\u{7f}": 51, "\u{F700}": 126, "\u{F701}": 125, "\u{F702}": 123, "\u{F703}": 124]

    private func type(_ text: String) async throws {
        guard let window = last ?? Self.front(elements.window) else { throw ActionError.failed(.windowType, message: "no window") }
        for letter in text {
            if let code = Self.keys[letter] {
                let arrow: NSEvent.ModifierFlags = letter >= "\u{F700}" ? [.function, .numericPad] : []
                for kind in [NSEvent.EventType.keyDown, .keyUp] {
                    NSEvent.keyEvent(
                        with: kind, location: .zero, modifierFlags: arrow, timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil,
                        characters: String(letter), charactersIgnoringModifiers: String(letter), isARepeat: false, keyCode: code).map(window.sendEvent)
                }
                try? await Task.sleep(for: .milliseconds(50))  // quem muda o foco só o muda na volta seguinte
            } else if let field = window.firstResponder as? any NSTextInputClient {
                field.insertText(String(letter), replacementRange: NSRange(location: NSNotFound, length: 0))
            } else { throw ActionError.failed(.windowType, message: "nothing has the keyboard") }
        }
    }

    /// A janela da frente, com as páginas da web que ela mostra: o desenho do AppKit as deixa em branco.
    static func picture(of window: NSWindow, _ image: CGImage) async -> CGImage {
        guard let content = window.contentView, let canvas = CGContext(
            data: nil, width: image.width, height: image.height, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return image }
        canvas.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        func pages(_ view: NSView) -> [WKWebView] { ((view as? WKWebView).map { [$0] } ?? []) + view.subviews.flatMap(pages) }
        let scale = window.backingScaleFactor
        for page in pages(content) {
            guard let shot = try? await page.takeSnapshot(configuration: nil), let site = shot.cgImage(forProposedRect: nil, context: nil, hints: nil) else { continue }
            let frame = page.convert(page.bounds, to: nil)
            canvas.draw(site, in: CGRect(x: frame.minX * scale, y: frame.minY * scale, width: frame.width * scale, height: frame.height * scale))
        }
        return canvas.makeImage() ?? image
    }
}

extension NSWindow {
    /// Transparente e sem mouse, atrás de tudo. O macOS a conta como visível: nada do app pausa por isto.
    func hideInPlainSight() {
        alphaValue = 0
        ignoresMouseEvents = true
        animationBehavior = .none
        collectionBehavior = [.transient, .ignoresCycle]
    }
}
