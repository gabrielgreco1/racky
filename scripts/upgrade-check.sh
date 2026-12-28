#!/usr/bin/env bash
# upgrade-check.sh - quem já usa o Racky troca para a versão nova, e pode voltar: os mesmos dados abertos pela velha, pela nova e pela velha.
#
# Contrato
#   Entrada : $1 = Racky.app da versão que as pessoas têm, $2 = Racky.app da versão nova. EVIDENCE_DIR (padrão build/evidence/upgrade).
#   Passos  : 1 a velha nasce, com um projeto e uma sessão de terminal (a 0.3.1 não acha programa nenhum numa casa de teste) · 2 a nova abre a mesma casa: nada some, nada muda, nada
#             de pipelines nasce sozinho, e uma sessão com um agente de mentira funciona · 3 a velha abre de novo: tudo da velha e da nova está lá.
#   Segurança: casa, HOME, socket e cópias do app numa pasta temporária; nunca /Applications, nem os dados, o launchd, o ~/.claude ou o Keychain do dono. Só
#             encerra o que ela abriu.
#   Saída   : exit 0 só se tudo passou.
# Uso: scripts/upgrade-check.sh <velha/Racky.app> <nova/Racky.app>
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
case "${1:-}" in -h|--help|"") sed -n '2,/^set -uo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit 0 ;; esac
OLD="$1"; NEW="${2:?falta a versão nova}"
for t in jq sqlite3 ditto python3; do command -v "$t" >/dev/null 2>&1 || { echo "ERRO: falta '$t'" >&2; exit 2; }; done
for a in "$OLD" "$NEW"; do [ -x "$a/Contents/MacOS/Racky" ] || { echo "ERRO: sem app em $a" >&2; exit 2; }; done
EVIDENCE_DIR="${EVIDENCE_DIR:-$ROOT/build/evidence/upgrade}"; mkdir -p "$EVIDENCE_DIR"
WORK="$(mktemp -d /tmp/rkup-XXXXXX)" || exit 2   # curto: o limite do sun_path é 104 bytes
HOME_T="$WORK/h"; USER_T="$WORK/u"; REPO="$WORK/repo"; SOCK="$WORK/app.sock"; DB="$HOME_T/db/racky.sqlite"; APP=""; FAILS=0
FAKE_LOG="$EVIDENCE_DIR/fake-claude.log"; : > "$FAKE_LOG"; REPORT="$EVIDENCE_DIR/report.txt"; : > "$REPORT"
mkdir -p "$HOME_T" "$USER_T/bin" "$REPO"; chmod 700 "$HOME_T"

say() { echo "$*" | tee -a "$REPORT"; }
check() { local d="$1"; shift; if "$@" >/dev/null 2>&1; then say "  PASS  $d"; else say "  FAIL  $d"; FAILS=$((FAILS + 1)); fi; }
wait_for() { local t="$1"; shift; local i=0; while ! "$@" >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt $((t * 2)) ] || return 1; sleep 0.5; done; }
ctl() { "$APP/Contents/Helpers/racky" ctl "$@" --sock "$SOCK"; }
act_ok() { ctl ui action "$@" 2>/dev/null | jq -e '.ok == true' >/dev/null 2>&1; }
has() { ctl ui tree 2>/dev/null | jq -e --arg id "$1" '[.. | objects | select((.id // "") | startswith($id))] | length > 0' >/dev/null; }
hasnt() { ! has "$1"; }
db() { sqlite3 -cmd ".timeout 5000" "$DB" "$1" 2>/dev/null; }
count() { [ "$(db "SELECT count(*) FROM $1")" = "$2" ]; }
alive() { pgrep -f "$WORK/$1/Racky.app/Contents/MacOS/Racky" >/dev/null; }
gone() { ! alive "$1"; }
up() { [ -S "$SOCK" ] && ctl state; }

# O que não pode mudar de uma versão para a outra: toda linha que a pessoa fez, sem o que muda a cada partida (hora, processo, senhas de uma
# execução). A conversa do agente entra: retomar é voltar para a mesma.
kept() {
  python3 -I - "$DB" "$1" <<'PY'
import json, sqlite3, sys
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True); db.row_factory = sqlite3.Row
moving = ("updated", "last", "seen", "active", "opened", "ended", "exit", "status", "state", "pid", "at", "position", "geometry", "window", "run", "pty", "argv", "spec")
found = {}
for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
    if any(word in table for word in ("event", "log", "metric", "activity", "catalog", "_fts", "cache", "orchestration", "ui_state")): continue
    rows = [{k: r[k] if not isinstance(r[k], bytes) else r[k].hex() for k in r.keys() if not any(part in moving for part in k.lower().split("_")) and k[-2:] != "At"} for r in db.execute(f'SELECT * FROM "{table}"')]
    if table == "terminal":
        for r, (spec,) in zip(rows, db.execute("SELECT launch_spec_json FROM terminal")):
            told = json.loads(spec or "{}"); r["conversation"] = told.get("nativeSessionID") or told.get("resumeOf")
    found[table] = sorted(json.dumps(r, sort_keys=True, default=str) for r in rows)
json.dump(found, open(sys.argv[2], "w"), indent=1)
PY
}
# Toda linha de antes ainda está lá, igual.
same() {
  python3 -I - "$1" "$2" <<'PY'
import json, sys
was, now = (json.load(open(p)) for p in sys.argv[1:3])
lost = [f"{table}: {row[:300]}" for table, rows in was.items() for row in rows if row not in now.get(table, [])]
print("\n".join(lost), file=sys.stderr); sys.exit(bool(lost))
PY
}

start() { # nome
  APP="$WORK/$1/Racky.app"
  env -i HOME="$USER_T" PATH="/usr/bin:/bin:/usr/sbin:/sbin" USER="$USER" LOGNAME="$USER" TMPDIR="${TMPDIR:-/tmp}" SHELL=/bin/zsh \
    RACKY_HOME="$HOME_T" RACKY_USER_HOME="$USER_T" RACKY_APP_SOCK="$SOCK" RACKY_AUTOMATION=1 RACKY_LAUNCHD=0 RACKY_NOTIFICATIONS=fake RACKY_GITHUB=off \
    RACKY_MCP_NO_LAUNCH=1 DOCKER_HOST=unix:///nonexistent "$APP/Contents/MacOS/Racky" >> "$EVIDENCE_DIR/$1-stdout.txt" 2>&1 &
  check "$1: abre e responde" wait_for 60 up
}
stop() { # nome
  ctl ui action app.quitCompletely >/dev/null 2>&1; sleep 1
  has dialog && ctl ui action dialog.quitNow >/dev/null 2>&1
  check "$1: fecha" wait_for 30 gone "$1"
}
session() { # texto, perfil
  local before; before="$(db 'SELECT count(*) FROM terminal')"
  wait_for 15 act_ok session.new; wait_for 15 has overlay.composer; sleep 1
  act_ok composer.setWhere select mainCheckout; act_ok composer.setProfile select "$2"; act_ok composer.setPrompt set "$1"; act_ok composer.submit
  check "sessão nova: $1" wait_for 30 count terminal $((before + 1))
}

cleanup() {
  local pid
  for pid in $(pgrep -f "$WORK/"); do kill "$pid" 2>/dev/null; done; sleep 1
  for pid in $(pgrep -f "$WORK/"); do kill -9 "$pid" 2>/dev/null; done
  rm -rf "${WORK:?}"
  say "RESULTADO: $([ "$FAILS" -eq 0 ] && echo OK || echo "$FAILS falha(s)") (evidência: $EVIDENCE_DIR)"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

for one in velha nova; do mkdir "$WORK/$one"; done
ditto "$OLD" "$WORK/velha/Racky.app"; ditto "$NEW" "$WORK/nova/Racky.app"
printf '#!/bin/sh\nexport FAKE_CLAUDE_LOG='"'%s'"' FAKE_APP_SOCK='"'%s'"' FAKE_COMPUTER=ci1\nexec /usr/bin/python3 '"'%s'"' "$@"\n' "$FAKE_LOG" "$SOCK" "$ROOT/scripts/clean-install/fake-claude.py" > "$USER_T/bin/claude"
chmod +x "$USER_T/bin/claude"
CLAUDE=A0000000-0000-4000-8000-000000000001; SHELL_=A0000000-0000-4000-8000-000000000005
( cd "$REPO" && git init -q && echo teste > README.md && git add . && git -c user.email=ci@racky.local -c user.name=ci commit -qm init )
for one in velha nova; do say "$one: $(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$WORK/$one/Racky.app/Contents/Info.plist") ($(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$WORK/$one/Racky.app/Contents/Info.plist"))"; done

say "== 1. quem já usa"
start velha
check "o onboarding abre" wait_for 30 has onboarding
act_ok onboarding.done; check "projeto criado" act_ok project.add set "$REPO"
sleep 2; session "antes da troca" "$SHELL_"
sleep 3; ctl screenshot --window --out "$EVIDENCE_DIR/1-velha.png" >/dev/null 2>&1
stop velha
kept "$EVIDENCE_DIR/1-velha.json"; SESSIONS="$(db 'SELECT count(*) FROM session')"
check "a velha deixou o que comparar" sh -c "[ '$SESSIONS' -ge 1 ]"
( cd "$HOME_T" && find . -type f | sort ) > "$EVIDENCE_DIR/1-files.txt"

say "== 2. a versão nova na mesma casa"
start nova; sleep 5
check "não mostra o onboarding de novo" hasnt onboarding
check "não diz que o Racky caiu" hasnt dialog.crash
kept "$EVIDENCE_DIR/2-nova.json"
check "nada do que a pessoa tinha sumiu nem mudou" same "$EVIDENCE_DIR/1-velha.json" "$EVIDENCE_DIR/2-nova.json"
check "nenhuma pasta de pipelines nasceu sozinha" test ! -e "$HOME_T/pipelines"
check "nenhum Python ligado" sh -c "! pgrep -f '$WORK/.*start.py'"
ctl screenshot --window --out "$EVIDENCE_DIR/2-nova.png" >/dev/null 2>&1
check "o agente achado é o de mentira" wait_for 30 grep -q "^probe" "$FAKE_LOG"
grep -q "^probe" "$FAKE_LOG" || { say "ABORTADO: nenhuma sessão de agente foi lançada"; exit 3; }
session "depois da troca" "$CLAUDE"
check "o agente subiu na nova" wait_for 30 grep -q "session start" "$FAKE_LOG"; sleep 2
stop nova
kept "$EVIDENCE_DIR/2-fim.json"

say "== 3. de volta para a velha"
start velha; sleep 5
check "não mostra o onboarding de novo" hasnt onboarding
kept "$EVIDENCE_DIR/3-velha.json"
check "tudo que foi feito nas duas está lá" same "$EVIDENCE_DIR/2-fim.json" "$EVIDENCE_DIR/3-velha.json"
session "de volta" "$SHELL_"
ctl screenshot --window --out "$EVIDENCE_DIR/3-velha.png" >/dev/null 2>&1
stop velha
check "o banco está inteiro" sh -c "[ \"\$(sqlite3 '$DB' 'PRAGMA integrity_check')\" = ok ]"
exit $((FAILS > 0))
