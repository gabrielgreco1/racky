"""O pacote de código que vai para a nuvem: o motor, a pasta do pipeline e só os conectores que ele usa.

O mesmo conteúdo dá sempre os mesmos bytes, então a versão (`version`) só muda quando o código muda, e o plano sabe dizer "nada mudou".
Quem confere se é ESTE pacote usa `digest`, o SHA-256 inteiro: duas pastas com as mesmas 12 letras se acham em segundos.
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import Path

from racky import values
from racky.model import Pipeline

ENGINE = Path(__file__).parent.parent
_SKIP = {"__pycache__", ".git", ".claude", ".codex", ".agents", ".racky", ".DS_Store", ".venv", "node_modules", "tests", "infra"}
_LEAVE = ("control", "library")  # o serviço local e os conectores que ninguém usa ficam no Mac
_KEY = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|\"private_key\"\s*:\s*\"-----BEGIN")
_KEY_FILE = re.compile(r"(id_(rsa|dsa|ecdsa|ed25519)|.*\.(p12|pfx|p8|jks|keystore)|(client_secret|credentials|service[-_]account).*\.json|\.(npmrc|netrc|pypirc|pgpass))", re.IGNORECASE)
MAX = 200 * 1024 * 1024


def files(pipeline: Pipeline, place: str) -> dict[str, bytes]:
    """`racky/...` e `pipeline/...`. Link simbólico não entra: poderia apontar para fora da pasta."""
    if pipeline.folder is None:
        raise ValueError("this pipeline is not in a folder")
    found: dict[str, bytes] = {}
    for path in _walk(ENGINE):
        relative = path.relative_to(ENGINE)
        if relative.parts[0] in _LEAVE or (relative.parts[0] == "places" and len(relative.parts) > 2 and relative.parts[1] != place):
            continue
        found[f"racky/{relative.as_posix()}"] = path.read_bytes()
    for path in _walk(pipeline.folder):
        name, data = path.relative_to(pipeline.folder).as_posix(), path.read_bytes()
        if _KEY_FILE.fullmatch(path.name) or _KEY.search(data):
            raise ValueError(f"{name} looks like a key. Take it out of the folder: Racky keeps sign-ins in its own vault, never in the code.")
        if path.suffix == ".py" and values.disguised(data):
            raise ValueError(f"{name} is not written in UTF-8, so what you read is not what would run. Write it again in UTF-8.")
        found[f"pipeline/{name}"] = data
    for connector in pipeline.connectors.values():
        if connector.ours and connector.folder:
            for path in _walk(connector.folder):
                found[f"racky/library/{connector.app}/{path.relative_to(connector.folder).as_posix()}"] = path.read_bytes()
    if sum(map(len, found.values())) > MAX:
        raise ValueError("the pipeline folder is larger than 200 MB")
    return found


def pack(content: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in sorted(content):
            entry = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, content[name])
    return out.getvalue()


def digest(content: dict[str, bytes]) -> str:
    """SHA-256 dos nomes e dos bytes, em ordem. É o que o plano aprova e o que o motor confere antes de rodar."""
    total = hashlib.sha256()
    for name in sorted(content):
        total.update(f"{name}\0{len(content[name])}\0".encode())
        total.update(content[name])
    return total.hexdigest()


def version(content: dict[str, bytes]) -> str:
    """As 12 primeiras letras do `digest`: o nome desta versão na tela, nos arquivos e nos recursos."""
    return digest(content)[:12]


def _walk(folder: Path) -> list[Path]:
    found = []
    for path in sorted(folder.rglob("*")):
        parts = path.relative_to(folder).parts
        if path.is_file() and not path.is_symlink() and not _SKIP.intersection(parts) and not any(p.startswith(".env") for p in parts):
            if not any((folder.joinpath(*parts[:i])).is_symlink() for i in range(1, len(parts))):
                found.append(path)
    return found


