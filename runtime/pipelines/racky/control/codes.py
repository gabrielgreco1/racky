"""A forma dos códigos que os apps mandam de verdade: a loja diz `5743` e a transportadora diz `NW-005743`.

A história inventada tem os mesmos pedidos em todas as fontes, e quem a escreve põe o mesmo código nas duas. O teste passa, o cruzamento vai para o ar e nenhuma
linha acha a outra. Por isso cada leitura de verdade deixa aqui a forma dos códigos dela (nunca as linhas), e a história não vale enquanto junta dois campos que
de verdade não são iguais. Comparar as formas, e não os códigos, é o que funciona com uma página só: os cem primeiros de cada app podem ser pedidos diferentes."""

from __future__ import annotations

import collections
import itertools
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from racky.control import words

ENOUGH, MOST, SURE = 5, 3, .9      # códigos para conhecer um campo; formas que ele pode ter; a parte deles que cabe nelas
LONGEST, SHORTEST = 40, 3          # um texto maior não é código; "1" nas duas pontas pode ser quantidade, e não prova que alguém quis juntar
SHOWN = 6

Codes = Mapping[str, Mapping[str, Any]]      # "<tabela>.<campo>" → {"forms": [...], "like": "5743"}


def form(text: str) -> str:
    """"NW-005743" → "A-0", "5743" → "9", "ab12" → "a9". O zero na frente conta: "0042" e "42" não são o mesmo texto."""
    return re.sub(r"[0-9]+", lambda found: "0" if found[0][0] == "0" and len(found[0]) > 1 else "9", re.sub(r"[a-z]+", "a", re.sub(r"[A-Z]+", "A", text)))


def of(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """O que estas linhas de verdade ensinam. Um campo sem forma certa, como um nome ou um identificador sorteado, fica de fora."""
    seen: dict[str, dict[str, None]] = collections.defaultdict(dict)
    for row in rows:
        for place, text in _codes(row):
            seen[f"{row.get('_table', '')}.{place}"][text] = None
    found = {}
    for place, texts in seen.items():
        forms = collections.Counter(map(form, texts)).most_common(MOST)
        if len(texts) >= ENOUGH and sum(many for _, many in forms) >= SURE * len(texts):
            found[place] = {"forms": [one for one, _ in forms], "like": next(text for text in texts if form(text) == forms[0][0])}
    return found


def apart(story: Any, known: Mapping[str, Codes]) -> list[str]:
    """Os campos que a história junta e que de verdade vêm escritos de outro jeito. `known`: fonte → o que ela já mostrou."""
    if not isinstance(story, Mapping):
        return []
    told: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
    for source, tables in story.items():
        for table, rows in tables.items() if source in known and isinstance(tables, Mapping) else ():
            for row in rows if isinstance(rows, list) else ():
                for place, text in _codes(row) if isinstance(row, Mapping) else ():
                    if len(text) >= SHORTEST:
                        told[source, f"{table}.{place}"].add(text)
    wrong = []
    for (one, two) in itertools.combinations(told, 2):
        left, right, same = known[one[0]].get(one[1]), known[two[0]].get(two[1]), sorted(told[one] & told[two])
        if one[0] != two[0] and left and right and same and not {*left["forms"]} & {*right["forms"]}:
            wrong.append(f"The story joins {one[1]} of {one[0]} with {two[1]} of {two[0]}, both {_said(same[0])}. The real ones are not equal: "
                         f"{one[0]} sends {_said(left['like'])} and {two[0]} sends {_said(right['like'])}. Write each one in the story as its app sends it, "
                         f"and make the step turn both into the same code.")
    return wrong[:SHOWN]


def _said(text: str) -> str:
    return json.dumps(words.short(text, LONGEST), ensure_ascii=False)


def _codes(row: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    for name, value in row.items():
        if not name.startswith("_"):
            yield from _inside(name, value)


def _inside(place: str, value: Any) -> Iterator[tuple[str, str]]:
    if isinstance(value, Mapping):
        for name, one in value.items():
            yield from _inside(f"{place}.{name}", one)
    elif isinstance(value, (list, tuple)):
        for one in value:
            yield from _inside(place, one)
    elif isinstance(value, (str, int)) and not isinstance(value, bool):
        text = str(value).strip()
        if 0 < len(text) <= LONGEST and any(letter.isdigit() for letter in text):
            yield place, text
