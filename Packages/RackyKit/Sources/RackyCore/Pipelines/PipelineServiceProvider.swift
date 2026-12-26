import RackyPlatform
import RackyProtocol
import Foundation

/// O serviço `pipelines` de `app.sock`: põe o serviço de pé para o comando `racky pipeline`.
public struct PipelineServiceProvider: AppSockServiceProvider {
    public let service = AppSockService.pipelines
    private let server: PipelineServer
    private let home: URL
    private let patience: Duration

    /// - Parameter patience: menos do que um agente espera por um comando.
    public init(server: PipelineServer, home: URL, patience: Duration = .seconds(40)) {
        self.server = server; self.home = home; self.patience = patience
    }

    public func admit() -> CtlError? { nil }

    public func makeHandler() -> AppSockServer.Handler {
        { frame in
            guard (try? JSONDecoder().decode(PipelinesRequest.self, from: frame))?.ensure == true else { return AppSockReply(frames: [], close: true) }
            return AppSockReply(frames: [(try? JSONEncoder().encode(await ensure())) ?? Data()], close: true)
        }
    }

    private func ensure() async -> PipelinesReply {
        // Quem roda o comando de novo está tentando de novo.
        await server.retry()
        let asked = Task { try await server.endpoint() }
        let late = Task { [patience] in try await Task.sleep(for: patience); asked.cancel() }
        defer { late.cancel() }
        do {
            _ = try await asked.value
            return PipelinesReply(state: .ready, home: home.path)
        } catch let problem as PipelineProblem {
            return PipelinesReply(state: .failed, text: problem.text, home: home.path)
        } catch {
            let progress = await server.progress.map { " (\(Int($0 * 100))%)" } ?? ""
            return PipelinesReply(state: .preparing, text: "Racky is still getting pipelines ready\(progress). Run this again.", home: home.path)
        }
    }
}
