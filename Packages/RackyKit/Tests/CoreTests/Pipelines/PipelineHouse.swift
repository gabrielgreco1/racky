import RackyPlatform
import RackyStore
import Foundation
import Synchronization
import Testing

@testable import RackyCore

/// Uma casa de mentira com um serviço para o `PipelineServer` ligar: `$RACKY_HOME` temporário, cofre na memória, janela que só anota.
/// Caminho curto: o socket do app mora aqui.
final class PipelineHouse: Sendable {
    let root: URL
    let source: URL
    let keychain = InMemoryMasterKeyBackend()

    init() throws {
        root = URL(fileURLWithPath: "/tmp/rk-server-\(UUID().uuidString.prefix(8).lowercased())", isDirectory: true).resolvingSymlinksInPath()
        source = root.appendingPathComponent("app/pipelines", isDirectory: true)
        try FileManager.default.createDirectory(at: source, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
    }

    var home: URL { root.appendingPathComponent("home", isDirectory: true) }

    func remove() { try? FileManager.default.removeItem(at: root) }

    func write(_ text: String, to path: String) throws {
        let file = home.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: file)
    }

    func setup(environment extra: [String: String] = [:]) throws -> PipelineServer.Setup {
        let python = URL(fileURLWithPath: try #require(ExampleService.python)), environment = environment.merging(extra) { $1 }
        var setup = PipelineServer.Setup(home: home, source: source, version: "0.4.0") { environment }
        setup.python = { _ in python }
        setup.delays = Array(repeating: .milliseconds(5), count: 4)
        return setup
    }

    var environment: [String: String] {
        ["HOME": root.path, "USER": "ana", "LANG": "en_US.UTF-8", "TMPDIR": root.path, "PATH": "/usr/bin:/bin", "RACKY_CONTROL_DEV": "1", "RACKY_CONTROL_PROGRAMS": root.path + "/programs"]
    }

    func vault() async throws -> SecretVault {
        SecretVault(store: try await RackyStore.open(paths: StorePaths(root: root.appendingPathComponent("store"))), keyring: VaultKeyring(backend: keychain))
    }

    // MARK: O serviço de mentira

    /// O que cada partida faz, uma por linha: `serve`, `serve <segundos>` e cai, `refuse <frase>`, `die <última linha>`, `mute`. Depois da
    /// última, `serve`.
    func plays(_ starts: [String]) throws {
        try Data(starts.joined(separator: "\n").utf8).write(to: root.appendingPathComponent("plays"))
        try Data(Self.double.utf8).write(to: source.appendingPathComponent("start.py"))
    }

    /// A chave de cada partida, na ordem.
    var keys: [String] {
        ((try? String(contentsOf: root.appendingPathComponent("keys"), encoding: .utf8)) ?? "").split(separator: "\n").map(String.init)
    }

    private static let double = #"""
        import json, os, socket, sys, threading, time
        root = os.environ["HOME"]
        hello = json.loads(sys.stdin.readline())
        with open(f"{root}/keys", "a") as file:
            file.write(hello["app_key"] + "\n")
        turn = len(open(f"{root}/keys").read().split())
        plays = open(f"{root}/plays").read().split("\n")
        what, _, more = (plays[turn - 1] if turn <= len(plays) else "serve").partition(" ")
        if what == "die":
            sys.exit(more)
        if what == "refuse":
            print(json.dumps({"ready": False, "error": more}), flush=True)
            sys.exit(1)
        if what == "mute":
            sys.stdin.read()
            sys.exit()
        door = socket.create_server(("127.0.0.1", 0))
        def one(line):
            asked = b""
            while b"\r\n\r\n" not in asked:
                asked += line.recv(65536)
            if hello["app_key"].encode() not in asked:
                line.sendall(b"HTTP/1.1 401 X\r\ncontent-length: 45\r\n\r\n" + b'{"error": {"text": "Open this from Racky."}}  ')
            elif asked.startswith(b"GET /api/bridge "):
                line.sendall(b"HTTP/1.1 200 X\r\ncontent-type: application/x-ndjson\r\n\r\n" + b'{"ping": 1}\n')
                while True:
                    time.sleep(5)
                    line.sendall(b'{"ping": 1}\n')
            else:
                line.sendall(b"HTTP/1.1 200 X\r\ncontent-length: 11\r\nconnection: close\r\n\r\n" + b'{"ok":true}')
            line.close()
        def serve():
            while True:
                threading.Thread(target=one, args=(door.accept()[0],), daemon=True).start()
        threading.Thread(target=serve, daemon=True).start()
        if more:
            threading.Timer(float(more), lambda: (sys.stderr.write("MemoryError: too much\n"), sys.stderr.flush(), os._exit(3))).start()
        print(json.dumps({"ready": True, "port": door.getsockname()[1]}), flush=True)
        sys.stdin.read()
        os._exit(0)
        """#
}

/// A janela que só anota.
@MainActor
final class NotedMac: PipelineMacHost {
    var pages: [URL] = [], files: [String] = [], terminals: [[String]] = [], notices: [String] = [], asked: [String] = []
    var closed = 0
    /// O que a pessoa responde; nil = ela não está aqui.
    var answer: Bool? = true

    nonisolated init() {}

    func openPage(_ url: URL) { pages.append(url) }
    func openFile(_ file: URL, line: Int?) { files.append("\(file.path):\(line ?? 0)") }
    func openTerminal(title: String, argv: [String]) { terminals.append([title] + argv) }
    func notify(title: String, text: String, open: PipelineTopic?) { notices.append("\(title) | \(text) | \(open?.text ?? "")") }
    func confirm(title: String, lines: [String]) async throws -> Bool {
        asked.append(([title] + lines).joined(separator: " | "))
        while answer == nil {
            do { try await Task.sleep(for: .milliseconds(5)) } catch { closed += 1; throw error }
        }
        return answer == true
    }
    func set(answer: Bool?) { self.answer = answer }
    /// O que a janela de entrar devolve; nil = a pessoa a fechou.
    var signed: (cookies: [BridgeCookie], agent: String, at: String)?
    func signIn(title: String, address: URL, hosts: [String]) async throws -> (cookies: [BridgeCookie], agent: String, at: String)? {
        guard try await confirm(title: title, lines: [address.absoluteString] + hosts) else { return nil }
        return signed
    }
    func set(signed: (cookies: [BridgeCookie], agent: String, at: String)?) { self.signed = signed }
}
