import Foundation

/// Lê um objeto que veio do serviço de pipelines. Há duas leituras, e a escolha é de quem escreve o tipo:
/// - tolerante (`maybe`, `text`, `list`...): o que falta, é `null` ou veio torto vira o valor neutro, e o resto do documento aparece;
/// - exigente (`need`, `sure`, `all`): o que está torto derruba a peça inteira. Serve para o que não pode sumir calado, como uma linha do
///   plano que a pessoa vai aprovar.
struct DocReader {
    private let box: KeyedDecodingContainer<DocKey>

    init(_ decoder: any Decoder) throws { box = try decoder.container(keyedBy: DocKey.self) }
    private init(_ box: KeyedDecodingContainer<DocKey>) { self.box = box }

    // MARK: Tolerante

    func maybe<T: Decodable>(_ key: DocKey, as type: T.Type = T.self) -> T? { try? box.decodeIfPresent(type, forKey: key) }
    func text(_ key: DocKey) -> String { maybe(key) ?? "" }
    func number(_ key: DocKey) -> Double { maybe(key) ?? 0 }
    func count(_ key: DocKey) -> Int { maybe(key) ?? 0 }
    func flag(_ key: DocKey) -> Bool { maybe(key) ?? false }
    func word<T: DocWord>(_ key: DocKey) -> T { maybe(key) ?? .strange }
    func mark(_ key: DocKey) -> DocMark { maybe(key) ?? .unknown }
    /// A lista sem os itens que não deu para ler.
    func list<T: Decodable>(_ key: DocKey) -> [T] { maybe(key, as: Lossy<T>.self)?.items ?? [] }
    /// Um objeto de nomes livres, sem os que não deu para ler.
    func table<T: Decodable>(_ key: DocKey) -> [String: T] { maybe(key, as: [String: Slot<T>].self)?.compactMapValues(\.value) ?? [:] }
    /// Só endereço `https:`: o resto não é link nesta tela.
    func link(_ key: DocKey) -> URL? { maybe(key, as: String.self).flatMap(URL.init(webPage:)) }

    // MARK: Exigente

    func need<T: Decodable>(_ key: DocKey, as type: T.Type = T.self) throws -> T { try box.decode(type, forKey: key) }
    /// Pode faltar; se veio, tem que estar certo.
    func sure<T: Decodable>(_ key: DocKey, as type: T.Type = T.self) throws -> T? { try box.decodeIfPresent(type, forKey: key) }

    /// O objeto que está dentro de uma chave.
    func inside(_ key: DocKey) throws -> DocReader { DocReader(try box.nestedContainer(keyedBy: DocKey.self, forKey: key)) }

    /// Para o que o tipo confere além do formato.
    func wrong(_ key: DocKey, _ why: String) -> DecodingError {
        DecodingError.dataCorruptedError(forKey: key, in: box, debugDescription: why)
    }
}

/// O nome de uma chave como está no JSON, para não haver um enum de chaves por tipo.
struct DocKey: CodingKey, ExpressibleByStringLiteral {
    let stringValue: String
    var intValue: Int? { nil }

    init(stringLiteral value: String) { stringValue = value }
    init(stringValue: String) { self.stringValue = stringValue }
    init?(intValue: Int) { nil }
}

/// Uma lista em que um item torto não derruba os outros.
struct Lossy<T: Decodable>: Decodable {
    let items: [T]

    init(from decoder: any Decoder) throws {
        var list = try decoder.unkeyedContainer()
        var items: [T] = []
        while !list.isAtEnd {
            if try list.decodeNil() { continue }
            if let item = try list.decode(Slot<T>.self).value { items.append(item) }
        }
        self.items = items
    }
}

/// Um lugar que pode ter ficado vazio: ler nunca falha, e assim a lista anda para o item seguinte.
struct Slot<T: Decodable>: Decodable {
    let value: T?
    init(from decoder: any Decoder) { value = try? T(from: decoder) }
}

/// Uma palavra de um grupo fechado do contrato. A que este Racky não conhece vira `strange`, sempre algo que a tela já sabe desenhar.
public protocol DocWord: RawRepresentable, Codable, CaseIterable, Hashable, Sendable where RawValue == String {
    static var strange: Self { get }
}

extension DocWord {
    public init(from decoder: any Decoder) throws {
        self = try Self(rawValue: decoder.singleValueContainer().decode(String.self)) ?? .strange
    }
}

/// Um valor solto de um documento (`args` de uma ação, `value` de um campo): entra e sai igual, sem o app saber o que é.
public enum DocValue: Codable, Hashable, Sendable {
    case null, flag(Bool), whole(Int), number(Double), text(String), list([DocValue]), object([String: DocValue])

    public init(from decoder: any Decoder) throws {
        let box = try decoder.singleValueContainer()
        if box.decodeNil() { self = .null }
        else if let value = try? box.decode(Bool.self) { self = .flag(value) }
        else if let value = try? box.decode(Int.self) { self = .whole(value) }
        else if let value = try? box.decode(Double.self) { self = .number(value) }
        else if let value = try? box.decode(String.self) { self = .text(value) }
        else if let value = try? box.decode([DocValue].self) { self = .list(value) }
        else { self = .object(try box.decode([String: DocValue].self)) }
    }

    public func encode(to encoder: any Encoder) throws {
        var box = encoder.singleValueContainer()
        switch self {
        case .null: try box.encodeNil()
        case .flag(let value): try box.encode(value)
        case .whole(let value): try box.encode(value)
        case .number(let value): try box.encode(value)
        case .text(let value): try box.encode(value)
        case .list(let value): try box.encode(value)
        case .object(let value): try box.encode(value)
        }
    }

    public var text: String? { if case .text(let value) = self { value } else { nil } }
    public var whole: Int? { if case .whole(let value) = self { value } else { nil } }
    public var flag: Bool? { if case .flag(let value) = self { value } else { nil } }
    /// Os textos de uma lista, como os dias escolhidos num campo.
    public var texts: [String]? { if case .list(let values) = self { values.compactMap(\.text) } else { nil } }
}

extension URL {
    /// Um endereço que pode ir para o navegador da pessoa: `https:` com um nome de site, e nada mais.
    init?(webPage text: String) {
        guard let url = URL(string: text), url.scheme?.lowercased() == "https", url.host()?.isEmpty == false else { return nil }
        self = url
    }
}
