"""Como um lugar começa o motor: `engine = start.load(place)`, uma vez por processo."""

from __future__ import annotations

from pathlib import Path

import racky
from racky import model
from racky.engine.core import Engine
from racky.engine.worker import InProcess
from racky.ports import Place

PIPELINE = Path(racky.__file__).parent.parent / "pipeline"  # o pacote publicado tem as duas pastas lado a lado


def load(place: Place, folder: Path = PIPELINE) -> Engine:
    """O pipeline que foi publicado junto, com o código dele rodando neste mesmo processo: na nuvem é a função que isola um do outro."""
    return Engine(place, model.load(folder), InProcess())
