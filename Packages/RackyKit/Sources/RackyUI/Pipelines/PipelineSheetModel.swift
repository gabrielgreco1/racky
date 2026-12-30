import RackyCore
import RackyPlatform
import Foundation
import Observation

/// O que a pessoa digitou e ainda não mandou. Fechar uma folha ou trocar de pipeline não apaga. Nenhum segredo entra aqui.
@MainActor @Observable
final class PipelineDrafts {
    struct New: Equatable {
        var ask = ""
        var name = ""
        var client = ""
        /// nil = o que veio marcado no documento.
        var place: String?
        var agent: String?
    }

    struct Connector: Equatable {
        var app = ""
        var pipeline: String?
    }

    var new = New()
    var connector = Connector()
    /// O campo do agente (`agent/<nome>`) e o de cada pergunta (`answer/<nome>/<pergunta>`).
    var texts: [String: String] = [:]
    private var settings: [String: [String: DocValue]] = [:]

    static func agent(_ name: String) -> String { "agent/\(name)" }
    static func answer(_ name: String, _ question: String) -> String { "answer/\(name)/\(question)" }

    // MARK: Ajustes

    func value(_ field: PanelDoc.SettingsGroup.Field, of node: String, in name: String) -> DocValue { settings["\(name)/\(node)"]?[field.id] ?? field.value }

    func set(_ field: String, to value: DocValue, of node: String, in name: String) { settings["\(name)/\(node)", default: [:]][field] = value }

    /// Só o que mudou.
    func changes(_ groups: [PanelDoc.SettingsGroup], of node: String, in name: String) -> [String: DocValue] {
        guard let mine = settings["\(name)/\(node)"] else { return [:] }
        var changed: [String: DocValue] = [:]
        for field in groups.flatMap(\.fields) {
            if let value = mine[field.id], !Self.alike(value, field.value) { changed[field.id] = value }
        }
        return changed
    }

    /// Gravado: estes valores deixam de ser rascunho, menos o que a pessoa já mudou de novo.
    func saved(_ values: [String: DocValue], of node: String, in name: String) {
        let left = (settings["\(name)/\(node)"] ?? [:]).filter { values[$0.key] != $0.value }
        settings["\(name)/\(node)"] = left.isEmpty ? nil : left
    }

    /// Um campo vazio e um sem valor são a mesma coisa.
    private static func alike(_ a: DocValue, _ b: DocValue) -> Bool { a == b || [a, b].allSatisfy { $0 == .null || $0 == .text("") } }
}

/// A folha aberta: New pipeline, Add an app, Add a step, Build a connector ou o login de uma conta.
@MainActor @Observable
final class PipelineSheetModel {
    enum Kind: Equatable {
        case new
        case add(pipeline: String, kind: String, after: String?)
        case connector
        case signIn(String)
    }

    private(set) var kind: Kind?
    /// Qual das vezes que uma folha abriu.
    @ObservationIgnored private(set) var turn = 0
    var newDoc: NewDoc?
    var addDoc: AddDoc?
    private(set) var signIn: SignInDoc?
    /// O pedido da folha espera resposta.
    var isBusy = false
    var search = ""
    /// Sobe quando o foco volta para o primeiro campo.
    private(set) var focus = 0
    /// O que foi digitado na folha de login. Só vive aqui, e só até o clique: um segredo nunca vai num argumento, num log ou num rascunho.
    var typed: [String: String] = [:]

    func open(_ kind: Kind) {
        close()
        turn += 1
        self.kind = kind
    }

    func close() {
        if case .add = kind { search = "" }
        kind = nil
        newDoc = nil
        addDoc = nil
        signIn = nil
        isBusy = false
        typed = [:]
    }

    func show(_ doc: SignInDoc) {
        guard signIn != doc else { return }
        if signIn?.fields != doc.fields { typed = [:] }
        signIn = doc
    }

    /// Os valores para mandar. O segredo sai da memória no mesmo instante, mesmo que o serviço recuse.
    func takeTyped() -> [String: DocValue] {
        guard let fields = signIn?.fields else { return [:] }
        let values = Dictionary(fields.map { ($0.id, DocValue.text(typed[$0.id] ?? "")) }) { $1 }
        for field in fields where field.secret { typed[field.id] = nil }
        return values
    }

    func focusAgain() { focus += 1 }

    /// "Drop the JSON file here": um arquivo solto num campo vira o texto dele.
    func drop(_ file: URL, on field: String) async {
        let most = 1_048_576
        let text = await BlockingIOBridge.run { () -> String? in
            guard let handle = try? FileHandle(forReadingFrom: file) else { return nil }
            defer { try? handle.close() }
            return (try? handle.read(upToCount: most)).flatMap { String(data: $0, encoding: .utf8) }
        }
        guard let text, signIn?.fields.contains(where: { $0.id == field }) == true else { return }
        typed[field] = text
    }
}
