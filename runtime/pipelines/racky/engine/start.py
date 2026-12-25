"""Como um lugar começa o motor: `engine = start.load(place)`, uma vez por processo."""

from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path

import racky
from racky import model
from racky.engine.core import Engine
from racky.engine.hands import SCRATCH
from racky.engine.worker import InProcess
from racky.ports import Place

PIPELINE = Path(racky.__file__).parent.parent / "pipeline"  # o pacote publicado tem as duas pastas lado a lado


def sweep(older: float = 900) -> None:
    """Quando a nuvem mata uma função, a pasta de rascunho dela fica no disco, que é pequeno e serve ao próximo processo. 15 minutos é o mais que
    uma função vive."""
    for left in Path(tempfile.gettempdir()).glob(f"{SCRATCH}*"):
        try:
            if left.stat().st_mtime < time.time() - older:
                shutil.rmtree(left, ignore_errors=True)
        except FileNotFoundError:
            continue  # outro processo apagou primeiro


def load(place: Place, folder: Path = PIPELINE) -> Engine:
    """O pipeline que foi publicado junto, com o código dele rodando neste mesmo processo: na nuvem é a função que isola um do outro."""
    sweep()
    return Engine(place, model.load(folder), InProcess())
