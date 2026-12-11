import Foundation

/// Redação de texto de log e de diagnóstico (08 AR-602): padrões de token e valores de cookie viram `‹redacted›`, a pasta pessoal
/// (`/Users/<nome>`, ou onde ela estiver) vira `~` e o nome de um volume externo (`/Volumes/<nome>`) some.
/// Roda ANTES de gravar em disco e de novo ao montar o pacote de diagnóstico (defesa em profundidade).
public enum LogRedactor {
    public static let marker = "‹redacted›"
    /// O que fica no lugar de uma linha cuja redação não estabiliza (`redactStable`): a linha sai, o resto do texto fica.
    public static let removedLine = "‹line removed by redaction›"

    private struct Rule {
        let regex: NSRegularExpression
        let template: String
        /// Pré-filtro barato (minúsculas): a regex só roda na linha que contém algum destes trechos.
        let anchors: [String]
    }

    // Padrões fixos e testados (LogRedactorTests); a ordem importa: credenciais em URL e cabeçalhos antes dos prefixos soltos.
    private static let rules: [Rule] = {
        let m = NSRegularExpression.escapedTemplate(for: marker)
        let keywords = ["key", "token", "password", "passwd", "secret", "credential"]
        // Nome de pasta num caminho: sem barra, aspas nem pontuação de fim de frase. Com espaço ("John Smith", "Maria da Silva") só
        // quando o nome termina numa barra, senão a regra comeria o resto da frase ("/Users/me and then").
        let word = #"[^/\\\s"':;,)\]\}]+"#
        let folder = "(?:\(word)(?: \(word)){0,3}(?=\\\\?/)|\(word))"
        let table: [(String, String, [String])] = [
            // user:pass@ em URLs (proxy, remotes git); a chave Zyte vai como usuário (`http://<chave>:@host`).
            (#"(?i)([a-z][a-z0-9+.\-]*://)[^/\s:@"']+(?::[^/\s@"']*)?@"#, "$1\(m)@", ["://"]),
            // Cabeçalhos e atribuições de credenciais. Cookie: o valor inteiro (vários pares `nome=valor; ...`), até a aspa que fecha a
            // string ou o fim da linha; a barra invertida de um `\"` de JSON fica onde está.
            (#"(?i)\b((?:set-)?cookie)(\\?["']?\s*[:=]\s*\\?["']?)(?:[^"\\]|\\[^"])+"#, "$1$2\(m)", ["cookie"]),
            (#"(?i)\b(authorization|proxy-authorization)(["']?\s*[:=]\s*["']?)(?:bearer|basic|token)\s+[^\s"',;]+"#, "$1$2\(m)", ["authorization"]),
            (#"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]{6,}"#, "Bearer \(m)", ["bearer"]),
            (#"(?i)\b((?:x-)?api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|client[_-]?secret|password|passwd|secret|token|credentials?)(["']?\s*[:=]\s*["']?)[^\s"',;&]+"#, "$1$2\(m)", keywords),
            // Prefixos conhecidos de token.
            (#"sk-ant-[A-Za-z0-9_\-]{6,}"#, m, ["sk-ant-"]),
            (#"\bsk-[A-Za-z0-9_\-]{16,}"#, m, ["sk-"]),
            (#"\bgh[pousr]_[A-Za-z0-9]{16,}"#, m, ["ghp_", "gho_", "ghu_", "ghs_", "ghr_"]),
            (#"\bgithub_pat_[A-Za-z0-9_]{20,}"#, m, ["github_pat_"]),
            (#"\bxox[abprs]-[A-Za-z0-9\-]{10,}"#, m, ["xox"]),
            (#"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"#, m, ["akia", "asia"]),
            (#"\bAIza[0-9A-Za-z_\-]{35}"#, m, ["aiza"]),
            (#"\b[sr]k_live_[0-9A-Za-z]{16,}"#, m, ["_live_"]),
            (#"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"#, m, ["eyj"]),
            // Volume externo: o nome do disco ("Ana Backup") some, o resto do caminho fica.
            ("(\\\\?/Volumes\\\\?/)\(folder)", "$1\(m)", ["/volumes"]),
            // Pasta pessoal: `/Users/<nome>` vira `~` (o resto do caminho fica). Vale também com a barra escapada de JSON (`\/Users\/nome`),
            // que é como os relatórios de crash do macOS gravam os caminhos.
            ("\\\\?/Users\\\\?/\(folder)", "~", ["/users"]),
        ]
        return table.compactMap { pattern, template, anchors in
            (try? NSRegularExpression(pattern: pattern)).map { Rule(regex: $0, template: template, anchors: anchors) }
        }
    }()

    /// Redige linha a linha (logs JSONL têm uma entrada por linha): só aplica as regras cujo pré-filtro bate, o que mantém
    /// a exportação de 10 MB de log em poucos segundos.
    /// Chave privada PEM: o bloco ocupa várias linhas (ou fica numa só, com `\n` escapado em JSONL), então é redigido no texto inteiro,
    /// antes da divisão por linha. Sem o `END` (corte do log), leva também o corpo base64 que vem depois do `BEGIN`.
    private static let pem = try? NSRegularExpression(
        pattern: #"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----(?:[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|[A-Za-z0-9+/=\s]*)"#)

    /// A pasta pessoal de quem roda o processo: sai inteira, esteja onde estiver (`/Volumes/Ext/Homes/Ana Maria`) e tenha o nome que
    /// tiver. As regras por padrão só conhecem `/Users/<nome>` e adivinham onde um nome com espaço termina.
    private static let ownHome = homeRegex(NSHomeDirectory())

    /// Casa `home` com a barra normal ou escapada, só como caminho inteiro (`/Users/me` não casa em `/Users/merlin`).
    private static func homeRegex(_ home: String) -> NSRegularExpression? {
        let parts = home.split(separator: "/").map { NSRegularExpression.escapedPattern(for: String($0)) }
        guard parts.count >= 2 else { return nil }  // "/" ou "/root": não é uma pasta pessoal que valha esconder
        return try? NSRegularExpression(pattern: parts.map { #"\\?/"# + $0 }.joined() + #"(?=[/\\\s"':;,)\]\}]|$)"#, options: [.anchorsMatchLines])
    }

    public static func redact(_ text: String) -> String { redact(text, homeRegex: ownHome) }

    /// Como `redact`, com a pasta pessoal dada em vez da do processo (testes).
    static func redact(_ text: String, home: String) -> String { redact(text, homeRegex: homeRegex(home)) }

    private static func redact(_ text: String, homeRegex: NSRegularExpression?) -> String {
        guard !text.isEmpty else { return text }
        var text = text
        if let homeRegex {
            text = homeRegex.stringByReplacingMatches(in: text, range: NSRange(text.startIndex..., in: text), withTemplate: "~")
        }
        if text.contains("PRIVATE KEY"), let pem {
            text = pem.stringByReplacingMatches(in: text, range: NSRange(text.startIndex..., in: text), withTemplate: NSRegularExpression.escapedTemplate(for: marker))
        }
        guard text.contains("\n") else { return redactLine(text) }
        var out: [String] = []
        for line in text.split(separator: "\n", omittingEmptySubsequences: false) { out.append(redactLine(String(line))) }
        return out.joined(separator: "\n")
    }

    /// Aplica as regras até o resultado parar de mudar: a troca de uma regra pode formar um texto que outra (ou a mesma) ainda pega
    /// (`/Users//Users/x` vira `/Users/~`, que vira `~`). A linha que não muda, quase todas, custa uma passada só.
    private static func redactLine(_ line: String) -> String {
        var result = line
        for _ in 0 ..< maxPasses {
            let next = applyRules(result)
            if next == result { break }
            result = next
        }
        return result
    }

    private static let maxPasses = 8

    private static func applyRules(_ line: String) -> String {
        let lower = line.lowercased()
        var result = line
        for rule in rules where rule.anchors.contains(where: { lower.contains($0) }) {
            let range = NSRange(result.startIndex..., in: result)
            result = rule.regex.stringByReplacingMatches(in: result, range: range, withTemplate: rule.template)
        }
        return result
    }

    /// `true` se ainda sobra algo que a redação pegaria (verificação do pacote antes de salvar).
    public static func isClean(_ text: String) -> Bool { redact(text) == text }

    /// Redação para o que sai do Mac (o pacote de diagnóstico): o resultado é sempre um texto que a redação não muda mais.
    /// Uma linha que ainda mudaria depois de redigida é redigida de novo e, se não estabilizar, sai sozinha (`removedLine`):
    /// uma linha estranha no log não derruba a exportação nem passa adiante sem redação.
    public static func redactStable(_ text: String) -> String { redactStable(text, using: { redact($0) }) }

    static func redactStable(_ text: String, using pass: (String) -> String) -> String {
        let once = pass(text)
        if pass(once) == once { return once }
        var lines: [String] = []
        for piece in once.split(separator: "\n", omittingEmptySubsequences: false) {
            var line = String(piece)
            var settled = false
            for _ in 0 ..< maxPasses {
                let next = pass(line)
                if next == line { settled = true; break }
                line = next
            }
            lines.append(settled ? line : removedLine)
        }
        let joined = lines.joined(separator: "\n")
        // Linha a linha está estável; se o texto inteiro ainda mudar (um bloco de várias linhas), nada dele sai do Mac.
        return pass(joined) == joined ? joined : removedLine
    }
}
