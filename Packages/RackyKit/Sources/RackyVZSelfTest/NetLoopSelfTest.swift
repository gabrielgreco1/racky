import Foundation
import RackyCore
import RackyDocker
import RackyVZ

// `--netloop N`: N boots seguidos de uma VM crua (1 GiB, 1 vCPU), e logo depois de cada boot quanto tempo até a primeira conexão TCP de
// saída dar certo (o spike e a VM compartilhada viram a VM sem TCP de saída por 60 a 150 s depois de alguns boots; DNS funcionava).
// Dentro da VM, a cada ~0,3 s: TCP para 1.1.1.1:443, uma consulta DNS por UDP a 8.8.8.8 (passa pelo NAT do Mac) e ao gateway (não passa),
// TCP ao gateway (porta fechada: um RST prova o caminho até o Mac) e, em paralelo, UM connect longo para 1.0.0.1:443 (mostra as
// retransmissões do SYN). Do Mac: a tabela ARP da vmnet, a bridge e um connect do Mac até a VM.

enum NetLoopProbe {
    static let guestScript = #"""
import socket, time, threading, struct, random, sys
T0 = time.time()
GW = sys.argv[2]
def now(): return time.time() - T0
first = {}
seq = {}
def mark(k, v):
    q = seq.setdefault(k, [])
    if q and q[-1][0] == v:
        q[-1][2] = now(); q[-1][3] += 1
    else:
        q.append([v, now(), now(), 1])
    if v in ("ok", "e111") and k not in first: first[k] = now()
def tcp(host, port, to):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM); s.settimeout(to)
    try:
        s.connect((host, port)); return "ok"
    except socket.timeout: return "to"
    except OSError as e: return "e%d" % e.errno
    finally: s.close()
def dns(server, to):
    q = struct.pack(">HHHHHH", random.randint(0, 65535), 0x0100, 1, 0, 0, 0) + b"\x07example\x03com\x00" + struct.pack(">HH", 1, 1)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(to)
    try:
        s.sendto(q, (server, 53)); s.recvfrom(512); return "ok"
    except socket.timeout: return "to"
    except OSError as e: return "e%d" % e.errno
    finally: s.close()
def listen():
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("0.0.0.0", 7777)); srv.listen(16)
    while True:
        c, _ = srv.accept(); c.close()
threading.Thread(target=listen, daemon=True).start()
longr = {}
def long_connect():
    t = time.time(); r = tcp("1.0.0.1", 443, 200); longr["r"] = "%s after %.2fs" % (r, time.time() - t)
threading.Thread(target=long_connect, daemon=True).start()
deadline = float(sys.argv[1])
while now() < deadline:
    mark("tcp", tcp("1.1.1.1", 443, 1.0))
    mark("udpnat", dns("8.8.8.8", 1.0))
    mark("dnsgw", dns(GW, 1.0))
    mark("tcpgw", tcp(GW, 9, 1.0))
    if "tcp" in first and now() > 4 and sys.argv[3] != "full": break
    time.sleep(0.3)
for _ in range(30):
    if "r" in longr: break
    time.sleep(0.1)
out = sys.stdout.write
out("first " + " ".join("%s=%.2f" % (k, first[k]) for k in ("tcp", "udpnat", "dnsgw", "tcpgw") if k in first) + "\n")
out("long " + longr.get("r", "pending") + "\n")
for k in ("tcp", "udpnat", "dnsgw", "tcpgw"):
    out("seq %s " % k + " ".join("%s@%.1f-%.1f(x%d)" % (v, a, b, n) for v, a, b, n in seq.get(k, [])) + "\n")
"""#

    static func host(_ ip: String?) async -> String {
        let arp = await toolOutput("/usr/sbin/arp", ["-an"]).split(separator: "\n").filter { $0.contains("(192.168.6") }.joined(separator: "; ")
        let bridges = await toolOutput("/sbin/ifconfig", ["-a"]).split(separator: "\n")
            .filter { $0.hasPrefix("bridge") || $0.hasPrefix("vmenet") || $0.contains("inet 192.168.") || $0.contains("member: vmenet") }
            .map { $0.trimmingCharacters(in: .whitespaces) }.joined(separator: " | ")
        return "arp[\(arp)] if[\(bridges)]"
    }
}

/// Uma medida: o script do guest por `run` (bash como root na VM) e, em paralelo, o que o Mac vê. Devolve a primeira conexão TCP (s) ou -1.
func measureNetwork(label: String, ip: String, deadline: Int, full: Bool = false, run: @escaping @Sendable (String, Duration) async -> String?) async -> Double {
    let gateway = ip.split(separator: ".").prefix(3).joined(separator: ".") + ".1"
    let probeStart = ContinuousClock.now
    let script = "python3 - \(deadline) \(gateway) \(full ? "full" : "short") <<'PY'\n\(NetLoopProbe.guestScript)\nPY"
    async let guest = run(script, .seconds(deadline + 60))
    // Do Mac, enquanto a VM tenta: ARP/bridge logo no começo, e quando o Mac alcança a VM (porta 7777 que o script abre).
    try? await Task.sleep(for: .milliseconds(700))
    let hostEarly = await NetLoopProbe.host(ip)
    var hostReach = "never"
    for _ in 0..<20 {
        let check = await toolOutput("/bin/sh", ["-c", "/usr/bin/nc -z -G 1 \(ip) 7777 && echo up"])
        if check.contains("up") { hostReach = "\(Int((ContinuousClock.now - probeStart) / .milliseconds(1))) ms"; break }
        try? await Task.sleep(for: .milliseconds(500))
    }
    let result = await guest ?? "probe failed"
    let probeMs = Int((ContinuousClock.now - probeStart) / .milliseconds(1))
    let hostLate = await NetLoopProbe.host(ip)
    let guestNet = await run("cat /sys/class/net/eth0/address; ip neigh | tr '\\n' ' '; echo; grep '^Tcp:' /proc/net/snmp | tr -s ' ' | cut -d' ' -f6-13 | tr '\\n' ' '; "
        + "ip -s link show eth0 | sed -n '4p;6p' | tr -s ' ' | tr '\\n' ' '; echo; iptables-save 2>/dev/null | grep -c . ; sysctl -n net.ipv4.ip_forward", .seconds(15)) ?? ""
    emit("netloop \(label) ip=\(ip) probe=\(probeMs)ms host->vm=\(hostReach)")
    for line in result.split(separator: "\n") { emit("   \(line)") }
    emit("   guest: \(guestNet.replacingOccurrences(of: "\n", with: " | "))")
    emit("   host early: \(hostEarly)")
    emit("   host late: \(hostLate)")
    if let match = result.firstMatch(of: /first[^\n]*tcp=([0-9.]+)/), let value = Double(match.1) { return value }
    return -1
}

func summarize(_ firsts: [Double]) {
    let good = firsts.filter { $0 >= 0 }
    let slow = firsts.filter { $0 < 0 || $0 > 2 }
    emit("NETLOOP boots=\(firsts.count) first-tcp-s=\(firsts.map { String(format: "%.2f", $0) }.joined(separator: ",")) max=\(String(format: "%.2f", good.max() ?? -1)) slow-or-failed=\(slow.count)")
}

/// `--netloop N,prazo`: VMs cruas (1 GiB, 1 vCPU), uma por vez.
func runNetLoop(runtime: VZRuntime, home: URL, count: Int, deadline: Int, full: Bool = false) async {
    guard let context = try? await runtime.readyContext() else {
        emit("FAIL netloop: runtime not ready")
        outcome.fail()
        return
    }
    var firsts: [Double] = []
    for index in 1...count {
        let free = await PodsProbe.freePercent() ?? 0
        if free < 35 { emit("netloop: stop, system free \(free)% < 35%"); break }
        let plan: VZVMPlan
        do {
            var spec = ContainerSpec(name: "racky-netloop", image: "racky-computer")
            spec.hostname = "computer"
            spec.workingDirectory = "/"
            spec.environment = ["HOME=/root"]
            spec.resources = ContainerResources(memoryBytes: 1 << 30, cpus: 1)
            var made = try VZVMPlan(spec: spec, vmID: "nl-\(String(UUID().uuidString.prefix(6)).lowercased())")
            // Sem o supervisor (ele precisa dos segredos): a VM só fica de pé para os execs.
            made.processArguments = ["sleep", "infinity"]
            plan = made
        } catch {
            emit("FAIL netloop plan: \(error)")
            outcome.fail()
            return
        }
        let bootStart = ContinuousClock.now
        let vm: any RunningVM
        do { vm = try await context.backend.boot(plan, image: context.image) } catch {
            emit("FAIL netloop boot \(index): \(error)")
            outcome.fail()
            return
        }
        let bootMs = Int((ContinuousClock.now - bootStart) / .milliseconds(1))
        let first = await measureNetwork(label: "raw boot \(index) vm=\(plan.vmID) boot=\(bootMs)ms", ip: vm.ipAddress ?? "?", deadline: deadline, full: full) { script, timeout in
            guard let out = try? await vm.run(VZExecRequest(command: ["/bin/bash", "-c", script], user: "root"), timeout: timeout) else { return nil }
            return out.stdoutString + out.stderrString
        }
        firsts.append(first)
        // `RACKY_NETLOOP_HOLD=1`: a VM para com conexões de saída abertas (como um navegador no meio de uma página).
        if ProcessInfo.processInfo.environment["RACKY_NETLOOP_HOLD"] == "1" {
            let hold = "nohup python3 -c 'import socket,time\nh=[]\nfor a in (\"1.1.1.1\",\"1.0.0.1\",\"8.8.8.8\",\"8.8.4.4\",\"9.9.9.9\"):\n  try: h.append(socket.create_connection((a,443),5))\n  except OSError: pass\ntime.sleep(9999)' >/dev/null 2>&1 &"
            _ = try? await vm.run(VZExecRequest(command: ["/bin/bash", "-c", hold], user: "root"), timeout: .seconds(10))
            try? await Task.sleep(for: .seconds(2))
        }
        await vm.stop()
        try? await Task.sleep(for: .seconds(2))
    }
    summarize(firsts)
}

/// `--netloop N,prazo,pod`: o caminho do app. Um computador http numa VM compartilhada (setup do pod, swap, iptables), a medida no
/// host da VM; depois a parada por ociosidade e a volta a frio (outro boot da MESMA VM) e a medida de novo; depois o fim da VM.
func runNetLoopPods(runtime: VZRuntime, home: URL, count: Int, deadline: Int) async {
    guard let placement = await runtime.placement else {
        emit("FAIL netloop pod: the shared VM is off")
        outcome.fail()
        return
    }
    var firsts: [Double] = []
    for index in 1...count {
        let free = await PodsProbe.freePercent() ?? 0
        if free < 35 { emit("netloop: stop, system free \(free)% < 35%"); break }
        let session = "nl-\(index)"
        let spec = ComputerSpec(name: "c1", parent: session, display: .http, profile: nil, proxy: "direct", proxiesAllowed: [], allowHosts: [], batch: nil,
                                run: RunFolder(root: home.appendingPathComponent("runs/\(session)/c1", isDirectory: true)))
        let begin = ContinuousClock.now
        let handle: ProvisionedHandle
        do { handle = try await runtime.provision(spec) } catch {
            emit("FAIL netloop pod provision \(index): \(error)")
            outcome.fail()
            return
        }
        let readyMs = Int((ContinuousClock.now - begin) / .milliseconds(1))
        guard let pod = await placement.pods(for: session).first else { emit("FAIL no pod"); outcome.fail(); return }
        func vmIP() async -> String {
            let out = await pod.diagnose("ip -4 -o addr show eth0 | awk '{print $4}' | cut -d/ -f1") ?? ""
            return out.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let run: @Sendable (String, Duration) async -> String? = { script, timeout in await pod.diagnose(script, timeout: timeout) }
        firsts.append(await measureNetwork(label: "pod boot \(index) ready=\(readyMs)ms", ip: await vmIP(), deadline: deadline, run: run))
        // `RACKY_NETLOOP_DISK=1`: o disco da VM no Mac (alocado, `du`) quando um computador grava 500 MB e depois sai enquanto outro
        // computador mantém a VM: a camada gravável dele é apagada, e o espaço só volta ao Mac se o apagado for descartado (trim).
        let disk = ProcessInfo.processInfo.environment["RACKY_NETLOOP_DISK"] == "1"
        let rootfs = runtime.paths.podDirectory(pod.id).appendingPathComponent("rootfs.ext4").path
        func allocated() async -> String { await toolOutput("/usr/bin/du", ["-h", rootfs]).split(separator: "\t").first.map(String.init) ?? "?" }
        var active = handle
        if disk {
            emit("   disk at boot: \(await allocated())")
            let second = ComputerSpec(name: "c2", parent: session, display: .http, profile: nil, proxy: "direct", proxiesAllowed: [], allowHosts: [],
                                      batch: nil, run: RunFolder(root: home.appendingPathComponent("runs/\(session)/c2", isDirectory: true)))
            guard let other = try? await runtime.provision(second) else { emit("FAIL netloop disk: second computer"); outcome.fail(); return }
            let script = "head -c 524288000 /dev/urandom > /var/tmp/big.bin; sync; ls -la /var/tmp/big.bin"
            let wrote = try? await handle.backend.execRun(BackendExec(argv: ["bash", "-c", script], cwd: "/work"), timeout: .seconds(120))
            emit("   write: \(wrote.map { String(decoding: $0.stdout + $0.stderr, as: UTF8.self) } ?? "failed")")
            _ = await pod.diagnose("sync", timeout: .seconds(30))
            emit("   disk after c1 wrote 500 MB in its root: \(await allocated())")
            await handle.teardown()
            _ = await pod.diagnose("sync", timeout: .seconds(30))
            emit("   disk after c1 was removed (c2 keeps the VM): \(await allocated())")
            active = other
        }
        let slept = await placement.sweepIdle(now: .now + .seconds(86_400), after: .seconds(1))
        try? await Task.sleep(for: .seconds(2))
        let wakeBegin = ContinuousClock.now
        let woke = (try? await active.backend.execRun(BackendExec(argv: ["true"], cwd: "/work"), timeout: .seconds(120)))?.exitCode == 0
        let wakeMs = Int((ContinuousClock.now - wakeBegin) / .milliseconds(1))
        firsts.append(await measureNetwork(label: "pod wake \(index) slept=\(slept.count) woke=\(woke) wake=\(wakeMs)ms", ip: await vmIP(), deadline: deadline, run: run))
        if disk { emit("   disk after the idle stop and cold wake: \(await allocated())") }
        await active.teardown()
        try? await Task.sleep(for: .seconds(2))
        if disk { emit("   pod folder after the last computer stopped: \(FileManager.default.fileExists(atPath: rootfs) ? "STILL THERE" : "removed")") }
    }
    summarize(firsts)
}
