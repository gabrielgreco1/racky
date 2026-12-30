"""O que um conserto feito na nuvem deixou (`08-conserto-na-nuvem.md`), lido daqui: a ficha `fix/<incidente>` e os arquivos em `repair/`.

Quem escreveu foi um modelo, longe daqui: caminho, tamanho, travas e resumo são conferidos de novo, e nada disto roda no serviço.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from racky.control import words
from racky.places import package
from racky.ports import Files, State, safe_key
from racky.repair import box, locks

PROOFS, LARGEST = 12, 1_000_000        # linhas do que se provou que cabem na tela, e bytes de um veredito


def fixed(state: State, sha256: str) -> Mapping[str, Any]:
    """A ficha do conserto que deu neste código; vazia quando não foi um."""
    return next((doc.data for doc in state.list("fix", limit=1000) if doc.data.get("new") == sha256), {})


def content(files: Files, fix: Mapping[str, Any], base: Mapping[str, bytes]) -> dict[str, bytes]:
    """O pacote que foi provado, montado de novo sobre `base`. `box.Bad` quando não é ele, ou quando muda o que um conserto não pode."""
    data = files.get(_key("tried", fix))
    if data is None:
        raise box.Bad("What it wrote is not kept any more.")
    new = box.merged(base, box.tried(data)[0])
    if package.digest(new) != fix.get("new"):
        raise box.Bad("This is not what was tested.")
    if bad := locks.code(base, new, str(fix.get("node"))).bad:
        raise box.Bad(bad[0])
    return new


def tested(files: Files, fix: Mapping[str, Any]) -> tuple[dict[str, str], ...]:
    """O que o juiz provou, uma linha cada: o começo do relatório dele. Sem veredito deste código, nada foi provado."""
    try:
        data = files.get(_key("verdict", fix)) or b""
        verdict = json.loads(data) if len(data) <= LARGEST else None
    except (ValueError, RecursionError):
        return ()
    if not isinstance(verdict, dict) or verdict.get("ok") is not True or verdict.get("new") != fix.get("new"):
        return ()
    lines = str(verdict.get("report") or "").partition("\n\n")[0].splitlines()
    return tuple({"text": words.short(line.removeprefix("- "), 200), "state": "ok"} for line in lines[:PROOFS] if line.startswith("- "))


def _key(kind: str, fix: Mapping[str, Any]) -> str:
    id, number = fix.get("repair"), fix.get("round")
    if not all(isinstance(one, str) for one in (id, fix.get("node"), fix.get("incident"))) or not isinstance(number, int) or safe_key(id) != id or "/" in id or ".." in id:
        raise box.Bad("The record of this fix is torn.")
    return box.key(kind, id, number)
