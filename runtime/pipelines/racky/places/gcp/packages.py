"""Os pacotes de `requirements.txt`, prontos para o Linux da nuvem, num zip ao lado do código.

Só pacote já compilado: instalar um que se compila rodaria código de fora neste Mac, e o resultado não serviria no Linux.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Mapping
from pathlib import Path

from racky.places import package
from racky.places.base import Command, CommandFailed
from racky.places.gcp.containers import PYTHON, digest
from racky.ports import PlaceError

LIST = "pipeline/requirements.txt"
MAX = 500 * 1024 * 1024  # abertos eles ficam na memória do contêiner
_PLATFORM = "x86_64-manylinux_2_28"


def place(content: Mapping[str, bytes]) -> str:
    """Onde o zip fica no bucket, ou vazio quando o pipeline não pede nenhum. A mesma lista dá sempre o mesmo lugar."""
    wanted = content.get(LIST, b"").decode()
    needed = [line for line in wanted.splitlines() if line.partition("#")[0].strip()]
    return f"code/packages-{digest(wanted, PYTHON, _PLATFORM)}.zip" if needed else ""


def build(content: Mapping[str, bytes], uv: Command) -> bytes:
    with tempfile.TemporaryDirectory(prefix="racky-") as folder:
        wanted, target = Path(folder, "requirements.txt"), Path(folder, "packages")
        wanted.write_bytes(content[LIST])
        try:
            uv.run("pip", "install", "--only-binary", ":all:", "--python-platform", _PLATFORM, "--python-version", PYTHON, "--target",
                   str(target), "--requirement", str(wanted), "--no-progress", timeout=600)
        except CommandFailed as error:
            said = " ".join(re.sub(r"[×╰─▶│├]+|error:", " ", error.said).split())
            raise PlaceError(f"The packages in requirements.txt could not be prepared for Linux: {said[:400]}") from error
        found = {path.relative_to(target).as_posix(): path.read_bytes() for path in sorted(target.rglob("*"))
                 if path.is_file() and "__pycache__" not in path.parts}
    if sum(map(len, found.values())) > MAX:
        raise PlaceError("The packages in requirements.txt are larger than 500 MB. Remove the ones no step uses.")
    return package.pack(found)
