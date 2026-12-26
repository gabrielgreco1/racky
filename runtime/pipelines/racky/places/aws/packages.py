"""O código que vai para a AWS: o de todos os lugares, mais os pacotes de `requirements.txt` já prontos para o Linux dela, em
`pipeline/packages/`. Ali dentro uma troca de código também os leva.

Só pacote já compilado: instalar um que se compila rodaria código de fora neste Mac, e o resultado não serviria lá.
"""

from __future__ import annotations

import math
import tempfile
from pathlib import Path
from typing import Any

from racky.engine.worker import PACKAGES
from racky.model import Pipeline
from racky.places import package
from racky.places.aws.template import PYTHON
from racky.places.base import Command, CommandFailed
from racky.ports import PlaceError

LIST, FOLDER = "pipeline/requirements.txt", f"pipeline/{PACKAGES}/"
_MARK = f"{FOLDER}aws.txt"  # a lista que deu nestes pacotes: a cópia do plano já os traz, e os de um Mac, ou de uma lista antiga, não servem
_BIG = 250                  # MB: o máximo de uma função, depois de aberta
_FOR = ["--only-binary", ":all:", "--python-platform", "aarch64-manylinux_2_34", "--python-version", PYTHON.removeprefix("python")]


def content(pipeline: Pipeline, ran: list[dict[str, Any]]) -> dict[str, bytes]:
    """`ran` é a lista de comandos que a aba Terminal mostra."""
    found = package.files(pipeline, "aws")
    wanted = found.get(LIST, b"")
    if wanted.strip() and found.get(_MARK) != wanted:
        found = {name: data for name, data in found.items() if not name.startswith(FOLDER)} | _ready(wanted, ran)
    size = math.ceil(sum(map(len, found.values())) / 1e6)
    if size > _BIG:
        raise PlaceError(f"The code and its packages take {size} MB, and AWS takes {_BIG}. Use fewer packages in requirements.txt.")
    return found


def engine(content: dict[str, bytes]) -> str:
    """O resumo do motor que vai junto. Um conserto não o troca: motor novo pede um plano, que muda as funções."""
    return package.version({name: data for name, data in content.items() if name.startswith("racky/") and not name.startswith("racky/library/")})


def _ready(wanted: bytes, ran: list[dict[str, Any]]) -> dict[str, bytes]:
    with tempfile.TemporaryDirectory(prefix="racky-") as folder:
        target, file = Path(folder, PACKAGES), Path(folder, "requirements.txt")
        file.write_bytes(wanted)
        try:
            Command("uv", ran=ran).run("pip", "install", "--quiet", *_FOR, "--target", str(target), "--requirement", str(file), timeout=600)
        except CommandFailed as error:
            raise PlaceError(f"A package of requirements.txt has no version ready for AWS. {' '.join(error.said.split())[:400]}") from error
        # Os programas de `bin` guardam o caminho do Python deste Mac: não servem lá, e mudariam a versão de um Mac para outro.
        paths = {path: path.relative_to(target) for path in package._walk(target)}  # a mesma regra que lê a cópia do plano
        return {_MARK: wanted, **{f"{FOLDER}{name.as_posix()}": path.read_bytes() for path, name in paths.items() if name.parts[0] not in ("bin", ".lock")}}
