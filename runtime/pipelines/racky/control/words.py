"""Como a tela fala: números, horas, plurais e o que mais de um documento diz. Texto de um documento só mora no arquivo dele.

Tudo que vem de fora (código, log, nome, fala de agente) passa por `visible` antes de aparecer onde a pessoa decide alguma coisa: um caractere
que não se vê pode esconder o que uma linha faz.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
import zoneinfo

OPEN_RACKY = "Open Racky to use this."
PLACES = {"aws": "AWS", "gcp": "Google Cloud", "azure": "Azure", "mac": "This Mac"}
AGENTS = {"claude": "Claude", "codex": "Codex", "cloud": "Claude, in your cloud", "person": "You"}
STEPS_VIEW, WHERE_VIEW = "Steps", "Where it runs"
_HIDDEN = re.compile("[\u00ad\u034f\u115f\u1160\u17b4\u17b5\u3164\uffa0\ufe00-\ufe0f]|[\U000e0000-\U000e0fff]")


def count(number: float) -> str:
    """48,214"""
    return f"{number:,.0f}"


def many(number: float, one: str, more: str = "") -> str:
    """1 row, 1,291 rows"""
    return f"{count(number)} {one if number == 1 else more or one + 's'}"


def listed(names: list[str], most: int = 3) -> str:
    """Shopify, Stripe and 5 more"""
    if len(names) > most + 1:
        return f"{', '.join(names[:most])} and {len(names) - most} more"
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def took(seconds: float) -> str:
    """0.4 s, 38 s, 12 min, 1 h 20 min"""
    if seconds < 9.95:
        return f"{max(seconds, 0.1):.1f} s".replace(".0 s", " s")
    if seconds < 120:
        return f"{seconds:.0f} s"
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h" + (f" {minutes % 60} min" if minutes % 60 else "")


def size(amount: int) -> str:
    """84 KB"""
    for unit in ("bytes", "KB", "MB"):
        if amount < 1000:
            return f"{amount:.0f} {unit}"
        amount /= 1000  # type: ignore[assignment]
    return f"{amount:.1f} GB"


def clock(at: float, zone: str, *, seconds: bool = False) -> str:
    """14:02 ou 06:41:33"""
    return _local(at, zone).strftime("%H:%M:%S" if seconds else "%H:%M")


def day(at: float, now: float, zone: str) -> str:
    """today, yesterday, tomorrow, Dec 23, Dec 23 2025"""
    then, today = _local(at, zone).date(), _local(now, zone).date()
    apart = (then - today).days
    if apart in (-1, 0, 1):
        return ("yesterday", "today", "tomorrow")[apart + 1]
    return f"{then:%b} {then.day}" + ("" if then.year == today.year else f" {then.year}")


def moment(at: float, now: float, zone: str) -> str:
    """today, 14:02"""
    return f"{day(at, now, zone)}, {clock(at, zone)}"


def ago(at: float, now: float) -> str:
    """just now, 12 min ago, 3 h ago, 2 days ago"""
    apart = max(0, now - at)
    if apart < 60:
        return "just now"
    if apart < 3600:
        return f"{int(apart // 60)} min ago"
    if apart < 86400:
        return f"{int(apart // 3600)} h ago"
    return f"{many(int(apart // 86400), 'day')} ago"


def sentence(text: str) -> str:
    """A primeira letra grande: "today, 14:02" no começo de uma linha."""
    return text[:1].upper() + text[1:]


def visible(text: str) -> str:
    """Escreve por extenso (`\\u202e`) todo caractere de controle, de direção ou invisível, menos fim de linha e tab."""
    if text.isascii() and text.isprintable():
        return text
    return "".join(one if one in "\n\t" or not _unseen(one) else _spelled(one) for one in text)


def hides(text: str) -> bool:
    """Tem alguma coisa que a pessoa não veria."""
    return visible(text) != text


def short(text: str, most: int) -> str:
    """Uma linha só, cortada no fim."""
    line = " ".join(visible(text).split())
    return line if len(line) <= most else line[:most - 1].rstrip() + "…"


def middle(text: str, most: int) -> str:
    """Arquivo e endereço cortam no meio: o começo e o fim é que dizem qual é."""
    line = visible(text)
    left = (most - 1) // 2
    return line if len(line) <= most else line[:left] + "…" + line[len(line) - (most - 1 - left):]


def _unseen(one: str) -> bool:
    return unicodedata.category(one) in ("Cc", "Cf", "Co", "Cs", "Zl", "Zp") or _HIDDEN.match(one) is not None


def _spelled(one: str) -> str:
    return f"\\u{ord(one):04x}" if ord(one) < 0x10000 else f"\\U{ord(one):08x}"


def _local(at: float, zone: str) -> dt.datetime:
    return dt.datetime.fromtimestamp(at, zoneinfo.ZoneInfo(zone))
