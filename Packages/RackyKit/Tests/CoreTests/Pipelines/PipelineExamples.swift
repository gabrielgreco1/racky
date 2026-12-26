import Foundation

@testable import RackyCore

/// Os exemplos das telas (`runtime/pipelines/fixtures/views`): os mesmos arquivos que a página web e o serviço testam.
enum PipelineExamples {
    static let runtime: URL = {
        var root = URL(fileURLWithPath: #filePath)
        while root.path != "/", !FileManager.default.fileExists(atPath: root.appendingPathComponent("runtime/pipelines/fixtures/views").path) { root.deleteLastPathComponent() }
        return root.appendingPathComponent("runtime/pipelines")
    }()

    static let names: [String] = {
        let files = (try? FileManager.default.contentsOfDirectory(atPath: runtime.appendingPathComponent("fixtures/views").path)) ?? []
        return files.filter { $0.hasSuffix(".json") }.map { String($0.dropLast(5)) }.sorted()
    }()

    static func data(_ name: String) throws -> Data { try Data(contentsOf: runtime.appendingPathComponent("fixtures/views/\(name).json")) }
    static func read<T: Decodable>(_ name: String, as type: T.Type = T.self) throws -> T { try JSONDecoder().decode(type, from: data(name)) }

    /// De qual documento um arquivo é exemplo: `hotel-prices.panel.fix` → `panel`. A mesma regra de `fixtures/build_views.py`.
    static func kind(_ name: String) -> String { name.split(separator: ".").map(String.init).first { documents[$0] != nil } ?? "pipeline" }

    /// Lê um exemplo no tipo dele e devolve algo que se compara.
    static let documents: [String: @Sendable (Data) throws -> AnyDocument] = [
        "home": { try AnyDocument(HomeDoc.self, $0) }, "new": { try AnyDocument(NewDoc.self, $0) }, "pipeline": { try AnyDocument(PipelineDoc.self, $0) },
        "panel": { try AnyDocument(PanelDoc.self, $0) }, "agent": { try AnyDocument(AgentDoc.self, $0) }, "build": { try AnyDocument(BuildDoc.self, $0) },
        "connections": { try AnyDocument(ConnectionsDoc.self, $0) }, "sign-in": { try AnyDocument(SignInDoc.self, $0) }, "add": { try AnyDocument(AddDoc.self, $0) },
        "sessions": { try AnyDocument(SessionsDoc.self, $0) }, "chat": { try AnyDocument(ChatDoc.self, $0) }, "computers": { try AnyDocument(ComputersDoc.self, $0) },
        "data": { try AnyDocument(DataDoc.self, $0) }, "library": { try AnyDocument(LibraryDoc.self, $0) }, "pulse": { try AnyDocument(PulseDoc.self, $0) },
    ]
}

/// Um documento de qualquer tipo, só para dizer se dois são iguais.
struct AnyDocument: Equatable {
    private let value: any Equatable
    private let same: (any Equatable) -> Bool

    init<T: Decodable & Equatable>(_ type: T.Type, _ data: Data) throws {
        let made = try JSONDecoder().decode(type, from: data)
        value = made
        same = { ($0 as? T) == made }
    }

    static func == (a: AnyDocument, b: AnyDocument) -> Bool { a.same(b.value) }
}

/// Um valor de um exemplo e o caminho até ele, para trocar só aquele valor e ver se o documento em Swift percebe.
struct ExampleLeaf {
    enum Step: Hashable { case key(String), item(Int) }

    var steps: [Step]
    /// O caminho sem o que muda de exemplo para exemplo: posição na lista e nomes livres viram `*`, e o tipo do objeto entra no nome.
    var pattern: String
    var value: DocValue

    static func all(of value: DocValue) -> [ExampleLeaf] {
        var found: [ExampleLeaf] = []
        func walk(_ value: DocValue, _ steps: [Step], _ pattern: String) {
            switch value {
            case .object(let object) where !object.isEmpty:
                // Num desenho e numa linha de plano, `kind` é só mais um valor: não muda quais chaves existem.
                let plain = pattern.hasSuffix(".canvas") || pattern.hasSuffix(".rows[]")
                let type = plain ? "" : ["kind", "type"].compactMap { object[$0]?.text }.first.map { "<\($0)>" } ?? ""
                for (name, inner) in object.sorted(by: { $0.key < $1.key }) {
                    let free = ["pulses", "flow", "args"].contains { pattern.hasSuffix("." + $0) } || (pattern.hasSuffix(".nodes"))
                    walk(inner, steps + [.key(name)], pattern + type + "." + (free ? "*" : name))
                }
            case .list(let list) where !list.isEmpty:
                for (n, inner) in list.enumerated() { walk(inner, steps + [.item(n)], pattern + "[]") }
            default: found.append(ExampleLeaf(steps: steps, pattern: pattern, value: value))
            }
        }
        walk(value, [], "")
        return found
    }

    /// O exemplo inteiro com outro valor aqui.
    func swapped(_ new: DocValue, in document: DocValue) -> DocValue { Self.swap(document, steps[...], new) }

    private static func swap(_ value: DocValue, _ steps: ArraySlice<Step>, _ new: DocValue) -> DocValue {
        guard let step = steps.first else { return new }
        switch (step, value) {
        case (.key(let name), .object(var object)):
            object[name] = swap(object[name] ?? .null, steps.dropFirst(), new)
            return .object(object)
        case (.item(let n), .list(var list)):
            list[n] = swap(list[n], steps.dropFirst(), new)
            return .list(list)
        default: return value
        }
    }
}
