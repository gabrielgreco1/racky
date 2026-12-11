# Spike de dormir/acordar: funções de medição no Mac e comandos ao racky-vz-selftest --sleep-spike.
S=/private/tmp/claude-501/s/342835850395/scratchpad/spike-vm-sleep
R=/Users/gabrielgreco/orca/racky/.claude/worktrees/agent-a8bf4a074d628a2f3
BIN="$R/Packages/RackyKit/.build/debug/racky-vz-selftest"
HN=${HN:-home2}
H=$S/$HN
OUT=$S/vm-$HN.out
MAN=$S/assets/vz-manifest.json
sign() { codesign --force --sign - --entitlements "$R/App/Racky.entitlements" --identifier app.racky.vz-selftest "$BIN" 2>/dev/null; }
vmpids() { for f in "$H"/vz/store/containers/*/rootfs.ext4; do [ -e "$f" ] && /usr/sbin/lsof -t -- "$f" 2>/dev/null; done | sort -u; }
# footprint do processo da VM (phys_footprint), ou "no-vm-process"
fp() { local p; p=$(vmpids); [ -z "$p" ] && { echo "no-vm-process"; return; }; for q in $p; do /usr/bin/footprint -p "$q" 2>/dev/null | grep -m1 'Footprint:' | sed "s/^/pid $q /"; done; }
fpfull() { for q in $(vmpids); do /usr/bin/footprint -p "$q" 2>/dev/null | grep -E "Footprint:|TOTAL|VM_ALLOCATE|Reclaimable|Dirty|Swapped" | tr -s ' ' | tr '\n' ';'; echo; done; }
hostmem() { vm_stat | awk '/Pages free|Pages active|Pages inactive|Pages speculative|Pages wired|Pages purgeable|occupied by compressor|stored in compressor|Pageouts|Swapouts/ {gsub(/\./,"",$NF); printf "%s=%dMB ", $0 ~ /compressor/ ? ($0 ~ /stored/ ? "stored_in_compressor" : "compressor") : $2$3, $NF*16384/1048576}'; echo; memory_pressure | tail -1; sysctl -n vm.swapusage; }
# sp <verbo e argumento> [corpo]: manda um comando e imprime a resposta
N=0
sp() { local n; n=$(date +%s%N | cut -c1-16); local d="$H/spike-cmd"; printf '%s\n%s\n' "$1" "${2:-}" > "$d/$n.tmp"; mv "$d/$n.tmp" "$d/$n.cmd"
  for i in $(seq 1 ${3:-3000}); do [ -f "$d/$n.out" ] && { cat "$d/$n.out"; rm -f "$d/$n.out"; return 0; }; sleep 0.1; done; echo "sp: no answer"; return 1; }
others() { pgrep -fl 'racky-vz-selftest' | grep -v "$R" ; pgrep -f 'Virtualization.VirtualMachine' | wc -l | tr -d ' '; }
start() { # start [env...]: sobe o computador do spike em segundo plano e espera o "SPIKE ready"
  sign; rm -rf "$H/runs" "$H/spike-cmd"; : > $OUT
  env RACKY_VZ_DEV_SLEEP_SPIKE=1 RACKY_VZ_DEV_BALLOON_LOG=1 RACKY_HOME="$H" "$@" "$BIN" --home "$H" --manifest "$MAN" --sleep-spike > $OUT 2>&1 &
  echo $! > $S/vm-$HN.pid
  for i in $(seq 1 600); do grep -q "SPIKE ready" $OUT && return 0; kill -0 $(cat $S/vm-$HN.pid) 2>/dev/null || { echo "selftest died"; tail -20 $OUT; return 1; }; sleep 0.5; done; echo "timeout"; return 1; }
stop() { sp quit "" 600 >/dev/null; sleep 2; kill $(cat $S/vm-$HN.pid) 2>/dev/null; sleep 1; for p in $(vmpids); do kill -9 $p 2>/dev/null; done; }
