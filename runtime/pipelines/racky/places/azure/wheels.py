"""Os pacotes de `requirements.txt` do pipeline, já prontos para o Linux do Azure, em `pipeline/packages/` dentro do código.

Ali dentro uma troca de código também os leva. Só pacote já compilado: instalar um que se compila rodaria código de fora neste Mac, e o
resultado não serviria lá.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from racky.engine.worker import PACKAGES
from racky.places import package
from racky.places.base import Command, CommandFailed
from racky.ports import PlaceError

PYTHON = "3.14"  # a mesma nas funções e no contêiner sem navegador, para um pacote só servir aos dois
LIST, _FOLDER = "pipeline/requirements.txt", f"pipeline/{PACKAGES}/"
_MARK = f"{_FOLDER}azure.txt"  # a lista que deu nestes pacotes: a cópia do plano já os traz, e os de um Mac, ou de uma lista antiga, não servem


def ready(content: dict[str, bytes]) -> dict[str, bytes]:
    """O mesmo código, com os pacotes que ele pede."""
    wanted = content.get(LIST, b"")
    if content.get(_MARK) == wanted or not any(line.partition(b"#")[0].strip() for line in wanted.splitlines()):
        return content
    with tempfile.TemporaryDirectory(prefix="racky-") as folder:
        asked, target = Path(folder, "requirements.txt"), Path(folder, PACKAGES)
        asked.write_bytes(wanted)
        try:
            Command("uv").run("pip", "install", "--only-binary", ":all:", "--python-platform", "x86_64-manylinux_2_28", "--python-version", PYTHON,
                              "--target", str(target), "--requirement", str(asked), "--no-progress", timeout=600)
        except CommandFailed as error:
            said = " ".join(re.sub(r"[×╰─▶│├]+|error:", " ", error.said.partition("hint:")[0]).split())
            raise PlaceError(f"The packages in requirements.txt could not be prepared for Linux: {said[:400]}") from error
        # Os programas de `bin` guardam o caminho do Python deste Mac: não servem lá, e mudariam a versão de um Mac para outro.
        paths = {path: path.relative_to(target) for path in package._walk(target)}
        found = {_FOLDER + name.as_posix(): path.read_bytes() for path, name in paths.items() if name.parts[0] not in ("bin", ".lock")}
    if sum(map(len, found.values())) > package.MAX:
        raise PlaceError("The packages in requirements.txt are larger than 200 MB. Remove the ones no step uses.")
    return {name: data for name, data in content.items() if not name.startswith(_FOLDER)} | found | {_MARK: wanted}
