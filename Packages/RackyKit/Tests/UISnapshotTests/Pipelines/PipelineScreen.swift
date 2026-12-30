import RackyCore
import RackyDesignSystem
import RackyProtocol
import AppKit
import Foundation
import SwiftUI
import Testing

@testable import RackyUI

/// Os documentos de exemplo do serviço (`runtime/pipelines/fixtures/views`): os mesmos dos testes da página web e do Python.
nonisolated enum PipelineExample {
    static let folder = URL(filePath: #filePath).deletingLastPathComponent().appending(path: "../../../../../runtime/pipelines").standardizedFileURL
    static let views = folder.appending(path: "fixtures/views")

    static var names: [String] {
        ((try? FileManager.default.contentsOfDirectory(atPath: views.path)) ?? []).filter { $0.hasSuffix(".json") }.map { String($0.dropLast(5)) }.sorted()
    }

    /// Os de tela inteira de um pipeline: nem painel, nem agente, nem evento.
    static var pipelines: [String] { names.filter { name in (try? read(name, as: PipelineDoc.self)) != nil } }
    static var panels: [String] { names.filter { $0.contains(".panel.") } }
    static var agents: [String] { names.filter { $0.contains(".agent") } }
    static var signIns: [String] { names.filter { $0.hasPrefix("sign-in.") } }
    static var homes: [String] { names.filter { $0 == "home" || $0.hasPrefix("home.") } }

    static func data(_ name: String) throws -> Data { try Data(contentsOf: views.appending(path: name + ".json")) }
    static func read<T: Decodable>(_ name: String, as type: T.Type = T.self) throws -> T { try JSONDecoder().decode(T.self, from: try data(name)) }
    static func pipeline(_ name: String) throws -> PipelineDoc { try read(name) }
}

/// As telas de Pipelines com documentos de exemplo, sem serviço e sem janela de verdade.
@MainActor
final class PipelineScreen {
    let controller = PipelinesController()
    let registry: ActionRegistry
    private(set) var shown: [CenterPage] = []

    init() throws {
        registry = ActionRegistry(flags: SliceFlags(current: .slice4), surface: FakeSurface())
        try controller.register(in: registry)
        controller.showPage = { [unowned self] page in
            shown.append(page)
            controller.visit(PipelinesController.Place(page))
        }
        // Um conector feito pelo agente não tem marca de ninguém: o serviço de exemplo manda o ícone de site, e aqui também.
        let site = try Data(contentsOf: PipelineExample.folder.appending(path: "logos/site-dark.svg"))
        controller.logos.load = { _ in site }
    }

    /// Abre a página com este documento, como se ele tivesse acabado de chegar.
    @discardableResult func open(_ example: String) throws -> PipelinePage {
        let doc = try PipelineExample.pipeline(example), page = controller.page(doc.name)
        controller.visit(.one(doc.name))
        page.open(view: doc.view)
        page.show(doc)
        return page
    }

    /// O painel com este documento, na caixa e na aba dele.
    func show(panel example: String, on page: PipelinePage) throws {
        let doc: PanelDoc = try PipelineExample.read(example)
        page.select(doc.node, tab: doc.tab)
        page.panel.heard(try #require(page.panelPlace), doc)
    }

    func show(agent example: String, on page: PipelinePage) throws { page.show(try PipelineExample.read(example, as: AgentDoc.self)) }

    func view(_ page: PipelinePage) -> some View { dressed(PipelinePageView(controller: controller, page: page)) }

    func dressed(_ view: some View) -> some View {
        view.environment(\.actionRegistry, registry).environment(\.elementStore, UIElementStore()).environment(\.colorScheme, .dark)
    }

    /// Monta numa janela longe da tela, para o que só acontece com janela (medidas em camadas, foco) acontecer também aqui.
    static func host(_ view: some View, size: CGSize) -> (NSWindow, NSView) {
        DSFonts.registerIfNeeded()
        let window = OffscreenAppKit.makeWindow(size: size), host = NSHostingView(rootView: view.frame(width: size.width, height: size.height))
        host.appearance = NSAppearance(named: .darkAqua)
        host.frame = CGRect(origin: .zero, size: size)
        window.contentView = host
        settle(host)
        return (window, host)
    }

    /// As medidas chegam numa volta do run loop e o desenho certo na seguinte.
    /// Uma lista reserva a largura da barra de rolagem quando há um mouse ligado no Mac; as imagens são sem ela.
    static func floatScrollBars(_ view: NSView) {
        (view as? NSScrollView)?.scrollerStyle = .overlay
        view.subviews.forEach(floatScrollBars)
    }

    static func settle(_ view: NSView, turns: Int = 4) {
        floatScrollBars(view)
        for _ in 0..<turns {
            view.layoutSubtreeIfNeeded()
            RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.02))
        }
    }

    /// `scale` 1 dá uma imagem do tamanho das aprovadas.
    static func picture(_ view: NSView, scale: CGFloat) -> NSBitmapImageRep? {
        let size = view.bounds.size
        guard let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: Int(size.width * scale), pixelsHigh: Int(size.height * scale), bitsPerSample: 8, samplesPerPixel: 4,
            hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else { return nil }
        rep.size = size
        view.cacheDisplay(in: view.bounds, to: rep)
        // O que é translúcido (o traço entre as colunas da janela) precisa do fundo embaixo.
        guard let back = view.window?.backgroundColor.usingColorSpace(.deviceRGB), let context = NSGraphicsContext(bitmapImageRep: rep) else { return rep }
        context.cgContext.setBlendMode(.destinationOver)
        context.cgContext.setFillColor(back.cgColor)
        context.cgContext.fill(CGRect(origin: .zero, size: size))
        return rep
    }

    static func save(_ view: NSView, _ name: String, scale: CGFloat) {
        guard let folder = ProcessInfo.processInfo.environment["RACKY_CAPTURE_DIR"], let data = picture(view, scale: scale)?.representation(using: .png, properties: [:])
        else { return }
        let url = URL(filePath: folder, directoryHint: .isDirectory)
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        try? data.write(to: url.appending(path: name + ".png"))
    }
}

/// Imagens das telas, para pôr ao lado das aprovadas. Só roda com `RACKY_CAPTURE_DIR=<pasta>`.
@MainActor
@Suite(.serialized, .offscreenAppKit, .enabled(if: ProcessInfo.processInfo.environment["RACKY_CAPTURE_DIR"] != nil))
struct PipelineCaptureTests {
    /// A página no tamanho que ela tem nas imagens de 1440 por 900: sem a barra de cima (44) e sem a lateral (229).
    static let approved = CGSize(width: 1211, height: 856)

    /// Imagem aprovada, página, painel e agente.
    nonisolated static let whole = [
        ["Main", "hotel-prices.review", "hotel-prices.panel.fix", "hotel-prices.agent.review"], ["Apps", "customer-360", "customer-360.panel.arrives", "customer-360.agent"],
        ["Cloud", "hotel-prices.where", "hotel-prices.panel.plan", "hotel-prices.agent.where"], ["Web", "hotel-prices.healthy", "hotel-prices.panel.data", "hotel-prices.agent.healthy"],
    ]

    @Test(arguments: whole)
    func page(_ example: [String]) async throws {
        let screen = try PipelineScreen(), page = try screen.open(example[1])
        try screen.show(panel: example[2], on: page)
        try screen.show(agent: example[3], on: page)
        try await save(screen.view(page), "page-" + example[0])
    }

    @Test func connections() async throws {
        let screen = try PipelineScreen()
        screen.controller.visit(.connections)
        screen.controller.hear(.document(.connections, .connections(try PipelineExample.read("connections"))), isHome: false)
        try await save(screen.dressed(PipelineConnectionsPageView(controller: screen.controller)), "page-Connections")
    }

    private func save(_ view: some View, _ name: String) async throws {
        MotionPolicy.shared.preference = .on
        defer { MotionPolicy.shared.preference = .followSystem }
        let (window, host) = PipelineScreen.host(view, size: Self.approved)
        defer { window.close() }
        try await Task.sleep(for: .milliseconds(500))
        PipelineScreen.settle(host)
        PipelineScreen.save(host, name, scale: 1)
        PipelineScreen.save(host, name + "@2x", scale: 2)
    }
}

/// A janela inteira do Racky com os documentos de exemplo, no tamanho das imagens aprovadas.
@MainActor
@Suite(.serialized, .offscreenAppKit, .enabled(if: ProcessInfo.processInfo.environment["RACKY_CAPTURE_DIR"] != nil))
struct PipelineWindowCaptureTests {
    @Test func window() async throws {
        MotionPolicy.shared.preference = .on
        defer { MotionPolicy.shared.preference = .followSystem }
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("racky-pipelines-\(UUID().uuidString.lowercased())", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let env = AppEnvironment(environment: [
            "RACKY_SKIP_ONBOARDING": "1", "RACKY_HOME": root.path, "RACKY_USER_HOME": root.path, "RACKY_AGENTS_ROOT": root.appending(path: "agents").path, "RACKY_TEST_HEADLESS": "1",
        ])
        for name in ["price-watcher", "schema-keeper"] { _ = try env.agents.store.create(AgentDefinition(name: name)) }
        await env.agents.reload()
        var work = SidebarFixtures.full().snapshot
        for index in work.projects.indices { work.projects[index].rootPath = root.path }
        for index in work.sessions.indices { work.sessions[index].folderPath = root.path }
        env.sidebar.apply(work)
        let site = try Data(contentsOf: PipelineExample.folder.appending(path: "logos/site-dark.svg"))
        env.pipelines.logos.load = { _ in site }
        let host = await EmptyWindowTreeTests.host(env, size: NSSize(width: 1440, height: 900))
        let window = try #require(host.window)
        defer { window.close() }
        host.splitView.setPosition(228, ofDividerAt: 0)  // a barra das imagens aprovadas
        for (name, home, example, panel, agent) in [
            ("main", "home", "hotel-prices.review", "hotel-prices.panel.fix", "hotel-prices.agent.review"),
            ("apps", "home.apps", "customer-360", "customer-360.panel.arrives", "customer-360.agent"),
            ("cloud", "home", "hotel-prices.where", "hotel-prices.panel.plan", "hotel-prices.agent.where"),
            ("web", "home.web", "hotel-prices.healthy", "hotel-prices.panel.data", "hotel-prices.agent.healthy"),
            ("connections", "home", nil, nil, nil), ("home", "home.apps", nil, nil, nil), ("empty", "home.empty", nil, nil, nil),
        ] as [(String, String, String?, String?, String?)] {
            env.pipelines.hear(.document(.home, .home(try PipelineExample.read(home))), isHome: true)
            if let example {
                let doc = try PipelineExample.pipeline(example)
                env.pipelines.open(doc.name)
                env.pipelines.open(view: doc.view, of: doc.name)
                env.pipelines.hear(.document(.pipeline(doc.name, view: doc.view), .pipeline(doc)), isHome: false)
                let page = env.pipelines.page(doc.name)
                if let agent { page.show(try PipelineExample.read(agent, as: AgentDoc.self)) }
                if let panel {
                    let doc: PanelDoc = try PipelineExample.read(panel)
                    page.select(doc.node, tab: doc.tab)
                    page.panel.heard(try #require(page.panelPlace), doc)
                }
            } else if name == "connections" {
                env.pipelines.showPage(.connections)
                env.pipelines.hear(.document(.connections, .connections(try PipelineExample.read("connections"))), isHome: false)
            } else {
                env.pipelines.showPage(.pipelines)
            }
            await VisualBatchTests.settle(500)
            PipelineScreen.floatScrollBars(try #require(window.contentView))
            await VisualBatchTests.settle(100)
            PipelineScreen.save(try #require(window.contentView), "window-" + name, scale: 1)
            PipelineScreen.save(try #require(window.contentView), "window-" + name + "@2x", scale: 2)
        }
        // As folhas e uma confirmação, por cima da página.
        let pipelines = env.pipelines, new: NewDoc = try PipelineExample.read("new"), add: AddDoc = try PipelineExample.read("add")
        pipelines.source.new = { new }
        pipelines.source.add = { _, _, _, _ in add }
        pipelines.open("hotel-prices")
        await VisualBatchTests.settle(300)
        for (name, sheet) in [("new", .new), ("add", .add(pipeline: "hotel-prices", kind: "source", after: nil)), ("sign-in", .signIn("s1"))] as [(String, PipelinesController.Sheet)] {
            pipelines.present(sheet)
            pipelines.hear(.document(.signIn("s1"), .signIn(try PipelineExample.read("sign-in.key"))), isHome: false)
            await VisualBatchTests.settle(700)
            PipelineScreen.save(try #require(window.contentView), "window-sheet-" + name, scale: 1)
            pipelines.leaveSheet()
            await VisualBatchTests.settle(400)
        }
        let auto = try #require(pipelines.page("hotel-prices").agent?.autoFix)
        let flip = DocAction(id: "auto_fix", label: auto.title, style: .primary, args: ["on": .flag(true)], ask: auto.ask)
        _ = try await env.registry.perform(.pipelinesDo, PipelineCommand(flip, on: .pipeline("hotel-prices")).argument)
        await VisualBatchTests.settle(700)
        PipelineScreen.save(try #require(window.contentView), "window-confirm", scale: 1)
    }

}
