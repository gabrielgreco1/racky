import RackyCore
import RackyDesignSystem
import RackyProtocol
import AppKit
import SnapshotTesting
import SwiftUI
import Testing

@testable import RackyUI

@MainActor
@Suite(.serialized, .offscreenAppKit)
struct PipelineScreenTests {
    init() { DSFonts.registerIfNeeded() }

    static func picture(_ view: some View, _ name: String, size: CGSize, testName: String = #function, after act: () -> Void = {}) async throws {
        MotionPolicy.shared.preference = .on
        defer { MotionPolicy.shared.preference = .followSystem }
        let (window, host) = PipelineScreen.host(view, size: size)
        defer { window.close() }
        act()
        // Pronta quando para de mudar: chegam depois os logos que vêm do serviço e as letras nítidas do zoom.
        // Três iguais seguidas: num Mac cheio, duas podem sair antes de o logo chegar.
        var last: Data?, same = 0
        for _ in 0..<80 where same < 2 {
            try await Task.sleep(for: .milliseconds(100))
            PipelineScreen.settle(host)
            let now = PipelineScreen.picture(host, scale: 1)?.tiffRepresentation
            same = now == last ? same + 1 : 0
            last = now
        }
        withSnapshotTesting(record: ComponentSnapshotTests.recording) {
            assertPixelSnapshot(of: host, as: .image(precision: 0.9995, perceptualPrecision: 0.97), named: name, testName: testName)
        }
    }

    /// O painel sem documento só diz que está abrindo depois de um instante: a imagem é sempre a de depois.
    static func waits(_ page: PipelinePage) async throws {
        for _ in 0..<500 where !page.panel.isLate { try await Task.sleep(for: .milliseconds(20)) }
        #expect(page.panel.isLate)
    }

    // MARK: Imagens

    @Test(arguments: PipelineExample.pipelines)
    func pipeline(_ example: String) async throws {
        let screen = try PipelineScreen(), page = try screen.open(example)
        if let whole = PipelineCaptureTests.whole.first(where: { $0[1] == example }) {
            try screen.show(panel: whole[2], on: page)
            try screen.show(agent: whole[3], on: page)
        } else if page.panelPlace != nil {  // sem documento, o painel diz que está abrindo depois de um instante
            try await Self.waits(page)
        }
        try await Self.picture(screen.view(page), example, size: PipelineCaptureTests.approved, testName: "pipeline")
    }

    @Test(arguments: PipelineExample.homes)
    func home(_ example: String) async throws {
        let screen = try PipelineScreen()
        screen.controller.visit(.all)
        screen.controller.hear(.document(.home, .home(try PipelineExample.read(example))), isHome: true)
        try await Self.picture(screen.dressed(PipelinesHomeView(controller: screen.controller)), example, size: CGSize(width: 1000, height: 620), testName: "home")
    }

    /// Needs You na largura da lateral: com um botão ele fica ao lado da frase, com dois eles descem.
    @Test func needs() async throws {
        let screen = try PipelineScreen(), home: HomeDoc = try PipelineExample.read("home.late")
        let rows = VStack(spacing: 0) { ForEach(home.needs) { SidebarPipelineNeedRow(controller: screen.controller, need: $0) } }
        try await Self.picture(screen.dressed(rows.padding(DS.Space.s2).frame(maxHeight: .infinity, alignment: .top)), "two-buttons", size: CGSize(width: 248, height: 240))
    }

    /// Janela estreita: a coluna do agente vira botão. Janela baixa: o painel fica só com as abas.
    @Test func smallWindow() async throws {
        let screen = try PipelineScreen(), page = try screen.open("hotel-prices.review")
        try screen.show(panel: "hotel-prices.panel.fix", on: page)
        try screen.show(agent: "hotel-prices.agent.review", on: page)
        try await Self.picture(screen.view(page), "small", size: CGSize(width: 760, height: 560))
    }

    /// O que a mão e o teclado mudam no desenho.
    @Test func hands() async throws {
        for (name, example, size, act) in [
            ("drag", "hotel-prices.where", PipelineCaptureTests.approved, { $0.canvas?.drag("clean-prices", from: CGPoint(x: 488, y: 180), by: CGSize(width: 30, height: 98)) }),
            ("keyboard", "hotel-prices.review", PipelineCaptureTests.approved, { $0.canvas?.showsCursor = true; _ = $0.canvas?.walk(.right) }),
            ("zoom", "acme-everything", PipelineCaptureTests.approved, { $0.canvas?.zoom(by: 1.8, around: CGPoint(x: 300, y: 200)) }),
            ("small-panel", "hotel-prices.review", CGSize(width: 760, height: 560), { $0.isPanelOpen = true }),
            ("small-agent", "hotel-prices.review", CGSize(width: 760, height: 480), { $0.isAgentOpen = true }),
        ] as [(String, String, CGSize, (PipelinePage) -> Void)] {
            let screen = try PipelineScreen(), page = try screen.open(example)
            if name.hasPrefix("small") {
                try screen.show(panel: "hotel-prices.panel.fix", on: page)
                try screen.show(agent: "hotel-prices.agent.review", on: page)
            }
            if page.panelPlace != nil, page.panel.doc == nil { try await Self.waits(page) }
            try await Self.picture(screen.view(page), name, size: size) { act(page) }
        }
    }

    /// O risco que corre um fio não deixa nada para trás, e com "reduzir movimento" nem sai.
    @Test func whatTravelsGoesAway() async throws {
        let screen = try PipelineScreen(), page = try screen.open("customer-360"), canvas = try #require(page.canvas)
        let (window, _) = PipelineScreen.host(screen.view(page), size: PipelineCaptureTests.approved)
        defer { window.close(); MotionPolicy.shared.preference = .followSystem }
        let view = try #require(canvas.motion), pulse: PulseDoc = try PipelineExample.read("customer-360.pulse")
        let first = try #require(canvas.doc.pulses[pulse.source])
        func layers() -> Int { view.layer?.sublayers?.first?.sublayers?.count ?? 0 }
        let quiet = layers()
        if !MotionPolicy.shared.reduceMotion {  // o Mac de quem roda o teste pode já pedir menos movimento
            view.travel(first.path, color: PipelineMotionView.color(first.color), milliseconds: 100)
            #expect(layers() == quiet + 1)
            for _ in 0..<80 where layers() != quiet { try await Task.sleep(for: .milliseconds(25)) }
            #expect(layers() == quiet)
        }
        MotionPolicy.shared.preference = .on
        view.travel(first.path, color: PipelineMotionView.color(first.color), milliseconds: 100)
        #expect(layers() == quiet)
    }

    @Test func serviceStates() async throws {
        for (name, state) in [
            ("preparing", PipelineServer.State.preparing(progress: 0.4)), ("failed", .failed("Python could not open the folder of Racky. Check that the disk is not full.")),
        ] {
            let screen = try PipelineScreen(), page = screen.controller.page("hotel-prices")
            screen.controller.visit(.one("hotel-prices"))
            screen.controller.hear(state)
            try await Self.picture(screen.view(page), name, size: CGSize(width: 1211, height: 700))
        }
        let screen = try PipelineScreen(), page = try screen.open("customer-360")
        screen.controller.hear(.link(.down(PipelineProblem(.stopped))), isHome: false)
        #expect(screen.controller.isDown)
        try await Self.waits(page)
        try await Self.picture(screen.view(page), "stopped", size: CGSize(width: 1211, height: 700))
        screen.controller.hear(.link(.open), isHome: false)
        #expect(!screen.controller.isDown)
    }

    /// O Markdown do agente, desenhado como na web.
    @Test func whatAnAgentWrites() async throws {
        let screen = try PipelineScreen(), page = try screen.open("customer-360")
        let text = """
        ## What changed
        The portal moved: the list left `/portal/api/envios` and now comes from **`/api/v2/remessas`**.

        - `referencia` became the order
        - `status` comes in *English* now, so the step translates it before the table
          - nothing else changed
        1. Tested on 1,206 rows
        2. See [the page](https://andorim.example/docs)

        | Field | Before | Now |
        |---|---|--:|
        | total | R$ 249,90 | 249.90 |

        ```
        for row in page.json("/api/v2/remessas"):
            yield {"order": row["referencia"]}
        ```
        """
        var doc = try #require(try JSONSerialization.jsonObject(with: PipelineExample.data("customer-360.agent")) as? [String: Any])
        doc["messages"] = [["id": "m1", "kind": "say", "title": NSNull(), "text": text, "tone": "neutral", "mark": NSNull()] as [String: Any]]
        doc["building"] = [Any]()
        doc["needs"] = [Any]()
        page.show(try JSONDecoder().decode(AgentDoc.self, from: JSONSerialization.data(withJSONObject: doc)))
        try await Self.waits(page)
        try await Self.picture(screen.view(page), "prose", size: CGSize(width: 1211, height: 900))
    }
}
