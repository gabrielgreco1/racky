import RackyCore
import Foundation

/// O que o leitor de tela fala de uma caixa: o nome, o estado, que na tela é só uma cor, e o que está escrito nela.
@MainActor
enum PipelineSpoken {
    static func value(_ node: PipelineDoc.Node) -> String {
        let state = said(node), foot = node.foot?.text
        let words = [state == foot ? nil : state, node.text] + node.rows.map { $0.text.isEmpty ? $0.title : "\($0.title) \($0.text)" } + node.body.map(said) + [foot]
        return words.compactMap(\.self).filter { !$0.isEmpty }.joined(separator: ", ")
    }

    /// Em "Where it runs", a faixa em que a caixa está é o que a vista mostra.
    static func value(_ node: PipelineDoc.Node, in lanes: [PipelineDoc.Canvas.Lane]) -> String {
        let lane = lanes.first { $0.y <= node.frame.midY && node.frame.midY < $0.y + $0.height }
        return [lane?.title, value(node)].compactMap(\.self).filter { !$0.isEmpty }.joined(separator: ", ")
    }

    /// O ponto no fim da linha de um pipeline é só uma cor.
    static func value(_ pipeline: HomeDoc.Pipeline) -> String { pipeline.dot == nil ? "" : String(localized: "Needs You", bundle: .module) }

    private static func said(_ node: PipelineDoc.Node) -> String? {
        switch node.state {
        case .idle: nil
        case .waiting: String(localized: "Waiting", bundle: .module)
        case .running: String(localized: "Running", bundle: .module)
        case .ok: node.shape == .tile ? String(localized: "Connected", bundle: .module) : String(localized: "OK", bundle: .module)
        case .failed: String(localized: "Failed", bundle: .module)
        case .fixing: String(localized: "Being fixed", bundle: .module)
        case .building: node.progress.map { String(localized: "Being built, \($0.formatted(.percent.precision(.fractionLength(0))))", bundle: .module) }
            ?? String(localized: "Being built", bundle: .module)
        case .new: String(localized: "pipelines.new", defaultValue: "New", bundle: .module)
        case .paused: String(localized: "Paused", bundle: .module)
        case .needsYou: String(localized: "Needs You", bundle: .module)
        }
    }

    private static func said(_ block: PipelineDoc.Block) -> String {
        func rows(_ lines: [[String]]) -> [String] { lines.map { $0.joined(separator: " ") } }
        return switch block {
        case .changes(let lines): lines.map { String(localized: "\($0.before) becomes \($0.after)", bundle: .module) }.joined(separator: ", ")
        case .join(_, let to): to
        case .count(let value, let label): "\(value) \(label)"
        case .checks(let lines): lines.map { String(localized: "\(PipelineSign.said($0.state)): \($0.text)", bundle: .module) }.joined(separator: ", ")
        case .pairs(let lines, _): rows(lines).joined(separator: ", ")
        case .marks(let marks, let more): marks.count + more == 1 ? String(localized: "1 app", bundle: .module) : String(localized: "\(marks.count + more) apps", bundle: .module)
        case .page(let address, let lines, let bar): ([address] + rows(lines) + [bar?.text].compactMap(\.self)).joined(separator: ", ")
        }
    }
}
