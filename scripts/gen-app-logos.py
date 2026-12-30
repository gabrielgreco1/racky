#!/usr/bin/env python3
"""gen-app-logos.py - leva os logos dos pipelines para o app.

Contrato
  Entrada : runtime/pipelines/logos/brands.json e os SVGs que ele cita. É a fonte única: a página web usa os mesmos arquivos.
  Saída   : Packages/RackyKit/Sources/RackyDesignSystem/
              Resources/AppLogos/<id>.svg            a versão para fundo escuro, quando há uma: o app é sempre escuro e a
                                                     versão clara não entra no pacote
              Components/DSAppBrand.generated.swift  a lista de ids, lida por DSAppLogo
            Determinístico (ordem alfabética, sem data). A pasta AppLogos é só deste script: o que sobra nela é apagado.
  Modos   : sem flags grava; --check não grava e falha se algo está defasado, faltando ou sobrando.
  Exit    : 0 sucesso; 1 --check defasado; 2 fonte inválida ou uso errado.

Para incluir uma marca: o SVG oficial em <id>.svg (e <id>-dark.svg quando ele é escuro) na pasta de entrada, a linha dela em
brands.json, este script e `python3 -m unittest tests.test_logos` em runtime/pipelines, que diz o que o app desenharia errado.
Uso: scripts/gen-app-logos.py [--check] [--root <dir>] [--help]
"""
import json
import re
import sys
import textwrap
from pathlib import Path

SOURCE = "runtime/pipelines/logos"
PACKAGE = "Packages/RackyKit/Sources/RackyDesignSystem"
FOLDER = PACKAGE + "/Resources/AppLogos"
SWIFT = PACKAGE + "/Components/DSAppBrand.generated.swift"


def fail(message):
    print(f"gen-app-logos: ERRO: {message}", file=sys.stderr)
    sys.exit(2)


def case_name(brand):
    """`aws_lambda` → `awsLambda`."""
    head, *rest = brand.split("_")
    return head + "".join(part[0].upper() + part[1:] for part in rest)


def swift(brands):
    cases = "\n".join(
        f"    case {case_name(b)}" + (f' = "{b}"' if case_name(b) != b else "") for b in brands)
    tiles = ", ".join("." + case_name(b) for b in brands if brands[b].get("tile"))
    tiles = ",\n             ".join(line.rstrip(",") for line in textwrap.wrap(tiles, 110))
    return f"""\
// GERADO por scripts/gen-app-logos.py a partir de {SOURCE}/brands.json. NÃO EDITAR.

/// As marcas com logo em `Resources/AppLogos/<id>.svg`. O valor é o id usado nos documentos das telas.
nonisolated public enum DSAppBrand: String, CaseIterable, Sendable {{
{cases}

    /// Ícone de serviço da AWS: um quadrado cheio, sem canto redondo. Ocupa a caixa do passo inteira, e ela arredonda os cantos.
    var isTile: Bool {{
        switch self {{
        case {tiles}: true
        default: false
        }}
    }}
}}
"""


def outputs(root):
    """Tudo o que deve existir no pacote: caminho → bytes."""
    source = root / SOURCE
    try:
        brands = dict(sorted(json.loads((source / "brands.json").read_text(encoding="utf-8")).items()))
        logos = {b: (source / brands[b].get("dark", brands[b]["file"])).read_bytes() for b in brands}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        fail(f"{SOURCE}/brands.json: {error!r}")
    if "app" not in brands or any(not re.fullmatch(r"[a-z][a-z0-9]*(_[a-z0-9]+)*", b) for b in brands):
        fail('todo id é em minúsculas com "_", e "app" (o desenho neutro) tem de existir')
    return {**{root / FOLDER / f"{b}.svg": data for b, data in logos.items()}, root / SWIFT: swift(brands).encode()}


def main(argv):
    root, check, args = Path(__file__).resolve().parent.parent, False, argv[1:]
    while args:
        flag = args.pop(0)
        if flag in ("-h", "--help"):
            print(__doc__)
            return 0
        if flag == "--check":
            check = True
        elif flag == "--root" and args:
            root = Path(args.pop(0)).resolve()
        else:
            print(__doc__, file=sys.stderr)
            return 2
    want = outputs(root)
    stale = [p for p, data in want.items() if not p.is_file() or p.read_bytes() != data]
    left = [p for p in sorted((root / FOLDER).glob("*")) if p not in want and p.name != ".DS_Store"]
    if check:
        wrong = [p.name for p in stale + left]
        if wrong:
            more = f" e mais {len(wrong) - 6}" if len(wrong) > 6 else ""
            print(f"gen-app-logos: defasado: {', '.join(wrong[:6])}{more} (rode scripts/gen-app-logos.py)", file=sys.stderr)
            return 1
        print(f"gen-app-logos: OK ({len(want) - 1} logos)")
        return 0
    for path in left:
        path.unlink()
    for path in stale:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(want[path])
    print(f"gen-app-logos: {len(want) - 1} logos ({len(stale)} gravados, {len(left)} apagados)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
