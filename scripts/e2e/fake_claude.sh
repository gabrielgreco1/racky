#!/bin/sh
# Claude de mentira do scripts/e2e-accounts.sh: diz a pasta de conta que recebeu, guarda a conversa em `projects/` como o de verdade e
# "loga" escrevendo um arquivo na própria pasta. Nenhuma rede, nenhum Keychain.
dir="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
case "$1 $2" in
  "--version "*) echo "2.1.358 (Claude Code)"; exit 0 ;;
  "--help "*) exit 1 ;;
  "auth status")
    if [ -f "$dir/fake-login" ]; then printf '{"loggedIn":true,"authMethod":"claude.ai","email":"%s","subscriptionType":"max"}\n' "$(cat "$dir/fake-login")"
    else echo '{"loggedIn":false,"authMethod":"none"}'; fi
    exit 0 ;;
  "auth login") mkdir -p "$dir"; who="$(basename "$dir")@example.com"; [ "$3" = --email ] && who="$4"; echo "$who" > "$dir/fake-login"; echo "LOGIN DIR=${CLAUDE_CONFIG_DIR-unset}"; sleep 1; exit 0 ;;
esac
id=""; mode=new; previous=""
for arg in "$@"; do
  case "$previous" in --session-id) id="$arg" ;; --resume) id="$arg"; mode=resume ;; esac
  [ "$arg" = "/usage" ] && { printf '%s\n' '{"type":"result","result":"Current session: 37% used\nCurrent week (all models): 12% used"}'; exit 0; }
  previous="$arg"
done
file="$dir/projects/-e2e/$id.jsonl"
if [ "$mode" = resume ] && [ ! -f "$file" ]; then echo "No conversation found with session ID: $id"; exit 1; fi
mkdir -p "$dir/projects/-e2e"
echo "DIR=${CLAUDE_CONFIG_DIR-unset} MODE=$mode ID=$id LINES=$([ -f "$file" ] && wc -l < "$file" | tr -d ' ' || echo 0)"
while IFS= read -r line; do echo "$line" >> "$file"; echo "SAVED $line"; done
