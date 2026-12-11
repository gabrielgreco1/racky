import Foundation
import RackyPlatform
import RackyStore

/// Um dataset que entra no notebook: a variável Python, o CSV (relativo à pasta do notebook) e o nome mostrado.
public struct NotebookDatasetCell: Sendable, Equatable {
    public var variable: String
    public var file: String
    public var name: String
    /// Linhas do dataset que não passaram na validação e ficaram fora do CSV (a célula de título diz quantas).
    public var skipped: Int

    public init(variable: String, file: String, name: String, skipped: Int = 0) {
        self.variable = variable; self.file = file; self.name = name; self.skipped = skipped
    }
}

/// O `.ipynb` (nbformat 4): cria com um título e o import do pandas; cada dataset novo ganha uma célula que lê o CSV e mostra o começo.
public enum NotebookFile {
    /// Saídas de uma célula já rodada (o JSON do nbformat, serializado), pelo CSV que ela lê.
    public typealias Outputs = [String: Data]

    /// Quais das `fresh` ainda não têm célula no arquivo (um dataset já carregado não ganha célula repetida: procura o CSV nas células).
    public static func missing(_ fresh: [NotebookDatasetCell], in url: URL) -> [NotebookDatasetCell] {
        guard let data = try? Data(contentsOf: url), let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return fresh }
        let existing = sources(of: object["cells"] as? [[String: Any]] ?? [])
        return fresh.filter { !existing.contains("\"\($0.file)\"") }
    }

    /// Acrescenta as células dos datasets novos. Devolve `true` se o arquivo mudou (sem nada novo, um arquivo que já existe fica
    /// como está: quem o tem aberto no JupyterLab não vê diferença nenhuma).
    @discardableResult
    public static func append(cells fresh: [NotebookDatasetCell], title: String, to url: URL, outputs: Outputs = [:]) throws -> Bool {
        var notebook: [String: Any]
        var changed = false
        if let data = try? Data(contentsOf: url), let object = try JSONSerialization.jsonObject(with: data) as? [String: Any] {
            notebook = object
        } else {
            changed = true
            notebook = [
                "nbformat": 4, "nbformat_minor": 5,
                "metadata": ["kernelspec": ["name": "python3", "display_name": "Python 3", "language": "python"], "language_info": ["name": "python"]],
                "cells": [
                    markdown("# \(title)\nDatasets your agents collected in Racky, loaded with pandas. Pick more on the left and click **Load**."),
                    code(importSource),
                ],
            ]
        }
        var cells = notebook["cells"] as? [[String: Any]] ?? []
        let existing = sources(of: cells)
        for item in fresh where !existing.contains("\"\(item.file)\"") {
            changed = true
            cells.append(markdown(heading(item)))
            var cell = code(source(item))
            if let data = outputs[item.file], let saved = try? JSONSerialization.jsonObject(with: data) as? [Any] { cell["outputs"] = saved }
            cells.append(cell)
        }
        guard changed else { return false }
        notebook["cells"] = cells
        let data = try JSONSerialization.data(withJSONObject: notebook, options: [.prettyPrinted, .sortedKeys])
        try data.write(to: url, options: .atomic)
        return true
    }

    static let importSource = "import pandas as pd\npd.set_option(\"display.max_columns\", 50)"

    static func source(_ item: NotebookDatasetCell) -> String {
        "\(item.variable) = pd.read_csv(\"\(item.file)\")\nprint(len(\(item.variable)), \"rows\")\n\(item.variable).head(20)"
    }

    /// O título da célula; com linhas inválidas fora do CSV, diz quantas (antes sumiam sem aviso).
    static func heading(_ item: NotebookDatasetCell) -> String {
        guard item.skipped > 0 else { return "## \(item.name)" }
        let rows = item.skipped == 1 ? "1 row" : "\(item.skipped) rows"
        return "## \(item.name)\n\(rows) that failed this dataset's checks \(item.skipped == 1 ? "is" : "are") not in the CSV. See them in Racky, in the dataset's errors filter."
    }

    private static func sources(of cells: [[String: Any]]) -> String {
        cells.map { cell -> String in
            if let text = cell["source"] as? String { return text }
            return (cell["source"] as? [String])?.joined() ?? ""
        }.joined(separator: "\n")
    }

    static func markdown(_ text: String) -> [String: Any] {
        ["cell_type": "markdown", "id": UUID().uuidString.prefix(8).lowercased(), "metadata": [String: Any](), "source": text]
    }

    static func code(_ text: String) -> [String: Any] {
        ["cell_type": "code", "id": UUID().uuidString.prefix(8).lowercased(), "metadata": [String: Any](), "source": text, "outputs": [Any](), "execution_count": NSNull()]
    }

    // MARK: Rodar só as células geradas

    /// Um notebook de rascunho só com o import e as células dos datasets novos (nada do que o usuário escreveu).
    static func scratch(cells: [NotebookDatasetCell]) throws -> Data {
        let notebook: [String: Any] = [
            "nbformat": 4, "nbformat_minor": 5,
            "metadata": ["kernelspec": ["name": "python3", "display_name": "Python 3", "language": "python"], "language_info": ["name": "python"]],
            "cells": [code(importSource)] + cells.map { code(source($0)) },
        ]
        return try JSONSerialization.data(withJSONObject: notebook, options: [.sortedKeys])
    }

    /// As saídas de cada célula do rascunho depois de rodado, pelo CSV que ela lê. O número de execução sai: no notebook do usuário
    /// a célula aparece como ainda não rodada no kernel dele (o que é verdade), já com a contagem e o começo da tabela.
    static func outputs(ofScratch data: Data, cells: [NotebookDatasetCell]) -> Outputs {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any], let ran = object["cells"] as? [[String: Any]] else { return [:] }
        var found: Outputs = [:]
        for item in cells {
            guard let cell = ran.first(where: { ($0["source"] as? String ?? ($0["source"] as? [String])?.joined() ?? "") == source(item) }),
                  let outputs = cell["outputs"] as? [[String: Any]], !outputs.isEmpty else { continue }
            let cleaned = outputs.map { output -> [String: Any] in
                var output = output
                if output["execution_count"] != nil { output["execution_count"] = NSNull() }
                return output
            }
            found[item.file] = try? JSONSerialization.data(withJSONObject: cleaned)
        }
        return found
    }

    /// Roda as células dos datasets novos num rascunho ao lado do notebook (`jupyter nbconvert`, no mesmo ambiente do servidor) e
    /// devolve as saídas. O notebook do usuário não é rodado: as células dele podem demorar, gravar arquivos ou chamar a rede. Uma
    /// falha aqui só deixa as células novas sem saída (elas continuam lá para rodar à mão).
    @concurrent public static func run(cells: [NotebookDatasetCell], in folder: URL, uv: String) async -> Outputs {
        guard !cells.isEmpty, let data = try? scratch(cells: cells) else { return [:] }
        let name = ".racky-load-\(UUID().uuidString.prefix(8).lowercased()).ipynb"
        let file = folder.appendingPathComponent(name)
        guard (try? data.write(to: file, options: .atomic)) != nil else { return [:] }
        defer { try? FileManager.default.removeItem(at: file) }
        let output = try? await ProcessRunner.run(ProcessRequest(
            executable: URL(fileURLWithPath: uv),
            arguments: [
                "tool", "run", "--from", "jupyterlab", "--with", "pandas", "--with", "matplotlib", "jupyter-nbconvert",
                "--to", "notebook", "--execute", "--inplace", "--allow-errors", "--ExecutePreprocessor.timeout=120", name,
            ],
            currentDirectory: folder, timeout: .seconds(300)))
        guard output?.exitCode == 0, let ran = try? Data(contentsOf: file) else {
            LogFacade(.app, category: "notebooks").error("loading the new datasets did not run")
            return [:]
        }
        return outputs(ofScratch: ran, cells: cells)
    }
}

/// Onde os notebooks vivem: cada um é uma pasta em `<root>/<id>` com o `.ipynb` e os CSVs dos datasets em `data/`. Todo o trabalho de
/// arquivo da tela de notebooks passa por aqui (a UI só guarda estado).
public struct NotebookLibrary: Sendable {
    public let root: URL

    public init(root: URL = NotebookLibrary.defaultRoot) { self.root = root }

    public static var defaultRoot: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Racky/notebooks", isDirectory: true)
    }

    /// Nome do notebook a partir do dataset (só `a-z 0-9 _ -`).
    public static func notebookID(for name: String) -> String {
        let cleaned = String(name.lowercased().map { $0.isLetter || $0.isNumber || $0 == "_" || $0 == "-" ? $0 : "_" })
        return cleaned.isEmpty ? "notebook" : cleaned
    }

    /// Variável Python do dataset no notebook.
    public static func variable(for name: String) -> String {
        let cleaned = String(name.lowercased().map { $0.isLetter || $0.isNumber ? $0 : "_" })
        guard let first = cleaned.first, !first.isNumber else { return "df_" + cleaned }
        return cleaned
    }

    public func folder(_ id: String) -> URL { root.appendingPathComponent(id, isDirectory: true) }
    public func file(_ id: String) -> URL { folder(id).appendingPathComponent("\(id).ipynb") }
    public func exists(_ id: String) -> Bool { FileManager.default.fileExists(atPath: folder(id).path) }
    public func hasFile(_ id: String) -> Bool { FileManager.default.fileExists(atPath: file(id).path) }

    /// Nomes dos CSVs já exportados para `data/` (é por eles que uma tab reaberta sabe o que já estava carregado).
    public func exportedFiles(_ id: String) -> Set<String> {
        Set((try? FileManager.default.contentsOfDirectory(atPath: folder(id).appendingPathComponent("data", isDirectory: true).path)) ?? [])
    }

    /// Exporta cada dataset para `data/<nome>.csv`, fora da thread da UI. O CSV sai sem a guarda de fórmula das planilhas: quem lê é
    /// o pandas, e `@handle`, `+55 11…` ou `-12%` têm de chegar como são. Devolve uma célula por dataset que existe.
    @concurrent public func export(store: RackyStore, datasetIDs: [String], into id: String) async throws -> [(datasetID: String, cell: NotebookDatasetCell)] {
        let folder = folder(id)
        try FileManager.default.createDirectory(at: folder.appendingPathComponent("data", isDirectory: true), withIntermediateDirectories: true)
        var cells: [(String, NotebookDatasetCell)] = []
        for datasetID in datasetIDs {
            guard let dataset = try await store.dataset(id: datasetID) else { continue }
            let file = "data/\(Self.notebookID(for: dataset.name)).csv"
            let written = try await DatasetExporter.export(
                store: store, dataset: dataset, format: .csv, to: folder.appendingPathComponent(file), formulaGuard: false)
            cells.append((datasetID, NotebookDatasetCell(variable: Self.variable(for: dataset.name), file: file, name: dataset.name, skipped: written.skipped)))
        }
        return cells
    }

    /// As células de `cells` que o `.ipynb` ainda não tem (lê o arquivo, que pode ser grande, fora da thread da UI).
    @concurrent public func missing(_ cells: [NotebookDatasetCell], in id: String) async -> [NotebookDatasetCell] {
        NotebookFile.missing(cells, in: file(id))
    }

    /// Roda só as células geradas (ver `NotebookFile.run`) e devolve as saídas delas.
    @concurrent public func run(cells: [NotebookDatasetCell], in id: String, uv: String) async -> NotebookFile.Outputs {
        await NotebookFile.run(cells: cells, in: folder(id), uv: uv)
    }

    /// Acrescenta ao `.ipynb` as células dos datasets que ainda não têm uma. Devolve `true` se o arquivo mudou.
    @concurrent public func append(cells: [NotebookDatasetCell], outputs: NotebookFile.Outputs, to id: String) async throws -> Bool {
        try FileManager.default.createDirectory(at: folder(id), withIntermediateDirectories: true)
        return try NotebookFile.append(cells: cells, title: id, to: file(id), outputs: outputs)
    }
}
