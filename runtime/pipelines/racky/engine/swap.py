"""Troca o código do pipeline com ele no ar: um conserto aprovado vale em segundos, sem publicar nada de novo.

`meta/code` = {"version", "sha256", "commit", "at", "by", "why"} é a única verdade sobre o código que vale, e `code/<versão>.zip` é ele inteiro.
Só a pasta do pipeline e os conectores trocam; o motor continua o que foi publicado. Um pacote estragado não derruba o que está rodando: fica o
código de antes e um incidente.
"""

from __future__ import annotations

import io
import shutil
import tempfile
import threading
import zipfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from racky import model
from racky.engine.books import Tally
from racky.engine.kit import day
from racky.places import package
from racky.ports import ABSENT, Conflict, Place

if TYPE_CHECKING:
    from racky.engine.core import Engine

LOOK = 20  # segundos entre uma olhada e outra
INCIDENT = "new-code"


def publish(place: Place, content: dict[str, bytes], *, by: str, why: str, now: float, commit: str = "", instead_of: str | None = None) -> dict[str, Any]:
    """Guarda este pacote e diz que é ele que vale: a criação e um conserto aprovado terminam aqui, nos quatro lugares. Devolve a ficha.

    `instead_of` é o `sha256` que rodava quando a pessoa disse sim: outro no lugar lança `Conflict`, porque o sim foi para uma diferença que já
    não é a que ela leu. O pacote vai antes da ficha: morrer no meio deixa o de antes valendo.
    """
    sha256, doc = package.digest(content), place.state.get("meta", "code")
    if instead_of is not None and (doc.data.get("sha256") if doc else None) != instead_of:
        raise Conflict("The code changed after this was approved.")
    if doc and doc.data.get("sha256") == sha256:
        return doc.data
    new = {"version": sha256[:12], "sha256": sha256, "commit": commit, "at": now, "by": by, "why": why}
    place.files.put(f"code/{new['version']}.zip", package.pack(content), type="application/zip")
    place.state.put("meta", "code", new, expect=doc.version if doc else ABSENT)
    return new


class Swap:
    def __init__(self, engine: Engine):
        self._engine, self._kit = engine, engine.kit
        self.version: str = engine.place.info.get("version") or ""  # a que está rodando
        self._refused = ""
        self._looked = float("-inf")
        self._folders: list[Path] = []
        self._one = threading.Lock()  # no Mac várias threads trabalham com o mesmo motor

    def look(self, *, now: bool = False) -> None:
        """Confere a ficha e troca se for o caso. `now`: antes de uma corrida, sem esperar os segundos."""
        if now or self._kit.now() >= self._looked + LOOK:
            with self._one:
                self._look()

    def _look(self) -> None:
        self._looked = self._kit.now()
        doc = self._kit.state.get("meta", "code")
        version = doc.data["version"] if doc else self.version
        if not doc or version in (self.version, self._refused):
            return
        try:
            self._engine.pipeline = self._load(doc.data)
        except (ValueError, OSError, zipfile.BadZipFile, model.Invalid) as error:
            self._refused = version  # não insiste a cada 20 segundos
            self._tell(f"{error}")
            return
        self.version = version
        self._engine.hands.log("", f"now running version {version}")
        self._tell("")
        for node in self._engine.pipeline.of("destination"):
            self._engine.flush.wake(node)  # o que ele recusava pode ser justamente o que foi consertado

    def _load(self, code: Mapping[str, Any]) -> model.Pipeline:
        version = code["version"]
        data = self._kit.files.get(f"code/{version}.zip")
        if data is None:
            raise ValueError(f"The code of version {version} is not here.")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            content = {name: archive.read(name) for name in archive.namelist()}
        if package.digest(content) != code["sha256"]:
            raise ValueError(f"The code of version {version} arrived damaged.")
        folder = Path(tempfile.mkdtemp(prefix=f"racky-{version}-"))
        for name, text in content.items():
            where = _where(name)
            if where:
                (folder / where).parent.mkdir(parents=True, exist_ok=True)
                (folder / where).write_bytes(text)
        found = model.load(folder)
        self._folders.append(folder)
        for old in self._folders[:-2]:  # a de agora e a anterior: alguém ainda pode estar no meio de um passo dela
            shutil.rmtree(old, ignore_errors=True)
        self._folders = self._folders[-2:]
        return found

    def _tell(self, problem: str) -> None:
        """Abre ou fecha o incidente do código novo."""
        now = self._kit.now()
        if not problem and self._kit.state.get("incident", INCIDENT) is None:
            return
        tally = Tally(day(now))
        if problem:
            tally.incident(INCIDENT, now, {"node": "", "kind": "code", "title": "The new code could not be used", "text": problem[:1000]})
        else:
            tally.solved(INCIDENT)
        self._engine.desk.note(tally.data)


def _where(name: str) -> PurePosixPath | None:
    """O lugar de um arquivo do pacote na pasta nova, ou None quando ele é do motor. Um conector do Racky vai para dentro da pasta do pipeline: o
    que foi publicado pode não ter aquele app."""
    parts = PurePosixPath(name).parts
    if ".." in parts or not parts or parts[0] == "/":
        raise ValueError(f"The new code has a file outside of its folder: {name}.")
    if parts[0] == "pipeline":
        return PurePosixPath(*parts[1:])
    return PurePosixPath("connectors", *parts[2:]) if parts[:2] == ("racky", "library") else None
