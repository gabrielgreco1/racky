#!/bin/bash
# cold.sh <rótulo> <n> [VAR=valor ...]: reinício a frio com o disco preservado, n vezes (alternando educado e seco), medindo o tempo
# até a API de controle, a rede logo depois do boot, o que ficou e o que se perdeu, e o footprint no Mac.
. /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/lib.sh
L="$1"; N="$2"; shift; shift
LOG=$S/run-$L.log; : > $LOG
say() { echo "[$(date +%T)] $*" | tee -a $LOG; }
EG='setpriv --reuid=10003 --regid=10003 --clear-groups'
NET='t0=$(date +%s.%N); echo "neigh: $(ip neigh show | tr "\n" ";") addr: $(ip -brief addr show eth0)"; '"$EG"' curl -s --noproxy "*" -m 75 -o /dev/null -w "direct https example.com: code=%{http_code} dns=%{time_namelookup} connect=%{time_connect} total=%{time_total} err=%{errormsg}\n" https://example.com; echo "neigh after: $(ip neigh show | tr "\n" ";") elapsed=$(echo "$(date +%s.%N) - $t0" | bc 2>/dev/null)"'
KEEP='echo "work: $(cat /work/keep.txt 2>&1)"; echo "rootfs: $(cat /var/tmp/keep.txt 2>&1)"; echo "tmpfs /tmp: $(cat /tmp/keep.txt 2>&1)"; echo "home tmpfs: $(cat /home/agent/keep.txt 2>&1)"; echo "download: $(ls -la /work/dl.html 2>&1 | cut -c1-60)"; echo "pg data dir: $(ls /work/pg/PG_VERSION 2>&1)"; echo "pg process: $(pgrep -c postgres)"; echo "loop process: $(pgrep -fc "keep-running")"; echo "profile dir: $(du -sh /profile 2>/dev/null | cut -f1) cookies db: $(ls -la /profile/Default/Cookies 2>&1 | cut -c1-70)"; echo "swap: $(tail -1 /proc/swaps)"; echo "uptime: $(cut -d" " -f1 /proc/uptime)"'
say "others: $(others | tr '\n' ' ' | cut -c1-200) pressure: $(memory_pressure | tail -1)"
[ -n "$NOSTART" ] || start "$@" >/dev/null || { say "VM did not start"; exit 1; }
say "$(grep 'SPIKE ready' $OUT)"
mkdir -p $H/runs/spike/work/.dbg; cp /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/guest/rt.py $H/runs/spike/work/.dbg/
say "net right after first boot: $(sp root "$NET" | tr '\n' ' ')"
say "mac fresh: $(fp | sed 's/.*Footprint: //;s/ (.*//')"
say "setup files: $(sp root 'echo rootfs-keep > /var/tmp/keep.txt; chmod 644 /var/tmp/keep.txt; echo ok' | head -1) $(sp 'agent /work' 'echo work-keep > /work/keep.txt; echo tmp-keep > /tmp/keep.txt; echo home-keep > /home/agent/keep.txt; curl -s -o /work/dl.html https://example.com; nohup sh -c "exec -a keep-running sleep 100000" >/dev/null 2>&1 & echo ok' | head -1)"
say "setup postgres: $(sp 'agent /work' "initdb -D /work/pg -U postgres --auth=trust >/dev/null && pg_ctl -s -D /work/pg -o '-k /tmp -h 127.0.0.1 -p 55410' -l /work/pg.log start && sleep 2 && psql -h 127.0.0.1 -p 55410 -U postgres -d postgres -qc 'create table t(a int); insert into t values (1),(2),(3)' && echo DB_UP" | tr '\n' ' ')"
say "open page: $(sp 'open https://en.wikipedia.org/wiki/Web_scraping' | head -1 | cut -c1-160)"
sleep 10
say "tabs before: $(sp 'rt tabs' '{"action":"list"}' | head -1 | cut -c1-300)"
say "cookies before: $(sp 'rt cookies' '{"action":"get"}' | head -1 | cut -c1-200)"
say "reqlog before: $(sp root "$EG python3 /work/.dbg/rt.py GET /v1/reqlog" | head -1 | cut -c1-100) ; host logs dir: $(ls $H/runs/spike/logs | tr '\n' ' ') bodies=$(ls $H/runs/spike/logs/bodies 2>/dev/null | wc -l | tr -d ' ')"
say "kept before: $(sp root "$KEEP" | tr '\n' ';')"
say "mac with page open: $(fp | sed 's/.*Footprint: //;s/ (.*//')"
for i in $(seq 1 $N); do
  mode=polite; [ $((i % 2)) = 0 ] && mode=kill
  say "=== cold restart $i ($mode)"
  say "cold: $(sp "cold $mode" | tr '\n' ';')"
  say "net right after boot: $(sp root "$NET" 800 | tr '\n' ' ')"
  say "mac after restart: $(fp | sed 's/.*Footprint: //;s/ (.*//')"
  say "kept: $(sp root "$KEEP" | tr '\n' ';')"
  say "runtime status: $(sp 'rt status' | head -1 | cut -c1-200)"
  say "tabs after (no browser yet): $(sp 'rt tabs' '{"action":"list"}' | head -1 | cut -c1-300)"
  say "agent read (starts the browser): $(sp 'rt read' '{"what":"text"}' | head -1 | cut -c1-260)"
  say "tabs after read: $(sp 'rt tabs' '{"action":"list"}' | head -1 | cut -c1-300)"
  say "cookies after: $(sp 'rt cookies' '{"action":"get"}' | head -1 | cut -c1-200)"
  say "reopen same page: $(sp 'open https://en.wikipedia.org/wiki/Web_scraping' | head -1 | cut -c1-160)"
  say "postgres restart + data: $(sp 'agent /work' "pg_ctl -s -D /work/pg -o '-k /tmp -h 127.0.0.1 -p 55410' -l /work/pg.log start && sleep 2 && psql -h 127.0.0.1 -p 55410 -U postgres -d postgres -tAc 'select count(*) from t'" | tr '\n' ' ')"
  say "reqlog after: $(sp root "$EG python3 /work/.dbg/rt.py GET /v1/reqlog" | head -1 | cut -c1-100)"
  say "mac with page open again: $(fp | sed 's/.*Footprint: //;s/ (.*//')"
  sleep 5
done
say "host: $(hostmem | tr '\n' ' ')"
stop
say done
