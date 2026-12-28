"""O "não" da pessoa. Ela voltou de um conserto que entrou sozinho: o próximo daquela parte, para o mesmo tipo de problema, espera por ela.

Mora em `meta/auto_fix`, no campo `asks` = {parte: [tipo do incidente]}. Quem grava é o serviço, junto com o "Go back"; quem lê é o motor na nuvem e o serviço
no Mac, antes de um conserto entrar sozinho. Sai quando a pessoa aprova um conserto da parte, ou quando desliga e liga de novo: ligar grava a ficha do zero.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from racky.ports import State

WENT_BACK = "you went back from the last fix of this part"
ANY = ""        # o incidente já não existe: vale para qualquer tipo


def waits(auto_fix: Mapping[str, Any] | None, node: str, kind: object) -> bool:
    return not {ANY, kind}.isdisjoint(((auto_fix or {}).get("asks") or {}).get(node, ()))


def kind(state: State, incident: str) -> str:
    doc = state.get("incident", incident) if incident else None
    return str(doc.data.get("kind") or ANY) if doc else ANY


def went_back(state: State, node: str, incident: str) -> bool:
    doc = state.get("meta", "auto_fix")
    return waits(doc.data if doc else None, node, kind(state, incident))


def add(auto_fix: Mapping[str, Any], node: str, kind: str) -> dict[str, Any]:
    old = auto_fix.get("asks") or {}
    return {**auto_fix, "asks": {**old, node: sorted({*old.get(node, ()), kind})}}


def drop(auto_fix: Mapping[str, Any], node: str) -> dict[str, Any]:
    old = auto_fix.get("asks") or {}
    return {**auto_fix, "asks": {one: kinds for one, kinds in old.items() if one != node}} if node in old else dict(auto_fix)
