# settings.py - configuração do dmgbuild para o Racky.dmg (lida por `dmgbuild -s scripts/dmg/settings.py`).
#
# Contrato
#   Entrada : -D app=<Racky.app> -D background=<scripts/dmg/background.tiff> -D icon=<App/Racky.icns> (os três obrigatórios;
#             o dmgbuild não diz a este arquivo onde ele está, por isso o release.sh passa os caminhos)
#             -D format=<ULMO|ULFO|UDZO>   (padrão ULMO: lzma, abre no macOS 10.15+. Medido com o Racky.app de 128 MB:
#             ULMO 27,7 MB, ULFO 38,0 MB, UDZO zlib-9 38,9 MB; copiar o app para fora leva ~1,3 s em vez de ~0,3 s.)
#             O ícone vira o .VolumeIcon.icns do volume.
#   Efeitos : o dmgbuild cria a imagem, monta sem mostrar no Finder, escreve o .DS_Store direto (sem AppleScript, sem permissão
#             de Automação) e converte para o formato final. A janela abre sempre igual: sem barra de ferramentas, barra lateral,
#             barra de caminho ou de status; ícones de 128 pt nas posições que background.swift desenha.
#   Limite  : barra de caminho, de status e de abas também obedecem às preferências globais do Finder de quem abre (Ver ›
#             Mostrar Barra de Caminho etc.); com elas ligadas a janela perde ~100 pt embaixo. O fundo foi desenhado para isso.
#   Layout  : TEM de bater com background.swift (fundo de 680x460 pt; ícones centrados em (180, 196) e (500, 196)).
import os.path

import dmgbuild.core


# Sem o marcador (bookmark) 'pBBk' do fundo: com ele o Finder do macOS 26 mostra a janela lisa, sem fundo (medido); só com o
# alias do 'icvp', como no DMG do OpenBot, o fundo aparece. O dmgbuild só grava o pBBk se Bookmark.for_file devolver algo, e
# este arquivo roda dentro do processo dele, antes da montagem. A versão do dmgbuild é fixa (requirements.txt); se ela mudar e
# isto parar de valer, o release.sh acusa o pBBk ao conferir o DMG.
class _NoBookmark:
    @staticmethod
    def for_file(path):
        return None


if not hasattr(dmgbuild.core, "Bookmark"):
    raise RuntimeError("dmgbuild.core.Bookmark sumiu: revise scripts/dmg/settings.py para esta versão do dmgbuild")
dmgbuild.core.Bookmark = _NoBookmark


def _required(key):
    value = defines.get(key)  # noqa: F821 (defines vem do dmgbuild)
    if not value:
        raise ValueError("passe -D %s=<caminho>" % key)
    return value


_app = _required("app")
_app_name = os.path.basename(_app.rstrip("/"))

# --- volume -------------------------------------------------------------------------------------------------------------------
format = defines.get("format", "ULMO")  # noqa: F821
compression_level = 9 if format == "UDZO" else None
filesystem = "HFS+"
size = None  # o dmgbuild calcula o tamanho a partir do conteúdo
files = [_app]
symlinks = {"Applications": "/Applications"}
icon = _required("icon")
# Sem hide_extensions: ele grava com.apple.FinderInfo na raiz do Racky.app e o `codesign --verify --strict` passa a recusar o
# app copiado do DMG. O Finder já esconde o ".app" por padrão.

# --- janela -------------------------------------------------------------------------------------------------------------------
background = _required("background")
show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
sidebar_width = 0
# ((x, y), (largura, altura)) da janela inteira, em pontos: o fundo (680x460) mais os 28 pt da barra de título.
window_rect = ((200, 140), (680, 488))
default_view = "icon-view"
show_icon_preview = False
include_icon_view_settings = True
include_list_view_settings = False

arrange_by = None
grid_offset = (0, 0)
grid_spacing = 100
scroll_position = (0, 0)
label_pos = "bottom"
text_size = 13
icon_size = 128
icon_locations = {
    _app_name: (180, 196),
    "Applications": (500, 196),
}
