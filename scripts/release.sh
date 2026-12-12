#!/usr/bin/env bash
# release.sh - gera o Racky.dmg para distribuição (app em Release, assinado, verificado, DMG com janela desenhada e atalho para Applications). NÃO publica.
#
# Contrato
#   Entrada : versão semântica (ex.: 0.2.0, 1.0.0-rc1). Env: RACKY_SIGN_IDENTITY (nome do certificado, p.ex. "Developer ID Application: ...";
#             padrão "-" = ad-hoc), RACKY_NOTARY_PROFILE (perfil do `xcrun notarytool store-credentials`; sem ele a notarização é PULADA),
#             RACKY_BUILD_NUMBER (CFBundleVersion; padrão contagem de commits), RACKY_RELEASE_DIR (padrão build/release),
#             RACKY_REPO (padrão gabrielgreco1/racky; só aparece no comando impresso), RACKY_DMG_FORMAT (ULMO padrão, ULFO ou UDZO),
#             RACKY_DMG_VENV (venv do dmgbuild; padrão .tools/dmgbuild-venv), RACKY_DMG_PLAIN=1 (DMG simples, sem a janela desenhada).
#   Efeitos : scripts/build.sh (Release arm64, o runtime sem Docker só existe em Apple silicon) com CFBundleShortVersionString=<versão>,
#             hardened runtime e o entitlement de virtualização (App/Racky.entitlements); `codesign --verify --deep --strict`; confere
#             versão, entitlement e que o manifesto do runtime embutido já aponta para uma release (scripts/vz/stage-release.sh);
#             cria <RELEASE_DIR>/Racky.dmg (volume "Racky <versão>": app + atalho /Applications) e Racky.dmg.sha256. Com Developer ID
#             usa carimbo de tempo seguro e assina o DMG. Notariza e grampeia (stapler) se RACKY_NOTARY_PROFILE estiver definido.
#   Janela  : o dmgbuild (Python; scripts/dmg/requirements.txt, fixado por hash) escreve o .DS_Store direto, sem Finder nem AppleScript:
#             janela de tamanho fixo sem barras, fundo scripts/dmg/background.tiff (commitado; refaça com
#             `swift scripts/dmg/background.swift`), ícones de 128 pt (scripts/dmg/settings.py) e ícone do volume. Cria ou reaproveita a
#             venv com /usr/bin/python3 (vem com as Command Line Tools); na primeira vez baixa os pacotes do PyPI. Sem python3, sem
#             rede ou com o dmgbuild falhando, AVISA e gera o DMG simples de antes (hdiutil, mesma compressão), que funciona igual.
#   Saída   : imprime o comando `gh release create v<versão> ...` (NÃO é executado). Sem push, sem upload, sem /Applications.
#   Aviso   : ad-hoc só serve para testar: o Gatekeeper pede "Abrir Mesmo Assim" (Ajustes › Privacidade e Segurança) e o daemon aceita
#             peers por uid (-DRACKY_ALLOW_ADHOC_PEERS, veja build.sh). Para distribuir de verdade, use Developer ID + notarização.
# Uso: scripts/release.sh <versão> [--skip-build] [--allow-placeholder-runtime] [--help]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; }
fail() { echo "ERRO: $*" >&2; exit 1; }

VERSION=""; SKIP_BUILD=0; ALLOW_PLACEHOLDER=0
for arg in "$@"; do
  case "$arg" in
    -h|--help) usage; exit 0 ;;
    --skip-build) SKIP_BUILD=1 ;;
    --allow-placeholder-runtime) ALLOW_PLACEHOLDER=1 ;;
    -*) usage >&2; exit 2 ;;
    *) VERSION="$arg" ;;
  esac
done
[ -n "$VERSION" ] || { usage >&2; exit 2; }
echo "$VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$' || fail "versão inválida: $VERSION (esperado 1.2.3 ou 1.2.3-rc1)"
[ "$(uname -m)" = arm64 ] || fail "este script constrói para Apple silicon (arm64); rode num Mac M-series"

export DEVELOPER_DIR="${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}"
REL="${RACKY_RELEASE_DIR:-$ROOT/build/release}"
REPO="${RACKY_REPO:-gabrielgreco1/racky}"
IDENTITY="${RACKY_SIGN_IDENTITY:--}"
BUILD_OUT="$REL/build"
APP="$BUILD_OUT/Racky.app"
DMG="$REL/Racky.dmg"
mkdir -p "$REL"

# O manifesto do runtime vai DENTRO do app: com placeholders, o primeiro computador de quem baixou o DMG não teria de onde baixar.
MANIFEST="$ROOT/runtime/vz-manifest.json"
if grep -Eq 'PLACEHOLDER|"version": *"unpublished"' "$MANIFEST"; then
  if [ "$ALLOW_PLACEHOLDER" = 1 ]; then echo "AVISO: runtime/vz-manifest.json ainda tem placeholders (--allow-placeholder-runtime)." >&2
  else fail "runtime/vz-manifest.json tem placeholders. Rode scripts/vz/fetch-kernel.sh, scripts/vz/build-image.sh e scripts/vz/stage-release.sh, publique a release runtime-* e commite o manifesto."; fi
fi

if [ "$SKIP_BUILD" = 0 ]; then
  echo "release: build $VERSION (assinatura: $([ "$IDENTITY" = - ] && echo ad-hoc || echo "$IDENTITY"))"
  export RACKY_SIGN_IDENTITY="$IDENTITY"
  export RACKY_MARKETING_VERSION="$VERSION"
  export RACKY_BUILD_DIR="$BUILD_OUT"
  if [ "$IDENTITY" != "-" ]; then export RACKY_SIGN_TIMESTAMP=1; fi
  "$ROOT/scripts/build.sh"
fi
[ -d "$APP" ] || fail "app não encontrado em $APP"
PLIST="$APP/Contents/Info.plist"

# --- verificações do bundle ---------------------------------------------------------------------------------------------------
GOT_VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$PLIST")"
GOT_BUILD="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$PLIST")"
[ "$GOT_VERSION" = "$VERSION" ] || fail "CFBundleShortVersionString é '$GOT_VERSION', esperado '$VERSION'"
echo "release: CFBundleShortVersionString=$GOT_VERSION CFBundleVersion=$GOT_BUILD"
lipo -archs "$APP/Contents/MacOS/Racky" | grep -qw arm64 || fail "o executável do app não tem arm64 (o runtime nativo só roda em Apple silicon)"
echo "release: arquiteturas: $(lipo -archs "$APP/Contents/MacOS/Racky")"
codesign --verify --deep --strict --verbose=2 "$APP" || fail "codesign --verify --deep --strict falhou"
codesign -d --entitlements - "$APP" 2>/dev/null | grep -q 'com.apple.security.virtualization' || fail "o app não tem o entitlement com.apple.security.virtualization"
FLAGS="$(codesign -dv "$APP" 2>&1 | grep -E '^CodeDirectory' || true)"
echo "$FLAGS" | grep -q 'runtime' || fail "hardened runtime ausente na assinatura do app ($FLAGS)"
echo "release: assinatura verificada (--deep --strict), hardened runtime e entitlement de virtualização presentes"
cmp -s "$MANIFEST" "$APP/Contents/Resources/runtime/vz-manifest.json" || fail "o manifesto dentro do app difere de runtime/vz-manifest.json (rebuild sem --skip-build)"

# --- DMG ----------------------------------------------------------------------------------------------------------------------
# O nome do volume leva a versão (é o título da janela e o nome em /Volumes), como "Racky 0.3.0".
VOLNAME="Racky $GOT_VERSION"
FORMAT="${RACKY_DMG_FORMAT:-ULMO}"
case "$FORMAT" in ULMO|ULFO|UDZO) ;; *) fail "RACKY_DMG_FORMAT inválido: $FORMAT (use ULMO, ULFO ou UDZO)" ;; esac
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/racky-dmg.XXXXXX")"
trap 'hdiutil detach "$STAGE/check" -quiet >/dev/null 2>&1 || true; rm -rf "$STAGE"' EXIT
rm -f "$DMG" "$DMG.sha256"

# venv do dmgbuild: criada uma vez e reaproveitada; refeita se os pins de requirements.txt mudarem.
dmgbuild_venv() {
  local venv="${RACKY_DMG_VENV:-$ROOT/.tools/dmgbuild-venv}" req="$ROOT/scripts/dmg/requirements.txt"
  if [ -x "$venv/bin/dmgbuild" ] && cmp -s "$req" "$venv/requirements.txt"; then echo "$venv"; return 0; fi
  [ -x /usr/bin/python3 ] && /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null || return 1
  echo "release: preparando o dmgbuild em ${venv#$ROOT/} (só na primeira vez)" >&2
  rm -rf "$venv"
  /usr/bin/python3 -m venv "$venv" >&2 || return 1
  "$venv/bin/python3" -m pip install -q --disable-pip-version-check --require-hashes --only-binary :all: -r "$req" >&2 || { rm -rf "$venv"; return 1; }
  cp "$req" "$venv/requirements.txt"
  echo "$venv"
}

LAYOUT=plain
if [ "${RACKY_DMG_PLAIN:-0}" != 1 ]; then
  if VENV="$(dmgbuild_venv)"; then
    echo "release: DMG com janela desenhada (dmgbuild, $FORMAT)"
    if "$VENV/bin/dmgbuild" -s "$ROOT/scripts/dmg/settings.py" \
        -D app="$APP" -D background="$ROOT/scripts/dmg/background.tiff" -D icon="$ROOT/App/Racky.icns" -D format="$FORMAT" \
        "$VOLNAME" "$DMG" > "$STAGE/dmgbuild.log" 2>&1; then
      LAYOUT=dmgbuild
    else
      sed 's/^/  dmgbuild: /' "$STAGE/dmgbuild.log" >&2
      rm -f "$DMG"
      echo "AVISO: o dmgbuild falhou; o DMG sai simples (sem fundo nem posições), mas instala igual." >&2
    fi
  else
    echo "AVISO: não deu para preparar o dmgbuild (/usr/bin/python3 >= 3.8 e acesso ao PyPI na primeira vez); o DMG sai simples (sem fundo nem posições), mas instala igual." >&2
  fi
fi
if [ "$LAYOUT" = plain ]; then
  ditto "$APP" "$STAGE/root/Racky.app"
  ln -s /Applications "$STAGE/root/Applications"
  IMAGEKEY=(); [ "$FORMAT" = UDZO ] && IMAGEKEY=(-imagekey zlib-level=9)
  hdiutil create -srcfolder "$STAGE/root" -volname "$VOLNAME" -fs HFS+ -format "$FORMAT" ${IMAGEKEY[@]+"${IMAGEKEY[@]}"} -ov "$DMG" >/dev/null
fi
# O DMG tem de trazer o app e o atalho, seja qual for o caminho (é o que site/install.sh e scripts/clean-install.sh esperam).
CHECK="$STAGE/check"; mkdir "$CHECK"
hdiutil attach "$DMG" -nobrowse -readonly -noautoopen -mountpoint "$CHECK" >/dev/null || fail "não consegui montar $DMG para conferir"
OK=1
[ -d "$CHECK/Racky.app" ] && [ "$(readlink "$CHECK/Applications")" = /Applications ] || OK=0
cmp -s "$APP/Contents/Info.plist" "$CHECK/Racky.app/Contents/Info.plist" || OK=0
codesign --verify --deep --strict "$CHECK/Racky.app" 2>/dev/null || OK=0
# Janela desenhada: fundo e ícone do volume presentes, fundo por alias e SEM o bookmark pBBk (com ele o Finder do macOS 26
# mostra a janela lisa; scripts/dmg/settings.py o desliga).
LAYOUT_OK=1
if [ "$LAYOUT" = dmgbuild ]; then
  [ -f "$CHECK/.background.tiff" ] && [ -f "$CHECK/.VolumeIcon.icns" ] || LAYOUT_OK=0
  "$VENV/bin/python3" -I -c '
import sys
from ds_store import DSStore
with DSStore.open(sys.argv[1] + "/.DS_Store", "r") as d:
    codes = {e.code for e in d if e.filename == "."}
    ok = b"icvp" in codes and b"pBBk" not in codes and d["."]["icvp"].get("backgroundType") == 2
sys.exit(0 if ok else 1)' "$CHECK" || LAYOUT_OK=0
fi
hdiutil detach "$CHECK" -quiet || hdiutil detach "$CHECK" -force -quiet || true
[ "$OK" = 1 ] || fail "o DMG não tem Racky.app (igual ao construído, com assinatura válida) e o atalho Applications -> /Applications"
[ "$LAYOUT_OK" = 1 ] || fail "o .DS_Store do DMG não tem o fundo como o Finder do macOS 26 exige (icvp com fundo, sem pBBk); veja scripts/dmg/settings.py"
echo "release: DMG ($LAYOUT, $FORMAT) com Racky.app e o atalho para Applications"
if [ "$IDENTITY" != "-" ]; then
  codesign --force --timestamp --sign "$IDENTITY" "$DMG"
fi
hdiutil verify "$DMG" >/dev/null || fail "hdiutil verify falhou"

# --- notarização (só com RACKY_NOTARY_PROFILE) --------------------------------------------------------------------------------
if [ -n "${RACKY_NOTARY_PROFILE:-}" ]; then
  [ "$IDENTITY" != "-" ] || fail "RACKY_NOTARY_PROFILE exige uma identidade Developer ID em RACKY_SIGN_IDENTITY"
  echo "release: notarizando (perfil $RACKY_NOTARY_PROFILE; leva alguns minutos)"
  xcrun notarytool submit "$DMG" --keychain-profile "$RACKY_NOTARY_PROFILE" --wait
  xcrun stapler staple "$DMG"
  xcrun stapler validate "$DMG"
else
  echo "release: notarização PULADA (defina RACKY_NOTARY_PROFILE para notarizar; sem ela o Gatekeeper pede 'Abrir Mesmo Assim')"
fi

( cd "$REL" && shasum -a 256 Racky.dmg > Racky.dmg.sha256 )
SIZE="$(stat -f %z "$DMG")"
echo "release: OK -> $DMG ($SIZE bytes)"
cat "$DMG.sha256"

# "Latest" precisa ser sempre a release do APP: o site, o README e o install.sh baixam de releases/latest/download/Racky.dmg.
# Uma release do runtime publicada depois roubaria o rótulo (e o link viraria 404), por isso aqui é --latest e lá --latest=false.
PRERELEASE=" --latest"
case "$VERSION" in *-*) PRERELEASE=" --prerelease" ;; esac

cat <<EOF

# ---------------------------------------------------------------------------------------------------------
# NADA DISTO FOI EXECUTADO. Antes: a release do runtime (runtime-*) precisa existir no GitHub (scripts/vz/stage-release.sh).
# Para publicar o app (você roda):
# ---------------------------------------------------------------------------------------------------------
gh release create "v$VERSION" "$DMG" "$DMG.sha256" "$ROOT/site/install.sh" --repo "$REPO" --title "Racky $VERSION" --generate-notes$PRERELEASE
EOF
