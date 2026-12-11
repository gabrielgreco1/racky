import Darwin

/// Limite de descritores abertos do processo (`RLIMIT_NOFILE`). Quem o launchd lança começa com 256: o daemon gasta uns dois
/// por sessão de PTY (o master e o cold log) mais um socket por cliente, e o app hospeda as VMs e os sockets delas. No limite
/// o `accept` falha com `EMFILE` e nenhum cliente novo anexa. Os processos filhos herdam o limite elevado.
public enum FileDescriptorLimit {
    /// Abaixo de `OPEN_MAX` (10240): acima disso o `setrlimit` do macOS recusa com `EINVAL`.
    public static let target: rlim_t = 8192

    /// Sobe o limite soft até `target` (sem passar do hard; nunca desce). Devolve o limite em vigor depois da chamada.
    @discardableResult
    public static func raise(to target: rlim_t = target) -> rlim_t {
        var limit = rlimit()
        guard getrlimit(RLIMIT_NOFILE, &limit) == 0 else { return 0 }
        let wanted = min(target, limit.rlim_max)
        guard limit.rlim_cur < wanted else { return limit.rlim_cur }
        var raised = limit
        raised.rlim_cur = wanted
        return setrlimit(RLIMIT_NOFILE, &raised) == 0 ? wanted : limit.rlim_cur
    }
}
