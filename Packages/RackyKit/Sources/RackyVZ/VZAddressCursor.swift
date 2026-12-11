import Foundation

/// De onde a alocação de IPs da vmnet continua quando o app abre de novo.
///
/// A alocação da apple/containerization começa sempre no primeiro endereço da sub-rede (`.2`) a cada processo e só avança dentro dele.
/// Medido em 12/2026 (`racky-vz-selftest --netloop`): a primeira VM de um processo novo, no MESMO `.2` que a VM do processo anterior
/// acabou de largar (com MAC novo), às vezes fica sem nenhum tráfego pelo NAT do Mac (TCP e UDP; o gateway e o DNS dele respondem) por
/// 60 a 150 s, até a primeira conexão dela desistir. VMs com um IP ainda não usado (as seguintes do mesmo processo) nunca ficaram
/// assim. Por isso cada processo continua de onde o anterior parou: um IP só volta a ser usado depois de dar a volta na sub-rede.
struct VZAddressCursor: Sendable {
    let file: URL
    /// Endereços da sub-rede que a alocação usa (`/24`: 252).
    let size: Int

    /// Quantos endereços pular no começo deste processo: o seguinte ao último usado. Sem registro (primeira vez), um ponto sorteado, que
    /// também evita o `.2` de outros programas que usam a mesma vmnet.
    func start(random: Int? = nil) -> Int {
        guard size > 0 else { return 0 }
        if let text = try? String(contentsOf: file, encoding: .utf8), let value = Int(text.trimmingCharacters(in: .whitespacesAndNewlines)), value >= 0 {
            return value % size
        }
        return (random ?? Int.random(in: 0..<size)) % size
    }

    /// Registra que o endereço de índice `index` (0 = o primeiro da alocação) foi usado: o próximo processo começa no seguinte.
    func used(index: Int) {
        guard size > 0, index >= 0 else { return }
        try? FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? "\((index + 1) % size)\n".write(to: file, atomically: true, encoding: .utf8)
    }
}
