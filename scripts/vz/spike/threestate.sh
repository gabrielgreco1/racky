#!/bin/bash
# threestate.sh <rótulo> [VAR=valor ...]: um computador pelos três estados (novo e parado; Chromium numa página; depois do job de 1,2 GB),
# com snapshot (pausa+salva+retoma) em cada um e, no fim, dormir de verdade (pausa+salva+para). Mesmo roteiro da Run A do time.
. /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/lib.sh
L="$1"; shift
LOG=$S/run-$L.log; : > $LOG
say() { echo "[$(date +%T)] $*" | tee -a $LOG; }
G='grep -E "MemFree|MemAvailable|AnonPages|^Cached|SwapFree" /proc/meminfo | awk "{printf \"%s%d \", \$1, \$2/1024}"; grep nr_balloon_pages /proc/vmstat | awk "{print \"balloon_mb\", \$2*4/1024}"; cat /proc/cmdline'
state() { say "== $1 :: mac $(fp | sed 's/.*Footprint: //;s/ (.*//') :: guest $(sp root "$G" | head -2 | tr '\n' ' ')"; say "   host: $(hostmem | tr '\n' ' ')"; }
snapshot() { local f=$S/snap-$L-$1.bin; say "snapshot $1: $(sp "snapshot $f" | tr '\n' ' ')"; say "   on disk: $(du -k $f | cut -f1) KiB allocated; mac after resume $(fp | sed 's/.*Footprint: //;s/ (.*//')"; rm -f $f; }
say "others: $(others | tr '\n' ' ') pressure: $(memory_pressure | tail -1)"
[ -n "$NOSTART" ] || start "$@" >/dev/null || { say "VM did not start"; exit 1; }
say "$(grep 'SPIKE ready' $OUT)"
mkdir -p $H/runs/spike/work/.dbg; cp /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/guest/memjob.py $H/runs/spike/work/.dbg/
sleep 20
state "1 fresh, idle 20 s"
snapshot fresh
say "open: $(sp 'open https://en.wikipedia.org/wiki/Web_scraping' | head -1 | cut -c1-200)"
sleep 40
state "2 Chromium on a Wikipedia article, 40 s after open"
snapshot browser
say "job 1200 MB at 100 MB/s, hold 7 s: $(sp 'agent /work' 'python3 /work/.dbg/memjob.py 1200 7 100' | tr '\n' ' ')"
state "3a job just exited"
sleep 25
state "3 25 s after the job (balloon re-inflated)"
snapshot afterjob
sleep 5
say "status before sleep: $(sp 'rt status' | head -1 | cut -c1-300)"
F=$S/sleep-$L.bin
say "SLEEP (pause+save+stop): $(sp "sleep $F" | grep -v -E 'before:|after:' | tr '\n' ' ')"
say "   on disk: $(du -k $F | cut -f1) KiB allocated; mac: $(fp)"
sleep 3
say "   host after stop: $(hostmem | tr '\n' ' ')"
[ -n "$KEEPVM" ] || stop
say done
