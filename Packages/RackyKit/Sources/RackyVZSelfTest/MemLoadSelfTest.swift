import Foundation
import RackyCore
import RackyDocker
import RackyVZ

// `--memload`: a carga fixa da comparação de memória entre a VM compartilhada e uma VM por computador (esta última com
// `RACKY_VZ_ONE_VM_PER_COMPUTER=1`). Dois computadores headless numa sessão abrem os mesmos 8 sites na mesma ordem (open + read, como
// as ferramentas `browser_open`/`browser_read`), depois ficam parados `RACKY_MEMLOAD_IDLE_S` (120). Em cada ponto: footprint de cada
// processo de VM no Mac e, de dentro, o `/proc/meminfo` da VM (e os cgroups dos computadores na compartilhada).
// `RACKY_MEMLOAD_DROP=1`: depois do repouso, `drop_caches` no host da VM compartilhada e mais uma medida 20 s depois.

enum MemLoad {
    static let urls = [
        "https://en.wikipedia.org/wiki/Brazil", "https://www.bbc.com/news", "https://github.com/trending", "https://www.youtube.com/",
        "https://en.wikipedia.org/wiki/Linux", "https://www.nytimes.com/", "https://developer.apple.com/documentation/", "https://www.theverge.com/",
    ]
    static let meminfo = "grep -E '^(MemTotal|MemFree|MemAvailable|Cached|AnonPages|Shmem|SwapTotal|SwapFree):' /proc/meminfo | tr -s ' ' | tr '\\n' ' '"
}

func runMemLoad(runtime: VZRuntime, home: URL) async {
    let environment = ProcessInfo.processInfo.environment
    let idle = Int(environment["RACKY_MEMLOAD_IDLE_S"] ?? "") ?? 120
    let session = "ml-\(UUID().uuidString.prefix(6).lowercased())"
    func spec(_ name: String) -> ComputerSpec {
        ComputerSpec(name: name, parent: session, display: .headless, profile: nil, proxy: "direct", proxiesAllowed: [], allowHosts: [], batch: nil,
                     run: RunFolder(root: home.appendingPathComponent("runs/\(session)/\(name)", isDirectory: true)))
    }
    var handles: [ProvisionedHandle] = []
    for name in ["c1", "c2"] {
        do { handles.append(try await runtime.provision(spec(name))) } catch {
            emit("FAIL memload provision \(name): \(error)")
            outcome.fail()
            for handle in handles { await handle.teardown() }
            return
        }
    }
    let pods = await runtime.placement?.pods(for: session) ?? []
    emit("memload mode=\(pods.isEmpty ? "one VM per computer" : "shared VM (\(pods.count))") idle=\(idle)s")

    func snapshot(_ label: String) async {
        var total = 0
        var lines: [String] = []
        for (vm, pid) in await PodsProbe.vmPIDs(home: home).sorted(by: { $0.key < $1.key }) {
            let text = await PodsProbe.footprint(pid: pid)
            if let m = text.firstMatch(of: /footprint ([0-9]+) MB/) { total += Int(m.1) ?? 0 }
            lines.append("\(vm): \(text)")
        }
        emit("== \(label) TOTAL \(total) MB | system free \(await PodsProbe.freePercent() ?? -1)% | \(lines.joined(separator: " ; "))")
        if let pod = pods.first, let text = await pod.diagnostics() {
            emit("   guest: \(text.replacingOccurrences(of: "\n", with: " ; "))")
        } else {
            for (index, handle) in handles.enumerated() {
                let out = try? await handle.backend.execRun(BackendExec(argv: ["bash", "-c", MemLoad.meminfo], cwd: "/"), timeout: .seconds(15))
                emit("   guest c\(index + 1): \(out.map { String(decoding: $0.stdout, as: UTF8.self) } ?? "no answer")")
            }
        }
    }
    @Sendable func visit(_ handle: ProvisionedHandle, _ url: String) async -> String {
        let begin = ContinuousClock.now
        var note = "ok"
        do {
            _ = try await handle.backend.runtime("open", ["url": .string(url), "timeout_s": 45, "wait_s": 4], timeout: 65)
            _ = try await handle.backend.runtime("read", ["what": "text", "max_chars": 200], timeout: 45)
        } catch { note = "FAIL \(error)" }
        return "\(Int((ContinuousClock.now - begin) / .milliseconds(100)) / 10)s \(note)"
    }
    func eachComputer(_ work: @escaping @Sendable (ProvisionedHandle) async -> String) async {
        let results = await withTaskGroup(of: (Int, String).self) { group in
            for (index, handle) in handles.enumerated() { group.addTask { (index, await work(handle)) } }
            var out: [(Int, String)] = []
            for await item in group { out.append(item) }
            return out.sorted { $0.0 < $1.0 }
        }
        emit("   " + results.map { "c\($0.0 + 1) \($0.1)" }.joined(separator: " | "))
    }

    try? await Task.sleep(for: .seconds(5))
    await snapshot("boot")
    await eachComputer { await visit($0, MemLoad.urls[0]) }
    try? await Task.sleep(for: .seconds(3))
    await snapshot("first page")
    await eachComputer { handle in
        var notes: [String] = []
        for url in MemLoad.urls.dropFirst() { notes.append(await visit(handle, url)) }
        return notes.joined(separator: ", ")
    }
    try? await Task.sleep(for: .seconds(3))
    await snapshot("all 8 sites")
    try? await Task.sleep(for: .seconds(idle))
    await snapshot("after \(idle) s idle")
    if environment["RACKY_MEMLOAD_DROP"] == "1", let pod = pods.first {
        _ = await pod.diagnose("sync; echo 3 > /proc/sys/vm/drop_caches; echo 1 > /proc/sys/vm/compact_memory")
        try? await Task.sleep(for: .seconds(20))
        await snapshot("20 s after drop_caches")
    }
    for handle in handles { await handle.teardown() }
}
