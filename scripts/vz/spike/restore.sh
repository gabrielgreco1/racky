#!/bin/bash
# restore.sh <rótulo> <fresh|browser|afterjob> [VAR=valor ...]: leva um computador novo ao estado pedido, dorme (pausa+salva+para),
# espera, acorda (restaura+retoma+consertos) e acompanha o footprint. Só funciona com o Mac DESBLOQUEADO (a restauração usa uma
# chave do Secure Enclave que não abre com a tela bloqueada). JOB=memjob_random.py troca o job por dados que não comprimem.
. /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/lib.sh
L="$1"; ST="$2"; shift; shift
LOG=$S/run-$L.log; : > $LOG
JOB=${JOB:-memjob.py}
say() { echo "[$(date +%T)] $*" | tee -a $LOG; }
G='grep -E "MemFree|MemAvailable|AnonPages|^Cached|SwapFree" /proc/meminfo | awk "{printf \"%s%d \", \$1, \$2/1024}"; grep nr_balloon_pages /proc/vmstat | awk "{print \"balloon_mb\", \$2*4/1024}"; cat /proc/cmdline'
mac() { local p; p=$(vmpids | head -1); [ -z "$p" ] && { echo no-vm-process; return; }; echo "$(/usr/bin/footprint -p $p 2>/dev/null | grep -m1 Footprint: | sed 's/.*Footprint: //;s/ (.*//') (rss $(( $(ps -o rss= -p $p) / 1024 )) MB)"; }
swapped() { local p; p=$(vmpids | head -1); /usr/bin/footprint --swapped -p $p 2>/dev/null | grep -E "TOTAL" | tr -s ' '; }
state() { say "== $1 :: mac $(mac) :: guest $(sp root "$G" | head -2 | tr '\n' ' ')"; }
watch() { for i in $(seq 1 $1); do sleep 4; say "   +$((i*4))s mac $(mac) target: $(grep balloon $OUT | tail -1 | sed 's/.*: //')"; done; }
locked() { /usr/sbin/ioreg -n Root -d1 -a 2>/dev/null | grep -A1 CGSSessionScreenIsLocked | grep -q true && echo LOCKED || echo unlocked; }
say "screen: $(locked) others: $(others | tr '\n' ' ' | cut -c1-200) pressure: $(memory_pressure | tail -1)"
start "$@" >/dev/null || { say "VM did not start"; exit 1; }
say "$(grep 'SPIKE ready' $OUT)"
mkdir -p $H/runs/spike/work/.dbg; cp /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/guest/memjob.py /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/guest/rt.py $S/guest/memjob_random.py $H/runs/spike/work/.dbg/
sleep 20
state "fresh, idle 20 s"
if [ "$ST" != fresh ]; then
  say "open: $(sp 'open https://en.wikipedia.org/wiki/Web_scraping' | head -1 | cut -c1-120)"
  sleep 40
  state "Chromium on a Wikipedia article, 40 s after open"
fi
if [ "$ST" = afterjob ]; then
  say "job 1200 MB ($JOB): $(sp 'agent /work' "python3 /work/.dbg/$JOB 1200 7 100" | tr '\n' ' ')"
  sleep 25
  state "25 s after the job"
  say "   footprint --swapped TOTAL: $(swapped)"
fi
if [ "$ST" = browser ]; then
  say "status before: $(sp 'rt status' | head -1 | cut -c1-240)"
  say "cookies before: $(sp 'rt cookies' '{"action":"get"}' | head -1 | cut -c1-120)"
  say "reqlog before: $(sp root "setpriv --reuid=10003 --regid=10003 --clear-groups python3 /work/.dbg/rt.py GET /v1/reqlog" | head -1 | cut -c1-90) bodies on the Mac: $(ls $H/runs/spike/logs/bodies | wc -l | tr -d ' ')"
  sp 'agent /work' 'nohup sh -c "exec 3>>/work/fd.txt; while true; do date -u +%T >&3; date -u +%T >> rel.txt; date -u +%T >> /tmp/abs.txt; sleep 1; done" >/dev/null 2>&1 & echo started' >/dev/null
  sleep 3
fi
F=$S/sleep-$L.bin
say "host before sleep: $(hostmem | tr '\n' ' ')"
say "SLEEP: $(sp "sleep $F" | grep -v -E 'before:|after:' | tr '\n' ' ') on disk $(du -k $F | cut -f1) KiB; mac: $(fp)"
sleep ${GAP:-15}
say "host while asleep: $(hostmem | tr '\n' ' ')"
say "screen: $(locked)"
W=$(sp "wake $F" fix)
say "WAKE: $(echo "$W" | grep -v -E 'after:' | tr '\n' ' ' | cut -c1-900)"
say "   mac right after wake $(mac)"
if echo "$W" | grep -q FAILED; then say "restore failed; stopping"; stop; rm -f $F; exit 1; fi
rm -f $F
watch 10
state "40 s after wake"
say "   footprint --swapped TOTAL (dirty, swapped, clean, reclaimable): $(swapped)"
if [ "$ST" = browser ]; then
  say "guest clock vs Mac: $(sp root 'date -u +%T' | head -1) vs $(date -u +%T)"
  say "status after: $(sp 'rt status' | head -1 | cut -c1-240)"
  say "read after: $(sp 'rt read' '{"what":"text"}' | head -1 | cut -c1-200)"
  say "cookies after: $(sp 'rt cookies' '{"action":"get"}' | head -1 | cut -c1-120)"
  say "navigate after (TLS, proxy): $(sp 'open https://example.com' | head -1 | cut -c1-160)"
  say "reqlog after: $(sp root "setpriv --reuid=10003 --regid=10003 --clear-groups python3 /work/.dbg/rt.py GET /v1/reqlog" | head -1 | cut -c1-90) bodies on the Mac: $(ls $H/runs/spike/logs/bodies | wc -l | tr -d ' ')"
  say "background process (cwd /work, open fd on /work): fd.txt $(tail -1 $H/runs/spike/work/fd.txt) rel.txt $(tail -1 $H/runs/spike/work/rel.txt) /tmp/abs.txt $(sp root 'tail -1 /tmp/abs.txt' | head -1) now $(date -u +%T)"
  say "curl as agent: $(sp 'agent /work' 'curl -s -m 15 -o /dev/null -w "%{http_code} %{time_total}" https://en.wikipedia.org/wiki/Virtual_machine' | head -1)"
fi
if [ -n "$JOBAFTER" ]; then
  say "job 1200 MB AFTER the restore: $(sp 'agent /work' 'python3 /work/.dbg/memjob.py 1200 7 100' | tr '\n' ' ')"
  state "job just exited"; watch 9; state "36 s after that job"
fi
say "host at the end: $(hostmem | tr '\n' ' ')"
[ -n "$KEEPVM" ] || stop
say done
