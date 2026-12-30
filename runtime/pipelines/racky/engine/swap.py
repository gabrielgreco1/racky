"""Troca o código do pipeline com ele no ar: um conserto aprovado vale em segundos, sem publicar nada de novo.

`meta/code` = {"version", "sha256", "commit", "at", "by", "why"} é a única verdade sobre o código que vale, e `code/<versão>.zip` é ele inteiro.
Só a pasta do pipeline e os conectores trocam; o motor continua o que foi publicado. Um pacote estragado não derruba o que está rodando: fica o
código de antes e um incidente.

Várias versões ficam abertas ao mesmo tempo, cada uma na sua pasta: `under(versão)` diz com qual este trabalho anda do começo ao fim, mesmo que
outra passe a valer no meio.
"""

from __future__ import annotations

import collections
import contextlib
import contextvars
import io
import shutil
import tempfile
import threading
import zipfile
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from racky import model
from racky.engine.books import Tally
from racky.engine.worker import PACKAGES
from racky.places import package
from racky.ports import ABSENT, Conflict, Files, Place, PlaceError

if TYPE_CHECKING:
    from racky.engine.core import Engine

LOOK = 20   # segundos entre uma olhada e outra
LAST = 10   # pacotes que ficam guardados: uma corrida que começou com um deles termina com ele
INCIDENT = "new-code"


class Gone(Exception):
    """O código desta versão não está mais guardado."""


def publish(place: Place, content: dict[str, bytes], *, by: str, why: str, now: float, commit: str = "", instead_of: str | None = None) -> dict[str, Any]:
    """Guarda este pacote e diz que é ele que vale: a criação e um conserto aprovado terminam aqui, nos quatro lugares. Devolve a ficha.

    `instead_of` é o `sha256` que rodava quando a pessoa disse sim: outro no lugar lança `Conflict`, porque o sim foi para uma diferença que já
    não é a que ela leu. O pacote vai antes da ficha: morrer no meio deixa o de antes valendo.
    """
    def keep(version: str) -> None:
        place.files.put(f"code/{version}.zip", package.pack(content), type="application/zip")
    new, changed = _switch(place, package.digest(content), keep, {"commit": commit, "at": now, "by": by, "why": why}, instead_of)
    if changed:
        with contextlib.suppress(PlaceError):  # a versão nova já vale: o que sobrou sai na próxima
            _tidy(place.files, new["version"])
    return new


def switch(place: Place, sha256: str, *, by: str, why: str, now: float, instead_of: str) -> dict[str, Any]:
    """Só a troca da ficha, para um pacote que outro já guardou: na nuvem, quem roda o código do pipeline não pode escrever em `code/`."""
    return _switch(place, sha256, lambda version: None, {"commit": "", "at": now, "by": by, "why": why}, instead_of)[0]


def _switch(place: Place, sha256: str, keep: Callable[[str], None], about: Mapping[str, Any], instead_of: str | None) -> tuple[dict[str, Any], bool]:
    """(a ficha que vale, se ela mudou agora)."""
    doc = place.state.get("meta", "code")
    if instead_of is not None and (doc.data.get("sha256") if doc else None) != instead_of:
        raise Conflict("The code changed after this was approved.")
    if doc and doc.data.get("sha256") == sha256:
        if place.state.get("meta", "health"):  # quem publicou espera ver o relógio bater; o que já olhou uma vez ficaria até 10 minutos quieto
            place.state.add("meta", "now", {"n": 1})
        return doc.data, False
    new = {"version": sha256[:12], "sha256": sha256, **about}
    keep(new["version"])
    place.state.put("meta", "code", new, expect=doc.version if doc else ABSENT)
    return new, True


def _tidy(files: Files, version: str) -> None:
    kept = sorted((file for file in files.list("code/") if file.key != f"code/{version}.zip"), key=lambda file: file.modified, reverse=True)
    files.delete([file.key for file in kept[LAST - 1:]])


class Swap:
    def __init__(self, engine: Engine, pipeline: model.Pipeline, version: str):
        """`pipeline` é o que veio com o motor, da versão `version`."""
        self._engine, self._kit = engine, engine.kit
        self.version, self.sha256 = version, ""  # a que vale agora
        self._now = pipeline
        self._open = {version: pipeline}
        self._sums: dict[str, str] = {}          # o SHA-256 de cada uma que abrimos
        self._using: contextvars.ContextVar[str | None] = contextvars.ContextVar("racky-version", default=None)
        self._busy = collections.Counter[str]()  # versões com alguém no meio de um trabalho
        self._folders: dict[str, Path] = {}
        self._packages: dict[str, Path] = {}     # pelo conteúdo: o Python só abre um pacote uma vez, e a pasta dele não pode sumir
        self._refused = ""
        self._looked = float("-inf")
        self._one = threading.RLock()  # no Mac várias threads trabalham com o mesmo motor

    @property
    def pipeline(self) -> model.Pipeline:
        """O da versão com que este trabalho anda."""
        using = self._using.get()
        return self._now if using is None else self._open[using]

    @contextlib.contextmanager
    def under(self, version: str | None = None, sha256: str = "") -> Iterator[None]:
        """Daqui para dentro vale esta versão; sem dizer qual, a de agora. Lança `Gone` se ela não está mais guardada."""
        with self._one:
            version = self.version if version is None else version
            if version not in self._open:
                try:
                    self._open[version] = self._load(version, sha256)
                except (ValueError, OSError, zipfile.BadZipFile, model.Invalid) as error:
                    raise Gone(f"{error}") from None
            self._busy[version] += 1
        before = self._using.set(version)
        try:
            yield
        finally:
            self._using.reset(before)
            with self._one:
                self._busy[version] -= 1

    def look(self, *, now: bool = False) -> None:
        """Confere a ficha e troca se for o caso. `now`: antes de uma corrida, ou quando chega mensagem de outra versão, sem esperar os segundos."""
        if now or self._kit.now() >= self._looked + LOOK:
            with self._one:
                self._look()

    def old(self) -> bool:
        """Enquanto este trabalho andava, outra versão passou a valer? O que ele errou pode ser justamente o que foi consertado."""
        self.look(now=True)
        return self._using.get() not in (None, self.version)

    def _look(self) -> None:
        self._looked = self._kit.now()
        doc = self._kit.state.get("meta", "code")
        version, sha256 = (doc.data["version"], doc.data.get("sha256", "")) if doc else (self.version, self.sha256)
        if version in (self.version, self._refused):
            self.sha256 = sha256 if version == self.version else self.sha256
            return
        try:
            if version not in self._sums or sha256 not in ("", self._sums[version]):
                self._open[version] = self._load(version, sha256)
        except (ValueError, OSError, zipfile.BadZipFile, model.Invalid) as error:
            self._refused = version  # não insiste a cada 20 segundos
            self._tell(f"{error}")
            return
        self.version, self.sha256, self._now = version, self._sums[version], self._open[version]
        self._engine.hands.log("", f"now running version {version}")
        self._tell("")
        with self.under():
            for node in self._engine.pipeline.of("destination"):
                self._engine.flush.wake(node)  # o que ele recusava pode ser justamente o que foi consertado
        self._close({version, *(one for one, many in self._busy.items() if many)})

    def _load(self, version: str, sha256: str) -> model.Pipeline:
        data = self._kit.files.get(f"code/{version}.zip")
        if data is None:
            raise ValueError(f"The code of version {version} is not here.")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            content = {name: archive.read(name) for name in archive.namelist()}
        if not (found := package.digest(content)).startswith(version) or sha256 and found != sha256:
            raise ValueError(f"The code of version {version} arrived damaged.")
        folder = Path(tempfile.mkdtemp(prefix=f"racky-{version}-"))
        try:
            files = {where: text for name, text in content.items() if (where := _where(name))}
            packages = {where: files.pop(where) for where in list(files) if where.parts[0] == PACKAGES}
            _write(folder, files)
            if packages:
                (folder / PACKAGES).symlink_to(self._shared(packages))
            pipeline = model.load(folder)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        self._folders[version], self._sums[version] = folder, found
        return pipeline

    def _shared(self, packages: Mapping[PurePosixPath, bytes]) -> Path:
        """Quase sempre a versão nova pede os mesmos pacotes da anterior: eles são abertos uma vez só."""
        name = package.digest({str(where): text for where, text in packages.items()})
        if name not in self._packages:
            folder = Path(tempfile.mkdtemp(prefix="racky-packages-"))
            _write(folder, {where.relative_to(PACKAGES): text for where, text in packages.items()})
            self._packages[name] = folder
        return self._packages[name]

    def _close(self, but: set[str]) -> None:
        """Fecha as versões que ninguém usa. A que veio com o motor não é uma pasta nossa."""
        for version in self._folders.keys() - but:
            shutil.rmtree(self._folders.pop(version), ignore_errors=True)
            del self._open[version], self._sums[version]

    def close(self) -> None:
        self._close(set())
        for folder in self._packages.values():
            shutil.rmtree(folder, ignore_errors=True)
        self._packages.clear()

    def _tell(self, problem: str) -> None:
        """Abre ou fecha o incidente do código novo."""
        now = self._kit.now()
        if not problem and self._kit.state.get("incident", INCIDENT) is None:
            return
        tally = Tally(self._kit.day())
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


def _write(folder: Path, files: Mapping[PurePosixPath, bytes]) -> None:
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(text)
