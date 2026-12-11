#!/bin/bash
# ballooncycle.sh <rótulo> [VAR=valor ...]: o caso de 2 GB sem snapshot antes (igual à Run A do time), depois um snapshot (pausa+salva+
# retoma) e um ciclo do balão (esvazia e enche): o Mac recebe a memória de volta? E as páginas que o guest tocar DEPOIS disso?
. /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/lib.sh
L="$1"; shift
LOG=$S/run-$L.log; : > $LOG
say() { echo "[$(date +%T)] $*" | tee -a $LOG; }
G='grep -E "MemFree|MemAvailable|AnonPages|^Cached|SwapFree" /proc/meminfo | awk "{printf \"%s%d \", \$1, \$2/1024}"; grep nr_balloon_pages /proc/vmstat | awk "{print \"balloon_mb\", \$2*4/1024}"'
mac() { fp | sed 's/.*Footprint: //;s/ (.*//'; }
state() { say "== $1 :: mac $(mac) :: guest $(sp root "$G" | head -1)"; }
watch() { for i in $(seq 1 $1); do sleep 4; say "   +$((i*4))s mac $(mac) target: $(grep balloon $OUT | tail -1 | sed 's/.*: //')"; done; }
say "others: $(others | tr '\n' ' ' | cut -c1-200) pressure: $(memory_pressure | tail -1)"
[ -n "$NOSTART" ] || start "$@" >/dev/null || { say "VM did not start"; exit 1; }
say "$(grep 'SPIKE ready' $OUT)"
mkdir -p $H/runs/spike/work/.dbg; cp /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/guest/memjob.py $H/runs/spike/work/.dbg/
sleep 20
state "1 fresh, idle 20 s"
say "open: $(sp 'open https://en.wikipedia.org/wiki/Web_scraping' | head -1 | cut -c1-120)"
sleep 40
state "2 Chromium on a Wikipedia article, 40 s after open"
if [ -n "$SNAP_AT_BROWSER" ]; then
  f=$S/snap-$L-browser.bin; say "snapshot at the browser state: $(sp "snapshot $f" | tr '\n' ' ') on disk $(du -k $f | cut -f1) KiB"; rm -f $f
  say "   mac right after resume $(mac)"
  say "balloon reset: $(sp balloonreset | head -1)"; watch 8; state "2b after snapshot + balloon cycle"
fi
say "job 1200 MB: $(sp 'agent /work' 'python3 /work/.dbg/memjob.py 1200 7 100' | tr '\n' ' ')"
sleep 25
state "3 25 s after the job (the 2 GB case)"
f=$S/snap-$L-afterjob.bin; say "snapshot in the 2 GB case: $(sp "snapshot $f" | tr '\n' ' ') on disk $(du -k $f | cut -f1) KiB"; rm -f $f
say "   mac right after resume $(mac)"
sleep 12; state "3b 12 s after the snapshot, balloon untouched"
say "balloon reset (empty it, let the automatic adjustment refill): $(sp balloonreset | head -1)"
watch 9
state "4 after snapshot + balloon cycle"
say "job 1200 MB again: $(sp 'agent /work' 'python3 /work/.dbg/memjob.py 1200 7 100' | tr '\n' ' ')"
state "5a second job just exited"
watch 9
state "5 36 s after the second job"
say "balloon reset WITHOUT a snapshot before: $(sp balloonreset | head -1)"
watch 8
state "6 after a balloon cycle with no snapshot"
say "host: $(hostmem | tr '\n' ' ')"
[ -n "$KEEPVM" ] || stop
say done
