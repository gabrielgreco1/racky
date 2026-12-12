import Foundation
import Testing

import RackyCore
import RackyProtocol
import RackyStore
@testable import RackyUI

/// Notebook de datasets: o `.ipynb` nasce com o import do pandas, cada dataset novo ganha uma célula que lê o CSV, e reabrir
/// (o app esqueceu o que já tinha carregado) não repete célula.
struct NotebookFileTests {
    @Test func appendsOneCellPerNewDatasetAndNeverRepeats() throws {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("nb-\(UUID().uuidString).ipynb")
        defer { try? FileManager.default.removeItem(at: url) }
        let hotels = NotebookDatasetCell(variable: "hotels", file: "data/hotels.csv", name: "hotels")
        try NotebookFile.append(cells: [hotels], title: "hotels", to: url)
        try NotebookFile.append(cells: [hotels, NotebookDatasetCell(variable: "stays", file: "data/stays.csv", name: "stays")], title: "hotels", to: url)
        let object = try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let sources = (object["cells"] as? [[String: Any]] ?? []).compactMap { $0["source"] as? String }
        #expect(sources.filter { $0.contains("data/hotels.csv") }.count == 1)
        #expect(sources.filter { $0.contains("data/stays.csv") }.count == 1)
        #expect(sources.contains { $0.hasPrefix("import pandas") })
    }

    @Test func namesAreSafe() {
        #expect(NotebookController.notebookID(for: "Hotels Lisboa!") == "hotels_lisboa_")
        #expect(NotebookController.variable(for: "2024 sales") == "df_2024_sales")
        #expect(NotebookController.variable(for: "hotels-booking") == "hotels_booking")
    }
}

/// A tab de um notebook reabre pelo `data.open` (era recusada como "objeto de conexão removida": notebook não tem conexão).
@MainActor struct NotebookTabReopenTests {
    @Test func aNotebookTabOpensAgainAfterSwitchingToAnotherObject() async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("nb-home-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let env = AppEnvironment(environment: ["RACKY_SKIP_ONBOARDING": "1", "RACKY_HOME": home.path, "RACKY_TEST_HEADLESS": "1", "RACKY_DATA_DEMO": "1"])
        env.dataHub.open(.notebook("lisboa_freguesias"))
        _ = try await env.registry.perform(.dataOpen, .select("dataset:other"))
        #expect(try await env.registry.perform(.dataOpen, .select("notebook:lisboa_freguesias")).message == "notebook:lisboa_freguesias")
        #expect(env.dataHub.active == .notebook("lisboa_freguesias"))
        await #expect(throws: (any Error).self) { try await env.registry.perform(.dataOpen, .select("table:gone:public:t")) }
    }
}

/// O notebook vira pane da sessão: o layout salvo guarda e relê o pane de notebook.
struct NotebookPaneLayoutTests {
    @Test func aNotebookPaneSurvivesTheSavedLayout() throws {
        let layout = PaneLayout.split(axis: .horizontal, ratio: 0.5, first: .leaf(Pane(content: .terminal(UUID()))), second: .leaf(Pane(content: .notebook("lisboa"))))
        let back = try JSONDecoder().decode(PaneLayout.self, from: JSONEncoder().encode(layout))
        #expect(back == layout)
        #expect(back.panes.contains { $0.content == .notebook("lisboa") })
    }
}

/// Arrastar um dataset da coluna Data para o notebook: o texto do arrasto carrega o id, e só ele vira dataset do notebook.
@MainActor struct NotebookDropTests {
    @Test func onlyDatasetDragsAreRecognized() {
        #expect(NotebookDrop.datasetID(NotebookDrop.payload("ds-1")) == "ds-1")
        #expect(NotebookDrop.datasetID("rightPanel.terminal") == nil)
        #expect(NotebookDrop.datasetID(NotebookDrop.prefix) == nil)
    }

    @Test func droppingNeedsAKnownNotebook() async throws {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent("nb-drop-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: home) }
        let env = AppEnvironment(environment: ["RACKY_SKIP_ONBOARDING": "1", "RACKY_HOME": home.path, "RACKY_TEST_HEADLESS": "1", "RACKY_DATA_DEMO": "1"])
        await #expect(throws: (any Error).self) { try await env.registry.perform(.notebookAddDataset, .select("missing|ds-1")) }
        await #expect(throws: (any Error).self) { try await env.registry.perform(.notebookAddDataset, .select("no-bar")) }
    }
}

/// `killStale` só encerra o servidor que o app dono (já morto) anotou; nunca o de outra instância viva nem um pid que não é o vigia.
@Suite(.serialized) struct NotebookStaleServerTests {
    private func watcher() throws -> Process {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/sh")
        // Como o vigia real, leva o filho junto ao receber SIGTERM (sem `sleep` órfão depois do teste).
        process.arguments = ["-c", "trap 'kill $! 2>/dev/null; exit 143' TERM; sleep 600 & wait", "racky-jupyter"]
        try process.run()
        return process
    }

    private func deadPID() throws -> Int32 {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/true")
        try process.run()
        process.waitUntilExit()
        return process.processIdentifier
    }

    private func file() -> URL { FileManager.default.temporaryDirectory.appendingPathComponent("owner-\(UUID().uuidString)") }

    @Test func killsAnOrphanWhoseOwnerIsDead() async throws {
        let shell = try watcher()
        let owner = file()
        defer { shell.terminate(); try? FileManager.default.removeItem(at: owner) }
        JupyterServer.writeOwner(shell.processIdentifier, to: owner, appPID: try deadPID())
        await JupyterServer.killStale(ownerFile: owner, ownPID: getpid())
        // Morreu pelo SIGTERM, não pelo fim do `sleep 600`: o status 143 (o trap do TERM) prova o kill sem medir o relógio (com a
        // suíte em paralelo, "em menos de 10 s" falhava sem bug). O prazo só evita travar o teste se o kill não vier.
        for _ in 0 ..< 3000 where shell.isRunning { try await Task.sleep(for: .milliseconds(20)) }
        #expect(!shell.isRunning)
        if !shell.isRunning { #expect(shell.terminationStatus == 143) }
        #expect(!FileManager.default.fileExists(atPath: owner.path))
    }

    @Test func leavesAServerWhoseOwnerIsAliveAlone() async throws {
        let shell = try watcher()
        let owner = file()
        defer { shell.terminate(); try? FileManager.default.removeItem(at: owner) }
        JupyterServer.writeOwner(shell.processIdentifier, to: owner, appPID: getppid())  // outra instância viva
        await JupyterServer.killStale(ownerFile: owner, ownPID: getpid())
        #expect(shell.isRunning)
        #expect(FileManager.default.fileExists(atPath: owner.path))
    }

    @Test func ignoresAPidThatIsNotTheJupyterWatcher() async throws {
        let other = Process()
        other.executableURL = URL(fileURLWithPath: "/bin/sleep")
        other.arguments = ["20"]
        try other.run()
        let owner = file()
        defer { other.terminate(); try? FileManager.default.removeItem(at: owner) }
        JupyterServer.writeOwner(other.processIdentifier, to: owner, appPID: try deadPID())
        await JupyterServer.killStale(ownerFile: owner, ownPID: getpid())
        #expect(other.isRunning)
    }
}

/// App reiniciado com a tab do notebook aberta: o estado volta da pasta (CSV em `data/`), e soltar um dataset funciona de novo.
@MainActor struct NotebookRestoreTests {
    @Test func aReopenedNotebookTabGetsItsDatasetsBackAndAcceptsDrops() async throws {
        let f = try await DatasetsFixture.make(automation: false); defer { f.remove() }
        let root = f.root.appendingPathComponent("notebooks", isDirectory: true)
        let data = root.appendingPathComponent("hotels/data", isDirectory: true)
        try FileManager.default.createDirectory(at: data, withIntermediateDirectories: true)
        try "name\n".write(to: data.appendingPathComponent("hotels.csv"), atomically: true, encoding: .utf8)
        let notebooks = NotebookController(datasets: f.controller)
        let hotels = try #require(f.controller.summaries.first { $0.dataset.name == "hotels" }).id
        #expect(notebooks.restore("hotels", root: root))
        #expect(notebooks.notebooks["hotels"]?.selected == [hotels] && notebooks.notebooks["hotels"]?.loaded == [hotels])
        #expect(!notebooks.restore("nothing-here", root: root))
    }
}

/// Achado 1: abrir um notebook num Mac sem `uv` mostra o motivo e o que fazer, não "The operation couldn't be completed".
@MainActor struct NotebookStartFailureTests {
    @Test func withoutUVTheNotebookSaysHowToInstallIt() async throws {
        let f = try await DatasetsFixture.make(automation: false); defer { f.remove() }
        let root = f.root.appendingPathComponent("notebooks", isDirectory: true)
        let notebooks = NotebookController(datasets: f.controller, library: NotebookLibrary(root: root), server: JupyterServer(root: root, uv: { nil }))
        let registry = ActionRegistry(flags: SliceFlags(current: .slice4, restricted: false), surface: FakeSurface())  // como o app
        try notebooks.register(in: registry) { _, _ in }
        let hotels = try #require(f.controller.summaries.first { $0.dataset.name == "hotels" }).id
        let id = try #require(try await registry.perform(.datasetNotebook, .select(hotels)).message)
        for _ in 0..<200 where !Self.failed(notebooks.notebooks[id]?.status) { try await Task.sleep(for: .milliseconds(25)) }
        guard case .failed(let message)? = notebooks.notebooks[id]?.status else {
            Issue.record("the notebook should have failed to start: \(String(describing: notebooks.notebooks[id]?.status))")
            return
        }
        #expect(message.contains("uv") && message.contains("brew install uv") && message.contains("astral.sh/uv/install.sh"))
        #expect(!message.contains("ActionError") && !message.contains("couldn"))
        #expect(notebooks.server == .failed(message), "the server status says the same")
        // "Load into notebook" de novo: o mesmo motivo, agora também pelo erro da ação.
        do {
            _ = try await registry.perform(.notebookApply, .select(id))
            Issue.record("loading without uv should fail")
        } catch {
            #expect(error.localizedDescription == message, "an ActionError describes itself with its message")
        }
    }

    private static func failed(_ status: NotebookController.Status?) -> Bool { if case .failed = status { true } else { false } }

    @Test func everyStartFailureHasItsOwnSentence() {
        let stopped = NotebookController.message(for: .stopped(detail: "error: No virtual environment found"))
        #expect(stopped.contains("error: No virtual environment found"))
        #expect(NotebookController.message(for: .offline(detail: "dns error")).contains("offline"))
        #expect(NotebookController.message(for: .portTaken).contains("port"))
        #expect(NotebookController.message(for: .noAnswer(minutes: 15, detail: "Downloading pandas")).contains("Downloading pandas"))
        #expect(ActionError.failed(.datasetNotebook, message: "Install uv").localizedDescription == "Install uv")
        #expect(ActionError.disabled(.datasetNotebook, reason: "Open a dataset first.").localizedDescription == "Open a dataset first.")
    }
}

/// "Load into notebook" de verdade, com o JupyterLab local (precisa do `uv` e do JupyterLab já baixado ou de rede): só as células
/// geradas rodam, a célula do usuário não roda, o JupyterLab continua na tela e o CSV chega sem a guarda de fórmula.
@MainActor @Suite(.serialized, .tags(.integration), .enabled(if: NotebookController.uvPath() != nil)) struct NotebookExecuteTests {
    @Test func loadingRunsOnlyTheGeneratedCells() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("nb-run-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        try FileManager.default.createDirectory(at: folder.appendingPathComponent("data"), withIntermediateDirectories: true)
        try "name\na\nb\n".write(to: folder.appendingPathComponent("data/one.csv"), atomically: true, encoding: .utf8)
        try "name\nx\n".write(to: folder.appendingPathComponent("data/two.csv"), atomically: true, encoding: .utf8)
        let cells = [NotebookDatasetCell(variable: "one", file: "data/one.csv", name: "one"), NotebookDatasetCell(variable: "two", file: "data/two.csv", name: "two")]
        let uv = try #require(NotebookController.uvPath())
        let outputs = await NotebookFile.run(cells: cells, in: folder, uv: uv)
        let text = outputs.values.map { String(decoding: $0, as: UTF8.self) }.joined()
        #expect(outputs.count == 2 && text.contains("2 rows") && text.contains("1 rows"))
        #expect(try FileManager.default.contentsOfDirectory(atPath: folder.path).sorted().filter { !$0.hasPrefix(".ipynb_checkpoints") } == ["data"], "the scratch notebook is gone")
    }

    @Test func aLoadKeepsJupyterOnScreenAndNeverRunsTheUsersCells() async throws {
        let f = try await DatasetsFixture.make(automation: false); defer { f.remove() }
        let library = NotebookLibrary(root: f.root.appendingPathComponent("notebooks", isDirectory: true))
        let server = JupyterServer(root: library.root)
        let notebooks = NotebookController(datasets: f.controller, library: library, server: server)
        let all = f.controller.summaries
        let first = try #require(all.first).id
        let id = try await notebooks.open(datasetID: first)
        guard case .ready(let url)? = notebooks.notebooks[id]?.status else {
            Issue.record("Jupyter should be up: \(String(describing: notebooks.notebooks[id]?.status))")
            await notebooks.stop()
            return
        }
        #expect(url.absoluteString.contains("/doc/tree/\(id)/\(id).ipynb"))
        let opened = try String(contentsOf: library.file(id), encoding: .utf8)
        #expect(opened.contains(" rows"), "the first load shows the data: the generated cell ran")
        let revision = try #require(notebooks.notebooks[id]?.revision)

        // O usuário escreveu uma célula com efeito colateral. Uma carga sem dataset novo não toca no arquivo nem recarrega a página.
        var mine = try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: library.file(id))) as? [String: Any])
        let marker = library.folder(id).appendingPathComponent("side-effect.txt")
        mine["cells"] = (mine["cells"] as? [[String: Any]] ?? []) + [[
            "cell_type": "code", "id": "usercell", "metadata": [String: Any](), "outputs": [Any](), "execution_count": NSNull(),
            "source": "open('side-effect.txt', 'w').write('ran')",
        ]]
        try JSONSerialization.data(withJSONObject: mine).write(to: library.file(id))
        let before = try Data(contentsOf: library.file(id))
        var seen: [NotebookController.Status] = []
        let watch = Task { @MainActor in
            while !Task.isCancelled {
                if let status = notebooks.notebooks[id]?.status, seen.last != status { seen.append(status) }
                try? await Task.sleep(for: .milliseconds(5))
            }
        }
        try await notebooks.apply(id)
        #expect(try Data(contentsOf: library.file(id)) == before && notebooks.notebooks[id]?.revision == revision)

        // Com um dataset novo: a célula dele entra já rodada, a do usuário continua sem rodar e o JupyterLab não sai da tela.
        if let second = all.dropFirst().first?.id {
            try notebooks.toggle(id, dataset: second)
            try await notebooks.apply(id)
            #expect(notebooks.notebooks[id]?.revision == revision + 1 && notebooks.notebooks[id]?.loaded.contains(second) == true)
        }
        watch.cancel()
        #expect(seen.allSatisfy { if case .ready = $0 { true } else { false } }, "the web view was never taken down: \(seen)")
        #expect(!FileManager.default.fileExists(atPath: marker.path), "the user's cell must not run")
        let after = try String(contentsOf: library.file(id), encoding: .utf8)
        #expect(after.contains("side-effect.txt"))
        await notebooks.stop()
    }
}
