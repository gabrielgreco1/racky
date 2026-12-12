import Foundation
import RackyStore

/// Exportadores de dataset: CSV (RFC 4180, CRLF, guarda de injeção de fórmula), JSON Lines e JSON. As colunas saem na ordem do esquema;
/// só linhas válidas. Texto vindo de página da web é não confiável: célula de texto que começa com `=`, `+`, `-`, `@` ganha `'` no CSV
/// que vai para uma planilha (o CSV do notebook, lido pelo pandas, sai sem a guarda).
public enum DatasetExporter {
    public enum Format: String, Sendable, CaseIterable {
        case csv, jsonl, json
        public var fileExtension: String { self == .jsonl ? "jsonl" : rawValue }
    }

    public static func decode(_ row: DatasetRow) -> [String: JSON] {
        (try? JSON.parse(row.data))?.object ?? [:]
    }

    /// Texto da célula; `nil` (ausente) é vazio. Números e booleanos já foram validados, então não passam pela guarda de fórmula.
    /// `formulaGuard: false` deixa o texto como é: quem lê é um programa (o pandas do notebook), não uma planilha.
    static func cell(_ value: JSON?, type: DatasetColumnType, formulaGuard: Bool = true) -> String {
        guard let value else { return "" }
        switch value {
        case .null: return ""
        case .int, .double, .bool: return value.text
        case .string(let s): return CSVFormat.cell(formulaGuard ? CSVFormat.safe(s) : s)
        default: return CSVFormat.cell(formulaGuard ? CSVFormat.safe(value.text) : value.text)
        }
    }

    static func csvHeader(columns: [DatasetColumn]) -> String { columns.map { CSVFormat.cell($0.name) }.joined(separator: ",") }

    static func csvLine(columns: [DatasetColumn], row: DatasetRow, formulaGuard: Bool) -> String {
        let object = decode(row)
        return columns.map { cell(object[$0.name], type: $0.type, formulaGuard: formulaGuard) }.joined(separator: ",")
    }

    public static func csv(columns: [DatasetColumn], rows: [DatasetRow], formulaGuard: Bool = true) -> Data {
        var lines = [csvHeader(columns: columns)]
        for row in rows where row.valid { lines.append(csvLine(columns: columns, row: row, formulaGuard: formulaGuard)) }
        return Data((lines.joined(separator: "\r\n") + "\r\n").utf8)
    }

    /// Um objeto por linha, chaves na ordem do esquema (o `JSON` do core ordena por nome, então o objeto é montado à mão).
    static func objectText(columns: [DatasetColumn], object: [String: JSON]) -> String {
        "{" + columns.compactMap { column in object[column.name].map { "\(JSON.string(column.name).text):\($0.text)" } }.joined(separator: ",") + "}"
    }

    public static func jsonLines(columns: [DatasetColumn], rows: [DatasetRow]) -> Data {
        var out = ""
        for row in rows where row.valid { out += objectText(columns: columns, object: decode(row)) + "\n" }
        return Data(out.utf8)
    }

    public static func json(columns: [DatasetColumn], rows: [DatasetRow]) -> Data {
        let items = rows.filter(\.valid).map { "  " + objectText(columns: columns, object: decode($0)) }
        return Data(("[" + (items.isEmpty ? "" : "\n" + items.joined(separator: ",\n") + "\n") + "]\n").utf8)
    }

    public static func data(_ format: Format, columns: [DatasetColumn], rows: [DatasetRow]) -> Data {
        switch format {
        case .csv: csv(columns: columns, rows: rows)
        case .jsonl: jsonLines(columns: columns, rows: rows)
        case .json: json(columns: columns, rows: rows)
        }
    }
}

extension DatasetExporter {
    public static func suggestedName(dataset: String, format: Format) -> String { "\(dataset).\(format.fileExtension)" }

    /// Quantas linhas saíram e quantas ficaram de fora por não passarem na validação do dataset.
    public struct Written: Sendable, Equatable {
        public var rows: Int
        public var skipped: Int
        public init(rows: Int, skipped: Int) { self.rows = rows; self.skipped = skipped }
    }

    /// Grava o arquivo com a guarda de fórmula (é o que se abre numa planilha). Devolve quantas linhas saíram.
    @discardableResult
    @concurrent public static func write(store: RackyStore, dataset: Dataset, format: Format, to url: URL) async throws -> Int {
        try await export(store: store, dataset: dataset, format: format, to: url).rows
    }

    /// Lê as linhas do store em páginas e grava cada página no arquivo assim que a lê: nunca há mais que uma página na memória, e
    /// nada disso roda na thread da UI (`@concurrent`; sem ele, o trabalho herdava o MainActor de quem chama). O arquivo é escrito ao
    /// lado do destino e só toma o lugar dele no fim: uma exportação que falha no meio não deixa um arquivo pela metade.
    @concurrent public static func export(
        store: RackyStore, dataset: Dataset, format: Format, to url: URL, formulaGuard: Bool = true,
        pageSize: Int = DatasetEngine.maxRowsPerAppend
    ) async throws -> Written {
        let columns = dataset.columns
        let partial = url.deletingLastPathComponent().appendingPathComponent(".\(url.lastPathComponent).\(UUID().uuidString.prefix(8)).partial")
        guard FileManager.default.createFile(atPath: partial.path, contents: nil) else { throw CocoaError(.fileWriteUnknown) }
        var written = Written(rows: 0, skipped: 0)
        do {
            let handle = try FileHandle(forWritingTo: partial)
            defer { try? handle.close() }
            switch format {
            case .csv: try handle.write(contentsOf: Data((csvHeader(columns: columns) + "\r\n").utf8))
            case .json: try handle.write(contentsOf: Data("[".utf8))
            case .jsonl: break
            }
            // Cada página começa depois da última linha da anterior (pela posição dela), em vez de pular as já escritas: com
            // `OFFSET`, a página N relia as N-1 anteriores, e exportar um dataset grande ficava cada vez mais lento.
            var cursor: DatasetRowCursor?
            while true {
                try Task.checkCancellation()
                let page = try await store.datasetRowPage(datasetID: dataset.id, limit: pageSize, after: cursor, newestFirst: false)
                let chunk = page.rows
                var text = ""
                for row in chunk {
                    guard row.valid else { written.skipped += 1; continue }
                    switch format {
                    case .csv: text += csvLine(columns: columns, row: row, formulaGuard: formulaGuard) + "\r\n"
                    case .jsonl: text += objectText(columns: columns, object: decode(row)) + "\n"
                    case .json: text += (written.rows == 0 ? "\n  " : ",\n  ") + objectText(columns: columns, object: decode(row))
                    }
                    written.rows += 1
                }
                if !text.isEmpty { try handle.write(contentsOf: Data(text.utf8)) }
                guard page.hasMore, let last = page.last else { break }
                cursor = last
            }
            if format == .json { try handle.write(contentsOf: Data((written.rows == 0 ? "]\n" : "\n]\n").utf8)) }
            try handle.synchronize()
        } catch {
            try? FileManager.default.removeItem(at: partial)
            throw error
        }
        // `rename` troca o destino de uma vez (mesma pasta, mesmo volume), exista ele ou não.
        guard rename(partial.path, url.path) == 0 else {
            let code = errno
            try? FileManager.default.removeItem(at: partial)
            throw POSIXError(POSIXErrorCode(rawValue: code) ?? .EIO)
        }
        return written
    }
}
