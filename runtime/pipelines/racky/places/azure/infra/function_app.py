"""O arquivo que o Azure Functions procura na raiz do pacote. O trabalho está em `racky/places/azure/entry.py`."""

import os
from pathlib import Path

from racky.places.azure import entry

os.environ["RACKY_VERSION"] = Path(__file__).with_name("version.txt").read_text(encoding="ascii")
app = entry.app()
