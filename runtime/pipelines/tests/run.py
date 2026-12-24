"""Roda os testes, cada arquivo no próprio processo e vários ao mesmo tempo. Mostra só o que falhou.

    python3.12 -m tests.run                 tudo que não precisa de programa de fora
    python3.12 -m tests.run engine aws      só os arquivos com um destes nomes
    python3.12 -m tests.run --live          também `tests/live/` (emuladores e bancos de verdade; o que falta é pulado e contado)
    python3.12 -m tests.run --all           uma linha por arquivo, também dos que passaram
"""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIMIT = 300  # segundos por arquivo


def one(file: Path) -> tuple[str, int, int, int, float, str]:
    """(nome, código de saída, testes, pulados, segundos, o que disse)."""
    name, began = ".".join(file.relative_to(ROOT).with_suffix("").parts), time.monotonic()
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        done = subprocess.run([sys.executable, "-W", "error::ResourceWarning", "-m", "unittest", name], cwd=ROOT, env=env, capture_output=True, text=True,
                              errors="replace", timeout=LIMIT)
        said, code = done.stderr + done.stdout, done.returncode
    except subprocess.TimeoutExpired as error:
        said, code = f"{(error.stderr or b'').decode(errors='replace')}\nERROR: over {LIMIT} seconds", 99
    ran, skipped = re.search(r"Ran (\d+) test", said), re.search(r"skipped=(\d+)", said)
    return name, 0 if code == 5 else code, int(ran[1]) if ran else 0, int(skipped[1]) if skipped else 0, time.monotonic() - began, said


def why(said: str, most: int) -> list[str]:
    """Os testes que falharam e o último erro de cada um, sem o caminho inteiro."""
    found = [f"{block.splitlines()[0][:180]}\n        {next((line for line in reversed(block.splitlines()) if re.match(r'[A-Za-z_.]+(Error|Exception|Refused|Invalid|Exit)?:', line)), '')[:260]}"
             for block in re.split(r"^={20,}\n", said.partition("\n----------------------------------------------------------------------\nRan ")[0], flags=re.MULTILINE)[1:]]
    return found[:most] + ([f"and {len(found) - most} more"] if len(found) > most else []) if found else said.strip().splitlines()[-6:]


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("names", nargs="*")
    ask.add_argument("--live", action="store_true")
    ask.add_argument("--all", action="store_true")
    ask.add_argument("--jobs", type=int, default=6)
    ask.add_argument("--most", type=int, default=8, help="falhas mostradas por arquivo")
    given = ask.parse_args()
    files = [*sorted(ROOT.glob("tests/test_*.py")), *(sorted(ROOT.glob("tests/live/test_*.py")) if given.live else ())]
    files = [file for file in files if not given.names or any(name in file.stem for name in given.names)]
    began, bad, tests, skipped = time.monotonic(), 0, 0, 0
    with concurrent.futures.ThreadPoolExecutor(given.jobs) as pool:
        for name, code, ran, passed_over, seconds, said in pool.map(one, files):
            tests, skipped, bad = tests + ran, skipped + passed_over, bad + bool(code)
            if code or given.all:
                print(f"{'BAD' if code else 'ok '} {name}  {ran} tests, {passed_over} skipped, {seconds:.1f} s", flush=True)
            if code:
                print("".join(f"      {line}\n" for line in why(said, given.most)), end="", flush=True)
    print(f"{len(files)} files, {tests:,} tests, {skipped} skipped, {bad} files with a failure, {time.monotonic() - began:.0f} s")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
