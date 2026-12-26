import Foundation
import LocalAuthentication

/// Touch ID, o relógio ou a senha do Mac: prova que quem respondeu é a pessoa, e não um programa que clica.
public struct OwnerCheck: Sendable {
    public enum Answer: Equatable, Sendable {
        case yes, no
        /// Este Mac não tem senha: não há o que provar.
        case noPassword
    }

    /// `reason` completa a frase do macOS "Racky is trying to …".
    public var ask: @Sendable @concurrent (_ reason: String) async -> Answer

    public init(ask: @escaping @Sendable @concurrent (_ reason: String) async -> Answer) { self.ask = ask }

    public static let system = OwnerCheck { reason in
        // SAFETY: o contexto é desta chamada; `invalidate` pode vir de outra thread, e é o jeito documentado de fechar o diálogo.
        nonisolated(unsafe) let context = LAContext()
        var problem: NSError?
        guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &problem) else {
            return problem?.code == LAError.passcodeNotSet.rawValue ? .noPassword : .no
        }
        return await withTaskCancellationHandler {
            (try? await context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason)) == true ? .yes : .no
        } onCancel: { context.invalidate() }
    }
}
