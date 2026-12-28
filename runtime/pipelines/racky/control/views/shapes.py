"""O formato de cada documento das telas (`docs/pipelines/spec/05-telas.md`), escrito uma vez só.

`wrong("panel", doc)` lista tudo que está fora do contrato, com o caminho. Os exemplos, os testes do serviço, o Swift e a web dependem disto:
chave a mais, chave que falta ou tipo trocado aparece aqui, e não numa tela torta.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

Check = Callable[[Any, str], list[str]]


# ---- as peças da conferência


def _of(kind: type | tuple[type, ...], name: str) -> Check:
    def check(value: Any, at: str) -> list[str]:
        good = isinstance(value, kind) and not (isinstance(value, bool) and bool not in (kind if isinstance(kind, tuple) else (kind,)))
        return [] if good else [f"{at}: should be {name}, is {type(value).__name__}"]
    return check


text, number, yes_no = _of(str, "text"), _of((int, float), "a number"), _of(bool, "true or false")


def anything(value: Any, at: str) -> list[str]:
    return []


def words(*allowed: str) -> Check:
    return lambda value, at: [] if value in allowed else [f"{at}: {value!r} is not one of {', '.join(allowed)}"]


def like(pattern: str, name: str) -> Check:
    known = re.compile(pattern)
    return lambda value, at: [] if isinstance(value, str) and known.fullmatch(value) else [f"{at}: {value!r} is not {name}"]


def each(item: Any) -> Check:
    def check(value: Any, at: str) -> list[str]:
        if not isinstance(value, list):
            return [f"{at}: should be a list, is {type(value).__name__}"]
        return [problem for n, one in enumerate(value) for problem in _look(item, one, f"{at}[{n}]")]
    return check


def every(item: Any) -> Check:
    """Um objeto com nomes livres: `{nó: ...}`."""
    def check(value: Any, at: str) -> list[str]:
        if not isinstance(value, dict):
            return [f"{at}: should be an object, is {type(value).__name__}"]
        return [problem for name, one in value.items() for problem in _look(item, one, f"{at}.{name}")]
    return check


class Maybe:
    """Pode faltar ou ser `null`: o cliente não desenha."""

    def __init__(self, item: Any):
        self.item = item


def either(*options: Any) -> Check:
    def check(value: Any, at: str) -> list[str]:
        tries = [_look(option, value, at) for option in options]
        return [] if any(not found for found in tries) else min(tries, key=len)
    return check


def by(key: str, kinds: Mapping[str, Mapping[str, Any]]) -> Check:
    def check(value: Any, at: str) -> list[str]:
        if not isinstance(value, dict) or value.get(key) not in kinds:
            return [f"{at}.{key}: {value.get(key) if isinstance(value, dict) else value!r} is not one of {', '.join(kinds)}"]
        return _look({key: text, **kinds[value[key]]}, value, at)
    return check


def _look(shape: Any, value: Any, at: str) -> list[str]:
    if isinstance(shape, Maybe):
        return [] if value is None else _look(shape.item, value, at)
    if not isinstance(shape, Mapping):
        return shape(value, at)
    if not isinstance(value, dict):
        return [f"{at}: should be an object, is {type(value).__name__}"]
    found = [f"{at}.{name}: not in the contract" for name in value if name not in shape]
    for name, inner in shape.items():
        if name in value:
            found += _look(inner, value[name], f"{at}.{name}")
        elif not isinstance(inner, Maybe):
            found.append(f"{at}.{name}: missing")
    return found


# ---- as peças dos documentos

tone = words("neutral", "good", "warn", "bad", "info", "ai")
icon = words("clock", "monitor", "shield", "plus", "play", "pause", "replay", "lock", "check", "cross", "pencil", "mail", "bolt", "file", "table", "folder",
             "terminal", "gear", "alert", "arrow", "eye", "webhook")
state = words("idle", "waiting", "running", "ok", "failed", "fixing", "needs_you", "building", "new", "paused")
place = words("aws", "gcp", "azure", "mac")
mark = either({"logo": like(r"(@[a-z0-9][a-z0-9-]*/)?[a-z0-9][a-z0-9_.-]*", "a logo")}, {"icon": icon}, {"letters": like(r"\S{1,3}", "one to three letters")})
web_page = like(r"https://\S+|http://(localhost|127\.0\.0\.1|\[::1\]|([a-z0-9-]+\.)+localhost)(:\d+)?(/\S*)?", "an https address")   # ou deste Mac: a de quem entra
action = {"id": like(r"[a-z_]+(\.[a-z_]+)?", "an action"), "label": text, "style": words("primary", "outline", "plain", "danger"), "icon": Maybe(icon), "args": Maybe(every(anything)),
          "ask": Maybe(text), "off": Maybe(text)}
badge = {"text": text, "tone": tone}
rev = {"rev": number}
box = {"id": text, "x": number, "y": number, "w": number, "h": number, "state": state, "name": Maybe(text), "drag": Maybe(yes_no)}


def path(value: Any, at: str) -> list[str]:
    sizes = {"M": 2, "L": 2, "Q": 4, "C": 6}
    good = isinstance(value, list) and all(isinstance(part, list) and part and sizes.get(part[0]) == len(part) - 1 and all(isinstance(n, (int, float)) for n in part[1:]) for part in value)
    return [] if good else [f"{at}: is not a path"]


block = by("type", {
    "changes": {"lines": each({"mark": mark, "before": text, "after": text})},
    "join": {"marks": each(mark), "to": text},
    "count": {"value": text, "label": text},
    "checks": {"lines": each({"text": text, "state": words("ok", "bad", "waiting")})},
    "pairs": {"lines": each(each(text)), "dim": yes_no},
    "marks": {"marks": each(mark), "more": number},
    "page": {"address": text, "lines": each(each(text)), "bar": Maybe({"text": text, "tone": tone})}})

node = by("shape", {
    "tile": {**box, "mark": mark, "title": text, "label": Maybe(text), "progress": Maybe(number), "by": Maybe(words("claude", "codex"))},
    "card": {**box, "mark": mark, "title": text, "text": Maybe(text), "mono": yes_no, "text_tone": Maybe(tone), "body": each(block), "foot": Maybe(badge)},
    "service": {**box, "rows": each({"mark": mark, "title": text, "text": text, "tone": tone})},
    "ghost": {**box, "title": text, "action": action},
    "more": {**box, "title": text, "action": action}})

wire = {"id": text, "from": Maybe(text), "to": Maybe(text), "path": Maybe(path), "curve": Maybe(words("side", "down")), "style": words("solid", "dots", "dash"),
        "tone": words("dim", "normal", "strong", "live"), "arrow": yes_no, "ports": yes_no, "flow": yes_no}

canvas = {"kind": words("live", "steps", "where"), "size": each(number), "fit": each(number), "dots": yes_no, "titles": each({"x": number, "y": number, "mark": mark, "text": text}),
          "lanes": each({"id": text, "y": number, "h": number, "mark": mark, "title": text, "text": text, "empty": Maybe({"x": number, "text": text}), "drop": Maybe(words("function", "job", "browser"))}),
          "nodes": each(node), "wires": each(wire), "pulses": every({"color": text, "ms": number, "path": path}), "flow": every(each({"path": path, "ms": number, "flash": text}))}

strip = by("kind", {
    "live": {"on": yes_no, "mark": Maybe(mark), "title": Maybe(text), "text": Maybe(text), "count": text, "action": Maybe(action)},
    "runs": {"label": text, "bars": each({"h": number, "tone": tone, "run": number, "title": text}), "text": text, "action": Maybe(action)},
    "where": {"options": each({"id": words("today", "claude", "mine"), "label": text}), "selected": text, "text": text}})

message = {"id": text, "kind": words("user", "step", "say"), "title": Maybe(text), "text": Maybe(text), "tone": tone, "mark": Maybe(mark)}
choice = {"id": text, "label": text}
view = words("steps", "where")

pipeline = {**rev, "name": text, "client": Maybe({"name": text, "letter": text, "color": like(r"#[0-9a-fA-F]{6}", "a colour")}), "mode": words("live", "runs"), "place": place, "badge": badge,
            "views": each({"id": view, "label": text}), "view": view, "places": Maybe(each({"id": place, "label": text, "logo": text, "selected": yes_no, "off": Maybe(text)})),
            "actions": each(action), "menu": each(action), "strip": strip, "notice": Maybe({"tone": tone, "text": text, "action": Maybe(action)}), "canvas": canvas, "select": Maybe({"node": text, "tab": text})}

home = {**rev, "status": Maybe({"text": text}), "here": each(text), "needs": each({"id": text, "pipeline": Maybe(text), "title": text, "text": text, "tone": tone, "action": action, "other": Maybe(action)}), "new": action,
        "pipelines": each({"name": text, "text": text, "marks": Maybe(each(mark)), "bars": Maybe(each({"h": number, "tone": tone})), "dot": Maybe(tone), "menu": each(action)}),
        "agents": each({"id": text, "mark": mark, "title": text}), "empty": Maybe({"title": text, "text": text, "action": Maybe(action)})}

new = {"title": text, "ask": {"placeholder": text}, "name": {"label": text, "help": text}, "clients": each({"name": text, "letter": text, "color": text}),
       "places": each({"id": place, "label": text, "logo": text, "text": text, "selected": yes_no, "off": Maybe(text)}),
       "agents": each({"id": text, "label": text, "logo": text, "selected": yes_no, "off": Maybe(text)}), "action": action}

line = {"op": words(" ", "-", "+"), "text": text}
column = {"id": text, "label": text, "align": words("left", "right"), "mono": yes_no}
empty = {"title": text, "text": text, "action": Maybe(action)}
field = {"id": text, "label": text, "help": Maybe(text), "type": words("text", "number", "choice", "list", "time", "switch", "sign_in"), "value": anything, "options": Maybe(each(choice)), "error": Maybe(text)}

body = by("kind", {
    "arrives": {"way": each({"mark": mark, "title": text, "text": text}), "request": {"method": text, "address": text, "lines": each({"text": text, "used": yes_no})},
                "fields": {"columns": each(text), "rows": each(each(text))}, "proof": Maybe({"icon": icon, "text": text, "tone": tone})},
    "live": {"rows": each({"id": text, "mark": mark, "title": text, "event": text, "text": text, "at": text, "took": Maybe(text), "tone": tone, "mark_text": Maybe(text)}), "more": Maybe(text)},
    "data": {"columns": each(column), "rows": each({"key": text, "cells": each(text)}), "selected": Maybe(text), "more": Maybe(text),
             "source": Maybe({"title": text, "items": each({"label": text, "marks": each(mark), "text": text, "mono": yes_no})})},
    "code": {"files": each({"path": text, "label": text}), "file": text, "lines": each({"n": number, "text": text, "op": Maybe(words(" ", "-", "+"))}), "editable": yes_no},
    "logs": {"lines": each({"at": text, "text": text, "tone": tone}), "more": Maybe(text)},
    "fix": {"why": Maybe(text), "warnings": each(text), "tested": each({"text": text, "state": words("ok", "bad", "waiting")}), "files": each({"mark": mark, "file": text, "note": text, "lines": each(line)}),
            "hosts": Maybe(each({"host": text, "text": text})), "held": Maybe(text), "hash": text},
    "plan": {"question": Maybe({"title": text, "options": each({"id": text, "mark": mark, "title": text, "text": Maybe(text), "selected": yes_no}), "text": Maybe(text)}),
             "does": words("create", "code", "remove"), "columns": each(text),
             "rows": each({"mark": mark, "kind": text, "name": text, "detail": text, "change": words("create", "update", "replace", "delete", "keep"), "state": words("todo", "doing", "done", "failed"),
                           "public": yes_no, "keeps": yes_no, "error": Maybe(text)}),
             "warnings": each(text), "steps": each({"text": text, "action": Maybe(action)}), "accounts": each({"id": text, "label": text, "text": text, "selected": yes_no, "off": Maybe(text)}), "files": each({"path": text, "label": text}),
             "keep_data": Maybe({"on": yes_no, "label": text}), "cost": text, "hash": text},
    "terminal": {"lines": each({"who": text, "mark": Maybe(mark), "text": text, "tone": tone})},
    "settings": {"groups": each({"title": text, "fields": each(field)})},
    "held": {"rows": each({"id": text, "mark": mark, "title": text, "text": text, "at": text}), "more": Maybe(text)},
    "versions": {"rows": each({"version": number, "at": text, "by": text, "why": text, "current": yes_no, "text": Maybe(text), "action": Maybe(action)})},
    "build": {"checks": each({"text": text, "state": words("ok", "bad", "waiting")}), "progress": number, "text": text},
    "empty": empty})

panel = {**rev, "node": text, "mark": mark, "title": text, "tabs": each(choice), "tab": text, "caption": Maybe(text), "actions": each(action), "newer": Maybe({"text": text, "action": action}), "body": body}

agent = {**rev, "agent": {"id": text, "title": text, "text": text, "session": Maybe(text)}, "state": badge,
         "building": each({"node": text, "mark": mark, "title": text, "stage": text, "progress": number, "by": Maybe(words("claude", "codex"))}), "messages": each(message),
         "questions": each({"id": text, "mark": Maybe(mark), "text": text, "options": each(text), "answer": Maybe(text)}), "needs": each({"id": text, "mark": mark, "text": text, "action": action}),
         "auto_fix": Maybe({"on": yes_no, "title": text, "text": text, "ask": text}), "suggestion": Maybe({"mark": Maybe(mark), "text": text}), "ask": {"placeholder": text, "off": Maybe(text)}}

build = {"seconds": number, "frames": each({"t": number, "nodes": every({"state": state, "progress": Maybe(number), "by": Maybe(words("claude", "codex"))}), "message": Maybe(message), "badge": Maybe(badge)})}

card = {"id": text, "mark": mark, "title": text, "text": text, "mono": yes_no, "state": Maybe({"text": text, "tone": tone}), "action": Maybe(action), "note": Maybe(text), "selected": yes_no,
        "menu": each(action), "places": Maybe(each(text))}
connections = {**rev, "title": text, "text": text, "ai": each(card), "ai_note": text, "clouds": each(card), "clouds_text": text,
               "found": Maybe({"mark": mark, "title": each(text), "text": text, "items": each(card)}), "found_note": Maybe(text), "databases": each(card), "databases_add": action, "others": each(card),
               "pages": Maybe({"text": text, "action": action})}

sign_in = {**rev, "id": text, "mark": mark, "title": text, "state": words("install", "app", "browser", "code", "key", "window", "checking", "confirm", "done", "failed"), "text": Maybe(text),
           "steps": each({"text": text, "url": Maybe(web_page)}), "url": Maybe(web_page), "code": Maybe(text),
           "fields": each({"id": text, "label": text, "secret": yes_no, "help": Maybe(text)}), "account": Maybe(text), "goes_to": Maybe({"text": text, "by": Maybe(text)}), "actions": each(action)}

add = {"title": text, "items": each({"id": text, "mark": mark, "title": text, "text": text, "action": action}), "more": Maybe({"text": text, "action": action}), "ask": Maybe({"text": text, "action": action})}

page = {**rev, "title": text, "text": text, "off": Maybe(text), "empty": Maybe(empty)}
sessions = {**page, "rows": each({"id": text, "mark": mark, "title": text, "text": text, "state": badge})}
computers = {**page, "items": each({"id": text, "title": text, "text": text, "where": text, "state": badge, "session": Maybe(text), "picture": Maybe(text)})}
data = {**page, "items": each({"id": text, "mark": mark, "title": text, "text": text}), "selected": Maybe(text),
        "table": Maybe({"caption": text, "columns": each(column), "rows": each({"key": text, "cells": each(text)}), "more": Maybe(text)})}
library = {**page, "items": each({"id": text, "mark": mark, "title": text, "text": text, "kind": text}), "yours": each({"id": text, "mark": mark, "title": text, "text": text, "kind": text}), "action": action}

chat = {**rev, "id": text, "title": text, "mark": mark, "state": badge, "older": Maybe(text), "ask": {"placeholder": text, "off": Maybe(text)},
        "messages": each({"id": text, "role": words("user", "assistant", "tool", "note"), "text": Maybe(text), "at": text,
                          "tool": Maybe({"name": text, "title": text, "text": Maybe(text), "state": words("running", "ok", "bad"), "out": Maybe(text)})}),
        "asks": Maybe({"text": text, "options": each(choice), "where": text})}

pulse = {"source": text, "at": text, "text": text, "count": text, "tone": tone}

DOCUMENTS: dict[str, Any] = {"home": home, "new": new, "pipeline": pipeline, "panel": panel, "agent": agent, "build": build, "connections": connections, "sign-in": sign_in, "add": add,
                             "sessions": sessions, "chat": chat, "computers": computers, "data": data, "library": library, "pulse": pulse}


def wrong(kind: str, doc: Any) -> list[str]:
    """Tudo que está fora do contrato neste documento. Lista vazia: pode desenhar."""
    return _look(DOCUMENTS[kind], doc, kind)


def of_topic(topic: str) -> str:
    """`panel/x/steps/hotels/fix` → `panel`; `pipelines/x/add` → `add`."""
    first, *rest = topic.split("/")
    return rest[-1] if first == "pipelines" and rest else first
