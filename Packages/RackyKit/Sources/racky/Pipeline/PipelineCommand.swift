import RackyPlatform
import RackyProtocol
import ArgumentParser
import Foundation

/// `racky pipeline ...`: um cano fino até o serviço local dos pipelines, que lê os argumentos, faz e escreve a resposta
/// (`docs/pipelines/spec/06-servico.md`). Aqui só se acha o serviço e se pede ao app que o ligue.
struct PipelineCommand: AsyncParsableCommand {
    static let configuration = CommandConfiguration(
        commandName: "pipeline", abstract: "Build, test and run pipelines (racky pipeline --help).", helpNames: [])

    @Argument(parsing: .captureForPassthrough) var arguments: [String] = []

    func run() async throws {
        let answer = await PipelinePipe(environment: ProcessInfo.processInfo.environment).run(arguments)
        FileHandle.standardOutput.write(Data(answer.out.utf8))
        FileHandle.standardError.write(Data(answer.err.utf8))
        throw ExitCode(answer.code)
    }
}

struct PipelinePipe {
    struct Answer: Decodable {
        var out: String
        var err: String
        var code: Int32
        static func problem(_ text: String, code: Int32 = 1) -> Answer { Answer(out: "", err: text + "\n", code: code) }
    }
    /// O código que diz "rode de novo" (`control/cli.py`).
    private static let again: Int32 = 4
    private static let blocked = Answer.problem("This agent's sandbox blocks Racky. Allow local network access for this session.")

    let environment: [String: String]

    func run(_ arguments: [String]) async -> Answer {
        struct Call: Encodable { let args: [String], cwd: String, terminal: String }
        let call = Call(args: arguments, cwd: FileManager.default.currentDirectoryPath, terminal: environment["RACKY_PANE_ID"] ?? "")
        guard let body = try? JSONEncoder().encode(call) else { return .problem("Racky could not read this command.") }
        if let home, let door = PipelineServiceDoor.find(home: home), let answer = post(body, to: door) { return answer }
        switch await ensure() {
        case .failure(let problem): return problem.answer
        case .success(let home):
            guard let door = PipelineServiceDoor.find(home: home), let answer = post(body, to: door) else {
                return .problem("Pipelines stopped right after starting. Run this again.", code: Self.again)
            }
            return answer
        }
    }

    /// nil = a porta fechou, ou a chave é de um serviço que já saiu. Nada foi feito: vale procurar de novo.
    private func post(_ body: Data, to door: PipelineServiceDoor) -> Answer? {
        struct Refusal: Decodable { struct What: Decodable { let text: String }; let error: What }
        do {
            let (status, said) = try door.post("/api/cli", body)
            if status == 401 { return nil }
            if status == 200, let answer = try? JSONDecoder().decode(Answer.self, from: said) { return answer }
            return .problem((try? JSONDecoder().decode(Refusal.self, from: said))?.error.text ?? "Racky could not read the answer from pipelines. Update Racky, then try again.")
        } catch {
            switch error {
            case .closed: return nil
            case .blocked: return Self.blocked
            case .lost: return .problem("Racky lost the connection to pipelines while this was running. Run racky pipeline show to see what was done.")
            }
        }
    }

    // MARK: Onde e quem

    /// A casa do app que abriu este terminal. nil = ele tem um socket fora do lugar de sempre e só ele sabe: usar a casa padrão falaria com o
    /// Racky errado.
    private var home: URL? {
        if let home = environment["RACKY_HOME"], !home.isEmpty { return URL(fileURLWithPath: home, isDirectory: true) }
        let socket = AppSockPath.resolve(environment: environment)
        guard socket.hasSuffix("/run/app.sock") else { return nil }
        return URL(fileURLWithPath: String(socket.dropLast("/run/app.sock".count)), isDirectory: true)
    }

    private struct Trouble: Error {
        let answer: Answer
        init(_ answer: Answer) { self.answer = answer }
    }

    /// Pede ao app que ligue o serviço, abrindo o app em segundo plano se ele está fechado.
    private func ensure() async -> Result<URL, Trouble> {
        let socket = AppSockPath.resolve(environment: environment)
        do {
            await (try AppSockClient.connect(path: socket)).close()
        } catch AppSockError.syscall(_, let code) where code == EPERM || code == EACCES {
            return .failure(Trouble(Self.blocked))
        } catch {
            // Só o app instalado mora no socket padrão: abrir o dele por causa de uma cópia de teste mostraria outra casa.
            var usual = environment
            usual["RACKY_APP_SOCK"] = nil
            usual["RACKY_HOME"] = nil
            guard socket == AppSockPath.resolve(environment: usual), await AppLauncher().ensureRunning(socketPath: socket, wait: .seconds(20)) else {
                return .failure(Trouble(.problem("Racky is not running. Open Racky, then run this again.")))
            }
        }
        do {
            let connection = try AppSockClient.connect(path: socket)
            defer { Task { await connection.close() } }
            try await connection.send(CtlCodec.encoder().encode(AppSockHello(service: .pipelines)))
            guard try CtlCodec.decoder().decode(AppSockHelloReply.self, from: await connection.receive()).ok else {
                return .failure(Trouble(.problem("This Racky is too old for pipelines. Quit Racky and open it again, then run this again.")))
            }
            try await connection.send(JSONEncoder().encode(PipelinesRequest()))
            let reply = try JSONDecoder().decode(PipelinesReply.self, from: await connection.receive())
            switch reply.state {
            case .ready: return .success(URL(fileURLWithPath: reply.home, isDirectory: true))
            case .preparing: return .failure(Trouble(.problem(reply.text ?? "Racky is still getting pipelines ready. Run this again.", code: Self.again)))
            case .failed: return .failure(Trouble(.problem(reply.text ?? "Pipelines did not start. Try again in Racky.")))
            }
        } catch AppSockError.syscall(_, let code) where code == EPERM || code == EACCES {
            return .failure(Trouble(Self.blocked))
        } catch {
            return .failure(Trouble(.problem("Racky did not answer. Run this again.", code: Self.again)))
        }
    }
}
