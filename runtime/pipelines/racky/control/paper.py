"""O relatório de uma prova: o que está certo, o que está errado e o que dá para ler. As linhas e o log vieram de fora: entram como dado, sem caractere
escondido e em tamanho de ler."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from racky import values
from racky.control import words
from racky.control.parts import Report

SHOWN, LOGS = 5, 30   # linhas de cada nó e linhas de log no texto

Rows = list[dict[str, Any]]


@dataclass(slots=True)
class Paper:
    """O relatório enquanto é escrito."""

    good: list[str] = field(default_factory=list)
    bad: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    more: list[str] = field(default_factory=list)   # linhas e log, no fim
    refused: bool = False

    def must(self, ok: bool, good: str, bad: str) -> None:
        (self.good if ok else self.bad).append(good if ok else bad)

    def rows(self, title: str, rows: Sequence[Mapping[str, Any]]) -> None:
        if rows:
            self.more += ["", f"{title} ({words.many(len(rows), 'row')}{f', the first {SHOWN}' if len(rows) > SHOWN else ''}):", *map(one_line, rows[:SHOWN])]

    def log(self, lines: Sequence[str]) -> None:
        if lines:
            some = list(dict.fromkeys(words.short(words.visible(one), 300) for one in lines))
            self.more += ["", "The code wrote, with ctx.log:", *(f"- {one}" for one in some[:LOGS]),
                          *([f"- and {len(some) - LOGS} more"] if len(some) > LOGS else [])]

    def report(self, end: str, guide: str, rows: Mapping[str, Rows] = {}, says: Mapping[str, list[str]] = {}, waits: str = "") -> Report:
        lines = [f"Not good yet, {words.many(len(self.bad), 'thing')} to fix:", *(f"- {one}" for one in self.bad)] if self.bad else []
        lines += [f"How it works: racky pipeline guide {guide}"] if self.bad and guide else []   # quem conserta numa sessão só dele não tem terminal
        lines += [*(["", "Good:"] if self.bad and self.good else []), *(f"- {one}" for one in self.good)]
        lines += ["", "To know:", *(f"- {one}" for one in self.notes)] if self.notes else []
        lines += ["", f"The person has to read this one: {waits}."] if waits and not self.bad else []
        marked = tuple({"text": one, "state": state} for state, some in (("bad", self.bad), ("ok", self.good)) for one in some)
        return Report(not self.bad, marked, "\n".join([*lines, *self.more, "", end]).strip(), rows, says, waits, self.refused)


def one_line(row: Mapping[str, Any]) -> str:
    return words.short(words.visible(json.dumps({name: value for name, value in values.plain(dict(row)).items() if name != "_trace"}, ensure_ascii=False)),
                       1200)


def troubled(error: Mapping[str, Any], where: str = "") -> str:
    """Um erro do código numa frase: onde, o que e a linha."""
    at = f"{where}{error['file']}, line {error['line']}: " if error.get("file") and error.get("line") else ""
    code = f"  |  {words.short(str(error['code']).strip(), 160)}" if error.get("code") else ""
    return words.visible(f"{at}{words.short(str(error.get('text') or 'it stopped'), 600)}{code}")


def failed(one: Mapping[str, Any], where: str = "") -> str:
    """Um problema que o motor achou num nó, com uma linha de exemplo."""
    example = next((each["row"] for each in one.get("examples") or () if each.get("row")), None)
    text = troubled(one, where)
    like = f" Rows stopped there, for example {one_line(example)}" if example else ""
    said = f"{words.visible(one['title'])}. {text}{'' if text.endswith('.') else '.'}{like}"
    return f"{one['node']}: {said}" if one["node"] else said
