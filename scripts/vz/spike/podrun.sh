#!/bin/bash
# podrun.sh <label> <N>: one VM (6000 MiB + overhead), N computers inside it as nested containers (unshare + overlay, see
# guest/mkpod.sh), measured at: booted (no browser), Chromium on about:blank in each, the same heavy page in each.
# With N>=2 also: stop the last computer and show what the others can reuse. ISO=1 runs the isolation checks.
HN=${HN:-home2}
. /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/lib.sh
L="$1"; NP="$2"
ME=/private/tmp/claude-501/s/471737598646/scratchpad
LOG=$ME/run-$L.log; : > $LOG
say() { echo "[$(date +%T)] $*" | tee -a $LOG; }
freepct() { memory_pressure | tail -1 | grep -o '[0-9]*%' | tr -d '%'; }
guard() { local f; f=$(freepct); if [ "${f:-0}" -lt 25 ]; then say "ABORT: system free memory ${f}% < 25%"; stop; exit 3; fi; }
mac() { local p; p=$(vmpids | head -1); [ -z "$p" ] && { echo no-vm-process; return; }
  echo "footprint $(/usr/bin/footprint -p $p 2>/dev/null | grep -m1 Footprint: | sed 's/.*Footprint: //;s/ (.*//') | rss $(( $(ps -o rss= -p $p) / 1024 )) MB | swapped-row(dirty swapped clean reclaimable) $(/usr/bin/footprint --swapped -p $p 2>/dev/null | grep TOTAL | tr -s ' ')"; }
target() { grep balloon $OUT | tail -1 | sed 's/.*: //'; }
measure() { guard; say "== $1"; say "   mac: $(mac) | host balloon target: $(target) | system free $(freepct)%"
  sp admin "python3 /work/.pod/podpss.py; echo PIDS_CURRENT \$(cat /sys/fs/cgroup/pids.current 2>/dev/null) PIDS_MAX \$(cat /sys/fs/cgroup/pids.max 2>/dev/null); du -sm /run/pods/c*/upper 2>/dev/null | tr '\n' ' '; echo; df -m /run/pods 2>/dev/null | tail -1" | sed 's/^/   guest: /' | tee -a $LOG; }
api() { # api <i> <METHOD> <path> [json]: admin API of computer i, from the Mac through its vsock bridge
  local port=${PORT[$1]}; if [ -n "$4" ]; then curl -s --noproxy '*' -m 120 -X "$2" -H "Authorization: Bearer $TOK" -H 'Content-Type: application/json' -d "$4" "http://127.0.0.1:$port$3"
  else curl -s --noproxy '*' -m 60 -X "$2" -H "Authorization: Bearer $TOK" "http://127.0.0.1:$port$3"; fi; }

say "start: system free $(freepct)% swap $(sysctl -n vm.swapusage) others: $(others | tr '\n' ' ' | cut -c1-200)"
[ "$(freepct)" -ge 35 ] || { say "not starting: system free memory under 35%"; exit 3; }
pgrep -f "$BIN" >/dev/null && { say "not starting: a racky-vz-selftest is already running"; exit 3; }
start RACKY_VZ_DEV_MEMORY_MB=6000 RACKY_VZ_DEV_SPIKE_ALL_CAPS=1 >/dev/null || { say "VM did not start"; tail -5 $OUT | tee -a $LOG; stop; exit 1; }
say "$(grep 'SPIKE ready' $OUT) $(grep -o 'cpus=[0-9]* memoryMiB=[0-9]*' $OUT)"
mkdir -p $H/runs/spike/work/.pod; cp $S/guest/* $H/runs/spike/work/.pod/
TOK=$(sp admin 'cat /run/racky/token; echo' | head -1)
sleep 20
measure "M0 VM booted 20 s, outer container only (its supervisor idle, no browser), 0 computers inside"
declare -a PORT
T0=$(date +%s)
for i in $(seq 1 $NP); do say "mkpod $i: $(sp admin "bash /work/.pod/mkpod.sh $i" | tr '\n' ' ' | cut -c1-200)"; done
for i in $(seq 1 $NP); do
  b=$(sp "bridge $((8791 + i))" | head -1); PORT[$i]=${b##*:}
  for n in $(seq 1 120); do api $i GET /runtime/v1/health | grep -q '"ok"' && break; sleep 0.5; done
  say "computer c$i: $b | admin health $(api $i GET /v1/health) | runtime health $(api $i GET /runtime/v1/health | cut -c1-80) | ready after $(( $(date +%s) - T0 )) s"
done
sleep 20
measure "M1 $NP computers booted, 20 s idle, no browser"
say "start Chromium (screenshot = about:blank) in all $NP at once"
for i in $(seq 1 $NP); do ( s=$(date +%s%N); r=$(api $i POST /runtime/v1/screenshot '{}' | cut -c1-60); echo "[$(date +%T)]    c$i screenshot $(( ($(date +%s%N) - s) / 1000000 )) ms $r" >> $LOG ) & J="$J $!"; done; wait $J; J=
tail -$NP $LOG
for i in $(seq 1 $NP); do say "   c$i status: $(api $i POST /runtime/v1/status '{}' | cut -c1-160)"; done
sleep 15
measure "M2 Chromium on about:blank in each of $NP, 15 s after start"
say "open the heavy page in all $NP at once"
for i in $(seq 1 $NP); do ( s=$(date +%s%N); r=$(api $i POST /runtime/v1/open '{"url":"https://www.theguardian.com/international"}' | cut -c1-140)
  for k in 1 2 3; do api $i POST /runtime/v1/press '{"keys":"PageDown"}' >/dev/null; done
  echo "[$(date +%T)]    c$i open+3 PageDown $(( ($(date +%s%N) - s) / 1000000 )) ms $r" >> $LOG ) & J="$J $!"; done; wait $J; J=
tail -$NP $LOG
for i in $(seq 1 $NP); do say "   c$i page: $(api $i POST /runtime/v1/eval '{"js":"document.images.length + \" images, \" + document.getElementsByTagName(\"*\").length + \" nodes\""}' | cut -c1-160)"; done
sleep 30
measure "M3 heavy page in each of $NP, 30 s after open"
if [ -n "$ISO" ]; then
  EX="bash /work/.pod/podexec.sh 1 10001"
  say "ISO c1 identity: $(sp admin "$EX 'id; hostname; grep -E \"CapEff|CapBnd|NoNewPrivs\" /proc/self/status | tr \"\\n\" \" \"'" | tr '\n' ' ')"
  say "ISO c1 sees processes: $(sp admin "$EX 'ls /proc | grep -c \"^[0-9]\"; ps -eo user,comm | sort | uniq -c | sort -rn | head -6 | tr \"\\n\" \";\"'" | tr '\n' ' ')"
  say "ISO c1 direct internet (no proxy): $(sp admin "$EX 'curl -s --noproxy \"*\" -m 8 -o /dev/null -w \"%{http_code} %{errormsg}\" https://example.com'" | tr '\n' ' ')"
  say "ISO c1 via its proxy: $(sp admin "$EX 'curl -s -m 20 -o /dev/null -w \"%{http_code}\" https://example.com'" | tr '\n' ' ')"
  say "ISO c1 -> c2 admin API 10.88.2.2:8790: $(sp admin "$EX 'curl -s --noproxy \"*\" -m 5 -o /dev/null -w \"%{http_code} %{errormsg}\" http://10.88.2.2:8790/v1/health'" | tr '\n' ' ')"
  say "ISO c1 egress uid -> c2 admin API: $(sp admin "bash /work/.pod/podexec.sh 1 10003 'curl -s --noproxy \"*\" -m 5 -o /dev/null -w \"%{http_code} %{errormsg}\" http://10.88.2.2:8790/v1/health'" | tr '\n' ' ')"
  say "ISO c1 own /work and /run/racky: $(sp admin "$EX 'ls -a /work | tr \"\\n\" \" \"; ls /run/racky 2>&1 | head -3 | tr \"\\n\" \" \"'" | tr '\n' ' ')"
  say "ISO c1 mounts: $(sp admin "$EX 'cat /proc/mounts | cut -d\" \" -f1-3 | tr \"\\n\" \";\"'" | tr '\n' ' ' | cut -c1-900)"
  say "ISO c1 kernel + vsock: $(sp admin "$EX 'uname -r; ls -l /dev/vsock 2>&1; ls /dev | tr \"\\n\" \" \"'" | tr '\n' ' ' | cut -c1-400)"
  say "ISO c1 reqlog (own proxy only): $(api 1 GET '/v1/reqlog?limit=1000' | grep -o '"host": *"[^"]*"' | sort | uniq -c | sort -rn | head -5 | tr '\n' ' ') | c2: $(api 2 GET '/v1/reqlog?limit=1000' | grep -o '"host": *"[^"]*"' | wc -l | tr -d ' ') records"
fi
if [ "$NP" -ge 2 ]; then
  say "stop computer c$NP: $(sp admin "bash /work/.pod/rmpod.sh $NP" | tr '\n' ' ')"
  sleep 2; measure "M4a c$NP stopped, 2 s later"
  sleep 25; measure "M4b c$NP stopped, 27 s later (balloon has had time to re-inflate)"
  say "job in c1 as agent: 800 MB at 100 MB/s, hold 7 s: $(sp admin "bash /work/.pod/podexec.sh 1 10001 'python3 /opt/dbgtools/memjob.py 800 7 100'" | tr '\n' ' ')"
  measure "M5a job in c1 just exited"
  sleep 25; measure "M5b 25 s after the job"
fi
say "system at the end: free $(freepct)% swap $(sysctl -n vm.swapusage)"
[ -n "$KEEPVM" ] || stop
sleep 2
say "after stop: vm processes of ours: $(vmpids | tr '\n' ' ') selftest: $(pgrep -f "$BIN" | tr '\n' ' ')"
say done
