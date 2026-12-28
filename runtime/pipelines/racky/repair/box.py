"""Os arquivos que passam de um papel para o outro no conserto na nuvem, e o que se confere em cada um.

O pensador vê `pipeline/...`, com os conectores do Racky em `pipeline/connectors/<app>/` como numa pasta de verdade, e devolve só o que mudou. O caminho e o
tamanho de tudo que ele escreve são conferidos aqui, por ele e de novo por quem recebe: do outro lado pode estar um modelo que obedeceu a uma página.
"""

from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from collections.abc import Mapping
from pathlib import Path

from racky.places import package
from racky.repair.locks import LIBRARY, OURS, READY

EVIDENCE, GUIDE, SAYS = "evidence/", "REPAIR.md", "SAYS.md"
PAST = "evidence/past.json"            # o que o juiz lê; para o pensador são as mesmas linhas, sem jeito de ler
LARGEST, WHOLE = 200 * 1024, 2 * 1024 * 1024
MOST = 200                             # arquivos mudados
SAID = 500                             # letras do que a pessoa lê
_NAME = re.compile(r"[\w.@+-]+(/[\w.@+-]+)*", re.ASCII)

_LINK = re.compile(r"\S*(?:://|www\.|@[\w-]+\.)\S*", re.IGNORECASE)

Files = Mapping[str, bytes]


class Bad(ValueError):
    """Um arquivo que não entra. O texto diz por quê a quem o escreveu."""


def key(kind: str, id: str, number: int = 0) -> str:
    """O nome de cada arquivo de um conserto, igual para os três papéis. `verdict` é do juiz, e só dele vem um sim; `no` é a recusa do motor, que nem chegou
    ao juiz."""
    return {"in": f"repair/in/{id}.zip", "tried": f"repair/tried/{id}/{number}.zip", "verdict": f"repair/verdict/{id}/{number}.json",
            "began": f"repair/tried/{id}/began", "done": f"repair/done/{id}.json", "no": f"repair/in/{id}/{number}.json",
            "published": f"repair/tried/{id}/{number}.published.json"}[kind]


def place(path: object) -> str:
    """O caminho como ele é guardado, se cabe em `pipeline/` ou `evidence/`."""
    if not isinstance(path, str) or len(path) > 300 or not _NAME.fullmatch(path) or {".", ".."}.intersection(path.split("/")) \
            or not path.startswith((OURS, EVIDENCE)):
        raise Bad("Only files in pipeline/ and evidence/ are here, like pipeline/steps/clean.py.")
    return path


def fits(changed: Files) -> None:
    """Lança `Bad` se o que mudou não cabe num conserto."""
    for name, data in changed.items():
        if not place(name).startswith(OURS) or name.startswith(READY):
            raise Bad("A repair writes only in pipeline/.")
        if len(data) > LARGEST:
            raise Bad(f"{name} is larger than 200 KB.")
    if sum(map(len, changed.values())) > WHOLE or len(changed) > MOST:
        raise Bad("This changes more than 2 MB. A repair changes only what broke.")


# O pacote --------------------------------------------------------------------------------------------------------------------------------
def opened(data: bytes, most: int = package.MAX * 2) -> dict[str, bytes]:
    """`most`: bytes abertos. O tamanho que o zip diz ter não é acreditado: 1 MB fechado vira 1 GB aberto."""
    found, left = {}, most
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for entry in archive.infolist():
                with archive.open(entry) as file:
                    found[entry.filename] = file.read(left + 1)
                left -= len(found[entry.filename])
                if left < 0:
                    raise Bad("This is too big.")
    except (zipfile.BadZipFile, OSError, EOFError, NotImplementedError, RuntimeError) as error:
        raise Bad(f"This is not a whole package: {type(error).__name__}.") from None
    return found


def running(whole: Files) -> dict[str, bytes]:
    """Só o pacote que está rodando, de tudo que veio em `repair/in/`."""
    return {name: data for name, data in whole.items() if name != GUIDE and not name.startswith(EVIDENCE)}


def shown(whole: Files) -> dict[str, bytes]:
    """O que o pensador vê: o código do pipeline e a prova. Nem o motor, nem os pacotes de fora."""
    code = {_seen(name): data for name, data in whole.items() if name.startswith((OURS, LIBRARY)) and not name.startswith(READY)}
    return {**code, **{name: data for name, data in whole.items() if name.startswith(EVIDENCE) and name != PAST}}


def tried(data: bytes) -> tuple[dict[str, bytes], str]:
    """(o que mudou, o que ele diz à pessoa), conferidos."""
    found = opened(data, WHOLE + 64 * 1024)
    says = said(found.pop(SAYS, b"").decode("utf-8", "replace"))
    fits(found)
    return found, says


def merged(base: Files, changed: Files) -> dict[str, bytes]:
    """O pacote com o conserto. Um conector do Racky muda no lugar dele, a não ser que o pipeline tenha o seu."""
    shipped = {name.removeprefix(LIBRARY).partition("/")[0] for name in base if name.startswith(LIBRARY)}
    own = {name.split("/")[2] for name in base if name.startswith(f"{OURS}connectors/") and name.endswith("/connector.json")}
    done = dict(base)
    for name, data in changed.items():
        parts = name.split("/")
        app = parts[2] if parts[1] == "connectors" and len(parts) > 3 else ""
        done[f"{LIBRARY}{'/'.join(parts[2:])}" if app in shipped - own else name] = data
    return done


def spread(content: Files, folder: Path) -> None:
    """A pasta do pipeline como o motor a abre: os conectores do Racky ficam em `connectors/`, junto dos dele."""
    for name, data in content.items():
        if name.startswith((OURS, LIBRARY)):
            if {"", ".", ".."}.intersection(name.split("/")):
                raise Bad(f"This has a file outside of its folder: {short(name, 80)}")
            path = folder / _seen(name).removeprefix(OURS)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)


def _seen(name: str) -> str:
    return f"{OURS}connectors/{name.removeprefix(LIBRARY)}" if name.startswith(LIBRARY) else name


# O que aparece na tela -------------------------------------------------------------------------------------------------------------------
def visible(text: str) -> str:
    """Escreve por extenso todo caractere que não se vê: um deles pode esconder o que a frase diz."""
    return "".join(f"\\u{ord(one):04x}" if one not in "\n\t" and unicodedata.category(one) in ("Cc", "Cf", "Co", "Cs", "Zl", "Zp") else one for one in text)


def short(text: str, most: int) -> str:
    line = " ".join(visible(text).split())
    return line if len(line) <= most else line[:most - 1].rstrip() + "…"


def said(text: str) -> str:
    """Uma frase do modelo para a pessoa. Sem endereço nenhum: uma página pode convencê-lo a mandar a pessoa a outra."""
    return short(_LINK.sub("(an address)", visible(text[:4000])), SAID)


def many(number: int, one: str, more: str = "") -> str:
    """1 row, 1,291 rows"""
    return f"{number:,} {one if number == 1 else more or one + 's'}"
