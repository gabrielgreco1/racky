import RackyCore
import RackyDesignSystem
import AppKit
import SwiftUI
import Testing

@testable import RackyUI

/// 35 apps na tela: quanto custa um quadro de cada gesto, e quanto custa não fazer nada.
@MainActor
@Suite(.serialized, .offscreenAppKit, .tags(.integration))
struct PipelinePerfTests {
    private final class Count { var bodies: [String: Int] = [:] }

    private struct Counted: View {
        let box: PipelineBox
        let canvas: PipelineCanvas
        let count: Count
        var body: some View {
            let _ = count.bodies[box.id, default: 0] += 1
            PipelineBoxFace(node: box.node, kind: canvas.stage.kind, k: canvas.sharp, isSelected: box.isSelected, isHeld: box.isHeld, isHovered: false)
        }
    }

    private func milliseconds(_ frames: Int, _ view: NSView, _ change: (Int) -> Void) -> (median: Double, worst: Double) {
        var times: [Double] = []
        for frame in 0..<frames {
            let start = CFAbsoluteTimeGetCurrent()
            change(frame)
            view.layoutSubtreeIfNeeded()
            view.window?.displayIfNeeded()
            CATransaction.flush()
            times.append((CFAbsoluteTimeGetCurrent() - start) * 1000)
        }
        times.sort()
        return (times[times.count / 2], times[times.count * 95 / 100])
    }

    @Test func everyGestureFitsInAFrame() async throws {
        let screen = try PipelineScreen(), page = try screen.open("acme-everything"), canvas = try #require(page.canvas)
        let (window, host) = PipelineScreen.host(screen.view(page), size: PipelineCaptureTests.approved)
        defer { window.close() }
        try await Task.sleep(for: .milliseconds(200))
        _ = milliseconds(10, host) { canvas.zoom(by: $0 % 2 == 0 ? 1.05 : 1 / 1.05, around: CGPoint(x: 400, y: 200)) }
        let zoom = milliseconds(60, host) { canvas.zoom(by: $0 < 30 ? 1.03 : 1 / 1.03, around: CGPoint(x: 400, y: 200)) }
        canvas.zoom(by: 1.6, around: CGPoint(x: 400, y: 200))
        let scroll = milliseconds(60, host) { canvas.scroll(by: CGSize(width: $0 < 30 ? -4 : 4, height: $0 < 30 ? -3 : 3)) }
        canvas.fitWhole()
        let select = milliseconds(30, host) { page.select(canvas.boxes[$0].id) }
        let pulse = milliseconds(30, host) { canvas.light(canvas.boxes[$0].id) }
        var docs = [try PipelineExample.pipeline("acme-everything")]
        docs.append(docs[0])
        docs[1].canvas.nodes[0].title += " "
        let document = milliseconds(30, host) { page.show(docs[$0 % 2]) }
        for (name, time) in [("zoom", zoom), ("scroll", scroll), ("select", select), ("pulse", pulse), ("document", document)] {
            print(String(format: "PIPELINES35 %@ median=%.2fms p95=%.2fms", name, time.median, time.worst))
            #expect(time.median < 16.6, "\(name)")
        }
    }

    @Test func aQuietScreenCostsNothingAndADocumentRepaintsOneBox() async throws {
        let screen = try PipelineScreen(), page = try screen.open("acme-everything"), canvas = try #require(page.canvas), count = Count()
        let stage = PipelineStageView(canvas: canvas) { Counted(box: $0, canvas: canvas, count: count) }
        let (window, host) = PipelineScreen.host(screen.dressed(stage), size: CGSize(width: 870, height: 480))
        defer { window.close() }
        try await Task.sleep(for: .milliseconds(300))
        PipelineScreen.settle(host)
        #expect(count.bodies.count == canvas.boxes.count)

        count.bodies = [:]
        func moving(_ layer: CALayer) -> Int { (layer.animationKeys()?.count ?? 0) + (layer.sublayers ?? []).map(moving).reduce(0, +) }
        #expect(host.layer.map(moving) == 0, "nada pede quadros sem parar")
        var before = rusage(), after = rusage()
        getrusage(RUSAGE_SELF, &before)
        try await Task.sleep(for: .seconds(1))
        getrusage(RUSAGE_SELF, &after)
        func spent(_ usage: rusage) -> Double {
            Double(usage.ru_utime.tv_sec + usage.ru_stime.tv_sec) * 1000 + Double(usage.ru_utime.tv_usec + usage.ru_stime.tv_usec) / 1000
        }
        let cost = spent(after) - spent(before)  // do processo inteiro: só diz algo com esta suíte sozinha, por isso não reprova
        print(String(format: "PIPELINES35 quiet %.2fms of CPU a second", cost))
        #expect(count.bodies.isEmpty)

        var doc = try PipelineExample.pipeline("acme-everything")
        doc.canvas.nodes[3].title += "!"
        page.show(doc)
        PipelineScreen.settle(host)
        #expect(Set(count.bodies.keys) == [doc.canvas.nodes[3].id])
    }

    /// Passar o mouse por cima de uma caixa cheia não a redesenha: só as que clareiam mudam, e as outras saem iguais com o mouse em cima.
    @Test(arguments: ["hotel-prices.review", "hotel-prices.where", "customer-360"])
    func onlyABoxThatLightsUpAnswersTheMouse(_ example: String) throws {
        let doc = try PipelineExample.pipeline(example), screen = try PipelineScreen()
        for node in doc.canvas.nodes {
            func drawn(_ isHovered: Bool) throws -> Data? {
                let face = PipelineBoxFace(node: node, kind: doc.canvas.kind, k: 1, isHovered: isHovered).frame(width: node.frame.width, height: node.frame.height)
                let (window, host) = PipelineScreen.host(screen.dressed(face), size: node.frame.size)
                defer { window.close() }
                return try #require(PipelineScreen.picture(host, scale: 1)).tiffRepresentation
            }
            #expect(try (drawn(false) != drawn(true)) == node.shape.lightsUp, "\(node.id)")
        }
    }

    /// Milhares de linhas: rolar 5.000 custa o mesmo que rolar 500, porque só o que aparece é desenhado. A conta é entre os dois, e não com o relógio: vale num Mac ocupado.
    @Test func longLogsAndTablesScrollWithoutHitches() async throws {
        let screen = try PipelineScreen(), page = try screen.open("hotel-prices.review")
        func long(_ example: String, _ list: String, _ many: Int, _ change: (Int) -> [String: Any]) throws -> PanelDoc {
            var doc = try #require(try JSONSerialization.jsonObject(with: PipelineExample.data(example)) as? [String: Any]), body = try #require(doc["body"] as? [String: Any])
            let some = try #require(body[list] as? [[String: Any]])
            body[list] = (0..<many).map { some[$0 % some.count].merging(change($0)) { $1 } }
            doc["body"] = body
            return try JSONDecoder().decode(PanelDoc.self, from: JSONSerialization.data(withJSONObject: doc))
        }
        /// O quadro do meio ao rolar um pouco por vez e ao pular uma tela por vez.
        func cost(_ doc: PanelDoc, _ many: Int) async throws -> [Double] {
            page.select(doc.node, tab: doc.tab)
            page.panel.heard(try #require(page.panelPlace), doc)
            let area = PipelinePanelArea(controller: screen.controller, page: page, isLow: false)
            let (window, host) = PipelineScreen.host(screen.dressed(area), size: CGSize(width: 870, height: 292))
            defer { window.close() }
            try await Task.sleep(for: .milliseconds(300))
            func scrolls(_ view: NSView) -> [NSScrollView] { ((view as? NSScrollView).map { [$0] } ?? []) + view.subviews.flatMap(scrolls) }
            let scroll = try #require(scrolls(host).max { ($0.documentView?.frame.height ?? 0) < ($1.documentView?.frame.height ?? 0) }), whole = scroll.documentView?.frame.height ?? 0
            #expect(whole > CGFloat(many) * 15, "\(doc.tab): \(whole)")
            return [60, 300].map { step in
                milliseconds(120, host) { frame in
                    scroll.contentView.scroll(to: CGPoint(x: 0, y: (step * CGFloat(frame)).truncatingRemainder(dividingBy: whole - 300)))
                    scroll.reflectScrolledClipView(scroll.contentView)
                }.median
            }
        }
        for (example, list, change) in [
            ("hotel-prices.panel.logs", "lines", { ["text": "line \($0) of the run, with some words"] }),
            ("hotel-prices.panel.data", "rows", { ["key": "r\($0)"] }),
        ] as [(String, String, (Int) -> [String: Any])] {
            let few = try await cost(try long(example, list, 500, change), 500), many = try await cost(try long(example, list, 5000, change), 5000)
            for (gesture, times) in zip(["scroll", "jump"], zip(few, many)) {
                print(String(format: "PIPELINES5000 %@ %@ 500=%.2fms 5000=%.2fms", example, gesture, times.0, times.1))
                #expect(times.1 < times.0 * 4 + 2, "\(example) \(gesture)")
            }
        }
    }
}
