"""`python3 -m tests.live.world`: sobe o mundo, escreve uma linha de JSON com os endereços e fica até alguém parar."""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
from typing import Any

from tests.live.world import World


def main() -> int:
    ask = argparse.ArgumentParser(prog="python3 -m tests.live.world", description=(
        "A small world to build a pipeline against: a shop, a mailbox, a carrier, a Postgres and a team chat. "
        "Prints one JSON line with every address. Stop it with Ctrl+C or by closing its input."))
    ask.add_argument("--folder", help="where to work: new or empty (default: a temporary one). It is cleaned at the end")
    ask.add_argument("--port", type=int, default=0, help="the first of seven ports in a row (default: free ones)")
    ask.add_argument("--seed", type=int, default=7, help="another seed, another set of orders (default: 7)")
    chosen = ask.parse_args()
    over = threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(name, lambda *_: over.set())  # parar no meio da parada deixaria coisa ligada: o segundo Ctrl+C só espera
    world = World(chosen.folder, seed=chosen.seed, port=chosen.port)
    try:
        world.start()
    except (OSError, ValueError, RuntimeError) as error:
        print(f"The world did not start: {error}", file=sys.stderr)
        return 1
    try:
        print(json.dumps(world.about()), flush=True)
        if not sys.stdin.isatty():  # num terminal quem manda é o Ctrl+C: ler dele travaria um processo em segundo plano
            threading.Thread(target=_wait_for_end, args=(over,), daemon=True).start()
        over.wait()
    finally:
        world.stop()
    return 0


def _wait_for_end(over: Any) -> None:
    while os.read(0, 4096):  # direto do sistema: o `sys.stdin` preso aqui travaria a saída do Python
        pass
    over.set()


if __name__ == "__main__":
    sys.exit(main())
