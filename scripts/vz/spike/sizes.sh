#!/bin/bash
# sizes.sh <rótulo> [VAR=valor ...]: tamanho do arquivo de estado quando a memória liberada NÃO é zero (job de 1,2 GB aleatório).
# Mede: logo depois do job (balão ainda vazio, páginas livres com lixo) e 25 s depois (balão cheio de novo).
. /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/lib.sh
L="$1"; shift
LOG=$S/run-$L.log; : > $LOG
say() { echo "[$(date +%T)] $*" | tee -a $LOG; }
G='grep -E "MemFree|MemAvailable|AnonPages|^Cached|SwapFree" /proc/meminfo | awk "{printf \"%s%d \", \$1, \$2/1024}"; grep nr_balloon_pages /proc/vmstat | awk "{print \"balloon_mb\", \$2*4/1024}"; cat /proc/cmdline'
mac() { fp | sed 's/.*Footprint: //;s/ (.*//'; }
state() { say "== $1 :: mac $(mac) :: guest $(sp root "$G" | head -2 | tr '\n' ' ')"; }
snap() { local f=$S/snap-$L-$1.bin; say "snapshot $1: $(sp "snapshot $f" | tr '\n' ' ') on disk $(du -k $f | cut -f1) KiB; mac after $(mac)"; rm -f $f; }
say "others: $(others | tr '\n' ' ' | cut -c1-200) pressure: $(memory_pressure | tail -1)"
start "$@" >/dev/null || { say "VM did not start"; exit 1; }
say "$(grep 'SPIKE ready' $OUT)"
mkdir -p $H/runs/spike/work/.dbg; cp $S/guest/memjob_random.py $H/runs/spike/work/.dbg/
sleep 15
state "fresh"
T0=$(date +%s)
say "random job 1200 MB at 150 MB/s, hold 3 s: $(sp 'agent /work' 'python3 /work/.dbg/memjob_random.py 1200 3 150' | tr '\n' ' ') ($(( $(date +%s) - T0 )) s)"
state "job just exited"
snap justafter
sleep 30
state "30 s later"
snap later
say "host: $(hostmem | tr '\n' ' ')"
stop
say done
