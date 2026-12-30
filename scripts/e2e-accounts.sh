#!/usr/bin/env bash
# e2e-accounts.sh - as contas do Claude no app construído (03 §5.1), com um `claude` de mentira.
#
# Contrato
#   Entrada : RACKY_E2E_APP=<Racky.app> (padrão build/Racky/Racky.app, de scripts/build.sh). Copia o bundle para um diretório curto em /tmp.
#   Isolamento: RACKY_HOME, RACKY_USER_HOME e RACKY_APP_SOCK temporários, daemon filho, sem Docker, GitHub, notificações nem launchd. O
#             único `claude` alcançável é scripts/e2e/fake_claude.sh. Nada do dono do Mac é lido nem escrito.
#   Prova   : com uma conta nada muda (sem chip, sem pasta, sem variável) · adicionar abre o login na pasta da conta e avisa quando entrou ·
#             um clique troca e a próxima sessão usa a conta · a escolha da pasta vence a de todo lugar · "Move this session" continua a mesma
#             conversa na outra conta · reabrir o app mantém a conta de cada sessão.
#   Saída   : exit 0 só se tudo passou; telas e relatório em EVIDENCE_DIR (padrão build/evidence/e2e-accounts). No fim encerra só o que subiu
#             e tira a cópia do LaunchServices.
# Uso: scripts/e2e-accounts.sh [--help]
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
usage() { sed -n '2,/^set -uo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; }
case "${1:-}" in -h|--help) usage; exit 0 ;; "") ;; *) usage >&2; exit 64 ;; esac
for t in jq sqlite3 ditto open; do command -v "$t" >/dev/null 2>&1 || { echo "ERRO: falta '$t' no PATH" >&2; exit 2; }; done
SRC="${RACKY_E2E_APP:-$ROOT/build/Racky/Racky.app}"
[ -d "$SRC" ] || { echo "ERRO: app não encontrado em $SRC (rode scripts/build.sh)" >&2; exit 2; }
EVIDENCE_DIR="${EVIDENCE_DIR:-$ROOT/build/evidence/e2e-accounts}"; mkdir -p "$EVIDENCE_DIR"
WORK="$(mktemp -d /private/tmp/rkacc-XXXXXX)" || exit 2
HOME_T="$WORK/h"; USER_T="$WORK/u"; SOCK="$WORK/app.sock"; APP="$WORK/i/Racky.app"; DB="$HOME_T/db/racky.sqlite"
RACKY="$APP/Contents/Helpers/racky"; LSREG=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
mkdir -p "$HOME_T" "$USER_T/.local/bin" "$USER_T/.claude/skills/demo" "$WORK/i" "$WORK/repo" "$WORK/other"; chmod 700 "$HOME_T"
cp "$ROOT/scripts/e2e/fake_claude.sh" "$USER_T/.local/bin/claude"
echo '{"model":"opus"}' > "$USER_T/.claude/settings.json"; echo demo > "$USER_T/.claude/skills/demo/SKILL.md"
echo '{"mcpServers":{"plain":{"command":"true"},"secret":{"command":"true","env":{"API_KEY":"x"}}}}' > "$USER_T/.claude.json"
REPORT="$EVIDENCE_DIR/report.txt"; : > "$REPORT"; FAILS=0

say() { echo "$*" | tee -a "$REPORT"; }
check() { local d="$1"; shift; if "$@" >/dev/null 2>&1; then say "PASS  $d"; else say "FAIL  $d"; FAILS=$((FAILS + 1)); fi; }
ctl() { "$RACKY" ctl "$@" --sock "$SOCK"; }
act() { ctl ui action "$@" 2>/dev/null | jq -r '.action.message // .error.message // empty'; }
db() { sqlite3 -cmd ".timeout 5000" "$DB" "$1" 2>/dev/null; }
wait_for() { local t="$1" i=0; shift; while ! "$@" >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt $((t * 4)) ] || return 1; sleep 0.25; done; }
has() { ctl ui tree 2>/dev/null | jq -e --arg id "$1" '[.. | objects | select(.id == $id)] | length > 0' >/dev/null; }
hasnt() { ! has "$1"; }
shot() { ctl screenshot --window --out "$EVIDENCE_DIR/$1.png" >/dev/null 2>&1 || say "note  sem captura $1"; }
screen() { act terminal.screen select "$1"; }
shows() { screen "$1" | tr -d '\n' | grep -qF -- "$2"; } # sem quebras: a linha dobra na largura do pane
type_in() { act terminal.sendText set "$(jq -cn --arg t "$1" --arg x "$2"$'\r' '{terminal:$t,text:$x}')" >/dev/null; }
account_cli() { ( cd "$1" && shift && HOME="$USER_T" RACKY_USER_HOME="$USER_T" "$RACKY" account "$@" ); }
app_pid() { pgrep -f "^$APP/Contents/MacOS/Racky" | head -1; }
session() { # pasta -> id do terminal em $TID
  local json; json="$(act session.launch set "$(jq -cn --arg c "$1" '{provider:"claude",cwd:$c,subagentComputers:"off"}')")"
  TID="$(echo "$json" | jq -r .terminalID)"; SID="$(echo "$json" | jq -r .sessionID)"
  wait_for 30 shows "$TID" "DIR="
}
launch() {
  open -g -n --env "RACKY_HOME=$HOME_T" --env "RACKY_USER_HOME=$USER_T" --env "RACKY_APP_SOCK=$SOCK" --env RACKY_AUTOMATION=1 --env RACKY_LAUNCHD=0 \
    --env RACKY_NOTIFICATIONS=fake --env RACKY_GITHUB=off --env RACKY_SKIP_ONBOARDING=1 --env RACKY_CONTROL_DEV=1 --env RACKY_MCP_NO_LAUNCH=1 \
    --env DOCKER_HOST=unix:///nonexistent "$APP"
  wait_for 40 ctl state && sleep 1
}
cleanup() {
  local pid
  for pid in $(app_pid) $(pgrep -f "rackyd .*--home $HOME_T"); do kill "$pid" 2>/dev/null; done
  sleep 1
  for pid in $(app_pid) $(pgrep -f "rackyd .*--home $HOME_T"); do kill -9 "$pid" 2>/dev/null; done
  "$LSREG" -u "$APP" >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

ditto "$SRC" "$APP" || exit 2
W="$USER_T/.claude-accounts/work"

launch || { say "FAIL  o app não subiu"; exit 1; }
session "$WORK/repo"; FIRST="$TID"; S1="$SID"
check "uma conta: a sessão roda sem CLAUDE_CONFIG_DIR" shows "$FIRST" "DIR=unset MODE=new"
check "uma conta: sem chip e sem pasta de contas" sh -c "[ ! -e '$USER_T/.claude-accounts' ]"
check "uma conta: a barra não tem o chip" hasnt statusBar.account
check "uma conta: a sessão não guarda conta" sh -c "[ -z \"\$(sqlite3 '$DB' \"SELECT 1 FROM terminal WHERE launch_spec_json LIKE '%accountID%'\")\" ]"
type_in "$FIRST" "ALPHA"; wait_for 10 shows "$FIRST" "SAVED ALPHA"
shot 1-one-account

act account.add >/dev/null; sleep 1; shot 2-settings-add
act account.add set Work >/dev/null
check "adicionar abre o login na pasta da conta" wait_for 20 test -f "$W/fake-login"
sleep 3; shot 3-signed-in
check "links: settings, skills e conversas são os da pessoa" sh -c "[ -L '$W/settings.json' ] && [ -L '$W/skills' ] && [ -L '$W/projects' ]"
check "MCP: a entrada com segredo ficou de fora" sh -c "jq -e '.mcpServers | has(\"plain\") and (has(\"secret\") | not)' '$W/.claude.json'"
act session.select select "$S1" >/dev/null
check "duas contas: o chip aparece" wait_for 10 has statusBar.account
check "a sessão de antes segue rodando na conta dela" shows "$FIRST" "DIR=unset"

act account.menu >/dev/null; sleep 1; shot 4-menu
check "login feito: a tab dele fecha e a sessão volta ao foco" sh -c "[ \"\$(sqlite3 '$DB' 'SELECT count(*) FROM tab WHERE closed_at IS NULL')\" = 1 ]"
check "a principal não tem uso a mostrar" hasnt statusBar.usage.claude
act account.use select work >/dev/null
check "trocar mostra o uso da Work" wait_for 10 has statusBar.usage.claude
check "um clique grava a conta de todo lugar" sh -c "[ \"\$(jq -r .current '$USER_T/.claude-accounts/accounts.json')\" = work ]"
check "a sessão aberta oferece mover" wait_for 10 has statusBar.account.move
sleep 2; shot 5-switched
session "$WORK/other"; SECOND="$TID"; S2="$SID"
check "a próxima sessão usa a conta escolhida" shows "$SECOND" "DIR=$W MODE=new"
type_in "$SECOND" "GAMMA"; wait_for 10 shows "$SECOND" "SAVED GAMMA"

account_cli "$WORK/repo" use default --here | tee -a "$REPORT"
session "$WORK/repo"; THIRD="$TID"; S3="$SID"
check "a escolha da pasta (racky account use --here) vence a de todo lugar" shows "$THIRD" "DIR=unset MODE=new"
type_in "$THIRD" "DELTA"; wait_for 10 shows "$THIRD" "SAVED DELTA"
account_cli "$WORK/repo" | tee -a "$REPORT"
account_cli "$WORK/repo" use --clear | tee -a "$REPORT"

act session.select select "$S1" >/dev/null; sleep 1
ID="$(db "SELECT native_conversation_id FROM terminal WHERE id='$FIRST';")"
act account.moveSession select "$FIRST" >/dev/null; has overlay.confirmMoveSession && act dialog.moveSession.confirm >/dev/null
check "mover continua a mesma conversa na outra conta" wait_for 30 shows "$FIRST" "DIR=$W MODE=resume ID=$ID LINES=1"
type_in "$FIRST" "BETA"; wait_for 10 shows "$FIRST" "SAVED BETA"
check "a conversa é um arquivo só" sh -c "[ \"\$(cat '$USER_T/.claude/projects/-e2e/$ID.jsonl' | tr '\n' ' ')\" = 'ALPHA BETA ' ]"
check "mover: nada mais a oferecer" wait_for 5 hasnt statusBar.account.move
sleep 1; shot 6-moved

act account.add set me@other.example >/dev/null
check "adicionar pelo e-mail: o login já abre com ele" wait_for 20 grep -qx me@other.example "$USER_T/.claude-accounts/me-other-example/fake-login"
check "e a conta se chama pelo e-mail" sh -c "'$RACKY' account --help >/dev/null; HOME='$USER_T' RACKY_USER_HOME='$USER_T' '$RACKY' account | grep -q 'me@other.example'"
sleep 3
act settings.openSection select agents >/dev/null; act agent.detect select claude >/dev/null; sleep 3; shot 7-settings
act account.shell >/dev/null; sleep 1; shot 8-shell-lines; act dialog.accountShell.cancel >/dev/null
check "cancelar não escreve no arquivo do shell" sh -c "[ ! -e '$USER_T/.zshrc' ]"

# As telas de lista do Settings saem em branco sem a permissão de Gravação de Tela: a referência delas é o teste settingsWithTwoAccounts.
# Troca a global para a principal e reabre: cada sessão fica onde estava.
act account.use select default >/dev/null
BEFORE="$(app_pid)"; act app.quitCompletely >/dev/null; wait_for 20 sh -c "! kill -0 $BEFORE"
for pid in $(pgrep -f "rackyd .*--home $HOME_T"); do kill "$pid" 2>/dev/null; done; sleep 1
launch || say "FAIL  o app não reabriu"
for s in "$S1" "$S2" "$S3"; do act session.select select "$s" >/dev/null; sleep 1; done
resumed() { shows "$1" "MODE=resume" || { act session.resumeStopped >/dev/null; sleep 1; shows "$1" "MODE=resume"; }; }
wait_for 20 resumed "$FIRST"; wait_for 20 resumed "$SECOND"; wait_for 20 resumed "$THIRD"
check "reabrir: a sessão movida segue na Work" shows "$FIRST" "DIR=$W MODE=resume ID=$ID"
check "reabrir: a segunda segue na Work" shows "$SECOND" "DIR=$W MODE=resume"
check "reabrir: a terceira segue na principal" shows "$THIRD" "DIR=unset MODE=resume"
shot 9-reopened
for t in "$FIRST" "$SECOND" "$THIRD"; do screen "$t" | grep -a "DIR=" >> "$REPORT"; done
say "RESULTADO: $([ "$FAILS" -eq 0 ] && echo OK || echo "$FAILS falha(s)") ($EVIDENCE_DIR)"
[ "$FAILS" -eq 0 ]
