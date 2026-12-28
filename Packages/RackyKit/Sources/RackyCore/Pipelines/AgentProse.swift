import Foundation

/// O Markdown pequeno que um agente escreve, em blocos: o mesmo que a web desenha (`web/js/markdown.js`). O resto fica como foi escrito.
/// Quem escreve pode ter lido uma página de má-fé: um link só vale em `https`, sem nome antes do site, e o endereço dele aparece escrito.
public enum AgentProse: Equatable, Sendable {
    case text(AttributedString)
    case title(AttributedString)
    /// "•" ou "1.", e quantas listas há por fora.
    case item(String, depth: Int, AttributedString)
    case code(String)
    case table([[AttributedString]])

    public static func blocks(_ text: String) -> [AgentProse] {
        let lines = text.replacingOccurrences(of: "\t", with: "    ").components(separatedBy: "\n")
        var made: [AgentProse] = [], plain: [String] = [], isItem = false, at = 0
        func close() {
            defer { plain = []; isItem = false }
            guard !plain.isEmpty else { return }
            let said = inline(plain.joined(separator: "\n"))
            if isItem, case .item(let mark, let depth, let first)? = made.last { made[made.count - 1] = .item(mark, depth: depth, first + "\n" + said) } else { made.append(.text(said)) }
        }
        while at < lines.count {
            let line = lines[at], bare = line.trimmingCharacters(in: .whitespaces)
            at += 1
            if bare.isEmpty {
                close()
            } else if let fence = ["```", "~~~"].first(where: bare.hasPrefix), !bare.dropFirst(3).contains("`") {
                close()
                var inside: [String] = []
                while at < lines.count, !lines[at].trimmingCharacters(in: .whitespaces).hasPrefix(fence) { inside.append(lines[at]); at += 1 }
                at += 1
                made.append(.code(inside.joined(separator: "\n")))
            } else if let title = line.wholeMatch(of: /\ {0,3}\#{1,6}\ +(.*)/) {
                close()
                made.append(.title(inline(String(title.1))))
            } else if line.contains("|"), at < lines.count, lines[at].contains("-"), lines[at].contains("|"), lines[at].allSatisfy({ "|:- ".contains($0) }) {
                close()
                var rows = [cells(line)]
                at += 1
                while at < lines.count, lines[at].contains("|") { rows.append(cells(lines[at])); at += 1 }
                let wide = rows[0].count
                made.append(.table(rows.map { row in (0..<wide).map { $0 < row.count ? inline(row[$0]) : AttributedString() } }))
            } else if let item = line.wholeMatch(of: /(\ *)([-*+]|\d{1,9}[.)])\ +(\S.*)/) {
                close()
                let mark = item.2.first?.isNumber == true ? "\(item.2.dropLast())." : "•"
                made.append(.item(mark, depth: min(item.1.count / 2, 4), inline(String(item.3))))
                // O que vem logo embaixo, sem linha vazia, ainda é deste item.
                isItem = true
            } else {
                plain.append(isItem ? bare : line)
            }
        }
        close()
        return made
    }

    private static func cells(_ line: String) -> [String] {
        var row = line.trimmingCharacters(in: .whitespaces)
        if row.hasPrefix("|") { row.removeFirst() }
        if row.hasSuffix("|") { row.removeLast() }
        return row.components(separatedBy: "|").map { $0.trimmingCharacters(in: .whitespaces) }
    }

    /// Negrito, itálico, código e link numa linha. A marca que não fecha fica como texto.
    static func inline(_ text: String) -> AttributedString {
        let options = AttributedString.MarkdownParsingOptions(allowsExtendedAttributes: false, interpretedSyntax: .inlineOnlyPreservingWhitespace, failurePolicy: .returnPartiallyParsedIfPossible)
        guard let read = try? AttributedString(markdown: text, options: options) else { return AttributedString(text) }
        var made = AttributedString()
        for run in read.runs {
            var part = AttributedString(String(read[run.range].characters))
            part.inlinePresentationIntent = run.inlinePresentationIntent
            guard let url = run.link ?? run.imageURL else { made += part; continue }
            let name = String(part.characters), address = url.absoluteString
            guard url.scheme == "https", url.host() != nil, url.user() == nil, url.password() == nil else { made += AttributedString(name == address ? name : "\(name) (\(address))"); continue }
            if bare(name) != bare(address) { made += part + " " }
            var shown = AttributedString(address)
            shown.link = url
            made += shown
        }
        return made
    }

    private static func bare(_ address: String) -> String {
        let short = address.hasPrefix("https://") ? String(address.dropFirst(8)) : address
        return short.hasSuffix("/") ? String(short.dropLast()) : short
    }
}
