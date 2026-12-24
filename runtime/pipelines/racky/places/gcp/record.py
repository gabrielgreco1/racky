"""O que um pipeline guarda sobre si mesmo no bucket dele: a cópia do registro, por onde outro Mac o assume, e o código de cada versão."""

from __future__ import annotations

import io
import json
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from racky import model
from racky.places import package
from racky.places.base import Account, Deployment
from racky.ports import Files, PlaceError

FILE = "racky/deployment.json"


def write(files: Files, deployment: Deployment) -> None:
    files.put(FILE, json.dumps(asdict(deployment), ensure_ascii=False, indent=1).encode(), type="application/json")


def read(files: Files, account: Account) -> Deployment | None:
    """`account` é o login de agora: quem criou pode ter sido outra pessoa."""
    data = files.get(FILE)
    if data is None:
        return None
    said = json.loads(data)
    return Deployment(**{**said, "account": account, "things": tuple(said["things"])})


def published(files: Files, sha256: str) -> dict[str, bytes]:
    """O pacote inteiro de uma versão."""
    data = files.get(f"code/{sha256[:12]}.zip")
    if data is None:
        raise PlaceError(f"The code of version {sha256[:12]} is not in your account any more.")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        content = {name: archive.read(name) for name in archive.namelist()}
    if package.digest(content) != sha256:
        raise PlaceError(f"The code of version {sha256[:12]} is damaged in your account.")
    return content


@contextmanager
def opened(content: dict[str, bytes]) -> Iterator[model.Pipeline]:
    """O pipeline de um pacote, como o motor o abre: os conectores do Racky vão para dentro da pasta dele."""
    with tempfile.TemporaryDirectory(prefix="racky-") as folder:
        for name, data in content.items():
            for inside, where in (("pipeline/", ""), ("racky/library/", "connectors/")):
                if name.startswith(inside) and not name.startswith("pipeline/packages/"):
                    path = Path(folder, where, name.removeprefix(inside))
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
        try:
            yield model.load(Path(folder))
        except model.Invalid as error:
            raise PlaceError(f"The code of this pipeline could not be opened: {error}") from None
