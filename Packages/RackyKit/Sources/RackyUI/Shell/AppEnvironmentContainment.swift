import RackyCore
import RackyDocker
import RackyPlatform
import Foundation

extension AppEnvironment {
    /// O daemon filho sai quando o processo que o iniciou some (`rackyd --exit-with-parent`). Só para testes: no produto os
    /// terminais sobrevivem ao app. `0` desliga (testes que conferem essa sobrevivência com um processo que morre de propósito).
    static let daemonFollowsAppKey = "RACKY_DAEMON_FOLLOWS_APP"

    /// O ambiente que um `AppEnvironment` usa de fato. Dentro do `.app` (o produto) é o que chegou, sem mudança nenhuma.
    ///
    /// Fora do `.app` o processo é um executor de testes (ou o bench), e o ambiente nunca alcança os dados de quem o roda:
    /// - sem `RACKY_HOME`, os dados do app vão para uma pasta temporária nova (antes caíam em `~/Library/Application Support/Racky`,
    ///   o banco de verdade do dono do Mac);
    /// - sem `RACKY_USER_HOME`, a home que o app enxerga é o próprio `RACKY_HOME`: `~/.claude`, `~/.codex`, `~/.config/opencode` e
    ///   `~/Racky` ficam dentro dele (como `<RACKY_HOME>/Racky/sessions` já ficava), o shell do usuário não é consultado e o
    ///   cofre não toca o Keychain (ver `UserHome`);
    /// - o daemon filho acompanha o processo: um executor de testes morto no meio não deixa `rackyd` para trás.
    static func contained(
        _ environment: [String: String], bundled: Bool = Bundle.main.bundleURL.pathExtension == "app",
        temporaryHome: () -> URL = { ChildDaemon.temporaryHome(prefix: "rkenv") }
    ) -> [String: String] {
        guard !bundled else { return environment }
        var env = environment
        if (env["RACKY_HOME"] ?? "").isEmpty { env["RACKY_HOME"] = temporaryHome().path }
        if (env[UserHome.environmentKey] ?? "").isEmpty { env[UserHome.environmentKey] = env["RACKY_HOME"] }
        if env[daemonFollowsAppKey] == nil { env[daemonFollowsAppKey] = "1" }
        return env
    }

    /// Ambiente do shell de login para terminais e sondas. Produto: captura do shell do usuário (com cache). Home trocada: o
    /// ambiente fixo do `UserHome`, sem rodar shell nenhum.
    static func loginEnvironment(userHome: UserHome, runDirectory: URL?) -> @Sendable () async -> [String: String] {
        if userHome.isRedirected {
            let fixed = userHome.fixedEnvironment
            return { fixed }
        }
        let provider = runDirectory.map { LoginShellEnvProvider(config: LoginShellEnvConfig(runDirectory: $0)) } ?? LoginShellEnvProvider()
        return { await provider.environment().variables }
    }

    /// O `gh` do Mac (com o login do GitHub de quem usa o app, em `~/.config/gh`) só com a home de verdade. Home trocada: nenhum
    /// `gh` é procurado nem executado, e o módulo GitHub se comporta como num Mac sem o GitHub CLI.
    static func makeGitHubRunner(userHome: UserHome) -> any GitHubCommandRunning {
        userHome.isRedirected ? GitHubProcessRunner(executableURL: nil) : GitHubProcessRunner()
    }

    /// Detecção do Docker (`~/.docker`, `~/.colima`, `~/.orbstack`, `DOCKER_HOST`). Home trocada: a pasta do teste e o ambiente fixo,
    /// nunca a configuração do Docker de quem roda os testes (o `config.json` dele pode ter credenciais de registry).
    nonisolated static func dockerDetector(userHome: UserHome) -> RuntimeDetector {
        let environment = userHome.isRedirected ? userHome.fixedEnvironment : ProcessInfo.processInfo.environment
        return RuntimeDetector(environment: environment, homeDirectory: userHome.url)
    }

    /// Ambiente somado aos CLIs que o app só consulta (`gh`/`docker --version` da exportação de diagnóstico). Produto: nada (o
    /// ambiente do app). Home trocada: `HOME` e as pastas de configuração do `gh` e do `docker` dentro dela.
    static func cliEnvironment(userHome: UserHome) -> [String: String] {
        guard userHome.isRedirected else { return [:] }
        var env = userHome.fixedEnvironment
        env["XDG_CONFIG_HOME"] = userHome.url.appendingPathComponent(".config", isDirectory: true).path
        env["GH_CONFIG_DIR"] = userHome.url.appendingPathComponent(".config/gh", isDirectory: true).path
        env["DOCKER_CONFIG"] = userHome.url.appendingPathComponent(".docker", isDirectory: true).path
        return env
    }

    /// Insights sobre as pastas de conversas da home do app. Com a home trocada, `claude auth status` e `codex login status` não rodam.
    static func makeInsightsService(supportDirectory: URL, userHome: UserHome, limits: ClaudeLimitsClient) -> InsightsService {
        let runner: any InsightsCommandRunner = userHome.isRedirected ? NoInsightsCommandRunner() : SystemInsightsCommandRunner()
        return InsightsService(config: .standard(supportDirectory: supportDirectory, home: userHome.url), runner: runner, limitsClient: limits)
    }
}
