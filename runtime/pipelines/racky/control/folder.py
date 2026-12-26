"""A pasta de um pipeline e o pacote dela: abrir, escrever e trocar um valor do `pipeline.json` sem mexer no resto. Para `plans.py` e `changes.py`."""

from __future__ import annotations

import functools
import io
import json
import os
import re
import zipfile
from collections.abc import Callable, Sequence
from json.decoder import scanstring
from pathlib import Path, PurePosixPath
from typing import Any

from racky import model
from racky.control import words
from racky.control.parts import Files
from racky.control.server import Problem
from racky.engine.worker import PACKAGES

OURS, LIBRARY, READY = "pipeline/", "racky/library/", f"pipeline/{PACKAGES}/"
DESIGN, ASKED = "pipeline/pipeline.json", "pipeline/requirements.txt"
_DECODE = json.JSONDecoder()
_BLANK = re.compile(r"[ \t\r\n]*")


# O pacote --------------------------------------------------------------------------------------------------------------------------------
def theirs(file: str) -> bool:
    """O que troca com o pipeline no ar e a pessoa pode ler: não o motor, nem os pacotes de `requirements.txt`, que ninguém leria linha por linha."""
    return file.startswith((OURS, LIBRARY)) and not file.startswith(READY)


def unzipped(data: bytes) -> Files:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def wanted(content: Files) -> list[str]:
    """Os pacotes que `requirements.txt` pede, sem comentário nem linha vazia."""
    return [line for one in content.get(ASKED, b"").decode(errors="replace").splitlines() if (line := one.partition("#")[0].strip())]


def shown(file: str) -> str:
    """O nome de um arquivo do pacote como a pessoa o vê na pasta; um conector do Racky aparece como `connectors/<app>`."""
    return words.visible(file.removeprefix(OURS) if file.startswith(OURS) else f"connectors/{file.removeprefix(LIBRARY)}")


def inside(file: str) -> PurePosixPath:
    path = PurePosixPath(file)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise Problem(f"This code has a file outside of its folder: {words.short(file, 80)}.", 409)
    return path


def spread(content: Files, folder: Path) -> None:
    """Numa pasta, como o motor abre o código ao trocar (`swap`): os conectores do Racky vão para dentro dela."""
    for file, data in content.items():
        if file.startswith((OURS, LIBRARY)):
            path = folder / inside(file.removeprefix(OURS) if file.startswith(OURS) else f"connectors/{file.removeprefix(LIBRARY)}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)


def write(path: Path, data: bytes) -> None:
    """Troca o arquivo inteiro, com a permissão que ele tinha: um agente pode estar lendo."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    part = path.with_name(f".{path.name}.racky")
    part.write_bytes(data)
    part.chmod(mode)
    os.replace(part, path)


# O desenho -------------------------------------------------------------------------------------------------------------------------------
def rewritten(folder: Path, edit: Callable[[str, dict[str, Any]], str]) -> str:
    """O pipeline.json da pasta depois de `edit(texto, dados)`, sem gravar. Só reclama do que ESTA mudança estraga: a pasta pode estar no meio de uma
    construção."""
    try:
        text = (folder / "pipeline.json").read_text("utf-8")
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError
    except (OSError, ValueError):
        raise Problem("pipeline.json cannot be read right now. Try again in a moment.", 409) from None
    new = edit(text, data)
    before = {str(one) for one in _problems(data, folder)}
    wrong = next((one for one in _problems(json.loads(new), folder) if str(one) not in before and one.kind == "wrong"), None)
    if wrong:
        raise Problem(f"{wrong.path.rpartition('].')[2]} {wrong.message} {wrong.hint}".strip())
    return new


def node_at(data: dict[str, Any], node: str) -> tuple[str, int]:
    """Onde este nó está em `nodes`."""
    at = next((place for place, one in enumerate(data.get("nodes") or ()) if isinstance(one, dict) and one.get("id") == node), None)
    if at is None:
        raise Problem("This step is not in the pipeline any more.", 404)
    return "nodes", at


def put(text: str, path: tuple[str | int, ...], value: Any) -> str:
    """Troca, acrescenta ou, com None ou "", tira um valor de um JSON já conferido, sem tocar no resto."""
    at, gone = _skip(text, 0), value is None or value == ""
    for depth, step in enumerate(path):
        if isinstance(step, int):
            at = _skip(text, at + 1)
            for _ in range(step):
                at = _skip(text, _skip(text, _end(text, at)) + 1)
            continue
        members = _members(text, at)
        known = next((one for one in members if one[0] == step), None)
        if known is None:
            value = functools.reduce(lambda inner, name: {name: inner}, reversed(path[depth + 1:]), value)
            return text if gone else _added(text, at, members, f"{json.dumps(step)}: {json.dumps(value, ensure_ascii=False)}")
        if depth == len(path) - 1:
            return _cut(text, at, members, known) if gone else text[:known[2]] + json.dumps(value, ensure_ascii=False) + text[known[3]:]
        at = known[2]
        if text[at] not in "{[":  # um `null` no lugar do objeto
            return text if gone else put(text, path[:depth + 1], functools.reduce(lambda inner, name: {name: inner}, reversed(path[depth + 1:]), value))
    return text


def _members(text: str, at: int) -> list[tuple[str, int, int, int]]:
    """(nome, onde ele começa, onde o valor começa, onde termina) de cada par do objeto que começa em `at`."""
    found, at = [], _skip(text, at + 1)
    while text[at] != "}":
        name, colon = scanstring(text, at + 1)
        value = _skip(text, _skip(text, colon) + 1)
        found.append((name, at, value, _end(text, value)))
        at = _skip(text, found[-1][3])
        at = _skip(text, at + 1) if text[at] == "," else at
    return found


def _added(text: str, at: int, members: Sequence[tuple[str, int, int, int]], pair: str) -> str:
    if not members:
        return text[:at + 1] + pair + text[_skip(text, at + 1):]
    begins, end = members[-1][1], members[-1][3]
    before = text[len(text[:begins].rstrip(" \t\r\n")):begins]  # a mesma quebra e o mesmo recuo do vizinho
    return f"{text[:end]},{before or ' '}{pair}{text[end:]}"


def _cut(text: str, at: int, members: Sequence[tuple[str, int, int, int]], gone: tuple[str, int, int, int]) -> str:
    place = members.index(gone)
    if place:
        return text[:members[place - 1][3]] + text[gone[3]:]
    return text[:gone[1]] + text[members[1][1]:] if len(members) > 1 else text[:at + 1] + text[_skip(text, gone[3]):]


def _skip(text: str, at: int) -> int:
    return _BLANK.match(text, at).end()


def _end(text: str, at: int) -> int:
    return _DECODE.raw_decode(text, at)[1]


def _problems(data: Any, folder: Path) -> list[model.Problem]:
    try:
        model.parse(data, folder)
    except model.Invalid as error:
        return error.problems
    return []

__all__ = ["ASKED", "DESIGN", "LIBRARY", "OURS", "READY", "inside", "node_at", "put", "rewritten", "shown", "spread", "theirs", "unzipped", "wanted", "write"]
