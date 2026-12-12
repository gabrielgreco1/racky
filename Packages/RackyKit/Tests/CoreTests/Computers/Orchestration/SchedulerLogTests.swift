import Foundation
import Testing

@testable import RackyCore

/// O log de um computador que não subiu diz que tipo de erro foi, sem o texto: o texto de um erro de proxy traz o nome que o
/// usuário deu ao proxy, e o log vai no pacote de diagnóstico.
@Suite struct SchedulerLogTests {
    private struct Opaque: Error { let label: String }

    @Test func aProvisioningErrorIsLoggedByKindWithoutItsValues() {
        let label = "Acme client VPN (joao)"
        for error in [ProxyServiceError.unknownProxy(label), .secretMissing(proxy: label), .vaultKeyUnavailable(proxy: label), .nameInUse(label)] {
            let logged = ComputerScheduler.logKind(error)
            #expect(!logged.contains("Acme") && !logged.contains("joao"), "\(logged)")
            #expect(logged.hasPrefix("ProxyServiceError."))
            // O que a tela mostra continua com o nome: é de quem o escolheu.
            #expect(ComputerScheduler.describe(error).contains(label))
        }
        #expect(ComputerScheduler.logKind(ProxyServiceError.unknownProxy(label)) == "ProxyServiceError.unknownProxy")
        #expect(ComputerScheduler.logKind(ProxyServiceError.importNotConfirmed) == "ProxyServiceError.importNotConfirmed")
        #expect(ComputerScheduler.logKind(Opaque(label: label)) == "Opaque")
        let ns = NSError(domain: "NSPOSIXErrorDomain", code: 61, userInfo: [NSLocalizedDescriptionKey: label])
        #expect(ComputerScheduler.logKind(ns) == "NSPOSIXErrorDomain 61")
    }
}
