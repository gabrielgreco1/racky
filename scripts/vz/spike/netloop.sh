#!/bin/bash
# netloop.sh <rótulo> <n>: n reinícios a frio seguidos (secos), e logo depois de cada boot uma conexão direta (uid egress) e uma pelo
# proxy (uid agent), para pegar o boot em que a rede fica ~60 s sem funcionar. Antes: um cookie com mais de 30 s sobrevive ao reinício?
. /private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep/lib.sh
L="$1"; N="$2"; shift; shift
LOG=$S/run-$L.log; : > $LOG
say() { echo "[$(date +%T)] $*" | tee -a $LOG; }
EG='setpriv --reuid=10003 --regid=10003 --clear-groups'
NET='echo "neigh: $(ip neigh show | tr "\n" ";")"; '"$EG"' curl -s --noproxy "*" -m 75 -o /dev/null -w "direct: code=%{http_code} dns=%{time_namelookup} connect=%{time_connect} total=%{time_total} err=%{errormsg}\n" https://example.com; echo "neigh after: $(ip neigh show | tr "\n" ";")"'
PROXY='curl -s -m 75 -o /dev/null -w "proxy: code=%{http_code} connect=%{time_connect} total=%{time_total} err=%{errormsg}\n" https://example.com'
say "others: $(others | tr '\n' ' ' | cut -c1-200) pressure: $(memory_pressure | tail -1)"
start "$@" >/dev/null || { say "VM did not start"; exit 1; }
say "$(grep 'SPIKE ready' $OUT)"
say "first boot: $(sp root "$NET" 800 | tr '\n' ' ' | cut -c1-400) $(sp 'agent /work' "$PROXY" 800 | head -1)"
say "open page: $(sp 'open https://en.wikipedia.org/wiki/Web_scraping' | head -1 | cut -c1-120)"
sleep 45
say "cookies before (page open 45 s): $(sp 'rt cookies' '{"action":"get"}' | head -1 | grep -o '"name":"[^"]*"' | tr '\n' ' ')"
say "cold polite: $(sp 'cold polite' | tr '\n' ';' | cut -c1-300)"
say "cookies after the restart: $(sp 'rt cookies' '{"action":"get"}' | head -1 | grep -o '"name":"[^"]*"' | tr '\n' ' ')"
say "tabs after the restart: $(sp 'rt tabs' '{"action":"list"}' | head -1 | cut -c1-200)"
slow=0
for i in $(seq 1 $N); do
  c=$(sp 'cold kill' | tr '\n' ';')
  d=$(sp root "$NET" 800 | tr '\n' ' ')
  p=$(sp 'agent /work' "$PROXY" 800 | head -1)
  say "boot $i: $(echo "$c" | grep -o 'control_api_answers_at [0-9]*ms') | $(echo "$d" | grep -o 'direct: .*err=[^ ]*') | $p"
  t=$(echo "$d" | grep -o 'total=[0-9.]*' | cut -d= -f2)
  if [ "$(echo "${t:-0} > 3" | bc)" = 1 ] || echo "$d $p" | grep -q "code=000"; then
    slow=$((slow+1))
    say "   SLOW/FAILED boot $i. guest: $(sp root 'ip -brief addr; ip route; ip neigh; cat /proc/sys/net/ipv6/conf/all/disable_ipv6; cat /etc/resolv.conf' | tr '\n' ';' | cut -c1-500)"
    say "   host: $(arp -an 2>/dev/null | grep -E '192\.168\.6[0-9]\.' | tr '\n' ';' | cut -c1-400) $(ifconfig 2>/dev/null | grep -E '^bridge|^vmenet' | tr '\n' ' ')"
    say "   retry: $(sp root "$NET" 800 | tr '\n' ' ' | cut -c1-300)"
  fi
done
say "slow or failed boots: $slow of $N"
stop
say done
