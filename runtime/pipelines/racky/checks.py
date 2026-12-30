"""Conferência: o que uma linha, ou o resultado inteiro de uma corrida, tem que cumprir antes de chegar ao destino.

Uma regra é `{"rule": "above", "field": "price_brl", "value": 0, "title": "price above zero"}`. `RULES` diz o que cada uma pede.

- De linha: `present`, `empty`, `above`, `below`, `between`, `one_of`, `not_one_of`, `matches`, `type`. `row` serve ao `check` de um pipeline live
  e ao `when`.
- De conjunto: `unique`, `rows_at_least`, `rows_within`, `fresh`, `total_within`. Só `whole` responde, e ela confere também as de linha.
- De aviso: `passed`, a única que muda com o relógio. `due` diz QUANDO uma linha vai cumprir todas as regras de um aviso.

Valor vazio não cumpre regra nenhuma, senão uma compra sem total passaria no filtro "acima de 1000". Numa coluna que pode vir vazia, a regra
leva `"or_empty": true`. Só `empty` e `not_one_of` aceitam vazio: um pedido sem situação ainda não foi entregue. Número escrito em texto não é
número: quem limpa é `clean`, antes daqui.

`rows_within` e `total_within` comparam com a última corrida BOA. O motor guarda o que `measure` devolve dela e entrega em `last`.
"""

from __future__ import annotations

import datetime as dt
import re
import time
import zoneinfo
from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal
from typing import Any, NamedTuple

from racky import clean, values

SHOWN = 20         # linhas ruins que voltam com cada regra
MAX_TEXT = 2_000   # letras que `matches` compara: uma expressão lenta num texto enorme pararia o motor
MAX_AHEAD = 86400  # segundos no futuro que `fresh` aceita; mais que isso é data errada, e esconderia que o resto está velho

Rule = Mapping[str, Any]
Row = Mapping[str, Any]


# Uma linha -----------------------------------------------------------------------------------------------------------------------
def row(rules: Iterable[Rule], row: Row) -> list[str]:
    """Os motivos para esta linha não passar, prontos para a tela. Lista vazia: ela cumpre tudo."""
    return [reason for rule in rules if (reason := _reason(rule, row))]


def _reason(rule: Rule, row: Row) -> str | None:
    if rule["rule"] not in _ROW:
        raise ValueError(f'"{rule["rule"]}" is not a rule for one row.')
    value = row.get(rule["field"])
    if _empty(value):
        return None if rule.get("or_empty") or rule["rule"] in _BLANK else f"{rule['field']} is empty"
    wrong = _ROW[rule["rule"]](value, rule)
    return f"{rule['field']} is {_shown(value)}, {wrong}" if wrong else None


def _present(value: Any, rule: Rule) -> str | None:
    return None  # valor vazio nem chega aqui


def _blank(value: Any, rule: Rule) -> str | None:
    return "not empty"


def _ordered(value: Any, rule: Rule) -> str | None:
    limits = [rule[name] for name in ("value", "min", "max") if name in rule]
    found, measured = _measure(value), [_limit(one) for one in limits]
    if type(found) is not type(measured[0]):
        return "not a number" if isinstance(measured[0], Decimal) else "not a date or a time"
    if _ORDER[rule["rule"]](found, *measured):
        return None
    return f"not {rule['rule']} {' and '.join(clean.show(one, 'number') for one in limits)}"


_ORDER: dict[str, Callable[..., bool]] = {
    "above": lambda found, limit: found > limit, "below": lambda found, limit: found < limit,
    "between": lambda found, least, most: least <= found <= most,
}


def _listed(value: Any, rule: Rule) -> str | None:
    if _key(value) in [_key(one) for one in rule["values"]]:
        return None
    return f"not one of {', '.join(map(clean.show, rule['values'][:5]))}{' and others' if len(rule['values']) > 5 else ''}"


def _unlisted(value: Any, rule: Rule) -> str | None:
    return None if _listed(value, rule) else "one of those that are left out"


def _matching(value: Any, rule: Rule) -> str | None:
    text = clean.show(value)
    return None if len(text) <= MAX_TEXT and re.fullmatch(rule["pattern"], text) else f"not like {rule['pattern']}"


def _typed(value: Any, rule: Rule) -> str | None:
    """O valor é do tipo da coluna. Se ela é de texto (e-mail, telefone, CPF), `clean` também tem que conseguir ler."""
    kind, found = clean.TYPES[rule["type"]], values.type_of(value)
    good = found == kind.column or (found, kind.column) == ("integer", "decimal")
    if good and found == "text":
        try:
            kind.function(value)
        except clean.Unreadable:
            good = False
    return None if good else f"not valid as {rule['type']}"


_ROW: dict[str, Callable[[Any, Rule], str | None]] = {
    "present": _present, "empty": _blank, "above": _ordered, "below": _ordered, "between": _ordered, "one_of": _listed, "not_one_of": _unlisted,
    "matches": _matching, "type": _typed}
_BLANK = ("empty", "not_one_of")  # as que um valor vazio cumpre


# O relógio -----------------------------------------------------------------------------------------------------------------------
def due(rules: Iterable[Rule], row: Row, zone: str) -> float | None:
    """Desde quando esta linha cumpre TODAS as regras, em segundos desde 1970, se nada nela mudar: um momento que ainda não chegou é a hora de
    avisar. 0 = sem regra de tempo, já vale. None = não vale, e só uma mudança na linha pode fazer valer.

    `passed`: um dia sem hora só passa quando o dia seguinte começa no `zone`. Lança `ValueError` quando a coluna não tem uma data: um aviso que
    nunca dispara calado é pior que um erro.
    """
    since = 0.0
    for rule in rules:
        if rule["rule"] != "passed":
            if _reason(rule, row):
                return None
            continue
        value = row.get(rule["field"])
        if _empty(value):
            return None
        moment = values.rich(value, "time" if len(value) > 10 else "date") if isinstance(value, str) else value
        if not isinstance(moment, dt.date):
            raise ValueError(f"{rule['field']} is {_shown(value)}, not a date")
        since = max(since, _passes(moment, _wait(rule.get("after")), zoneinfo.ZoneInfo(zone)).timestamp())
    return since


def _passes(moment: dt.date, wait: dt.timedelta, zone: zoneinfo.ZoneInfo) -> dt.datetime:
    if isinstance(moment, dt.datetime):
        return (moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)) + wait
    first = dt.datetime.combine(moment + dt.timedelta(days=wait.days + 1), dt.time(), zone)
    return first + dt.timedelta(seconds=wait.seconds)


def _wait(given: Any) -> dt.timedelta:
    found = _LONG.fullmatch(given) if isinstance(given, str) else None
    return dt.timedelta(**{{"m": "minutes", "h": "hours", "d": "days"}[found[2]]: int(found[1])}) if found else dt.timedelta()


_LONG = re.compile(r"(\d{1,4})\s*(m|h|d)")


# O conjunto ----------------------------------------------------------------------------------------------------------------------
class _Run(NamedTuple):
    rows: Sequence[Row]
    last: Mapping[str, Any]
    now: float


Answer = tuple[bool, str, list[Row]]  # se passou, o que dizer, e as linhas ruins


def whole(rules: Iterable[Rule], rows: Iterable[Row], last: Mapping[str, Any] | None = None,
          now: float | None = None) -> list[dict[str, Any]]:
    """Cada regra contra todas as linhas: `{"title", "state": "ok"|"bad", "text", "rows"}`. `rows` tem as primeiras linhas ruins.

    `last` é o que `measure` devolveu da última corrida boa. Sem ela não há com o que comparar, e a regra passa dizendo isso.
    """
    run = _Run(list(rows), last or {}, time.time() if now is None else now)
    done = []
    for rule in rules:
        good, text, bad = _SET.get(rule["rule"], _each)(rule, run)
        done.append({"title": title(rule), "state": "ok" if good else "bad", "text": text, "rows": bad[:SHOWN]})
    return done


def measure(rules: Iterable[Rule], rows: Iterable[Row]) -> dict[str, Any]:
    """O que guardar de uma corrida boa para comparar com a próxima, já em JSON puro."""
    rows = list(rows)
    fields = [rule["field"] for rule in rules if rule["rule"] == "total_within"]
    return {"rows": len(rows), "totals": {field: format(_total(rows, field), "f") for field in fields}}


def _each(rule: Rule, run: _Run) -> Answer:
    bad = [(one, reason) for one in run.rows if (reason := _reason(rule, one))]
    if not bad:
        return True, _rows(run.rows), []
    return False, f"{len(bad):,} of {_rows(run.rows)}: {bad[0][1]}", [one for one, _ in bad]


def _unique(rule: Rule, run: _Run) -> Answer:
    """Vazio não repete vazio, como num banco: quem não deixa faltar é `present`."""
    groups: dict[tuple[Any, ...], list[Row]] = {}
    for one in run.rows:
        parts = [one.get(field) for field in rule["fields"]]
        if not any(map(_empty, parts)):
            groups.setdefault(tuple(map(_key, parts)), []).append(one)
    again = [group for group in groups.values() if len(group) > 1]
    if not again:
        return True, _rows(run.rows), []
    many, example = sum(len(group) - 1 for group in again), [clean.show(again[0][0][field])[:60] for field in rule["fields"]]
    return False, f"{many:,} of {_rows(run.rows)} repeated: {', '.join(example)}", [one for group in again for one in group]


def _enough(rule: Rule, run: _Run) -> Answer:
    return len(run.rows) >= rule["value"], _rows(run.rows), []


def _rows_within(rule: Rule, run: _Run) -> Answer:
    return _compared(_rows(run.rows), Decimal(len(run.rows)), run.last.get("rows"), rule["percent"])


def _total_within(rule: Rule, run: _Run) -> Answer:
    field = rule["field"]
    odd = [one for one in run.rows if not _empty(one.get(field)) and not isinstance(_measure(one[field]), Decimal)]
    if odd:
        return False, f"{len(odd):,} of {_rows(run.rows)}: {field} is {_shown(odd[0][field])}, not a number", odd
    total = _total(run.rows, field)
    return _compared(f"{clean.show(total, 'number')} in {field}", total, run.last.get("totals", {}).get(field), rule["percent"])


def _compared(text: str, found: Decimal, before: Any, percent: Any) -> Answer:
    """Contra a última corrida boa. De zero não se tira porcentagem: vale como a primeira vez, senão um dia vazio travaria os seguintes."""
    old = Decimal(before or 0)
    if not old:
        return True, f"{text}. Nothing to compare with yet.", []
    change = (found - old) * 100 / abs(old)
    return abs(change) <= _exact(percent), f"{text}, {clean.show(old, 'number')} last time ({change:+,.1f}%)", []


def _fresh(rule: Rule, run: _Run) -> Answer:
    seen = []
    for one in run.rows:
        value = one.get(rule["field"])
        if isinstance(value, dt.date) and (age := run.now - _measure(value).timestamp()) >= -MAX_AHEAD:
            seen.append((age if isinstance(value, dt.datetime) else age - 86400, value))  # um dia sem hora vale até o fim dele
    if not seen:
        return False, f"no row says when in {rule['field']}", []
    age, newest = min(seen, key=lambda one: one[0])
    text = f"the newest is {_age(age)} old" if isinstance(newest, dt.datetime) else f"the newest is from {newest}"
    return age <= rule["hours"] * 3600, text, []


_SET: dict[str, Callable[[Rule, _Run], Answer]] = {
    "unique": _unique, "rows_at_least": _enough, "rows_within": _rows_within, "fresh": _fresh, "total_within": _total_within}


# Valores -------------------------------------------------------------------------------------------------------------------------
def _empty(value: Any) -> bool:
    if isinstance(value, str):
        return not value.strip()
    return value is None or value != value or value in ([], {})


def _exact(number: int | float | Decimal) -> Decimal:
    return Decimal(repr(number)) if isinstance(number, float) else Decimal(number)


def _measure(value: Any) -> Any:
    """Um número (`Decimal`) ou um momento (`datetime` com fuso), que se comparam. O resto dá None."""
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return _exact(value)
    if isinstance(value, dt.date):
        moment = value if isinstance(value, dt.datetime) else dt.datetime.combine(value, dt.time())
        return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)
    return None


def _limit(given: Any) -> Any:
    """O limite escrito na regra: um número, ou uma data em texto ISO, que é como ela cabe num JSON. None se não serve de limite."""
    found = _measure(values.rich(given, "time" if len(given) > 10 else "date") if isinstance(given, str) else given)
    return None if isinstance(found, Decimal) and not found.is_finite() else found  # 1e999 num JSON é infinito


def _key(value: Any) -> Any:
    """O que faz dois valores serem o mesmo: 1 é 1.0 mas não é true, e uma data é o texto ISO dela."""
    found = _measure(value)
    return found if isinstance(found, Decimal) else values.dumps(values.plain(value))


def _total(rows: Iterable[Row], field: str) -> Decimal:
    found = [_measure(one[field]) for one in rows if not _empty(one.get(field))]
    return sum((number for number in found if isinstance(number, Decimal)), Decimal(0))


def _shown(value: Any) -> str:
    if isinstance(value, str):
        return f'"{value[:57]}..."' if len(value) > 60 else f'"{value}"'
    return clean.show(value, "number")[:60]


def _rows(rows: Sequence[Row]) -> str:
    return f"{len(rows):,} row{'' if len(rows) == 1 else 's'}"


def _age(seconds: float) -> str:
    size, name = next((size, name) for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")) if seconds >= 2 * size or size == 60)
    many = max(0, int(seconds // size))
    return f"{many:,} {name}{'' if many == 1 else 's'}"


# O que se escreve numa regra -----------------------------------------------------------------------------------------------------
def _text(given: Any) -> bool:
    return isinstance(given, str) and bool(given.strip())


def _number(given: Any) -> bool:
    return isinstance(_limit(given), Decimal) and given >= 0


def _pattern(given: Any) -> bool:
    try:
        re.compile(given)
    except (re.error, TypeError, RecursionError, OverflowError):
        return False
    return isinstance(given, str)


def _list_of(kinds: type | tuple[type, ...]) -> Callable[[Any], bool]:
    return lambda given: isinstance(given, list) and bool(given) and all(isinstance(one, kinds) and not _empty(one) for one in given)


Part = tuple[Callable[[Any], bool], str]  # se o que foi escrito serve, e o que deveria ser
_FIELD: Part = (_text, "the name of a column.")
_LIMIT: Part = (lambda given: _limit(given) is not None, 'a number, or a date like "2026-12-23".')
_PERCENT: Part = (_number, "a number, like 10.")
_TITLE: dict[str, Part] = {"title": (_text, "a short text for the screen.")}
_OR_EMPTY: dict[str, Part] = {"or_empty": (lambda given: isinstance(given, bool), "true or false.")}
_AFTER: dict[str, Part] = {"after": (lambda given: isinstance(given, str) and bool(_LONG.fullmatch(given)), 'how long after it, like "5d" or "12h".')}
RULES: dict[str, dict[str, Part]] = {
    "present": {"field": _FIELD},
    "empty": {"field": _FIELD},
    "above": {"field": _FIELD, "value": _LIMIT},
    "below": {"field": _FIELD, "value": _LIMIT},
    "between": {"field": _FIELD, "min": _LIMIT, "max": _LIMIT},  # os dois limites passam
    "one_of": {"field": _FIELD, "values": (_list_of((str, int, float)), 'a list, like ["paid", "shipped"].')},
    "not_one_of": {"field": _FIELD, "values": (_list_of((str, int, float)), 'a list, like ["delivered", "canceled"].')},
    "passed": {"field": _FIELD},  # e `after`, que pode faltar
    "matches": {"field": _FIELD, "pattern": (_pattern, "a regular expression for the whole value, like [A-Z]{3}[0-9]+")},
    "type": {"field": _FIELD, "type": (lambda given: _text(given) and given in clean.TYPES, f"one of {', '.join(clean.TYPES)}.")},
    "unique": {"fields": (_list_of(str), 'a list of columns that together never repeat, like ["order_id"].')},
    "rows_at_least": {"value": (lambda given: _number(given) and given == int(given) > 0, "a whole number, 1 or more.")},
    "rows_within": {"percent": _PERCENT},
    "fresh": {"field": _FIELD, "hours": (lambda given: _number(given) and given > 0, "how many hours old the newest row can be, like 24.")},
    "total_within": {"field": _FIELD, "percent": _PERCENT},
}


def problems(rules: Sequence[Rule], live: bool, alert: bool = False) -> list[tuple[str, str, str]]:
    """Erros escritos nas regras, como `(caminho, mensagem, dica)`: aparecem ao ler o pipeline, e não na primeira corrida."""
    return [(f"[{at}].{part}", message, hint) for at, rule in enumerate(rules) for part, message, hint in _problems(rule, live or alert, alert)]


def _problems(rule: Rule, live: bool, alert: bool) -> list[tuple[str, str, str]]:
    name = rule.get("rule")
    if not isinstance(name, str) or name not in RULES:
        return [("rule", f'"{name}" is not a rule.' if name else "is missing.", f"Rules: {', '.join(RULES)}.")]
    needed = RULES[name]
    parts = needed | _TITLE | (_AFTER if name == "passed" else _OR_EMPTY if name in _ROW and name not in ("present", *_BLANK) else {})
    found = [(part, "is missing.", f"It is {wanted}") for part, (_, wanted) in needed.items() if part not in rule]
    found += [(part, f"must be {wanted}", "") for part, (fits, wanted) in parts.items() if part in rule and not fits(rule[part])]
    found += [(part, f"is not part of {name}.", f"It has {', '.join(parts)}.") for part in rule if part != "rule" and part not in parts]
    if name == "between" and not found and not _same_kind_in_order(_limit(rule["min"]), _limit(rule["max"])):
        found.append(("max", 'must be the same kind of value as "min", and not smaller.', ""))
    if name == "passed" and not alert:
        found.append(("rule", '"passed" depends on the clock, and this is looked at only once.', 'It works in "alerts".'))
    if live and name in _SET:
        found.append(("rule", f'"{name}" needs all the rows, and a live pipeline checks one at a time.', 'It works with "mode": "runs".'))
    return found


def _same_kind_in_order(least: Any, most: Any) -> bool:
    return type(least) is type(most) and least <= most


# Título --------------------------------------------------------------------------------------------------------------------------
_TITLES = {
    "present": "{field} is there", "empty": "{field} is empty", "not_one_of": "{field} is not {values}", "passed": "{field} has passed", "above": "{field} above {value}", "below": "{field} below {value}",
    "between": "{field} between {min} and {max}", "one_of": "{field} is {values}", "matches": "{field} looks right",
    "type": "{field} is a valid {type}", "unique": "no repeated {fields}", "rows_at_least": "at least {value} rows",
    "rows_within": "rows within {percent}%", "fresh": "{field} from the last {hours} hours",
    "total_within": "total of {field} within {percent}%",
}


def title(rule: Rule) -> str:
    """Como a tela chama a regra: o `title` escrito nela ou, sem ele, uma frase com o que ela pede."""
    if rule.get("title"):
        return rule["title"]
    said = {part: clean.show(given, "number") for part, given in rule.items() if not isinstance(given, list)}
    lists = {part: word.join(map(clean.show, rule[part])) for part, word in (("fields", " and "), ("values", " or ")) if part in rule}
    return _TITLES[rule["rule"]].format(**said, **lists)
