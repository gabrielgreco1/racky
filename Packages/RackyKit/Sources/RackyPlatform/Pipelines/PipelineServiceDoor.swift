import Darwin
import Foundation

/// O serviço dos pipelines visto por outro processo da pessoa (`racky pipeline`): o que está em `service.json`, e só enquanto quem o escreveu
/// vive. Um arquivo esquecido aponta para uma porta que hoje pode ser de outro programa, e a chave iria para ele.
///
/// Bloqueante e sem `URLSession`, que sozinha custaria mais do que o comando inteiro.
public struct PipelineServiceDoor: Sendable {
    public enum Failure: Error, Equatable, Sendable {
        /// Ninguém na porta: caiu agora. Nada foi pedido.
        case closed
        /// O sandbox de um agente não deixa chegar à rede deste Mac.
        case blocked
        /// Caiu depois de receber o pedido: pode ter sido feito.
        case lost
    }

    public let port: UInt16
    private let token: String

    /// nil = o serviço não está de pé.
    public static func find(home: URL) -> PipelineServiceDoor? {
        struct About: Decodable { let pid: Int32?, port: Int, agent_token: String? }
        let folder = home.appendingPathComponent("pipelines", isDirectory: true)
        guard isHeld(folder.appendingPathComponent("service.lock").path),
              let data = try? Data(contentsOf: folder.appendingPathComponent("service.json")), let about = try? JSONDecoder().decode(About.self, from: data),
              let pid = about.pid, pid > 0, kill(pid, 0) == 0 || errno == EPERM, let port = UInt16(exactly: about.port), port > 0,
              let token = about.agent_token, !token.isEmpty, token.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || "-_".contains($0)) })
        else { return nil }
        return PipelineServiceDoor(port: port, token: token)
    }

    /// A trava é do processo do serviço: solta sozinha quando ele acaba, seja como for.
    private static func isHeld(_ path: String) -> Bool {
        let fd = open(path, O_RDONLY | O_CLOEXEC)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        if flock(fd, LOCK_SH | LOCK_NB) == 0 {
            flock(fd, LOCK_UN)
            return false
        }
        return errno == EWOULDBLOCK
    }

    /// `POST <path>` com um JSON: o código e o corpo da resposta.
    public func post(_ path: String, _ body: Data, patience: Duration = .seconds(60)) throws(Failure) -> (status: Int, body: Data) {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { throw .blocked }
        defer { close(fd) }
        _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        var on: Int32 = 1, wait = timeval(tv_sec: Int(patience.components.seconds), tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &wait, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &wait, socklen_t(MemoryLayout<timeval>.size))
        var address = sockaddr_in()
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = port.bigEndian
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
        let linked = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
        }
        guard linked == 0 else { throw errno == EPERM || errno == EACCES ? .blocked : .closed }

        let head = "POST \(path) HTTP/1.1\r\nHost: 127.0.0.1:\(port)\r\nAuthorization: Bearer \(token)\r\nContent-Type: application/json\r\n"
            + "Content-Length: \(body.count)\r\nConnection: close\r\n\r\n"
        // Quem recusa responde sem ler tudo: a resposta vale mais do que o resto do envio.
        Self.write(fd, Data(head.utf8) + body)
        var answer = Data(), chunk = [UInt8](repeating: 0, count: 64 << 10)
        while true {
            if let whole = Self.parse(answer) { return whole }
            let count = recv(fd, &chunk, chunk.count, 0)
            if count < 0, errno == EINTR { continue }
            guard count > 0 else { throw .lost }
            answer.append(contentsOf: chunk[0..<count])
        }
    }

    private static func write(_ fd: Int32, _ data: Data) {
        data.withUnsafeBytes { bytes in
            guard let base = bytes.baseAddress else { return }
            var sent = 0
            while sent < bytes.count {
                let count = send(fd, base + sent, bytes.count - sent, 0)
                if count < 0, errno == EINTR { continue }
                guard count > 0 else { return }
                sent += count
            }
        }
    }

    /// A resposta inteira, ou nil se falta chegar.
    static func parse(_ data: Data) -> (status: Int, body: Data)? {
        guard let end = data.range(of: Data("\r\n\r\n".utf8)) else { return nil }
        let lines = String(decoding: data[..<end.lowerBound], as: UTF8.self).components(separatedBy: "\r\n")
        let name = "content-length:"
        let length = lines.first { $0.lowercased().hasPrefix(name) }.flatMap { Int($0.dropFirst(name.count).trimmingCharacters(in: .whitespaces)) }
        let words = lines[0].split(separator: " ")
        guard words.count > 1, let status = Int(words[1]), let length, length >= 0 else { return (0, Data()) }
        let body = data[end.upperBound...]
        return body.count < length ? nil : (status, Data(body.prefix(length)))
    }
}
