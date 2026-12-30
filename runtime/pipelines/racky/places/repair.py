"""O que o conserto com o Mac fechado tem de igual nas três nuvens (`docs/pipelines/spec/08-conserto-na-nuvem.md`): quem são os dois papéis,
em que pastas cada um mexe, por quanto tempo vive e o que o plano diz.

O pensador chama o modelo e não roda código do pipeline: por isso é ele quem publica. O juiz roda o código novo e não chama ninguém. Cada
nuvem dá a eles só estas pastas, e só para criar: um arquivo que já está lá ninguém troca. `Drawer` repete a regra aqui dentro, para um
engano nosso parar antes de virar um pedido recusado. O motor, que roda o código do pipeline, não troca o próprio código nem escreve um sim.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from racky.model import Pipeline
from racky.ports import FileInfo, Files, PlaceError

if TYPE_CHECKING:
    from racky.repair.claude import Endpoint

THINK, JUDGE = "@think", "@judge"  # nome com `@` nunca é de um nó
MODEL, TITLE = "claude-opus-5-6", "Claude Opus 5.6"
CODE, ALL, ASKED = "code/", "repair/", "repair/in/"
ORDERS = "repair/in/jobs/"  # o pedido de cada execução, onde a nuvem não o entrega direto. Quem conserta não lê `jobs/`
READS = {THINK: (ASKED, "repair/verdict/", "repair/tried/", CODE), JUDGE: (ASKED, "repair/tried/")}
WRITES = {THINK: ("repair/tried/", "repair/done/", CODE), JUDGE: ("repair/verdict/",)}
NOT_ENGINE = tuple(sorted({folder for folders in WRITES.values() for folder in folders}))  # do conserto, o motor só grava em `ASKED`
SECONDS = {THINK: 1260, JUDGE: 600}  # o pensador para sozinho aos 20 minutos; o resto é para abrir e gravar o fim
WAITS = 600  # segundos que um pedido pode esperar para começar
KEEP_DAYS = {ALL: 30}
ADDS = "Reads and adds only files of a fix and new versions of the code"  # o pensador, na linha dele do plano
# O nome entre aspas é o que está na tela
ALONE = 'A fix that passes every check can go live by itself. To stop that, turn off "Apply fixes without asking".'


def cap(pipeline: Pipeline) -> float:
    """O teto por dia, em dólares. 0 é desligado: nada disto existe na conta nem no plano."""
    return float(pipeline.limits.get("repair_usd_per_day") or 0)


def promise(pipeline: Pipeline) -> str:
    dollars = f"{cap(pipeline):.2f}".removesuffix(".00")
    return f"Claude fixes this pipeline while your Mac is closed. Up to US$ {dollars} a day, only when something breaks."


def run(role: str, files: Files, job: Mapping[str, Any], seconds: int, endpoint: Endpoint | None = None) -> None:
    """`job` é o que o motor pediu: {"repair", "round", "usd"}, e "do": "publish" para publicar.
    `seconds` é quanto falta para a nuvem parar este papel."""
    given = {**job, "seconds": seconds}
    if role == JUDGE:
        from racky.repair import verdict
        verdict.run(Drawer(files, role), given)
    else:
        from racky.repair import think
        think.run(Drawer(files, role), endpoint, given)


class Drawer:
    """`Files` de um papel: lê umas pastas, cria em outras, e não troca, não lista nem apaga nada."""

    def __init__(self, files: Files, role: str):
        self._files, self._role = files, role

    def put(self, key: str, data: bytes, *, if_absent: bool = False, type: str = "application/octet-stream") -> bool:
        self._check(key, WRITES)
        if not if_absent:
            raise PlaceError(f"{self._role} only creates files, and {key} could be there already.")
        return self._files.put(key, data, if_absent=if_absent, type=type)

    def get(self, key: str) -> bytes | None:
        self._check(key, READS)
        return self._files.get(key)

    def list(self, prefix: str, *, after: str = "", limit: int = 1000) -> list[FileInfo]:
        raise PlaceError(f"{self._role} does not list files.")

    def delete(self, keys: Iterable[str]) -> None:
        raise PlaceError(f"{self._role} does not delete files.")

    def _check(self, key: str, folders: Mapping[str, tuple[str, ...]]) -> None:
        if not key.startswith(folders[self._role]) or ".." in key.split("/"):
            raise PlaceError(f"{self._role} does not reach {key}.")
