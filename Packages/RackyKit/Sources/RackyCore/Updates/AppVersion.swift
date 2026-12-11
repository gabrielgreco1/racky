import Foundation

/// Versão do app (`major.minor.patch`), comparada por número: `0.10.0` é maior que `0.9.9`.
public struct AppVersion: Codable, Hashable, Comparable, Sendable, CustomStringConvertible {
    public var major: Int
    public var minor: Int
    public var patch: Int

    public init(_ major: Int, _ minor: Int, _ patch: Int) { self.major = major; self.minor = minor; self.patch = patch }

    /// Tag de uma release do app: exatamente `v<major>.<minor>.<patch>`. Sufixo (`v1.2.3-rc1`), parte faltando (`v1.2`), zero à
    /// esquerda, outra família (`runtime-0.3.0`) ou número que não cabe: `nil`.
    public init?(releaseTag tag: String) {
        guard tag.hasPrefix("v"), let version = AppVersion(numbers: tag.dropFirst()) else { return nil }
        self = version
    }

    /// `1.2.3`, só dígitos e dois pontos.
    init?(numbers text: some StringProtocol) {
        let parts = text.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 3 else { return nil }
        var values: [Int] = []
        for part in parts {
            guard !part.isEmpty, part.utf8.allSatisfy({ $0 >= 0x30 && $0 <= 0x39 }), part == "0" || part.first != "0", let value = Int(part) else { return nil }
            values.append(value)
        }
        self.init(values[0], values[1], values[2])
    }

    public var description: String { "\(major).\(minor).\(patch)" }
    /// A tag da release desta versão (`v1.2.3`).
    public var tag: String { "v\(description)" }

    public static func < (a: AppVersion, b: AppVersion) -> Bool { (a.major, a.minor, a.patch) < (b.major, b.minor, b.patch) }
}

/// A versão do app que está rodando, lida do `CFBundleShortVersionString`.
public struct InstalledVersion: Hashable, Sendable {
    public var version: AppVersion
    /// `1.2.3-rc1`: build de pré-lançamento; a `1.2.3` final é mais nova que ele.
    public var isPrerelease: Bool

    public init(version: AppVersion, isPrerelease: Bool = false) { self.version = version; self.isPrerelease = isPrerelease }

    /// `nil` quando não há versão de verdade: fora de um `.app` (`swift run`, testes) o Info.plist não existe, e um texto que não é
    /// `1.2.3` nem `1.2.3-sufixo` (por exemplo `dev`) não é comparável. Sem versão, nenhum aviso de atualização aparece.
    public init?(bundleVersion text: String?) {
        guard let text = text?.trimmingCharacters(in: .whitespaces), !text.isEmpty else { return nil }
        // O `release.sh` aceita `1.2.3-rc1` e `1.2.3.rc1`: o sufixo começa no primeiro caractere depois do terceiro número.
        let parts = text.split(separator: ".", maxSplits: 2, omittingEmptySubsequences: false)
        guard parts.count == 3 else { return nil }
        let patch = parts[2].prefix { $0.isASCII && $0.isNumber }
        let rest = parts[2].dropFirst(patch.count)
        guard let version = AppVersion(numbers: "\(parts[0]).\(parts[1]).\(patch)"), rest.isEmpty || rest.first == "-" || rest.first == "." else { return nil }
        self.init(version: version, isPrerelease: !rest.isEmpty)
    }

    /// A release publicada é mais nova que este build?
    public func isOlder(than release: AppVersion) -> Bool { version < release || (version == release && isPrerelease) }
}
