import Foundation

/// O que roda DENTRO da VM compartilhada (vários computadores de uma sessão numa VM, ver `VZPod`). Nada disto está na imagem do
/// computador: o app entrega o script por stdin a cada boot, então a imagem já publicada serve sem mudança.
///
/// Desenho (medido no spike de 12/2026, `vm_ram_measurements.md` §2): um container "host" por VM, sem supervisor e sem capacidades no
/// processo inicial (só o encaminhador vsock abaixo, como `egress`). Os execs de administração do app (`VZExecRequest.podAdmin`) criam
/// cada computador com namespaces próprios (mount, pid, net, uts, ipc, cgroup), uma raiz overlay (embaixo a imagem só leitura em
/// `/image`, compartilhada; em cima a camada gravável do computador, no disco da VM), um par veth com NAT, os mesmos tmpfs e pastas do
/// Mac de um computador de hoje e um cgroup próprio (`memory.max`, `pids.max`, `cpu.max`). Dentro dele roda o MESMO supervisor da
/// imagem, com as mesmas capacidades de hoje (NET_ADMIN para o firewall por uid na rede dele, SETUID/SETGID/SETPCAP/KILL) e
/// `no_new_privs`; os comandos do agente entram nos namespaces dele como `agent`, sem capacidade nenhuma.
enum VZPodScript {
    /// Porta vsock do computador `slot` (o encaminhador do host a liga à admin API dele, `10.88.<slot>.2:8790`).
    static func vsockPort(slot: Int) -> UInt32 { 8800 + UInt32(slot) }
    static func address(slot: Int) -> String { "10.88.\(slot).2" }
    static let path = "/run/racky-pod/podctl"

    /// Exec de um comando DENTRO do computador `slot`, cujo init é `pid` (no pid namespace do host): entra no cgroup dele (o exec do
    /// vminitd nasce no cgroup do host) e nos namespaces dele, troca para o usuário e larga as capacidades. `setsid` deixa o processo
    /// líder do próprio grupo (o `kill -- -pid` do desligamento por grupo); `--pdeathsig=KILL` mata o comando se o `nsenter` de fora
    /// morrer (é ele que o vminitd sinaliza no prazo).
    static func execArguments(slot: Int, pid: Int, user: VZUser, workingDirectory: String, command: [String]) -> [String] {
        var drop: [String]
        if user.uid == 0 {
            // root dentro do computador (só o app pede, ex.: sinal ao grupo do exec): o conjunto padrão de um container, sem MKNOD,
            // SYS_CHROOT, NET_RAW e SETFCAP. Root ainda vê os dispositivos que a raiz dele monta (só os de caractere comuns).
            drop = ["--bounding-set=-all,+chown,+dac_override,+fowner,+fsetid,+kill,+setgid,+setuid,+setpcap,+net_bind_service,+audit_write"]
        } else {
            drop = ["--reuid=\(user.uid)", "--regid=\(user.gid)", "--clear-groups", "--bounding-set=-all"]
        }
        drop += ["--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs", "--pdeathsig=KILL"]
        // A pasta de trabalho é trocada já na raiz do computador (`env --chdir`): o `nsenter --wd=<pasta>` abriria a pasta da raiz do
        // host, fora da raiz do computador.
        return ["/bin/sh", "-c", "echo $$ > \"$0\" || exit 125; exec \"$@\"", "/sys/fs/cgroup/c\(slot)/cgroup.procs",
                "nsenter", "--target=\(pid)", "--mount", "--uts", "--ipc", "--net", "--pid", "--cgroup", "--root", "--",
                "setpriv"] + drop + ["--", "env", "--chdir=\(workingDirectory)", "setsid"] + command
    }

    /// Processo inicial do host: só encaminha cada porta vsock `8800+slot` à admin API do computador do slot. Roda como `egress`, sem
    /// capacidades. Todas as portas são abertas no boot, antes de qualquer computador existir: um agente não consegue ocupá-las antes
    /// (o vsock não tem namespace) e se passar pelo de outro computador.
    static let forwarder = #"""
import socket, sys, threading
def pipe(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass
def handle(client, slot):
    try:
        upstream = socket.create_connection(("10.88.%d.2" % slot, 8790), timeout=5)
        upstream.settimeout(None)
    except OSError:
        client.close()
        return
    t = threading.Thread(target=pipe, args=(client, upstream), daemon=True)
    t.start()
    pipe(upstream, client)
    t.join(timeout=2)
    client.close()
    upstream.close()
def serve(server, slot):
    while True:
        client, _ = server.accept()
        threading.Thread(target=handle, args=(client, slot), daemon=True).start()
servers = []
for slot in range(1, int(sys.argv[1]) + 1):
    s = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    s.bind((socket.VMADDR_CID_ANY, 8800 + slot))
    s.listen(32)
    servers.append((s, slot))
for s, slot in servers:
    threading.Thread(target=serve, args=(s, slot), daemon=True).start()
sys.stdout.write("racky-pod forwarder: %d slots\n" % len(servers))
sys.stdout.flush()
threading.Event().wait()
"""#

    /// Administração da VM (`bash podctl <verbo>`), sempre como root com as capacidades de `podAdmin`:
    ///   setup                              uma vez por boot: cgroups (o host vai para `host/`), NAT e isolamento entre computadores
    ///   add <slot> <fresh|resume> <mem> <pids> <cpu> <cpuset>   sobe o computador; a especificação vem no stdin (linhas `env`, `tmpfs`,
    ///                                      `bind`, `caps`, `nnp`, `cwd`); imprime `pid <n>` (o init dele no pid namespace do host)
    ///   remove <slot> <keep|discard> <s>   encerra (SIGTERM, `s` segundos, depois `cgroup.kill`); `discard` apaga a camada gravável
    ///   inner <slot>                       (interno) já nos namespaces novos: monta a raiz e troca para o supervisor
    static let podctl = #"""
#!/bin/bash
set -eu
RUN=/run/racky-pod
LIB=/var/lib/racky-pod
CG=/sys/fs/cgroup
NET=10.88
die() { echo "racky-pod: $*" >&2; exit 1; }

setup() {
  mkdir -p $LIB
  if [ ! -d $CG/host ]; then
    awk '$2=="/sys/fs/cgroup"{print $4}' /proc/mounts | grep -qw rw || mount -o remount,rw $CG
    mkdir -p $CG/host
    # o init do host (e por ele todo exec novo do vminitd) e este exec saem da raiz: com controladores ligados ela não pode ter processos
    for p in $(cat $CG/cgroup.procs); do echo "$p" > $CG/host/cgroup.procs 2>/dev/null || true; done
  fi
  echo "+memory +pids" > $CG/cgroup.subtree_control
  echo "+cpu" > $CG/cgroup.subtree_control 2>/dev/null || true
  echo "+cpuset" > $CG/cgroup.subtree_control 2>/dev/null || true
  iptables -t nat -C POSTROUTING -s $NET.0.0/16 ! -d $NET.0.0/16 -j MASQUERADE 2>/dev/null \
    || iptables -t nat -A POSTROUTING -s $NET.0.0/16 ! -d $NET.0.0/16 -j MASQUERADE
  # um computador nunca fala com outro, nem com nada da VM (só respostas ao que o host abriu: o encaminhador da admin API)
  iptables -C FORWARD -s $NET.0.0/16 -d $NET.0.0/16 -j DROP 2>/dev/null || iptables -I FORWARD 1 -s $NET.0.0/16 -d $NET.0.0/16 -j DROP
  iptables -C INPUT -s $NET.0.0/16 -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT 2>/dev/null \
    || iptables -A INPUT -s $NET.0.0/16 -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
  iptables -C INPUT -s $NET.0.0/16 -j DROP 2>/dev/null || iptables -A INPUT -s $NET.0.0/16 -j DROP
  echo ok
}

add() {
  S=$1; MODE=$2; P=$RUN/c$S; L=$LIB/c$S; G=$CG/c$S
  if [ -e $P/pid ] && kill -0 "$(cat $P/pid)" 2>/dev/null; then die "slot $S is in use"; fi
  rm -rf $P; mkdir -p $P
  if [ "$MODE" = fresh ] && [ -d $L ]; then rm -rf $L; fstrim / >/dev/null 2>&1 || true; fi
  mkdir -p $L/upper $L/work
  cat > $P/spec
  mkdir -p $G
  echo "$3" > $G/memory.max
  echo "$4" > $G/pids.max
  if [ -e $G/cpu.max ]; then echo "$5 100000" > $G/cpu.max; fi
  if [ -n "${6:-}" ] && [ -e $G/cpuset.cpus ]; then echo "$6" > $G/cpuset.cpus; fi
  ip link del rh$S 2>/dev/null || true
  ip link add rh$S type veth peer name rc$S
  ip addr add $NET.$S.1/30 dev rh$S
  ip link set rh$S up
  ( echo $BASHPID > $G/cgroup.procs; exec setsid unshare --mount --uts --ipc --net --pid --cgroup --fork /bin/bash $RUN/podctl inner $S ) \
    < /dev/null > $P/log 2>&1 &
  U=$!
  C=""
  for i in $(seq 1 250); do C=$(pgrep -P $U | head -1 || true); [ -n "$C" ] && break; sleep 0.02; done
  [ -n "$C" ] || die "computer $S did not start: $(tail -5 $P/log)"
  ip link set rc$S netns $C
  echo $C > $P/pid
  for i in $(seq 1 1000); do
    [ -e $P/ready ] && break
    kill -0 $C 2>/dev/null || die "computer $S exited: $(tail -20 $P/log)"
    sleep 0.02
  done
  [ -e $P/ready ] || die "computer $S did not get ready: $(tail -20 $P/log)"
  echo "pid $C"
}

inner() {
  S=$1; P=$RUN/c$S; L=$LIB/c$S; R=$P/root
  mount --make-rprivate /
  mkdir -p $R
  mount -t overlay overlay -o lowerdir=/image,upperdir=$L/upper,workdir=$L/work $R
  mount -t proc -o nosuid,nodev,noexec proc $R/proc
  mount -t sysfs -o ro,nosuid,nodev,noexec sysfs $R/sys
  mount -t cgroup2 -o ro,nosuid,nodev,noexec cgroup2 $R/sys/fs/cgroup 2>/dev/null || true
  mount -t tmpfs -o nosuid,noexec,mode=755,size=64k tmpfs $R/dev
  for d in null zero full random urandom tty; do touch $R/dev/$d; mount --bind /dev/$d $R/dev/$d; done
  mkdir -p $R/dev/pts $R/dev/shm
  mount -t devpts -o newinstance,nosuid,noexec,gid=5,mode=620,ptmxmode=666 devpts $R/dev/pts
  ln -s pts/ptmx $R/dev/ptmx
  mount -t tmpfs -o nosuid,nodev,noexec,mode=1777,size=65536k tmpfs $R/dev/shm
  ln -s /proc/self/fd $R/dev/fd; ln -s /proc/self/fd/0 $R/dev/stdin; ln -s /proc/self/fd/1 $R/dev/stdout; ln -s /proc/self/fd/2 $R/dev/stderr
  for f in kcore keys timer_list sched_debug latency_stats; do if [ -e $R/proc/$f ]; then mount --bind /dev/null $R/proc/$f; fi; done
  declare -A VAL; ORDER=()
  while IFS= read -r line; do
    k=${line%%=*}; [ -n "${VAL[$k]+x}" ] || ORDER+=("$k"); VAL[$k]=${line#*=}
  done < <(tr '\0' '\n' < /proc/1/environ | grep '=' || true)
  CAPS=net_admin,setuid,setgid,setpcap,kill; NNP=1; WD=/
  while IFS= read -r line; do
    kind=${line%% *}; rest=${line#* }
    case $kind in
      env) k=${rest%%=*}; [ -n "${VAL[$k]+x}" ] || ORDER+=("$k"); VAL[$k]=${rest#*=} ;;
      tmpfs) set -- $rest; mkdir -p "$R$1"; mount -t tmpfs -o "$2" tmpfs "$R$1" ;;
      bind) set -- $rest; mkdir -p "$R$2"; mount --bind "/mnt/racky/$1" "$R$2"; if [ "$3" = ro ]; then mount -o remount,bind,ro "$R$2"; fi ;;
      caps) CAPS=$rest ;;
      nnp) NNP=$rest ;;
      cwd) WD=$rest ;;
    esac
  done < $P/spec
  ENVS=(); for k in "${ORDER[@]}"; do ENVS+=("$k=${VAL[$k]}"); done
  rm -f $R/etc/resolv.conf $R/etc/hosts $R/etc/hostname
  cp /etc/resolv.conf $R/etc/resolv.conf 2>/dev/null || true
  printf '127.0.0.1\tlocalhost computer\n' > $R/etc/hosts
  echo computer > $R/etc/hostname
  hostname computer
  touch $R/.cz-init; mount --bind /.cz-init $R/.cz-init; mount -o remount,bind,ro $R/.cz-init
  for i in $(seq 1 500); do ip link show rc$S > /dev/null 2>&1 && break; sleep 0.02; done
  ip link set lo up
  ip link set rc$S name eth0
  ip addr add $NET.$S.2/30 dev eth0
  ip link set eth0 up
  ip route add default via $NET.$S.1
  echo 1 > $R/proc/sys/net/ipv6/conf/all/disable_ipv6
  echo 1 > $R/proc/sys/net/ipv6/conf/default/disable_ipv6
  mount --bind $R/proc/sys $R/proc/sys; mount -o remount,bind,ro $R/proc/sys
  touch $P/ready
  cd $R
  pivot_root . mnt
  cd /
  umount -l /mnt
  cd "$WD" 2>/dev/null || cd /
  FLAGS=(--bounding-set=-all,+${CAPS//,/,+} --inh-caps=-all --ambient-caps=-all)
  if [ "$NNP" = 1 ]; then FLAGS+=(--no-new-privs); fi
  exec env -i "${ENVS[@]}" setpriv "${FLAGS[@]}" /.cz-init -- python -m racky_supervisor
}

remove() {
  S=$1; P=$RUN/c$S; L=$LIB/c$S; G=$CG/c$S
  if [ -e $P/pid ]; then
    C=$(cat $P/pid); kill -TERM $C 2>/dev/null || true
    for i in $(seq 1 $((${3:-5} * 10))); do kill -0 $C 2>/dev/null || break; sleep 0.1; done
  fi
  if [ -d $G ]; then
    echo 1 > $G/cgroup.kill 2>/dev/null || true
    for i in $(seq 1 50); do [ -s $G/cgroup.procs ] || break; sleep 0.1; done
    rmdir $G 2>/dev/null || true
  fi
  ip link del rh$S 2>/dev/null || true
  rm -rf $P
  # O disco da VM no Mac é esparso: sem o trim, o espaço da camada apagada continua ocupado no Mac até a VM acabar.
  if [ "$2" = discard ]; then rm -rf $L; fstrim / >/dev/null 2>&1 || true; fi
  echo ok
}

verb=$1; shift
case $verb in
  setup) setup ;;
  add) add "$@" ;;
  inner) inner "$@" ;;
  remove) remove "$@" ;;
  *) die "unknown verb $verb" ;;
esac
"""#
}
