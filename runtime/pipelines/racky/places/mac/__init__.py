"""O lugar "este Mac": o pipeline roda inteiro aqui, enquanto o Mac está ligado e acordado e o Racky está aberto.

`place` monta os dados de um pipeline. Quem o faz andar é `keeper.Keeper`; quem prende o código de fora é `sandbox.Sandboxed`.
"""

from __future__ import annotations

import time
from pathlib import Path

from racky.places.mac.ports import Clock, Database, Files, Queue, Secrets, State, Vault
from racky.ports import Place


def folder_of(name: str, home: Path) -> Path:
    """Onde ficam os dados de um pipeline, em caminho real, que é o que o sandbox compara. Só a pessoa pode abrir."""
    if not name or name.startswith(".") or "/" in name:
        raise ValueError(f"not the name of a pipeline: {name!r}")
    folder = home / "pipelines" / name
    for each in (folder.parent, folder):
        each.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder.resolve()


def place(name: str, home: Path, vault: Vault, now: Clock = time.time, *, version: str = "") -> Place:
    """O `Place` de um pipeline neste Mac: `state.sqlite3` e `files/` em `<home>/pipelines/<name>/`. Termine com `close`.

    `version`: a do código que começa rodando; o motor a compara com a que foi aprovada depois (`meta/code`). `info["tables"]` é o arquivo
    das tabelas deste lugar, onde grava um destino `sqlite` que não diz o arquivo; `info["keep"]`, onde o código preso lê as linhas guardadas;
    `info["scratch"]`, o que é apagado a cada partida. Fica aqui porque o macOS apaga da pasta temporária dele o que passa três dias sem uso.
    """
    folder = folder_of(name, home)
    database = Database(folder / "state.sqlite3")
    secrets = Secrets(vault, folder.parent / "locks")
    return Place("mac", name, Files(folder / "files"), State(database, now), Queue(database, now), secrets, info={
        "folder": str(folder), "tables": str(folder / "tables.sqlite3"), "scratch": str(folder / "scratch"),
        "keep": str(folder / "scratch" / "keep"), "worker": "This Mac", "version": version,
        "parallel": 32})  # gravações ao mesmo tempo dividem um só esvaziamento do disco (veja `Database.write`)


def close(place: Place) -> None:
    place.state.database.close()
