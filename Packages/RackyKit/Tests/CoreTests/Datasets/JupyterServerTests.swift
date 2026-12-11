import Foundation
import Testing

@testable import RackyCore

/// O servidor de notebooks quando NÃO sobe: a falha diz o motivo de verdade (sem `uv`, sem rede no primeiro download, porta ocupada,
/// ou a última linha que o processo escreveu), em vez de um "did not start" que valia para tudo. O `uv` aqui é um script falso.
@Suite(.serialized) struct JupyterServerTests {
    private func root() throws -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("racky-jupyter-\(UUID().uuidString.lowercased())", isDirectory: true)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    /// Um "uv" que escreve `stderr` e sai com erro.
    private func fakeUV(in folder: URL, stderr: String) throws -> String {
        let file = folder.appendingPathComponent("fake-uv")
        try "#!/bin/sh\ncat >&2 <<'MESSAGE'\n\(stderr)\nMESSAGE\nexit 2\n".write(to: file, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: file.path)
        return file.path
    }

    @Test func withoutUVTheFailureSaysSo() async throws {
        let root = try root(); defer { try? FileManager.default.removeItem(at: root) }
        let server = JupyterServer(root: root, uv: { nil })
        await #expect(throws: JupyterServer.Failure.uvMissing) { _ = try await server.ensure() }
    }

    @Test func aProcessThatExitsLeavesItsLastLine() async throws {
        let root = try root(); defer { try? FileManager.default.removeItem(at: root) }
        let uv = try fakeUV(in: root, stderr: "Resolved 91 packages\nerror: No virtual environment found for Python 3.14")
        let server = JupyterServer(root: root, uv: { uv }, startTimeout: .seconds(30))
        let started = ContinuousClock.now
        await #expect(throws: JupyterServer.Failure.stopped(detail: "error: No virtual environment found for Python 3.14")) { _ = try await server.ensure() }
        #expect(started.duration(to: .now) < .seconds(15), "it gives up when the process exits, not at the deadline")
    }

    @Test func noNetworkOnTheFirstDownloadIsCalledOffline() async throws {
        let root = try root(); defer { try? FileManager.default.removeItem(at: root) }
        let uv = try fakeUV(in: root, stderr: "error: Failed to fetch: `https://pypi.org/simple/jupyterlab/`\n  Caused by: dns error: failed to lookup address information")
        let server = JupyterServer(root: root, uv: { uv }, startTimeout: .seconds(30))
        await #expect(throws: JupyterServer.Failure.offline(detail: "Caused by: dns error: failed to lookup address information")) { _ = try await server.ensure() }
    }

    @Test func theReasonIsReadFromWhatTheProcessWrote() {
        #expect(JupyterServer.failure(stderr: "[C 10:00 ServerApp] ERROR: the Jupyter server could not be started because port 51234 is not available.", exited: true, minutes: 15) == .portTaken)
        #expect(JupyterServer.failure(stderr: "OSError: [Errno 48] Address already in use", exited: true, minutes: 15) == .portTaken)
        #expect(JupyterServer.failure(stderr: "", exited: true, minutes: 15) == .stopped(detail: ""))
        #expect(JupyterServer.failure(stderr: "Downloading pandas (11.2MiB)\n\n", exited: false, minutes: 15) == .noAnswer(minutes: 15, detail: "Downloading pandas (11.2MiB)"))
        // O token do servidor nunca vai para a frase.
        #expect(JupyterServer.lastLine("    http://127.0.0.1:51234/lab?token=0123456789abcdef0123") == "http://127.0.0.1:51234/lab?token=…")
    }
}

/// O `.ipynb`: só as células geradas rodam, e as saídas delas entram no notebook do usuário sem rodar o que ele escreveu.
struct NotebookScratchTests {
    private let cells = [
        NotebookDatasetCell(variable: "hotels", file: "data/hotels.csv", name: "hotels"),
        NotebookDatasetCell(variable: "stays", file: "data/stays.csv", name: "stays"),
    ]

    @Test func theScratchNotebookHasOnlyTheGeneratedCells() throws {
        let object = try #require(try JSONSerialization.jsonObject(with: NotebookFile.scratch(cells: cells)) as? [String: Any])
        let sources = (object["cells"] as? [[String: Any]] ?? []).compactMap { $0["source"] as? String }
        #expect(sources == [NotebookFile.importSource, NotebookFile.source(cells[0]), NotebookFile.source(cells[1])])
    }

    @Test func outputsOfTheScratchRunLandInTheNewCellsOnly() throws {
        // O rascunho depois do `nbconvert`: cada célula com a saída, numerada pelo kernel do rascunho.
        var object = try #require(try JSONSerialization.jsonObject(with: NotebookFile.scratch(cells: cells)) as? [String: Any])
        var ran = try #require(object["cells"] as? [[String: Any]])
        ran[1]["outputs"] = [["output_type": "stream", "name": "stdout", "text": "2 rows\n"], ["output_type": "execute_result", "execution_count": 2, "data": ["text/plain": "x"], "metadata": [String: Any]()]]
        ran[1]["execution_count"] = 2
        object["cells"] = ran
        let outputs = NotebookFile.outputs(ofScratch: try JSONSerialization.data(withJSONObject: object), cells: cells)
        #expect(Set(outputs.keys) == ["data/hotels.csv"], "a cell without output gets none")

        // O notebook do usuário já tem uma célula dele: ela fica como está (nem saída, nem execução).
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("nb-\(UUID().uuidString).ipynb")
        defer { try? FileManager.default.removeItem(at: url) }
        try NotebookFile.append(cells: [], title: "nb", to: url)
        var mine = try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        mine["cells"] = (mine["cells"] as? [[String: Any]] ?? []) + [NotebookFile.code("open('side-effect.txt', 'w').write('ran')")]
        try JSONSerialization.data(withJSONObject: mine).write(to: url)
        #expect(try NotebookFile.append(cells: cells, title: "nb", to: url, outputs: outputs))
        let saved = try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let all = try #require(saved["cells"] as? [[String: Any]])
        let user = try #require(all.first { ($0["source"] as? String)?.contains("side-effect") == true })
        #expect((user["outputs"] as? [Any])?.isEmpty == true && user["execution_count"] is NSNull)
        let hotels = try #require(all.first { ($0["source"] as? String) == NotebookFile.source(cells[0]) })
        let saidRows = (hotels["outputs"] as? [[String: Any]])?.contains { ($0["text"] as? String) == "2 rows\n" } ?? false
        #expect(saidRows && hotels["execution_count"] is NSNull, "the output is there; the cell is still not run in the user's kernel")
        let result = (hotels["outputs"] as? [[String: Any]])?.first { ($0["output_type"] as? String) == "execute_result" }
        #expect(result?["execution_count"] is NSNull)
    }
}
