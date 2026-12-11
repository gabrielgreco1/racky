import Foundation
import RackyCore
import RackyDocker
import RackyPlatform
import RackyVZ

// `--pods N[,N...]`: VM compartilhada contra VMs reais. Para cada N, N computadores headless de UMA sessão numa VM: memória do processo
// da VM no Mac (`footprint --swapped`, como o spike de 12/2026) parada, com o Chromium em `about:blank` em todos e com a mesma página
// pesada em todos; com N >= 2 as verificações de isolamento do spike (§2.4). Depois duas sessões (duas VMs) e a parada por ociosidade
// com a volta a frio. Recusa começar com menos de 30 % de memória livre no Mac e aborta abaixo de 25 %.

struct PodsAbort: Error, CustomStringConvertible { let description: String }

enum PodsProbe {
    static func freePercent() async -> Int? {
        let text = await toolOutput("/usr/bin/memory_pressure", [])
        guard let match = text.firstMatch(of: /free percentage: ([0-9]+)%/) else { return nil }
        return Int(match.1)
    }

    static func guardMemory(_ minimum: Int = 25) async throws {
        let free = await freePercent() ?? 0
        if free < minimum { throw PodsAbort(description: "system free memory \(free)% < \(minimum)%") }
    }

    /// Pid do processo do Virtualization.framework de cada VM deste autoteste (quem segura o disco dela aberto).
    static func vmPIDs(home: URL) async -> [String: String] {
        var out: [String: String] = [:]
        for (folder, file) in [("vz/pods", "rootfs.ext4"), ("vz/store/containers", "rootfs.ext4")] {
            let base = home.appendingPathComponent(folder)
            for name in (try? FileManager.default.contentsOfDirectory(atPath: base.path)) ?? [] {
                let pids = await toolOutput("/usr/sbin/lsof", ["-t", "--", base.appendingPathComponent(name).appendingPathComponent(file).path])
                if let pid = pids.split(separator: "\n").first { out[name] = String(pid) }
            }
        }
        return out
    }

    static func megabytes(_ value: Substring, _ unit: Substring) -> Int {
        let number = Double(value) ?? 0
        switch unit {
        case "GB": return Int(number * 1024)
        case "KB": return Int(number / 1024)
        case "B": return 0
        default: return Int(number)
        }
    }

    /// `footprint` (o "Memória" do Activity Monitor), a linha TOTAL do `--swapped` (sujo / comprimido-ou-swap) e o RSS, em MB.
    static func footprint(pid: String) async -> String {
        let text = await toolOutput("/usr/bin/footprint", ["--swapped", "-p", pid])
        var parts: [String] = []
        if let m = text.firstMatch(of: /Footprint: ([0-9.]+) (KB|MB|GB)/) { parts.append("footprint \(megabytes(m.1, m.2)) MB") }
        if let line = text.split(separator: "\n").first(where: { $0.hasSuffix("TOTAL") }) {
            let fields = line.matches(of: /([0-9.]+) (B|KB|MB|GB)/).map { megabytes($0.1, $0.2) }
            if fields.count >= 2 { parts.append("dirty \(fields[0]) swapped \(fields[1])") }
        }
        let rss = await toolOutput("/bin/ps", ["-o", "rss=", "-p", pid]).trimmingCharacters(in: .whitespacesAndNewlines)
        if let kb = Int(rss) { parts.append("rss \(kb / 1024)") }
        return parts.joined(separator: " | ")
    }

    /// Rede vista de dentro do computador e da VM (diagnóstico: o spike viu a rede de saída da VM inutilizável por ~60 s após o boot).
    static func network(_ handle: ProvisionedHandle, pod: VZPod?, label: String) async {
        let inside = (try? await handle.backend.execRun(BackendExec(argv: ["bash", "-c",
            "ip -br addr | tr '\\n' ' '; ip route | tr '\\n' ' '; getent ahosts example.com | head -3 | tr '\\n' ' '; "
            + "curl -sS -m 10 -o /dev/null -w 'proxied=%{http_code}' http://example.com/?pods-net=1 2>&1"], cwd: "/"), timeout: .seconds(30)))
            .map { String(decoding: $0.stdout + $0.stderr, as: UTF8.self) } ?? "exec failed"
        emit("   net \(label) computer: \(inside.replacingOccurrences(of: "\n", with: " ; "))")
        if let pod, let text = await pod.diagnose(
            "ip -br addr | tr '\\n' ' '; ip route | tr '\\n' ' '; cat /etc/resolv.conf | tr '\\n' ' '; getent ahostsv4 example.com | head -1; "
            + "curl --noproxy '*' -4 -sS -m 10 -o /dev/null -w 'vm-direct=%{http_code}' https://example.com 2>&1; ss -s | head -2 | tr '\\n' ' '; cat /proc/sys/net/ipv4/ip_local_port_range; conntrack -C 2>/dev/null; dmesg 2>/dev/null | tail -5 | tr '\\n' ' '; iptables -t nat -S POSTROUTING | tr '\\n' ' '; "
            + "iptables -S FORWARD | tr '\\n' ' '; cat /proc/sys/net/ipv4/ip_forward") {
            emit("   net \(label) vm: \(text.replacingOccurrences(of: "\n", with: " ; "))")
        }
    }

    static func snapshot(_ label: String, home: URL, pods: [VZPod]) async throws {
        try await guardMemory()
        let pids = await vmPIDs(home: home)
        var lines: [String] = []
        for (vm, pid) in pids.sorted(by: { $0.key < $1.key }) { lines.append("\(vm) pid \(pid): \(await footprint(pid: pid))") }
        emit("== \(label) | system free \(await freePercent() ?? -1)% | \(lines.isEmpty ? "no-vm-process" : lines.joined(separator: " ; "))")
        for pod in pods {
            if let text = await pod.diagnostics() { emit("   guest \(pod.id): \(text.replacingOccurrences(of: "\n", with: " ; "))") }
        }
    }
}

func runPodsSelfTest(runtime: VZRuntime, home: URL, counts: [Int], parts: Set<String>) async {
    guard let placement = await runtime.placement else {
        emit("FAIL pods: the shared VM is off (RACKY_VZ_ONE_VM_PER_COMPUTER=1?)")
        outcome.fail()
        return
    }
    func spec(_ name: String, session: String, display: ComputerDisplay = .headless) -> ComputerSpec {
        ComputerSpec(name: name, parent: session, display: display, profile: nil, proxy: "direct", proxiesAllowed: [], allowHosts: [], batch: nil,
                     run: RunFolder(root: home.appendingPathComponent("runs/\(session)/\(name)", isDirectory: true)))
    }
    func agent(_ handle: ProvisionedHandle, _ script: String, timeout: Duration = .seconds(60)) async throws -> String {
        let out = try await handle.backend.execRun(BackendExec(argv: ["bash", "-lc", script], cwd: "/work"), timeout: timeout)
        return (String(decoding: out.stdout, as: UTF8.self) + String(decoding: out.stderr, as: UTF8.self)).trimmingCharacters(in: .whitespacesAndNewlines)
    }
    func oneLine(_ text: String) -> String { text.replacingOccurrences(of: "\n", with: " ; ") }

    for n in counts {
        do {
            let free = await PodsProbe.freePercent() ?? 0
            emit("---- N=\(n): system free \(free)%, swap \(await toolOutput("/usr/sbin/sysctl", ["-n", "vm.swapusage"]).trimmingCharacters(in: .whitespacesAndNewlines))")
            if free < 30 { throw PodsAbort(description: "not starting N=\(n): system free memory \(free)% < 30%") }
            let session = "pods-\(n)"
            let started = ContinuousClock.now
            let handles: [(String, ProvisionedHandle)] = try await withThrowingTaskGroup(of: (String, ProvisionedHandle).self) { group in
                for i in 1...n {
                    group.addTask {
                        let name = "c\(i)"
                        let begin = ContinuousClock.now
                        let handle = try await runtime.provision(spec(name, session: session))
                        emit("   \(name) ready after \(Int((ContinuousClock.now - begin) / .milliseconds(1))) ms")
                        return (name, handle)
                    }
                }
                var all: [(String, ProvisionedHandle)] = []
                for try await item in group { all.append(item) }
                return all.sorted { $0.0 < $1.0 }
            }
            emit("ok   pods N=\(n): \(handles.count) computers in \(Int((ContinuousClock.now - started) / .milliseconds(1))) ms")
            let pods = await placement.pods(for: session)
            if let first = handles.first?.1 {
                await PodsProbe.network(first, pod: pods.first, label: "right after start")
                // A rede de saída da VM às vezes não passa TCP por um tempo depois do boot (DNS sim; visto também com uma VM por
                // computador, `measured_ground_truth.md` §6): espera até 150 s para as medidas com página, e registra quanto levou.
                let begin = ContinuousClock.now
                var up = false
                while !up, ContinuousClock.now - begin < .seconds(150) {
                    let out = try? await first.backend.execRun(BackendExec(argv: ["bash", "-c",
                        "curl -s -m 5 -o /dev/null -w '%{http_code}' http://example.com/?pods-wait=1"], cwd: "/"), timeout: .seconds(15))
                    up = out.map { String(decoding: $0.stdout, as: UTF8.self) == "200" } ?? false
                    if !up { try await Task.sleep(for: .seconds(5)) }
                }
                emit("   network \(up ? "up" : "STILL DOWN") after \(Int((ContinuousClock.now - begin) / .seconds(1))) s")
            }
            try expect(pods.count == 1, "expected one VM for the session, got \(pods.count)")
            try await Task.sleep(for: .seconds(20))
            try await PodsProbe.snapshot("N=\(n) M1 booted, 20 s idle, no browser", home: home, pods: pods)

            await withTaskGroup(of: Void.self) { group in
                for (name, handle) in handles {
                    group.addTask {
                        let begin = ContinuousClock.now
                        var result = "ok"
                        do { _ = try await handle.backend.runtime("screenshot", [:], timeout: 90) } catch { result = "FAIL \(error)" }
                        emit("   \(name) screenshot (Chromium start) \(Int((ContinuousClock.now - begin) / .milliseconds(1))) ms \(result)")
                    }
                }
            }
            try await Task.sleep(for: .seconds(15))
            try await PodsProbe.snapshot("N=\(n) M2 Chromium on about:blank in each, 15 s", home: home, pods: pods)

            await withTaskGroup(of: Void.self) { group in
                for (name, handle) in handles {
                    group.addTask {
                        let begin = ContinuousClock.now
                        var note = "ok"
                        do {
                            _ = try await handle.backend.runtime("open", ["url": "https://www.theguardian.com/international"], timeout: 120)
                            for _ in 0..<3 { _ = try? await handle.backend.runtime("press", ["keys": "PageDown"], timeout: 30) }
                        } catch {
                            note = "FAIL \(error)"
                            await PodsProbe.network(handle, pod: pods.first, label: "\(name) after a failed open")
                        }
                        let page = (try? await handle.backend.runtime(
                            "eval", ["js": "document.images.length + ' images, ' + document.getElementsByTagName('*').length + ' nodes'"], timeout: 30))
                        emit("   \(name) open+3 PageDown \(Int((ContinuousClock.now - begin) / .milliseconds(1))) ms \(note) \(page.map { "\($0)" } ?? "")")
                    }
                }
            }
            try await Task.sleep(for: .seconds(30))
            try await PodsProbe.snapshot("N=\(n) M3 heavy page in each, 30 s", home: home, pods: pods)

            if n >= 2, let c1 = handles.first?.1, let c2 = handles.dropFirst().first?.1,
               let c1VM = (c1.backend as? VZPodComputerBackend)?.computer {
                _ = await step("isolation: identity of an agent command (uid, capabilities, no_new_privs, hostname)") {
                    let out = try await agent(c1, "id; hostname; grep -E 'CapEff|CapBnd|NoNewPrivs' /proc/self/status")
                    emit("     \(oneLine(out))")
                    try expect(out.contains("uid=10001(agent)") && out.contains("CapEff:\t0000000000000000") && out.contains("CapBnd:\t0000000000000000")
                               && out.contains("NoNewPrivs:\t1"), out)
                }
                _ = await step("isolation: sees only its own processes") {
                    let own = try await agent(c1, "ps -eo pid,user,comm --no-headers | wc -l; ps -eo user,comm --no-headers | sort | uniq -c | sort -rn | head -5")
                    let others = try await agent(c2, "ps -eo pid --no-headers | wc -l")
                    emit("     c1: \(oneLine(own)) | c2 count: \(others)")
                    let ownChromes = try await agent(c1, "pgrep -c chrome || true")
                    try expect((Int(ownChromes) ?? 0) < 40, "c1 sees \(ownChromes) chrome processes")
                }
                _ = await step("isolation: no direct internet, only through its own proxy (own request log)") {
                    let direct = try await agent(c1, "curl -s --noproxy '*' -m 8 -o /dev/null -w '%{http_code}' https://example.com; echo")
                    // http simples: o proxy registra a URL inteira ao fim da resposta (um túnel HTTPS só entra no log quando fecha).
                    let proxied = try await agent(c1, "curl -s -m 30 -o /dev/null -w '%{http_code}' http://example.com/?pods-iso=1")
                    let where_ = try await agent(c1, "env | grep -i _proxy | tr '\\n' ' '; pwd; ls /work | head -3 | tr '\\n' ' '")
                    emit("     proxy env and cwd: \(oneLine(where_))")
                    try await Task.sleep(for: .seconds(5))
                    let c1Log = (try? String(contentsOf: spec("c1", session: session).run.requestsFile, encoding: .utf8)) ?? ""
                    let c2Log = (try? String(contentsOf: spec("c2", session: session).run.requestsFile, encoding: .utf8)) ?? ""
                    emit("     direct=\(direct) proxied=\(proxied) c1 log has it=\(c1Log.contains("pods-iso=1")) c2 log has it=\(c2Log.contains("pods-iso=1"))")
                    try expect(direct.hasPrefix("000") && proxied == "200" && c1Log.contains("pods-iso=1") && !c2Log.contains("pods-iso=1"), "egress isolation")
                }
                _ = await step("isolation: c1 cannot reach c2's admin API (as agent and as egress)") {
                    let c2Slot = (c2.backend as? VZPodComputerBackend)?.computer.slot ?? 0
                    let target = "http://10.88.\(c2Slot).2:8790/v1/health"
                    let asAgent = try await agent(c1, "curl -s --noproxy '*' -m 5 -o /dev/null -w '%{http_code}' \(target); echo")
                    let asEgress = try await c1VM.run(VZExecRequest(
                        command: ["sh", "-c", "curl -s --noproxy '*' -m 5 -o /dev/null -w '%{http_code}' \(target); echo"], user: "egress"), timeout: .seconds(20))
                    emit("     agent=\(asAgent) egress=\(asEgress.stdoutString.trimmingCharacters(in: .whitespacesAndNewlines))")
                    try expect(asAgent.hasPrefix("000") && asEgress.stdoutString.hasPrefix("000"), "reached c2")
                }
                _ = await step("isolation: own /work, no token, no VM disks or other computers' layers") {
                    let out = try await agent(c1, "ls -A /work | tr '\\n' ' '; echo; cat /run/racky/token 2>&1 | head -1; ls /dev | tr '\\n' ' '; echo; "
                        + "ls /var/lib/racky-pod /image /mnt/racky 2>&1 | tr '\\n' ' '; echo; cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/pids.max | tr '\\n' ' '; uname -r")
                    emit("     \(oneLine(out))")
                    try expect(out.contains("Permission denied") && !out.contains(" vda") && !out.contains("vdb"), out)
                    try expect(out.contains("No such file") && out.contains("1536"), out)
                }
                _ = await step("isolation: an agent cannot take another computer's vsock port") {
                    let script = "import socket\ns=socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)\ntry:\n  s.bind((socket.VMADDR_CID_ANY, 8802)); r='bound'\nexcept OSError as e: r='refused %d' % e.errno\nimport sys; sys.stdout.write(r)"
                    let out = try await agent(c1, "python3 -c \"\(script.replacingOccurrences(of: "\"", with: "\\\""))\"")
                    emit("     \(out)")
                    try expect(out.hasPrefix("refused"), out)
                }
                _ = await step("isolation: a timed-out command is killed inside the computer") {
                    let timed = try await c1.backend.execRun(BackendExec(argv: ["sleep", "4242"], cwd: "/work"), timeout: .milliseconds(800))
                    try await Task.sleep(for: .seconds(1))
                    let left = try await agent(c1, "pgrep -fc '[s]leep 4242' || true")
                    try expect(timed.timedOut && left == "0", "timedOut=\(timed.timedOut) left=\(left)")
                }
                // Parar um computador: os outros seguem, a VM fica.
                if let last = handles.last {
                    await last.1.teardown()
                    try await Task.sleep(for: .seconds(2))
                    try await PodsProbe.snapshot("N=\(n) M4 \(last.0) stopped, 2 s", home: home, pods: pods)
                    _ = await step("the other computers keep working after one stops") {
                        let out = try await agent(c1, "echo still-here")
                        try expect(out == "still-here", out)
                    }
                }
            }
            for (_, handle) in handles { await handle.teardown() }
            try await Task.sleep(for: .seconds(2))
            _ = await step("pods N=\(n): the last computer stopped the VM") {
                let left = await PodsProbe.vmPIDs(home: home)
                try expect(left.isEmpty, "VM processes left: \(left)")
                try expect(await placement.pods(for: session).isEmpty, "pod still listed")
            }
        } catch {
            emit("FAIL pods N=\(n): \(error)")
            outcome.fail()
            return
        }
    }

    // Duas sessões: duas VMs.
    if parts.contains("sessions") { do {
        try await PodsProbe.guardMemory(30)
        let a = try await runtime.provision(spec("a1", session: "pods-sa", display: .http))
        let b = try await runtime.provision(spec("b1", session: "pods-sb", display: .http))
        _ = await step("two sessions get two VMs") {
            let pa = await placement.pods(for: "pods-sa"), pb = await placement.pods(for: "pods-sb")
            try expect(pa.count == 1 && pb.count == 1 && pa[0].id != pb[0].id, "pods \(pa.map(\.id)) \(pb.map(\.id))")
            let registered = await runtime.registry.entries.count
            try expect(registered == 2, "registry \(registered)")
            try expect(await PodsProbe.vmPIDs(home: home).count == 2, "VM processes")
        }
        try await Task.sleep(for: .seconds(10))
        try await PodsProbe.snapshot("two sessions, one http computer each", home: home, pods: await placement.allPods)
        // Mais um computador na VM já ligada da sessão A: sobe sem boot.
        let joinStart = ContinuousClock.now
        let a2 = try await runtime.provision(spec("a2", session: "pods-sa", display: .http))
        let joinMs = Int((ContinuousClock.now - joinStart) / .milliseconds(1))
        _ = await step("a computer joins its session's running VM in about a second (\(joinMs) ms)") {
            try expect(await placement.pods(for: "pods-sa").count == 1, "a second VM for the same session")
            try expect(joinMs < 5000, "took \(joinMs) ms")
        }
        await a2.teardown()
        await a.teardown()
        await b.teardown()
    } catch {
        emit("FAIL pods two sessions: \(error)")
        outcome.fail()
    } }

    // Parada por ociosidade e volta a frio.
    guard parts.contains("idle") else { return }
    do {
        try await PodsProbe.guardMemory(30)
        let handle = try await runtime.provision(spec("idle1", session: "pods-idle"))
        _ = try await handle.backend.runtime("open", ["url": "https://example.com"], timeout: 90)
        emit("   idle test: page open")
        let marks = try await agent(handle, "echo disk > /profile/pods-marker; echo work > /work/pods-marker; echo tmp > /tmp/pods-marker; echo ok")
        try expect(marks.hasSuffix("ok"), marks.debugDescription)
        try await Task.sleep(for: .seconds(10))
        let pods = await placement.pods(for: "pods-idle")
        try await PodsProbe.snapshot("idle test: one computer with a page, before the idle stop", home: home, pods: pods)
        let slept = await placement.sweepIdle(now: .now + .seconds(86_400), after: .seconds(1))
        _ = await step("idle stop: the VM process exits and the disk stays") {
            try expect(slept.count == 1, "slept \(slept)")
            try await Task.sleep(for: .seconds(1))
            try expect(await PodsProbe.vmPIDs(home: home).isEmpty, "VM still running")
            try expect(FileManager.default.fileExists(atPath: runtime.paths.podDirectory(slept[0]).appendingPathComponent("rootfs.ext4").path), "disk gone")
        }
        try await PodsProbe.snapshot("idle test: asleep", home: home, pods: [])
        _ = await step("cold wake on the next command keeps /work and the root layer, loses /tmp") {
            let begin = ContinuousClock.now
            let out = try await agent(handle, "cat /profile/pods-marker /work/pods-marker; cat /tmp/pods-marker 2>&1 | head -1", timeout: .seconds(120))
            emit("     wake + command \(Int((ContinuousClock.now - begin) / .milliseconds(1))) ms: \(oneLine(out))")
            try expect(out.contains("disk") && out.contains("work") && out.contains("No such file"), out)
        }
        try await Task.sleep(for: .seconds(10))
        try await PodsProbe.snapshot("idle test: 10 s after the cold wake (no browser yet)", home: home, pods: pods)
        await handle.teardown()
    } catch {
        emit("FAIL pods idle: \(error)")
        outcome.fail()
    }
}
