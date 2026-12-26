import RackyPlatform
import Foundation

/// O ambiente do serviço dos pipelines, inteiro (`docs/pipelines/spec/06-servico.md`, "Partida"). Nada mais do app passa: uma chave que alguém
/// exportou no shell não chega ao que os agentes escrevem.
public enum PipelineEnvironment {
    /// - Parameters:
    ///   - app: o ambiente com que o app nasceu.
    ///   - login: o do shell da pessoa.
    ///   - userHome: a casa dela; `contained` = uma casa de mentira, onde os programas do Mac não valem, nem o navegador.
    ///   - git: o git de verdade; sem ele a variável não existe, e o serviço nunca tenta o atalho da Apple, que abriria um diálogo.
    public static func make(app: [String: String], login: [String: String], userHome: URL, contained: Bool, helper: String?, git: URL?) -> [String: String] {
        var folders = (login["PATH"] ?? "").split(separator: ":").map(String.init)
        if folders.isEmpty { folders = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"] }
        if !contained {
            for one in ["/opt/homebrew/bin", "/usr/local/bin", userHome.path + "/.local/bin", userHome.path + "/google-cloud-sdk/bin"] where !folders.contains(one) {
                folders.append(one)
            }
        }
        var made = [
            "HOME": userHome.path, "USER": NSUserName(), "LANG": login["LANG"] ?? "en_US.UTF-8", "TMPDIR": NSTemporaryDirectory(),
            "BROWSER": contained ? userHome.path + "/bin/open" : "/usr/bin/open", "PATH": folders.joined(separator: ":"),
        ]
        made["RACKY_HELPER"] = helper
        made["RACKY_GIT"] = git?.path
        if app["RACKY_CONTROL_DEV"] == "1" {
            for (name, value) in app where name.hasPrefix("RACKY_CONTROL_") { made[name] = value }
        }
        return made
    }
}
