import Foundation
import Network
import Testing

@testable import RackyCore

/// Bancos dos agentes no Racky: o cluster que o smoke sobe no computador é achado pelo `postmaster.pid` no `/work` (que está no disco do
/// Mac) e lido por uma porta do Mac que passa pela admin API do computador.
struct ComputerDatabaseTests {
    /// Uma tabela falsa: com chave, pagina pela posição como o conector de verdade; sem chave, só pulando linhas.
    final class Table: PostgresBrowsing, @unchecked Sendable {
        var ids: [Int]
        var keyed = true
        var requests: [String] = []
        init(_ ids: [Int]) { self.ids = ids }

        func check() async throws {}
        func schemas() async throws -> [String] { ["public"] }
        func tables(schema: String) async throws -> [PostgresTable] { [] }
        func catalog() async throws -> [PostgresSchema] { [] }
        func columns(schema: String, table: String) async throws -> [PostgresColumn] { [] }
        func rowCount(schema: String, table: String) async throws -> PostgresRowCount { PostgresRowCount(value: ids.count, exact: true) }
        func query(sql: String, limit: Int) async throws -> PostgresResult { PostgresResult(columns: [], rows: []) }
        func rows(schema: String, table: String, limit: Int, offset: Int, orderBy: [String]) async throws -> PostgresResult {
            try await page(schema: schema, table: table, limit: limit, position: .offset, offset: offset, orderBy: orderBy)
        }
        func page(schema: String, table: String, limit: Int, position: TablePosition, offset: Int, orderBy: [String]) async throws -> PostgresResult {
            let sorted = keyed ? ids.sorted() : ids
            var rest: [Int]
            if keyed, case .after(let cursor) = position {
                requests.append("after \(cursor[0])")
                rest = sorted.filter { $0 > Int(cursor[0]) ?? 0 }
            } else {
                requests.append("offset \(offset)")
                rest = Array(sorted.dropFirst(offset))
            }
            let slice = rest.prefix(limit)
            var result = PostgresResult(columns: ["id", "note"], rows: slice.map { ["\($0)", $0 % 2 == 0 ? "NULL" : "n\($0)"] }, truncated: rest.count > limit)
            if keyed { result.lastKey = slice.last.map { ["\($0)"] } }
            return result
        }
    }

    final class Sink: @unchecked Sendable {
        var ids: [Int] = []
        var fail = false
    }

    private func copy(_ table: Table, into sink: Sink, from progress: ComputerDatabaseWatcher.Progress?) async -> ComputerDatabaseWatcher.Progress? {
        table.requests.removeAll()
        sink.ids.removeAll()
        return await ComputerDatabaseWatcher.copyRows(browser: table, schema: "public", table: "t", count: table.ids.count, from: progress) { rows in
            if sink.fail { throw CocoaError(.fileWriteUnknown) }
            for row in rows {
                if case .string(let id)? = row["id"], let number = Int(id) { sink.ids.append(number) }
            }
        }
    }

    /// A cópia segue a chave da tabela, página por página, e quando a tabela cresce continua da última linha copiada em vez de
    /// recomeçar do zero.
    @Test func copyingATableFollowsItsKeyAndResumesWhereItStopped() async throws {
        let table = Table(Array(1...2_500))
        let sink = Sink()
        let first = try #require(await copy(table, into: sink, from: nil))
        #expect(table.requests == ["offset 0", "after 1000", "after 2000"] && sink.ids == Array(1...2_500))
        #expect(first == ComputerDatabaseWatcher.Progress(count: 2_500, rows: 2_500, cursor: ["2500"]))

        table.ids += Array(2_501...2_800)
        let second = try #require(await copy(table, into: sink, from: first))
        #expect(table.requests == ["after 2500"] && sink.ids == Array(2_501...2_800), "only the new rows are read: \(table.requests)")
        #expect(second == ComputerDatabaseWatcher.Progress(count: 2_800, rows: 2_800, cursor: ["2800"]))
    }

    /// Linhas novas que não vêm depois do cursor (uma chave que não cresce), ou uma tabela que encolheu: lê tudo de novo, pela chave.
    @Test func rowsThatLandBeforeTheCursorMakeAFullCopy() async throws {
        let table = Table(Array(stride(from: 10, through: 12_000, by: 10)))
        let sink = Sink()
        let first = try #require(await copy(table, into: sink, from: nil))
        #expect(first.rows == 1_200 && table.requests.count == 2)
        table.ids += [5, 15, 12_010]
        let second = try #require(await copy(table, into: sink, from: first))
        #expect(table.requests == ["after 12000", "offset 0", "after 9980"], "\(table.requests)")
        #expect(second.rows == 1_203 && Set(sink.ids).isSuperset(of: [5, 15, 12_010]))

        table.ids.removeLast(600)
        let third = try #require(await copy(table, into: sink, from: second))
        #expect(table.requests.first == "offset 0" && third.rows == 603 && third.count == 603)
    }

    /// Sem chave não há cursor: pula linhas, como antes. Uma gravação que falha não conta como copiada. E o teto por tabela vale.
    @Test func aTableWithNoKeyIsCopiedBySkippingAndAFailedWriteIsRetried() async throws {
        let plain = Table(Array(1...1_500))
        plain.keyed = false
        let sink = Sink()
        let first = try #require(await copy(plain, into: sink, from: nil))
        #expect(plain.requests == ["offset 0", "offset 1000"] && first == ComputerDatabaseWatcher.Progress(count: 1_500, rows: 1_500, cursor: nil))
        plain.ids.append(1_501)
        _ = await copy(plain, into: sink, from: first)
        #expect(plain.requests == ["offset 0", "offset 1000"] && sink.ids.count == 1_501)

        sink.fail = true
        #expect(await copy(plain, into: sink, from: first) == nil)

        let huge = Table(Array(1...(ComputerDatabaseWatcher.maxRowsPerTable + 5_000)))
        let capped = try #require(await copy(huge, into: Sink(), from: nil))
        #expect(capped.rows == ComputerDatabaseWatcher.maxRowsPerTable && huge.requests.count == 20)
        // Cresceu, mas o teto já foi atingido: nada mais é lido.
        huge.ids.append(huge.ids.count + 1)
        let again = try #require(await copy(huge, into: Sink(), from: capped))
        #expect(again.rows == ComputerDatabaseWatcher.maxRowsPerTable && again.count == huge.ids.count && huge.requests.isEmpty)
    }

    @Test func findsALiveClusterByItsPostmasterPidAndSkipsNoise() throws {
        let work = FileManager.default.temporaryDirectory.appendingPathComponent("cdb-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: work) }
        let pg = work.appendingPathComponent("run/pg")
        try FileManager.default.createDirectory(at: pg, withIntermediateDirectories: true)
        try "15\n".write(to: pg.appendingPathComponent("PG_VERSION"), atomically: true, encoding: .utf8)
        try "4242\n/work/run/pg\n1761450000\n5432\n\n127.0.0.1\n  5432001  0\nready   \n".write(
            to: pg.appendingPathComponent("postmaster.pid"), atomically: true, encoding: .utf8)
        // Um cluster parado (sem postmaster.pid) e um dentro de node_modules não contam.
        let stopped = work.appendingPathComponent("old/pg")
        try FileManager.default.createDirectory(at: stopped, withIntermediateDirectories: true)
        try "15\n".write(to: stopped.appendingPathComponent("PG_VERSION"), atomically: true, encoding: .utf8)
        let noise = work.appendingPathComponent("node_modules/x/pg")
        try FileManager.default.createDirectory(at: noise, withIntermediateDirectories: true)
        try "15\n".write(to: noise.appendingPathComponent("PG_VERSION"), atomically: true, encoding: .utf8)
        try "1\n/x\n1\n6000\n".write(to: noise.appendingPathComponent("postmaster.pid"), atomically: true, encoding: .utf8)

        #expect(ComputerDatabaseScan.find(in: work) == [ComputerDatabaseScan.Found(path: "run/pg", port: 5432)])
        #expect(ComputerDatabaseScan.port(fromPostmasterPID: "1\n/x\n1\n80\n") == nil, "porta de sistema não")
    }

    @Test func datasetNamesFitTheDatasetRules() {
        #expect(ComputerDatabaseWatcher.datasetName(computer: "chicago", schema: "public", table: "listings") == "chicago-public-listings")
        #expect(ComputerDatabaseWatcher.datasetName(computer: "A.B", schema: "s", table: "Tâble") == "a_b-s-t_ble")
        #expect(ComputerDatabaseWatcher.datasetName(computer: String(repeating: "x", count: 80), schema: "s", table: "t").count == 64)
    }

    @Test func forwardUpgradesThroughTheAdminAndThenCarriesRawBytes() async throws {
        let admin = try FakeAdmin()
        let adminPort = try await admin.start()
        defer { admin.stop() }
        let forward = try ComputerPortForward(target: { AdminTunnelTarget(adminPort: adminPort, request: Data("GET /v1/tcp?port=5432 HTTP/1.1\r\nAuthorization: Bearer t\r\n\r\n".utf8)) })
        let local = try await forward.start()
        defer { forward.stop() }

        let reply = try await roundTrip(port: local, send: Data("hello".utf8))
        #expect(reply == Data("svc:hello".utf8))
        #expect(admin.lastHead().contains("GET /v1/tcp?port=5432"))
    }

    /// Um computador que já fechou: quem ligou recebe o fim, não uma espera sem fim.
    @Test(.timeLimit(.minutes(4))) func aComputerThatIsGoneEndsTheConnection() async throws {
        let admin = try FakeAdmin(), port = try await admin.start()
        admin.stop()
        try await Task.sleep(for: .milliseconds(200))
        let forward = try ComputerPortForward(target: { AdminTunnelTarget(adminPort: port, request: Data("GET".utf8)) })
        defer { forward.stop() }
        #expect(try await roundTrip(port: await forward.start(), send: Data("hello".utf8)).isEmpty)
    }

    private func roundTrip(port: Int, send: Data) async throws -> Data {
        let connection = NWConnection(host: "127.0.0.1", port: NWEndpoint.Port(rawValue: UInt16(port))!, using: .tcp)
        connection.stateUpdateHandler = { [weak connection] state in if case .waiting = state { connection?.restart() } }
        connection.start(queue: .global())
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in connection.send(content: send, completion: .contentProcessed { _ in c.resume() }) }
        let data: Data? = await withCheckedContinuation { c in
            connection.receive(minimumIncompleteLength: 9, maximumLength: 1024) { data, _, _, _ in c.resume(returning: data) }
        }
        connection.cancel()
        return data ?? Data()
    }
}

/// Admin API falsa: responde 101 ao upgrade e devolve `svc:` + o que receber, como um serviço do outro lado do túnel.
final class FakeAdmin: @unchecked Sendable {  // SAFETY: `head` só é tocado sob o lock.
    private let listener: NWListener
    private let lock = NSLock()
    private var head = ""

    init() throws {
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = NWEndpoint.hostPort(host: "127.0.0.1", port: .any)
        listener = try NWListener(using: parameters)
    }

    func lastHead() -> String { lock.withLock { head } }

    func start() async throws -> Int {
        let record: @Sendable (Data?) -> Void = { [self] data in lock.withLock { head = String(decoding: data ?? Data(), as: UTF8.self) } }
        listener.newConnectionHandler = { connection in
            connection.start(queue: .global())
            connection.receive(minimumIncompleteLength: 1, maximumLength: 4096) { data, _, _, _ in
                record(data)
                connection.send(content: Data("HTTP/1.1 101 Switching Protocols\r\nUpgrade: racky-tcp\r\n\r\n".utf8), completion: .contentProcessed { _ in
                    connection.receive(minimumIncompleteLength: 1, maximumLength: 4096) { body, _, _, _ in
                        connection.send(content: Data("svc:".utf8) + (body ?? Data()), completion: .contentProcessed { _ in })
                    }
                })
            }
        }
        return try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Int, any Error>) in
            let once = OnceFlag()
            listener.stateUpdateHandler = { [listener] state in
                switch state {
                case .ready: once.run { continuation.resume(returning: Int(listener.port!.rawValue)) }
                case .failed(let error): once.run { continuation.resume(throwing: error) }
                default: break
                }
            }
            listener.start(queue: .global())
        }
    }

    func stop() { listener.cancel() }
}
