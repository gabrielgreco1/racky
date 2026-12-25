"""O que o app liga: `<python> -I -B start.py --home <RACKY_HOME>`. Fica ao lado de `racky/`, e só esta pasta entra no caminho do Python."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from racky.control.__main__ import main

if __name__ == "__main__":
    main()
