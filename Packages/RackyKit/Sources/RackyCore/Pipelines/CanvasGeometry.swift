import CoreGraphics

// As contas do desenho que são da tela, porque dependem do que a pessoa faz: o fio de uma caixa que ela arrasta, a seta que ela aperta e o tamanho
// da janela. Toda outra posição vem pronta do serviço.

extension PipelineDoc.Wire {
    /// O caminho deste fio com as caixas onde estão AGORA (`frames`, por id). nil = uma das pontas não está no desenho.
    public func route(_ frames: [String: CGRect]) -> DocPath? {
        if let path { return path }
        guard let curve, let a = from.flatMap({ frames[$0] }), let b = to.flatMap({ frames[$0] }) else { return nil }
        return Self.route(curve, from: a, to: b)
    }

    public static func route(_ curve: Curve, from a: CGRect, to b: CGRect) -> DocPath {
        switch curve {
        case .side:
            let start = CGPoint(x: a.maxX, y: a.midY), end = CGPoint(x: b.minX, y: b.midY)
            let pull = max(26, abs(end.x - start.x) / 2)
            return DocPath([.move(start), .curve(CGPoint(x: start.x + pull, y: start.y), CGPoint(x: end.x - pull, y: end.y), to: end)])
        case .down:
            let start = CGPoint(x: a.midX, y: a.maxY), end = CGPoint(x: b.midX, y: b.minY)
            let pull = max(22, abs(end.y - start.y) / 2)
            return DocPath([.move(start), .curve(CGPoint(x: start.x, y: start.y + pull), CGPoint(x: end.x, y: end.y - pull), to: end)])
        }
    }
}

extension PipelineDoc.Canvas {
    public enum Direction: CaseIterable, Sendable { case left, right, up, down }

    /// Onde está cada caixa. `moved` são as que a pessoa arrastou e o serviço ainda não devolveu.
    public func frames(moved: [String: CGPoint] = [:]) -> [String: CGRect] {
        Dictionary(uniqueKeysWithValues: nodes.map { ($0.id, CGRect(origin: moved[$0.id] ?? $0.frame.origin, size: $0.frame.size)) })
    }

    /// Para onde uma seta leva a partir de `id`; nil = não há caixa daquele lado. Sem caixa escolhida, qualquer seta vai para a primeira.
    public func neighbour(of id: String?, toward direction: Direction, moved: [String: CGPoint] = [:]) -> String? {
        let frames = frames(moved: moved)
        guard let id, let here = frames[id] else { return nodes.first?.id }
        var best: (id: String, cost: CGFloat)?
        for node in nodes where node.id != id {
            guard let there = frames[node.id], let cost = Self.cost(from: here, to: there, toward: direction), cost < best?.cost ?? .infinity else { continue }
            best = (node.id, cost)
        }
        return best?.id
    }

    /// Quanto custa ir de uma caixa a outra naquela direção; nil = não fica daquele lado. O desvio pesa mais que a distância: a caixa bem à frente
    /// ganha da que está mais perto em diagonal.
    private static func cost(from here: CGRect, to there: CGRect, toward direction: Direction) -> CGFloat? {
        let ahead: CGFloat, aside: CGFloat, drift: CGFloat
        switch direction {
        case .right: ahead = there.minX - here.maxX
        case .left: ahead = here.minX - there.maxX
        case .down: ahead = there.minY - here.maxY
        case .up: ahead = here.minY - there.maxY
        }
        guard ahead >= -1 else { return nil }  // encostadas ainda contam
        switch direction {
        case .left, .right:
            aside = max(0, there.minY - here.maxY, here.minY - there.maxY)
            drift = abs(there.midY - here.midY)
        case .up, .down:
            aside = max(0, there.minX - here.maxX, here.minX - there.maxX)
            drift = abs(there.midX - here.midX)
        }
        return ahead + aside * 3 + drift / 100
    }

    /// Quanto o desenho encolhe ou cresce para caber em `room`, dentro do `fit` do documento.
    public func scale(in room: CGSize) -> CGFloat {
        guard room.width > 0, room.height > 0 else { return fit.lowerBound }
        return min(fit.upperBound, max(fit.lowerBound, min(room.width / size.width, room.height / size.height)))
    }

    /// O canto de cima do desenho em `room`: no meio quando sobra espaço, em zero quando não cabe e a pessoa rola.
    public func origin(in room: CGSize, scale: CGFloat) -> CGPoint {
        CGPoint(x: max(0, (room.width - size.width * scale) / 2), y: max(0, (room.height - size.height * scale) / 2))
    }
}
