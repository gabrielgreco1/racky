"""Uma casa de mentira para testar as peças do serviço: disco e relógio de verdade numa pasta temporária, e um dublê conferido para cada peça.

    parts = house(self)                          # tudo dublê
    parts = house(self, plans=Plans)             # a peça de verdade, com as outras de dublê
    parts.bridge.ask.side_effect = app(open=None, **{"vault.get": {"state": "missing"}})

Um dublê aceita só o que o contrato em `parts.py` tem, com os mesmos argumentos. Devolve o que "nada aconteceu" devolveria.
"""

from __future__ import annotations

import json
import tempfile
import unittest
import unittest.mock
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from racky.control import look, parts as contracts
from racky.control.gate import Who
from racky.control.jobs import Jobs
from racky.control.parts import Dev, Parts
from racky.control.server import Problem
from racky.control.store import Link, Store

PERSON, PAGE, AGENT = Who("app"), Who("web", "web-abc123"), Who("agent")
NOTHING: dict[str, dict[str, Any]] = {
    "bridge": {"on": False, "pushed": None}, "vault": {"read": None, "state": "missing", "unlock": "ok"}, "watch": {"seen": None, "looks": [], "places": {}},
    "plans": {"accounts": [], "found": [], "terminal": [], "adoptable": []}, "changes": {"live": None, "running": {}, "undoes": ()}, "fix": {"heard": False},
    "agents": {"stages": {}, "state": None}, "signin": {"missing": [], "document": None, "secrets": {}}, "connections": {"saved": []}, "chat": {"talk": [], "document": None, "picture": None},
    "apps": {"logo": None}, "actions": {"do": {"ok": True}}, "cli": {"run": {"out": "", "err": "", "code": 0}}, "approvals": {}, "harness": {}, "computers": {}}


class Clock:
    """O relógio da casa: só anda quando o teste manda."""

    def __init__(self, at: float = 1_798_120_800.0):   # 24 dez 2026, 14:00 em UTC
        self.at = at

    def __call__(self) -> float:
        return self.at

    def pass_(self, seconds: float) -> None:
        self.at += seconds


def house(test: unittest.TestCase, *, dev: Dev = Dev(), **real: Callable[[Parts], Any]) -> Parts:
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    root = Path(folder.name).resolve()
    clock = Clock()
    parts = Parts(root / "home", Store(root / "home", now=clock), root / "work", jobs=Jobs(), dev=dev, now=clock, version="0.4.0")
    for name, contract in contracts.PIECES.items():
        fake = unittest.mock.create_autospec(contract, instance=True)
        for member, value in NOTHING[name].items():
            if isinstance(getattr(contract, member, None), property) or not callable(getattr(contract, member, None)):
                setattr(fake, member, value)
            else:
                getattr(fake, member).return_value = value
        setattr(parts, name, fake)
    parts.watch.look.side_effect = lambda name: look.take(parts, name)
    parts.watch.looks.side_effect = lambda: [look.take(parts, name) for name in parts.store.names()]
    parts.bridge.ask.side_effect = app()
    for name, piece in real.items():
        setattr(parts, name, piece(parts))
    return parts


def app(**answers: Any) -> Callable[..., Any]:
    """O app do outro lado da ponte. Valor = a resposta; função = chamada com os `args`; exceção = lançada. O que não está aqui: sem app."""
    def ask(op: str, args: Mapping[str, Any] | None = None, *, wait: float = 20.0) -> Any:
        if op not in answers:
            raise Problem("Open Racky to use this.")
        answer = answers[op]
        if isinstance(answer, Exception):
            raise answer
        return answer(dict(args or {})) if callable(answer) else answer
    return ask


def pipeline(parts: Parts, name: str = "daily-orders", *, files: Mapping[str, Any] | None = None, **about: Any) -> Path:
    """Um pipeline pequeno na casa, só com a biblioteca: câmbio → limpeza → conferência → SQLite. `files` = mais arquivos, ou outros no lugar destes."""
    folder = parts.work / name
    design = {"racky": 1, "name": name, "place": "mac", "zone": "America/Sao_Paulo", "mode": "live", "nodes": [
        {"id": "rates", "kind": "source", "title": "Rates", "connector": "exchange_rates", "config": {"base": "USD", "currencies": ["BRL"]}, "start": {"every": "6h"}},
        {"id": "clean", "kind": "step", "title": "Clean", "after": ["rates"], "code": "steps/clean.py"},
        {"id": "checks", "kind": "check", "title": "Checks", "after": ["clean"], "rules": [{"rule": "above", "field": "rate", "value": 0}]},
        {"id": "table", "kind": "destination", "title": "rates", "after": ["checks"], "connector": "sqlite", "config": {"table": "rates"}, "key": ["date", "base", "currency"]}], **about}
    content = {"pipeline.json": design, "steps/clean.py": "def clean(row, ctx):\n    return row\n", **(files or {})}
    for file, data in content.items():
        path = folder / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data, indent=1), "utf-8")
    if name not in parts.store.names():
        parts.store.add(name, Link(str(folder), asked="Every rate, every hour", session="s-1"))
    return folder
