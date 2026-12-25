import SwiftUI

extension DS.Color {
    /// Cor que vem escrita num documento do serviço (`#rrggbb`): a do cliente e a do traço de um evento. Fora do formato, neutra.
    nonisolated public static func fromDocument(_ text: String) -> SwiftUI.Color {
        guard text.count == 7, text.hasPrefix("#"), text.dropFirst().allSatisfy(\.isHexDigit), let hex = UInt32(text.dropFirst(), radix: 16) else {
            return pipelineBar
        }
        return DSRGBA(hex: hex).color
    }
}
