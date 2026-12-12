import Foundation
import Testing

@testable import RackyVZ

/// A primeira VM de um processo novo não pode reusar o IP da última VM do processo anterior (o NAT do Mac a deixava sem rede por até
/// 150 s): o cursor continua a alocação de onde a execução anterior parou.
@Suite struct VZAddressCursorTests {
    private func cursorFile() -> URL {
        FileManager.default.temporaryDirectory.appendingPathComponent("racky-vz-cursor-\(UUID().uuidString)/vz/network-next")
    }

    @Test func aNewProcessStartsAfterTheLastAddressThePreviousOneUsed() {
        let file = cursorFile()
        defer { try? FileManager.default.removeItem(at: file.deletingLastPathComponent().deletingLastPathComponent()) }
        let previous = VZAddressCursor(file: file, size: 252)
        // O processo anterior subiu VMs nos índices 0 (.2), 1 (.3) e 2 (.4).
        for index in 0...2 { previous.used(index: index) }
        let next = VZAddressCursor(file: file, size: 252)
        #expect(next.start(random: 0) == 3)
    }

    @Test func theFirstRunEverStartsAtARandomPointNotAlwaysTheFirstAddress() {
        let file = cursorFile()
        let cursor = VZAddressCursor(file: file, size: 252)
        #expect(cursor.start(random: 117) == 117)
        #expect(cursor.start(random: 252 + 5) == 5)
    }

    @Test func afterTheLastAddressItWrapsToTheFirst() {
        let file = cursorFile()
        defer { try? FileManager.default.removeItem(at: file.deletingLastPathComponent().deletingLastPathComponent()) }
        let cursor = VZAddressCursor(file: file, size: 252)
        cursor.used(index: 251)
        #expect(cursor.start(random: 99) == 0)
    }

    @Test func anUnreadableRecordFallsBackToARandomStart() throws {
        let file = cursorFile()
        defer { try? FileManager.default.removeItem(at: file.deletingLastPathComponent().deletingLastPathComponent()) }
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try "garbage".write(to: file, atomically: true, encoding: .utf8)
        #expect(VZAddressCursor(file: file, size: 252).start(random: 40) == 40)
    }
}
