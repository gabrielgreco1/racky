"""O código que vai para o Google: o de todos os lugares, mais os pacotes de `requirements.txt` já prontos para o Linux dele, em
`pipeline/packages/`. Ali dentro uma troca de código também os leva.

Só pacote já compilado: instalar um que se compila rodaria código de fora neste Mac, e o resultado não serviria lá.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Sequence
from pathlib import Path

from racky.engine.worker import PACKAGES
from racky.model import Pipeline
from racky.places import package
from racky.places.base import Command, CommandFailed
from racky.places.gcp.containers import BROWSER_PYTHON, PYTHON, Code
from racky.ports import PlaceError

LIST, FOLDER = "pipeline/requirements.txt", f"pipeline/{PACKAGES}/"
_MARK = f"{FOLDER}gcp.txt"  # para o que foram feitos: a cópia do plano já os traz, e os de outro lugar, ou de uma lista antiga, não servem
_PLATFORM = "x86_64-manylinux_2_28"


def content(pipeline: Pipeline, uv: Command) -> dict[str, bytes]:
    """Tudo o que um plano publica."""
    found = package.files(pipeline, "gcp")
    wanted = found.get(LIST, b"").decode()
    if not any(line.partition("#")[0].strip() for line in wanted.splitlines()):
        return found
    pythons = [PYTHON, *([BROWSER_PYTHON] if any(node.runs == "browser" for node in pipeline.nodes) else [])]
    mark = "\n".join([_PLATFORM, *pythons, wanted]).encode()
    if found.get(_MARK) == mark:
        return found
    ready = {_MARK: mark, **{f"{FOLDER}{name}": data for name, data in _ready(wanted, pythons, uv).items()}}
    if sum(map(len, ready.values())) > package.MAX:
        raise PlaceError("The packages in requirements.txt are larger than 200 MB. Remove the ones no step uses.")
    return {name: data for name, data in found.items() if not name.startswith(FOLDER)} | ready


def code(content: dict[str, bytes]) -> Code:
    engine = {name: data for name, data in content.items() if name.startswith("racky/") and not name.startswith("racky/library/")}
    sha256 = package.digest(content)
    return Code(sha256[:12], sha256, package.version(engine), any(name.startswith(FOLDER) for name in content))


def _ready(wanted: str, pythons: Sequence[str], uv: Command) -> dict[str, bytes]:
    """Com navegador há dois Pythons, e uma pasta só serve aos dois: o que é compilado leva a versão no nome do arquivo. Por isso o segundo tem de
    dar os mesmos pacotes do primeiro."""
    found: dict[str, bytes] = {}
    with tempfile.TemporaryDirectory(prefix="racky-") as folder:
        asked, same = Path(folder, "requirements.txt"), Path(folder, "same.txt")
        asked.write_text(wanted, encoding="utf-8")
        same.touch()
        for python in pythons:
            target = Path(folder, python)
            try:
                uv.run("pip", "install", "--only-binary", ":all:", "--python-platform", _PLATFORM, "--python-version", python, "--target",
                       str(target), "--requirement", str(asked), "--constraint", str(same), "--no-progress", timeout=600)
            except CommandFailed as error:
                said = " ".join(re.sub(r"[×╰─▶│├]+|error:", " ", error.said).split())
                raise PlaceError(f"The packages in requirements.txt could not be prepared for Linux: {said[:400]}") from error
            # Os programas de `bin` guardam o caminho do Python deste Mac: não servem lá, e mudariam a versão de um Mac para outro.
            paths = {path: path.relative_to(target) for path in package._walk(target)}  # a mesma regra que lê a cópia do plano
            found = {name.as_posix(): path.read_bytes() for path, name in paths.items() if name.parts[0] not in ("bin", ".lock")} | found
            chosen = [path.name.removesuffix(".dist-info").split("-") for path in target.glob("*.dist-info")]
            same.write_text("".join(f"{name}=={version}\n" for name, version in chosen), encoding="utf-8")
    return found
