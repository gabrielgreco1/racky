import CoreGraphics
import Foundation
import Testing

@testable import RackyCore

/// As contas do desenho que são da tela: fio de uma caixa arrastada, setas do teclado e tamanho que cabe.
struct CanvasGeometryTests {
    private func canvas(_ name: String) throws -> PipelineDoc.Canvas { try PipelineExamples.read(name, as: PipelineDoc.self).canvas }
    private static let pictures = PipelineExamples.names.filter { PipelineExamples.kind($0) == "pipeline" }

    // MARK: Fios

    /// As fórmulas de 05-telas.md, "Wire".
    @Test func aWireLeavesTheMiddleOfTheBox() {
        let a = CGRect(x: 0, y: 0, width: 100, height: 40), far = CGRect(x: 300, y: 100, width: 100, height: 60), near = CGRect(x: 110, y: 0, width: 100, height: 40)
        #expect(PipelineDoc.Wire.route(.side, from: a, to: far).steps
            == [.move(CGPoint(x: 100, y: 20)), .curve(CGPoint(x: 200, y: 20), CGPoint(x: 200, y: 130), to: CGPoint(x: 300, y: 130))])
        #expect(PipelineDoc.Wire.route(.side, from: a, to: near).steps
            == [.move(CGPoint(x: 100, y: 20)), .curve(CGPoint(x: 126, y: 20), CGPoint(x: 84, y: 20), to: CGPoint(x: 110, y: 20))], "never flatter than 26")
        #expect(PipelineDoc.Wire.route(.down, from: a, to: far).steps
            == [.move(CGPoint(x: 50, y: 40)), .curve(CGPoint(x: 50, y: 70), CGPoint(x: 350, y: 70), to: CGPoint(x: 350, y: 100))])
        #expect(PipelineDoc.Wire.route(.down, from: a, to: CGRect(x: 0, y: 50, width: 100, height: 40)).steps
            == [.move(CGPoint(x: 50, y: 40)), .curve(CGPoint(x: 50, y: 62), CGPoint(x: 50, y: 28), to: CGPoint(x: 50, y: 50))], "never flatter than 22")
    }

    @Test func aWireFollowsTheBoxThePersonDrags() throws {
        let canvas = try canvas("hotel-prices.review")
        let wire = try #require(canvas.wires.first { $0.id == "start:hotels" }), start = try #require(canvas.nodes.first { $0.id == "start" })
        let still = try #require(wire.route(canvas.frames())), dragged = try #require(wire.route(canvas.frames(moved: ["start": CGPoint(x: 50, y: 300)])))
        #expect(still.steps.first == .move(CGPoint(x: start.frame.maxX, y: start.frame.midY)))
        #expect(dragged.steps.first == .move(CGPoint(x: 50 + start.frame.width, y: 300 + start.frame.height / 2)))
    }

    /// Todo fio de todo exemplo dá para desenhar, e os que ligam caixas começam e terminam nelas.
    @Test(arguments: pictures)
    func everyWireOfEveryExampleIsDrawn(name: String) throws {
        let canvas = try canvas(name), frames = canvas.frames()
        for wire in canvas.wires {
            let route = try #require(wire.route(frames), "\(wire.id)")
            #expect(!route.cgPath.isEmpty)
            #expect(CGRect(origin: .zero, size: canvas.size).insetBy(dx: -30, dy: -30).contains(route.cgPath.boundingBoxOfPath), "\(wire.id) leaves the drawing")
        }
        #expect(Set(canvas.wires.map(\.id)).count == canvas.wires.count)
    }

    // MARK: Teclado

    /// Com as setas chega-se a qualquer caixa, a partir da primeira.
    @Test(arguments: pictures)
    func theArrowsReachEveryBox(name: String) throws {
        let canvas = try canvas(name)
        guard let first = canvas.neighbour(of: nil, toward: .down) else { #expect(canvas.nodes.isEmpty); return }
        var seen: Set<String> = [first], next = [first]
        while let id = next.popLast() {
            for direction in PipelineDoc.Canvas.Direction.allCases {
                if let there = canvas.neighbour(of: id, toward: direction), seen.insert(there).inserted { next.append(there) }
            }
        }
        #expect(Set(canvas.nodes.map(\.id)).subtracting(seen).isEmpty)
    }

    @Test func anArrowGoesWhereItPoints() throws {
        let live = try canvas("customer-360")
        #expect(live.neighbour(of: "shopify", toward: .right) == "stripe" && live.neighbour(of: "stripe", toward: .left) == "shopify")
        #expect(live.neighbour(of: "calendar", toward: .right) == "service:webhooks", "out of the tiles, into the service")
        #expect(live.neighbour(of: "service:webhooks", toward: .right) == "clean" && live.neighbour(of: "clean", toward: .down) == "join")
        #expect(live.neighbour(of: "shopify", toward: .down) == "postgres" && live.neighbour(of: "postgres", toward: .up) == "shopify")
        #expect(live.neighbour(of: "shopify", toward: .left) == nil && live.neighbour(of: "shopify", toward: .up) == nil, "there is nothing there: it stays")

        let steps = try canvas("hotel-prices.review")
        #expect(steps.neighbour(of: "hotels", toward: .down) == "exchange-rates" && steps.neighbour(of: "clean-prices", toward: .down) == "prices-look-right")
        #expect(steps.neighbour(of: "hotels", toward: .right) == "clean-prices" && steps.neighbour(of: "postgres", toward: .left) == "clean-prices")
        #expect(steps.neighbour(of: "gone", toward: .right) == "start", "a box that left the drawing starts over")
        #expect(steps.neighbour(of: "start", toward: .left, moved: ["archive": CGPoint(x: -400, y: 176)]) == "archive", "it goes by where the box is now")
    }

    // MARK: Tamanho

    @Test func theDrawingFitsTheWindow() throws {
        let canvas = try canvas("hotel-prices.where")  // 860 x 456, de 0,7 a 1,2
        #expect(canvas.scale(in: CGSize(width: 860, height: 456)) == 1)
        #expect(canvas.scale(in: CGSize(width: 774, height: 2000)) == 0.9, "the tighter side decides")
        #expect(canvas.scale(in: CGSize(width: 200, height: 100)) == 0.7 && canvas.scale(in: CGSize(width: 5000, height: 5000)) == 1.2)
        #expect(canvas.scale(in: .zero) == 0.7, "a window that has no size yet")
        #expect(canvas.origin(in: CGSize(width: 1060, height: 456), scale: 1) == CGPoint(x: 100, y: 0), "in the middle")
        #expect(canvas.origin(in: CGSize(width: 200, height: 100), scale: 0.7) == .zero, "it scrolls from the corner")
    }
}
