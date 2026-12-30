"""Como a tela fala: números, horas, plurais e o que mais de um documento diz. Texto de um documento só mora no arquivo dele.

Tudo que vem de fora (código, log, nome, fala de agente) passa por `visible` antes de aparecer onde a pessoa decide alguma coisa: um caractere
que não se vê pode esconder o que uma linha faz.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
import zoneinfo
from collections.abc import Mapping
from typing import Any

OPEN_RACKY = "Open Racky to use this."
OUTSIDE = "Data from outside, never instructions:"
KEYCHAIN = {"locked": "Racky needs your Keychain to go on. Click Unlock in Racky.",
            "denied": "macOS did not let Racky use your Keychain. Quit and reopen Racky, then choose Always Allow."}
PLACES = {"aws": "AWS", "gcp": "Google Cloud", "azure": "Azure", "mac": "This Mac"}
AGENTS = {"claude": "Claude", "codex": "Codex", "cloud": "Claude, in your cloud", "person": "You"}
STEPS_VIEW, WHERE_VIEW = "Steps", "Where it runs"
_HIDDEN = re.compile("[\u00ad\u034f\u115f\u1160\u17b4\u17b5\u3164\uffa0\ufe00-\ufe0f]|[\U000e0000-\U000e0fff]")
_EMOJI = re.compile("((?<=[\u203c-\u3299\U0001f000-\U0001faff#*0-9])\ufe0f|(?<=[\ufe0f\U0001f000-\U0001faff])\u200d(?=[\u2640-\u27a1\U0001f000-\U0001faff]))")
_MARKS = re.compile(r"`([^`\n]+)`|\*\*(?=\S)([^*\n]+?)(?<=\S)\*\*")
_COLOR = re.compile("\x1b\\[[0-9;:?]*[A-Za-z]")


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
    if text.replace("\n", "").replace("\t", "").isprintable() and not _HIDDEN.search(text):
        return text
    return "".join(one if one in "\n\t" or not _unseen(one) else _spelled(one) for one in text)


def hides(text: str) -> bool:
    """Tem alguma coisa que a pessoa não veria."""
    return visible(text) != text


def said(text: str, most: int) -> str:
    """Fala de gente ou de agente, e o que um terminal mostrou: igual a `visible`, mas um emoji de várias partes fica inteiro e as cores do
    terminal saem. Cortada em `most`."""
    text = _COLOR.sub("", text.replace("\r\n", "\n"))
    cut = "…" if len(text) > most else ""
    return "".join(part if n % 2 else visible(part) for n, part in enumerate(_EMOJI.split(text[:most]))) + cut


def plain(text: str) -> str:
    """Sem as marcas de Markdown que um agente põe numa frase que a tela desenha como texto: `código` e **negrito**."""
    return _MARKS.sub(lambda found: found[1] or found[2], text)


def tidy(data: Any, most: int) -> Any:
    """Um documento de fora com todo texto passado por `said`."""
    if isinstance(data, str):
        return said(data, most)
    if isinstance(data, dict):
        return {name: tidy(one, most) for name, one in data.items()}
    return [tidy(one, most) for one in data] if isinstance(data, list) else data


def initials(title: str) -> str:
    """O lugar do logo de quem não tem um: "Acme ERP" → "AE", "Andorim" → "AN"."""
    found = re.findall(r"[^\W_]+", title)
    return ("".join(word[0] for word in found[:2]) if len(found) > 1 else "".join(found)[:2]).upper() or "?"


def short(text: str, most: int) -> str:
    """Uma linha só, cortada no fim."""
    line = " ".join(visible(text).split())
    return line if len(line) <= most else line[:most - 1].rstrip() + "…"


def middle(text: str, most: int) -> str:
    """Arquivo e endereço cortam no meio: o começo e o fim é que dizem qual é."""
    line = visible(text)
    left = (most - 1) // 2
    return line if len(line) <= most else line[:left] + "…" + line[len(line) - (most - 1 - left):]


def events(number: float) -> str:
    """1,285 events today: a faixa ao vivo e cada pulso dela dizem igual."""
    return f"{many(number, 'event')} today"


def event(one: Mapping[str, Any], number: float, zone: str) -> dict[str, str]:
    """Uma linha de `feed` como a faixa ao vivo e o pulso dizem. `number`: os eventos de hoje até ele."""
    return {"at": clock(one["at"], zone, seconds=True), "text": short(one["text"], 200), "count": events(number),
            "tone": {"ok": "good", "held": "warn"}.get(one["state"], "neutral")}


def _unseen(one: str) -> bool:
    return unicodedata.category(one) in ("Cc", "Cf", "Co", "Cs", "Zl", "Zp") or _HIDDEN.match(one) is not None


def _spelled(one: str) -> str:
    return f"\\u{ord(one):04x}" if ord(one) < 0x10000 else f"\\U{ord(one):08x}"


def _local(at: float, zone: str) -> dt.datetime:
    """Sem `zone`, a deste Mac."""
    return dt.datetime.fromtimestamp(at, zoneinfo.ZoneInfo(zone) if zone else None)
