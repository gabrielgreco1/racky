import Foundation

// Corpos de REQUISIÇÃO do reqlog, antes de saírem do disco para o agente (`reqlog_query`, `reqlog_get`, `reqlog_as_curl`) ou para a tela
// Traffic (corpo e `Copy as cURL`). O runtime do computador já redige cabeçalhos, a query e padrões de token antes de gravar
// (`runtime/computer/racky_egress/reqlog.py`), mas um login feito pelo usuário no Take Over grava `{"email":…,"password":"…"}` inteiro:
// o `SENSITIVE_QUERY` de lá só casa `&chave=valor`, nunca JSON, multipart nem o primeiro campo de um formulário. Esta camada vale para
// qualquer versão do runtime: o valor de toda chave com cara de segredo vira `[redacted]`, a estrutura do corpo fica.

/// Redação dos valores sensíveis de um corpo de requisição (JSON, formulário, multipart, XML e texto solto).
public enum SensitiveBody {
    public static let redacted = "[redacted]"

    /// Pedaços que denunciam a chave em qualquer posição (`newPassword`, `x-api-key`, `card[number]`, `csrf_token`).
    static let fragments = [
        "password", "passwd", "passphrase", "passcode", "pwd", "secret", "token", "apikey", "accesskey", "secretkey", "privatekey", "authkey",
        "credential", "cardnumber", "cardnum", "cardno", "ccnumber", "ccnum", "creditcard", "debitcard", "securitycode", "cvv", "cvc",
        "signature", "authorization", "sessionid", "sessid", "onetimecode", "verificationcode", "smscode", "authcode", "mfacode", "factorcode",
    ]
    /// Palavras curtas que só valem inteiras (`pin`, não `shipping`; `auth`, não `author`; `sig`, não `design`).
    static let words: Set<String> = ["pass", "pw", "pswd", "psw", "otp", "totp", "mfa", "pin", "csc", "pan", "ssn", "sig", "auth", "session", "cookie", "jwt", "bearer"]

    /// A chave (nome de campo JSON, de formulário, de parte multipart ou de tag XML) guarda um segredo? Sem caixa; `camelCase`,
    /// `snake_case`, `kebab-case` e `a[b]` contam como palavras separadas.
    public static func isSensitive(key: String) -> Bool {
        var parts: [String] = []
        var current = ""
        var previousLower = false
        for scalar in key.unicodeScalars {
            let v = scalar.value
            let upper = v >= 65 && v <= 90, lower = v >= 97 && v <= 122, digit = v >= 48 && v <= 57
            guard upper || lower || digit else {
                if !current.isEmpty { parts.append(current); current = "" }
                previousLower = false
                continue
            }
            if upper, previousLower, !current.isEmpty { parts.append(current); current = "" }
            current.unicodeScalars.append(upper ? Unicode.Scalar(v + 32) ?? scalar : scalar)
            previousLower = lower || digit
        }
        if !current.isEmpty { parts.append(current) }
        guard !parts.isEmpty else { return false }
        let compact = parts.joined()
        return fragments.contains { compact.contains($0) } || parts.contains { words.contains($0) }
    }

    /// O corpo com os valores sensíveis trocados por `[redacted]`. Bytes que não são UTF-8 passam como estão (não é texto).
    public static func redact(_ data: Data) -> Data {
        guard !data.isEmpty, let text = String(data: data, encoding: .utf8) else { return data }
        let out = redact(text)
        return out == text ? data : Data(out.utf8)
    }

    public static func redact(_ text: String) -> String {
        guard !text.isEmpty else { return text }
        var out = multipart(text)
        out = String(decoding: jsonKeys(Array(out.utf8)), as: UTF8.self)
        for rule in looseRules { out = rule.apply(out) }
        return cardNumbers(out)
    }

    // MARK: Disco

    /// Reescreve no lugar os corpos de requisição já gravados em `logs/bodies/` (`<id>.request.txt`) que ainda têm valor sensível.
    /// No lugar (mesmo inode, mesma permissão 0600), nunca um arquivo mexido nos últimos segundos (o runtime pode estar no meio da
    /// gravação). Corpos de resposta não são tocados. Devolve quantos arquivos mudaram.
    @discardableResult
    public static func scrubRequestBodies(logs: URL, now: Date = Date()) -> Int {
        let fm = FileManager.default
        let bodies = logs.appendingPathComponent("bodies", isDirectory: true)
        var changed = 0
        for name in (try? fm.contentsOfDirectory(atPath: bodies.path)) ?? [] where name.hasSuffix(".request.txt") {
            let file = bodies.appendingPathComponent(name)
            guard let modified = (try? fm.attributesOfItem(atPath: file.path))?[.modificationDate] as? Date, now.timeIntervalSince(modified) > 2,
                  let data = try? Data(contentsOf: file) else { continue }
            let clean = redact(data)
            guard clean != data, let handle = try? FileHandle(forWritingTo: file) else { continue }
            defer { try? handle.close() }
            do {
                try handle.write(contentsOf: clean)
                try handle.truncate(atOffset: UInt64(clean.count))
                changed += 1
            } catch { continue }
        }
        return changed
    }

    // MARK: JSON

    /// Varre o texto como JSON sem montar árvore: toda string seguida de `:` é uma chave. Preserva ordem, espaços e o resto do corpo, e
    /// funciona com JSON cortado (o runtime grava só os primeiros 64 KiB) ou embutido em outro texto.
    static func jsonKeys(_ s: [UInt8]) -> [UInt8] {
        let quote = UInt8(ascii: "\""), backslash = UInt8(ascii: "\\"), colon = UInt8(ascii: ":")
        func isSpace(_ b: UInt8) -> Bool { b == 0x20 || b == 0x09 || b == 0x0A || b == 0x0D }
        /// Índice logo depois da aspa que fecha a string aberta em `start` (ou o fim do texto).
        func stringEnd(_ start: Int) -> Int {
            var i = start + 1
            while i < s.count {
                if s[i] == backslash { i += 2; continue }
                if s[i] == quote { return i + 1 }
                i += 1
            }
            return s.count
        }
        /// Fim do valor que começa em `start`: string, objeto ou lista (balanceados, pulando strings) ou um literal.
        func valueEnd(_ start: Int) -> Int {
            guard start < s.count else { return start }
            if s[start] == quote { return stringEnd(start) }
            if s[start] == UInt8(ascii: "{") || s[start] == UInt8(ascii: "[") {
                var depth = 0, i = start
                while i < s.count {
                    switch s[i] {
                    case quote: i = stringEnd(i); continue
                    case UInt8(ascii: "{"), UInt8(ascii: "["): depth += 1
                    case UInt8(ascii: "}"), UInt8(ascii: "]"):
                        depth -= 1
                        if depth == 0 { return i + 1 }
                    default: break
                    }
                    i += 1
                }
                return s.count
            }
            var i = start
            while i < s.count, !isSpace(s[i]), s[i] != UInt8(ascii: ","), s[i] != UInt8(ascii: "}"), s[i] != UInt8(ascii: "]") { i += 1 }
            return i
        }
        var out: [UInt8] = []
        out.reserveCapacity(s.count)
        var i = 0
        while i < s.count {
            guard s[i] == quote else { out.append(s[i]); i += 1; continue }
            let end = stringEnd(i)
            var after = end
            while after < s.count, isSpace(s[after]) { after += 1 }
            guard after < s.count, s[after] == colon, end - i >= 2,
                  isSensitive(key: String(decoding: s[(i + 1)..<(end - 1)], as: UTF8.self)) else {
                out.append(contentsOf: s[i..<end]); i = end; continue
            }
            var value = after + 1
            while value < s.count, isSpace(s[value]) { value += 1 }
            let stop = valueEnd(value)
            out.append(contentsOf: s[i..<value])
            if stop > value { out.append(contentsOf: Array("\"\(redacted)\"".utf8)) }
            i = stop
        }
        return out
    }

    // MARK: Formulário, JSON escapado, texto solto e XML

    struct Rule {
        /// `nil` se o padrão não compila (são fixos deste arquivo; o teste de cada formato pega): a regra então não casa nada.
        let regex: NSRegularExpression?
        /// Grupo com o nome da chave e grupo com o valor a trocar.
        let key: Int, value: Int
        var decodeKey = false

        init(_ pattern: String, key: Int, value: Int, decodeKey: Bool = false, options: NSRegularExpression.Options = []) {
            regex = try? NSRegularExpression(pattern: pattern, options: options)
            self.key = key; self.value = value; self.decodeKey = decodeKey
        }

        func apply(_ text: String) -> String {
            let ns = text as NSString
            guard let matches = regex?.matches(in: text, range: NSRange(location: 0, length: ns.length)), !matches.isEmpty else { return text }
            let out = NSMutableString(string: ns)
            for match in matches.reversed() {
                let keyRange = match.range(at: key), valueRange = match.range(at: value)
                guard keyRange.location != NSNotFound, valueRange.location != NSNotFound, valueRange.length > 0 else { continue }
                var name = ns.substring(with: keyRange)
                if decodeKey { name = name.replacingOccurrences(of: "+", with: " ").removingPercentEncoding ?? name }
                if SensitiveBody.isSensitive(key: name) { out.replaceCharacters(in: valueRange, with: SensitiveBody.redacted) }
            }
            return out as String
        }
    }

    static let looseRules: [Rule] = [
        // JSON dentro de uma string JSON: {\"password\":\"hunter2\"}
        Rule(#"\\"([^"\\]{1,128})\\"\s*:\s*\\"((?:[^\\]|\\\\.)*?)\\""#, key: 1, value: 2),
        // GraphQL e afins com a chave sem aspas: password: "hunter2", password: 'x' e, dentro de uma string JSON, password: \"x\"
        Rule(#"(?<![\w"'\\])([A-Za-z_][\w.\-]{0,127})\s*:\s*"((?:[^"\\]|\\.)*)""#, key: 1, value: 2),
        Rule(#"(?<![\w"'\\])([A-Za-z_][\w.\-]{0,127})\s*:\s*'((?:[^'\\]|\\.)*)'"#, key: 1, value: 2),
        Rule(#"(?<![\w"'\\])([A-Za-z_][\w.\-]{0,127})\s*:\s*\\"((?:[^\\]|\\\\.)*?)\\""#, key: 1, value: 2),
        // application/x-www-form-urlencoded e text/plain, COM o primeiro campo; também a query de uma URL citada no corpo.
        Rule(#"(?:^|[?&;\n])([^=&\s"'{}<>,:]{1,200})=([^&#\s"'<>\\]*)"#, key: 1, value: 2, decodeKey: true),
        // XML/SOAP: <password>hunter2</password>
        Rule(#"<((?:[\w.\-]+:)?[\w.\-]{1,128})(?:\s[^<>]*)?>([^<]+)</\1>"#, key: 1, value: 2),
    ]

    /// multipart/form-data: o valor da parte cujo `name` é sensível.
    static let multipartRule = Rule(
        #"Content-Disposition:[ \t]*form-data;[^\r\n]*?\bname="([^"\r\n]*)"[^\r\n]*\r?\n(?:[^\r\n]+\r?\n)*\r?\n(.*?)(?=\r?\n--|\z)"#,
        key: 1, value: 2, options: [.caseInsensitive, .dotMatchesLineSeparators])

    static func multipart(_ text: String) -> String {
        text.range(of: "form-data", options: .caseInsensitive) == nil ? text : multipartRule.apply(text)
    }

    // MARK: Número de cartão

    static let cardRegex = try? NSRegularExpression(pattern: #"(?<![\w.])(?:\d(?:[ \-]|%20|\+)?){12,18}\d(?![\w.])"#)

    /// Sequências que são número de cartão de verdade (prefixo e tamanho de bandeira conhecida + Luhn), sob qualquer chave
    /// (`{"card":{"number":"4242 4242 4242 4242"}}`). Ids numéricos comuns não passam nos três testes juntos.
    static func cardNumbers(_ text: String) -> String {
        let ns = text as NSString
        guard let matches = cardRegex?.matches(in: text, range: NSRange(location: 0, length: ns.length)), !matches.isEmpty else { return text }
        let out = NSMutableString(string: ns)
        for match in matches.reversed() {
            let digits = ns.substring(with: match.range).replacingOccurrences(of: "%20", with: "").unicodeScalars.compactMap { s -> Int? in
                s.value >= 48 && s.value <= 57 ? Int(s.value - 48) : nil
            }
            if isCardNumber(digits) { out.replaceCharacters(in: match.range, with: redacted) }
        }
        return out as String
    }

    static func isCardNumber(_ d: [Int]) -> Bool {
        guard d.count >= 13, d.count <= 19 else { return false }
        let two = d[0] * 10 + d[1], four = d[0] * 1000 + d[1] * 100 + d[2] * 10 + d[3]
        let brand: Bool
        switch d[0] {
        case 4: brand = d.count == 13 || d.count == 16 || d.count == 19  // Visa
        case 5: brand = d.count == 16 && (51...55).contains(two)  // Mastercard
        case 2: brand = d.count == 16 && (2221...2720).contains(four)  // Mastercard (faixa 2)
        case 3: brand = d.count == 15 && (two == 34 || two == 37)  // Amex
        case 6: brand = d.count == 16 && (four == 6011 || two == 65)  // Discover
        default: brand = false
        }
        guard brand else { return false }
        var sum = 0
        for (offset, digit) in d.reversed().enumerated() {
            if offset % 2 == 1 { let doubled = digit * 2; sum += doubled > 9 ? doubled - 9 : doubled } else { sum += digit }
        }
        return sum % 10 == 0
    }
}
