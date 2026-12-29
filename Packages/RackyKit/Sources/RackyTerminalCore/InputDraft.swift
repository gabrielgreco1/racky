import RackyProtocol
import Foundation

/// O que alguém digitou num agente e ainda não mandou, contado pelo que passa a caminho do terminal. Olhar a tela não basta: a sugestão que o agente
/// mostra no campo vazio tem a mesma cara de um texto. Na dúvida há rascunho.
public struct InputDraft: Sendable, Equatable {
    public enum State: Sendable, Equatable {
        case empty, writing
        /// O terminal já existia quando este app abriu: ninguém viu o que foi digitado antes.
        case unknown
    }

    public private(set) var state: State
    /// Sobe a cada tecla da pessoa: quem está no meio de um envio percebe que ela começou a escrever.
    public private(set) var touches = 0
    private var letters = 0
    /// Dentro de uma colagem um Enter é uma linha nova, não um envio.
    private var pasting = false

    public init(_ state: State = .empty) { self.state = state }

    public mutating func note(_ bytes: [UInt8], origin: InputOrigin) {
        guard origin != .terminalReply else { return }
        if origin != .appPaste { touches += 1 }
        var index = 0
        while index < bytes.count {
            let byte = bytes[index]
            if byte == 0x1b {
                let sequence = Self.escape(bytes, from: index)
                if sequence.elementsEqual(AgentPaste.start) { pasting = true } else if sequence.elementsEqual(AgentPaste.end) { pasting = false }
                // Alt+Enter ou Shift+Enter é linha nova; setas trazem de volta uma mensagem antiga para o campo.
                if sequence == [0x1b, 0x0d] || sequence.elementsEqual([0x1b, 0x5b, 0x41]) || sequence.elementsEqual([0x1b, 0x4f, 0x41]) { add() }
                index += sequence.count
                continue
            }
            index += 1
            switch byte {
            case _ where pasting: add()
            case 0x0d, 0x03, 0x15: letters = 0; state = .empty  // Enter, Control-C e Control-U esvaziam o campo
            case 0x7f, 0x08:
                letters = max(0, letters - 1)
                if letters == 0, state == .writing { state = .empty }
            case 0x20...0x7e, 0xc0...0xff: add()
            case 0x09, 0x0a, 0x16, 0x19: add()
            default: break  // resto de um caractere de vários bytes, ou atalho que não escreve
            }
        }
    }

    private mutating func add() { letters += 1; state = .writing }

    /// `ESC [ … letra`, `ESC O letra` ou `ESC` com uma tecla.
    private static func escape(_ bytes: [UInt8], from start: Int) -> ArraySlice<UInt8> {
        guard start + 1 < bytes.count else { return bytes[start...] }
        guard bytes[start + 1] == 0x5b else { return bytes[start..<min(start + (bytes[start + 1] == 0x4f ? 3 : 2), bytes.count)] }
        let end = bytes[(start + 2)...].firstIndex { (0x40...0x7e).contains($0) } ?? bytes.count - 1
        return bytes[start...end]
    }

    // MARK: A tela

    /// O campo do agente está vazio nestas linhas? Só responde sim quando acha o campo.
    public static func looksEmpty(_ screen: String) -> Bool {
        guard let line = screen.split(separator: "\n").last(where: { field($0) != nil }), let text = field(line) else { return false }
        return text.isEmpty || suggestions.contains(where: text.hasPrefix)
    }

    /// O que o próprio agente escreve no campo vazio. Uma frase que não está aqui conta como texto da pessoa.
    private static let suggestions = ["Try \"", "Ask Codex to do anything"]

    /// O agente espera uma escolha: a marca do campo está numa opção numerada.
    public static func choosing(_ screen: String) -> Bool {
        guard let text = screen.split(separator: "\n").reversed().lazy.compactMap(field).first else { return false }
        return text.first?.isNumber == true && text.drop(while: \.isNumber).hasPrefix(". ")
    }

    /// A pergunta do agente se a pasta é de confiança: quantas linhas para baixo (negativo = para cima) fica o sim. nil = não é ela que está na tela.
    /// O Claude Code já abre com o "não" marcado, e um Enter ali fecha o agente.
    public static func trust(_ screen: String) -> Int? {
        let lines = screen.split(separator: "\n")
        guard lines.contains(where: { $0.localizedCaseInsensitiveContains("trust this folder") || $0.localizedCaseInsensitiveContains("trust the files") }) else { return nil }
        let options = lines.compactMap { line -> (text: Substring, marked: Bool)? in
            let marked = field(line), bare = marked ?? line.trimmingCharacters(in: CharacterSet(charactersIn: " \t\u{a0}│┃▌"))
            let digits = bare.prefix(while: \.isNumber), text = !digits.isEmpty && bare.dropFirst(digits.count).hasPrefix(". ") ? bare.dropFirst(digits.count + 2) : bare[...]
            return text.hasPrefix("Yes") || text.hasPrefix("No") ? (text, marked != nil) : nil
        }
        guard options.count == 2, let now = options.firstIndex(where: \.marked), let yes = options.firstIndex(where: { $0.text.hasPrefix("Yes") }) else { return nil }
        return yes - now
    }

    private static func field(_ line: Substring) -> String? {
        let bare = line.trimmingCharacters(in: CharacterSet(charactersIn: " \t\u{a0}│┃▌"))
        guard let mark = bare.first, "❯›>".contains(mark) else { return nil }
        return bare.dropFirst().trimmingCharacters(in: CharacterSet(charactersIn: " \t\u{a0}"))
    }

    /// O texto colado já aparece no campo? Um texto longo vira uma etiqueta no Claude Code e no Codex.
    public static func shows(_ text: String, on screen: String) -> Bool {
        func bare(_ text: String) -> String { text.filter { !$0.isWhitespace && !"│┃▌".contains($0) } }
        let tail = String(bare(text).suffix(24)), lines = bare(screen)
        return !tail.isEmpty && lines.contains(tail) || screen.contains("[Pasted text #") || screen.contains("[Pasted Content ")
    }
}
